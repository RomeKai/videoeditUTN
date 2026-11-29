"""
Options of every LLM call (rehearsal 8, findings 1 and 11):

- the primary model gets a short first-attempt timeout while a fallback can
  still answer; the fallback keeps the long one;
- no temperature is sent to Gemini 3 models (LiteLLM warns that one below 1.0
  can make them loop); other models keep the caller's.
"""

import json
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from apps.videos.services.ai.llm_options import (
    is_gemini_3,
    primary_timeout_seconds,
    temperature_kwargs,
)
from apps.videos.services.ai.prompt_parser import PromptParser

PRIMARY = "gemini/gemini-3.8-flash"
FALLBACK = "gemini/gemini-3.5-flash-lite"


def answer(data):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(data)))],
        usage=SimpleNamespace(prompt_tokens=200, completion_tokens=40),
        model=None,
    )


class FakeLiteLLM:
    def __init__(self, *results):
        self.results = list(results)
        self.calls = []
        self.cache = None

    def completion(self, **kwargs):
        self.calls.append(kwargs)
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


def parse(fake, primary=PRIMARY, fallback=FALLBACK, keys=("gemini", "openai"), **settings):
    with patch.dict("sys.modules", {"litellm": fake}), override_settings(
        AI_DEFAULT_LLM_MODEL=primary, AI_FALLBACK_LLM_MODEL=fallback,
        **{"AI_LLM_TIMEOUT_SECONDS": 60, **settings},
    ):
        parser = PromptParser(key_resolver=lambda model: "key" if model.split("/")[0] in keys else None)
        return parser.parse("tres clips")


class PrimaryTimeoutTests(SimpleTestCase):
    def test_a_hanging_primary_is_cut_short_and_the_fallback_keeps_the_long_timeout(self):
        fake = FakeLiteLLM(TimeoutError("timed out"), answer({"max_clips": 3}))

        result = parse(fake)

        self.assertEqual([call["model"] for call in fake.calls], [PRIMARY, FALLBACK])
        self.assertEqual([call["timeout"] for call in fake.calls], [20.0, 60.0])
        self.assertEqual([a.role for a in result.attempts], ["primary", "fallback"])

    def test_the_first_attempt_timeout_is_configurable_and_never_above_the_long_one(self):
        for configured, expected in ((8, 8.0), (300, 60.0), (0, 60.0), (-1, 60.0)):
            with self.subTest(configured=configured):
                fake = FakeLiteLLM(answer({}))
                parse(fake, AI_LLM_PRIMARY_TIMEOUT_SECONDS=configured)
                self.assertEqual(fake.calls[0]["timeout"], expected)

    def test_a_primary_with_no_fallback_behind_it_keeps_the_long_timeout(self):
        cases = {
            "no fallback model": dict(fallback=""),
            "same model": dict(fallback=PRIMARY),
            "fallback without key": dict(fallback="openai/gpt-4o-mini", keys=("gemini",)),
        }
        for name, options in cases.items():
            with self.subTest(name):
                fake = FakeLiteLLM(answer({}))
                parse(fake, **options)
                self.assertEqual(fake.calls[0]["timeout"], 60.0)

    def test_the_setting_must_be_a_number(self):
        with override_settings(AI_LLM_PRIMARY_TIMEOUT_SECONDS="pronto"):
            with self.assertRaises(ImproperlyConfigured):
                primary_timeout_seconds(60)


class ModelNameTests(SimpleTestCase):
    def test_the_same_model_written_with_other_case_or_spaces_is_not_a_fallback(self):
        fake = FakeLiteLLM(answer({}))
        parse(fake, fallback="  Gemini/Gemini-3.8-Flash ")
        self.assertEqual(fake.calls[0]["timeout"], 60.0)  # no fallback behind it: the long timeout

    def test_the_primary_is_recognised_whatever_its_case(self):
        from apps.videos.services.ai.litellm_selection import _same_model

        self.assertTrue(_same_model(" GEMINI/gemini-3.8-flash", "gemini/gemini-3.8-flash "))
        self.assertFalse(_same_model("gemini/gemini-3.8-flash", "gemini/gemini-3.5-flash-lite"))
        self.assertFalse(_same_model(None, "gemini/gemini-3.8-flash"))


class TemperatureTests(SimpleTestCase):
    def test_by_default_gemini_3_models_get_the_same_temperature_as_always(self):
        fake = FakeLiteLLM(TimeoutError("timed out"), answer({}))

        parse(fake)

        self.assertEqual([call["temperature"] for call in fake.calls], [0.1, 0.1])

    def test_with_the_setting_on_gemini_3_models_get_no_temperature(self):
        fake = FakeLiteLLM(TimeoutError("timed out"), answer({}))

        parse(fake, AI_LLM_GEMINI_3_DEFAULT_TEMPERATURE=True)

        for call in fake.calls:
            self.assertNotIn("temperature", call)

    def test_other_models_keep_the_low_temperature_with_the_setting_on_too(self):
        fake = FakeLiteLLM(answer({}))

        parse(
            fake, primary="openai/gpt-4o-mini", fallback="gemini/gemini-2.5-flash",
            AI_LLM_GEMINI_3_DEFAULT_TEMPERATURE=True,
        )

        self.assertEqual(fake.calls[0]["temperature"], 0.1)

    def test_which_models_are_gemini_3(self):
        gemini_3 = ("gemini/gemini-3.8-flash", "gemini/gemini-3.5-flash-lite", "vertex_ai/gemini-3-pro", "GEMINI-3.8-FLASH")
        others = ("gemini/gemini-2.5-flash", "openai/gpt-4o-mini", "groq/gemini-30", "", None)
        for model in gemini_3:
            with self.subTest(model=model):
                self.assertTrue(is_gemini_3(model))
                self.assertEqual(temperature_kwargs(model, 0.1), {"temperature": 0.1})
                with override_settings(AI_LLM_GEMINI_3_DEFAULT_TEMPERATURE=True):
                    self.assertEqual(temperature_kwargs(model, 0.1), {})
        for model in others:
            with self.subTest(model=model):
                self.assertFalse(is_gemini_3(model))
                with override_settings(AI_LLM_GEMINI_3_DEFAULT_TEMPERATURE=True):
                    self.assertEqual(temperature_kwargs(model, 0.7), {"temperature": 0.7})
