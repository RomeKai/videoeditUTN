"""
A generation nobody waits for any more is dropped before it pays for the model (rehearsal 8,
finding 7; documents/ia/05, «Antes de llamar al modelo»).

Opening the publish panel creates a draft and asks for its text; closing it discards the draft.
The run of that request used to go on to the model (and to the fallback, when the primary hung
for a minute) for a post that was gone, holding the worker that also ingests and renders. Now:

- the run looks again right before the model call, and between the primary and the fallback;
- a text that lands after its draft was discarded is kept for the next draft of that clip and
  network, and a run that starts when that text already exists takes it instead of generating.
"""
from unittest.mock import patch

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.videos.models import ScheduledPost
from apps.videos.services.ai.errors import AIServerError
from apps.videos.services.scheduled_posts import keep_ai_text, reusable_ai_text
from apps.videos.services.seo_engine import SEOOptimizationService
from apps.videos.tests.services.test_social_metadata import (
    FALLBACK, PRIMARY, FakeLiteLLM, _status_error, answer, request,
)
from apps.videos.tests.test_seo_regenerate_state import SeoStateHarness
from apps.videos.tests.test_seo_task import CAPTION, TAGS, usage

Status = ScheduledPost.Status


class Harness(SeoStateHarness):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.set_post(status=Status.DRAFT)

    def while_moderating(self, change):
        """``change`` runs inside the input moderation, the last slow step before the model."""
        def moderated(_text):
            if not self.check.side_effect_done:
                self.check.side_effect_done = True
                change()

        self.check.side_effect_done = False
        self.check.side_effect = moderated

    def primary_fails_then(self, change):
        """The primary fails after ``change``; the service asks the task before its fallback, as the real one."""
        def generate(_request):
            change()
            error = AIServerError("primary down")
            error.usage_attempts = [usage(error_code="AIServerError", total_tokens=0, estimated_cost_usd=0.0)]
            if not self.service.return_value.before_fallback():
                error.fallback_skipped = True
                raise error
            return self.generate.return_value

        self.generate.side_effect = generate


class BeforeTheModelTests(Harness, TestCase):
    def test_a_draft_discarded_meanwhile_is_dropped_without_calling_the_model(self):
        self.while_moderating(lambda: ScheduledPost.objects.filter(pk=self.post.pk).delete())

        with self.assertLogs("apps.videos.tasks.social", level="INFO") as logs:
            self.assertEqual(self.run_task(), "Post Deleted")

        self.generate.assert_not_called()
        self.assertEqual(self.seo_rows().count(), 0)  # nothing was paid
        self.assertIn("seo.skipped", "\n".join(logs.output))
        self.assertIn("reason=deleted stage=before_model", "\n".join(logs.output))

    def test_a_request_replaced_by_a_newer_one_is_dropped_and_the_newer_one_stays(self):
        """A «Regenerar» meanwhile: its own message generates once this run frees the lock."""
        self.while_moderating(self.ask)

        self.assertEqual(self.run_task(), "SEO Skipped")

        self.generate.assert_not_called()
        self.post.refresh_from_db()
        self.assertIsNotNone(self.post.seo_requested_at)
        self.assertEqual((self.post.status, self.post.error_log), (Status.DRAFT, None))
        self.assertEqual(self.seo_status()["seo_status"], "pending")

    def test_a_request_that_ended_meanwhile_is_dropped(self):
        """«Publicar ahora» with a caption of its own ends the request (update_post)."""
        self.while_moderating(lambda: ScheduledPost.objects.filter(pk=self.post.pk).update(seo_requested_at=None))

        self.assertEqual(self.run_task(), "SEO Skipped")

        self.generate.assert_not_called()

    def test_a_post_queued_meanwhile_is_dropped_and_its_request_ends(self):
        self.while_moderating(lambda: ScheduledPost.objects.filter(pk=self.post.pk).update(status=Status.QUEUED))

        self.assertEqual(self.run_task(), "SEO Skipped")

        self.generate.assert_not_called()
        self.post.refresh_from_db()
        self.assertIsNone(self.post.seo_requested_at)

    def test_a_post_that_is_still_wanted_is_generated(self):
        self.while_moderating(lambda: None)

        self.assertEqual(self.run_task(), "SEO Success")

        self.generate.assert_called_once()

    def test_the_capacity_reserved_for_a_dropped_generation_goes_back(self):
        from apps.videos.tests.test_capacity_pipeline import LIMITS, FakeCapacityStore

        store = FakeCapacityStore()
        self._patch("apps.videos.services.ai.capacity.default_store", return_value=store)
        self.while_moderating(lambda: ScheduledPost.objects.filter(pk=self.post.pk).delete())

        with self.settings(AI_CAPACITY_ENABLED=True, AI_CAPACITY_LIMITS=LIMITS):
            self.assertEqual(self.run_task(), "Post Deleted")

        self.assertTrue(store.reserves)
        self.assertTrue(all(abs(drawn) < 1e-6 for drawn in store.drawn.values()), dict(store.drawn))


class BeforeTheFallbackTests(Harness, TestCase):
    def test_a_draft_discarded_while_the_primary_hung_does_not_fail_and_keeps_the_attempt_on_record(self):
        self.primary_fails_then(lambda: ScheduledPost.objects.filter(pk=self.post.pk).delete())
        retry = self._patch("apps.videos.tasks.process_video_seo.retry")

        self.assertEqual(self.run_task(), "Post Deleted")

        retry.assert_not_called()  # a server error is retryable: not for a post that is gone
        self.assertEqual(list(self.seo_rows().values_list("role", "error_code")), [("primary", "AIServerError")])

    def test_a_post_still_wanted_goes_on_to_the_fallback(self):
        self.primary_fails_then(lambda: None)

        self.assertEqual(self.run_task(), "SEO Success")

    def test_a_failure_of_a_post_still_wanted_is_a_failure(self):
        """`fallback_skipped` alone does not hide an error: only when the task said nobody waits."""
        error = AIServerError("primary down")
        error.fallback_skipped = True
        self.generate.side_effect = error

        self.assertEqual(self.run_task(retries=3), "SEO Failed")

        self.post.refresh_from_db()
        self.assertEqual(self.post.error_log, "seo_generation_failed:AIServerError")


class ServiceTests(SimpleTestCase):
    def run_service(self, fake, before_fallback):
        with patch.dict("sys.modules", {"litellm": fake}), override_settings(
            AI_DEFAULT_LLM_MODEL=PRIMARY, AI_FALLBACK_LLM_MODEL=FALLBACK, AI_LLM_TIMEOUT_SECONDS=42,
        ):
            service = SEOOptimizationService(key_resolver=lambda model: "gemini-key")
            service.before_fallback = before_fallback
            return service.generate_metadata(request())

    def test_the_fallback_is_not_called_when_the_caller_says_nobody_waits(self):
        fake = FakeLiteLLM(_status_error(503), answer())

        with self.assertRaises(AIServerError) as ctx:
            self.run_service(fake, lambda: False)

        self.assertEqual([call["model"] for call in fake.calls], [PRIMARY])
        self.assertIs(ctx.exception.fallback_skipped, True)
        self.assertEqual([a.role for a in ctx.exception.usage_attempts], ["primary"])

    def test_the_fallback_is_called_when_the_text_is_still_wanted(self):
        fake = FakeLiteLLM(_status_error(503), answer())
        asked = []

        result = self.run_service(fake, lambda: asked.append(1) or True)

        self.assertEqual([call["model"] for call in fake.calls], [PRIMARY, FALLBACK])
        self.assertEqual((len(asked), [a.role for a in result.attempts]), (1, ["primary", "fallback"]))

    def test_nobody_is_asked_when_the_primary_answers(self):
        asked = []

        self.run_service(FakeLiteLLM(answer()), lambda: asked.append(1) or True)

        self.assertEqual(asked, [])


class TextOfADiscardedDraftTests(Harness, TestCase):
    def test_a_text_that_lands_after_its_draft_was_discarded_is_kept_for_the_next_draft(self):
        generated = self.generate.return_value

        def discarded_meanwhile(_request):
            ScheduledPost.objects.filter(pk=self.post.pk).delete()
            return generated

        self.generate.side_effect = discarded_meanwhile

        self.assertEqual(self.run_task(), "SEO Skipped")

        self.assertEqual(reusable_ai_text(self.clip, self.post.platform), (CAPTION, TAGS))

    def test_a_text_blocked_by_moderation_is_never_kept(self):
        """Its draft discarded while the model answered, and the text blocked: moderated before it is kept."""
        from apps.core.security import UnsafeContentError

        generated = self.generate.return_value

        def discarded_meanwhile(_request):
            ScheduledPost.objects.filter(pk=self.post.pk).delete()
            return generated

        self.generate.side_effect = discarded_meanwhile
        self.check.side_effect = [None, UnsafeContentError("blocked")]

        self.assertEqual(self.run_task(), "Security Abort")

        self.assertEqual(self.check.call_count, 2)
        self.assertIsNone(reusable_ai_text(self.clip, self.post.platform))

    def test_a_clip_deleted_during_a_moderation_retry_ends_quietly_and_clears_the_pending_text(self):
        """Review of #218: the retry had not read the clip, read it after it was gone and failed at ERROR."""
        from apps.videos.tasks.social import _seo_pending_get, _seo_pending_set

        _seo_pending_set(self.post.id, {"caption": CAPTION, "hashtags": TAGS})  # generated by the run before
        self.check.side_effect = lambda _text: self.clip.delete()  # takes its post with it

        with self.assertNoLogs("apps.videos.tasks.social", level="ERROR"):
            self.assertEqual(self.run_task(retries=1), "SEO Skipped")

        self.generate.assert_not_called()
        self.assertIsNone(_seo_pending_get(self.post.id))
        self.assertFalse(ScheduledPost.objects.filter(pk=self.post.pk).exists())

    def test_a_run_that_finds_the_text_already_written_takes_it_without_the_model(self):
        """The panel opened again: its new draft's run starts when the discarded one's text has landed."""
        keep_ai_text(self.clip, self.post.platform, "Ya escrito", ["uno", "dos", "tres", "cuatro", "cinco"])

        self.assertEqual(self.run_task(), "SEO Success")

        self.generate.assert_not_called()
        self.assertEqual(self.seo_rows().count(), 0)
        self.post.refresh_from_db()
        self.assertEqual(
            (self.post.generated_caption, self.post.generated_hashtags, self.post.seo_requested_at),
            ("Ya escrito", ["uno", "dos", "tres", "cuatro", "cinco"], None),
        )
        self.assertEqual(self.check.call_count, 1)  # still moderated before it is stored

    def test_the_text_of_another_post_of_the_clip_and_network_is_taken_too(self):
        ScheduledPost.objects.create(
            video_clip=self.clip, platform=self.post.platform, publish_at=timezone.now(), status=Status.SCHEDULED,
            generated_caption="Del otro post", generated_hashtags=TAGS,
        )

        self.assertEqual(self.run_task(), "SEO Success")

        self.generate.assert_not_called()
        self.post.refresh_from_db()
        self.assertEqual(self.post.generated_caption, "Del otro post")

    def test_another_networks_text_is_not_taken(self):
        keep_ai_text(self.clip, ScheduledPost.Platform.TIKTOK, "De TikTok", TAGS)

        self.assertEqual(self.run_task(), "SEO Success")

        self.generate.assert_called_once()

    def test_regenerar_always_generates(self):
        keep_ai_text(self.clip, self.post.platform, "Ya escrito", TAGS)
        self.set_post(generated_caption="Viejo", generated_hashtags=TAGS)

        self.assertEqual(self.run_task(regenerate=True), "SEO Success")

        self.generate.assert_called_once()
        self.post.refresh_from_db()
        self.assertEqual(self.post.generated_caption, CAPTION)

    def test_a_kept_text_that_breaks_todays_rules_is_generated_again(self):
        keep_ai_text(self.clip, self.post.platform, "Con pocos hashtags", ["uno"])

        self.assertEqual(self.run_task(), "SEO Success")

        self.generate.assert_called_once()
        self.post.refresh_from_db()
        self.assertEqual(self.post.generated_caption, CAPTION)
