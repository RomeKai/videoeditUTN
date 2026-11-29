"""
Rehearsal 8 (ensayo8/p15.js): in a project with SEO the AI text arrived, the person wrote their own
caption and removed all 7 hashtag chips. The panel showed «0 de 15 hashtags» and only their text, and
the provider got their caption plus the 7 AI hashtags: an empty list fell back to `generated_hashtags`.

A part the user empties over the AI's (`caption_cleared`, `hashtags_cleared`) now goes out empty, as
the API shows it. Emptied before any AI text it still means "the AI's", as before.
"""
from datetime import timedelta
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from apps.integrations.tests.helpers import PUBLISHED
from apps.videos.models import ScheduledPost
from apps.videos.services.scheduled_posts import HAS_TEXT, has_text
from apps.videos.services.seo_engine import compose_caption
from apps.videos.tasks import dispatch_scheduled_posts_batch, upload_to_social_network
from apps.videos.tests.test_scheduled_posts_write import PostsWriteHarness, detail
from apps.videos.tests.test_seo_task import CAPTION, SeoTaskHarness, generated

Status, Platform = ScheduledPost.Status, ScheduledPost.Platform
PRESIGN = "apps.videos.services.storage_service.CloudflareR2Manager.generate_presigned_url"
AI_CAPTION = "Ahorrar es más fácil de lo que pensás: tres pasos para empezar hoy."
AI_TAGS = ["ahorrar", "dinero", "finanzas", "finanzaspersonales", "consejos", "exito", "inversion"]
MINE = "[E8-C] Solo mi texto. Nada de la IA."


class ClearedTextGoesOutAsShownTests(PostsWriteHarness):
    """The panel's flow: its draft got the AI text, the person edits it and publishes now (one PATCH)."""

    def setUp(self):
        super().setUp()
        self.project, self.clip = self.make_clip(self.home, "Ahorro", seo=True)
        self.send_post.return_value = PUBLISHED
        presign = patch(PRESIGN, return_value="https://r2.test/clips/a.mp4?sig=1")
        presign.start()
        self.addCleanup(presign.stop)

    def ai_draft(self):
        return self.make_post(
            platform=Platform.YOUTUBE_SHORTS, status=Status.DRAFT,
            generated_caption=AI_CAPTION, generated_hashtags=AI_TAGS,
        )

    def publish_now(self, post, **text):
        response = self.patch_post(post, publish_at=None, **text)
        self.assertEqual(response.status_code, 200, response.content)
        dispatch_scheduled_posts_batch()
        post.refresh_from_db()
        self.assertEqual(post.status, Status.QUEUED)
        upload_to_social_network.apply(args=[str(post.pk)])
        post.refresh_from_db()
        self.assertEqual(post.status, Status.PUBLISHED)
        self.send_post.assert_called_once()
        return response.json(), self.send_post.call_args.args[1].text

    def test_removing_every_ai_hashtag_sends_none(self):
        shown, sent = self.publish_now(self.ai_draft(), caption=MINE, hashtags=[])

        self.assertEqual((shown["caption"], shown["hashtags"]), (MINE, []))
        self.assertEqual(sent, MINE)
        after = self.client.get(detail(ScheduledPost.objects.get()), **self.ws).json()
        self.assertEqual((after["caption"], after["hashtags"]), (MINE, []))

    def test_removing_the_ai_caption_sends_only_the_hashtags(self):
        shown, sent = self.publish_now(self.ai_draft(), caption="", hashtags=["mio"])

        self.assertEqual((shown["caption"], shown["hashtags"]), ("", ["mio"]))
        self.assertEqual(sent, compose_caption("", ["mio"]))
        self.assertNotIn(AI_CAPTION, sent)

    def test_a_text_left_as_the_ai_wrote_it_still_goes_out(self):
        shown, sent = self.publish_now(self.ai_draft(), caption=AI_CAPTION, hashtags=AI_TAGS)

        self.assertEqual(sent, compose_caption(AI_CAPTION, AI_TAGS))
        self.assertEqual(sent, compose_caption(shown["caption"], shown["hashtags"]))

    def test_only_the_caption_in_the_patch_keeps_the_ai_hashtags(self):
        shown, sent = self.publish_now(self.ai_draft(), caption=MINE)

        self.assertEqual(shown["hashtags"], AI_TAGS)
        self.assertEqual(sent, compose_caption(MINE, AI_TAGS))

    def test_emptied_before_the_ai_text_the_ai_still_adds_it(self):
        # Scheduled with a caption of its own while the AI text was on its way: the AI adds the
        # hashtags when they land, as before (they were never shown and removed).
        post = self.make_post(platform=Platform.YOUTUBE_SHORTS, status=Status.DRAFT)
        ScheduledPost.objects.filter(pk=post.pk).update(seo_requested_at=timezone.now() - timedelta(seconds=5))

        response = self.patch_post(post, caption=MINE, hashtags=[], publish_at=self.later.isoformat())
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["hashtags"], [])
        ScheduledPost.objects.filter(pk=post.pk).update(
            generated_caption=AI_CAPTION, generated_hashtags=AI_TAGS, seo_requested_at=None,
        )

        shown = self.client.get(detail(post), **self.ws).json()
        self.assertEqual((shown["caption"], shown["hashtags"]), (MINE, AI_TAGS))

    def test_writing_hashtags_again_after_removing_them_sends_those(self):
        post = self.ai_draft()
        self.assertEqual(self.patch_post(post, hashtags=[]).json()["hashtags"], [])

        shown, sent = self.publish_now(post, caption=MINE, hashtags=["nuevo"])

        self.assertEqual(shown["hashtags"], ["nuevo"])
        self.assertEqual(sent, compose_caption(MINE, ["nuevo"]))


class RegenerarAfterClearingTests(SeoTaskHarness, TestCase):
    def setUp(self):
        super().setUp()
        ScheduledPost.objects.filter(pk=self.post.pk).update(
            generated_caption="Viejo", generated_hashtags=["viejo"], seo_requested_at=None,
            caption=MINE, hashtags=[], hashtags_cleared=True,
            text_edited_at=timezone.now() - timedelta(minutes=1),
        )

    def test_a_regenerar_asked_after_the_edit_brings_the_new_hashtags_back(self):
        self.ask()

        self.assertEqual(self.run_task(regenerate=True), "SEO Success")

        self.post.refresh_from_db()
        self.assertFalse(self.post.hashtags_cleared)
        self.assertEqual(self.post.caption_to_publish(), CAPTION)
        self.assertEqual(self.post.hashtags_to_publish(), self.post.generated_hashtags)
        self.assertTrue(self.post.generated_hashtags)

    def test_a_text_saved_after_the_regenerar_keeps_its_hashtags_removed(self):
        self.ask()
        ScheduledPost.objects.filter(pk=self.post.pk).update(text_edited_at=timezone.now() + timedelta(seconds=1))
        self.generate.return_value = generated(caption="Nuevo")

        self.assertEqual(self.run_task(regenerate=True), "SEO Success")

        self.post.refresh_from_db()
        self.assertTrue(self.post.hashtags_cleared)
        self.assertEqual((self.post.caption_to_publish(), self.post.hashtags_to_publish()), (MINE, []))


class WhatGoesOutRuleTests(SimpleTestCase):
    def post(self, **fields):
        return ScheduledPost(generated_caption=AI_CAPTION, generated_hashtags=AI_TAGS, **fields)

    def test_each_part_on_its_own(self):
        cases = (
            ({}, (AI_CAPTION, AI_TAGS)),
            ({"caption": MINE}, (MINE, AI_TAGS)),
            ({"hashtags_cleared": True}, (AI_CAPTION, [])),
            ({"caption_cleared": True}, ("", AI_TAGS)),
            ({"caption": MINE, "hashtags": ["mio"]}, (MINE, ["mio"])),
            ({"caption_cleared": True, "hashtags_cleared": True}, ("", [])),
        )
        for fields, expected in cases:
            with self.subTest(fields=fields):
                post = self.post(**fields)
                self.assertEqual((post.caption_to_publish(), post.hashtags_to_publish()), expected)


class HasTextFilterTests(PostsWriteHarness):
    def test_the_filter_and_the_api_agree(self):
        combos = (
            {}, {"caption_cleared": True}, {"hashtags_cleared": True},
            {"caption_cleared": True, "hashtags_cleared": True},
            {"caption_cleared": True, "hashtags_cleared": True, "hashtags": ["mio"]},
            {"caption_cleared": True, "hashtags_cleared": True, "caption": MINE},
        )
        for ai in (True, False):
            for fields in combos:
                with self.subTest(ai=ai, fields=fields):
                    generated_text = {"generated_caption": AI_CAPTION, "generated_hashtags": AI_TAGS} if ai else {}
                    post = self.make_post(**generated_text, **fields)
                    in_filter = ScheduledPost.objects.filter(HAS_TEXT, pk=post.pk).exists()
                    self.assertEqual(in_filter, has_text(post))
                    post.delete()
