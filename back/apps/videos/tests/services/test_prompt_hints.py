"""
Prompt-to-Edit with several asks in one request (rehearsal 8, finding 5): the
model left out "formato cuadrado", "Formato horizontal", "en celeste" and "sin
subtítulos" when they came with other asks. The model's answers below are the
ones recorded in that rehearsal (``golden/prompt_parser_dropped_asks.json``).
"""

import json
from pathlib import Path

from django.test import SimpleTestCase, override_settings

from apps.videos.services.ai.contracts import ProjectConfig
from apps.videos.services.ai.prompt_hints import SUBTITLE_COLORS, recognised_options, unsupported_asks
from apps.videos.services.ai.prompt_parser import PromptParser, lenient_config, with_recognised_options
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
    def test_plain_words(self):
        cases = {
            "formato cuadrado": {"aspect_ratio": "1:1"},
            "clips en 1:1": {"aspect_ratio": "1:1"},
            "clips en horizontal": {"aspect_ratio": "16:9"},
            "Formato HORIZONTAL": {"aspect_ratio": "16:9"},
            "lo quiero apaisado": {"aspect_ratio": "16:9"},
            "hacelo bien vertical": {"aspect_ratio": "9:16"},
            "cuadrado para un post de Instagram": {"aspect_ratio": "1:1"},
            "vertical 9:16 con letras grandes verdes": {
                "aspect_ratio": "9:16", "subtitle_color": "#00FF00", "subtitle_size": "large",
            },
            "sin subtítulos": {"add_subtitles": False},
            "sin subtitulos y en vertical": {"add_subtitles": False},
            "sacale los subtítulos por favor": {"add_subtitles": False},
            "formato horizontal para YouTube, sin subtítulos": {"aspect_ratio": "16:9", "add_subtitles": False},
            "subtítulos en rojo": {"subtitle_color": "#FF0000"},
            "subtítulos medianos en celeste": {"subtitle_color": "#00BFFF", "subtitle_size": "medium"},
            "subtítulos chicos blancos arriba": {"subtitle_color": "#FFFFFF", "subtitle_size": "small"},
            "sin cortes raros. subtítulos en celeste": {"subtitle_color": "#00BFFF"},
            "subtitulos grandes amarillos; formato 16:9 no": {"subtitle_color": "#FFFF00", "subtitle_size": "large"},
        }
        for prompt, expected in cases.items():
            with self.subTest(prompt=prompt):
                self.assertEqual(recognised_options(prompt), expected)

    def test_a_request_that_keeps_the_subtitles_never_turns_them_off(self):
        # Review of #221: each of these gave add_subtitles=False.
        prompts = (
            "no saques los subtítulos", "no quites los subtitulos", "no hace falta sacar los subtítulos",
            "si no hay subtítulos, poné música", "con subtítulos, no sin subtítulos",
            "no sé si subtítulos, vos decidí", "saca los subtitulos y ponelos de nuevo en amarillo",
            "nunca sin subtítulos", "quitá los subtítulos del principio", "sin subtítulos grandes, mejor chicos",
            "no quiero que los subtítulos tapen la cara", "no importa el color de los subtitulos",
            "no pongas subtítulos", "No uses subtítulos.", "¿sin subtítulos?",
        )
        for prompt in prompts:
            with self.subTest(prompt=prompt):
                self.assertNotIn("add_subtitles", recognised_options(prompt))

    def test_a_denied_or_doubted_format_gives_no_format(self):
        prompts = (
            "no quiero formato cuadrado", "no quiero el formato cuadrado", "no quiero que el formato sea cuadrado",
            "no me gusta el formato cuadrado, dejalo como está", "que no sea en formato cuadrado",
            "evitá el formato cuadrado", "prefiero que no quede cuadrado", "jamás lo hagas cuadrado",
            "tampoco lo quiero vertical", "formato cuadrado no, gracias", "antes lo hice en formato cuadrado y quedó mal",
            "no lo quiero cuadrado, mejor vertical", "cuadrado o vertical, lo que quede mejor",
            "en vertical no, en horizontal", "en lugar de vertical, cuadrado", "hacelo para tiktok, no horizontal",
            "lo quiero cuadrado? no sé", "¿se puede cuadrado?",
            # What the video shows or says, not a format.
            "clips en los que aparece el plano horizontal del edificio", "quiero los momentos en vertical de la cámara",
            "cuando hace el ejercicio en la barra horizontal", "habla en un tono mas vertical",
            # Numbers that are not ratios.
            "quiero 3 clips, 1 x 1 minuto", "clips de 9 x 16 segundos", "clips de 1:15 minutos",
            "3 clips: 1 de humor, 1:1 con el invitado", "el momento del 16:9 del partido",
        )
        for prompt in prompts:
            with self.subTest(prompt=prompt):
                self.assertNotIn("aspect_ratio", recognised_options(prompt))

    def test_a_colour_is_the_subtitles_only_right_after_them(self):
        prompts = (
            "momentos de humor negro con subtítulos", "momentos donde habla de la casa blanca, con subtítulos",
            "momentos donde habla del río negro, con subtítulos grandes", "cuando habla de Rosa, con subtítulos",
            "cuando nombra a Blanca, con subtítulos", "los momentos del vino rosado con subtítulos",
            "la parte del mercado negro, subtitulos", "momentos en los que habla de la economía en negro, con subtitulos",
            "clips donde aparece la camiseta celeste y blanca, subtítulos chicos",
            "clips del partido de Boca, la azul y oro, con subtítulos", "momentos donde habla de la remera roja",
            "subtítulos con fondo negro", "subtítulos amarillos con fondo negro",
            "subtítulos en rojo y amarillo", "subtítulos rojos, no, mejor amarillos",
            "subtítulos amarillos y resaltado rojo", "en vez de subtítulos amarillos, blancos",
            "no quiero subtítulos rojos", "subtítulos verdes pero no chillones",
            "quiero clips de la entrevista en la que habla del texto verde, subtitulos amarillos",
        )
        for prompt in prompts:
            with self.subTest(prompt=prompt):
                self.assertNotIn("subtitle_color", recognised_options(prompt))

    def test_a_denied_or_double_size_gives_no_size(self):
        prompts = (
            "subtítulos grandes no, medianos", "subtítulos no muy grandes", "subtítulos ni grandes ni chicos",
            "no me pongas los subtítulos tan grandes", "no quiero subtítulos grandes",
            "sin subtítulos grandes, mejor chicos", "letras grandes en el título y subtítulos chicos",
            "los clips grandes momentos del partido",
        )
        for prompt in prompts:
            with self.subTest(prompt=prompt):
                self.assertNotIn("subtitle_size", recognised_options(prompt))

    def test_nothing_for_nothing(self):
        for prompt in ("", None, "hacelo lindo, dale", "todo el video", "3 clips de humor"):
            with self.subTest(prompt=prompt):
                self.assertEqual(recognised_options(prompt), {})


class NeverInvertedTests(SimpleTestCase):
    """What the model answered plus the hints, for requests the hints used to turn around."""

    def test_the_subtitles_stay_on_when_the_model_set_anything_about_them(self):
        cases = (
            (ProjectConfig(subtitle_color="#FFFF00"), "no saques los subtítulos, ponelos amarillos"),
            (ProjectConfig(subtitle_color="#FFFF00", subtitle_size="large"), "si no hay subtítulos, agregalos grandes y amarillos"),
            (ProjectConfig(subtitle_position="top"), "sin subtítulos"),  # even a plain one: the model read them as wanted
            (ProjectConfig(add_subtitles=True), "sin subtítulos"),
        )
        for config, prompt in cases:
            with self.subTest(prompt=prompt):
                completed, added = with_recognised_options(config, prompt)
                self.assertEqual((completed.requested(), added), (config.requested(), 0))

    def test_requests_that_deny_something_are_left_as_the_model_read_them(self):
        cases = (
            (ProjectConfig(max_clips=2), "2 clips, no quites los subtítulos"),
            (ProjectConfig(max_clips=2), "2 clips y no quiero el formato cuadrado"),
            (ProjectConfig(max_clips=2, selection_criteria="humor negro"), "2 clips de humor negro con subtítulos"),
        )
        for config, prompt in cases:
            with self.subTest(prompt=prompt):
                completed, added = with_recognised_options(config, prompt)
                self.assertEqual((completed.requested(), added), (config.requested(), 0))


class UnsupportedAsksTests(SimpleTestCase):
    def test_what_the_product_cannot_do_yet(self):
        cases = {
            "con música de fondo": ["background_music"],
            "música de fondo": ["background_music"],
            "agregale efectos": ["effects"],
            "si no hay subtítulos, poné música": ["background_music"],
            "ponele una canción tranqui": ["background_music"],
            "el logo de mi marca arriba a la derecha": ["brand_logo"],
            "con marca de agua": ["brand_logo"],
            "con transiciones y efectos copados": ["transitions", "effects"],
            "con voz en off": ["voiceover"],
            "subtítulos en inglés": ["translation"],
            "clips de 30 segundos": ["clip_duration"],
            "clips de menos de un minuto": ["clip_duration"],
            "clips cortos": ["clip_duration"],
            "que duren 20 s": ["clip_duration"],
            "hacé clips de un minuto cada uno": ["clip_duration"],
        }
        for prompt, expected in cases.items():
            with self.subTest(prompt=prompt):
                self.assertEqual(unsupported_asks(prompt), expected)

    def test_a_denied_one_or_what_the_video_is_about_is_not_an_ask(self):
        prompts = (
            # Re-review of #221: nobody asked for these.
            "quiero la parte de los primeros 5 minutos", "un video de 10 minutos, sacá 3 clips",
            "momentos con efecto sorpresa", "la parte de la canción",
            "momentos con efecto sorpresa, 2 clips", "la parte de la canción, 2 clips",
            "los momentos donde habla de música, 2 clips",
            "la parte en que el invitado cuenta lo de los filtros de Instagram",
            "", None, "sin música", "no le pongas música ni efectos", "en el minuto 3 habla del logo",
            "cuando habla de la marca de zapatillas", "los primeros 5 minutos del video", "3 clips de humor",
            "formato cuadrado, subtítulos grandes en amarillo",
        )
        for prompt in prompts:
            with self.subTest(prompt=prompt):
                self.assertEqual(unsupported_asks(prompt), [])


class NotAppliedFieldTests(SimpleTestCase):
    def test_the_phrases_are_cleaned_capped_and_never_a_setting(self):
        config, dropped = lenient_config({
            "aspect_ratio": "1:1",
            "not_applied": ["  música   de\nfondo ", "", 7, "Música de fondo", "x" * 200] + [f"cosa {i}" for i in range(10)],
        })
        self.assertEqual(dropped, 0)
        self.assertEqual(config.requested(), {"aspect_ratio": "1:1"})
        self.assertEqual(config.not_applied[:2], ["música de fondo", "x" * 80])
        self.assertEqual(len(config.not_applied), 6)

    def test_something_that_is_not_a_list_is_dropped_like_any_invalid_field(self):
        config, dropped = lenient_config({"max_clips": 2, "not_applied": "música"})
        self.assertEqual((config.requested(), config.not_applied, dropped), ({"max_clips": 2}, None, 1))

    def test_by_default_the_model_is_not_asked_for_it_and_what_it_sends_is_not_read(self):
        self.assertNotIn("not_applied", PromptParser._build_parser_messages("x", 60.0)[0]["content"])
        fake = FakeLiteLLM(answer({"max_clips": 2, "not_applied": ["con un marco dorado"]}))

        result = run_parser(fake, "2 clips con un marco dorado")

        self.assertNotIn("not_applied", fake.calls[0]["response_format"]["response_schema"]["properties"])
        self.assertIsNone(result.data.not_applied)
        self.assertEqual(result.data.requested(), {"max_clips": 2})

    @override_settings(AI_PTE_MODEL_NOT_APPLIED=True)
    def test_with_the_setting_on_the_model_is_asked_for_it(self):
        system = PromptParser._build_parser_messages("x", 60.0)[0]["content"]
        self.assertIn("'not_applied' lists every part of the request", system)
        fake = FakeLiteLLM(answer({"max_clips": 2, "not_applied": ["con un marco dorado"]}))

        result = run_parser(fake, "2 clips con un marco dorado")

        self.assertIn("not_applied", fake.calls[0]["response_format"]["response_schema"]["properties"])
        self.assertEqual(result.data.not_applied, ["con un marco dorado"])
