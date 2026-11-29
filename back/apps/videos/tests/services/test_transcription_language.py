"""
The language sent to Whisper (rehearsal 8, finding 4): none unless one is
known. A forced "es" made Whisper translate English speech into Spanish, with
missing words and a 9 s word.
"""

from unittest.mock import MagicMock, mock_open, patch

from django.test import SimpleTestCase, override_settings

from apps.videos.services.ai.groq_transcription import configured_language, language_code
from apps.videos.tests.services.test_groq_transcription import (
    _build_provider_with_mock_client,
    _fake_groq_response,
    _make_chunk,
)


def _answer(language, text="Hola mundo"):
    response = MagicMock()
    response.model_dump.return_value = {**_fake_groq_response(text=text), "language": language}
    return response


def _silence():
    response = MagicMock()
    response.model_dump.return_value = {"text": "", "words": [], "segments": [], "language": "english"}
    return response


def _transcribe(provider, chunks):
    with patch("builtins.open", mock_open(read_data=b"audio")):
        return provider.transcribe(chunks)


def _languages_sent(client):
    return [call.kwargs.get("language", "<none>") for call in client.audio.transcriptions.create.call_args_list]


class TranscriptionLanguageTests(SimpleTestCase):
    def test_no_language_is_forced_so_whisper_detects_it(self):
        client = MagicMock()
        client.audio.transcriptions.create.return_value = _answer("english", "Hello world")
        provider = _build_provider_with_mock_client(client)

        result = _transcribe(provider, [_make_chunk()])

        self.assertEqual(_languages_sent(client), ["<none>"])
        self.assertEqual(result.data.language, "en")

    def test_a_spanish_video_is_still_transcribed_in_spanish(self):
        client = MagicMock()
        client.audio.transcriptions.create.return_value = _answer("Spanish")
        provider = _build_provider_with_mock_client(client)

        result = _transcribe(provider, [_make_chunk()])

        self.assertEqual(result.data.language, "es")
        self.assertEqual(result.data.full_text, "Hola mundo")

    def test_the_language_of_the_first_spoken_chunk_is_kept_for_the_rest_of_the_audio(self):
        client = MagicMock()
        client.audio.transcriptions.create.side_effect = [
            _silence(), _answer("english", "Hello world"), _answer("english", "Hello again"),
        ]
        provider = _build_provider_with_mock_client(client)

        chunks = [
            _make_chunk(0, 0.0, 600.0), _make_chunk(1, 600.0, 1200.0), _make_chunk(2, 1200.0, 1800.0),
        ]
        _transcribe(provider, chunks)

        # The silent chunk names a language too, but it heard nothing: not kept.
        self.assertEqual(_languages_sent(client), ["<none>", "<none>", "en"])

    def test_a_language_whisper_names_outside_the_table_is_never_sent_back(self):
        client = MagicMock()
        client.audio.transcriptions.create.side_effect = [_answer("klingon"), _answer("klingon")]
        provider = _build_provider_with_mock_client(client)

        _transcribe(provider, [_make_chunk(0, 0.0, 600.0), _make_chunk(1, 600.0, 1200.0)])

        self.assertEqual(_languages_sent(client), ["<none>", "<none>"])

    @override_settings(AI_TRANSCRIPTION_LANGUAGE="es")
    def test_a_configured_language_is_sent_with_every_chunk(self):
        client = MagicMock()
        client.audio.transcriptions.create.side_effect = [_answer("spanish"), _answer("spanish")]
        provider = _build_provider_with_mock_client(client)

        _transcribe(provider, [_make_chunk(0, 0.0, 600.0), _make_chunk(1, 600.0, 1200.0)])

        self.assertEqual(_languages_sent(client), ["es", "es"])

    def test_a_new_transcription_does_not_inherit_the_language_of_the_previous_one(self):
        client = MagicMock()
        client.audio.transcriptions.create.side_effect = [_answer("english"), _answer("spanish")]
        provider = _build_provider_with_mock_client(client)

        _transcribe(provider, [_make_chunk()])
        _transcribe(provider, [_make_chunk()])

        self.assertEqual(_languages_sent(client), ["<none>", "<none>"])

    def test_only_a_known_name_or_a_two_letter_code_is_a_language(self):
        self.assertEqual(language_code(" Spanish "), "es")
        self.assertEqual(language_code("PT"), "pt")
        for value in (None, "", "español latino", "e1", "es-AR", 7):
            with self.subTest(value=value):
                self.assertIsNone(language_code(value))
        with override_settings(AI_TRANSCRIPTION_LANGUAGE=""):
            self.assertIsNone(configured_language())
        with override_settings(AI_TRANSCRIPTION_LANGUAGE="Portuguese"):
            self.assertEqual(configured_language(), "pt")
