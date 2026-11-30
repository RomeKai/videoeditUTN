"""
Shared pieces of the selection v2 tests: a synthetic word-level transcript, a
fake LiteLLM and ``capture_selection``, which runs the selection of
``SelectionEngine`` against that fake and returns everything that left for
the model and everything that came back.

``golden/selection_flag_off.json`` is ``capture_selection()`` run on the code
of before selection v2 (origin/dev at 432b4f3): the proof that, with
``AI_SELECTION_V2_ENABLED`` off, the same prompts leave and the same clips
come back.

Los dos golden se regeneraron una vez, a propósito, al agregar la regla de
idioma al prompt de selección (``output_language_rule``): es la única línea
que cambió, igual en la v1 y en la primera pasada de la v2. Lo demás (schema,
llamadas, clips, rúbricas, uso) quedó byte a byte como estaba.

``golden/selection_v2_hook_off.json`` is ``capture_selection_v2()`` run on
the code of before the rubric's hook (origin/dev at ee002ef): the proof that,
with selection v2 on and ``AI_SELECTION_HOOK_ENABLED`` off, the same prompts
and schemas leave, in the same number of calls, and the same clips and
rubrics come back.
"""

import json
from unittest.mock import MagicMock, patch

from django.test import override_settings

PRIMARY = "gemini/gemini-3.8-flash"
FALLBACK = "gemini/gemini-3.5-flash-lite"

# What a speaker says before saying something (clip_validation._FILLERS).
FILLER_OPENINGS = {3: ["Bueno,", "entonces,"], 7: ["Eh,"], 11: ["Como", "les", "decía,"]}


def synthetic_words(sentences=60, word=0.4, gap=0.1, pause=0.8, fillers=None):
    """
    Sentences of 10 words (0.4 s each, 0.1 s apart, the last one ending in
    "."), 0.8 s of silence between sentences: 5.7 s per sentence. ``fillers``
    maps a sentence number to the words it opens with instead of its first ones.
    """
    words, t = [], 0.0
    for s in range(sentences):
        opening = list((fillers or {}).get(s, []))
        for w in range(10):
            text = opening[w] if w < len(opening) else f"palabra{s}x{w}"
            if w == 9:
                text += "."
            words.append({"start": round(t, 3), "end": round(t + word, 3), "text": text})
            t += word + (pause if w == 9 else gap)
    return words


WORDS = synthetic_words()
VIDEO = 342.0


def sentence_start(number):
    """When sentence ``number`` (0-based) starts: every 5.7 s."""
    return WORDS[number * 10]["start"]


def sentence_end(number):
    """The end of the last word of sentence ``number``."""
    return WORDS[number * 10 + 9]["end"]


def clip(start, end, score=80, title="Clip", reasoning="r"):
    return {"start": start, "end": end, "title": title, "virality_score": score, "reasoning": reasoning}


def llm_response(content, prompt_tokens=1000, completion_tokens=200):
    response = MagicMock()
    response.choices = [MagicMock()]
    response.choices[0].message.content = content if isinstance(content, str) else json.dumps(content)
    response.usage.prompt_tokens = prompt_tokens
    response.usage.completion_tokens = completion_tokens
    response.usage.total_tokens = prompt_tokens + completion_tokens
    response.usage.cache_read_input_tokens = 0
    response.usage.prompt_tokens_details = None
    response.usage.completion_tokens_details = None
    response.model = None
    return response


class FakeLiteLLM:
    """``litellm`` for a test: answers in order and keeps what each call was sent."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = []
        self.cache = None
        self.api_key = "GLOBAL-UNTOUCHED"

    def completion(self, **kwargs):
        self.calls.append(kwargs)
        if not self.results:
            raise AssertionError("The selection made a call the test did not expect.")
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


def status_error(status):
    error = Exception(f"provider error {status}")
    error.status_code = status
    return error


def selection_settings(**overrides):
    values = dict(
        AI_DEFAULT_LLM_MODEL=PRIMARY, AI_FALLBACK_LLM_MODEL=FALLBACK, AI_LLM_TIMEOUT_SECONDS=60,
        AI_LLM_PRIMARY_TIMEOUT_SECONDS=20, AI_LLM_REASONING_EFFORT="", GEMINI_API_KEY="test-key",
        AI_CLIP_MIN_SECONDS=15.0, AI_CLIP_MAX_SECONDS=60.0, AI_CLIP_SNAP_TOLERANCE_SECONDS=1.0,
        AI_CLIP_PAUSE_SECONDS=0.5,
        # Sin idioma fijado: el prompt cae a castellano, como en los golden.
        AI_TRANSCRIPTION_LANGUAGE="",
    )
    values.update(overrides)
    return override_settings(**values)


FLAG_OFF_ANSWER = {"clips": [
    # Mid-word start and an end a little after a word: anchored by rule 5.
    clip(sentence_start(2) + 0.2, sentence_end(5) + 0.15, 90, "Primero", "Engancha"),
    clip(sentence_start(10), sentence_end(13), 70, "Segundo", "Cierra bien"),
    # Too long for 15-60 s: trimmed by rule 6.
    clip(sentence_start(20), sentence_end(34), 60, "Tercero", "Largo"),
    # Overlaps the first one with a lower score: dropped.
    clip(sentence_start(4), sentence_end(8), 40, "Pisado", "Se pisa"),
]}


def capture_selection(**engine_kwargs):
    """
    ``{"calls": [...], "clips": [...], "usage": {...}}`` of one selection of
    ``SelectionEngine.select_viral_clips_detailed`` on ``WORDS`` with a fake
    model that answers ``FLAG_OFF_ANSWER``. The calls are what LiteLLM was
    sent, without the key.
    """
    from apps.videos.services.selection_engine import SelectionEngine

    fake = FakeLiteLLM(llm_response(FLAG_OFF_ANSWER))
    with patch.dict("sys.modules", {"litellm": fake}), selection_settings():
        result = SelectionEngine.select_viral_clips_detailed(
            transcription_data={"full_text": "t", "segments": WORDS, "duration": VIDEO},
            project_title="Mi proyecto", editing_style="vlog", duration=VIDEO,
            max_clips=3, selection_criteria="momentos de humor", **engine_kwargs,
        )
    return {
        "calls": [{name: value for name, value in call.items() if name != "api_key"} for call in fake.calls],
        "clips": [item.model_dump() for item in result.data.clips],
        "usage": result.usage.model_dump(exclude={"duration_seconds"}),
        "attempts": len(result.attempts),
        "metadata": result.data.metadata,
    }


RUBRIC_NAMES = ("hook", "context", "payoff", "emotion", "shareability")


def rubric_score(number, scores, topic=None, **extra):
    """One candidate of a rubric answer, with a reason per criterion."""
    item = {"id": number, **extra}
    for name, score in zip(RUBRIC_NAMES, scores):
        item[name] = {"score": score, "reason": f"Motivo de {name} del candidato {number}"}
    if topic:
        item["topic"] = topic
    return item


V2_CANDIDATES_ANSWER = {"clips": [
    # Mid-sentence start and end: refined to sentence boundaries (rules 7 and 8).
    clip(WORDS[61]["start"], WORDS[97]["end"], 90, "Suelto", "Engancha"),
    clip(sentence_start(12), sentence_end(15), 85, "Segundo", "Cierra bien"),
    clip(sentence_start(18), sentence_end(21), 80, "Tercero", "Tiene humor"),
    clip(sentence_start(24), sentence_end(27), 75, "Cuarto", "Sorprende"),
    clip(sentence_start(30), sentence_end(33), 70, "Quinto", "Flojo"),
    clip(sentence_start(40), sentence_end(43), 65, "Sexto", "Repite"),
]}
V2_RUBRIC_ANSWER = {"scores": [
    # A low hook with a good total, a weak one, one that matches the preference and a repeated topic.
    rubric_score(1, (1, 3, 3, 2, 2), topic="precios"),
    rubric_score(2, (3, 2, 2, 2, 2), topic="humor"),
    rubric_score(3, (0, 1, 1, 1, 0), topic="relleno"),
    rubric_score(4, (2, 2, 2, 1, 1), topic="viaje", matches_preference=True),
    rubric_score(5, (2, 2, 3, 2, 2), topic="humor"),
    rubric_score(6, (1, 1, 2, 2, 1), topic="cierre"),
]}


def capture_selection_v2(**settings):
    """
    ``capture_selection`` for selection v2: one selection of
    ``SelectionEngine.select_viral_clips_detailed`` with
    ``AI_SELECTION_V2_ENABLED`` on and a fake model that answers
    ``V2_CANDIDATES_ANSWER`` and then ``V2_RUBRIC_ANSWER``. ``settings`` are
    more settings of the run.
    """
    from apps.videos.services.selection_engine import SelectionEngine

    fake = FakeLiteLLM(
        llm_response(V2_CANDIDATES_ANSWER),
        llm_response(V2_RUBRIC_ANSWER, prompt_tokens=400, completion_tokens=300),
    )
    with patch.dict("sys.modules", {"litellm": fake}), selection_settings(AI_SELECTION_V2_ENABLED=True, **settings):
        result = SelectionEngine.select_viral_clips_detailed(
            transcription_data={"full_text": "t", "segments": WORDS, "duration": VIDEO},
            project_title="Mi proyecto", editing_style="vlog", duration=VIDEO,
            max_clips=3, selection_criteria="momentos de humor", clip_length="short",
        )
    return {
        "calls": [{name: value for name, value in call.items() if name != "api_key"} for call in fake.calls],
        "clips": [item.model_dump() for item in result.data.clips],
        "rubrics": result.clip_rubrics,
        "stats": result.selection_stats,
        "usage": result.usage.model_dump(exclude={"duration_seconds"}),
        "attempts": len(result.attempts),
        "metadata": result.data.metadata,
    }
