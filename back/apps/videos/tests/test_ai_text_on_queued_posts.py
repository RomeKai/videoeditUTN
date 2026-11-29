"""
The AI text and a post that is already queued (documents/ia/05, «Pedido en camino»).

A QUEUED post's text is final (the API says «su texto no cambia», and a PATCH is a 409), so the AI
never writes it (tasks/social._SEO_FROZEN_STATUSES) and its request ends. A post whose AI text will
take the place of its caption waits for it before it is queued (scheduled_posts.waits_for_ai_text):
no caption of its own, or a «Regenerar» over the user's caption. A caption saved with the request or
after it does not wait: what goes out is what the API showed for the queued post.
"""
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.integrations.models import SocialProfile
from apps.integrations.tests.helpers import PUBLISH, PUBLISHED, give_social_profile
from apps.videos.models import ScheduledPost, VideoClip
from apps.videos.services.seo_engine import compose_caption
from apps.videos.tasks import dispatch_scheduled_posts_batch, process_video_seo, upload_to_social_network
from apps.videos.tasks.social import _fail_seo_post
from apps.videos.tests.test_publisher import PRESIGN
from apps.videos.tests.test_seo_regenerate_state import SeoStateHarness
from apps.videos.tests.test_seo_task import CAPTION, TAGS

Status, Platform = ScheduledPost.Status, ScheduledPost.Platform


class QueuedPostHarness(SeoStateHarness):
    def setUp(self):
        super().setUp()
        give_social_profile(self.project.workspace, "PROFILE-KEY")
        SocialProfile.objects.filter(workspace=self.project.workspace).update(
            networks={Platform.INSTAGRAM_REELS: 'connected'},
        )
        VideoClip.objects.filter(pk=self.clip.pk).update(status=VideoClip.Status.COMPLETED, s3_object_key="clips/a.mp4")
        self.api = APIClient()
        self.api.force_authenticate(self.project.workspace.owner)
        self.headers = {"HTTP_X_WORKSPACE_ID": str(self.project.workspace_id)}

    def dispatch(self):
        with patch.object(upload_to_social_network, "apply_async"):
            dispatch_scheduled_posts_batch()
        self.post.refresh_from_db()
        return self.post.status

    def publish(self):
        """The worker: what it sends to the provider."""
        with patch(PRESIGN, return_value="https://r2.test/a.mp4?sig=1"), \
                patch(PUBLISH, return_value=PUBLISHED) as send:
            upload_to_social_network.apply(args=[str(self.post.pk)])
        self.post.refresh_from_db()
        self.assertEqual(self.post.status, Status.PUBLISHED)
        return send.call_args.args[1].text

    def regenerate(self):
        response = self.api.post(reverse("scheduled-post-regenerate-seo", args=[self.post.pk]), **self.headers)
        self.assertEqual((response.status_code, response.json()["seo_status"]), (202, "pending"), response.content)

    def captioned_post_due_soon(self):
        self.set_post(
            status=Status.SCHEDULED, publish_at=timezone.now() + timedelta(minutes=30),
            caption="Lo escribí yo", hashtags=["mio"], generated_caption="Viejo", generated_hashtags=["viejo"],
            seo_requested_at=None,
        )


class RegenerateOverTheUsersCaptionTests(QueuedPostHarness, TestCase):
    def test_the_post_waits_for_the_new_text_and_goes_out_with_it(self):
        """Review: the dispatcher queued it with the text on its way, and the new text replaced the user's
        caption on a QUEUED post nobody could edit any more."""
        self.captioned_post_due_soon()
        self.regenerate()

        self.assertEqual(self.dispatch(), Status.SCHEDULED)  # waits: the new text takes its caption's place

        self.assertEqual(self.run_task(regenerate=True), "SEO Success")
        shown = self.seo_status()
        self.assertEqual((shown["status"], shown["caption"], shown["seo_status"]), ("SCHEDULED", CAPTION, "ready"))
        # The text is there while it can still be edited; then it is queued and goes out as shown.
        self.assertEqual(self.dispatch(), Status.QUEUED)
        self.assertEqual(self.publish(), f"{CAPTION}\n\n" + " ".join(f"#{tag}" for tag in TAGS))

    def test_a_failed_regeneration_lets_the_post_go_out_with_its_caption(self):
        """Never stuck: the request ends, and the post no longer waits."""
        self.captioned_post_due_soon()
        self.regenerate()
        self.fail_generation()

        self.assertEqual(self.run_task(regenerate=True), "SEO Failed")

        self.assertEqual(self.dispatch(), Status.QUEUED)
        self.assertEqual(self.publish(), "Lo escribí yo\n\n#mio")

    def test_a_caption_saved_after_the_regeneration_no_longer_waits(self):
        """The user's text after the request wins over it (_generate_post_metadata keeps it)."""
        self.captioned_post_due_soon()
        self.set_post(publish_at=timezone.now() + timedelta(minutes=5))  # close to its time: not held (ai_text_hold)
        self.regenerate()
        response = self.api.patch(
            reverse("scheduled-post-detail", args=[self.post.pk]), {"caption": "Mejor así"}, format="json", **self.headers,
        )
        self.assertEqual(response.status_code, 200, response.content)

        self.assertEqual(self.dispatch(), Status.QUEUED)
        self.assertEqual(self.run_task(regenerate=True), "SEO Skipped")
        self.assertEqual(self.publish(), "Mejor así\n\n#mio")


class QueuedTextIsFinalTests(QueuedPostHarness, TestCase):
    def test_the_ai_text_never_changes_a_queued_post_and_its_request_ends(self):
        asked = timezone.now()
        self.set_post(
            status=Status.QUEUED, caption="Lo escribí yo", hashtags=["mio"], seo_requested_at=asked,
            text_edited_at=asked,
        )

        self.assertEqual(self.run_task(regenerate=True), "SEO Skipped")

        self.generate.assert_not_called()  # nothing paid for a text that cannot land
        self.post.refresh_from_db()
        self.assertEqual((self.post.caption, self.post.hashtags, self.post.generated_caption), ("Lo escribí yo", ["mio"], None))
        self.assertIsNone(self.post.seo_requested_at)
        self.assertEqual(self.seo_status()["seo_status"], "none")  # not "pending" forever

    def test_a_text_that_lands_after_the_post_was_queued_is_not_stored(self):
        self.set_post(status=Status.SCHEDULED, caption="Lo escribí yo", seo_requested_at=timezone.now())
        generated = self.generate.return_value

        def queued_meanwhile(request):
            ScheduledPost.objects.filter(pk=self.post.pk).update(status=Status.QUEUED)
            return generated

        self.generate.side_effect = queued_meanwhile

        self.assertEqual(self.run_task(regenerate=True), "SEO Skipped")

        self.post.refresh_from_db()
        self.assertEqual((self.post.status, self.post.caption, self.post.generated_caption), (Status.QUEUED, "Lo escribí yo", None))
        self.assertIsNone(self.post.seo_requested_at)

    def test_a_queued_post_never_reads_pending(self):
        """Review of #212: its text is final, so no text is on its way, whatever its request says."""
        asked = timezone.now()
        self.set_post(
            status=Status.SCHEDULED, publish_at=timezone.now() + timedelta(minutes=5), caption="Mío", hashtags=[],
            seo_requested_at=asked, text_edited_at=asked,
        )
        self.assertEqual(self.dispatch(), Status.QUEUED)  # its caption came with the request: it does not wait

        shown = self.seo_status()
        self.assertEqual((shown["status"], shown["seo_status"]), ("QUEUED", "none"))


class HeldUntilItsTimeIsCloseTests(QueuedPostHarness, TestCase):
    """
    Review of #212: a post scheduled within the hour with the person's caption was queued by the next
    run, an hour early, and the hashtags the AI wrote a minute later were thrown away. While its text
    is on its way it now stays SCHEDULED until its time is close (scheduled_posts.ai_text_hold).
    """

    def captioned_post(self, minutes, **fields):
        asked = timezone.now()
        self.set_post(**{
            "status": Status.SCHEDULED, "publish_at": timezone.now() + timedelta(minutes=minutes), "caption": "Mío",
            "hashtags": [], "seo_requested_at": asked, "text_edited_at": asked, **fields,
        })

    def test_it_is_not_queued_an_hour_early_and_goes_out_with_the_hashtags_that_landed(self):
        self.captioned_post(40)

        self.assertEqual(self.dispatch(), Status.SCHEDULED)
        shown = self.seo_status()
        self.assertEqual((shown["status"], shown["seo_status"], shown["hashtags"]), ("SCHEDULED", "pending", []))

        self.assertEqual(self.run_task(), "SEO Success")
        shown = self.seo_status()
        self.assertEqual((shown["caption"], shown["hashtags"], shown["seo_status"]), ("Mío", TAGS, "ready"))
        # What the API shows is what goes out.
        self.assertEqual(self.dispatch(), Status.QUEUED)
        self.assertEqual(self.publish(), "Mío\n\n" + " ".join(f"#{tag}" for tag in TAGS))

    def test_close_to_its_time_it_is_queued_with_what_it_has(self):
        """Never late because of a text that only adds hashtags."""
        from apps.videos.services.scheduled_posts import ai_text_hold

        self.captioned_post(ai_text_hold().total_seconds() / 60 - 1)

        self.assertEqual(self.dispatch(), Status.QUEUED)
        self.assertEqual(self.publish(), "Mío")

    def test_it_is_queued_half_an_hour_before_its_time_with_its_exact_eta(self):
        """Review of #218: ten minutes left the dispatcher no slack on a worker busy with renders."""
        from apps.videos.services.scheduled_posts import ai_text_hold

        self.assertEqual(ai_text_hold(), timedelta(minutes=30))
        self.captioned_post(31)
        self.assertEqual(self.dispatch(), Status.SCHEDULED)

        self.captioned_post(29)
        with patch.object(upload_to_social_network, "apply_async") as queued:
            dispatch_scheduled_posts_batch()

        self.post.refresh_from_db()
        self.assertEqual(self.post.status, Status.QUEUED)
        queued.assert_called_once_with(args=[self.post.pk], eta=self.post.publish_at)

    def test_the_hold_is_a_setting(self):
        self.captioned_post(20)
        with self.settings(POST_AI_TEXT_HOLD_MINUTES=10):
            self.assertEqual(self.dispatch(), Status.SCHEDULED)
        with self.settings(POST_AI_TEXT_HOLD_MINUTES=60):  # as long as the dispatcher's window: off
            self.assertEqual(self.dispatch(), Status.QUEUED)

    def test_an_overdue_post_is_queued_with_what_it_has(self):
        self.captioned_post(-5)

        self.assertEqual(self.dispatch(), Status.QUEUED)

    def test_once_the_request_ends_it_is_queued_as_before(self):
        self.captioned_post(40)
        self.fail_generation()
        self.assertEqual(self.run_task(), "SEO Failed")

        self.assertEqual(self.dispatch(), Status.QUEUED)
        self.assertEqual(self.publish(), "Mío")

    def test_a_request_that_was_lost_does_not_hold_it(self):
        from apps.videos.services.scheduled_posts import seo_request_window

        lost = timezone.now() - seo_request_window() - timedelta(minutes=1)
        self.captioned_post(40, seo_requested_at=lost, text_edited_at=lost)

        self.assertEqual(self.dispatch(), Status.QUEUED)

    def test_a_post_with_no_request_is_queued_within_the_hour_as_before(self):
        self.captioned_post(40, seo_requested_at=None, text_edited_at=None)

        self.assertEqual(self.dispatch(), Status.QUEUED)

    def test_a_text_asked_for_while_the_dispatcher_runs_is_seen_under_its_lock(self):
        """The same filter under the row lock: a post that asked for a text after the query is left."""
        self.captioned_post(40, seo_requested_at=None, text_edited_at=None)
        real = ScheduledPost.objects.select_for_update

        def regenerar_meanwhile(*args, **kwargs):
            asked = timezone.now()  # with a caption saved with it: held, not waiting (waits_for_ai_text)
            ScheduledPost.objects.filter(pk=self.post.pk).update(seo_requested_at=asked, text_edited_at=asked)
            return real(*args, **kwargs)

        with patch.object(ScheduledPost.objects, "select_for_update", side_effect=regenerar_meanwhile):
            self.assertEqual(self.dispatch(), Status.SCHEDULED)


class TypedWhileTheTextIsGeneratedTests(QueuedPostHarness, TestCase):
    """
    Review of #222: the panel lets the person write while the AI text is generated. A caption typed
    then, with no hashtags, went out with the AI hashtags that landed later and the screen never
    showed. With `replaces_ai_text`, a part left empty while the text is on its way is the person's.
    """

    def draft_with_its_text_on_its_way(self):
        self.set_post(status=Status.DRAFT, seo_requested_at=timezone.now())
        self.assertEqual(self.seo_status()["seo_status"], "pending")

    def save(self, **body):
        response = self.api.patch(
            reverse("scheduled-post-detail", args=[self.post.pk]), body, format="json", **self.headers,
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.post.refresh_from_db()
        return response.json()

    def test_typed_then_scheduled_before_the_text_lands_goes_out_exactly_as_typed(self):
        self.draft_with_its_text_on_its_way()
        later = timezone.now() + timedelta(days=2)

        shown = self.save(caption="Mi texto", hashtags=[], replaces_ai_text=True, publish_at=later.isoformat())
        self.assertEqual((shown["status"], shown["caption"], shown["hashtags"]), ("SCHEDULED", "Mi texto", []))

        self.assertEqual(self.run_task(), "SEO Success")  # the text lands on the scheduled post
        shown = self.seo_status()
        self.assertEqual((shown["caption"], shown["hashtags"]), ("Mi texto", []))
        self.assertEqual(shown["generated_hashtags"], TAGS)  # kept apart, never what goes out

        self.set_post(publish_at=timezone.now())
        self.assertEqual(self.dispatch(), Status.QUEUED)
        self.assertEqual(self.publish(), "Mi texto")

    def test_typed_then_published_now_goes_out_exactly_as_typed(self):
        self.draft_with_its_text_on_its_way()

        with patch.object(dispatch_scheduled_posts_batch, "apply_async"):
            shown = self.save(caption="Mi texto", hashtags=[], replaces_ai_text=True, publish_at=None)
        self.assertEqual((shown["caption"], shown["hashtags"]), ("Mi texto", []))

        self.run_task()  # whatever the generation does now
        self.assertEqual(self.dispatch(), Status.QUEUED)
        self.assertEqual(self.publish(), "Mi texto")

    def test_hashtags_typed_with_no_caption_keep_the_caption_empty(self):
        self.draft_with_its_text_on_its_way()
        later = timezone.now() + timedelta(days=2)

        self.save(caption="", hashtags=["mio"], replaces_ai_text=True, publish_at=later.isoformat())
        self.run_task()

        shown = self.seo_status()
        self.assertEqual((shown["caption"], shown["hashtags"]), ("", ["mio"]))

    def test_both_parts_empty_published_now_waits_for_the_ai_text(self):
        """Review of #218: typed and erased before the text landed, it went out with `''` and no
        `allow_empty_text`. Nothing is the person's, so the post waits for the text and goes out with it."""
        self.draft_with_its_text_on_its_way()

        with patch.object(dispatch_scheduled_posts_batch, "apply_async"):
            shown = self.save(caption="", hashtags=[], replaces_ai_text=True, publish_at=None)
        self.assertEqual((shown["status"], shown["seo_status"]), ("SCHEDULED", "pending"))
        self.assertEqual((self.post.caption_cleared, self.post.hashtags_cleared), (False, False))

        self.assertEqual(self.dispatch(), Status.SCHEDULED)  # waits: it has no text to go out with

        self.assertEqual(self.run_task(), "SEO Success")
        self.assertEqual(self.dispatch(), Status.QUEUED)
        self.assertEqual(self.publish(), compose_caption(CAPTION, TAGS))

    def test_both_parts_empty_then_the_text_fails_never_goes_out_empty(self):
        self.draft_with_its_text_on_its_way()
        with patch.object(dispatch_scheduled_posts_batch, "apply_async"):
            self.save(caption="", hashtags=[], replaces_ai_text=True, publish_at=None)

        _fail_seo_post(str(self.post.pk), "seo_generation_failed")

        self.post.refresh_from_db()
        self.assertEqual(self.post.status, Status.FAILED)

    def test_the_caption_erased_after_the_hashtags_were_removed_waits_too(self):
        self.draft_with_its_text_on_its_way()
        self.save(caption="Mi texto", hashtags=[], replaces_ai_text=True)

        with patch.object(dispatch_scheduled_posts_batch, "apply_async"):
            self.save(caption="", replaces_ai_text=True, publish_at=None)

        self.assertEqual((self.post.caption_cleared, self.post.hashtags_cleared), (False, False))
        self.assertEqual(self.dispatch(), Status.SCHEDULED)
        self.assertEqual(self.run_task(), "SEO Success")
        self.assertEqual(self.dispatch(), Status.QUEUED)
        self.assertEqual(self.publish(), compose_caption(CAPTION, TAGS))

    def test_a_caption_marked_removed_before_does_not_let_it_out_empty(self):
        """Review of #223: the caption was marked removed by an earlier save (with hashtags of the
        person's); emptying the hashtags then, with or without the caption in the PATCH, left the
        mark and the post went out with `''`."""
        for name, body in (
            ("both parts", {"caption": "", "hashtags": [], "replaces_ai_text": True}),
            ("only the hashtags", {"hashtags": [], "replaces_ai_text": True}),
            ("only the hashtags, no flag", {"hashtags": []}),
        ):
            with self.subTest(name):
                self.set_post(
                    status=Status.DRAFT, seo_requested_at=timezone.now(), caption="", hashtags=[],
                    caption_cleared=False, hashtags_cleared=False, text_edited_at=None,
                )
                self.save(caption="", hashtags=["mio"], replaces_ai_text=True)
                self.assertTrue(self.post.caption_cleared)

                with patch.object(dispatch_scheduled_posts_batch, "apply_async"):
                    shown = self.save(publish_at=None, **body)

                self.assertEqual((shown["status"], shown["seo_status"]), ("SCHEDULED", "pending"))
                self.assertEqual((self.post.caption_cleared, self.post.hashtags_cleared), (False, False))
                self.assertEqual(self.dispatch(), Status.SCHEDULED)

    def test_without_the_flag_an_empty_part_still_means_the_ais(self):
        """A form opened while the text was generated (review of #214) must not erase it."""
        self.draft_with_its_text_on_its_way()
        later = timezone.now() + timedelta(days=2)

        self.save(caption="Mi texto", hashtags=[], publish_at=later.isoformat())
        self.assertEqual(self.run_task(), "SEO Success")

        shown = self.seo_status()
        self.assertEqual((shown["caption"], shown["hashtags"]), ("Mi texto", TAGS))

    def test_the_flag_with_no_text_and_no_request_is_ignored(self):
        self.set_post(status=Status.DRAFT, seo_requested_at=None)

        self.save(caption="Mi texto", hashtags=[], replaces_ai_text=True)

        self.assertEqual((self.post.caption_cleared, self.post.hashtags_cleared), (False, False))

    def test_a_request_that_was_lost_is_not_a_text_on_its_way(self):
        from apps.videos.services.scheduled_posts import seo_request_window

        self.set_post(status=Status.DRAFT, seo_requested_at=timezone.now() - seo_request_window() - timedelta(minutes=1))

        self.save(caption="Mi texto", hashtags=[], replaces_ai_text=True)

        self.assertFalse(self.post.hashtags_cleared)

    def test_a_later_save_without_the_flag_does_not_bring_the_ais_back(self):
        self.draft_with_its_text_on_its_way()
        self.save(caption="Mi texto", hashtags=[], replaces_ai_text=True)

        self.save(caption="Mi texto, mejor", hashtags=[])  # a tab of the earlier web app sends both parts
        self.run_task()

        self.assertEqual(self.seo_status()["hashtags"], [])

    def test_regenerar_brings_the_ai_text_back(self):
        self.draft_with_its_text_on_its_way()
        self.save(caption="Mi texto", hashtags=[], replaces_ai_text=True)
        self.run_task()

        self.regenerate()
        self.assertEqual(self.run_task(regenerate=True), "SEO Success")

        shown = self.seo_status()
        self.assertEqual((shown["caption"], shown["hashtags"]), (CAPTION, TAGS))


class PublishNowWithACaptionTests(QueuedPostHarness, TestCase):
    """
    «Publicar ahora» with a caption of its own, in a project with SEO, goes out as the API's answer showed
    it. Review of #212: the AI text was asked for it, its message was sent before the dispatcher's, and a
    worker that took it first stored hashtags on the SCHEDULED post that then went out unseen.
    """

    def create_now(self, **body):
        ScheduledPost.objects.filter(pk=self.post.pk).delete()
        order = []
        with patch.object(process_video_seo, "delay", side_effect=lambda *a, **k: order.append("seo")), \
                patch.object(dispatch_scheduled_posts_batch, "apply_async", side_effect=lambda *a, **k: order.append("dispatch")), \
                self.captureOnCommitCallbacks(execute=True):
            created = self.api.post(reverse("scheduled-post-list"), {
                "video_clip": str(self.clip.pk), "platform": Platform.INSTAGRAM_REELS, **body,
            }, format="json", **self.headers)
        self.assertEqual(created.status_code, 201, created.content)
        self.post = ScheduledPost.objects.get(pk=created.json()["id"])
        return created.json(), order

    def test_no_ai_text_is_asked_and_it_goes_out_as_shown(self):
        body, order = self.create_now(caption="Solo mi texto")

        self.assertEqual(order, ["dispatch"])  # no SEO message to race the dispatcher
        self.assertEqual((body["caption"], body["hashtags"], body["seo_status"]), ("Solo mi texto", [], "none"))
        self.assertIsNone(self.post.seo_requested_at)
        self.assertEqual(self.dispatch(), Status.QUEUED)
        self.assertEqual(self.publish(), "Solo mi texto")

    def test_scheduled_for_later_it_still_gets_the_ai_text(self):
        """Programar: the text lands on a post the API shows and the user can change before it is queued."""
        body, order = self.create_now(caption="Solo mi texto", publish_at=(timezone.now() + timedelta(days=1)).isoformat())

        self.assertEqual((order, body["seo_status"]), (["seo"], "pending"))

    def test_without_a_caption_it_waits_for_the_text(self):
        body, order = self.create_now()

        self.assertEqual((order, body["seo_status"]), (["seo"], "pending"))
        self.assertEqual(self.dispatch(), Status.SCHEDULED)

    def test_a_draft_sent_now_with_a_caption_does_not_take_the_text_on_its_way(self):
        """The E1 panel: its draft asked for the text; the user writes a caption and publishes it now."""
        self.set_post(status=Status.DRAFT, publish_at=timezone.now(), seo_requested_at=timezone.now())
        with patch.object(dispatch_scheduled_posts_batch, "apply_async"), self.captureOnCommitCallbacks(execute=True):
            response = self.api.patch(
                reverse("scheduled-post-detail", args=[self.post.pk]),
                {"caption": "Mi texto", "hashtags": [], "publish_at": None}, format="json", **self.headers,
            )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.json()["hashtags"], response.json()["seo_status"]), ([], "none"))

        # The generation that was already running ends without storing anything.
        self.assertEqual(self.run_task(), "SEO Skipped")
        self.post.refresh_from_db()
        self.assertEqual((self.post.status, self.post.generated_hashtags), (Status.SCHEDULED, None))
        self.assertEqual(self.dispatch(), Status.QUEUED)
        self.assertEqual(self.publish(), "Mi texto")

    def test_a_text_whose_request_ended_while_it_was_generated_is_not_stored(self):
        self.set_post(status=Status.SCHEDULED, caption="Mi texto", seo_requested_at=timezone.now())

        def request_ended_meanwhile(request):
            ScheduledPost.objects.filter(pk=self.post.pk).update(seo_requested_at=None)
            return self.generate.return_value

        generated = self.generate.return_value
        self.generate.side_effect = request_ended_meanwhile
        self.generate.return_value = generated

        self.assertEqual(self.run_task(), "SEO Skipped")
        self.post.refresh_from_db()
        self.assertEqual((self.post.status, self.post.generated_caption), (Status.SCHEDULED, None))


class DispatcherWithEmptyColumnsTests(QueuedPostHarness, TestCase):
    """Review of #212 (P3): what the dispatcher queues, with the NULL columns of waiting_for_ai_text."""

    def queued(self, **fields):
        self.set_post(status=Status.SCHEDULED, publish_at=timezone.now() - timedelta(minutes=1), **fields)
        return self.dispatch() == Status.QUEUED

    def test_cases(self):
        now = timezone.now()
        cases = {
            "no request, no caption": (dict(caption="", seo_requested_at=None, text_edited_at=None, generated_caption="g"), True),
            "no request, caption, edited null": (dict(caption="c", seo_requested_at=None, text_edited_at=None), True),
            "no request, caption, edited set": (dict(caption="c", seo_requested_at=None, text_edited_at=now), True),
            "pending, caption, edited null": (dict(caption="c", seo_requested_at=now, text_edited_at=None), False),
            "pending, caption, edited after": (dict(caption="c", seo_requested_at=now, text_edited_at=now + timedelta(seconds=1)), True),
            "pending, caption, edited equal": (dict(caption="c", seo_requested_at=now, text_edited_at=now), True),
            "pending, caption, edited before": (dict(caption="c", seo_requested_at=now, text_edited_at=now - timedelta(seconds=1)), False),
            "pending, no caption, edited after": (dict(caption="", seo_requested_at=now, text_edited_at=now + timedelta(seconds=1)), False),
        }
        got = {name: self.queued(**fields) for name, (fields, _) in cases.items()}
        self.assertEqual(got, {name: queued for name, (_, queued) in cases.items()})
