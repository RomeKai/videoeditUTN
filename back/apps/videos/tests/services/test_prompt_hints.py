"""
Prompt-to-Edit with several asks in one request (rehearsal 8, finding 5): the
model left out "formato cuadrado", "Formato horizontal", "en celeste" and "sin
subtítulos" when they came with other asks. The model's answers below are the
ones recorded in that rehearsal (``golden/prompt_parser_dropped_asks.json``).
"""

import json
from pathlib import Path

from django.test import SimpleTestCase

from apps.videos.services.ai.contracts import ProjectConfig
from apps.videos.services.ai.prompt_hints import SUBTITLE_COLORS, recognised_options
from apps.videos.services.ai.prompt_parser import PromptParser, with_recognised_options
from apps.videos.tests.services.test_prompt_parser import FakeLiteLLM, answer, run_parser

DROPPED = json.loads(
    (Path(__file__).parent / "golden" / "prompt_parser_dropped_asks.json").read_text(encoding="utf-8")
)


class DroppedAsksTests(SimpleTestCase):
    def test_what_the_model_left_out_is_filled_from_the_request(self):
        self.assertGreaterEqual(len(DROPPED), 3)
        for case in DROPPED:
            with self.subTest(case=case["name"]):
                fake = FakeLiteLLM(answer(case["llm"]))

                result = run_parser(fake, case["prompt"], case["video_duration"])

                self.assertEqual(result.data.requested(), {**case["llm"], **case["dropped"]})
                self.assertEqual(len(fake.calls), 1)  # no second call to the model

    def test_a_value_the_model_gave_is_never_replaced(self):
        fake = FakeLiteLLM(answer({"aspect_ratio": "9:16", "subtitle_color": "#123456", "subtitle_size": "large"}))

        result = run_parser(fake, "formato cuadrado, subtítulos chicos en celeste")

        self.assertEqual(
            result.data.requested(),
            {"aspect_ratio": "9:16", "subtitle_color": "#123456", "subtitle_size": "large"},
        )

    def test_no_subtitle_colour_or_size_for_a_request_the_model_read_as_no_subtitles(self):
        config, added = with_recognised_options(
            ProjectConfig(add_subtitles=False), "que los subtítulos grandes rojos no estén",
        )
        self.assertEqual((config.requested(), added), ({"add_subtitles": False}, 0))

    def test_the_fallback_answer_is_completed_too(self):
        fake = FakeLiteLLM(TimeoutError("timed out"), answer({"max_clips": 2}))

        result = run_parser(fake, "2 clips, formato cuadrado")

        self.assertEqual(result.data.requested(), {"max_clips": 2, "aspect_ratio": "1:1"})
        self.assertEqual([a.role for a in result.attempts], ["primary", "fallback"])

    def test_only_a_count_is_logged(self):
        fake = FakeLiteLLM(answer({}))
        with self.assertLogs("apps.videos.services.ai.prompt_parser", level="INFO") as logs:
            run_parser(fake, "formato cuadrado con subtítulos en celeste")
        text = "\n".join(logs.output)
        self.assertIn("prompt_parse.recognised_added count=2", text)
        for leaked in ("cuadrado", "celeste", "1:1", "#00BFFF"):
            self.assertNotIn(leaked, text)

    def test_the_system_prompt_names_the_same_colours_and_asks_for_every_part(self):
        system = PromptParser._build_parser_messages("x", 60.0)[0]["content"]
        for name, value in SUBTITLE_COLORS.items():
            self.assertIn(f"{name} = {value}", system)
        self.assertIn("EVERY part", system)
        self.assertIn("'cuadrado' or '1:1' is aspect_ratio '1:1'", system)


class RecognisedOptionsTests(SimpleTestCase):
    def test_fixed_words(self):
        cases = {
            "formato cuadrado": {"aspect_ratio": "1:1"},
            "clips en 1:1": {"aspect_ratio": "1:1"},
            "Formato HORIZONTAL": {"aspect_ratio": "16:9"},
            "lo quiero apaisado": {"aspect_ratio": "16:9"},
            "hacelo bien vertical": {"aspect_ratio": "9:16"},
            "vertical 9:16 con letras grandes verdes": {
                "aspect_ratio": "9:16", "subtitle_color": "#00FF00", "subtitle_size": "large",
            },
            "sin subtítulos": {"add_subtitles": False},
            "sin subtitulos y en vertical": {"add_subtitles": False, "aspect_ratio": "9:16"},
            "No uses subtítulos.": {"add_subtitles": False},
            "sacale los subtítulos por favor": {"add_subtitles": False},
            "subtítulos medianos en celeste": {"subtitle_color": "#00BFFF", "subtitle_size": "medium"},
            "subtítulos chicos blancos arriba": {"subtitle_color": "#FFFFFF", "subtitle_size": "small"},
        }
        for prompt, expected in cases.items():
            with self.subTest(prompt=prompt):
                self.assertEqual(recognised_options(prompt), expected)

    def test_an_unclear_request_gives_nothing(self):
        prompts = (
            "", None, "hacelo lindo, dale",
            "no lo quiero cuadrado",
            "no lo quiero cuadrado, mejor vertical",
            "cuadrado o vertical, lo que quede mejor",
            "cuando hace el ejercicio en la barra horizontal",
            "clips de 1:15 minutos",
            "momentos donde habla de la remera roja",
            "subtítulos amarillos con fondo negro",
            "no quiero subtítulos rojos",
            "los clips grandes momentos del partido",
        )
        for prompt in prompts:
            with self.subTest(prompt=prompt):
                self.assertEqual(recognised_options(prompt), {})

    def test_the_colour_of_something_else_is_not_the_subtitles(self):
        self.assertEqual(recognised_options("subtítulos con fondo negro"), {})
        self.assertEqual(recognised_options("cuando muestra la remera roja, con subtítulos"), {})
