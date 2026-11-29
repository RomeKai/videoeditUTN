"""
Clip and render actions of apps/videos/views_clips.py (gap 11 of the screen
map; front/src/api/contracts/clips.ts and projects.ts): the clip itself (GET,
PATCH, DELETE), its paid render from the editor, the retry of a failed clip,
the paid rerender of every clip and the re-dispatch of a failed pipeline.

The money rules: a paid render reserves before anything changes and is
settled by the seconds delivered (CLIP_RENDER in tasks/ingestion.py), only
one render reservation of a project is open at a time, and a lost message is
brought back by recover_stuck_renders or settled by settle_stale_reservations.
"""

import threading
import uuid
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from kombu.exceptions import OperationalError
from rest_framework.test import APIClient, APITestCase, APITransactionTestCase

from apps.payments.models import SubscriptionPlan, Transaction, Wallet
from apps.payments.services.wallet_service import commit_partial_reservation, reserve_funds, rollback_reservation
from apps.users.models import Workspace, WorkspaceMember
from apps.videos.models import BrandKit, ClipPreview, ScheduledPost, VideoClip, VideoProject
from apps.videos.services.ai.pipeline_state import PipelineStage
from apps.videos.tasks import render_clip_task
from apps.videos.tasks.ingestion import (
    CLIP_RENDER, _reserve_auto_render, _run_ingestion, _whole_video_render_allowed,
)
from apps.videos.tasks.render_recovery import recover_stuck_renders_now
from apps.videos.tests.fakes import CapturedTaskFailures, FakeRedis
from apps.videos.tests.test_approve_per_clip import RENDER_CLIP, RESUME, fake_render
from apps.videos.tests.test_approved_segments_source import CLIP_DELAY, REDIS_CLIENT
from apps.videos.tests.test_ingestion_pipeline import fund_wallet

User = get_user_model()

DONE, FAILED, DRAFT, RENDERING = (
    VideoClip.Status.COMPLETED, VideoClip.Status.FAILED, VideoClip.Status.DRAFT, VideoClip.Status.RENDERING,
)
INGESTION_DELAY = "apps.videos.tasks.ingestion.process_initial_ingestion.delay"
DELETE_OBJECT = "apps.videos.services.storage_service.CloudflareR2Manager.delete_object"
RESERVED, CHARGED, REFUNDED = Transaction.Status.RESERVED, Transaction.Status.COMPLETED, Transaction.Status.FAILED


def clip_url(clip, action=None):
    return reverse("clip-detail" if action is None else f"clip-{action}", args=[clip.pk])


def project_url(project, action):
    return reverse(f"project-{action}", args=[project.pk])


class ClipActionsHarness:
    """A workspace with tokens and a finished project, as the review leaves one after its render."""

    def setUp(self):
        super().setUp()
        self.redis = FakeRedis()
        redis_patcher = patch(REDIS_CLIENT, return_value=self.redis)
        redis_patcher.start()
        self.addCleanup(redis_patcher.stop)
        self.user = User.objects.create_user(username="dueno", email="dueno@test.com", password="pw")
        self.workspace = Workspace.objects.create(name="Clips", owner=self.user)
        self.wallet = fund_wallet(self.workspace, "100.00")
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.client.credentials(HTTP_X_WORKSPACE_ID=str(self.workspace.pk))

    def finished(self, statuses=(DONE, FAILED), **fields):
        """
        An approved review rendered clip by clip: 10 s clips at 0, 20, 40...,
        delivered or failed as ``statuses``, the approval settled by what was
        delivered. The wallet is put back to 100 / 0 after.
        """
        stage = PipelineStage.PARTIAL if FAILED in statuses else PipelineStage.COMPLETED
        project = VideoProject.objects.create(
            workspace=self.workspace, uploaded_by=self.user, title="Entregado",
            source_file="videos/raw/source.mp4", original_r2_key="videos/1/original/source.mp4",
            status=stage, pipeline_stage=stage, add_subtitles=False,
            metadata={"duration": 120.0}, **fields,
        )
        clips = [
            VideoClip.objects.create(
                project=project, title=f"Clip {number}", start_time=number * 20, end_time=number * 20 + 10,
                status=status, s3_object_key=f"videos/old-{number}.mp4" if status == DONE else None,
            )
            for number, status in enumerate(statuses)
        ]
        approval = reserve_funds(self.wallet.id, Decimal("5.00") * len(clips))
        commit_partial_reservation(approval.id, Decimal("5.00") * statuses.count(DONE))
        VideoProject.objects.filter(pk=project.pk).update(metadata={
            **project.metadata,
            "render_reservation_id": str(approval.id),
            "render_clip_ids": [str(clip.pk) for clip in clips],
            "render_seconds": 10.0 * len(clips),
        })
        fund_wallet(self.workspace, "100.00")
        project.refresh_from_db()
        return project, clips

    def whole_video(self, clip_status=DONE, stage=PipelineStage.COMPLETED, creation=CHARGED):
        """A single_edit priced for its 30 s at creation, delivered and charged (or as asked)."""
        status = {PipelineStage.COMPLETED: VideoProject.Status.COMPLETED, PipelineStage.PARTIAL: VideoProject.Status.PARTIAL,
                  PipelineStage.FAILED: VideoProject.Status.FAILED}[stage]
        creation_txn = reserve_funds(self.wallet.id, Decimal("15.00"))
        if creation == CHARGED:
            commit_partial_reservation(creation_txn.id, Decimal("15.00"))
        elif creation == REFUNDED:
            rollback_reservation(creation_txn.id)
        project = VideoProject.objects.create(
            workspace=self.workspace, uploaded_by=self.user, title="Video completo",
            source_file="videos/raw/whole.mp4", project_type=VideoProject.Type.SINGLE_EDIT,
            status=status, pipeline_stage=stage, add_subtitles=False,
            metadata={"priced_duration_s": 30, "duration": 30.0, "reservation_id": str(creation_txn.id)},
        )
        clip = None
        if clip_status is not None:
            clip = VideoClip.objects.create(
                project=project, title="Video completo", start_time=0, end_time=30, status=clip_status,
                s3_object_key="videos/whole-old.mp4" if clip_status == DONE else None,
            )
        fund_wallet(self.workspace, "100.00")
        self.creation = creation_txn
        return project, clip

    def auto_render_not_paid(self):
        """
        "Renderizar sin revisar" re-dispatched without tokens for it
        (AutoRenderNotPaid): failed at render_dispatched with three DRAFT 10 s
        clips, its auto-render settled.
        """
        auto = reserve_funds(self.wallet.id, Decimal("15.00"))
        rollback_reservation(auto.id)
        project = VideoProject.objects.create(
            workspace=self.workspace, uploaded_by=self.user, title="Automático", source_file="videos/raw/a.mp4",
            status=VideoProject.Status.FAILED, pipeline_stage=PipelineStage.FAILED, add_subtitles=False,
            auto_render_bypass=True, pipeline_error_code="AutoRenderNotPaid",
            pipeline_stage_status={name: "completed" for name in (
                "audio_extracted", "transcribed", "moderated", "clips_selected", "render_dispatched")},
            metadata={"duration": 120.0},
        )
        clips = [
            VideoClip.objects.create(project=project, title=f"Auto {n}", start_time=n * 20, end_time=n * 20 + 10)
            for n in range(3)
        ]
        VideoProject.objects.filter(pk=project.pk).update(metadata={
            **project.metadata, "auto_render_reservation_id": str(auto.id),
            "auto_render_clip_ids": [str(clip.pk) for clip in clips], "auto_render_seconds": 30.0,
        })
        fund_wallet(self.workspace, "100.00")
        project.refresh_from_db()
        return project, clips

    def post(self, url, data=None, execute=True):
        """Posts; returns (response, render_clip_task.delay)."""
        with patch(CLIP_DELAY) as delay, self.captureOnCommitCallbacks(execute=execute):
            response = self.client.post(url, data or {}, format="json")
        return response, delay

    def balances(self):
        self.wallet.refresh_from_db()
        return self.wallet.available_balance, self.wallet.reserved_balance

    def clip_render(self, project):
        project.refresh_from_db()
        return Transaction.objects.get(pk=project.metadata[CLIP_RENDER.reservation_key])

    def render_with(self, clip, side_effect=fake_render):
        with patch(RENDER_CLIP, side_effect=side_effect):
            return render_clip_task.apply(args=[str(clip.pk)])

    def member(self, role, name):
        user = User.objects.create_user(username=name, email=f"{name}@test.com", password="pw")
        WorkspaceMember.objects.create(
            workspace=self.workspace, user=user, role=role, status=WorkspaceMember.Status.ACTIVE,
        )
        client = APIClient()
        client.force_authenticate(user=user)
        client.credentials(HTTP_X_WORKSPACE_ID=str(self.workspace.pk))
        return client


# --- The clip ------------------------------------------------------------------

class ClipDetailTests(ClipActionsHarness, APITestCase):
    def test_a_clip_is_read_as_the_project_sends_it(self):
        _project, (clip, _failed) = self.finished()

        response = self.client.get(clip_url(clip))

        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertEqual(response.data["id"], str(clip.pk))
        self.assertEqual(response.data["status"], DONE)
        self.assertNotIn("render_claim_token", response.data)
        self.assertEqual(response.data["layers"], [])

    def test_the_title_and_the_trim_change_and_the_old_previews_go(self):
        _project, (clip, _failed) = self.finished()
        ClipPreview.objects.create(clip=clip, expires_at=timezone.now() + timedelta(hours=1), storage_key="previews/a.mp4")

        with patch(DELETE_OBJECT) as delete, self.captureOnCommitCallbacks(execute=True):
            response = self.client.patch(
                clip_url(clip), {"title": "  Nuevo título ", "start_time": 2, "end_time": 9.5}, format="json",
            )

        self.assertEqual(response.status_code, 200, response.content[:300])
        clip.refresh_from_db()
        self.assertEqual((clip.title, clip.start_time, clip.end_time), ("Nuevo título", 2.0, 9.5))
        self.assertEqual(clip.status, DONE)  # saving never renders
        self.assertFalse(ClipPreview.objects.filter(clip=clip).exists())
        delete.assert_called_once_with("previews/a.mp4")
        self.assertFalse(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).exists())

    def test_only_the_title_keeps_the_previews(self):
        _project, (clip, _failed) = self.finished()
        ClipPreview.objects.create(clip=clip, expires_at=timezone.now() + timedelta(hours=1))

        response = self.client.patch(clip_url(clip), {"title": "Otro"}, format="json")

        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertTrue(ClipPreview.objects.filter(clip=clip).exists())

    def test_an_invalid_trim_is_a_400_on_the_field(self):
        _project, (clip, _failed) = self.finished()
        cases = [
            ({"start_time": 8, "end_time": 8}, "end_time", "El fin tiene que ser mayor que el inicio."),
            ({"end_time": 121}, "end_time", "El recorte se pasa del final del video."),
            ({"start_time": -1}, "start_time", "El inicio no puede ser negativo."),
            ({"title": ""}, "title", "Poné un título para el clip."),
            ({"end_time": "mucho"}, "end_time", "Tiene que ser un número."),
        ]
        for body, field, message in cases:
            with self.subTest(body=body):
                response = self.client.patch(clip_url(clip), body, format="json")
                self.assertEqual(response.status_code, 400, response.content[:300])
                self.assertEqual(response.data[field], [message])
        clip.refresh_from_db()
        self.assertEqual((clip.title, clip.start_time, clip.end_time), ("Clip 0", 0.0, 10.0))

    @override_settings(RENDER_CLIP_SOFT_TIME_LIMIT=40, RENDER_CLIP_SECONDS_PER_SECOND=4)
    def test_a_trim_longer_than_a_render_allows_is_refused(self):
        _project, (clip, _failed) = self.finished()

        response = self.client.patch(clip_url(clip), {"end_time": 10.5}, format="json")

        self.assertEqual(response.status_code, 400, response.content[:300])
        self.assertEqual(response.data["end_time"], ["El clip puede durar hasta 10 segundos."])

    def test_while_the_project_renders_only_the_title_changes(self):
        project, (clip, _failed) = self.finished()
        VideoProject.objects.filter(pk=project.pk).update(status=VideoProject.Status.RENDERING)

        trim = self.client.patch(clip_url(clip), {"start_time": 1}, format="json")
        title = self.client.patch(clip_url(clip), {"title": "Mientras renderiza"}, format="json")

        self.assertEqual(trim.status_code, 409, trim.content[:300])
        self.assertEqual(trim.data["code"], "project_rendering")
        self.assertEqual(title.status_code, 200, title.content[:300])
        clip.refresh_from_db()
        self.assertEqual((clip.title, clip.start_time), ("Mientras renderiza", 0.0))

    def test_while_the_pipeline_processes_the_trim_cannot_change(self):
        project, (clip, _failed) = self.finished()
        VideoProject.objects.filter(pk=project.pk).update(status=VideoProject.Status.INGESTING)

        response = self.client.patch(clip_url(clip), {"end_time": 9}, format="json")

        self.assertEqual(response.status_code, 409, response.content[:300])
        self.assertEqual(response.data["code"], "project_processing")

    def test_a_clip_in_review_can_be_trimmed(self):
        project, (clip,) = self.finished(statuses=(DONE,))
        VideoProject.objects.filter(pk=project.pk).update(
            status=VideoProject.Status.AWAITING_APPROVAL, pipeline_stage=PipelineStage.CLIPS_SELECTED, metadata={},
        )
        VideoClip.objects.filter(pk=clip.pk).update(status=DRAFT)

        response = self.client.patch(clip_url(clip), {"end_time": 8}, format="json")

        self.assertEqual(response.status_code, 200, response.content[:300])

    def test_delete_takes_the_clip_its_posts_and_its_files(self):
        _project, (clip, _failed) = self.finished()
        ScheduledPost.objects.create(video_clip=clip, platform="TIKTOK", publish_at=timezone.now() + timedelta(days=1),
                                     status=ScheduledPost.Status.SCHEDULED)
        ClipPreview.objects.create(clip=clip, expires_at=timezone.now() + timedelta(hours=1), storage_key="previews/b.mp4")

        with patch(DELETE_OBJECT) as delete, self.captureOnCommitCallbacks(execute=True):
            response = self.client.delete(clip_url(clip))

        self.assertEqual(response.status_code, 204, response.content[:300])
        self.assertFalse(VideoClip.objects.filter(pk=clip.pk).exists())
        self.assertFalse(ScheduledPost.objects.filter(video_clip_id=clip.pk).exists())
        self.assertEqual(sorted(call.args[0] for call in delete.call_args_list), ["previews/b.mp4", "videos/old-0.mp4"])

    def test_delete_during_a_render_is_refused(self):
        project, (clip, failed) = self.finished()
        self.post(clip_url(failed, "retry"))  # the project renders the failed clip again

        response = self.client.delete(clip_url(clip))
        rendering = self.client.delete(clip_url(failed))

        self.assertEqual((response.status_code, rendering.status_code), (409, 409))
        self.assertEqual(response.data["code"], "project_rendering")
        self.assertTrue(VideoClip.objects.filter(pk__in=[clip.pk, failed.pk]).count() == 2)
        # The settle still counts the delivered clip it would have removed.
        self.assertEqual(self.clip_render(project).status, RESERVED)

    def test_delete_waits_for_a_post_being_uploaded(self):
        _project, (clip, _failed) = self.finished()
        ScheduledPost.objects.create(video_clip=clip, platform="TIKTOK", publish_at=timezone.now(),
                                     status=ScheduledPost.Status.PROCESSING)

        response = self.client.delete(clip_url(clip))

        self.assertEqual(response.status_code, 409, response.content[:300])
        self.assertEqual(response.data["code"], "post_processing")


class RolesAndWorkspaceTests(ClipActionsHarness, APITestCase):
    def setUp(self):
        super().setUp()
        # Members take seats (check_seat_limit): a plan with room for the ones these tests add.
        plan = SubscriptionPlan.objects.create(
            name="Equipo de prueba", max_members=5, max_resolution="720p", max_video_duration_seconds=600,
        )
        Workspace.objects.filter(pk=self.workspace.pk).update(subscription_plan=plan)
        self.workspace.refresh_from_db()

    def test_a_viewer_reads_and_cannot_write_or_spend(self):
        project, (clip, failed) = self.finished()
        viewer = self.member(WorkspaceMember.Role.VIEWER, "lector")

        self.assertEqual(viewer.get(clip_url(clip)).status_code, 200)
        with patch(CLIP_DELAY) as delay, patch(INGESTION_DELAY) as ingestion:
            responses = [
                viewer.patch(clip_url(clip), {"title": "x"}, format="json"),
                viewer.delete(clip_url(clip)),
                viewer.post(clip_url(clip, "render")),
                viewer.post(clip_url(failed, "retry")),
                viewer.post(project_url(project, "rerender"), {}, format="json"),
                viewer.post(project_url(project, "redispatch")),
            ]
        self.assertEqual([response.status_code for response in responses], [403] * 6)
        delay.assert_not_called()
        ingestion.assert_not_called()
        self.assertFalse(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).exists())
        clip.refresh_from_db()
        self.assertEqual(clip.title, "Clip 0")

    def test_an_editor_renders_but_only_owner_and_admin_redispatch(self):
        project, (clip, _failed) = self.finished()
        # Failed after its clips were selected: it resumes free.
        VideoProject.objects.filter(pk=project.pk).update(
            status=VideoProject.Status.FAILED, pipeline_stage=PipelineStage.FAILED,
            pipeline_stage_status={name: "completed" for name in (
                "audio_extracted", "transcribed", "moderated", "clips_selected")},
        )
        editor = self.member(WorkspaceMember.Role.EDITOR, "editor")
        admin = self.member(WorkspaceMember.Role.ADMIN, "admin")

        with patch(INGESTION_DELAY):
            refused = editor.post(project_url(project, "redispatch"))
            allowed = admin.post(project_url(project, "redispatch"))
        self.assertEqual(refused.status_code, 403, refused.content[:300])
        self.assertEqual(refused.data["detail"], "Solo el dueño o un admin del espacio pueden hacer esto. Pedile acceso a un admin.")
        self.assertEqual(allowed.status_code, 202, allowed.content[:300])

        VideoProject.objects.filter(pk=project.pk).update(status=VideoProject.Status.COMPLETED, pipeline_stage=PipelineStage.COMPLETED)
        with patch(CLIP_DELAY), self.captureOnCommitCallbacks(execute=True):
            rendered = editor.post(clip_url(clip, "render"))
        self.assertEqual(rendered.status_code, 202, rendered.content[:300])

    def test_another_workspace_gets_a_404_for_everything(self):
        _project, (clip, failed) = self.finished()
        stranger = User.objects.create_user(username="otro", email="otro@test.com", password="pw")
        other = Workspace.objects.create(name="Ajeno", owner=stranger)
        fund_wallet(other, "100.00")
        client = APIClient()
        client.force_authenticate(user=stranger)
        client.credentials(HTTP_X_WORKSPACE_ID=str(other.pk))
        project = clip.project

        with patch(CLIP_DELAY) as delay, patch(INGESTION_DELAY):
            responses = [
                client.get(clip_url(clip)),
                client.patch(clip_url(clip), {"title": "x"}, format="json"),
                client.delete(clip_url(clip)),
                client.post(clip_url(clip, "render")),
                client.post(clip_url(failed, "retry")),
                client.post(project_url(project, "rerender"), {}, format="json"),
                client.post(project_url(project, "redispatch")),
            ]
        self.assertEqual([response.status_code for response in responses], [404] * 7)
        delay.assert_not_called()
        self.assertTrue(VideoClip.objects.filter(pk=clip.pk, title="Clip 0").exists())


# --- Paid renders: clips/:id/render/, clips/:id/retry/, projects/:id/rerender/ ---

class ClipRenderTests(CapturedTaskFailures, ClipActionsHarness, APITestCase):
    def test_it_reserves_reopens_the_project_and_queues_after_the_commit(self):
        project, (clip, _failed) = self.finished()

        with patch(CLIP_DELAY) as delay:
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                response = self.client.post(clip_url(clip, "render"))
            delay.assert_not_called()
            for callback in callbacks:
                callback()

        self.assertEqual(response.status_code, 202, response.content[:300])
        self.assertEqual(response.data["message"], "Render encolado.")
        self.assertEqual(response.data["final_cost"], Decimal("5.00"))  # 10 s at 720p
        delay.assert_called_once_with(str(clip.pk))
        project.refresh_from_db()
        self.assertEqual((project.status, project.pipeline_stage), (VideoProject.Status.RENDERING, PipelineStage.RENDER_DISPATCHED))
        self.assertEqual(project.metadata[CLIP_RENDER.clip_ids_key], [str(clip.pk)])
        self.assertEqual(project.metadata[CLIP_RENDER.seconds_key], 10.0)
        txn = self.clip_render(project)
        self.assertEqual((str(txn.pk), txn.status, txn.amount), (str(response.data["transaction_id"]), RESERVED, Decimal("5.00")))
        clip.refresh_from_db()
        self.assertEqual(clip.status, DRAFT)
        self.assertEqual(self.balances(), (Decimal("95.00"), Decimal("5.00")))

    def test_a_delivered_render_is_charged_once(self):
        project, (clip, _failed) = self.finished()
        self.post(clip_url(clip, "render"))

        with patch(DELETE_OBJECT) as delete:
            self.render_with(clip)

        project.refresh_from_db()
        # The approval's failed clip still failed: partial, as before.
        self.assertEqual((project.pipeline_stage, project.status), (PipelineStage.PARTIAL, VideoProject.Status.PARTIAL))
        txn = self.clip_render(project)
        self.assertEqual((txn.status, txn.amount), (CHARGED, Decimal("5.00")))
        self.assertEqual(self.balances(), (Decimal("95.00"), Decimal("0")))
        delete.assert_called_once_with("videos/old-0.mp4")  # the old render is not orphaned
        # The approval was settled before: never charged again.
        self.assertEqual(Transaction.objects.get(pk=project.metadata["render_reservation_id"]).amount, Decimal("5.00"))

    def test_a_render_that_fails_for_good_is_refunded_and_the_clip_kept_as_it_was(self):
        project, (clip, _failed) = self.finished()
        self.post(clip_url(clip, "render"))

        with patch(DELETE_OBJECT) as delete:
            result = self.render_with(clip, side_effect=RuntimeError("bad encode"))

        self.assertTrue(result.failed())
        project.refresh_from_db()
        self.assertEqual(project.pipeline_stage, PipelineStage.PARTIAL)
        self.assertEqual(self.clip_render(project).status, REFUNDED)
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))
        # The user's delivered clip, with its old file: never shown as failed.
        clip.refresh_from_db()
        self.assertEqual((clip.status, clip.s3_object_key), (DONE, "videos/old-0.mp4"))
        delete.assert_not_called()

    def test_a_new_render_of_a_published_clip_keeps_it_published(self):
        project, (clip, _failed) = self.finished()
        VideoClip.objects.filter(pk=clip.pk).update(status=VideoClip.Status.PUBLISHED)
        self.post(clip_url(clip, "render"))
        self.render_with(clip, side_effect=RuntimeError("bad encode"))
        clip.refresh_from_db()
        self.assertEqual((clip.status, clip.s3_object_key), (VideoClip.Status.PUBLISHED, "videos/old-0.mp4"))
        self.assertEqual(self.clip_render(project).status, REFUNDED)

        self.post(clip_url(clip, "render"))
        with patch(DELETE_OBJECT):
            self.render_with(clip)

        clip.refresh_from_db()
        self.assertEqual((clip.status, clip.s3_object_key), (VideoClip.Status.PUBLISHED, f"videos/{clip.pk}.mp4"))
        txn = self.clip_render(project)
        self.assertEqual((txn.status, txn.amount), (CHARGED, Decimal("5.00")))

    def test_without_balance_nothing_changes(self):
        project, (clip, _failed) = self.finished()
        Wallet.objects.filter(pk=self.wallet.pk).update(available_balance=Decimal("4.99"))

        response, delay = self.post(clip_url(clip, "render"))

        self.assertEqual(response.status_code, 402, response.content[:300])
        self.assertEqual(response.data, {"error": "Saldo insuficiente para reservar los tokens.", "required": Decimal("5.00")})
        delay.assert_not_called()
        self.assert_untouched(project, clip)

    def assert_untouched(self, project, clip, status=DONE):
        project.refresh_from_db()
        clip.refresh_from_db()
        self.assertEqual(project.pipeline_stage, PipelineStage.PARTIAL)
        self.assertNotIn(CLIP_RENDER.reservation_key, project.metadata)
        self.assertEqual(clip.status, status)
        self.assertFalse(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).exists())

    def test_over_the_plan_it_is_a_403_with_its_code(self):
        project, (clip, _failed) = self.finished()
        plan = SubscriptionPlan.objects.create(name="Chico", max_resolution="720p", max_video_duration_seconds=8)
        Workspace.objects.filter(pk=self.workspace.pk).update(subscription_plan=plan)

        duration, _delay = self.post(clip_url(clip, "render"))
        VideoProject.objects.filter(pk=project.pk).update(metadata={**project.metadata, "render_resolution": "1080p"})
        resolution, _delay = self.post(clip_url(clip, "render"))

        self.assertEqual((duration.status_code, duration.data["code"], duration.data["limit"]), (403, "duration", 8))
        self.assertEqual((resolution.status_code, resolution.data["code"]), (403, "resolution"))
        self.assertEqual(resolution.data["error"], "Tu plan Chico renderiza hasta 720p y este proyecto es 1080p.")
        self.assert_untouched(project, clip)

    @override_settings(RENDER_CLIP_SOFT_TIME_LIMIT=36, RENDER_CLIP_SECONDS_PER_SECOND=4)
    def test_a_clip_too_long_to_render_is_refused_before_reserving(self):
        project, (clip, _failed) = self.finished()

        response, _delay = self.post(clip_url(clip, "render"))

        self.assertEqual(response.status_code, 400, response.content[:300])
        self.assert_untouched(project, clip)

    def test_a_clip_of_a_review_renders_with_its_approval(self):
        project, (clip,) = self.finished(statuses=(DONE,))
        VideoProject.objects.filter(pk=project.pk).update(
            status=VideoProject.Status.AWAITING_APPROVAL, pipeline_stage=PipelineStage.CLIPS_SELECTED, metadata={},
        )
        VideoClip.objects.filter(pk=clip.pk).update(status=DRAFT)

        response, delay = self.post(clip_url(clip, "render"))

        self.assertEqual((response.status_code, response.data["code"]), (409, "awaiting_approval"))
        delay.assert_not_called()
        self.assertFalse(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).exists())

    def test_while_the_pipeline_processes_it_is_refused(self):
        project, (clip, _failed) = self.finished()
        VideoProject.objects.filter(pk=project.pk).update(status=VideoProject.Status.INGESTING)

        response, _delay = self.post(clip_url(clip, "render"))

        self.assertEqual((response.status_code, response.data["code"]), (409, "project_processing"))

    def test_a_second_click_gets_a_409_and_never_a_second_charge(self):
        project, (clip, failed) = self.finished()
        first, _delay = self.post(clip_url(clip, "render"))

        again, delay = self.post(clip_url(clip, "render"))
        other, _delay = self.post(clip_url(failed, "render"))

        self.assertEqual(first.status_code, 202)
        self.assertEqual((again.status_code, again.data["code"]), (409, "clip_rendering"))
        self.assertEqual((other.status_code, other.data["code"]), (409, "project_rendering"))
        delay.assert_not_called()
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).count(), 1)

    def test_a_leftover_reservation_is_settled_first_by_what_it_had_delivered(self):
        # The approval's settle never ran (a worker died after the close).
        project, (clip, _failed) = self.finished()
        approval = reserve_funds(self.wallet.id, Decimal("10.00"))
        VideoProject.objects.filter(pk=project.pk).update(metadata={**project.metadata, "render_reservation_id": str(approval.id)})

        response, _delay = self.post(clip_url(clip, "render"))

        self.assertEqual(response.status_code, 202, response.content[:300])
        approval.refresh_from_db()
        # Its delivered clip, as it was before this render reset it: charged once.
        self.assertEqual((approval.status, approval.amount), (CHARGED, Decimal("5.00")))
        self.assertEqual(self.clip_render(project).status, RESERVED)

    def test_a_reservation_that_cannot_be_settled_yet_blocks_a_new_one(self):
        project, (clip, _failed) = self.finished()
        approval = reserve_funds(self.wallet.id, Decimal("10.00"))
        VideoProject.objects.filter(pk=project.pk).update(metadata={**project.metadata, "render_reservation_id": str(approval.id)})

        with patch("apps.videos.tasks.finalize_project_render"):
            response, delay = self.post(clip_url(clip, "render"))

        self.assertEqual((response.status_code, response.data["code"]), (409, "render_unsettled"))
        delay.assert_not_called()
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).count(), 1)

    def test_a_failed_project_renders_its_clip_and_is_closed_again(self):
        project, (clip, _failed) = self.finished()
        VideoProject.objects.filter(pk=project.pk).update(
            status=VideoProject.Status.FAILED, pipeline_stage=PipelineStage.FAILED, pipeline_error_code="OperationalError",
        )

        response, _delay = self.post(clip_url(clip, "render"))
        self.render_with(clip)

        self.assertEqual(response.status_code, 202, response.content[:300])
        project.refresh_from_db()
        self.assertEqual((project.pipeline_stage, project.pipeline_error_code), (PipelineStage.PARTIAL, ""))
        self.assertEqual(self.clip_render(project).status, CHARGED)

    def test_drafts_an_earlier_render_left_never_hold_the_new_one_open(self):
        # A failed project: one approved clip never rendered, its approval settled.
        project, (clip, left) = self.finished(statuses=(DONE, FAILED))
        VideoClip.objects.filter(pk=left.pk).update(status=DRAFT)
        VideoProject.objects.filter(pk=project.pk).update(
            status=VideoProject.Status.FAILED, pipeline_stage=PipelineStage.FAILED,
        )
        self.post(clip_url(clip, "render"))

        with patch(CLIP_DELAY) as delay:
            _run_ingestion(project.pk, attempt=1)  # a resume queues only what this render pays for
        delay.assert_called_once_with(str(clip.pk))
        self.render_with(clip)

        project.refresh_from_db()
        # Closed, never left open; partial: a clip of it was never delivered.
        self.assertEqual(project.pipeline_stage, PipelineStage.PARTIAL)
        self.assertEqual(self.clip_render(project).status, CHARGED)
        left.refresh_from_db()
        self.assertEqual(left.status, DRAFT)  # not failed as unpaid either

    def test_the_drafts_a_failed_auto_render_left_stay_renderable(self):
        # The auto-render could not be paid on a re-dispatch: three drafts left.
        project, clips = self.auto_render_not_paid()

        response, _delay = self.post(clip_url(clips[0], "render"))
        self.render_with(clips[0])

        self.assertEqual(response.status_code, 202, response.content[:300])
        project.refresh_from_db()
        self.assertEqual((project.pipeline_stage, project.status), (PipelineStage.PARTIAL, VideoProject.Status.PARTIAL))
        self.assertEqual(self.clip_render(project).status, CHARGED)
        # Every clip can still be rendered: one by one, or all with a rerender.
        rerender, delay = self.post(project_url(project, "rerender"))
        self.assertEqual(rerender.status_code, 202, rerender.content[:300])
        self.assertEqual(rerender.data["final_cost"], Decimal("15.00"))  # the three of them
        self.assertEqual(sorted(call.args[0] for call in delay.call_args_list), sorted(str(clip.pk) for clip in clips))

    def test_the_trim_cannot_change_under_the_render(self):
        project, (clip, _failed) = self.finished()
        self.post(clip_url(clip, "render"))

        response = self.client.patch(clip_url(clip), {"end_time": 9}, format="json")

        self.assertEqual((response.status_code, response.data["code"]), (409, "project_rendering"))
        self.assertEqual(self.clip_render(project).amount, Decimal("5.00"))
        clip.refresh_from_db()
        self.assertEqual(clip.end_time, 10.0)


class ClipRetryTests(CapturedTaskFailures, ClipActionsHarness, APITestCase):
    def test_a_failed_clip_is_paid_once_in_all(self):
        project, (_clip, failed) = self.finished()

        response, delay = self.post(clip_url(failed, "retry"))

        self.assertEqual(response.status_code, 202, response.content[:300])
        self.assertEqual((response.data["id"], response.data["status"]), (str(failed.pk), DRAFT))
        self.assertEqual(response.data["final_cost"], Decimal("5.00"))
        delay.assert_called_once_with(str(failed.pk))
        self.render_with(failed)

        project.refresh_from_db()
        self.assertEqual((project.pipeline_stage, project.status), (PipelineStage.COMPLETED, VideoProject.Status.COMPLETED))
        retry = self.clip_render(project)
        self.assertEqual((retry.status, retry.amount), (CHARGED, Decimal("5.00")))
        # The approval charged its delivered half; with the retry, both clips paid once each.
        approval = Transaction.objects.get(pk=project.metadata["render_reservation_id"])
        self.assertEqual(approval.amount + retry.amount, Decimal("10.00"))

    def test_only_a_failed_clip_is_retried(self):
        _project, (clip, _failed) = self.finished()

        response, delay = self.post(clip_url(clip, "retry"))

        self.assertEqual((response.status_code, response.data["code"]), (409, "not_failed"))
        self.assertEqual(response.data["error"], "El clip no está en error.")
        delay.assert_not_called()

    def test_a_retry_while_the_project_renders_is_refused(self):
        _project, (_clip, failed, third) = self.finished(statuses=(DONE, FAILED, DONE))
        self.post(clip_url(third, "render"))

        response, delay = self.post(clip_url(failed, "retry"))

        self.assertEqual((response.status_code, response.data["code"]), (409, "project_rendering"))
        delay.assert_not_called()
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).count(), 1)
        failed.refresh_from_db()
        self.assertEqual(failed.status, FAILED)

    def test_the_second_click_of_a_double_click_is_told_the_clip_renders(self):
        _project, (_clip, failed) = self.finished()
        first, _delay = self.post(clip_url(failed, "retry"))

        again, delay = self.post(clip_url(failed, "retry"))

        self.assertEqual(first.status_code, 202, first.content[:300])
        self.assertEqual(
            (again.status_code, again.data["code"], again.data["error"]),
            (409, "clip_rendering", "El clip ya se está renderizando."),
        )
        delay.assert_not_called()
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).count(), 1)

        # Once its worker took it, too; once delivered, it is just not failed.
        during = []

        def render_and_click(clip_id, claim_token=None):
            during.append(self.post(clip_url(failed, "retry"))[0])
            return fake_render(clip_id, claim_token)

        self.render_with(failed, side_effect=render_and_click)
        after, _delay = self.post(clip_url(failed, "retry"))

        self.assertEqual([(response.status_code, response.data["code"]) for response in during], [(409, "clip_rendering")])
        self.assertEqual((after.status_code, after.data["code"]), (409, "not_failed"))
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).count(), 0)

    def test_a_clip_outside_the_open_render_is_still_not_failed(self):
        # The project renders a retried clip. A delivered clip, a suggestion and
        # a draft that the settled approval never delivered are not in it.
        project, (clip, failed, left) = self.finished(statuses=(DONE, FAILED, FAILED))
        VideoClip.objects.filter(pk=left.pk).update(status=DRAFT)
        suggestion = VideoClip.objects.create(project=project, title="Sugerido", start_time=80, end_time=90)
        self.post(clip_url(failed, "retry"))

        for other in (clip, suggestion, left):
            with self.subTest(other.title):
                response, delay = self.post(clip_url(other, "retry"))
                self.assertEqual((response.status_code, response.data["code"]), (409, "not_failed"))
                delay.assert_not_called()
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).count(), 1)


class RenderQueuedTests(CapturedTaskFailures, ClipActionsHarness, APITestCase):
    """
    ``render_queued`` (VideoClipSerializer): a paid render puts its clips back
    to DRAFT until a worker takes them. The API tells such a draft from a
    suggestion, by the rule the worker claims by (``_whole_video_render_allowed``).
    """

    def clips_of(self, project):
        response = self.client.get(reverse("project-detail", args=[project.pk]))
        self.assertEqual(response.status_code, 200, response.content[:300])
        return {clip["id"]: (clip["status"], clip["render_queued"]) for clip in response.data["clips"]}

    def assert_queued(self, project, expected):
        """``expected``: {clip: render_queued}. For a draft, the worker would take it exactly then."""
        project.refresh_from_db()
        clips = self.clips_of(project)
        self.assertEqual({pk: queued for pk, (_status, queued) in clips.items()}, {str(c.pk): q for c, q in expected.items()})
        for clip, queued in expected.items():
            if clips[str(clip.pk)][0] == DRAFT:
                at_dispatch = project.pipeline_stage == PipelineStage.RENDER_DISPATCHED
                self.assertEqual(queued, at_dispatch and _whole_video_render_allowed(project.pk, clip_id=clip.pk), clip.title)

    def test_a_retried_clip_is_queued_until_its_worker_takes_it_and_a_suggestion_never(self):
        project, (clip, failed) = self.finished()
        suggestion = VideoClip.objects.create(project=project, title="Sugerido", start_time=60, end_time=70)
        self.assert_queued(project, {clip: False, failed: False, suggestion: False})

        response, _delay = self.post(clip_url(failed, "retry"))

        self.assertEqual(response.status_code, 202, response.content[:300])
        self.assertEqual((response.data["status"], response.data["render_queued"]), (DRAFT, True))
        self.assertTrue(self.client.get(clip_url(failed)).data["render_queued"])
        self.assertEqual(self.clips_of(project)[str(suggestion.pk)], (DRAFT, False))
        self.assert_queued(project, {clip: False, failed: True, suggestion: False})

        seen = []

        def render_and_look(clip_id, claim_token=None):
            seen.append(self.client.get(clip_url(failed)).data)
            return fake_render(clip_id, claim_token)

        self.render_with(failed, side_effect=render_and_look)

        # Taken by the worker: its status says it renders.
        self.assertEqual([(data["status"], data["render_queued"]) for data in seen], [(RENDERING, False)])
        self.assert_queued(project, {clip: False, failed: False, suggestion: False})

    def test_a_render_from_the_editor_and_a_rerender_queue_their_clips(self):
        project, (clip, failed) = self.finished(statuses=(DONE, FAILED))
        self.post(clip_url(clip, "render"))
        self.assert_queued(project, {clip: True, failed: False})
        self.render_with(clip)

        self.post(project_url(project, "rerender"))

        self.assert_queued(project, {clip: True, failed: True})

    def test_a_draft_a_settled_render_left_is_not_queued(self):
        project, (clip, left) = self.finished(statuses=(DONE, FAILED))
        VideoClip.objects.filter(pk=left.pk).update(status=DRAFT)  # the settled approval never delivered it

        self.post(clip_url(clip, "render"))

        self.assert_queued(project, {clip: True, left: False})

    def test_a_render_that_is_refunded_queues_nothing(self):
        project, (clip, failed) = self.finished(statuses=(DONE, FAILED))
        self.post(clip_url(clip, "render"))
        rollback_reservation(self.clip_render(project).pk)  # settled while the project still reads rendering

        self.assert_queued(project, {clip: False, failed: False})

    def test_a_whole_video_is_queued_by_its_creation_and_by_a_rerender(self):
        project, clip = self.whole_video(clip_status=DRAFT, creation=RESERVED)
        VideoProject.objects.filter(pk=project.pk).update(
            status=VideoProject.Status.RENDERING, pipeline_stage=PipelineStage.RENDER_DISPATCHED,
        )
        self.assert_queued(project, {clip: True})
        VideoProject.objects.filter(pk=project.pk).update(pipeline_stage=PipelineStage.CLIPS_SELECTED)
        self.assert_queued(project, {clip: False})  # not dispatched yet

        delivered, delivered_clip = self.whole_video()
        self.post(project_url(delivered, "rerender"))
        self.assert_queued(delivered, {delivered_clip: True})

    def test_an_approval_queues_what_it_approved_and_a_render_from_before_them_every_draft(self):
        project, (approved, suggestion) = self.finished(statuses=(DRAFT, DRAFT))
        approval = reserve_funds(self.wallet.id, Decimal("5.00"))
        VideoProject.objects.filter(pk=project.pk).update(
            status=VideoProject.Status.RENDERING, pipeline_stage=PipelineStage.RENDER_DISPATCHED,
            metadata={**project.metadata, "render_reservation_id": str(approval.pk), "render_clip_ids": [str(approved.pk)]},
        )
        self.assert_queued(project, {approved: True, suggestion: False})

        VideoProject.objects.filter(pk=project.pk).update(metadata={"duration": 120.0})
        self.assert_queued(project, {approved: True, suggestion: True})

    def test_one_query_for_every_rendering_project_of_the_list_whatever_their_clips(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        rendering = []
        for _ in range(2):
            project, clips = self.auto_render_not_paid()
            response, _delay = self.post(project_url(project, "rerender"))
            self.assertEqual(response.status_code, 202, response.content[:300])
            rendering.append(clips)
        self.finished()  # ended: nothing to read

        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("project-list"))

        self.assertEqual(response.status_code, 200)
        queued = [clip["render_queued"] for project in response.data["results"] for clip in project["clips"] if clip["status"] == DRAFT]
        self.assertEqual(queued, [True] * 6)
        reads = [query["sql"] for query in queries.captured_queries if '"payments_transaction"' in query["sql"]]
        # The reservations of both projects, read together.
        self.assertEqual(len(reads), 1, reads)
        # Each clip's project is the one listed: never read again per clip. The list reads the projects
        # three times whatever the page: the counts of the filters, the total and the page.
        projects = [query["sql"] for query in queries.captured_queries if 'FROM "videos_videoproject"' in query["sql"]]
        self.assertEqual(len(projects), 3, projects)

    def test_the_field_is_in_the_openapi_schema(self):
        schema = self.client.get("/api/schema/?format=json").json()

        components = schema["components"]["schemas"]
        field = components["VideoClip"]["properties"]["render_queued"]
        self.assertEqual((field["type"], field.get("readOnly")), ("boolean", True))
        # The clip endpoints send it too: the clip, and the clip of a retry with its reservation.
        detail = schema["paths"]["/api/v1/clips/{clip_id}/"]["get"]["responses"]["200"]
        self.assertEqual(detail["content"]["application/json"]["schema"]["$ref"], "#/components/schemas/VideoClip")
        retry = schema["paths"]["/api/v1/clips/{clip_id}/retry/"]["post"]["responses"]["202"]
        retried = components[retry["content"]["application/json"]["schema"]["$ref"].rsplit("/", 1)[-1]]["properties"]
        self.assertTrue({"render_queued", "final_cost", "transaction_id"} <= set(retried))


class RerenderTests(CapturedTaskFailures, ClipActionsHarness, APITestCase):
    def test_a_whole_video_renders_again_with_the_new_style_and_pays_its_render(self):
        project, clip = self.whole_video()

        response, delay = self.post(project_url(project, "rerender"), {
            "editing_style": "hormozi", "add_subtitles": True, "subtitle_size": "large", "render_resolution": "4K",
        })

        self.assertEqual(response.status_code, 202, response.content[:300])
        self.assertEqual(response.data["final_cost"], Decimal("15.00"))  # its 30 s at 720p
        delay.assert_called_once_with(str(clip.pk))
        project.refresh_from_db()
        self.assertEqual((project.editing_style, project.add_subtitles, project.subtitle_size), ("hormozi", True, "large"))
        self.assertNotIn("render_resolution", project.metadata)  # priced at creation: never changes
        self.assertTrue(_whole_video_render_allowed(project.pk, clip_id=clip.pk))

        self.render_with(clip)

        project.refresh_from_db()
        self.assertEqual(project.pipeline_stage, PipelineStage.COMPLETED)
        self.assertEqual(self.clip_render(project).status, CHARGED)
        self.creation.refresh_from_db()
        self.assertEqual((self.creation.status, self.creation.amount), (CHARGED, Decimal("15.00")))  # untouched
        self.assertEqual(self.balances(), (Decimal("85.00"), Decimal("0")))

    def test_a_failed_whole_video_is_rendered_again_paid_and_refunded_if_it_fails_again(self):
        project, clip = self.whole_video(clip_status=FAILED, stage=PipelineStage.PARTIAL, creation=REFUNDED)

        response, _delay = self.post(project_url(project, "rerender"))
        self.render_with(clip, side_effect=RuntimeError("bad encode"))

        self.assertEqual(response.status_code, 202, response.content[:300])
        self.assertEqual(self.clip_render(project).status, REFUNDED)
        self.creation.refresh_from_db()
        self.assertEqual(self.creation.status, REFUNDED)
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))

    def test_every_clip_of_a_clips_project_and_only_the_delivered_share_is_charged(self):
        project, clips = self.finished(statuses=(DONE, FAILED, DONE))
        suggested = VideoClip.objects.create(project=project, title="Sugerido", start_time=90, end_time=95, status=DRAFT)

        response, delay = self.post(project_url(project, "rerender"), {"render_layout": "blurred"})

        self.assertEqual(response.status_code, 202, response.content[:300])
        self.assertEqual(response.data["final_cost"], Decimal("15.00"))  # 30 s; never the suggested draft
        self.assertEqual(sorted(call.args[0] for call in delay.call_args_list), sorted(str(clip.pk) for clip in clips))
        self.render_with(clips[0])
        self.render_with(clips[1], side_effect=RuntimeError("bad encode"))
        self.render_with(clips[2])

        project.refresh_from_db()
        self.assertEqual(project.pipeline_stage, PipelineStage.PARTIAL)
        txn = self.clip_render(project)
        self.assertEqual((txn.status, txn.amount), (CHARGED, Decimal("10.00")))  # 20 of 30 s
        self.assertEqual(self.balances(), (Decimal("90.00"), Decimal("0")))
        suggested.refresh_from_db()
        self.assertEqual(suggested.status, DRAFT)

    def test_while_an_approval_or_an_auto_render_is_open_it_is_refused(self):
        project, clips = self.finished()
        # Their render is in flight: a clip still renders, the reservation is open.
        open_render = reserve_funds(self.wallet.id, Decimal("10.00"))
        VideoClip.objects.filter(pk=clips[0].pk).update(status=RENDERING, render_claim_token=uuid.uuid4())
        approval = {key: value for key, value in project.metadata.items() if not key.startswith("render_")}
        for metadata in (
            {**project.metadata, "render_reservation_id": str(open_render.id)},
            {**approval, "auto_render_reservation_id": str(open_render.id)},
        ):
            with self.subTest(metadata=sorted(metadata)):
                VideoProject.objects.filter(pk=project.pk).update(
                    status=VideoProject.Status.RENDERING, pipeline_stage=PipelineStage.RENDER_DISPATCHED,
                    metadata=metadata,
                )
                response, delay = self.post(project_url(project, "rerender"))
                self.assertEqual(response.status_code, 409, response.content[:300])
                self.assertIn(response.data["code"], ("clip_rendering", "project_rendering"))
                delay.assert_not_called()
                self.assertEqual(Transaction.objects.get(pk=open_render.pk).status, RESERVED)
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).count(), 1)

    def test_an_approval_in_flight_through_its_endpoint_blocks_a_rerender(self):
        project, (clip,) = self.finished(statuses=(DONE,))
        VideoProject.objects.filter(pk=project.pk).update(
            status=VideoProject.Status.AWAITING_APPROVAL, pipeline_stage=PipelineStage.CLIPS_SELECTED, metadata={},
        )
        VideoClip.objects.filter(pk=clip.pk).update(status=DRAFT, s3_object_key=None)
        approved, _delay = self.post(reverse("project-approve-paper-edit", args=[project.pk]), {
            "approved_segments": [{"start": 0, "end": 10, "clip_id": str(clip.pk)}],
        })
        self.assertEqual(approved.status_code, 200, approved.content[:300])

        rerender, delay = self.post(project_url(project, "rerender"))
        render, _delay = self.post(clip_url(clip, "render"))

        self.assertEqual((rerender.status_code, render.status_code), (409, 409))
        delay.assert_not_called()
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).count(), 1)

    def test_an_invalid_style_or_another_workspaces_brand_kit_is_a_400(self):
        project, _clip = self.whole_video()
        stranger = User.objects.create_user(username="ajeno", email="ajeno@test.com", password="pw")
        foreign_kit = BrandKit.objects.create(
            workspace=Workspace.objects.create(name="Ajeno", owner=stranger), user=stranger, name="Ajeno",
        )

        for body in ({"render_layout": "nope"}, {"brand_kit": str(foreign_kit.pk)}):
            with self.subTest(body=body):
                response, delay = self.post(project_url(project, "rerender"), body)
                self.assertEqual(response.status_code, 400, response.content[:300])
                delay.assert_not_called()
        self.assertFalse(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).exists())

    def test_a_brand_kit_alone_is_never_rendered_nor_charged(self):
        # No render, layout or subtitle reads the kit yet: that render would give the same video.
        project, clip = self.whole_video()
        kit = BrandKit.objects.create(workspace=self.workspace, user=self.user, name="Marca")
        movements = Transaction.objects.filter(wallet=self.wallet).count()

        for body in (
            {"brand_kit": str(kit.pk)},
            {"brand_kit": None},
            # The style as it is, with the kit: still nothing the render reads changes.
            {"brand_kit": str(kit.pk), "editing_style": project.editing_style, "add_subtitles": project.add_subtitles},
        ):
            with self.subTest(body=body):
                response, delay = self.post(project_url(project, "rerender"), body)

                self.assertEqual(response.status_code, 400, response.content[:300])
                self.assertEqual(response.data["code"], "brand_kit_not_rendered")
                delay.assert_not_called()
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet).count(), movements)
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))
        project.refresh_from_db()
        clip.refresh_from_db()
        self.assertIsNone(project.brand_kit_id)  # refused whole: the PATCH of the project saves it
        self.assertEqual((project.status, project.pipeline_stage, clip.status), (
            VideoProject.Status.COMPLETED, PipelineStage.COMPLETED, DONE,
        ))
        self.assertNotIn(CLIP_RENDER.reservation_key, project.metadata)

    def test_with_a_new_style_the_brand_kit_is_saved_and_the_price_does_not_change(self):
        kit = BrandKit.objects.create(workspace=self.workspace, user=self.user, name="Marca")
        plain, plain_clips = self.finished(statuses=(DONE, DONE))
        with_kit, kit_clips = self.finished(statuses=(DONE, DONE))

        plain_response, _delay = self.post(project_url(plain, "rerender"), {"render_layout": "blurred"})
        kit_response, delay = self.post(project_url(with_kit, "rerender"), {
            "render_layout": "blurred", "brand_kit": str(kit.pk),
        })

        self.assertEqual((plain_response.status_code, kit_response.status_code), (202, 202), kit_response.content[:300])
        self.assertEqual(kit_response.data["final_cost"], plain_response.data["final_cost"])
        self.assertEqual(kit_response.data["final_cost"], Decimal("10.00"))  # its 20 s, kit or not
        self.assertEqual(sorted(call.args[0] for call in delay.call_args_list), sorted(str(c.pk) for c in kit_clips))
        with_kit.refresh_from_db()
        plain.refresh_from_db()
        self.assertEqual((with_kit.brand_kit, with_kit.render_layout), (kit, "blurred"))
        self.assertIsNone(plain.brand_kit_id)

        for clip in (*plain_clips, *kit_clips):
            self.render_with(clip)

        charged = [self.clip_render(project) for project in (plain, with_kit)]
        self.assertEqual([(txn.status, txn.amount) for txn in charged], [(CHARGED, Decimal("10.00"))] * 2)
        self.assertEqual(self.balances(), (Decimal("80.00"), Decimal("0")))

    def test_the_options_of_the_layout_are_part_of_the_style(self):
        project, _clips = self.finished(statuses=(DONE, DONE))

        response, delay = self.post(project_url(project, "rerender"), {
            "render_layout": "trending", "trending_text": "  Lo que nadie te cuenta ", "trending_color": "#00ff80",
            "pip_corner": "top-left",
        })

        self.assertEqual(response.status_code, 202, response.content[:300])
        project.refresh_from_db()
        self.assertEqual(project.render_layout, "trending")
        # What the render passes to the layout (VideoProject.layout_options).
        self.assertEqual(project.layout_options(), {
            "pip_corner": "top-left", "trending_color": "#00FF80", "trending_text": "Lo que nadie te cuenta",
        })

    def test_invalid_options_of_the_layout_are_a_400_on_the_field_and_reserve_nothing(self):
        project, _clips = self.finished(statuses=(DONE,))

        for body, field in (
            ({"trending_color": "rojo"}, "trending_color"),
            ({"trending_color": "#FFF"}, "trending_color"),
            ({"pip_corner": "center"}, "pip_corner"),
            ({"trending_text": "x" * 61}, "trending_text"),
        ):
            with self.subTest(body=body):
                response, delay = self.post(project_url(project, "rerender"), body)

                self.assertEqual(response.status_code, 400, response.content[:300])
                self.assertIn(field, response.data)
                delay.assert_not_called()
        self.assertFalse(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).exists())
        project.refresh_from_db()
        self.assertEqual(project.layout_options(), {
            "pip_corner": "bottom-right", "trending_color": "#FF2D55", "trending_text": "",
        })

    def test_a_project_without_clips_has_nothing_to_render(self):
        project, _clip = self.whole_video(clip_status=None, stage=PipelineStage.FAILED, creation=REFUNDED)

        response, _delay = self.post(project_url(project, "rerender"))

        self.assertEqual((response.status_code, response.data["code"]), (409, "no_clips"))


class RerenderScopeTests(CapturedTaskFailures, ClipActionsHarness, APITestCase):
    """The project tells what a rerender would render (`rerender`): the web prices it before asking."""

    def scope(self, project):
        response = self.client.get(reverse("project-detail", args=[project.pk]))
        self.assertEqual(response.status_code, 200, response.content[:300])
        return response.data["rerender"]

    def assert_scope_is_what_it_reserves(self, project, clips, seconds, cost):
        scope = self.scope(project)
        self.assertEqual(scope, {"clip_ids": [str(clip.pk) for clip in clips], "seconds": seconds})
        rerender, delay = self.post(project_url(project, "rerender"))
        self.assertEqual(rerender.status_code, 202, rerender.content[:300])
        self.assertEqual(rerender.data["final_cost"], Decimal(cost))
        self.assertEqual(sorted(call.args[0] for call in delay.call_args_list), sorted(scope["clip_ids"]))
        project.refresh_from_db()
        self.assertEqual(project.metadata["clip_render_seconds"], scope["seconds"])

    def test_delivered_and_failed_clips(self):
        project, clips = self.finished(statuses=(DONE, FAILED))
        self.assert_scope_is_what_it_reserves(project, clips, 20.0, "10.00")

    def test_one_delivered_and_two_drafts_a_render_paid_for_and_never_delivered(self):
        # The approval paid for the three and was settled with one delivered: the serializer says
        # render_queued False for the other two (the project ended), and a rerender still takes them.
        project, clips = self.finished(statuses=(DONE, DRAFT, DRAFT))
        listed = self.client.get(reverse("project-detail", args=[project.pk])).data["clips"]
        self.assertEqual([clip["render_queued"] for clip in listed], [False, False, False])
        self.assert_scope_is_what_it_reserves(project, clips, 30.0, "15.00")

    def test_only_paid_drafts(self):
        project, clips = self.auto_render_not_paid()
        self.assert_scope_is_what_it_reserves(project, clips, 30.0, "15.00")

    def test_a_suggestion_nobody_paid_for_is_left_out(self):
        project, (clip, _failed) = self.finished(statuses=(DONE, FAILED))
        VideoClip.objects.create(project=project, title="Sugerido", start_time=90, end_time=100, status=DRAFT)
        scope = self.scope(project)
        self.assertEqual((len(scope["clip_ids"]), scope["seconds"]), (2, 20.0))
        self.assertIn(str(clip.pk), scope["clip_ids"])

    def test_a_whole_video_is_its_clip(self):
        project, clip = self.whole_video()
        self.assertEqual(self.scope(project), {"clip_ids": [str(clip.pk)], "seconds": 30.0})

    def test_the_list_leaves_it_out(self):
        self.finished()
        response = self.client.get(reverse("project-list"))
        self.assertNotIn("rerender", response.data["results"][0])

    def test_pending_posts_refuse_it_with_the_sentence_of_the_whole_project(self):
        project, (clip, _failed) = self.finished()
        ScheduledPost.objects.create(
            video_clip=clip, platform="TIKTOK", publish_at=timezone.now() + timedelta(hours=1),
            status=ScheduledPost.Status.SCHEDULED,
        )
        rerender, _delay = self.post(project_url(project, "rerender"))
        self.assertEqual((rerender.status_code, rerender.data["code"]), (409, "posts_pending"))
        self.assertEqual(rerender.data["error"], (
            "Hay clips con publicaciones programadas o en curso: cancelalas o esperá a que se publiquen "
            "antes de renderizar todo de nuevo."
        ))
        render, _delay = self.post(clip_url(clip, "render"))
        self.assertIn("Este clip tiene publicaciones", render.data["error"])


class ProjectBrandKitTests(ClipActionsHarness, APITestCase):
    """The brand kit of a project changes with its PATCH, for free: no render reads it yet."""

    def patch_project(self, project, body, client=None):
        return (client or self.client).patch(reverse("project-detail", args=[project.pk]), body, format="json")

    def test_it_changes_for_free_also_while_the_project_renders(self):
        project, _clips = self.finished(statuses=(DONE,))
        kit = BrandKit.objects.create(workspace=self.workspace, user=self.user, name="Marca")
        movements = Transaction.objects.filter(wallet=self.wallet).count()
        rendering, _delay = self.post(project_url(project, "rerender"), {"render_layout": "blurred"})
        self.assertEqual(rendering.status_code, 202, rendering.content[:300])
        reserved = self.balances()

        response = self.patch_project(project, {"brand_kit": str(kit.pk)})

        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertEqual((response.data["brand_kit"], response.data["brand_kit_name"]), (kit.pk, "Marca"))
        project.refresh_from_db()
        self.assertEqual((project.brand_kit, project.status), (kit, VideoProject.Status.RENDERING))
        # Only the reservation of the rerender: the kit moved nothing.
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet).count(), movements + 1)
        self.assertEqual(self.balances(), reserved)
        # What the render reads still waits for it.
        refused = self.patch_project(project, {"brand_kit": None, "render_layout": "fill"})
        self.assertEqual(refused.status_code, 409, refused.content[:300])
        project.refresh_from_db()
        self.assertEqual((project.brand_kit, project.render_layout), (kit, "blurred"))

        cleared = self.patch_project(project, {"brand_kit": None})
        self.assertEqual(cleared.status_code, 200, cleared.content[:300])
        project.refresh_from_db()
        self.assertIsNone(project.brand_kit_id)

    def test_only_a_kit_of_its_own_workspace(self):
        project, _clips = self.finished(statuses=(DONE,))
        stranger = User.objects.create_user(username="ajeno", email="ajeno@test.com", password="pw")
        foreign_kit = BrandKit.objects.create(
            workspace=Workspace.objects.create(name="Ajeno", owner=stranger), user=stranger, name="Ajeno",
        )
        VideoProject.objects.filter(pk=project.pk).update(status=VideoProject.Status.RENDERING)

        response = self.patch_project(project, {"brand_kit": str(foreign_kit.pk)})

        self.assertEqual(response.status_code, 400, response.content[:300])
        self.assertIn("brand_kit", response.data)
        project.refresh_from_db()
        self.assertIsNone(project.brand_kit_id)

    def test_a_viewer_cannot_change_it(self):
        project, _clips = self.finished(statuses=(DONE,))
        kit = BrandKit.objects.create(workspace=self.workspace, user=self.user, name="Marca")

        response = self.patch_project(project, {"brand_kit": str(kit.pk)}, client=self.member(WorkspaceMember.Role.VIEWER, "lector"))

        self.assertEqual(response.status_code, 403, response.content[:300])
        project.refresh_from_db()
        self.assertIsNone(project.brand_kit_id)


# --- Lost messages and the sweeps ----------------------------------------------

class LostRenderTests(CapturedTaskFailures, ClipActionsHarness, APITestCase):
    def lose_the_messages(self, url):
        with patch(CLIP_DELAY, side_effect=OperationalError("broker down")), \
                patch(RESUME, side_effect=OperationalError("broker down")), \
                self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(url, {}, format="json")
        self.assertEqual(response.status_code, 202, response.content[:300])

    def age(self, project):
        past = timezone.now() - timedelta(seconds=settings.RENDER_STUCK_AFTER_SECONDS + 60)
        project.refresh_from_db()
        Transaction.objects.filter(pk=project.metadata[CLIP_RENDER.reservation_key]).update(created_at=past)

    def test_the_recovery_queues_a_lost_clip_again_and_it_is_charged(self):
        project, (clip, _failed) = self.finished()
        self.lose_the_messages(clip_url(clip, "render"))
        self.age(project)

        with patch(CLIP_DELAY) as delay:
            rows = recover_stuck_renders_now(apply=True)

        row = next(row for row in rows if row["project"] == project.pk)
        self.assertEqual((row["kind"], row["action"], row["result"]), ("clips", "requeue", "requeued"))
        delay.assert_called_once_with(str(clip.pk))
        self.render_with(clip)
        self.assertEqual(self.clip_render(project).status, CHARGED)

    def test_the_recovery_also_brings_back_a_lost_whole_video_rerender(self):
        project, clip = self.whole_video()
        self.lose_the_messages(project_url(project, "rerender"))
        self.age(project)

        with patch(CLIP_DELAY) as delay:
            rows = recover_stuck_renders_now(apply=True)

        row = next(row for row in rows if row["project"] == project.pk)
        self.assertEqual((row["action"], row["reason"]), ("requeue", "clips_left"))
        delay.assert_called_once_with(str(clip.pk))

    def test_a_resume_of_the_pipeline_queues_it_and_never_reserves_more(self):
        project, clip = self.whole_video()
        self.lose_the_messages(project_url(project, "rerender"))

        with patch(CLIP_DELAY) as delay:
            _run_ingestion(project.pk, attempt=1)

        delay.assert_called_once_with(str(clip.pk))
        project.refresh_from_db()
        self.assertEqual((project.pipeline_stage, project.pipeline_error_code), (PipelineStage.RENDER_DISPATCHED, ""))
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).count(), 1)

    def test_an_auto_render_project_never_reserves_its_auto_render_again(self):
        project, (clip, _failed) = self.finished()
        settled = reserve_funds(self.wallet.id, Decimal("1.00"))
        rollback_reservation(settled.id)
        metadata = {key: value for key, value in project.metadata.items() if not key.startswith("render_")}
        VideoProject.objects.filter(pk=project.pk).update(metadata={
            **metadata, "auto_render_reservation_id": str(settled.id), "auto_render_clip_ids": [str(clip.pk)],
        })
        self.lose_the_messages(clip_url(clip, "render"))

        with patch(CLIP_DELAY) as delay:
            self.assertTrue(_reserve_auto_render(project.pk, resuming=True))
            _run_ingestion(project.pk, attempt=1)

        delay.assert_called_once_with(str(clip.pk))
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).count(), 1)

    def test_the_stale_sweep_settles_it_by_what_was_delivered(self):
        project, clips = self.finished(statuses=(DONE, FAILED, DONE))
        self.post(project_url(project, "rerender"))
        # Delivered one, failed one, the third clip's worker never came back;
        # then the project was closed by hand without settling.
        VideoClip.objects.filter(pk=clips[0].pk).update(status=DONE, s3_object_key="videos/new-0.mp4")
        VideoClip.objects.filter(pk__in=[clips[1].pk, clips[2].pk]).update(status=FAILED)
        VideoProject.objects.filter(pk=project.pk).update(pipeline_stage=PipelineStage.PARTIAL, status=VideoProject.Status.PARTIAL)
        txn = self.clip_render(project)
        Transaction.objects.filter(pk=txn.pk).update(created_at=timezone.now() - timedelta(days=2))

        out = StringIO()
        call_command("settle_stale_reservations", "--apply", stdout=out)

        line = next(item for item in out.getvalue().splitlines() if f"transaction={txn.pk} " in item)
        self.assertIn("kind=clip_render", line)
        self.assertIn("action=commit reason=clips_delivered result=committed", line)
        txn.refresh_from_db()
        self.assertEqual((txn.status, txn.amount), (CHARGED, Decimal("5.00")))  # 10 of 30 s


# --- projects/:id/redispatch/ --------------------------------------------------

class RedispatchTests(ClipActionsHarness, APITestCase):
    def failed(self, stage_status, **fields):
        """A clips project that failed after ``stage_status`` stages, its creation refunded."""
        creation = reserve_funds(self.wallet.id, Decimal("12.50"))
        rollback_reservation(creation.id)
        project = VideoProject.objects.create(
            workspace=self.workspace, uploaded_by=self.user, title="Falló", source_file="videos/raw/f.mp4",
            status=VideoProject.Status.FAILED, pipeline_stage=PipelineStage.FAILED,
            pipeline_stage_status=stage_status, pipeline_error_code=fields.pop("code", "CapacityTimeoutError"),
            metadata={"reservation_id": str(creation.id), **fields.pop("metadata", {})}, **fields,
        )
        self.creation = creation
        return project

    def redispatch(self, project, fail=None):
        with patch(INGESTION_DELAY, side_effect=fail) as delay:
            response = self.client.post(project_url(project, "redispatch"))
        return response, delay

    @staticmethod
    def chain(project):
        """The chain the re-dispatch stored: its message carries it (tasks/ingestion.py, INGESTION_CHAIN_KEY)."""
        project.refresh_from_db()
        return project.metadata["ingestion_chain"]

    def test_work_that_was_refunded_is_reserved_again_with_the_same_amount(self):
        project = self.failed({"audio_extracted": "completed", "transcribed": "failed"})

        response, delay = self.redispatch(project)

        self.assertEqual(response.status_code, 202, response.content[:300])
        delay.assert_called_once_with(str(project.pk), chain=self.chain(project))
        project.refresh_from_db()
        new = Transaction.objects.get(pk=project.metadata["reservation_id"])
        self.assertEqual((new.status, new.amount), (RESERVED, Decimal("12.50")))
        self.assertEqual(project.metadata["replaced_reservation_ids"], [str(self.creation.pk)])
        self.assertEqual(response.data["cost_details"]["transaction_id"], new.pk)
        self.assertEqual(response.data["id"], str(project.pk))
        self.assertEqual(self.balances(), (Decimal("87.50"), Decimal("12.50")))
        # The task reopens it: the view never moves its stage.
        self.assertEqual(project.pipeline_stage, PipelineStage.FAILED)

    def test_a_second_request_reuses_the_reservation(self):
        project = self.failed({"audio_extracted": "completed"})

        first, _delay = self.redispatch(project)
        second, delay = self.redispatch(project)

        self.assertEqual((first.status_code, second.status_code), (202, 202))
        self.assertNotIn("cost_details", second.data)
        delay.assert_called_once()
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).count(), 1)

    def test_without_balance_nothing_is_queued(self):
        project = self.failed({"audio_extracted": "completed"})
        Wallet.objects.filter(pk=self.wallet.pk).update(available_balance=Decimal("12.49"))

        response, delay = self.redispatch(project)

        self.assertEqual(response.status_code, 402, response.content[:300])
        self.assertEqual(response.data["required"], Decimal("12.5"))
        delay.assert_not_called()
        project.refresh_from_db()
        self.assertEqual(project.metadata["reservation_id"], str(self.creation.pk))

    def test_a_broker_that_refuses_it_gives_the_reservation_back(self):
        project = self.failed({"audio_extracted": "completed"})

        response, _delay = self.redispatch(project, fail=OperationalError("broker down"))

        self.assertEqual(response.status_code, 503, response.content[:300])
        project.refresh_from_db()
        self.assertEqual(Transaction.objects.get(pk=project.metadata["reservation_id"]).status, REFUNDED)
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))

    def test_clips_already_selected_resume_free(self):
        project = self.failed({"audio_extracted": "completed", "transcribed": "completed", "moderated": "completed",
                               "clips_selected": "completed"})
        VideoClip.objects.create(project=project, title="Sugerido", start_time=0, end_time=5)
        Transaction.objects.filter(pk=self.creation.pk).update(status=CHARGED)

        response, delay = self.redispatch(project)

        self.assertEqual(response.status_code, 202, response.content[:300])
        delay.assert_called_once()
        self.assertNotIn("cost_details", response.data)
        self.assertFalse(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).exists())

    def test_a_refunded_whole_video_reserves_its_render_again(self):
        project, _clip = self.whole_video(clip_status=DRAFT, stage=PipelineStage.FAILED, creation=REFUNDED)

        response, delay = self.redispatch(project)

        self.assertEqual(response.status_code, 202, response.content[:300])
        project.refresh_from_db()
        self.assertEqual(Transaction.objects.get(pk=project.metadata["reservation_id"]).amount, Decimal("15.00"))
        delay.assert_called_once()

    def test_what_cannot_resume_is_a_409(self):
        cases = []
        cases.append(("not_failed", self.finished()[0]))
        cases.append(("moderation_blocked", self.failed({"audio_extracted": "completed"}, code="UnsafeContentError")))
        cases.append(("not_queued", self.failed({"audio_extracted": "completed"}, code="IngestionNotQueued")))
        settled = reserve_funds(self.wallet.id, Decimal("5.00"))
        rollback_reservation(settled.id)
        approved = self.failed(
            {name: "completed" for name in ("audio_extracted", "transcribed", "moderated", "clips_selected", "render_dispatched")},
            metadata={"render_reservation_id": str(settled.id), "render_clip_ids": []},
        )
        VideoClip.objects.create(project=approved, title="Aprobado", start_time=0, end_time=5)
        cases.append(("render_settled", approved))
        cases.append(("use_rerender", self.whole_video(clip_status=FAILED, stage=PipelineStage.FAILED, creation=REFUNDED)[0]))
        for code, project in cases:
            with self.subTest(code=code):
                response, delay = self.redispatch(project)
                self.assertEqual((response.status_code, response.data["code"]), (409, code))
                delay.assert_not_called()
        self.assertFalse(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).exists())

    def test_a_link_longer_than_the_app_processes_is_not_redispatched_and_one_over_the_plan_is(self):
        # Failed at the download, its creation refunded. Over the app's 3 h no
        # plan takes it: reserving again would only fail and refund it again.
        too_long = self.failed({"audio_extracted": "failed"}, code="LinkTooLongForAppError")

        refused, delay = self.redispatch(too_long)

        self.assertEqual((refused.status_code, refused.data["code"]), (409, "duration_app"))
        delay.assert_not_called()
        self.assertFalse(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).exists())
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))

        # Over the plan: the plan may have changed since, so it is reserved and queued again.
        over_plan = self.failed({"audio_extracted": "failed"}, code="LinkTooLongError")

        resumed, delay = self.redispatch(over_plan)

        self.assertEqual(resumed.status_code, 202, resumed.content[:300])
        delay.assert_called_once_with(str(over_plan.pk), chain=self.chain(over_plan))
        self.assertEqual(self.balances(), (Decimal("87.50"), Decimal("12.50")))


class RedispatchMoneyRaceTests(RedispatchTests):
    """A broker that refuses the message, and a copy of it that arrives later anyway."""

    def test_a_misconfigured_moderation_is_redispatched_once_fixed(self):
        project = self.failed({"audio_extracted": "completed", "transcribed": "completed"}, code="ModerationBlockedError")

        response, delay = self.redispatch(project)

        self.assertEqual(response.status_code, 202, response.content[:300])
        delay.assert_called_once()
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).count(), 1)

    def test_a_late_copy_of_a_refused_message_never_runs_what_was_given_back(self):
        project = self.failed({"audio_extracted": "completed"}, code="CapacityTimeoutError")

        response, _delay = self.redispatch(project, fail=OperationalError("broker down"))

        self.assertEqual(response.status_code, 503, response.content[:300])
        project.refresh_from_db()
        self.assertEqual(project.pipeline_error_code, "RedispatchNotQueued")
        self.assertEqual(Transaction.objects.get(pk=project.metadata["reservation_id"]).status, REFUNDED)
        # The message got to the broker after all and arrives now.
        with patch("apps.videos.tasks.ingestion._stage_transcribe") as transcribe:
            _run_ingestion(project.pk, attempt=1)
        transcribe.assert_not_called()
        project.refresh_from_db()
        self.assertEqual((project.pipeline_stage, project.status), (PipelineStage.FAILED, VideoProject.Status.FAILED))
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))

    def test_a_new_redispatch_pays_again_and_runs(self):
        project = self.failed({"audio_extracted": "completed"}, code="CapacityTimeoutError")
        self.redispatch(project, fail=OperationalError("broker down"))

        response, delay = self.redispatch(project)

        self.assertEqual(response.status_code, 202, response.content[:300])
        delay.assert_called_once()
        project.refresh_from_db()
        # The code it had before the refused re-dispatch: the pipeline resumes it.
        self.assertEqual(project.pipeline_error_code, "CapacityTimeoutError")
        self.assertEqual(Transaction.objects.get(pk=project.metadata["reservation_id"]).status, RESERVED)
        with patch("apps.videos.tasks.ingestion._stage_transcribe", side_effect=RuntimeError("stop here")), \
                self.assertRaises(RuntimeError):
            _run_ingestion(project.pk, attempt=1, chain=delay.call_args.kwargs["chain"])
        project.refresh_from_db()
        self.assertEqual(project.status, VideoProject.Status.INGESTING)  # reopened

    def test_a_message_that_got_through_keeps_the_reservation_that_pays_it(self):
        project = self.failed({"audio_extracted": "completed"}, code="CapacityTimeoutError")

        def published_then_raised(project_id, chain=None):
            # The pipeline took it (and reopened it) before the client saw the error.
            VideoProject.objects.filter(pk=project_id).update(
                pipeline_stage=PipelineStage.AUDIO_EXTRACTED, status=VideoProject.Status.INGESTING,
            )
            raise OperationalError("confirm timed out")

        response, _delay = self.redispatch(project, fail=published_then_raised)

        self.assertEqual(response.status_code, 202, response.content[:300])
        project.refresh_from_db()
        self.assertEqual(Transaction.objects.get(pk=project.metadata["reservation_id"]).status, RESERVED)
        self.assertNotEqual(project.pipeline_error_code, "RedispatchNotQueued")


class ProjectDeleteTests(ClipActionsHarness, APITestCase):
    """Deleting a project never leaves tokens reserved: nothing would settle them without it."""

    def delete(self, project):
        with patch(DELETE_OBJECT):
            return self.client.delete(reverse("project-detail", args=[project.pk]))

    def test_while_a_render_is_open_it_is_refused(self):
        project, (clip, _failed) = self.finished()
        self.post(clip_url(clip, "render"))

        response = self.delete(project)

        self.assertEqual((response.status_code, response.data["code"]), (409, "project_processing"))
        self.assertEqual(response.data["error"], "El proyecto se está procesando: esperá a que termine para borrarlo.")
        self.assertTrue(VideoProject.objects.filter(pk=project.pk).exists())
        self.assertEqual(self.clip_render(project).status, RESERVED)

        self.render_with(clip)  # the render ends and is settled: now it can go
        self.assertEqual(self.delete(project).status_code, 204)
        self.assertFalse(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).exists())

    def test_while_it_is_processed_or_a_reservation_is_open_it_is_refused(self):
        creation = reserve_funds(self.wallet.id, Decimal("10.00"))
        ingesting = VideoProject.objects.create(
            workspace=self.workspace, uploaded_by=self.user, title="Ingestando", source_file="videos/raw/i.mp4",
            status=VideoProject.Status.INGESTING, metadata={"reservation_id": str(creation.id)},
        )
        failed, _clip = self.whole_video(clip_status=DONE, stage=PipelineStage.FAILED, creation=RESERVED)

        for project, code in ((ingesting, "project_processing"), (failed, "reservation_open")):
            with self.subTest(code=code):
                response = self.delete(project)
                self.assertEqual((response.status_code, response.data["code"]), (409, code))
                self.assertTrue(VideoProject.objects.filter(pk=project.pk).exists())
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).count(), 2)  # never refunded

    def test_a_finished_project_is_deleted(self):
        project, _clips = self.finished()

        self.assertEqual(self.delete(project).status_code, 204)
        self.assertFalse(VideoProject.objects.filter(pk=project.pk).exists())

    def test_it_waits_for_a_post_being_uploaded_as_deleting_its_clip_does(self):
        project, (clip, _failed) = self.finished()
        post = ScheduledPost.objects.create(
            video_clip=clip, platform=ScheduledPost.Platform.TIKTOK, publish_at=timezone.now(),
            status=ScheduledPost.Status.PROCESSING,
        )

        with patch(DELETE_OBJECT):
            of_the_clip = self.client.delete(clip_url(clip))
        of_the_project = self.delete(project)

        self.assertEqual((of_the_clip.status_code, of_the_clip.data["code"]), (409, "post_processing"))
        self.assertEqual((of_the_project.status_code, of_the_project.data["code"]), (409, "post_processing"))
        self.assertEqual(of_the_project.data["error"], (
            "Una publicación de un clip de este proyecto se está subiendo: esperá a que termine para borrarlo."
        ))
        self.assertTrue(ScheduledPost.objects.filter(pk=post.pk).exists())
        self.assertTrue(VideoProject.objects.filter(pk=project.pk).exists())

        # Published (or failed, or cancelled once stuck): the project and its posts go.
        ScheduledPost.objects.filter(pk=post.pk).update(status=ScheduledPost.Status.PUBLISHED)
        self.assertEqual(self.delete(project).status_code, 204)
        self.assertFalse(ScheduledPost.objects.filter(pk=post.pk).exists())

    def test_a_post_scheduled_or_queued_goes_with_the_project(self):
        project, (clip, _failed) = self.finished()
        for status in (ScheduledPost.Status.SCHEDULED, ScheduledPost.Status.QUEUED):
            ScheduledPost.objects.create(
                video_clip=clip, platform=ScheduledPost.Platform.TIKTOK, publish_at=timezone.now(), status=status,
            )

        self.assertEqual(self.delete(project).status_code, 204)
        self.assertFalse(ScheduledPost.objects.filter(video_clip_id=clip.pk).exists())


class StuckProjectDeleteTests(ClipActionsHarness, APITestCase):
    """
    A project stuck for good (a lost message: no worker, nothing for longer
    than any task can live) can be deleted: its open reservations go back.
    One that may still be in progress, or that delivered something, cannot.
    """

    LOCK_HELD = "apps.videos.services.ai.project_lock.project_lock_held"

    def long_ago(self):
        return timezone.now() - timedelta(seconds=settings.RENDER_STUCK_AFTER_SECONDS + 60)

    def lost_ingestion(self, when=None):
        when = when or self.long_ago()
        creation = reserve_funds(self.wallet.id, Decimal("12.50"))
        project = VideoProject.objects.create(
            workspace=self.workspace, uploaded_by=self.user, title="Perdido", source_file="videos/raw/p.mp4",
            status=VideoProject.Status.UPLOADED, metadata={"reservation_id": str(creation.id)},
        )
        VideoProject.objects.filter(pk=project.pk).update(created_at=when)
        Transaction.objects.filter(pk=creation.pk).update(created_at=when)
        return project, creation

    def delete(self, project, lock_held=False):
        with patch(DELETE_OBJECT), patch(self.LOCK_HELD, return_value=lock_held):
            return self.client.delete(reverse("project-detail", args=[project.pk]))

    def test_a_lost_ingestion_is_refunded_and_deleted(self):
        project, creation = self.lost_ingestion()

        response = self.delete(project)

        self.assertEqual(response.status_code, 204, response.content[:300])
        self.assertFalse(VideoProject.objects.filter(pk=project.pk).exists())
        creation.refresh_from_db()
        self.assertEqual(creation.status, REFUNDED)
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))

    def test_an_ingestion_that_may_be_in_progress_is_kept(self):
        recent, _creation = self.lost_ingestion(when=timezone.now() - timedelta(minutes=30))
        running, _creation = self.lost_ingestion()

        for project, lock_held in ((recent, False), (running, True)):
            with self.subTest(lock_held=lock_held):
                response = self.delete(project, lock_held=lock_held)
                self.assertEqual((response.status_code, response.data["code"]), (409, "project_processing"))
                self.assertTrue(VideoProject.objects.filter(pk=project.pk).exists())
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).count(), 2)

    def test_a_paper_edit_left_rendering_after_the_sweep_cap_is_refunded_and_deleted(self):
        render = reserve_funds(self.wallet.id, Decimal("5.00"))
        past = self.long_ago()
        project = VideoProject.objects.create(
            workspace=self.workspace, uploaded_by=self.user, title="Paper edit", source_file="videos/raw/e.mp4",
            status=VideoProject.Status.RENDERING, pipeline_stage=PipelineStage.CLIPS_SELECTED,
            metadata={"render_reservation_id": str(render.id), "render_started_at": past.isoformat(),
                      "render_recovery_requeues_total": 10, "render_recovery_requeued_at": past.isoformat()},
        )
        VideoProject.objects.filter(pk=project.pk).update(created_at=past)
        Transaction.objects.filter(pk=render.pk).update(created_at=past)

        response = self.delete(project)

        self.assertEqual(response.status_code, 204, response.content[:300])
        render.refresh_from_db()
        self.assertEqual(render.status, REFUNDED)

    def test_a_stuck_render_that_delivered_a_clip_is_kept_for_its_settle(self):
        project, (clip, failed) = self.finished()
        approval = reserve_funds(self.wallet.id, Decimal("10.00"))
        past = self.long_ago()
        VideoClip.objects.filter(pk=failed.pk).update(status=DRAFT)
        VideoProject.objects.filter(pk=project.pk).update(
            status=VideoProject.Status.RENDERING, pipeline_stage=PipelineStage.RENDER_DISPATCHED, created_at=past,
            metadata={**project.metadata, "render_reservation_id": str(approval.id)},
        )
        Transaction.objects.filter(pk=approval.pk).update(created_at=past)

        response = self.delete(project)

        self.assertEqual((response.status_code, response.data["code"]), (409, "project_processing"))
        approval.refresh_from_db()
        self.assertEqual(approval.status, RESERVED)  # its delivered clip is charged by its settle

    def test_a_stuck_render_is_kept_while_a_post_of_a_clip_is_being_uploaded(self):
        project, (clip, failed) = self.finished()
        ScheduledPost.objects.create(
            video_clip=clip, platform=ScheduledPost.Platform.TIKTOK, publish_at=timezone.now(),
            status=ScheduledPost.Status.PROCESSING,
        )
        # The render of the failed clip, lost: stuck, and it delivered nothing.
        render = reserve_funds(self.wallet.id, Decimal("5.00"))
        past = self.long_ago()
        VideoClip.objects.filter(pk=failed.pk).update(status=DRAFT)
        VideoProject.objects.filter(pk=project.pk).update(
            status=VideoProject.Status.RENDERING, pipeline_stage=PipelineStage.RENDER_DISPATCHED, created_at=past,
            metadata={
                **project.metadata, "clip_render_reservation_id": str(render.id),
                "clip_render_clip_ids": [str(failed.pk)], "clip_render_seconds": 10.0,
            },
        )
        Transaction.objects.filter(pk=render.pk).update(created_at=past)

        response = self.delete(project)

        self.assertEqual((response.status_code, response.data["code"]), (409, "post_processing"))
        render.refresh_from_db()
        self.assertEqual(render.status, RESERVED)
        self.assertTrue(VideoProject.objects.filter(pk=project.pk).exists())


class RerenderedDraftRestoreTests(CapturedTaskFailures, ClipActionsHarness, APITestCase):
    """A delivered clip whose new render never started, once that render is settled."""

    def test_the_failure_handler_gives_it_back_as_it_was(self):
        from apps.videos.services.ai.pipeline_state import mark_failed
        from apps.videos.tasks.ingestion import _settle_clip_render_reservations

        project, (clip, _failed) = self.finished()
        self.post(clip_url(clip, "render"), execute=False)  # its message never ran
        clip.refresh_from_db()
        self.assertEqual(clip.status, DRAFT)
        finalize = __import__("apps.videos.tasks", fromlist=["finalize_project_render"]).finalize_project_render
        finalize(project.pk)  # still reserved: the draft waits for its render
        clip.refresh_from_db()
        self.assertEqual(clip.status, DRAFT)

        # The pipeline fails the project: what _record_pipeline_failure runs.
        mark_failed(project.pk)
        _settle_clip_render_reservations(project.pk)

        self.assertEqual(self.clip_render(project).status, REFUNDED)
        clip.refresh_from_db()
        self.assertEqual((clip.status, clip.s3_object_key), (DONE, "videos/old-0.mp4"))

    def test_the_stale_sweep_gives_it_back_too(self):
        project, (clip, _failed) = self.finished()
        self.post(clip_url(clip, "render"), execute=False)
        VideoProject.objects.filter(pk=project.pk).update(
            pipeline_stage=PipelineStage.FAILED, status=VideoProject.Status.FAILED,
        )
        txn = self.clip_render(project)
        Transaction.objects.filter(pk=txn.pk).update(created_at=timezone.now() - timedelta(days=2))

        call_command("settle_stale_reservations", "--apply", stdout=StringIO())

        txn.refresh_from_db()
        self.assertEqual(txn.status, REFUNDED)
        clip.refresh_from_db()
        self.assertEqual((clip.status, clip.s3_object_key), (DONE, "videos/old-0.mp4"))


class RestoreUnderLockTests(CapturedTaskFailures, ClipActionsHarness, APITestCase):
    """
    The restore of a re-rendered clip is decided under the project row lock: a
    paid render reserved after its first read keeps its clip, and renders it.
    """

    def failed_with_a_draft_never_rendered(self):
        """A render of the delivered clip that never started, settled when its project failed."""
        project, (clip, _failed) = self.finished()
        self.post(clip_url(clip, "render"), execute=False)
        rollback_reservation(self.clip_render(project).pk)
        VideoProject.objects.filter(pk=project.pk).update(
            status=VideoProject.Status.FAILED, pipeline_stage=PipelineStage.FAILED,
        )
        return project, clip

    def test_a_render_reserved_after_the_first_read_keeps_its_draft(self):
        from apps.videos.tasks import ingestion

        project, clip = self.failed_with_a_draft_never_rendered()
        real = ingestion._rerendered_clips_to_restore
        reads = []

        def stale_first_read(metadata):
            reads.append(1)
            seen = real(metadata)
            if len(reads) == 1:
                # What the restore read first: no reservation open, the draft could go back.
                self.assertIn(DRAFT, seen[1])
                # Before it takes the lock, the user renders the clip again.
                response, delay = self.post(clip_url(clip, "render"))
                self.assertEqual(response.status_code, 202, response.content[:300])
                delay.assert_called_once_with(str(clip.pk))
            return seen

        with patch.object(ingestion, "_rerendered_clips_to_restore", side_effect=stale_first_read):
            ingestion._restore_rerendered_clips(project.pk)

        clip.refresh_from_db()
        self.assertEqual(clip.status, DRAFT)  # the read under the lock saw the new reservation
        txn = self.clip_render(project)
        self.assertEqual(txn.status, RESERVED)
        with patch(DELETE_OBJECT), patch(RENDER_CLIP, side_effect=fake_render) as render:
            render_clip_task.apply(args=[str(clip.pk)])
        render.assert_called_once()  # rendered, not skipped as already rendered
        txn.refresh_from_db()
        self.assertEqual((txn.status, txn.amount), (CHARGED, Decimal("5.00")))
        clip.refresh_from_db()
        self.assertEqual((clip.status, clip.s3_object_key), (DONE, f"videos/{clip.pk}.mp4"))

    def test_without_a_new_render_the_draft_still_goes_back(self):
        from apps.videos.tasks import ingestion

        project, clip = self.failed_with_a_draft_never_rendered()

        self.assertEqual(ingestion._restore_rerendered_clips(project.pk), 1)

        clip.refresh_from_db()
        self.assertEqual((clip.status, clip.s3_object_key), (DONE, "videos/old-0.mp4"))


class BothNotQueuedSkipsTests(ClipActionsHarness, APITestCase):
    """Both codes of a refunded, never-queued message keep a late copy from running (PR #137 and the re-dispatch)."""

    def test_neither_code_is_ever_resumed(self):
        for code in ("IngestionNotQueued", "RedispatchNotQueued"):
            with self.subTest(code=code):
                project = VideoProject.objects.create(
                    workspace=self.workspace, uploaded_by=self.user, title=code, source_file="videos/raw/q.mp4",
                    status=VideoProject.Status.FAILED, pipeline_stage=PipelineStage.FAILED,
                    pipeline_stage_status={"audio_extracted": "completed"}, pipeline_error_code=code,
                )
                with patch("apps.videos.tasks.ingestion._stage_transcribe") as transcribe:
                    _run_ingestion(project.pk, attempt=1)
                transcribe.assert_not_called()
                project.refresh_from_db()
                self.assertEqual((project.pipeline_stage, project.status, project.pipeline_error_code),
                                 (PipelineStage.FAILED, VideoProject.Status.FAILED, code))

    def test_a_code_written_after_the_first_read_is_seen_under_the_lock(self):
        from apps.videos.services.ai import pipeline_state

        project = VideoProject.objects.create(
            workspace=self.workspace, uploaded_by=self.user, title="Carrera", source_file="videos/raw/r.mp4",
            status=VideoProject.Status.FAILED, pipeline_stage=PipelineStage.FAILED,
            pipeline_stage_status={"audio_extracted": "completed"}, pipeline_error_code="CapacityTimeoutError",
        )
        real = pipeline_state.last_completed_stage

        def refunded_meanwhile(row):
            # The create view fails and refunds it right after _run_ingestion read it.
            VideoProject.objects.filter(pk=project.pk).update(pipeline_error_code="IngestionNotQueued")
            return real(row)

        with patch("apps.videos.tasks.ingestion.last_completed_stage", side_effect=refunded_meanwhile), \
                patch("apps.videos.tasks.ingestion._stage_transcribe") as transcribe:
            _run_ingestion(project.pk, attempt=1)

        transcribe.assert_not_called()
        project.refresh_from_db()
        self.assertEqual(project.pipeline_stage, PipelineStage.FAILED)


class EndedProjectRecoveryTests(CapturedTaskFailures, ClipActionsHarness, APITestCase):
    """A project that ended while a clip rendered under a dead owner: never reserved forever."""

    def stuck(self, project, clip, txn, started=None):
        VideoClip.objects.filter(pk=clip.pk).update(status=RENDERING, render_claim_token=uuid.uuid4(), render_unfinished_starts=1)
        past = timezone.now() - timedelta(seconds=settings.RENDER_STUCK_AFTER_SECONDS + 60)
        Transaction.objects.filter(pk=txn.pk).update(created_at=past)
        metadata = dict(VideoProject.objects.get(pk=project.pk).metadata)
        metadata["render_clip_started_at"] = (started or past).isoformat()
        VideoProject.objects.filter(pk=project.pk).update(
            status=VideoProject.Status.FAILED, pipeline_stage=PipelineStage.FAILED,
            pipeline_error_code="OperationalError", metadata=metadata,
        )

    def row(self, project):
        rows = recover_stuck_renders_now(apply=True)
        return next(row for row in rows if row["project"] == project.pk)

    def test_its_dead_clip_fails_and_the_reservation_is_settled(self):
        project, (clip, failed) = self.finished()
        auto = reserve_funds(self.wallet.id, Decimal("5.00"))
        VideoProject.objects.filter(pk=project.pk).update(metadata={
            **project.metadata, "auto_render_reservation_id": str(auto.id),
            "auto_render_clip_ids": [str(failed.pk)], "auto_render_seconds": 10.0,
        })
        self.stuck(project, failed, auto)

        row = self.row(project)

        self.assertEqual((row["action"], row["reason"], row["result"]), ("fail", "dead_clip_after_end", "failed"))
        failed.refresh_from_db()
        self.assertEqual(failed.status, FAILED)
        auto.refresh_from_db()
        self.assertEqual(auto.status, REFUNDED)  # nothing it paid for was delivered
        project.refresh_from_db()
        self.assertEqual((project.pipeline_stage, project.pipeline_error_code), (PipelineStage.FAILED, "OperationalError"))
        # And the project can be rendered again.
        response, _delay = self.post(clip_url(clip, "render"))
        self.assertEqual(response.status_code, 202, response.content[:300])

    def test_a_whole_video_creation_is_settled_too(self):
        project, clip = self.whole_video(clip_status=DRAFT, stage=PipelineStage.FAILED, creation=RESERVED)
        self.stuck(project, clip, self.creation)

        row = self.row(project)

        self.assertEqual((row["action"], row["reason"]), ("fail", "dead_clip_after_end"))
        self.creation.refresh_from_db()
        self.assertEqual(self.creation.status, REFUNDED)
        clip.refresh_from_db()
        self.assertEqual(clip.status, FAILED)

    def test_a_clip_that_may_still_be_alive_is_left_alone(self):
        project, (_clip, failed) = self.finished()
        auto = reserve_funds(self.wallet.id, Decimal("5.00"))
        VideoProject.objects.filter(pk=project.pk).update(metadata={
            **project.metadata, "auto_render_reservation_id": str(auto.id),
            "auto_render_clip_ids": [str(failed.pk)], "auto_render_seconds": 10.0,
        })
        self.stuck(project, failed, auto, started=timezone.now())

        row = self.row(project)

        self.assertEqual((row["action"], row["reason"]), ("skip", "recent"))
        failed.refresh_from_db()
        self.assertEqual(failed.status, RENDERING)
        auto.refresh_from_db()
        self.assertEqual(auto.status, RESERVED)


class PendingPostsTests(ClipActionsHarness, APITestCase):
    """A clip whose file a post may still publish is not rendered again under it."""

    def post_for(self, clip, status):
        return ScheduledPost.objects.create(
            video_clip=clip, platform="TIKTOK", publish_at=timezone.now() + timedelta(hours=1), status=status,
        )

    def test_a_render_or_rerender_waits_for_its_posts(self):
        project, (clip, _failed) = self.finished()
        for status in (ScheduledPost.Status.SCHEDULED, ScheduledPost.Status.QUEUED, ScheduledPost.Status.PROCESSING):
            with self.subTest(status=status):
                post = self.post_for(clip, status)
                render, delay = self.post(clip_url(clip, "render"))
                rerender, _delay = self.post(project_url(project, "rerender"))
                self.assertEqual((render.status_code, render.data["code"]), (409, "posts_pending"))
                self.assertEqual((rerender.status_code, rerender.data["code"]), (409, "posts_pending"))
                delay.assert_not_called()
                post.delete()
        clip.refresh_from_db()
        self.assertEqual((clip.status, clip.s3_object_key), (DONE, "videos/old-0.mp4"))
        self.assertFalse(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).exists())

    def test_posts_already_published_or_failed_do_not_block_it(self):
        _project, (clip, failed) = self.finished()
        self.post_for(clip, ScheduledPost.Status.PUBLISHED)
        self.post_for(failed, ScheduledPost.Status.SCHEDULED)  # no file yet: nothing to publish under it

        retry, _delay = self.post(clip_url(failed, "retry"))

        self.assertEqual(retry.status_code, 202, retry.content[:300])


# --- Two requests at the same time ---------------------------------------------

class ConcurrentPaidRenderTests(ClipActionsHarness, APITransactionTestCase):
    """Real commits and two threads: the project row lock lets one request through."""

    def race(self, url):
        barrier = threading.Barrier(2)
        responses = []

        def request():
            client = APIClient()
            client.force_authenticate(user=self.user)
            client.credentials(HTTP_X_WORKSPACE_ID=str(self.workspace.pk))
            try:
                barrier.wait(10)
                responses.append(client.post(url, {}, format="json"))
            finally:
                connection.close()

        with patch(CLIP_DELAY) as delay, patch(INGESTION_DELAY) as ingestion:
            threads = [threading.Thread(target=request) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)
        self.assertEqual(len(responses), 2)
        return sorted(response.status_code for response in responses), responses, delay, ingestion

    def test_a_double_click_on_render_reserves_and_queues_once(self):
        project, (clip, _failed) = self.finished()

        statuses, responses, delay, _ingestion = self.race(clip_url(clip, "render"))

        self.assertEqual(statuses, [202, 409])
        refused = next(response for response in responses if response.status_code == 409)
        self.assertIn(refused.data["code"], ("clip_rendering", "project_rendering"))
        delay.assert_called_once_with(str(clip.pk))
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).count(), 1)
        self.assertEqual(self.balances(), (Decimal("95.00"), Decimal("5.00")))

    def test_a_double_click_on_retry_reserves_once_and_the_second_is_told_it_renders(self):
        _project, (_clip, failed) = self.finished()

        statuses, responses, delay, _ingestion = self.race(clip_url(failed, "retry"))

        self.assertEqual(statuses, [202, 409])
        refused = next(response for response in responses if response.status_code == 409)
        self.assertEqual(refused.data["code"], "clip_rendering")
        delay.assert_called_once_with(str(failed.pk))
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).count(), 1)

    def test_a_double_click_on_retry_and_rerender_together_reserves_once(self):
        project, (_clip, failed) = self.finished()

        barrier = threading.Barrier(2)
        responses = []

        def request(url):
            client = APIClient()
            client.force_authenticate(user=self.user)
            client.credentials(HTTP_X_WORKSPACE_ID=str(self.workspace.pk))
            try:
                barrier.wait(10)
                responses.append(client.post(url, {}, format="json"))
            finally:
                connection.close()

        with patch(CLIP_DELAY):
            threads = [
                threading.Thread(target=request, args=(clip_url(failed, "retry"),)),
                threading.Thread(target=request, args=(project_url(project, "rerender"),)),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)

        self.assertEqual(sorted(response.status_code for response in responses), [202, 409])
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).count(), 1)

    def test_a_double_click_on_redispatch_reserves_once(self):
        creation = reserve_funds(self.wallet.id, Decimal("12.50"))
        rollback_reservation(creation.id)
        project = VideoProject.objects.create(
            workspace=self.workspace, uploaded_by=self.user, title="Falló", source_file="videos/raw/f.mp4",
            status=VideoProject.Status.FAILED, pipeline_stage=PipelineStage.FAILED,
            pipeline_stage_status={"audio_extracted": "completed"}, pipeline_error_code="CapacityTimeoutError",
            metadata={"reservation_id": str(creation.id)},
        )

        statuses, _responses, _delay, ingestion = self.race(project_url(project, "redispatch"))

        self.assertEqual(statuses, [202, 202])  # the second one reuses the first's reservation
        self.assertEqual(ingestion.call_count, 2)  # two messages, but only the last chain stored runs
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).count(), 1)
        self.assertEqual(self.balances(), (Decimal("87.50"), Decimal("12.50")))

    def test_the_restore_holds_the_project_lock_while_a_paid_render_waits(self):
        """
        The restore decides and writes under the project row lock. A paid render
        that arrives meanwhile waits for it and then finds the clip restored, so it
        resets it to DRAFT again and renders it. Without the lock the render would
        commit in between and the restore would put its clip back to COMPLETED.
        """
        from apps.videos.tasks import ingestion

        project, (clip, _failed) = self.finished()
        with patch(CLIP_DELAY):
            self.assertEqual(self.client.post(clip_url(clip, "render"), {}, format="json").status_code, 202)
        rollback_reservation(self.clip_render(project).pk)
        VideoProject.objects.filter(pk=project.pk).update(
            status=VideoProject.Status.FAILED, pipeline_stage=PipelineStage.FAILED,
        )

        real_read = ingestion._rerendered_clips_to_restore
        reads = []
        second_read = threading.Event()
        render_done = threading.Event()
        responses = []

        def read(metadata):
            if threading.current_thread().name == "restore":
                reads.append(metadata)
                if len(reads) == 2:  # the read under the lock: let the render try now
                    second_read.set()
                    render_done.wait(3)
            return real_read(metadata)

        def restore():
            try:
                ingestion._restore_rerendered_clips(project.pk)
            finally:
                connection.close()

        def render():
            client = APIClient()
            client.force_authenticate(user=self.user)
            client.credentials(HTTP_X_WORKSPACE_ID=str(self.workspace.pk))
            try:
                responses.append(client.post(clip_url(clip, "render"), {}, format="json"))
                render_done.set()
            finally:
                connection.close()

        with patch.object(ingestion, "_rerendered_clips_to_restore", side_effect=read), patch(CLIP_DELAY):
            restorer = threading.Thread(target=restore, name="restore")
            restorer.start()
            self.assertTrue(second_read.wait(10))
            renderer = threading.Thread(target=render, name="render")
            renderer.start()
            restorer.join(30)
            renderer.join(30)

        self.assertEqual([response.status_code for response in responses], [202])
        self.assertEqual(self.clip_render(project).status, RESERVED)
        self.assertEqual(VideoClip.objects.get(pk=clip.pk).status, DRAFT)
