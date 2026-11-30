"""
``POST /api/v1/projects/{id}/render/stop/`` (views_clips.ProjectRenderStopView):
stopping the render a project is in.

The rules: a clip still in the queue leaves it (FAILED, the state no delivery
claims) and is never rendered nor charged; a clip already rendering finishes
and is charged; the one reservation of the render is settled once, by what
was delivered, when nothing is left rendering; the stop and a worker that
starts the clip at the same time never both win.
"""

import threading
import uuid
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection, transaction
from rest_framework.test import APIClient, APITestCase, APITransactionTestCase

from apps.notifications.models import Notification
from apps.payments.models import SubscriptionPlan
from apps.payments.services.wallet_service import reserve_funds
from apps.users.models import Workspace, WorkspaceMember
from apps.videos.models import VideoClip, VideoProject
from apps.videos.services.ai.pipeline_state import PipelineStage
from apps.videos.services.project_activity import build_activity
from apps.videos.tasks import finalize_project_render, render_clip_task
from apps.videos.tasks.ingestion import RENDER_OUTCOMES_KEY, RENDER_STOPS_KEY
from apps.videos.tasks.render import _claim_clip_for_render
from apps.videos.tests.fakes import CapturedTaskFailures
from apps.videos.tests.test_approve_per_clip import RENDER_CLIP, fake_render
from apps.videos.tests.test_approved_segments_source import CLIP_DELAY
from apps.videos.tests.test_clip_actions import (
    CHARGED, DONE, DRAFT, FAILED, REFUNDED, RENDERING, RESERVED, ClipActionsHarness, User, project_url,
)

RENDERING_PROJECT = (VideoProject.Status.RENDERING, PipelineStage.RENDER_DISPATCHED)
PARTIAL = (VideoProject.Status.PARTIAL, PipelineStage.PARTIAL)
COMPLETED = (VideoProject.Status.COMPLETED, PipelineStage.COMPLETED)


def stop_url(project):
    return project_url(project, "render-stop")


class StopHarness(ClipActionsHarness):
    def rendering(self, statuses=(FAILED, FAILED, FAILED)):
        """
        A project whose clips (10 s, 5 tokens each) wait in the queue for a
        render that was just paid: «renderizar todo de nuevo» of a project
        that ended with ``statuses``. 100 available before it.
        """
        project, clips = self.finished(statuses=statuses)
        response, _delay = self.post(project_url(project, "rerender"))
        self.assertEqual(response.status_code, 202, response.content[:300])
        project.refresh_from_db()
        self.assertEqual((project.status, project.pipeline_stage), RENDERING_PROJECT)
        return project, clips

    def stop(self, project, client=None):
        with patch(CLIP_DELAY), self.captureOnCommitCallbacks(execute=True):
            return (client or self.client).post(stop_url(project))

    def statuses(self, clips):
        return [VideoClip.objects.get(pk=clip.pk).status for clip in clips]

    def state(self, project):
        project.refresh_from_db()
        return project.status, project.pipeline_stage

    def render_line(self, project):
        project.refresh_from_db()
        return [item for item in build_activity(project) if item["type"] == "render_finished"][0]


class StopQueuedAndRunningTests(CapturedTaskFailures, StopHarness, APITestCase):
    def test_everything_in_the_queue_stops_and_the_whole_reservation_comes_back(self):
        project, clips = self.rendering()
        self.assertEqual(self.balances(), (Decimal("85.00"), Decimal("15.00")))

        response = self.stop(project)

        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertEqual((response.data["stopped"], response.data["finishing"]), (3, 0))
        self.assertEqual((response.data["refunded"], response.data["refund_pending"]), (Decimal("15.00"), Decimal("0")))
        self.assertEqual(response.data["project_status"], "partial")
        self.assertEqual(self.statuses(clips), [FAILED] * 3)
        self.assertEqual(self.state(project), PARTIAL)  # the state a render that delivered nothing leaves
        self.assertEqual(self.clip_render(project).status, REFUNDED)
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))

    def test_queued_clips_stop_and_the_ones_rendering_finish_and_are_charged(self):
        project, clips = self.rendering()
        claim = _claim_clip_for_render(clips[0].pk)  # a worker took the first one

        response = self.stop(project)

        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertEqual((response.data["stopped"], response.data["finishing"]), (2, 1))
        # Nothing comes back yet: the settle runs when the clip that is rendering ends.
        self.assertEqual((response.data["refunded"], response.data["refund_pending"]), (Decimal("0"), Decimal("10.00")))
        self.assertEqual(response.data["project_status"], "rendering")
        self.assertEqual(self.statuses(clips), [RENDERING, FAILED, FAILED])
        self.assertEqual(self.state(project), RENDERING_PROJECT)
        self.assertEqual(self.clip_render(project).status, RESERVED)
        self.assertEqual(self.balances(), (Decimal("85.00"), Decimal("15.00")))

        # The clip that was rendering ends: delivered and charged, the rest comes back.
        self.assertTrue(fake_render(clips[0].pk, claim.token))
        with self.captureOnCommitCallbacks(execute=True):
            finalize_project_render(project.pk)

        self.assertEqual(self.statuses(clips), [DONE, FAILED, FAILED])
        self.assertEqual(self.state(project), PARTIAL)
        txn = self.clip_render(project)
        self.assertEqual((txn.status, txn.amount), (CHARGED, Decimal("5.00")))
        self.assertEqual(self.balances(), (Decimal("95.00"), Decimal("0")))

    def test_a_stop_while_the_only_clip_renders_stops_nothing_and_it_is_charged(self):
        """The worker claimed first: the stop finds it rendering and leaves it."""
        project, (clip,) = self.rendering(statuses=(FAILED,))
        responses = []

        def render_and_stop_meanwhile(clip_id, claim_token=None):
            responses.append(self.client.post(stop_url(project)))
            return fake_render(clip_id, claim_token)

        self.render_with(clip, side_effect=render_and_stop_meanwhile)

        self.assertEqual(responses[0].status_code, 200, responses[0].content[:300])
        self.assertEqual((responses[0].data["stopped"], responses[0].data["finishing"]), (0, 1))
        self.assertEqual(responses[0].data["refunded"], Decimal("0"))
        self.assertEqual(self.statuses([clip]), [DONE])
        txn = self.clip_render(project)
        self.assertEqual((txn.status, txn.amount), (CHARGED, Decimal("5.00")))
        self.assertEqual(self.balances(), (Decimal("95.00"), Decimal("0")))
        self.assertNotIn(RENDER_STOPS_KEY, project.metadata)  # nothing was stopped

    def test_clips_rendered_again_go_back_to_the_file_they_had(self):
        project, clips = self.rendering(statuses=(DONE, DONE))
        self.assertEqual(self.statuses(clips), [DRAFT, DRAFT])

        response = self.stop(project)

        self.assertEqual((response.data["stopped"], response.data["refunded"]), (2, Decimal("10.00")))
        self.assertEqual(response.data["project_status"], "completed")
        self.assertEqual(self.state(project), COMPLETED)
        for number, clip in enumerate(clips):
            clip.refresh_from_db()
            self.assertEqual((clip.status, clip.s3_object_key), (DONE, f"videos/old-{number}.mp4"))
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))

    def test_a_suggestion_of_the_review_is_never_touched(self):
        project, clips = self.rendering()
        suggested = VideoClip.objects.create(project=project, title="Sugerido", start_time=90, end_time=95, status=DRAFT)

        response = self.stop(project)

        self.assertEqual(response.data["stopped"], 3)
        self.assertEqual(self.statuses([suggested]), [DRAFT])

    def test_a_render_with_no_reservation_open_stops_nothing(self):
        """An approval from before the clip-by-clip renders: its drafts are suggestions, and nothing would charge them."""
        project = VideoProject.objects.create(
            workspace=self.workspace, uploaded_by=self.user, title="De antes", source_file="videos/raw/old.mp4",
            status=VideoProject.Status.RENDERING, pipeline_stage=PipelineStage.RENDER_DISPATCHED, metadata={},
        )
        suggested = VideoClip.objects.create(project=project, title="Sugerido", start_time=0, end_time=10, status=DRAFT)

        response = self.stop(project)

        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertEqual((response.data["stopped"], response.data["finishing"], response.data["refunded"]), (0, 0, Decimal("0")))
        self.assertEqual(self.statuses([suggested]), [DRAFT])
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))

    def test_a_whole_video_rendered_again_stops_and_keeps_the_video_it_had(self):
        project, clip = self.whole_video()
        self.post(project_url(project, "rerender"))

        response = self.stop(project)

        self.assertEqual((response.data["stopped"], response.data["refunded"]), (1, Decimal("15.00")))
        clip.refresh_from_db()
        self.assertEqual((clip.status, clip.s3_object_key), (DONE, "videos/whole-old.mp4"))
        self.assertEqual(self.state(project), COMPLETED)
        self.assertEqual(self.render_line(project)["description"],
                         "Render detenido: quedó el video anterior. Te devolvimos 15 tokens.")

    def test_a_failed_whole_video_rendered_again_and_stopped_is_left_without_a_video(self):
        project, clip = self.whole_video(clip_status=FAILED, stage=PipelineStage.PARTIAL, creation=REFUNDED)
        response, _delay = self.post(project_url(project, "rerender"))
        self.assertEqual(response.status_code, 202, response.content[:300])

        response = self.stop(project)

        self.assertEqual((response.data["stopped"], response.data["refunded"]), (1, Decimal("15.00")))
        self.assertEqual(self.statuses([clip]), [FAILED])
        self.assertEqual(self.render_line(project)["description"],
                         "Render detenido: el video quedó sin renderizar. Te devolvimos 15 tokens.")

    def test_the_first_render_of_a_whole_video_is_not_stopped(self):
        """Its creation pays the processing and the render together: stopping it would give the processing back too."""
        creation = reserve_funds(self.wallet.id, Decimal("25.00"))
        project = VideoProject.objects.create(
            workspace=self.workspace, uploaded_by=self.user, title="Entero", source_file="videos/raw/w.mp4",
            project_type=VideoProject.Type.SINGLE_EDIT, add_subtitles=False,
            status=VideoProject.Status.RENDERING, pipeline_stage=PipelineStage.RENDER_DISPATCHED,
            metadata={"priced_duration_s": 30, "duration": 30.0, "reservation_id": str(creation.id)},
        )
        clip = VideoClip.objects.create(project=project, title="Entero", start_time=0, end_time=30)

        response = self.stop(project)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["code"], "whole_video_first_render")
        self.assertIn("no se puede detener", response.data["error"])
        self.assertEqual(self.statuses([clip]), [DRAFT])
        self.assertEqual(self.state(project), RENDERING_PROJECT)
        creation.refresh_from_db()
        self.assertEqual(creation.status, RESERVED)
        self.assertEqual(self.balances(), (Decimal("75.00"), Decimal("25.00")))
        self.assertNotIn(RENDER_STOPS_KEY, project.metadata)
        # Its message still renders it, and the creation is charged whole.
        self.render_with(clip)
        creation.refresh_from_db()
        self.assertEqual((creation.status, creation.amount), (CHARGED, Decimal("25.00")))
        self.assertEqual(self.statuses([clip]), [DONE])


class StopByReservationKindTests(CapturedTaskFailures, StopHarness, APITestCase):
    """The renders the pipeline pays: the approval of the review and «renderizar sin revisar»."""

    def open_render(self, kind, clips=3):
        """A project at render_dispatched with DRAFT clips (10 s, 5 tokens each) paid by a reservation still RESERVED."""
        project = VideoProject.objects.create(
            workspace=self.workspace, uploaded_by=self.user, title="Abierto", source_file="videos/raw/s.mp4",
            original_r2_key="videos/1/original/source.mp4", add_subtitles=False,
            status=VideoProject.Status.RENDERING, pipeline_stage=PipelineStage.RENDER_DISPATCHED,
            metadata={"duration": 120.0},
        )
        rows = [
            VideoClip.objects.create(project=project, title=f"C{n}", start_time=n * 20, end_time=n * 20 + 10)
            for n in range(clips)
        ]
        txn = reserve_funds(self.wallet.id, Decimal("5.00") * clips)
        prefix = {"approval": "render", "auto": "auto_render"}[kind]
        VideoProject.objects.filter(pk=project.pk).update(metadata={
            **project.metadata, f"{prefix}_reservation_id": str(txn.id),
            f"{prefix}_clip_ids": [str(clip.pk) for clip in rows], f"{prefix}_seconds": 10.0 * clips,
        })
        project.refresh_from_db()
        return project, rows, txn

    def test_an_approval_with_one_done_one_rendering_that_fails_and_one_queued(self):
        project, clips, txn = self.open_render("approval")
        suggested = VideoClip.objects.create(project=project, title="Sugerido", start_time=90, end_time=95, status=DRAFT)
        self.render_with(clips[0])
        claim = _claim_clip_for_render(clips[1].pk)

        response = self.stop(project)

        self.assertEqual((response.data["stopped"], response.data["finishing"]), (1, 1))
        self.assertEqual((response.data["refunded"], response.data["refund_pending"]), (Decimal("0"), Decimal("5.00")))
        self.assertEqual(self.statuses([*clips, suggested]), [DONE, RENDERING, FAILED, DRAFT])
        txn.refresh_from_db()
        self.assertEqual(txn.status, RESERVED)

        # The one that was rendering fails for good (what on_failure writes) and the render closes.
        VideoClip.objects.filter(pk=clips[1].pk, render_claim_token=claim.token).update(
            status=FAILED, render_claim_token=None,
        )
        with self.captureOnCommitCallbacks(execute=True):
            finalize_project_render(project.pk)
            finalize_project_render(project.pk)

        txn.refresh_from_db()
        self.assertEqual((txn.status, txn.amount), (CHARGED, Decimal("5.00")))  # 10 of 30 s
        self.assertEqual(self.balances(), (Decimal("95.00"), Decimal("0")))
        self.assertEqual(self.state(project), PARTIAL)
        expected = "Render detenido: 1 clip sin renderizar, 1 clip listo y 1 con error. Te devolvimos 10 tokens."
        self.assertEqual(self.render_line(project)["description"], expected)
        notices = list(Notification.objects.filter(project=project, user=self.user))
        self.assertEqual([(notice.title, notice.body, notice.reason) for notice in notices],
                         [("Abierto: terminó el render", expected, "")])

    def test_an_auto_render_all_queued_comes_back_whole_and_can_be_rendered_later(self):
        project, clips, txn = self.open_render("auto")

        response = self.stop(project)

        self.assertEqual((response.data["stopped"], response.data["finishing"], response.data["refunded"]),
                         (3, 0, Decimal("15.00")))
        txn.refresh_from_db()
        self.assertEqual(txn.status, REFUNDED)
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))
        self.assertEqual(self.state(project), PARTIAL)
        self.assertEqual(self.statuses(clips), [FAILED] * 3)
        self.assertFalse(Notification.objects.filter(project=project).exists())

        again, delay = self.post(project_url(project, "rerender"))

        self.assertEqual(again.status_code, 202, again.content[:300])
        self.assertEqual(again.data["final_cost"], Decimal("15.00"))
        self.assertEqual(delay.call_count, 3)
        self.assertEqual(self.balances(), (Decimal("85.00"), Decimal("15.00")))
        self.assertEqual(self.statuses(clips), [DRAFT] * 3)


class WorkerSkipsStoppedClipTests(CapturedTaskFailures, StopHarness, APITestCase):
    def test_the_message_of_a_stopped_clip_renders_nothing_while_the_render_is_still_open(self):
        """The hard case: the reservation is still RESERVED (another clip renders), so only the clip's row says no."""
        project, clips = self.rendering()
        _claim_clip_for_render(clips[0].pk)
        self.stop(project)

        with patch(RENDER_CLIP, side_effect=fake_render) as render:
            for clip in clips[1:]:
                result = render_clip_task.apply(args=[str(clip.pk)])
                self.assertFalse(result.failed())

        render.assert_not_called()
        self.assertEqual(self.statuses(clips), [RENDERING, FAILED, FAILED])
        self.assertEqual(self.clip_render(project).status, RESERVED)
        self.assertEqual(self.balances(), (Decimal("85.00"), Decimal("15.00")))

    def test_the_message_of_a_stopped_clip_renders_nothing_after_the_refund(self):
        project, clips = self.rendering()
        self.stop(project)

        with patch(RENDER_CLIP, side_effect=fake_render) as render:
            for clip in clips:
                render_clip_task.apply(args=[str(clip.pk)])

        render.assert_not_called()
        self.assertEqual(self.statuses(clips), [FAILED] * 3)
        self.assertEqual(self.clip_render(project).status, REFUNDED)
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))


class RefundOnceTests(CapturedTaskFailures, StopHarness, APITestCase):
    def test_a_second_stop_after_everything_stopped_is_a_409_and_moves_no_money(self):
        project, _clips = self.rendering()
        self.stop(project)

        again = self.stop(project)

        self.assertEqual(again.status_code, 409)
        self.assertEqual(again.data["code"], "not_rendering")
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))

    def test_a_second_stop_while_a_clip_still_renders_stops_nothing_more(self):
        project, clips = self.rendering()
        _claim_clip_for_render(clips[0].pk)
        self.stop(project)

        again = self.stop(project)

        self.assertEqual(again.status_code, 200)
        self.assertEqual((again.data["stopped"], again.data["finishing"]), (0, 1))
        self.assertEqual((again.data["refunded"], again.data["refund_pending"]), (Decimal("0"), Decimal("0")))
        project.refresh_from_db()
        self.assertEqual(len(project.metadata[RENDER_STOPS_KEY]), 1)
        self.assertEqual(len(project.metadata[RENDER_STOPS_KEY][0]["clips"]), 2)
        self.assertEqual(self.balances(), (Decimal("85.00"), Decimal("15.00")))

    def test_the_refund_happens_once_whatever_runs_after(self):
        """Late messages, a failure of one of them, more closes and the sweep: the reservation moved once."""
        project, clips = self.rendering()
        self.stop(project)
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))

        with patch(RENDER_CLIP, side_effect=RuntimeError("bad encode")):
            for clip in clips:
                render_clip_task.apply(args=[str(clip.pk)])
        # A late message that fails before it reads the clip's state still ends in on_failure.
        with patch("apps.videos.tasks.ingestion._whole_video_render_allowed", side_effect=RuntimeError("boom")):
            render_clip_task.apply(args=[str(clips[0].pk)])
        finalize_project_render(project.pk)
        finalize_project_render(project.pk)
        call_command("settle_stale_reservations", "--apply", stdout=StringIO())
        self.stop(project)

        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))
        txn = self.clip_render(project)
        self.assertEqual((txn.status, txn.amount, txn.reserved_amount), (REFUNDED, Decimal("15.00"), Decimal("15.00")))
        self.assertEqual(self.statuses(clips), [FAILED] * 3)

    def test_a_running_clip_that_fails_after_the_stop_returns_everything_once(self):
        project, clips = self.rendering()
        claim = _claim_clip_for_render(clips[0].pk)
        self.stop(project)

        # Its worker fails it for good (what on_failure writes) and closes.
        VideoClip.objects.filter(pk=clips[0].pk, render_claim_token=claim.token).update(
            status=FAILED, render_claim_token=None,
        )
        with self.captureOnCommitCallbacks(execute=True):
            finalize_project_render(project.pk)
            finalize_project_render(project.pk)

        self.assertEqual(self.clip_render(project).status, REFUNDED)
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))
        # Told once, as a render that delivered nothing: the clip that failed, and the two nobody rendered.
        notices = list(Notification.objects.filter(project=project, user=self.user))
        self.assertEqual(
            [(notice.title, notice.body, notice.reason) for notice in notices],
            [("Entregado: no se pudo renderizar",
              "Render detenido: 2 clips sin renderizar y 1 con error. Te devolvimos 15 tokens.",
              Notification.RENDER_FAILED)],
        )

    def test_a_stopped_clip_can_be_rendered_again_later_paying_again(self):
        project, clips = self.rendering()
        self.stop(project)

        response, delay = self.post(project_url(project, "rerender"))

        self.assertEqual(response.status_code, 202, response.content[:300])
        self.assertEqual(response.data["final_cost"], Decimal("15.00"))
        self.assertEqual(delay.call_count, 3)
        for clip in clips:
            self.render_with(clip)
        self.assertEqual(self.statuses(clips), [DONE] * 3)
        self.assertEqual(self.balances(), (Decimal("85.00"), Decimal("0")))


class StopRefusalTests(StopHarness, APITestCase):
    def setUp(self):
        super().setUp()
        # Members take seats (check_seat_limit): a plan with room for the ones these tests add.
        plan = SubscriptionPlan.objects.create(
            name="Equipo de prueba", max_members=5, max_resolution="720p", max_video_duration_seconds=600,
        )
        Workspace.objects.filter(pk=self.workspace.pk).update(subscription_plan=plan)
        self.workspace.refresh_from_db()

    def test_a_project_that_is_not_rendering_is_a_409(self):
        project, _clips = self.finished()

        response = self.stop(project)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data, {"error": "El proyecto no se está renderizando.", "code": "not_rendering"})

    def test_a_viewer_cannot_stop_and_an_editor_can(self):
        project, clips = self.rendering()
        viewer = self.member(WorkspaceMember.Role.VIEWER, "lector")
        editor = self.member(WorkspaceMember.Role.EDITOR, "editora")

        self.assertEqual(self.stop(project, viewer).status_code, 403)
        self.assertEqual(self.statuses(clips), [DRAFT] * 3)
        self.assertEqual(self.balances(), (Decimal("85.00"), Decimal("15.00")))

        self.assertEqual(self.stop(project, editor).status_code, 200)
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))

    def test_another_workspace_gets_a_404(self):
        project, clips = self.rendering()
        stranger = User.objects.create_user(username="otra", email="otra@test.com", password="pw")
        other = Workspace.objects.create(name="Otro", owner=stranger)
        client = APIClient()
        client.force_authenticate(user=stranger)
        client.credentials(HTTP_X_WORKSPACE_ID=str(other.pk))

        self.assertEqual(self.stop(project, client).status_code, 404)
        self.assertEqual(self.statuses(clips), [DRAFT] * 3)


class StopActivityAndBellTests(CapturedTaskFailures, StopHarness, APITestCase):
    def test_a_render_stopped_whole_has_one_honest_line_and_no_render_finished_notice(self):
        project, _clips = self.rendering()

        self.stop(project)

        line = self.render_line(project)
        self.assertEqual(line["description"], "Render detenido: 3 clips sin renderizar. Te devolvimos 15 tokens.")
        self.assertEqual(line["actor"]["id"], str(self.user.pk))
        lines = [item for item in build_activity(project) if item["type"] == "render_finished"]
        self.assertEqual(sum("Render detenido" in item["description"] for item in lines), 1)
        outcome = project.metadata[RENDER_OUTCOMES_KEY][-1]
        self.assertEqual((outcome["stopped"], outcome["failed"], outcome["ready"]), (3, 0, 0))
        # Nobody is told a render ended, failed or could not be rendered.
        self.assertFalse(Notification.objects.filter(project=project).exists())

    def test_one_clip_of_a_render_stopped_tells_nobody_either(self):
        project, (_done, failed) = self.finished()
        with patch(CLIP_DELAY), self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.post(f"/api/v1/clips/{failed.pk}/retry/").status_code, 202)

        response = self.stop(project)

        self.assertEqual((response.data["stopped"], response.data["refunded"]), (1, Decimal("5.00")))
        self.assertFalse(Notification.objects.filter(project=project).exists())
        self.assertEqual(self.render_line(project)["description"],
                         "Render detenido: 1 clip sin renderizar. Te devolvimos 5 tokens.")

    def test_what_the_running_clips_left_is_told_as_a_stopped_render_never_as_a_failure(self):
        project, clips = self.rendering()
        claim = _claim_clip_for_render(clips[0].pk)
        self.stop(project)
        self.assertFalse(Notification.objects.filter(project=project).exists())

        fake_render(clips[0].pk, claim.token)
        with self.captureOnCommitCallbacks(execute=True):
            finalize_project_render(project.pk)

        expected = "Render detenido: 2 clips sin renderizar y 1 clip listo. Te devolvimos 10 tokens."
        self.assertEqual(self.render_line(project)["description"], expected)
        notices = list(Notification.objects.filter(project=project, user=self.user))
        self.assertEqual([(notice.kind, notice.body, notice.reason) for notice in notices],
                         [(Notification.Kind.RENDER_FINISHED, expected, "")])
        self.assertNotIn("falló", notices[0].body)

    def test_a_render_nobody_stopped_keeps_its_words(self):
        project, clips = self.rendering()
        self.render_with(clips[0])
        self.render_with(clips[1], side_effect=RuntimeError("bad encode"))
        with self.captureOnCommitCallbacks(execute=True):
            self.render_with(clips[2])

        self.assertEqual(self.render_line(project)["description"], "Terminó el render: 2 clips listos y 1 con error")
        self.assertNotIn("stopped", project.metadata[RENDER_OUTCOMES_KEY][-1])
        self.assertIsNone(self.render_line(project)["actor"])


class StopRacesTaskStartTests(CapturedTaskFailures, StopHarness, APITransactionTestCase):
    """Real commits and two threads: the stop and the worker's claim meet on the clip's row."""

    def one_queued_clip(self):
        project, (clip,) = self.finished(statuses=(FAILED,))
        with patch(CLIP_DELAY):
            self.assertEqual(self.client.post(project_url(project, "rerender"), {}, format="json").status_code, 202)
        return project, clip

    def assert_one_won(self, project, clip, rendered, response):
        clip.refresh_from_db()
        txn = self.clip_render(project)
        self.assertEqual(response.status_code, 200, response.content[:300])
        if rendered:
            # The worker won: rendered and charged, nothing stopped nor returned.
            self.assertEqual((clip.status, txn.status, txn.amount), (DONE, CHARGED, Decimal("5.00")))
            self.assertEqual((response.data["stopped"], response.data["refunded"]), (0, Decimal("0")))
            self.assertEqual(self.balances(), (Decimal("95.00"), Decimal("0")))
        else:
            # The stop won: not rendered, returned whole.
            self.assertEqual((clip.status, txn.status), (FAILED, REFUNDED))
            self.assertEqual((response.data["stopped"], response.data["refunded"]), (1, Decimal("5.00")))
            self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))

    def stop_in_thread(self, project, responses, before=None):
        def run():
            client = APIClient()
            client.force_authenticate(user=self.user)
            client.credentials(HTTP_X_WORKSPACE_ID=str(self.workspace.pk))
            try:
                if before is not None:
                    before()
                responses.append(client.post(stop_url(project), {}, format="json"))
            finally:
                connection.close()

        return threading.Thread(target=run)

    def assert_exactly_one_won(self, project, clip, rendered, response):
        """
        Whatever the order the two threads ran in: the clip was rendered and
        charged, or stopped and returned, never both and never neither. When the
        worker won, the stop found the clip rendering or just delivered (200,
        nothing stopped), or arrived after the render had closed (409
        ``not_rendering``): the three are the worker winning.
        """
        clip.refresh_from_db()
        txn = self.clip_render(project)
        stopped = response.data.get("stopped") if response.status_code == 200 else 0
        if rendered:
            self.assertIn(response.status_code, (200, 409), response.content[:300])
            if response.status_code == 409:
                self.assertEqual(response.data["code"], "not_rendering")
            else:
                self.assertEqual(response.data["refunded"], Decimal("0"))
            self.assertEqual(stopped, 0)
            self.assertEqual((clip.status, txn.status, txn.amount), (DONE, CHARGED, Decimal("5.00")))
            self.assertEqual(self.balances(), (Decimal("95.00"), Decimal("0")))
        else:
            self.assert_one_won(project, clip, False, response)

    def test_at_the_same_time_exactly_one_wins(self):
        """
        Not a fixed interleaving: both threads start together and the scheduler
        decides. Every order must end with exactly one winner
        (assert_exactly_one_won). The two overlaps of the transactions
        themselves are the tests with Events below.
        """
        for _round in range(4):
            project, clip = self.one_queued_clip()
            barrier = threading.Barrier(2)
            responses, rendered = [], []

            def render(clip_id, claim_token=None):
                rendered.append(clip_id)
                return fake_render(clip_id, claim_token)

            def work():
                try:
                    barrier.wait(10)
                    with patch(RENDER_CLIP, side_effect=render):
                        render_clip_task.apply(args=[str(clip.pk)])
                finally:
                    connection.close()

            threads = [self.stop_in_thread(project, responses, before=lambda: barrier.wait(10)),
                       threading.Thread(target=work)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)

            self.assertEqual(len(responses), 1)
            self.assert_exactly_one_won(project, clip, bool(rendered), responses[0])

    def test_a_stop_that_commits_while_the_worker_is_about_to_claim_wins(self):
        """
        In sequence, not overlapped: the task already read the clip as DRAFT and
        payable, the stop commits whole, and only then the task claims. The claim
        reads the row again and finds nothing. (The overlap of the two
        transactions is test_the_claim_waits_for_an_open_stop_and_finds_nothing.)
        """
        from apps.videos.tasks import render as render_module

        project, clip = self.one_queued_clip()
        real_claim = render_module._claim_clip_for_render
        about_to_claim, stopped = threading.Event(), threading.Event()
        responses, rendered = [], []

        def claim(clip_id, takeover=None):
            about_to_claim.set()
            self.assertTrue(stopped.wait(20))
            return real_claim(clip_id, takeover=takeover)

        def work():
            try:
                with patch.object(render_module, "_claim_clip_for_render", side_effect=claim), \
                        patch(RENDER_CLIP, side_effect=lambda *a, **k: rendered.append(a) or True):
                    render_clip_task.apply(args=[str(clip.pk)])
            finally:
                connection.close()

        worker = threading.Thread(target=work)
        worker.start()
        self.assertTrue(about_to_claim.wait(20))
        stopper = self.stop_in_thread(project, responses)
        stopper.start()
        stopper.join(30)
        stopped.set()
        worker.join(30)

        self.assertEqual(rendered, [])
        self.assert_one_won(project, clip, False, responses[0])

    def test_a_stop_after_the_claim_finds_the_clip_rendering(self):
        """
        In sequence, not overlapped: the claim already committed and the clip
        renders when the stop arrives; it reads RENDERING and leaves it alone.
        (The overlap is test_the_stop_waits_for_an_open_claim_and_finds_the_clip_rendering.)
        """
        from apps.videos.tasks import render as render_module

        project, clip = self.one_queued_clip()
        responses = []
        render_started, stop_answered = threading.Event(), threading.Event()

        def render(clip_id, claim_token=None):
            render_started.set()
            self.assertTrue(stop_answered.wait(20))
            return fake_render(clip_id, claim_token)

        def work():
            try:
                with patch(RENDER_CLIP, side_effect=render):
                    render_module.render_clip_task.apply(args=[str(clip.pk)])
            finally:
                connection.close()

        worker = threading.Thread(target=work)
        worker.start()
        self.assertTrue(render_started.wait(20))
        stopper = self.stop_in_thread(project, responses)
        stopper.start()
        stopper.join(30)
        stop_answered.set()
        worker.join(30)

        self.assertEqual((responses[0].data["stopped"], responses[0].data["finishing"]), (0, 1))
        self.assert_one_won(project, clip, True, responses[0])

    def test_the_stop_waits_for_an_open_claim_and_finds_the_clip_rendering(self):
        """
        True overlap: the worker's claim transaction is open, with the clip's row
        locked and RENDERING not committed yet. The stop blocks on that row, and
        when the claim commits it reads RENDERING: nothing stopped, nothing returned.
        Without the row locks (or the DRAFT guard of its update) it would fail a
        clip that is rendering.
        """
        project, clip = self.one_queued_clip()
        holding, release = threading.Event(), threading.Event()
        token = uuid.uuid4()

        def claim_slowly():
            # _claim_clip_for_render, held open before its commit.
            try:
                with transaction.atomic():
                    VideoClip.objects.select_for_update().filter(pk=clip.pk, status=DRAFT).first()
                    VideoClip.objects.filter(pk=clip.pk).update(
                        status=RENDERING, render_claim_token=token, render_unfinished_starts=1,
                    )
                    holding.set()
                    release.wait(20)
            finally:
                connection.close()

        worker = threading.Thread(target=claim_slowly)
        worker.start()
        self.assertTrue(holding.wait(20))
        responses = []
        stopper = self.stop_in_thread(project, responses)
        stopper.start()
        stopper.join(1.5)
        blocked = stopper.is_alive()
        release.set()
        worker.join(20)
        stopper.join(20)

        self.assertTrue(blocked, "the stop did not wait for the claim's row lock")
        self.assertEqual(responses[0].status_code, 200, responses[0].content[:300])
        self.assertEqual((responses[0].data["stopped"], responses[0].data["finishing"]), (0, 1))
        self.assertEqual(responses[0].data["refunded"], Decimal("0"))
        clip.refresh_from_db()
        self.assertEqual((clip.status, clip.render_claim_token), (RENDERING, token))
        self.assertEqual(self.clip_render(project).status, RESERVED)
        self.assertEqual(self.balances(), (Decimal("95.00"), Decimal("5.00")))

    def test_the_claim_waits_for_an_open_stop_and_finds_nothing(self):
        """
        True overlap: the stop's transaction is open after it marked the clip
        (held while it writes RENDER_STOPS_KEY). The worker's claim blocks on the
        clip's row, and when the stop commits it finds nothing to claim: nothing
        rendered, the reservation returned whole.
        """
        from apps.videos.tasks import ingestion

        project, clip = self.one_queued_clip()
        real = ingestion._metadata_with_render_stop
        marked, release = threading.Event(), threading.Event()
        rendered, responses = [], []

        def slow(*args, **kwargs):
            marked.set()
            release.wait(20)
            return real(*args, **kwargs)

        def work():
            try:
                with patch(RENDER_CLIP, side_effect=lambda *a, **k: rendered.append(a) or True):
                    render_clip_task.apply(args=[str(clip.pk)])
            finally:
                connection.close()

        with patch.object(ingestion, "_metadata_with_render_stop", side_effect=slow):
            stopper = self.stop_in_thread(project, responses)
            stopper.start()
            self.assertTrue(marked.wait(20))
            worker = threading.Thread(target=work)
            worker.start()
            worker.join(1.5)
            blocked = worker.is_alive()
            release.set()
            stopper.join(20)
            worker.join(20)

        self.assertTrue(blocked, "the claim did not wait for the stop's row lock")
        self.assertEqual(rendered, [])
        self.assert_one_won(project, clip, False, responses[0])

    def test_two_stops_at_the_same_time_return_the_reservation_once(self):
        project, clips = self.finished(statuses=(FAILED, FAILED))
        with patch(CLIP_DELAY):
            self.client.post(project_url(project, "rerender"), {}, format="json")
        barrier = threading.Barrier(2)
        responses = []

        threads = [self.stop_in_thread(project, responses, before=lambda: barrier.wait(10)) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)

        self.assertEqual(sorted(response.status_code for response in responses), [200, 409])
        done = next(response for response in responses if response.status_code == 200)
        self.assertEqual((done.data["stopped"], done.data["refunded"]), (2, Decimal("10.00")))
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))
        self.assertEqual(self.clip_render(project).status, REFUNDED)
