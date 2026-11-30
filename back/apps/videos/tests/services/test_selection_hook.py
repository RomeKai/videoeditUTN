"""
The rubric's hook (``AI_SELECTION_HOOK_ENABLED``, only with selection v2):
the same rubric call also asks for the sentence each clip should open on, as
a quote of the transcript; the quote is found among the words with times and
the clip's start moves there when that hook scores more and the cut rules
allow it. The stored rubric is the one of the clip as it ends up.

Off (the default) nothing changes: ``HookOffTests`` in ``test_selection_v2``
compares selection v2 with the golden of before.

The model is always a fake (``FakeLiteLLM``): no test calls a provider.
"""

import copy
import json
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase

from apps.videos.services.ai.clip_validation import ClipRules, reopen_clip, word_timeline
from apps.videos.services.ai.contracts import ViralClip
from apps.videos.services.ai.selection_v2 import (
    HOOK_MATCH_MIN,
    HOOK_OUTCOMES,
    HOOK_WINDOW_MAX_SECONDS,
    _same_word,
    RUBRIC_CRITERIA,
    apply_hooks,
    choose_clips,
    locate_quote,
    parse_rubric,
)
from apps.videos.tests.services.selection_v2_fixture import (
    VIDEO,
    WORDS,
    FakeLiteLLM,
    capture_selection,
    capture_selection_v2,
    clip,
    sentence_end,
    sentence_start,
    status_error,
    synthetic_words,
)
from apps.videos.tests.services.test_selection_v2 import (
    GOLDEN,
    GOLDEN_HOOK_OFF,
    candidate,
    candidates_answer,
    rubric,
    rubric_item,
    run_v2,
    system,
    user,
)

LOGGER = "apps.videos.services.ai.selection_v2"


def said(sentence, first=0, count=6, words=WORDS):
    """``count`` words of the transcript, from word ``first`` of a sentence: what the model would quote."""
    start = sentence * 10 + first
    return " ".join(item["text"] for item in words[start:start + count])


def opening(quote, score=3, reason="Abre con una pregunta fuerte"):
    return {"quote": quote, "score": score, "reason": reason}


def run_hook(fake, **kwargs):
    return run_v2(fake, AI_SELECTION_HOOK_ENABLED=True, **kwargs)


def timeline(words=WORDS, video=VIDEO):
    return word_timeline(words, 0.5, video)


def viral(start, end, score=50, title="c"):
    return ViralClip(start=start, end=end, title=title, virality_score=score, reasoning="r")


def scored(hook, rest=(2, 2, 2, 2)):
    """A rubric as ``parse_rubric`` leaves it."""
    scores = (hook, *rest)
    return {
        "version": 1, "total": sum(scores), "max": 15,
        "criteria": {
            name: {"score": score, "reason": f"Motivo de {name}"} for name, score in zip(RUBRIC_CRITERIA, scores)
        },
    }


class OffTests(SimpleTestCase):
    def test_without_selection_v2_the_setting_does_nothing(self):
        with self.settings(AI_SELECTION_HOOK_ENABLED=True):
            self.assertEqual(capture_selection(), GOLDEN)

    def test_the_default_is_off(self):
        from django.conf import settings

        self.assertIs(settings.AI_SELECTION_HOOK_ENABLED, False)
        self.assertEqual(settings.AI_SELECTION_HOOK_BEFORE_SECONDS, 15.0)
        self.assertEqual(settings.AI_SELECTION_HOOK_INSIDE_SECONDS, 15.0)


class PromptTests(SimpleTestCase):
    """On, the calls are the same two: only the rubric call asks for more."""

    def test_the_rubric_call_also_asks_for_the_opening_and_no_call_is_added(self):
        captured = capture_selection_v2(AI_SELECTION_HOOK_ENABLED=True)

        self.assertEqual(len(captured["calls"]), 2)
        self.assertEqual(captured["attempts"], 2)
        # Pass 1 is byte for byte the one of selection v2 without the hook.
        self.assertEqual(captured["calls"][0], GOLDEN_HOOK_OFF["calls"][0])
        second = captured["calls"][1]
        self.assertNotEqual(second["messages"], GOLDEN_HOOK_OFF["calls"][1]["messages"])
        self.assertIn("'opening' is the sentence the clip SHOULD OPEN ON", system(second))
        self.assertIn("COPIED VERBATIM", system(second))
        # The model is told how far into the candidate an opening can be.
        self.assertIn("in the candidate's FIRST 15 SECONDS or in its BEFORE line", system(second))
        self.assertIn("An opening further into the candidate is never used", system(second))
        self.assertIn("never give a time", system(second))
        self.assertIn('"opening": {"quote": <string>, "score": <0-3>, "reason": <string>}', system(second))
        schema = second["response_format"]["response_schema"]
        self.assertIn("opening", json.dumps(schema))
        self.assertNotIn("opening", json.dumps(GOLDEN_HOOK_OFF["calls"][1]["response_format"]))

    def test_what_is_said_right_before_each_candidate_is_shown_apart(self):
        fake = FakeLiteLLM(candidates_answer(candidate(0), candidate(6)), rubric(rubric_item(1), rubric_item(2)))

        run_hook(fake, max_clips=2)

        text = user(fake.calls[1])
        # Nothing before the first one; the 15 s before the second (it starts at 34.2): from word 5 of sentence 3.
        self.assertIn("BEFORE 1: -\nCANDIDATE 1 (22 s): palabra0x0", text)
        self.assertIn(f"BEFORE 2: {said(3, 5, 25)}\nCANDIDATE 2 (22 s): palabra6x0", text)
        self.assertIn("It is NOT part of the clip: never score it", system(fake.calls[1]))

    def test_how_far_before_is_a_setting(self):
        fake = FakeLiteLLM(candidates_answer(candidate(6)), rubric(rubric_item(1)))

        run_hook(fake, max_clips=1, AI_SELECTION_HOOK_BEFORE_SECONDS=6.0)

        self.assertIn(f"BEFORE 1: {said(5, 0, 10)}\nCANDIDATE 1", user(fake.calls[1]))

    def test_how_far_inside_is_a_setting_and_the_prompt_says_it(self):
        fake = FakeLiteLLM(candidates_answer(candidate(6)), rubric(rubric_item(1)))

        run_hook(fake, max_clips=1, AI_SELECTION_HOOK_INSIDE_SECONDS=8.0)

        self.assertIn("in the candidate's FIRST 8 SECONDS or", system(fake.calls[1]))

    def test_the_windows_have_a_maximum(self):
        self.assertEqual(HOOK_WINDOW_MAX_SECONDS, 30.0)

        def calls(**settings):
            fake = FakeLiteLLM(
                candidates_answer(candidate(20, sentences=8)),
                rubric(rubric_item(1, (1, 2, 2, 2, 2), opening=opening(said(13)))),
            )
            result = run_hook(fake, max_clips=1, **settings)
            return fake.calls[1]["messages"], result.selection_stats["hook"]

        at_most = calls(AI_SELECTION_HOOK_BEFORE_SECONDS=30.0, AI_SELECTION_HOOK_INSIDE_SECONDS=30.0)
        huge = calls(AI_SELECTION_HOOK_BEFORE_SECONDS=3000.0, AI_SELECTION_HOOK_INSIDE_SECONDS=3000.0)

        self.assertEqual(huge, at_most)
        self.assertIn("FIRST 30 SECONDS", huge[0][0]["content"])
        # 30 s before 114.0 is 84.0: from the last word of sentence 14 (84.3); sentence 13 is out of reach.
        self.assertIn(f"BEFORE 1: {said(14, 9, 3)}", huge[0][1]["content"])
        self.assertEqual(huge[1]["not_found"], 1)
        # A value that is not a usable number is the default.
        self.assertIn("FIRST 15 SECONDS", calls(AI_SELECTION_HOOK_INSIDE_SECONDS=-5.0)[0][0]["content"])

    def test_without_word_times_the_rubric_call_is_the_plain_one(self):
        # One item per sentence: nothing to place a quote on.
        sentences = [
            {"start": sentence_start(n), "end": sentence_end(n), "text": said(n, 0, 10)} for n in range(60)
        ]
        answers = lambda: (  # noqa: E731
            candidates_answer(clip(sentence_start(6), sentence_end(9), 80, "A")),
            rubric(rubric_item(1, (1, 2, 2, 2, 2), opening=opening(said(5)))),
        )
        on, off = FakeLiteLLM(*answers()), FakeLiteLLM(*answers())

        result = run_hook(on, max_clips=1, words=sentences)
        run_v2(off, max_clips=1, words=sentences)

        self.assertEqual(
            [(call["messages"], call["response_format"]) for call in on.calls],
            [(call["messages"], call["response_format"]) for call in off.calls],
        )
        self.assertEqual(result.data.clips[0].start, sentence_start(6))
        self.assertNotIn("hook_moved_from", result.clip_rubrics[0])
        self.assertEqual(result.selection_stats["hook"], {name: 0 for name in HOOK_OUTCOMES})


class LocateQuoteTests(SimpleTestCase):
    SPEECH = (
        "Bueno, hoy vamos a hablar de fútbol. ¿Sabés por qué perdió la Selección? "
        "Porque jugó con una formación táctica equivocada. Y nadie lo dijo. "
        "¿Sabés por qué perdió el campeonato? Nadie lo sabe."
    )

    def words(self):
        items, t = [], 0.0
        for text in self.SPEECH.split():
            items.append({"start": round(t, 2), "end": round(t + 0.4, 2), "text": text})
            t += 1.0 if text.endswith((".", "?")) else 0.5
        return word_timeline(items, 0.5)

    def find(self, quote, low=0.0, high=1000.0):
        words = self.words()
        index, outcome = locate_quote(quote, words, low, high)
        return (None if index is None else words[index].token), outcome

    def test_a_quote_copied_as_it_is(self):
        self.assertEqual(self.find("Porque jugó con una formación táctica"), ("porque", "found"))

    def test_case_accents_and_punctuation_do_not_count(self):
        self.assertEqual(self.find("PORQUE JUGO, con una... formacion «tactica»"), ("porque", "found"))

    def test_a_word_a_little_different_or_missing_is_still_found(self):
        self.assertEqual(HOOK_MATCH_MIN, 0.8)
        # A plural the model added, a typo, and a word of the transcript it skipped.
        self.assertEqual(self.find("Porque jugó con unas formaciones tácticas equivocadas"), ("porque", "found"))
        self.assertEqual(self.find("Porque jugó con una formasión táctica"), ("porque", "found"))
        self.assertEqual(self.find("Porque jugó una formación táctica equivocada"), ("porque", "found"))
        # 4 of 5 words is the least: 3 of 5 is not the quote.
        self.assertEqual(self.find("Porque jugó con el equipo"), (None, "not_found"))
        self.assertEqual(self.find("Porque jugó con una defensa"), ("porque", "found"))

    def test_words_that_only_look_alike_are_different_words(self):
        pairs = (
            ("pero", "perro"), ("nunca", "nuca"), ("antes", "entes"), ("siempre", "siembre"),
            # Long and nearly the same letters, but another first letter: another word.
            ("presentar", "representar"),
        )
        for one, other in pairs:
            with self.subTest(one=one, other=other):
                self.assertFalse(_same_word(one, other))
                self.assertFalse(_same_word(other, one))
        # A plural or a typo in a long word still is the same word; a number never is.
        for one, other in (("formacion", "formaciones"), ("tactica", "tacticas"), ("formasion", "formacion")):
            self.assertTrue(_same_word(one, other))
        self.assertFalse(_same_word("100000", "100001"))
        self.assertTrue(_same_word("pero", "pero"))

    def test_a_quote_from_further_into_the_clip_is_not_taken_for_a_weaker_one_near_the_start(self):
        text = (
            "Lo que pasa es raro en este mercado. " + "Y seguimos hablando de otra cosa un rato largo. " * 9
            + "Lo que pasa es que nadie ahorra."
        )
        items = [
            {"start": round(i * 0.5, 2), "end": round(i * 0.5 + 0.4, 2), "text": word}
            for i, word in enumerate(text.split())
        ]
        words = word_timeline(items, 0.5)
        far = next(word.start for word in words if word.token == "nadie") - 2.5
        self.assertGreater(far, 15.0)
        # Looked for only in the window, the first one passes with 4 of 5 words...
        self.assertEqual(locate_quote("lo que pasa es que", words, 0.0, 15.0), (0, "found"))
        # ...but the model read the whole candidate, and there the quote is the second one.
        self.assertEqual(
            locate_quote("lo que pasa es que", words, 0.0, 15.0, search_low=0.0, search_high=60.0),
            (None, "out_of_window"),
        )
        # As good outside the window as inside it: nobody knows which one it meant.
        self.assertEqual(
            locate_quote("lo que pasa es", words, 0.0, 15.0, search_low=0.0, search_high=60.0), (None, "ambiguous"),
        )
        # And a search that ends before the second one still finds the first.
        self.assertEqual(
            locate_quote("lo que pasa es raro", words, 0.0, 15.0, search_low=0.0, search_high=60.0), (0, "found"),
        )

    def test_the_quote_starts_where_its_first_word_is(self):
        # The right words after a first word that is not there: never found one word later.
        self.assertEqual(self.find("Aunque jugó con una formación táctica"), (None, "not_found"))

    def test_words_the_model_made_up_are_not_found(self):
        self.assertEqual(self.find("El técnico renunció después del partido"), (None, "not_found"))

    def test_a_quote_too_short_is_never_looked_for(self):
        self.assertEqual(self.find("Porque jugó"), (None, "not_found"))
        self.assertEqual(self.find(""), (None, "not_found"))
        self.assertEqual(self.find(None), (None, "not_found"))
        self.assertEqual(self.find("... ¿? !!"), (None, "not_found"))

    def test_only_inside_the_window(self):
        words = self.words()
        start = next(word.start for word in words if word.token == "porque")
        self.assertEqual(self.find("Porque jugó con una formación", low=start, high=start), ("porque", "found"))
        self.assertEqual(self.find("Porque jugó con una formación", low=start + 0.1), (None, "not_found"))
        self.assertEqual(self.find("Porque jugó con una formación", high=start - 0.1), (None, "not_found"))

    def test_a_quote_said_twice_is_ambiguous(self):
        self.assertEqual(self.find("¿Sabés por qué perdió"), (None, "ambiguous"))
        # With enough of it to tell them apart, it is the better match.
        words = self.words()
        index, outcome = locate_quote("¿Sabés por qué perdió el campeonato?", words, 0.0, 1000.0)
        self.assertEqual(outcome, "found")
        self.assertEqual(words[index + 5].token, "campeonato")
        # And the window leaves only one of them.
        second = words[index].start
        self.assertEqual(self.find("¿Sabés por qué perdió", high=second - 1), ("sabes", "found"))


class ReopenClipTests(SimpleTestCase):
    """``clip_validation.reopen_clip``: a start moved with the rules of every other cut."""

    RULES = ClipRules(min_seconds=15.0, max_seconds=60.0, sentence_snap_seconds=3.0)
    # A margin that reaches the next sentence end of the fixture (5.7 s later).
    WIDE = ClipRules(min_seconds=15.0, max_seconds=60.0, sentence_snap_seconds=6.0)

    def reopen(self, clip_, word, rules=None, others=(), video_end=VIDEO, words=WORDS):
        return reopen_clip(clip_, timeline(words), word, rules or self.RULES, 15.0, others, video_end)

    def test_the_start_moves_back_to_what_sets_the_scene_off(self):
        base = viral(sentence_start(6), sentence_end(9))

        moved, outcome = self.reopen(base, 50)

        self.assertEqual(outcome, "moved")
        self.assertEqual((moved.start, moved.end), (sentence_start(5), sentence_end(9)))

    def test_a_word_in_the_middle_of_a_sentence_goes_to_the_start_of_that_sentence(self):
        base = viral(sentence_start(6), sentence_end(9))
        # 1.5 s into sentence 5: its start is that near, and it is never the NEXT sentence.
        moved, outcome = self.reopen(base, 53)
        self.assertEqual((outcome, moved.start), ("moved", sentence_start(5)))
        # 4 s into it: further than AI_CLIP_SENTENCE_SNAP_SECONDS, so the start stays.
        same, outcome = self.reopen(base, 58)
        self.assertEqual((outcome, same), ("boundary", base))

    def test_the_fillers_it_would_open_with_are_trimmed(self):
        words = synthetic_words(fillers={5: ["Bueno,", "entonces,"]})
        base = viral(sentence_start(6), sentence_end(9))

        moved, outcome = self.reopen(base, 50, words=words)

        self.assertEqual((outcome, moved.start), ("moved", words[52]["start"]))

    def test_where_it_already_starts_is_no_move(self):
        base = viral(sentence_start(6), sentence_end(9))
        self.assertEqual(self.reopen(base, 60), (base, "same"))
        self.assertEqual(self.reopen(base, 62), (base, "same"))  # mid-sentence, back to its own start

    def test_too_long_is_not_moved_and_the_end_never_moves_back(self):
        base = viral(sentence_start(6), sentence_end(15))  # 56.2 s
        self.assertEqual(self.reopen(base, 50), (base, "duration"))  # 61.9 s

    def test_left_short_the_end_goes_on_to_the_next_sentence_end(self):
        base = viral(sentence_start(6), sentence_end(8))  # 16.3 s

        moved, outcome = self.reopen(base, 70, rules=self.WIDE)  # sentence 7: 10.6 s left

        self.assertEqual(outcome, "moved")
        self.assertEqual((moved.start, moved.end), (sentence_start(7), sentence_end(9)))
        self.assertGreaterEqual(moved.end - moved.start, 15.0)
        self.assertGreater(moved.end, base.end)

    def test_the_end_only_goes_on_as_far_as_a_cut_may_move(self):
        base = viral(sentence_start(6), sentence_end(8))
        # The next sentence end is 5.7 s later: further than AI_CLIP_SENTENCE_SNAP_SECONDS (3 s).
        self.assertEqual(self.reopen(base, 70), (base, "duration"))
        self.assertEqual(self.reopen(base, 70, rules=self.WIDE)[1], "moved")

    def test_at_least_half_of_the_clip_that_was_scored_stays_in_it(self):
        from apps.videos.services.ai.clip_validation import REOPEN_MIN_KEPT_SHARE

        self.assertEqual(REOPEN_MIN_KEPT_SHARE, 0.5)
        short = ClipRules(min_seconds=15.0, max_seconds=30.0, sentence_snap_seconds=3.0)
        base = viral(sentence_start(10), sentence_end(12))  # 57.0-73.3, 16.3 s
        # At its last sentence only 4.9 s of the 16.3 scored would be left: another clip.
        self.assertEqual(self.reopen(base, 120, rules=short), (base, "coverage"))
        self.assertEqual(self.reopen(base, 120, rules=self.WIDE), (base, "coverage"))
        # 10.6 of 16.3 s is over half.
        self.assertEqual(self.reopen(base, 110, rules=self.WIDE)[1], "moved")
        # A start that moves back keeps all of it.
        self.assertEqual(self.reopen(base, 90, rules=short)[1], "moved")
        # Exactly half is enough: 4 sentences of 5.7 s, without the pause after the last one.
        even = viral(sentence_start(10), sentence_start(14))
        self.assertEqual(self.reopen(even, 120, rules=self.WIDE)[1], "moved")
        self.assertEqual(self.reopen(even, 130, rules=self.WIDE), (even, "coverage"))

    def test_left_short_with_no_room_to_go_on_is_not_moved(self):
        base = viral(sentence_start(6), sentence_end(8))
        # The video ends with the clip.
        self.assertEqual(self.reopen(base, 70, rules=self.WIDE, video_end=sentence_end(8)), (base, "duration"))
        # The longest clip is as long as this one: no end reaches the minimum inside it.
        tight = ClipRules(min_seconds=15.0, max_seconds=15.5, sentence_snap_seconds=3.0)
        short = viral(sentence_start(6), sentence_start(6) + 15.4)
        self.assertEqual(self.reopen(short, 70, rules=tight)[1], "duration")
        # The next sentence end is near enough, but with it the clip would be 16.3 s and the longest is 16.
        capped = ClipRules(min_seconds=15.0, max_seconds=16.0, sentence_snap_seconds=6.0)
        self.assertEqual(self.reopen(base, 70, rules=capped), (base, "duration"))

    def test_it_never_overlaps_another_clip(self):
        base = viral(sentence_start(6), sentence_end(9))
        earlier = viral(sentence_start(1), sentence_end(5))
        self.assertEqual(self.reopen(base, 50, others=[earlier]), (base, "overlap"))
        # Touching is not overlapping.
        touching = viral(sentence_start(1), sentence_start(5))
        self.assertEqual(self.reopen(base, 50, others=[touching])[1], "moved")
        # Nor does the end it takes when left short.
        short = viral(sentence_start(6), sentence_end(8))
        later = viral(sentence_start(9), sentence_end(12))
        self.assertEqual(self.reopen(short, 70, rules=self.WIDE, others=[later]), (short, "overlap"))

    def test_every_edge_is_a_word_edge(self):
        starts = {word["start"] for word in WORDS}
        ends = {word["end"] for word in WORDS}
        for word in (41, 50, 53, 70, 75):
            moved, _outcome = self.reopen(viral(sentence_start(6), sentence_end(8)), word, rules=self.WIDE)
            self.assertIn(moved.start, starts)
            self.assertIn(moved.end, ends)


class ApplyHooksTests(SimpleTestCase):
    RULES = ClipRules(min_seconds=15.0, max_seconds=60.0).refined()

    def apply(self, clips, rubrics, openings, **kwargs):
        return apply_hooks(clips, rubrics, openings, timeline(), self.RULES, VIDEO, **kwargs)

    def test_the_rubric_of_a_moved_clip_is_the_one_of_the_clip_it_is_now(self):
        clips = [viral(sentence_start(6), sentence_end(9))]
        rubrics = {0: scored(1)}
        before = copy.deepcopy(rubrics)

        moved, after, stats = self.apply(clips, rubrics, {0: opening(said(5), 3, "Abre con la pregunta")})

        self.assertEqual((moved[0].start, moved[0].end), (sentence_start(5), sentence_end(9)))
        self.assertEqual(after[0]["criteria"]["hook"], {"score": 3, "reason": "Abre con la pregunta"})
        self.assertEqual(after[0]["total"], 3 + 8)
        self.assertEqual(after[0]["total"], sum(entry["score"] for entry in after[0]["criteria"].values()))
        self.assertEqual(after[0]["hook_moved_from"], sentence_start(6))
        self.assertEqual(after[0]["hook_before"], {"score": 1, "reason": "Motivo de hook"})
        # The other criteria are the model's, untouched; and the quote is not kept.
        for name in RUBRIC_CRITERIA[1:]:
            self.assertEqual(after[0]["criteria"][name], before[0]["criteria"][name])
        self.assertNotIn("palabra", json.dumps(after))
        self.assertEqual(stats, {**{name: 0 for name in HOOK_OUTCOMES}, "moved": 1})
        # What came in was not changed.
        self.assertEqual(rubrics, before)
        self.assertEqual(clips[0].start, sentence_start(6))

    def test_only_a_hook_that_scores_more_moves_the_start(self):
        clips = [viral(sentence_start(6), sentence_end(9))]
        for current, new in ((2, 2), (3, 2), (1, 1), (3, 3)):
            with self.subTest(current=current, new=new):
                rubrics = {0: scored(current)}
                moved, after, stats = self.apply(clips, rubrics, {0: opening(said(5), new)})
                self.assertEqual(moved, clips)
                self.assertEqual(after, rubrics)
                self.assertEqual(stats["not_better"], 1)
                self.assertEqual(stats["moved"], 0)

    def test_what_did_not_move_keeps_its_rubric_and_is_counted(self):
        base = viral(sentence_start(6), sentence_end(9))
        cases = {
            "no_opening": ([base], {}),
            "not_found": ([base], {0: opening("esto nunca se dijo en el video")}),
            # Sentence 20 is said, but nowhere near the clip.
            "not_found ": ([base], {0: opening(said(20))}),
            # Said further into the clip than the window: the model read it there.
            "out_of_window": ([viral(sentence_start(6), sentence_end(12))], {0: opening(said(10))}),
            "unchanged": ([base], {0: opening(said(6))}),
            # The reviewer's case: only 4.9 s of the 16.3 s that were scored would be left.
            "rejected_coverage": ([viral(sentence_start(10), sentence_end(12))], {0: opening(said(12))}),
            # Enough is left, but the end would have to go on 5.7 s to reach the minimum.
            "rejected_duration ": ([viral(sentence_start(6), sentence_end(8))], {0: opening(said(7))}),
            "rejected_boundary": ([base], {0: opening(said(5, 8, 5))}),
            "rejected_duration": ([viral(sentence_start(6), sentence_end(15))], {0: opening(said(5))}),
            "rejected_overlap": ([base, viral(sentence_start(1), sentence_end(5))], {0: opening(said(5))}),
        }
        for outcome, (clips, openings) in cases.items():
            with self.subTest(outcome=outcome):
                rubrics = {0: scored(1)}
                moved, after, stats = self.apply(clips, rubrics, openings)
                self.assertEqual(moved, clips)
                self.assertEqual(after, rubrics)
                self.assertEqual(stats, {**{name: 0 for name in HOOK_OUTCOMES}, outcome.strip(): 1})

    def test_the_quote_is_looked_for_in_a_window_around_the_start(self):
        clips = [viral(sentence_start(6), sentence_end(12))]  # 39.1 s
        rubrics = {0: scored(1)}
        # 11.4 s before the start: inside the 15 s of before, outside 10 s.
        self.assertEqual(self.apply(clips, rubrics, {0: opening(said(4))})[2]["moved"], 1)
        self.assertEqual(self.apply(clips, rubrics, {0: opening(said(4))}, before_seconds=10.0)[2]["not_found"], 1)
        # 11.4 s into the clip: the same on the other side.
        self.assertEqual(self.apply(clips, rubrics, {0: opening(said(8))})[2]["moved"], 1)
        self.assertEqual(
            self.apply(clips, rubrics, {0: opening(said(8))}, inside_seconds=10.0)[2]["out_of_window"], 1,
        )
        # And 17.1 s away is outside both: before, nobody showed it to the model; inside, it is past the window.
        self.assertEqual(self.apply(clips, rubrics, {0: opening(said(3))})[2]["not_found"], 1)
        self.assertEqual(self.apply(clips, rubrics, {0: opening(said(9))})[2]["out_of_window"], 1)

    def test_a_clip_that_would_be_mostly_another_one_keeps_its_start_and_its_rubric(self):
        # 57.0-73.3 with the short range (15-30 s) and an opening in its last sentence. Moved, it would be
        # 68.4-84.7: 4.9 s of what the rubric scored and 11.4 s nobody read, with the same payoff 3.
        rules = ClipRules(min_seconds=15.0, max_seconds=30.0).refined()
        clips = [viral(sentence_start(10), sentence_end(12))]
        rubrics = {0: scored(1, (2, 3, 2, 2))}

        moved, after, stats = apply_hooks(clips, rubrics, {0: opening(said(12), 3)}, timeline(), rules, VIDEO)

        self.assertEqual((moved[0].start, moved[0].end), (sentence_start(10), sentence_end(12)))
        self.assertEqual(after, rubrics)
        self.assertEqual(after[0]["total"], 10)
        self.assertEqual(stats, {**{name: 0 for name in HOOK_OUTCOMES}, "rejected_coverage": 1})

    def test_a_moved_start_never_reaches_another_candidate_chosen_or_not(self):
        # Two neighbours that both want the sentence between them: only the better one gets it.
        clips = [viral(sentence_start(1), sentence_end(4)), viral(sentence_start(6), sentence_end(9))]
        rubrics = {0: scored(1, (1, 1, 1, 1)), 1: scored(1)}
        openings = {0: opening(said(1, 0)), 1: opening(said(5))}

        moved, after, stats = self.apply(clips, rubrics, openings)

        self.assertEqual(moved[1].start, sentence_start(5))
        self.assertLessEqual(moved[0].end, moved[1].start)
        self.assertEqual((stats["moved"], stats["unchanged"]), (1, 1))

    def test_the_duration_stays_in_the_range_whatever_the_model_quotes(self):
        rules = ClipRules(min_seconds=15.0, max_seconds=30.0).refined()
        base = viral(sentence_start(10), sentence_end(13))
        for sentence in range(6, 16):
            for first in (0, 3, 7):
                moved, _after, _stats = apply_hooks(
                    [base], {0: scored(0)}, {0: opening(said(sentence, first))}, timeline(), rules, VIDEO,
                    before_seconds=30.0, inside_seconds=30.0,
                )
                length = moved[0].end - moved[0].start
                self.assertGreaterEqual(length, 15.0 - 1e-6)
                self.assertLessEqual(length, 30.0 + 1e-6)
                self.assertGreaterEqual(moved[0].end, base.end)
                self.assertLessEqual(moved[0].end, VIDEO)
                # Never further than a cut may move, and at least half of what was scored is still there.
                self.assertLessEqual(moved[0].end - base.end, rules.sentence_snap_seconds + 1e-6)
                kept = base.end - max(base.start, moved[0].start)
                self.assertGreaterEqual(kept, 0.5 * (base.end - base.start) - 1e-6)


class OpeningParsingTests(SimpleTestCase):
    def answer(self, *items):
        return json.dumps({"scores": list(items)})

    def test_the_opening_is_read_next_to_the_rubric(self):
        openings = {}
        rubrics = parse_rubric(
            self.answer(rubric_item(1, opening=opening("uno dos tres", 3, "Abre\ncon   fuerza")), rubric_item(2)), 2,
            openings,
        )
        self.assertEqual(set(rubrics), {0, 1})
        self.assertEqual(openings, {0: {"quote": "uno dos tres", "score": 3, "reason": "Abre con fuerza"}})
        # The rubric itself has nothing of it.
        self.assertNotIn("opening", rubrics[0])

    def test_without_asking_for_it_an_opening_in_the_answer_is_not_read(self):
        rubrics = parse_rubric(self.answer(rubric_item(1, opening=opening("uno dos tres"))), 1)
        self.assertNotIn("opening", json.dumps(rubrics))

    def test_a_malformed_opening_only_leaves_that_candidate_without_one(self):
        openings = {}
        rubrics = parse_rubric(self.answer(
            rubric_item(1, opening="uno dos tres"),
            rubric_item(2, opening={"quote": "uno dos tres", "score": "alto"}),
            rubric_item(3, opening={"quote": "", "score": 2}),
            rubric_item(4, opening={"quote": "x" * 500, "score": 9, "reason": "y" * 500}),
            rubric_item(5, opening=None),
        ), 5, openings)
        self.assertEqual(set(rubrics), {0, 1, 2, 3, 4})
        self.assertEqual(set(openings), {3})
        self.assertEqual((len(openings[3]["quote"]), openings[3]["score"], len(openings[3]["reason"])), (200, 3, 160))


class LowHookTests(SimpleTestCase):
    def clips(self, count):
        return [viral(30.0 * i, 30.0 * i + 20.0) for i in range(count)]

    def test_a_low_hook_goes_last_whatever_its_total(self):
        clips = self.clips(4)
        rubrics = {0: scored(1, (3, 3, 3, 3)), 1: scored(2, (1, 1, 1, 1)), 2: scored(0, (3, 3, 3, 3)), 3: scored(2)}
        self.assertEqual(choose_clips(clips, rubrics, 2, low_hook_last=True), [1, 3])
        # Without the hook the totals decide, as before.
        self.assertEqual(choose_clips(clips, rubrics, 2), [0, 2])

    def test_the_count_is_never_lower_for_it(self):
        clips = self.clips(4)
        rubrics = {0: scored(1, (3, 3, 3, 3)), 1: scored(2, (1, 1, 1, 1)), 2: scored(0, (3, 3, 3, 3)), 3: scored(2)}
        # Then the low hooks, best total first.
        self.assertEqual(choose_clips(clips, rubrics, 3, low_hook_last=True), [0, 1, 3])
        self.assertEqual(choose_clips(clips, rubrics, 4, low_hook_last=True), [0, 1, 2, 3])
        only_low = {0: scored(1), 1: scored(0)}
        self.assertEqual(choose_clips(self.clips(2), only_low, 2, low_hook_last=True), [0, 1])

    def test_a_candidate_nobody_scored_goes_before_a_low_hook(self):
        clips = self.clips(3)
        rubrics = {0: scored(1, (3, 3, 3, 3)), 2: scored(2)}
        self.assertEqual(choose_clips(clips, rubrics, 2, low_hook_last=True), [1, 2])

    def test_a_rubric_without_criteria_is_not_held_back(self):
        clips = self.clips(2)
        rubrics = {0: {"total": 9, "max": 15}, 1: {"total": 12, "max": 15}}
        self.assertEqual(choose_clips(clips, rubrics, 1, low_hook_last=True), [1])


class SelectionTests(SimpleTestCase):
    """The whole selection with the hook on, against the fake model."""

    FOUR = [candidate(n, score=90 - i) for i, n in enumerate((6, 14, 22, 30))]

    def test_the_start_moves_and_the_rubric_says_so(self):
        fake = FakeLiteLLM(
            candidates_answer(*self.FOUR),
            rubric(
                rubric_item(1, (1, 2, 2, 2, 2), opening=opening(said(5), 3, "Abre con la provocación")),
                rubric_item(2, (2, 2, 2, 2, 2), opening=opening(said(14), 2, "Ya abre bien")),
                rubric_item(3, (2, 2, 2, 2, 1)),
                rubric_item(4, (2, 1, 1, 1, 1), opening=opening("palabras que nadie dijo nunca", 3)),
            ),
        )

        with self.assertLogs(LOGGER, level="INFO") as logs:
            result = run_hook(fake, max_clips=2)

        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(len(result.attempts), 2)
        first, second = result.data.clips
        self.assertEqual((first.title, first.start, first.end), ("C6", sentence_start(5), sentence_end(9)))
        self.assertEqual((second.title, second.start, second.end), ("C14", sentence_start(14), sentence_end(17)))
        moved, kept = result.clip_rubrics
        self.assertEqual(moved["criteria"]["hook"], {"score": 3, "reason": "Abre con la provocación"})
        self.assertEqual(moved["total"], 11)
        self.assertEqual(moved["hook_moved_from"], sentence_start(6))
        self.assertEqual(moved["hook_before"], {"score": 1, "reason": "Motivo de hook"})
        self.assertNotIn("hook_moved_from", kept)
        self.assertEqual(kept["total"], 10)
        self.assertEqual(result.selection_stats["hook"], {
            **{name: 0 for name in HOOK_OUTCOMES}, "moved": 1, "not_better": 1, "no_opening": 1, "not_found": 1,
        })
        # ``virality_score`` is still the one of pass 1.
        self.assertEqual([c.virality_score for c in result.data.clips], [90, 89])
        # The log has counts and nothing that was said or that the model wrote.
        line = next(message for message in logs.output if "selection_v2.hook_applied" in message)
        self.assertIn(
            "candidates=4 openings=3 moved=1 unchanged=0 no_opening=1 not_better=1 not_found=1 ambiguous=0 "
            "out_of_window=0 rejected_boundary=0 rejected_coverage=0 rejected_duration=0 rejected_overlap=0", line,
        )
        for text in ("palabra", "provocación", "Abre", "nadie"):
            self.assertNotIn(text, "\n".join(logs.output))

    def test_the_same_answer_with_the_hook_off_moves_nothing(self):
        answers = (
            candidates_answer(*self.FOUR),
            rubric(
                rubric_item(1, (1, 2, 2, 2, 2), opening=opening(said(5), 3)), rubric_item(2), rubric_item(3),
                rubric_item(4),
            ),
        )
        result = run_v2(FakeLiteLLM(*answers), max_clips=4)

        self.assertEqual([c.start for c in result.data.clips], [sentence_start(n) for n in (6, 14, 22, 30)])
        self.assertNotIn("hook_moved_from", json.dumps(result.clip_rubrics))
        self.assertNotIn("opening", json.dumps(result.clip_rubrics))
        self.assertNotIn("hook", result.selection_stats)

    def test_a_clip_left_short_ends_later_and_stays_in_the_range(self):
        short = clip(sentence_start(6), sentence_end(8), 80, "Corto")  # 16.3 s
        fake = FakeLiteLLM(
            candidates_answer(short), rubric(rubric_item(1, (0, 2, 2, 2, 2), opening=opening(said(7), 2))),
        )

        result = run_hook(fake, max_clips=1, AI_CLIP_SENTENCE_SNAP_SECONDS=6.0)

        chosen = result.data.clips[0]
        self.assertEqual((chosen.start, chosen.end), (sentence_start(7), sentence_end(9)))
        self.assertTrue(15.0 <= chosen.end - chosen.start <= 60.0)
        self.assertEqual(result.clip_rubrics[0]["hook_moved_from"], sentence_start(6))

    def test_a_rejected_move_is_counted_in_the_log(self):
        # The same clip with the default margin (3 s): the end cannot go on that far.
        short = clip(sentence_start(6), sentence_end(8), 80, "Corto")
        far = clip(sentence_start(20), sentence_end(22), 70, "Lejos")
        fake = FakeLiteLLM(
            candidates_answer(short, far),
            rubric(
                rubric_item(1, (0, 2, 2, 2, 2), opening=opening(said(7), 2)),
                rubric_item(2, (1, 3, 3, 2, 2), opening=opening(said(22), 3)),
            ),
        )

        with self.assertLogs(LOGGER, level="INFO") as logs:
            result = run_hook(fake, max_clips=2, clip_length="short")

        self.assertEqual(
            [(c.start, c.end) for c in result.data.clips],
            [(sentence_start(6), sentence_end(8)), (sentence_start(20), sentence_end(22))],
        )
        # The rubrics are the ones the model gave the clips that are still there.
        self.assertEqual([r["total"] for r in result.clip_rubrics], [8, 11])
        self.assertNotIn("hook_moved_from", json.dumps(result.clip_rubrics))
        line = next(message for message in logs.output if "selection_v2.hook_applied" in message)
        self.assertIn("moved=0", line)
        self.assertIn("rejected_coverage=1 rejected_duration=1", line)

    def test_the_project_range_is_the_limit(self):
        # Short clips (15-30 s): 27.7 s fits, one sentence more does not.
        fits = FakeLiteLLM(
            candidates_answer(candidate(6)), rubric(rubric_item(1, (1, 2, 2, 2, 2), opening=opening(said(5)))),
        )
        too_long = FakeLiteLLM(
            candidates_answer(candidate(6)), rubric(rubric_item(1, (1, 2, 2, 2, 2), opening=opening(said(4)))),
        )

        moved = run_hook(fits, max_clips=1, clip_length="short")
        kept = run_hook(too_long, max_clips=1, clip_length="short")

        self.assertEqual(moved.data.clips[0].start, sentence_start(5))
        self.assertEqual(kept.data.clips[0].start, sentence_start(6))
        self.assertEqual(kept.selection_stats["hook"]["rejected_duration"], 1)
        self.assertEqual(kept.clip_rubrics[0]["criteria"]["hook"]["score"], 1)

    def test_a_low_hook_is_left_for_last_after_the_moves(self):
        fake = lambda: FakeLiteLLM(  # noqa: E731
            candidates_answer(*self.FOUR),
            rubric(
                # Low, and moved to a 3: no longer low.
                rubric_item(1, (1, 2, 2, 2, 2), opening=opening(said(5), 3)),
                # Low with the best total, and nothing better to open on.
                rubric_item(2, (1, 3, 3, 3, 3), opening=opening(said(14), 1)),
                rubric_item(3, (2, 1, 1, 1, 1)),
                rubric_item(4, (2, 2, 1, 1, 1)),
            ),
        )

        two = run_hook(fake(), max_clips=2)
        three = run_hook(fake(), max_clips=3)
        four = run_hook(fake(), max_clips=4)

        self.assertEqual([c.title for c in two.data.clips], ["C6", "C30"])
        self.assertEqual([c.title for c in three.data.clips], ["C6", "C22", "C30"])
        # It is only used to reach the count, and the count is never lower.
        self.assertEqual([c.title for c in four.data.clips], ["C6", "C14", "C22", "C30"])
        # Without the hook the best total goes first.
        off = run_v2(fake(), max_clips=2)
        self.assertEqual([c.title for c in off.data.clips], ["C6", "C14"])
        self.assertEqual(off.data.clips[0].start, sentence_start(6))

    def test_the_clips_chosen_never_overlap_and_stay_in_the_video(self):
        neighbours = [candidate(n, score=90 - n) for n in (0, 5, 10, 15, 20, 25)]
        fake = FakeLiteLLM(
            candidates_answer(*neighbours),
            rubric(*(
                rubric_item(number, (1, 2, 2, 2, 2), opening=opening(said(first - 1 if first else 1), 3))
                for number, first in enumerate((0, 5, 10, 15, 20, 25), start=1)
            )),
        )

        result = run_hook(fake, max_clips=3)

        clips = sorted(result.data.clips, key=lambda c: c.start)
        self.assertEqual(len(clips), 3)
        for one, other in zip(clips, clips[1:]):
            self.assertLessEqual(one.end, other.start)
        for chosen in clips:
            self.assertGreaterEqual(chosen.start, 0.0)
            self.assertLessEqual(chosen.end, VIDEO)
            self.assertTrue(15.0 <= chosen.end - chosen.start <= 60.0)

    def test_a_rubric_that_fails_keeps_the_clips_of_pass_one(self):
        fake = FakeLiteLLM(candidates_answer(*self.FOUR), status_error(500), status_error(500))

        result = run_hook(fake, max_clips=2)

        self.assertEqual([c.title for c in result.data.clips], ["C6", "C14"])
        self.assertEqual(result.clip_rubrics, [None, None])
        self.assertEqual(result.selection_stats["hook"], {name: 0 for name in HOOK_OUTCOMES})

    def test_the_fallback_model_is_asked_for_the_opening_too(self):
        fake = FakeLiteLLM(
            candidates_answer(candidate(6)), status_error(500),
            rubric(rubric_item(1, (1, 2, 2, 2, 2), opening=opening(said(5)))),
        )

        result = run_hook(fake, max_clips=1)

        self.assertEqual(fake.calls[1]["messages"], fake.calls[2]["messages"])
        self.assertIn("opening", json.dumps(fake.calls[2]["response_format"]))
        self.assertEqual(result.data.clips[0].start, sentence_start(5))

    def test_a_failure_while_moving_never_loses_the_selection(self):
        fake = FakeLiteLLM(
            candidates_answer(candidate(6)), rubric(rubric_item(1, (1, 2, 2, 2, 2), opening=opening(said(5)))),
        )

        with patch("apps.videos.services.ai.selection_v2.apply_hooks", side_effect=RuntimeError("boom")):
            with self.assertLogs(LOGGER, level="WARNING") as logs:
                result = run_hook(fake, max_clips=1)

        self.assertEqual(result.data.clips[0].start, sentence_start(6))
        self.assertEqual(result.clip_rubrics[0]["criteria"]["hook"]["score"], 1)
        self.assertIn("selection_v2.hook_failed error=RuntimeError", "\n".join(logs.output))
        self.assertNotIn("boom", "\n".join(logs.output))

    def test_the_provider_can_be_told_whatever_the_setting_says(self):
        from apps.videos.services.ai.selection_v2 import TwoPassSelectionProvider
        from apps.videos.tests.services.selection_v2_fixture import selection_settings

        def select(hook, **settings):
            fake = FakeLiteLLM(
                candidates_answer(candidate(6)), rubric(rubric_item(1, (1, 2, 2, 2, 2), opening=opening(said(5)))),
            )
            with patch.dict("sys.modules", {"litellm": fake}), selection_settings(**settings):
                result = TwoPassSelectionProvider(hook=hook).select_clips(
                    transcript="t", video_duration=VIDEO, target_count=1, segments=WORDS,
                )
            return result.data.clips[0].start

        self.assertEqual(select(True), sentence_start(5))
        self.assertEqual(select(None), sentence_start(6))
        self.assertEqual(select(False, AI_SELECTION_HOOK_ENABLED=True), sentence_start(6))
        self.assertEqual(select(None, AI_SELECTION_HOOK_ENABLED=True), sentence_start(5))


class GoldenFileTests(SimpleTestCase):
    def test_the_golden_of_the_hook_off_was_taken_with_two_calls(self):
        path = Path(__file__).parent / "golden" / "selection_v2_hook_off.json"
        golden = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(golden, GOLDEN_HOOK_OFF)
        self.assertEqual((len(golden["calls"]), golden["attempts"]), (2, 2))
        self.assertEqual(golden["stats"]["calls"], 2)
