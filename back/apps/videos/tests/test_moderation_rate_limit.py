"""
The Moderation API's rate limit (a free-tier key allows 3 requests per minute)
must not fail a text of several blocks: the check waits for the provider and
retries the same block, and a retry of the task checks only the blocks that
are left. Everything stays fail-closed (ADR-011 D-M4). No test sleeps: the
clock is a fake.
"""

import logging
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import openai
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from apps.core import security
from apps.core.security import (
    AI_Security_Shield,
    ModerationBlockedError,
    ModerationUnavailableError,
    UnsafeContentError,
)
from apps.videos.tests.test_moderation_fail_closed import OPENAI_CLIENT

SECRET = "texto-privado-del-usuario"
BLOCK_CHARS = 1000


def text_of(blocks, word="palabra"):
    """A text that splits into exactly ``blocks`` blocks, each one different."""
    parts = []
    for index in range(blocks):
        unit = f"{word}{index} "
        parts.append(unit * (BLOCK_CHARS // len(unit)))
    return "".join(parts)


def verdict(**categories):
    flagged = any(categories.values())
    return SimpleNamespace(
        results=[SimpleNamespace(flagged=flagged, categories=SimpleNamespace(**categories))]
    )


def rate_limit_error(headers=None, code="rate_limit_exceeded"):
    body = {"message": SECRET, "type": code, "code": code}
    response = httpx.Response(
        429,
        request=httpx.Request("POST", "https://api.openai.test/v1/moderations"),
        json={"error": body},
        headers=headers or {},
    )
    return openai.RateLimitError(SECRET, response=response, body=body)


class FakeClock:
    def __init__(self):
        self.now = 1_000_000.0
        self.sleeps = []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class RateLimitedProvider:
    """
    The Moderation API behind a key of ``rpm`` requests per minute: a call past
    the limit answers 429 with ``retry-after``. Every call takes one second.
    """

    def __init__(self, clock, rpm=3, flag_block=None, retry_after=True):
        self.clock = clock
        self.rpm = rpm
        self.flag_block = flag_block
        self.retry_after = retry_after
        self.accepted = []
        self.inputs = []
        self.rejected = 0
        self.moderations = SimpleNamespace(create=self.create)

    def create(self, input, model):
        self.clock.now += 1
        recent = [stamp for stamp in self.accepted if self.clock.now - stamp < 60]
        if len(recent) >= self.rpm:
            self.rejected += 1
            wait = recent[0] + 60 - self.clock.now
            raise rate_limit_error({"retry-after": f"{wait:.3f}"} if self.retry_after else None)
        self.accepted.append(self.clock.now)
        self.inputs.append(input)
        if self.flag_block is not None and len(self.inputs) == self.flag_block:
            return verdict(hate=True)
        return verdict(hate=False)


@override_settings(
    OPENAI_API_KEY="test-key",
    MODERATION_BLOCK_CHARS=BLOCK_CHARS,
    MODERATION_RATE_LIMIT_MAX_WAIT_SECONDS=120,
    MODERATION_MAX_RPM=0,
    MODERATION_PASSED_BLOCK_TTL_SECONDS=3600,
)
class RateLimitHarness(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.clock = FakeClock()
        for target, value in (("_sleep", self.clock.sleep), ("_wall_clock", self.clock.time)):
            patcher = patch.object(security, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def check(self, provider, text):
        with patch(OPENAI_CLIENT, return_value=provider):
            return AI_Security_Shield.check_content_safety(text)


class WaitWithinTheAttemptTests(RateLimitHarness):
    def test_three_blocks_with_a_three_rpm_key_pass_in_one_attempt(self):
        # The failure of the demo: blocks 1 and 2 pass, the third call inside
        # the minute answers 429 (the key had spent one request just before).
        provider = RateLimitedProvider(self.clock)
        provider.accepted.append(self.clock.now - 5)

        self.assertTrue(self.check(provider, text_of(3)))

        self.assertEqual(len(provider.inputs), 3)
        self.assertEqual(provider.rejected, 1)
        self.assertEqual(len(self.clock.sleeps), 1)
        self.assertAlmostEqual(self.clock.sleeps[0], 52.0, places=1)

    def test_the_block_that_was_limited_is_the_one_sent_again(self):
        provider = RateLimitedProvider(self.clock, rpm=2)
        text = text_of(3)

        self.check(provider, text)

        self.assertEqual(provider.inputs, security.split_into_blocks(text, BLOCK_CHARS))

    def test_without_retry_after_it_waits_the_default(self):
        provider = RateLimitedProvider(self.clock, rpm=2, retry_after=False)

        # 20 s at a time until the provider's minute is over.
        self.assertTrue(self.check(provider, text_of(3)))

        self.assertEqual(self.clock.sleeps, [20.0, 20.0, 20.0])
        self.assertEqual(provider.rejected, 3)

    def test_wait_follows_the_headers_and_is_capped(self):
        cases = [
            ({"retry-after-ms": "1500"}, 1.5),
            ({"retry-after": "7"}, 7.0),
            ({"x-ratelimit-reset-requests": "1m0s"}, 60.0),
            ({"x-ratelimit-reset-requests": "20s"}, 20.0),
            ({"retry-after": "3600"}, 60.0),
            ({"retry-after": "0"}, 1.0),
            ({"retry-after": "-5"}, 20.0),
            ({"retry-after": "nan"}, 20.0),
            ({"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}, 20.0),
            ({}, 20.0),
        ]
        for headers, expected in cases:
            with self.subTest(headers=headers):
                self.assertAlmostEqual(
                    security._rate_limit_wait_seconds(rate_limit_error(headers)), expected
                )

    @override_settings(MODERATION_RATE_LIMIT_MAX_WAIT_SECONDS=30)
    def test_a_wait_that_does_not_fit_the_budget_fails_closed_without_sleeping(self):
        provider = RateLimitedProvider(self.clock, rpm=2)  # asks for ~58 s

        with self.assertRaises(ModerationUnavailableError):
            self.check(provider, text_of(3))

        self.assertEqual(self.clock.sleeps, [])
        self.assertEqual(len(provider.inputs), 2)

    def test_total_wait_never_exceeds_the_budget(self):
        # One request per minute and five blocks: four waits of ~59 s do not
        # fit in 120 s. The check stops inside the budget and fails closed.
        provider = RateLimitedProvider(self.clock, rpm=1)

        with self.assertRaises(ModerationUnavailableError):
            self.check(provider, text_of(5))

        self.assertLessEqual(sum(self.clock.sleeps), 120)
        self.assertEqual(len(self.clock.sleeps), 2)
        self.assertEqual(len(provider.inputs), 3)

    def test_a_block_is_retried_a_bounded_number_of_times(self):
        client = SimpleNamespace(moderations=SimpleNamespace(create=None))
        calls = []

        def always_limited(input, model):
            calls.append(input)
            raise rate_limit_error({"retry-after": "1"})

        client.moderations.create = always_limited
        with self.assertRaises(ModerationUnavailableError):
            self.check(client, "hola")

        self.assertEqual(len(calls), 1 + security.RATE_LIMIT_MAX_WAITS_PER_BLOCK)
        self.assertEqual(self.clock.sleeps, [1.0] * security.RATE_LIMIT_MAX_WAITS_PER_BLOCK)

    def test_insufficient_quota_blocks_at_once_without_waiting(self):
        calls = []

        def no_quota(input, model):
            calls.append(input)
            raise rate_limit_error({"retry-after": "1"}, code="insufficient_quota")

        client = SimpleNamespace(moderations=SimpleNamespace(create=no_quota))
        with self.assertRaises(ModerationBlockedError) as raised:
            self.check(client, text_of(3))

        self.assertEqual(raised.exception.code, "moderation_quota")
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.clock.sleeps, [])

    def test_a_block_flagged_after_a_wait_still_blocks(self):
        provider = RateLimitedProvider(self.clock, rpm=2, flag_block=3)

        with self.assertRaises(UnsafeContentError):
            self.check(provider, text_of(4))

        self.assertEqual(len(self.clock.sleeps), 1)
        self.assertEqual(len(provider.inputs), 3)  # stops at the block that blocks

    @override_settings(MODERATION_RATE_LIMIT_MAX_WAIT_SECONDS=0)
    def test_with_the_wait_turned_off_a_429_fails_as_before(self):
        provider = RateLimitedProvider(self.clock, rpm=2)

        with self.assertRaises(ModerationUnavailableError):
            self.check(provider, text_of(3))

        self.assertEqual(self.clock.sleeps, [])

    def test_wait_logs_carry_no_text(self):
        provider = RateLimitedProvider(self.clock, rpm=2)
        with self.assertLogs("apps.core.security", level=logging.INFO) as logs:
            self.check(provider, text_of(3, word=SECRET))

        output = "\n".join(logs.output)
        self.assertIn("moderation.rate_limit_wait reason=429 block=3/3", output)
        self.assertIn("rate_limit_waits=1", output)
        self.assertNotIn(SECRET, output)


@override_settings(MODERATION_RATE_LIMIT_MAX_WAIT_SECONDS=0)
class ResumeAcrossAttemptsTests(RateLimitHarness):
    """With no wait at all, the demo's sequence: every attempt hits 429 on its third call."""

    def test_a_retry_checks_only_the_blocks_that_are_left(self):
        provider = RateLimitedProvider(self.clock, rpm=2)
        text = text_of(3)
        blocks = security.split_into_blocks(text, BLOCK_CHARS)

        with self.assertRaises(ModerationUnavailableError):
            self.check(provider, text)
        self.assertEqual(provider.inputs, blocks[:2])

        self.clock.now += 15  # the pipeline's first retry, still inside the minute
        with self.assertRaises(ModerationUnavailableError):
            self.check(provider, text)
        self.assertEqual(provider.inputs, blocks[:2])  # only the third was sent, and limited

        self.clock.now += 50
        self.assertTrue(self.check(provider, text))
        self.assertEqual(provider.inputs, blocks)  # one call per block in total

    def test_a_changed_payload_is_checked_again(self):
        provider = RateLimitedProvider(self.clock, rpm=100)
        self.check(provider, text_of(3))
        self.assertEqual(len(provider.inputs), 3)

        self.check(provider, text_of(3, word="otra"))
        self.assertEqual(len(provider.inputs), 6)

        # Only the block that changed is sent again.
        changed = text_of(2) + "distinta " * 50
        self.check(provider, changed)
        self.assertEqual(len(provider.inputs), 7)

    def test_a_changed_model_or_policy_checks_everything_again(self):
        provider = RateLimitedProvider(self.clock, rpm=100)
        text = text_of(3)
        self.check(provider, text)

        with override_settings(MODERATION_MODEL="omni-moderation-2024-09-26"):
            self.check(provider, text)
        self.assertEqual(len(provider.inputs), 6)

        with override_settings(MODERATION_NON_BLOCKING_CATEGORIES=["violence"]):
            self.check(provider, text)
        self.assertEqual(len(provider.inputs), 9)

    def test_a_blocked_block_is_never_remembered_as_passed(self):
        provider = RateLimitedProvider(self.clock, rpm=100, flag_block=2)
        text = text_of(3)
        with self.assertRaises(UnsafeContentError):
            self.check(provider, text)

        again = RateLimitedProvider(self.clock, rpm=100, flag_block=1)
        with self.assertRaises(UnsafeContentError):
            self.check(again, text)
        # The first block is remembered; the flagged one is asked again and blocks.
        self.assertEqual(again.inputs, security.split_into_blocks(text, BLOCK_CHARS)[1:2])

    def test_a_remembered_pass_expires(self):
        provider = RateLimitedProvider(self.clock, rpm=100)
        with override_settings(MODERATION_PASSED_BLOCK_TTL_SECONDS=0):
            self.check(provider, text_of(2))
            self.check(provider, text_of(2))
        self.assertEqual(len(provider.inputs), 4)  # 0 = nothing is remembered

    def test_the_cache_holds_hashes_and_category_names_only(self):
        seen = {}
        real_set = cache.set

        def spy(key, value, timeout=None, **kwargs):
            seen[key] = value
            return real_set(key, value, timeout, **kwargs)

        client = SimpleNamespace(
            moderations=SimpleNamespace(create=lambda input, model: verdict(violence=True))
        )
        with patch.object(cache, "set", side_effect=spy):
            self.check(client, text_of(2, word=SECRET))

        self.assertEqual(len(seen), 2)
        for key, value in seen.items():
            self.assertRegex(key, r"^moderation:passed:[0-9a-f]{64}$")
            self.assertEqual(value, ["violence"])
            self.assertNotIn(SECRET, key)

    def test_a_cache_entry_that_is_not_a_verdict_is_ignored(self):
        provider = RateLimitedProvider(self.clock, rpm=100)
        key = security._passed_block_key("hola", "omni-moderation-latest", {
            "harassment", "violence", "self_harm", "illicit",
        })
        for junk in (True, "passed", {"flagged": False}, [1, 2], ["hate"]):
            cache.set(key, junk, 60)
            self.assertTrue(self.check(provider, "hola"))
        self.assertEqual(provider.inputs, ["hola"] * 5)  # asked every time


@override_settings(MODERATION_MAX_RPM=3)
class ProactivePacingTests(RateLimitHarness):
    def test_calls_are_spaced_so_the_provider_never_answers_429(self):
        provider = RateLimitedProvider(self.clock)

        self.assertTrue(self.check(provider, text_of(7)))

        self.assertEqual(len(provider.inputs), 7)
        self.assertEqual(provider.rejected, 0)
        self.assertEqual(len(self.clock.sleeps), 2)  # before the 4th and the 7th call

    def test_the_window_is_shared_between_checks(self):
        provider = RateLimitedProvider(self.clock)
        self.check(provider, text_of(2))

        self.check(provider, text_of(2, word="otra"))

        self.assertEqual(provider.rejected, 0)
        self.assertEqual(len(self.clock.sleeps), 1)

    @override_settings(MODERATION_RATE_LIMIT_MAX_WAIT_SECONDS=30)
    def test_pacing_that_does_not_fit_the_budget_fails_closed(self):
        provider = RateLimitedProvider(self.clock)

        with self.assertRaises(ModerationUnavailableError):
            self.check(provider, text_of(4))

        self.assertEqual(self.clock.sleeps, [])
        self.assertEqual(len(provider.inputs), 3)

    @override_settings(MODERATION_MAX_RPM=0)
    def test_without_the_setting_nothing_is_paced(self):
        provider = RateLimitedProvider(self.clock, rpm=100)
        self.check(provider, text_of(7))
        self.assertEqual(self.clock.sleeps, [])
