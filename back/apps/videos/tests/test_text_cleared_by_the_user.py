"""
Rehearsal 8 (ensayo8/p15.js): in a project with SEO the AI text arrived, the person wrote their own
caption and removed all 7 hashtag chips. The panel showed «0 de 15 hashtags» and only their text, and
the provider got their caption plus the 7 AI hashtags: an empty list fell back to `generated_hashtags`.

A part the user empties over the AI text the client showed (`replaces_ai_text`: the panel and the
E2 form send it) now goes out empty, as the API shows it (`caption_cleared`, `hashtags_cleared`).
Emptied without it (before any AI text, a form opened while the text was on its way, an older web
app) it still means "the AI's", as before.
"""
from datetime import timedelta
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from apps.integrations.tests.helpers import PUBLISHED
from apps.videos.models import ScheduledPost
from apps.videos.services.scheduled_posts import HAS_TEXT, has_text, waiting_for_ai_text, waits_for_ai_text
from apps.videos.services.seo_engine import compose_caption
from apps.videos.tasks import dispatch_scheduled_posts_batch, upload_to_social_network
from apps.videos.tests.test_scheduled_posts_write import PostsWriteHarness, detail
from apps.videos.tests.test_seo_task import CAPTION, SeoTaskHarness, generated

Status, Platform = ScheduledPost.Status, ScheduledPost.Platform
PRESIGN = "apps.videos.services.storage_service.CloudflareR2Manager.generate_presigned_url"
AI_CAPTION = "Ahorrar es más fácil de lo que pensás: tres pasos para empezar hoy."
AI_TAGS = ["ahorrar", "dinero", "finanzas", "finanzaspersonales", "consejos", "exito", "inversion"]
MINE = "[E8-C] Solo mi texto. Nada de la IA."


class ClearedTextHarness(PostsWriteHarness):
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
        response = self.patch_post(post, publish_at=None, replaces_ai_text=True, **text)
        self.assertEqual(response.status_code, 200, response.content)
        dispatch_scheduled_posts_batch()
        post.refresh_from_db()
        self.assertEqual(post.status, Status.QUEUED)
        upload_to_social_network.apply(args=[str(post.pk)])
        post.refresh_from_db()
        self.assertEqual(post.status, Status.PUBLISHED)
        self.send_post.assert_called_once()
        return response.json(), self.send_post.call_args.args[1].text

    def publish_now_without_flag(self, post, **text):
        response = self.patch_post(post, publish_at=None, **text)
        self.assertEqual(response.status_code, 200, response.content)
        dispatch_scheduled_posts_batch()
        upload_to_social_network.apply(args=[str(post.pk)])
        post.refresh_from_db()
        self.assertEqual(post.status, Status.PUBLISHED)
        return response.json(), self.send_post.call_args.args[1].text


class ClearedTextGoesOutAsShownTests(ClearedTextHarness):
    """The panel's flow: its draft got the AI text, the person edits it and publishes now (one PATCH)."""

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

    def scheduled_while_the_text_is_on_its_way(self, **body):
        post = self.make_post(platform=Platform.YOUTUBE_SHORTS, status=Status.DRAFT)
        ScheduledPost.objects.filter(pk=post.pk).update(seo_requested_at=timezone.now() - timedelta(seconds=5))

        response = self.patch_post(post, caption=MINE, hashtags=[], publish_at=self.later.isoformat(), **body)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["hashtags"], [])
        ScheduledPost.objects.filter(pk=post.pk).update(
            generated_caption=AI_CAPTION, generated_hashtags=AI_TAGS, seo_requested_at=None,
        )
        return self.client.get(detail(post), **self.ws).json()

    def test_emptied_before_the_ai_text_without_the_flag_the_ai_still_adds_it(self):
        # Scheduled with a caption of its own while the AI text was on its way, by a screen that
        # does not say it showed the AI text: the AI adds the hashtags when they land, as before.
        shown = self.scheduled_while_the_text_is_on_its_way()

        self.assertEqual((shown["caption"], shown["hashtags"]), (MINE, AI_TAGS))

    def test_emptied_while_the_ai_text_was_on_its_way_stays_empty(self):
        # Review of #222: the panel lets the person write while the text is generated, and says so
        # (`replaces_ai_text`). What they left empty is theirs: the text that lands never fills it.
        # This test said the opposite before («the AI still adds it»).
        shown = self.scheduled_while_the_text_is_on_its_way(replaces_ai_text=True)

        self.assertEqual((shown["caption"], shown["hashtags"]), (MINE, []))

    def test_writing_hashtags_again_after_removing_them_sends_those(self):
        post = self.ai_draft()
        self.assertEqual(self.patch_post(post, hashtags=[], replaces_ai_text=True).json()["hashtags"], [])

        shown, sent = self.publish_now(post, caption=MINE, hashtags=["nuevo"])

        self.assertEqual(shown["hashtags"], ["nuevo"])
        self.assertEqual(sent, compose_caption(MINE, ["nuevo"]))


    def test_without_replaces_ai_text_an_empty_part_is_still_the_ais(self):
        # An older web app sends the empty values it showed, with no flag: it goes out as on dev.
        shown, sent = self.publish_now_without_flag(self.ai_draft(), caption=MINE, hashtags=[])

        self.assertEqual(shown["hashtags"], AI_TAGS)
        self.assertEqual(sent, compose_caption(MINE, AI_TAGS))


class EditFormRaceTests(ClearedTextHarness):
    """
    Review of #214: E2 «Editar y reprogramar» opened while the post showed «Generando texto…» (caption
    "" and no hashtags), the AI text landed with the form open, and the person only moved the time.
    The form sends the caption and hashtags it opened with: they must not remove a text it never showed.
    """

    def test_reschedule_only_while_the_ai_text_was_generating_sends_the_ai_text(self):
        post = self.make_post(platform=Platform.YOUTUBE_SHORTS, status=Status.SCHEDULED)
        ScheduledPost.objects.filter(pk=post.pk).update(seo_requested_at=timezone.now() - timedelta(seconds=5))
        opened = self.client.get(detail(post), **self.ws).json()
        self.assertEqual((opened["caption"], opened["hashtags"], opened["seo_status"]), ("", [], "pending"))
        ScheduledPost.objects.filter(pk=post.pk).update(
            generated_caption=AI_CAPTION, generated_hashtags=AI_TAGS, seo_requested_at=None,
        )

        moved = (self.later + timedelta(hours=1)).isoformat()
        response = self.patch_post(post, caption=opened["caption"], hashtags=opened["hashtags"], publish_at=moved)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.json()["caption"], response.json()["hashtags"]), (AI_CAPTION, AI_TAGS))
        ScheduledPost.objects.filter(pk=post.pk).update(publish_at=timezone.now() - timedelta(seconds=1))
        dispatch_scheduled_posts_batch()
        upload_to_social_network.apply(args=[str(post.pk)])
        post.refresh_from_db()
        self.assertEqual(post.status, Status.PUBLISHED)
        self.assertEqual(self.send_post.call_args.args[1].text, compose_caption(AI_CAPTION, AI_TAGS))


class OldTabEditTests(ClearedTextHarness):
    """
    Re-review of #214: the person removes the AI text in the new web app (with `replaces_ai_text`), then
    edits the post from a tab still running the previous bundle, whose E2 form always sends both parts,
    empty as it showed them, with no flag. That edit must not bring the removed AI text back.
    """

    def scheduled_with_ai_text(self):
        return self.make_post(
            platform=Platform.YOUTUBE_SHORTS, status=Status.SCHEDULED,
            generated_caption=AI_CAPTION, generated_hashtags=AI_TAGS,
        )

    def send_when_due(self, post):
        ScheduledPost.objects.filter(pk=post.pk).update(publish_at=timezone.now() - timedelta(seconds=1))
        dispatch_scheduled_posts_batch()
        upload_to_social_network.apply(args=[str(post.pk)])
        post.refresh_from_db()
        self.assertEqual(post.status, Status.PUBLISHED)
        return self.send_post.call_args.args[1].text

    def test_removed_hashtags_stay_removed_after_an_old_tab_fixes_the_caption(self):
        post = self.scheduled_with_ai_text()
        cleared = self.patch_post(post, caption="Mio", hashtags=[], replaces_ai_text=True)
        self.assertEqual(cleared.json()["hashtags"], [])

        old_tab = self.patch_post(post, caption="Mío", hashtags=[])

        self.assertEqual(old_tab.status_code, 200, old_tab.content)
        self.assertEqual((old_tab.json()["caption"], old_tab.json()["hashtags"]), ("Mío", []))
        self.assertEqual(self.send_when_due(post), "Mío")

    def test_a_removed_caption_stays_removed_after_an_old_tab_changes_the_hashtags(self):
        post = self.scheduled_with_ai_text()
        self.patch_post(post, caption="", hashtags=["mio"], replaces_ai_text=True)

        old_tab = self.patch_post(post, caption="", hashtags=["mio", "otro"])

        self.assertEqual((old_tab.json()["caption"], old_tab.json()["hashtags"]), ("", ["mio", "otro"]))
        self.assertEqual(self.send_when_due(post), compose_caption("", ["mio", "otro"]))

class RetryAfterClearingTests(ClearedTextHarness):
    """Review of #214: a retry of a post the user sent with no text must not ask for the text again."""

    def test_a_retry_sends_it_again_as_the_user_left_it(self):
        post = self.ai_draft()
        self.publish_now(post, caption="", hashtags=[])
        ScheduledPost.objects.filter(pk=post.pk).update(status=Status.FAILED, error_log="provider_rejected")

        response = self.post_action(post, "retry")

        self.assertEqual(response.status_code, 200, response.content)
        post.refresh_from_db()
        # Not a DRAFT with `seo_text_missing` and `seo_status: "ready"`, which the panel could never send.
        self.assertEqual((post.status, post.error_log), (Status.SCHEDULED, None))
        self.assertEqual((response.json()["caption"], response.json()["hashtags"]), ("", []))


class ClearedCaptionDoesNotWaitTests(ClearedTextHarness):
    """
    Review of #214: after a «Regenerar», the person empties the caption, writes hashtags and publishes
    now. The regenerated caption would be ignored, so the post must not wait for it.
    """

    def test_it_goes_out_now_and_ends_the_request(self):
        post = self.ai_draft()
        ScheduledPost.objects.filter(pk=post.pk).update(seo_requested_at=timezone.now() - timedelta(seconds=5))

        response = self.patch_post(post, caption="", hashtags=["mio"], publish_at=None, replaces_ai_text=True)

        self.assertEqual(response.status_code, 200, response.content)
        post.refresh_from_db()
        self.assertTrue(post.caption_cleared)
        self.assertIsNone(post.seo_requested_at)
        dispatch_scheduled_posts_batch()
        post.refresh_from_db()
        self.assertEqual(post.status, Status.QUEUED)

    def test_the_rule_and_the_dispatcher_filter_agree(self):
        now = timezone.now()
        post = self.ai_draft()
        ScheduledPost.objects.filter(pk=post.pk).update(
            caption="", caption_cleared=True, hashtags=["mio"],
            seo_requested_at=now - timedelta(seconds=5), text_edited_at=now,
        )
        post.refresh_from_db()

        self.assertFalse(waits_for_ai_text(post, now))
        self.assertFalse(ScheduledPost.objects.filter(waiting_for_ai_text(now), pk=post.pk).exists())
        ScheduledPost.objects.filter(pk=post.pk).update(caption_cleared=False)
        post.refresh_from_db()
        self.assertTrue(waits_for_ai_text(post, now))
        self.assertTrue(ScheduledPost.objects.filter(waiting_for_ai_text(now), pk=post.pk).exists())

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
