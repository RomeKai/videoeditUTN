"""
Publishing checks the file that goes out (documents/ia/05, «Validación» and the publisher's codes).

- The duration limit (#201) reads the trim the clip was rendered with (VideoClip.rendered_*), which
  the render writes with its file, not a trim saved without rendering («Guardar» in the editor).
- A clip whose saved trim no longer matches its render does not go out until it is rendered again:
  400 `clip_render_outdated` in the API, FAILED `clip_render_outdated` in the publisher.
- Over the limit, the duration reads rounded up, never the limit itself (the E1 panel says the same).
"""
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from apps.integrations.models import SocialProfile
from apps.integrations.tests.helpers import PUBLISH, PUBLISHED
from apps.videos.models import ScheduledPost, VideoClip, VideoProject
from apps.videos.services.scheduled_posts import (
    CLIP_RENDER_OUTDATED, PostRefused, _check_duration, overlong_clip_duration, render_outdated,
)
from apps.videos.tasks import render_clip_task
from apps.videos.tasks.shared import PostConfigurationError
from apps.videos.tests.test_publisher import PublisherHarness
from apps.videos.tests.test_render_clip_claims import ClaimHarness

Status, Platform = ScheduledPost.Status, ScheduledPost.Platform
OUTDATED = {"video_clip": [CLIP_RENDER_OUTDATED], "code": "clip_render_outdated"}


class RenderedClipHarness(PublisherHarness):
    def setUp(self):
        super().setUp()
        SocialProfile.objects.filter(workspace=self.workspace).update(
            networks={platform: 'connected' for platform in Platform.values},
        )
        VideoProject.objects.filter(pk=self.project.pk).update(status=VideoProject.Status.COMPLETED)
        self.api = APIClient()
        self.api.force_authenticate(self.user)
        self.headers = {"HTTP_X_WORKSPACE_ID": str(self.workspace.pk)}

    def rendered(self, start, end, **fields):
        """The clip as a render leaves it: its trim, and the same trim with its file."""
        VideoClip.objects.filter(pk=self.clip.pk).update(
            start_time=start, end_time=end, rendered_start_time=start, rendered_end_time=end, **fields,
        )
        self.clip.refresh_from_db()

    def save_trim(self, **trim):
        """«Guardar» in the editor (contract clips.update): the trim changes, nothing is rendered."""
        response = self.api.patch(reverse("clip-detail", args=[self.clip.pk]), trim, format="json", **self.headers)
        self.assertEqual(response.status_code, 200, response.content)
        self.clip.refresh_from_db()
        self.assertEqual((self.clip.status, self.clip.s3_object_key), (VideoClip.Status.COMPLETED, "clips/a.mp4"))

    def create(self, platform=Platform.YOUTUBE_SHORTS):
        return self.api.post(reverse("scheduled-post-list"), {
            "video_clip": str(self.clip.pk), "platform": platform, "caption": "x", "hashtags": ["y"],
        }, format="json", **self.headers)


class TrimSavedWithoutRenderTests(RenderedClipHarness, TestCase):
    def test_the_old_render_does_not_go_out_as_a_short(self):
        """Review: rendered at 200 s, refused by YouTube, trimmed to 170 s without rendering: the 200 s file went out."""
        self.rendered(0, 200)
        refused = self.create()
        self.assertEqual(refused.json(), {"video_clip": ["El clip dura 3:20 y YouTube Shorts acepta hasta 3:00."]})

        self.save_trim(end_time=170)

        response = self.create()
        self.assertEqual((response.status_code, response.json()), (400, OUTDATED))
        # Not on TikTok either: it is the old cut, whatever the network.
        self.assertEqual(self.create(Platform.TIKTOK).json()["code"], "clip_render_outdated")
        self.assertFalse(ScheduledPost.objects.exists())

    def test_a_clip_rendered_before_the_rendered_trim_was_recorded(self):
        """Its file is the cut of the trim it had: the first trim saved without rendering keeps it."""
        VideoClip.objects.filter(pk=self.clip.pk).update(start_time=0, end_time=200)

        self.save_trim(end_time=170)

        self.assertEqual((self.clip.rendered_start_time, self.clip.rendered_end_time), (0, 200))
        self.assertEqual(self.create().json(), OUTDATED)

    def test_the_trim_put_back_as_rendered_goes_out_again(self):
        self.rendered(0, 30)
        self.save_trim(end_time=20)
        self.save_trim(end_time=30)

        self.assertEqual(self.create().status_code, 201)

    def test_a_queued_post_fails_without_sending_the_old_cut(self):
        self.rendered(0, 30)
        post = self.make_post(Platform.YOUTUBE_SHORTS)
        VideoClip.objects.filter(pk=self.clip.pk).update(end_time=20)  # saved while the post was queued

        with patch(PUBLISH, return_value=PUBLISHED) as publish, \
                patch("apps.videos.tasks.social._notify_post_failed") as notify:
            result = self.run_task(post)

        publish.assert_not_called()
        notify.assert_called_once_with(str(post.pk))
        self.assertIsInstance(result.result, PostConfigurationError)
        self.assertEqual(post.status, Status.FAILED)
        self.assertTrue(post.error_log.startswith("clip_render_outdated"), post.error_log)
        row = self.api.get(reverse("scheduled-post-detail", args=[post.pk]), **self.headers).json()
        self.assertEqual(
            (row["error_code"], row["error_message"]),
            ("clip_render_outdated", "El recorte guardado del clip todavía no se renderizó. Volvé a renderizarlo y reintentá."),
        )
        # «Reintentar» asks for the render first.
        retried = self.api.post(reverse("scheduled-post-retry", args=[post.pk]), **self.headers)
        self.assertEqual((retried.status_code, retried.json()), (400, OUTDATED))

    def test_the_limit_reads_the_rendered_file(self):
        self.rendered(0, 200)
        VideoClip.objects.filter(pk=self.clip.pk).update(end_time=170)
        self.clip.refresh_from_db()

        self.assertTrue(render_outdated(self.clip))
        self.assertEqual(overlong_clip_duration(self.clip, Platform.YOUTUBE_SHORTS), 200)


class RenderRecordsItsTrimTests(ClaimHarness, TestCase):
    def test_the_render_saves_the_trim_it_read_with_its_file(self):
        clip = self.make_clip()
        VideoClip.objects.filter(pk=clip.pk).update(start_time=2.5, end_time=40.25, rendered_start_time=0, rendered_end_time=5)

        with self.engine():
            result = render_clip_task.apply(args=[str(clip.id)])

        self.assertTrue(result.successful())
        clip.refresh_from_db()
        self.assertEqual(clip.status, VideoClip.Status.COMPLETED)
        self.assertEqual((clip.rendered_start_time, clip.rendered_end_time), (2.5, 40.25))
        self.assertFalse(render_outdated(clip))


class DurationMessageTests(RenderedClipHarness, TestCase):
    def test_a_clip_just_over_the_limit_never_reads_as_the_limit(self):
        """Review: 180.4 s on YouTube said «El clip dura 3:00 y YouTube Shorts acepta hasta 3:00.»"""
        self.rendered(10.0, 190.4)

        with self.assertRaises(PostRefused) as refused:
            _check_duration(self.clip, Platform.YOUTUBE_SHORTS)

        self.assertEqual(refused.exception.body, {"video_clip": ["El clip dura 3:01 y YouTube Shorts acepta hasta 3:00."]})
