"""
Selection v2, better cuts (``ClipRules.refine_boundaries``): a clip opens on
a hook (no filler, no middle of a sentence) and closes on a complete thought,
always on the edge of a word and inside the duration range.

The synthetic transcript (``selection_v2_fixture``): sentences of 10 words,
5.7 s each. Sentence 3 opens with "Bueno, entonces", sentence 7 with "Eh,"
and sentence 11 with "Como les decía,".
"""

from django.test import SimpleTestCase

from apps.videos.services.ai.clip_validation import ClipRules, sanitize_clips
from apps.videos.tests.services.selection_v2_fixture import (
    FILLER_OPENINGS,
    clip,
    sentence_end,
    sentence_start,
    synthetic_words,
)

WORDS = synthetic_words(fillers=FILLER_OPENINGS)
VIDEO = 342.0
BEFORE = ClipRules(min_seconds=15, max_seconds=60, snap_tolerance_seconds=1.0, pause_seconds=0.5)
REFINED = BEFORE.refined()
WORD_STARTS = {w["start"] for w in WORDS}
WORD_ENDS = {w["end"] for w in WORDS}
SENTENCE_STARTS = {sentence_start(n) for n in range(60)}
SENTENCE_ENDS = {sentence_end(n) for n in range(60)}


def word(sentence, index):
    return WORDS[sentence * 10 + index]


def refined(candidates, rules=REFINED, **kwargs):
    return sanitize_clips(candidates, VIDEO, words=WORDS, rules=rules, **kwargs)


class FillerTrimTests(SimpleTestCase):
    def test_a_clip_does_not_open_with_filler(self):
        # "Bueno, entonces palabra3x2 ...": the clip starts at the third word.
        clips, report = refined([clip(sentence_start(3), sentence_end(6))])

        self.assertEqual(clips[0].start, word(3, 2)["start"])
        self.assertEqual(clips[0].end, sentence_end(6))
        self.assertEqual(report.filler_trimmed, 1)

    def test_a_filler_of_several_words_goes_whole_or_stays(self):
        # "Como les decía," is 3 words, 1.5 s: more than the 1 s a start may move.
        clips, report = refined([clip(sentence_start(11), sentence_end(14))])
        self.assertEqual(clips[0].start, sentence_start(11))
        self.assertEqual(report.filler_trimmed, 0)

        # With 2 s of tolerance it is trimmed whole: never "decía, palabra...".
        wide = ClipRules(min_seconds=15, max_seconds=60, snap_tolerance_seconds=2.0, pause_seconds=0.5).refined()
        clips, report = refined([clip(sentence_start(11), sentence_end(14))], rules=wide)
        self.assertEqual(clips[0].start, word(11, 3)["start"])
        self.assertEqual(report.filler_trimmed, 1)

    def test_the_start_moves_at_most_the_snap_tolerance(self):
        tight = ClipRules(min_seconds=15, max_seconds=60, snap_tolerance_seconds=0.6, pause_seconds=0.5).refined()
        # "Bueno," (0.5 s to the next word) goes; "entonces" would make it 1.0 s.
        clips, _ = refined([clip(sentence_start(3), sentence_end(6))], rules=tight)
        self.assertEqual(clips[0].start, word(3, 1)["start"])

    def test_a_word_that_only_looks_like_a_filler_inside_a_sentence_stays(self):
        # Sentence 0 has no filler: nothing to trim.
        clips, report = refined([clip(sentence_start(0), sentence_end(3))])
        self.assertEqual((clips[0].start, clips[0].end), (sentence_start(0), sentence_end(3)))
        self.assertEqual((report.filler_trimmed, report.sentence_snapped), (0, 0))

    def test_trimming_never_leaves_the_clip_under_the_minimum(self):
        # 3 sentences from the filler: 16.5 s. Trimmed it is 16.0 s: fine.
        clips, _ = refined([clip(sentence_start(7), sentence_end(9))])
        self.assertEqual(clips[0].start, word(7, 1)["start"])
        self.assertGreaterEqual(clips[0].end - clips[0].start, 15.0)
        # With a minimum of 16.2 s the trimmed clip would be short, and the
        # next sentence end is further than the margin: the filler stays
        # rather than moving the end that far.
        rules = ClipRules(min_seconds=16.2, max_seconds=60, snap_tolerance_seconds=1.0, pause_seconds=0.5).refined()
        clips, report = refined([clip(sentence_start(7), sentence_end(9))], rules=rules)
        self.assertEqual((clips[0].start, clips[0].end), (sentence_start(7), sentence_end(9)))
        self.assertEqual(report.filler_trimmed, 0)


def spoken(text, start=100.0, pause_after=None):
    """Words of ``text`` 0.5 s apart; ``pause_after`` = index of a word followed by 0.6 s of silence."""
    words, t = [], start
    for index, piece in enumerate(text.split()):
        words.append({"start": round(t, 3), "end": round(t + 0.4, 3), "text": piece})
        t += 0.5 + (0.5 if index == pause_after else 0.0)
    return words


class FillerIsContentTests(SimpleTestCase):
    """A filler word that is part of the sentence is never trimmed (review of #236)."""

    TAIL = " ".join(f"relleno{i}" for i in range(60)) + " final."

    def opening(self, text, pause_after=None):
        words = synthetic_words(sentences=10) + spoken(f"{text} {self.TAIL}", pause_after=pause_after)
        first = len(synthetic_words(sentences=10))
        clips, report = sanitize_clips(
            [clip(words[first]["start"], words[-1]["end"])], words[-1]["end"] + 1, words=words, rules=REFINED,
        )
        return words[first:], clips[0], report

    def test_content_that_starts_like_a_filler_keeps_its_first_words(self):
        for text in (
            "Como decía mi abuela, el que madruga",
            "A ver si entendemos esto",
            "Entonces fue cuando llegamos",
            "Bueno es el que ayuda",
            "O sea que perdimos todo",
            "Pues nada cambió desde entonces",
            "Eh fue un grito de guerra",
            "Digamos que no salió bien",
        ):
            with self.subTest(text=text):
                words, kept, report = self.opening(text)
                self.assertEqual(kept.start, words[0]["start"])
                self.assertEqual(report.filler_trimmed, 0)

    def test_the_same_words_set_off_by_punctuation_are_trimmed(self):
        cases = {
            "Bueno, es el que ayuda": 1,
            "Entonces, fue cuando llegamos": 1,
            "A ver, si entendemos esto": 2,
            "O sea, perdimos todo": 2,
            "Pues… nada cambió": 1,
            "Eh. Fue un grito": 1,
        }
        for text, filler_words in cases.items():
            with self.subTest(text=text):
                words, kept, report = self.opening(text)
                self.assertEqual(kept.start, words[filler_words]["start"])
                self.assertEqual(report.filler_trimmed, 1)

    def test_a_pause_sets_a_filler_off_too(self):
        # "Bueno" [0.6 s of silence] "es el que ayuda": said as a filler.
        words, kept, report = self.opening("Bueno es el que ayuda", pause_after=0)
        self.assertEqual(kept.start, words[1]["start"])
        # The pause after the second word says nothing about the first.
        words, kept, report = self.opening("Bueno es el que ayuda", pause_after=1)
        self.assertEqual(kept.start, words[0]["start"])

    def test_only_the_set_off_part_of_a_run_of_fillers_goes(self):
        # "Bueno," is set off; "entonces fue..." is the sentence.
        words, kept, _ = self.opening("Bueno, entonces fue cuando llegamos")
        self.assertEqual(kept.start, words[1]["start"])


class SentenceSnapTests(SimpleTestCase):
    def test_a_clip_that_opens_mid_sentence_moves_to_a_sentence_start(self):
        # The third word of sentence 20: 1.0 s after its start.
        clips, report = refined([clip(word(20, 2)["start"], sentence_end(24))])
        self.assertEqual(clips[0].start, sentence_start(20))
        self.assertEqual(report.sentence_snapped, 1)

        # The eighth word: the next sentence starts 2.3 s later, nearer than this one's start.
        clips, _ = refined([clip(word(20, 7)["start"], sentence_end(24))])
        self.assertEqual(clips[0].start, sentence_start(21))

    def test_a_clip_that_ends_mid_sentence_moves_to_a_sentence_end(self):
        # Ends on the 8th word of sentence 24: its sentence ends 1.0 s later.
        clips, report = refined([clip(sentence_start(20), word(24, 7)["end"])])
        self.assertEqual(clips[0].end, sentence_end(24))
        self.assertEqual(report.sentence_snapped, 1)

        # Ends on the 2nd word: the sentence before ended 1.7 s earlier, the nearest.
        clips, _ = refined([clip(sentence_start(20), word(24, 1)["end"])])
        self.assertEqual(clips[0].end, sentence_end(23))

    def test_far_from_any_boundary_the_end_stays_and_is_counted(self):
        # Four normal sentences and then 100 words without a pause. The clip
        # ends in the middle of them: the last sentence end is 21 s back and
        # there is none ahead. The end never jumps that far (it would halve
        # the clip): it stays on its word and is counted.
        words = synthetic_words(sentences=4)
        t = words[-1]["end"] + 0.8
        for i in range(100):
            words.append({"start": round(t, 3), "end": round(t + 0.4, 3), "text": f"larga{i}"})
            t += 0.5
        clips, report = sanitize_clips(
            [clip(0.0, words[80]["end"])], 80.0, words=words, rules=REFINED,
        )
        self.assertEqual((clips[0].start, clips[0].end), (0.0, words[80]["end"]))
        self.assertEqual(report.open_end, 1)

    def test_the_end_never_moves_further_than_the_sentence_margin(self):
        # Sentences of 30 words (15.7 s): a clip that ends 6 s into one has
        # its sentence end 9 s ahead and the previous one 6.8 s back. Before,
        # the end jumped to one of them (a 20 s clip became 29 s, more render
        # to pay); now it stays, whatever the margin leaves out.
        words, t = [], 0.0
        for s in range(6):
            for w in range(30):
                words.append({"start": round(t, 3), "end": round(t + 0.4, 3), "text": f"p{s}x{w}" + ("." if w == 29 else "")})
                t += 0.5 + (0.8 if w == 29 else 0.0)
        start, end = words[0]["start"], words[41]["end"]
        clips, report = sanitize_clips([clip(start, end)], 95.0, words=words, rules=REFINED)
        self.assertEqual((clips[0].start, clips[0].end), (start, end))
        self.assertEqual(report.open_end, 1)
        # Inside the margin (2 words from the sentence end) it does move.
        clips, report = sanitize_clips([clip(start, words[57]["end"])], 95.0, words=words, rules=REFINED)
        self.assertEqual(clips[0].end, words[59]["end"])
        self.assertEqual(report.open_end, 0)

    def test_a_clip_never_swallows_the_next_one_to_close_its_sentence(self):
        # Two candidates in a stretch without boundaries, 6 s apart: the
        # first one's end stays, so the second one is still there.
        words = [{"start": round(i * 0.5, 3), "end": round(i * 0.5 + 0.4, 3), "text": f"w{i}"} for i in range(400)]
        words[-1]["text"] = "fin."
        clips, report = sanitize_clips(
            [clip(words[0]["start"], words[39]["end"], 90), clip(words[52]["start"], words[99]["end"], 80)],
            200.0, words=words, rules=REFINED,
        )
        self.assertEqual(len(clips), 2)
        self.assertEqual(clips[0].end, words[39]["end"])
        self.assertEqual(report.overlapping, 0)

    def test_without_any_boundary_the_clip_is_kept_and_counted(self):
        # No punctuation and no pauses at all: nothing to snap to.
        words = [{"start": round(i * 0.5, 3), "end": round(i * 0.5 + 0.4, 3), "text": f"w{i}"} for i in range(200)]
        clips, report = sanitize_clips(
            [clip(words[10]["start"], words[70]["end"])], 100.0, words=words, rules=REFINED,
        )
        self.assertEqual((clips[0].start, clips[0].end), (words[10]["start"], words[70]["end"]))
        self.assertEqual(report.open_end, 1)


class InvariantTests(SimpleTestCase):
    CANDIDATES = [
        clip(sentence_start(3) + 0.2, word(6, 4)["end"] + 0.1, 90),
        clip(word(7, 0)["start"], word(10, 2)["end"], 85),
        clip(word(11, 5)["start"] + 0.1, sentence_end(15), 80),
        clip(sentence_start(20), sentence_end(34), 70),   # too long
        clip(word(40, 3)["start"], word(41, 6)["end"], 60),  # too short
        clip(word(50, 9)["start"], sentence_end(54) - 0.2, 50),
    ]

    def test_no_word_is_ever_cut(self):
        clips, _ = refined(self.CANDIDATES)
        self.assertEqual(len(clips), 6)
        for item in clips:
            self.assertIn(item.start, WORD_STARTS)
            self.assertIn(item.end, WORD_ENDS)

    def test_every_clip_ends_a_sentence_and_none_opens_mid_sentence_or_on_filler(self):
        clips, _ = refined(self.CANDIDATES)
        fillers = {w["start"] for s, opening in FILLER_OPENINGS.items() for w in WORDS[s * 10: s * 10 + len(opening)]}
        after_filler = {WORDS[s * 10 + len(opening)]["start"] for s, opening in FILLER_OPENINGS.items()}
        for item in clips:
            self.assertIn(item.end, SENTENCE_ENDS)
            self.assertIn(item.start, SENTENCE_STARTS | after_filler)
            # "Como les decía," does not fit in the tolerance: that clip may keep it.
            if item.start != sentence_start(11):
                self.assertNotIn(item.start, fillers)

    def test_the_duration_stays_in_the_range_and_clips_never_overlap(self):
        for rules in (REFINED, ClipRules(min_seconds=30, max_seconds=60).refined(),
                      ClipRules(min_seconds=15, max_seconds=30).refined()):
            with self.subTest(rules=rules):
                clips, _ = refined(self.CANDIDATES, rules=rules)
                self.assertTrue(clips)
                for item in clips:
                    self.assertGreaterEqual(item.end - item.start, rules.min_seconds - 1e-6)
                    self.assertLessEqual(item.end - item.start, rules.max_seconds + 1e-6)
                ordered = sorted(clips, key=lambda c: c.start)
                for one, other in zip(ordered, ordered[1:]):
                    self.assertLessEqual(one.end, other.start)

    def test_a_clip_never_grows_onto_a_range_already_taken(self):
        from apps.videos.services.ai.contracts import ViralClip

        # Ends on the 7th word of sentence 9, whose end (1.5 s later) is the
        # nearest boundary. Free, the clip closes there.
        candidate = clip(sentence_start(5), word(9, 6)["end"], 50)
        clips, _ = refined([candidate])
        self.assertEqual(clips[0].end, sentence_end(9))

        # With that stretch taken by another clip it cannot close there, and the
        # sentence end before is further than the margin: the end stays.
        taken = [ViralClip(
            start=word(9, 8)["start"], end=sentence_end(13), title="t", virality_score=1, reasoning="r",
        )]
        clips, report = refined([
            clip(sentence_start(12), sentence_end(16), 99),  # overlaps the taken range: dropped
            candidate,
        ], taken=taken)
        self.assertEqual(len(clips), 1)
        self.assertEqual(report.overlapping, 1)
        self.assertEqual(clips[0].end, word(9, 6)["end"])
        self.assertEqual(report.open_end, 1)


class OffTests(SimpleTestCase):
    def test_without_the_refined_rules_the_clips_are_the_ones_of_before(self):
        # What rules 1 to 6 give for these candidates, captured on the code of
        # before selection v2 (origin/dev at 432b4f3).
        clips, report = sanitize_clips(InvariantTests.CANDIDATES, VIDEO, words=WORDS, rules=BEFORE)
        self.assertEqual(
            [(c.start, c.end) for c in clips],
            [(17.1, 36.6), (39.9, 58.4), (65.2, 90.4), (114.0, 170.2), (229.5, 250.0), (289.5, 312.7)],
        )
        self.assertFalse(report.refined)
        self.assertEqual((report.filler_trimmed, report.sentence_snapped, report.open_end), (0, 0, 0))

    def test_the_settings_never_turn_it_on_by_themselves(self):
        self.assertFalse(ClipRules.from_settings().refine_boundaries)
        self.assertFalse(ClipRules().refine_boundaries)
