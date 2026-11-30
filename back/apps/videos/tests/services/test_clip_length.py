"""
Selection v2: the clip length a person chooses (``clip_length``) and what a
request says about it in plain words (``prompt_hints.clip_length_hint``).
"""

import typing

from django.test import SimpleTestCase, override_settings

from apps.videos.services.ai.clip_length import (
    CLIP_LENGTH_RANGES,
    CLIP_LENGTH_VALUES,
    clip_length_for_seconds,
    normalize_clip_length,
    rules_for,
)
from apps.videos.services.ai.clip_validation import ClipRules
from apps.videos.services.ai.contracts import ClipLengthValue, ProjectConfig
from apps.videos.services.ai.prompt_hints import clip_length_hint, unsupported_asks

ON = override_settings(AI_SELECTION_V2_ENABLED=True)


class RangeTests(SimpleTestCase):
    def test_the_ranges_are_the_ones_of_the_product(self):
        self.assertEqual(
            CLIP_LENGTH_RANGES, {"short": (15.0, 30.0), "medium": (30.0, 60.0), "long": (60.0, 90.0)},
        )
        self.assertEqual(CLIP_LENGTH_VALUES, ("auto", "short", "medium", "long"))

    def test_the_contract_and_the_ranges_name_the_same_values(self):
        self.assertEqual(set(typing.get_args(ClipLengthValue)), set(CLIP_LENGTH_VALUES))
        self.assertEqual(ProjectConfig(clip_length="long").requested(), {"clip_length": "long"})

    def test_anything_else_is_no_choice(self):
        for value in (None, "", "enorme", 30, ["short"]):
            with self.subTest(value=value):
                self.assertIsNone(normalize_clip_length(value))
        self.assertEqual(normalize_clip_length(" Long "), "long")

    def test_seconds_map_to_the_nearest_range(self):
        cases = {10: "short", 15: "short", 20: "short", 30: "short", 40: "medium", 45: "medium",
                 60: "medium", 61: "long", 75: "long", 90: "long", 300: "long"}
        for seconds, expected in cases.items():
            with self.subTest(seconds=seconds):
                self.assertEqual(clip_length_for_seconds(seconds), expected)


class RulesTests(SimpleTestCase):
    def test_off_the_rules_are_the_settings_whatever_the_project_stores(self):
        for choice in (None, "auto", "short", "medium", "long", "enorme"):
            with self.subTest(choice=choice):
                self.assertEqual(rules_for(choice), ClipRules.from_settings())

    @ON
    def test_on_each_choice_has_its_range(self):
        for choice, (low, high) in CLIP_LENGTH_RANGES.items():
            with self.subTest(choice=choice):
                rules = rules_for(choice)
                self.assertEqual((rules.min_seconds, rules.max_seconds), (low, high))
                # Nothing else changes.
                base = ClipRules.from_settings()
                self.assertEqual(rules.snap_tolerance_seconds, base.snap_tolerance_seconds)
                self.assertEqual(rules.pause_seconds, base.pause_seconds)

    @ON
    def test_on_auto_and_no_choice_are_the_range_of_the_settings(self):
        for choice in (None, "auto", "enorme"):
            with self.subTest(choice=choice):
                self.assertEqual(rules_for(choice), ClipRules.from_settings())
        with override_settings(AI_CLIP_MIN_SECONDS=20.0, AI_CLIP_MAX_SECONDS=45.0):
            self.assertEqual((rules_for("auto").min_seconds, rules_for("auto").max_seconds), (20.0, 45.0))

    @ON
    def test_the_longest_clip_never_passes_what_a_render_finishes_in_time(self):
        # 300 s of soft limit at 4 s of render per second of clip: 75 s.
        with override_settings(RENDER_CLIP_SOFT_TIME_LIMIT=300, RENDER_CLIP_SECONDS_PER_SECOND=4.0):
            rules = rules_for("long")
            self.assertEqual((rules.min_seconds, rules.max_seconds), (60.0, 75.0))
        # 160 s: 40 s, under the range's own minimum. The rules stay valid.
        with override_settings(RENDER_CLIP_SOFT_TIME_LIMIT=160, RENDER_CLIP_SECONDS_PER_SECOND=4.0):
            rules = rules_for("long")
            self.assertEqual((rules.min_seconds, rules.max_seconds), (40.0, 40.0))

    def test_the_command_can_read_it_with_the_setting_off(self):
        self.assertEqual(rules_for("long", force=True).max_seconds, 90.0)


class PromptHintTests(SimpleTestCase):
    def test_a_length_in_plain_words_is_its_range(self):
        cases = {
            "clips de 30 segundos": "short",
            "Quiero clips de 20 segundos, formato cuadrado": "short",
            "cortes de 45 segundos": "medium",
            "clips de un minuto": "medium",
            "clips de 90 segundos con subtítulos": "long",
            "clips de 2 minutos": "long",
            "que duren 20 s": "short",
            "clips de menos de un minuto": "medium",
            "cortes de hasta 30 segundos": "short",
            "clips de más de un minuto": "long",
            "clips cortos": "short",
            "fragmentos bien breves": "short",
            "clips largos": "long",
        }
        for prompt, expected in cases.items():
            with self.subTest(prompt=prompt):
                self.assertEqual(clip_length_hint(prompt), expected)

    def test_what_can_be_read_two_ways_gives_nothing(self):
        for prompt in (
            "", "los momentos de humor", "un video de 10 minutos",
            "la parte de los primeros 5 minutos",
            "no quiero clips de 30 segundos",
            "¿clips de 30 segundos?",
            "clips de 20 segundos, y otros clips de 90 segundos",
        ):
            with self.subTest(prompt=prompt):
                self.assertIsNone(clip_length_hint(prompt))

    def test_the_fixed_vocabulary_still_names_the_ask(self):
        # Whether it is listed as not applied is decided with the setting
        # (prompt_validator.unsupported_entries): the vocabulary does not change.
        self.assertEqual(unsupported_asks("clips de 30 segundos"), ["clip_duration"])
