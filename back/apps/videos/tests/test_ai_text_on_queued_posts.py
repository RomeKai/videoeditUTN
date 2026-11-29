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
from apps.videos.services.scheduled_posts import waits_for_ai_text
from apps.videos.tasks import dispatch_scheduled_posts_batch, upload_to_social_network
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

    def test_publish_now_with_a_caption_goes_out_as_the_api_showed_it(self):
        """Review: «Publicar ahora» with a caption only, in a project with SEO: the AI hashtags landed on the
        QUEUED post before the worker read it, and went out unconfirmed."""
        ScheduledPost.objects.filter(pk=self.post.pk).delete()
        with patch("apps.videos.tasks.process_video_seo.delay"), \
                patch("apps.videos.tasks.dispatch_scheduled_posts_batch.apply_async"), \
                self.captureOnCommitCallbacks(execute=True):
            created = self.api.post(reverse("scheduled-post-list"), {
                "video_clip": str(self.clip.pk), "platform": Platform.INSTAGRAM_REELS, "caption": "Solo mi texto",
            }, format="json", **self.headers)
        self.assertEqual(created.status_code, 201, created.content)
        self.assertEqual(created.json()["seo_status"], "pending")
        self.post = ScheduledPost.objects.get(pk=created.json()["id"])
        self.assertFalse(waits_for_ai_text(self.post))  # its caption came with the request

        self.assertEqual(self.dispatch(), Status.QUEUED)
        # The worker is late (renders on the same pool): the AI text comes first, and does not land.
        self.assertEqual(self.run_task(), "SEO Skipped")
        shown = self.seo_status()
        self.assertEqual((shown["caption"], shown["hashtags"], shown["seo_status"]), ("Solo mi texto", [], "none"))

        self.assertEqual(self.publish(), "Solo mi texto")
