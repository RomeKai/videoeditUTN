"""
Clip candidate sanitation shared by the V2 selection provider and the legacy
selector (kill switch), so both paths persist clips under the same rules.

The prompt asks the LLM for non-overlapping clips inside the video, but nothing
forces it to comply. Each candidate is validated on its own: one malformed clip
no longer discards an answer that was already paid for, and the clips that do
survive are guaranteed to be renderable:

1. Valid ``ViralClip`` (numbers, title, reasoning, score 0-100, end > start).
2. Inside the video: dropped when it starts at/after the end, clamped when it
   ends after it, dropped when what remains is shorter than ``MIN_CLIP_SECONDS``.
3. Non-overlapping: on conflict the higher ``virality_score`` wins.
4. At most ``target_count`` clips (highest scores first).

Anchored mode (AICORE-16, #68): when word-level timestamps are given, every
clip is also anchored to the audio. Without them (segment-level or no
transcript) only the rules above apply, as before.

5. Word snapping: the start moves to the nearest word start and the end to the
   nearest word end within ``snap_tolerance_seconds``. A boundary that falls
   inside a word always moves to that word's edge: no word is ever cut.
6. Target duration ``[min_seconds, max_seconds]`` (15-60 s by default) using
   natural boundaries: the end of a word followed by a pause of at least
   ``pause_seconds``, a sentence end (``.``, ``?``, ``!``, ``…``) or the last word.
   - Too long: the end moves back to the last natural boundary within the max.
   - Too short: the end moves forward to the next natural boundary that reaches
     the min, or else the start moves back to the closest natural start, as
     long as the result does not overlap a higher-scored clip.
   - Otherwise the clip is dropped and counted (``duration_unmet``).

Refined boundaries (selection v2, ``ClipRules.refine_boundaries``, off unless
``AI_SELECTION_V2_ENABLED``): after the rules above, each anchored clip is
also made to open on a hook and close on a complete thought.

7. Start: a clip that opens in the middle of a sentence moves to the nearest
   sentence start within ``sentence_snap_seconds``. Then the filler words it
   opens with ("bueno", "eh", "entonces", "como les decía"...) are trimmed,
   as long as the start moves at most ``snap_tolerance_seconds`` and the
   filler is set off from what follows by punctuation or a pause. "Bueno,
   hoy..." loses "Bueno,"; "Bueno es el que ayuda" loses nothing.
8. End: a clip that ends in the middle of a sentence moves to a natural
   boundary: a sentence end (punctuation) within ``sentence_snap_seconds``
   first, then a pause within it. With neither that near, the end stays
   where it was (counted as ``open_end``): it never jumps further, which
   would change the clip's length and its price.

Every boundary of 7 and 8 is the edge of a word, the duration stays inside
the range and a clip never grows onto a higher-scored one. A clip the steps
cannot improve inside those limits is left as rule 6 left it.

Hook of the rubric (selection v2 with ``AI_SELECTION_HOOK_ENABLED``,
``reopen_clip``): a clip already validated can be made to open at another
word, the one the rubric's model quoted as its best opening.

9. The start moves to the start of the sentence that word is in (the word
   itself, or the nearest sentence start BEFORE it within
   ``sentence_snap_seconds``), without the fillers it opens with. The end
   never moves back: a clip left too long is not moved, and one left too
   short takes the next natural boundary that reaches the minimum inside the
   maximum and at most ``sentence_snap_seconds`` after its end, or is not
   moved. It never overlaps another clip nor leaves the video. And it stays
   the clip that was scored: at least ``REOPEN_MIN_KEPT_SHARE`` (half) of
   the original stretch must still be inside it, or it is not moved.

Survivors keep the order the model returned them in. Only counts are logged,
never titles, reasoning or any other model output (log privacy, PR #56).
"""

import logging
import math
import unicodedata
from dataclasses import dataclass, replace
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from pydantic import ValidationError

from apps.videos.services.ai.contracts import ViralClip

logger = logging.getLogger(__name__)

# Shorter clips are degenerate (e.g. a 0.2 s tail left after clamping).
MIN_CLIP_SECONDS = 1.0

_SENTENCE_END = (".", "!", "?", "…")
# What sets a filler off from what follows it ("Bueno, hoy..."), besides a pause.
_SET_OFF = (",", ";", ":", *_SENTENCE_END)
# Below this share of whitespace-free items the transcript is segment-level.
_WORD_LEVEL_SHARE = 0.9
# Rule 9: how much of the clip as it was must still be in the clip once its
# start moves forward. Under it the rubric would describe another clip.
REOPEN_MIN_KEPT_SHARE = 0.5
_EPSILON = 1e-6


@dataclass(frozen=True)
class ClipRules:
    """Boundary rules of anchored mode (settings ``AI_CLIP_*``)."""

    min_seconds: float = 15.0
    max_seconds: float = 60.0
    snap_tolerance_seconds: float = 1.0
    pause_seconds: float = 0.5
    # Selection v2 only (rules 7 and 8 of the module docstring).
    refine_boundaries: bool = False
    sentence_snap_seconds: float = 3.0

    def __post_init__(self):
        values = (
            self.min_seconds, self.max_seconds, self.snap_tolerance_seconds, self.pause_seconds,
            self.sentence_snap_seconds,
        )
        if not all(isinstance(v, (int, float)) and math.isfinite(v) and v >= 0 for v in values):
            raise ValueError("Clip rules must be finite, non-negative numbers.")
        if self.min_seconds <= 0 or self.max_seconds < self.min_seconds:
            raise ValueError("Clip rules need 0 < min_seconds <= max_seconds.")

    @classmethod
    def from_settings(cls) -> "ClipRules":
        from django.conf import settings

        return cls(
            min_seconds=float(getattr(settings, "AI_CLIP_MIN_SECONDS", cls.min_seconds)),
            max_seconds=float(getattr(settings, "AI_CLIP_MAX_SECONDS", cls.max_seconds)),
            snap_tolerance_seconds=float(
                getattr(settings, "AI_CLIP_SNAP_TOLERANCE_SECONDS", cls.snap_tolerance_seconds)
            ),
            pause_seconds=float(getattr(settings, "AI_CLIP_PAUSE_SECONDS", cls.pause_seconds)),
            sentence_snap_seconds=float(
                getattr(settings, "AI_CLIP_SENTENCE_SNAP_SECONDS", cls.sentence_snap_seconds)
            ),
        )

    def refined(self) -> "ClipRules":
        """The same rules with the hook and complete-thought steps on (selection v2)."""
        return replace(self, refine_boundaries=True)


@dataclass(frozen=True)
class _Word:
    start: float
    end: float
    natural_start: bool  # a natural boundary right before the word
    natural_end: bool  # a natural boundary right after the word
    token: str = ""  # the word in lower case, without accents or punctuation
    sentence_end: bool = False  # the word closes a sentence (punctuation)
    set_off: bool = False  # punctuation or a pause separates it from the next word


def word_timeline(
    items: Optional[Sequence[Any]], pause_seconds: float, video_duration: Optional[float] = None
) -> Optional[List[_Word]]:
    """
    Word timeline with natural boundaries, or None when ``items`` are not
    word-level (segments, plain text or nothing): anchored mode needs words.
    """
    parsed = []
    for item in items or []:
        if not isinstance(item, Mapping):
            continue
        try:
            start, end = float(item.get("start")), float(item.get("end"))
        except (TypeError, ValueError):
            continue
        text = str(item.get("text") or "").strip()
        if not text or not (math.isfinite(start) and math.isfinite(end)) or start < 0 or end <= start:
            continue
        if video_duration and start >= video_duration:
            continue
        parsed.append((start, end, text))
    if not parsed:
        return None
    single = sum(1 for _, _, text in parsed if not any(ch.isspace() for ch in text))
    if single < _WORD_LEVEL_SHARE * len(parsed):
        return None

    parsed.sort(key=lambda p: p[0])
    natural_end = []
    for i, (_, end, text) in enumerate(parsed):
        last = i == len(parsed) - 1
        natural_end.append(
            last or text.endswith(_SENTENCE_END) or parsed[i + 1][0] - end >= pause_seconds
        )
    return [
        _Word(
            start, end, i == 0 or natural_end[i - 1], natural_end[i],
            token=_token(text), sentence_end=text.endswith(_SENTENCE_END),
            set_off=natural_end[i] or text.endswith(_SET_OFF),
        )
        for i, (start, end, text) in enumerate(parsed)
    ]


def _token(text: str) -> str:
    """A word as it is compared with the fillers: lower case, no accents, letters and digits only."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in decomposed if ch.isalnum())


# What a speaker says before saying something: a clip that opens with one of
# these has no hook. Whole words (tokens), longest first when matched. Words
# that are also content ("este", "nada", "y") are not here. And every one of
# these is also content in some sentence ("Como decía mi abuela...", "A ver si
# entendemos", "Entonces fue cuando...", "Bueno es el que ayuda"), so one is
# trimmed only when it is SET OFF from what follows: its last word carries
# punctuation or a pause comes after it (``_Word.set_off``).
_FILLERS = tuple(sorted(
    (
        ("bueno",), ("eh",), ("ehh",), ("em",), ("ehm",), ("mm",), ("mmm",), ("um",), ("uh",), ("uhm",),
        ("entonces",), ("pues",), ("digamos",),
        ("o", "sea"), ("a", "ver"), ("y", "bueno"), ("pero", "bueno"), ("bueno", "entonces"),
        ("como", "decia"), ("como", "les", "decia"), ("como", "te", "decia"), ("como", "les", "digo"),
        ("como", "venia", "diciendo"), ("como", "les", "venia", "diciendo"),
    ),
    key=len, reverse=True,
))


def _filler_lengths(words: List[_Word], index: int) -> List[int]:
    """How many words each filler set off at ``index`` has, longest first."""
    return [
        len(filler) for filler in _FILLERS
        if index + len(filler) <= len(words)
        and all(words[index + i].token == part for i, part in enumerate(filler))
        and words[index + len(filler) - 1].set_off
    ]


def _after_fillers(words: List[_Word], index: int, last: int, tolerance: float) -> int:
    """
    The index of the first word after the fillers a clip opens with, moving
    the start at most ``tolerance`` seconds and never past ``last``. A filler
    of several words goes whole or stays.
    """
    origin = words[index].start
    while True:
        following = next(
            (
                index + length for length in _filler_lengths(words, index)
                if index + length <= last and words[index + length].start - origin <= tolerance + _EPSILON
            ),
            None,
        )
        if following is None:
            return index
        index = following


def _refine_boundaries(
    clip: ViralClip,
    words: List[_Word],
    rules: ClipRules,
    min_length: float,
    others: Sequence[ViralClip],
    video_end: Optional[float],
) -> Tuple[ViralClip, Dict[str, bool]]:
    """
    Rules 7 and 8: the clip opening on a hook and closing on a complete
    thought, and what was done to it. The clip comes back unchanged when no
    variant stays inside the duration range without touching ``others``.
    """
    done = {"filler_trimmed": False, "sentence_snapped": False, "open_end": False}
    inside = [
        i for i, word in enumerate(words)
        if word.start >= clip.start - _EPSILON and word.end <= clip.end + _EPSILON
    ]
    if not inside:
        return clip, done
    first, last = inside[0], inside[-1]

    def allowed(start: float, end: float) -> bool:
        if not (min_length - _EPSILON <= end - start <= rules.max_seconds + _EPSILON):
            return False
        if video_end is not None and end > video_end + _EPSILON:
            return False
        candidate = clip.model_copy(update={"start": start, "end": end})
        return not any(_overlaps(candidate, other) for other in others)

    # Start variants, best first: sentence start + fillers trimmed, sentence
    # start only, fillers trimmed only, as it was.
    sentence = first
    if not words[first].natural_start:
        near = [
            i for i, word in enumerate(words)
            if word.natural_start and i <= last
            and abs(word.start - words[first].start) <= rules.sentence_snap_seconds + _EPSILON
        ]
        if near:
            # Nearest; on a tie the later one (a shorter, tighter opening).
            sentence = min(near, key=lambda i: (abs(words[i].start - words[first].start), -i))
    variants: List[Tuple[int, bool, bool]] = []  # (first word, moved to a sentence start, fillers trimmed)
    for base in (sentence, first):
        trimmed = _after_fillers(words, base, last, rules.snap_tolerance_seconds)
        for index, was_trimmed in ((trimmed, trimmed != base), (base, False)):
            if index not in [variant[0] for variant in variants]:
                variants.append((index, base != first, was_trimmed))

    for index, moved, was_trimmed in variants:
        start = words[index].start
        end, open_end = _complete_end(words, index, last, start, rules, allowed)
        if end is None:
            continue
        done["sentence_snapped"] = moved or abs(end - words[last].end) > _EPSILON
        done["filler_trimmed"] = was_trimmed
        done["open_end"] = open_end
        return clip.model_copy(update={"start": start, "end": end}), done
    return clip, done


def _complete_end(words, first, last, start, rules, allowed) -> Tuple[Optional[float], bool]:
    """
    Rule 8 for a clip that starts at ``start``: the end to use and whether it
    stays open (mid-sentence), or ``(None, False)`` when no end is allowed.
    """
    current = words[last]
    if current.natural_end and allowed(start, current.end):
        return current.end, False
    near = [
        word for word in words[first:]
        if word.natural_end and allowed(start, word.end)
        and abs(word.end - current.end) <= rules.sentence_snap_seconds + _EPSILON
    ]
    if near:
        # Sentence ends before pauses, then the nearest; later on a tie.
        return min(near, key=lambda w: (not w.sentence_end, abs(w.end - current.end), -w.end)).end, False
    if allowed(start, current.end):
        # No boundary that near: the end never jumps further (it would change
        # the clip's length, and price, and could swallow another clip).
        return current.end, True
    return None, False


def anchored_min_seconds(words: List[_Word], rules: ClipRules, video_duration: Optional[float]) -> float:
    """The shortest anchored clip: ``min_seconds``, or the whole video when it is shorter than that."""
    span = words[-1].end - words[0].start
    if video_duration is not None and video_duration > 0:
        span = min(span, float(video_duration))
    return min(rules.min_seconds, span)


def reopen_clip(
    clip: ViralClip,
    words: List[_Word],
    index: int,
    rules: ClipRules,
    min_length: float,
    others: Sequence[ViralClip] = (),
    video_end: Optional[float] = None,
) -> Tuple[ViralClip, str]:
    """
    Rule 9: ``clip`` opening at the sentence of ``words[index]``, and what
    happened. The clip comes back changed only with ``"moved"``:

    - ``"moved"``: it now starts there (and ends later, if it was left short).
    - ``"same"``: that is where it already started.
    - ``"boundary"``: no sentence start at that word or right before it.
    - ``"coverage"``: less than ``REOPEN_MIN_KEPT_SHARE`` of the clip as it
      was would be left in it.
    - ``"duration"``: it would be longer than the maximum, or shorter than the
      minimum with no natural boundary to end on inside the maximum, the video
      and ``sentence_snap_seconds`` after its end.
    - ``"overlap"``: it would overlap one of ``others``.
    """
    inside = [
        i for i, word in enumerate(words)
        if word.start >= clip.start - _EPSILON and word.end <= clip.end + _EPSILON
    ]
    if not inside or not 0 <= index < len(words):
        return clip, "boundary"
    last = inside[-1]
    sentence = index
    if not words[index].natural_start:
        before = [
            i for i in range(index)
            if words[i].natural_start
            and words[index].start - words[i].start <= rules.sentence_snap_seconds + _EPSILON
        ]
        if not before:
            return clip, "boundary"
        sentence = before[-1]
    if sentence >= last:
        return clip, "boundary"
    start = words[_after_fillers(words, sentence, last, rules.snap_tolerance_seconds)].start
    if abs(start - clip.start) <= _EPSILON:
        return clip, "same"

    end = clip.end
    if end - max(start, clip.start) < REOPEN_MIN_KEPT_SHARE * (clip.end - clip.start) - _EPSILON:
        return clip, "coverage"
    if end - start > rules.max_seconds + _EPSILON:
        return clip, "duration"  # the end never moves back
    if end - start < min_length - _EPSILON:
        forward = [
            word.end for word in words
            if word.natural_end and word.end > end
            and word.end - end <= rules.sentence_snap_seconds + _EPSILON
            and word.end >= start + min_length - _EPSILON
            and word.end - start <= rules.max_seconds + _EPSILON
        ]
        if not forward:
            return clip, "duration"
        end = min(forward)
    if video_end is not None and end > video_end + _EPSILON:
        return clip, "duration"
    moved = clip.model_copy(update={"start": start, "end": end})
    if any(_overlaps(moved, other) for other in others):
        return clip, "overlap"
    return moved, "moved"


def _snap_start(value: float, words: List[_Word], tolerance: float) -> float:
    nearest = min(words, key=lambda w: abs(w.start - value))
    if abs(nearest.start - value) <= tolerance:
        return nearest.start
    for word in words:  # inside a word: never cut it
        if word.start < value < word.end:
            return word.start
    return value


def _snap_end(value: float, words: List[_Word], tolerance: float) -> float:
    nearest = min(words, key=lambda w: abs(w.end - value))
    if abs(nearest.end - value) <= tolerance:
        return nearest.end
    for word in words:
        if word.start < value < word.end:
            return word.end
    return value


def _fit_duration(
    clip: ViralClip,
    words: List[_Word],
    rules: ClipRules,
    min_length: float,
    accepted: Sequence[ViralClip],
) -> Tuple[Optional[ViralClip], str]:
    """The clip inside ``[min_length, max_seconds]`` at natural boundaries, and how."""
    length = clip.end - clip.start
    if min_length - _EPSILON <= length <= rules.max_seconds + _EPSILON:
        return clip, "ok"

    if length > rules.max_seconds:
        ends = [
            w.end for w in words
            if w.natural_end and clip.start + min_length - _EPSILON <= w.end
            and w.end <= clip.start + rules.max_seconds + _EPSILON
        ]
        if not ends:
            return None, "unmet"
        return clip.model_copy(update={"end": max(ends)}), "trimmed"

    def fits(candidate: ViralClip) -> bool:
        return not any(_overlaps(candidate, other) for other in accepted)

    forward = [
        w.end for w in words
        if w.natural_end and w.end >= clip.start + min_length - _EPSILON
        and w.end - clip.start <= rules.max_seconds + _EPSILON
    ]
    if forward:
        candidate = clip.model_copy(update={"end": min(forward)})
        if fits(candidate):
            return candidate, "extended"
    backward = [
        w.start for w in words
        if w.natural_start and w.start <= clip.end - min_length + _EPSILON
        and clip.end - w.start <= rules.max_seconds + _EPSILON
    ]
    if backward:
        candidate = clip.model_copy(update={"start": max(backward)})
        if fits(candidate):
            return candidate, "extended"
    return None, "unmet"


@dataclass
class ClipSanitationReport:
    """How many candidates were dropped or adjusted, and why (counts only)."""

    received: int = 0
    invalid: int = 0
    out_of_range: int = 0
    too_short: int = 0
    overlapping: int = 0
    excess: int = 0
    clamped: int = 0
    kept: int = 0
    # Anchored mode only (word-level timestamps).
    anchored: bool = False
    snapped: int = 0
    extended: int = 0
    trimmed: int = 0
    duration_unmet: int = 0
    # Refined boundaries only (selection v2).
    refined: bool = False
    filler_trimmed: int = 0
    sentence_snapped: int = 0
    open_end: int = 0

    @property
    def dropped(self) -> int:
        return self.received - self.kept


def _overlaps(a: ViralClip, b: ViralClip) -> bool:
    # Touching clips (a.end == b.start) do not overlap.
    return a.start < b.end and b.start < a.end


def _to_clip(candidate: Any) -> Optional[ViralClip]:
    if isinstance(candidate, ViralClip):
        clip = candidate
    elif isinstance(candidate, Mapping):
        try:
            clip = ViralClip.model_validate(dict(candidate))
        except (ValidationError, TypeError, ValueError):
            return None
    else:
        return None
    # json.loads accepts NaN/Infinity. An infinite end is still clamped to the
    # video duration below; a NaN or infinite start can never be rendered.
    if not math.isfinite(clip.start) or math.isnan(clip.end):
        return None
    return clip


def sanitize_clips(
    candidates: Iterable[Any],
    video_duration: Optional[float],
    target_count: Optional[int] = None,
    words: Optional[Sequence[Any]] = None,
    rules: Optional[ClipRules] = None,
    taken: Sequence[ViralClip] = (),
) -> Tuple[List[ViralClip], ClipSanitationReport]:
    """
    Returns the renderable clips among ``candidates`` (dicts or ViralClip) and a
    report of what was discarded. ``video_duration`` None skips the range checks
    (legacy callers that could not resolve it); a non-positive ``target_count``
    means no cap. ``words`` (the transcript items with ``start``/``end``/``text``)
    turns on anchored mode when they are word-level; ``rules`` defaults to the
    ``AI_CLIP_*`` settings. ``taken`` are clips already chosen (selection v2's
    top-up): a candidate that overlaps one is dropped, and none grows onto one.
    """
    taken = list(taken or ())
    report = ClipSanitationReport()
    in_range: List[Tuple[int, ViralClip]] = []

    timeline = None
    if words:
        rules = rules or ClipRules.from_settings()
        timeline = word_timeline(words, rules.pause_seconds, video_duration)
    report.anchored = timeline is not None
    if timeline:
        # A video shorter than the minimum can still give one whole clip.
        anchored_min = anchored_min_seconds(timeline, rules, video_duration)

    for index, candidate in enumerate(candidates):
        report.received += 1
        clip = _to_clip(candidate)
        if clip is None:
            report.invalid += 1
            continue

        if video_duration is not None and video_duration > 0:
            if clip.start >= video_duration:
                report.out_of_range += 1
                continue
            if clip.end > video_duration:
                clip = clip.model_copy(update={"end": float(video_duration)})
                report.clamped += 1
            min_length = min(MIN_CLIP_SECONDS, float(video_duration))
        elif math.isinf(clip.end):
            report.invalid += 1
            continue
        else:
            min_length = MIN_CLIP_SECONDS

        if timeline:
            start = _snap_start(clip.start, timeline, rules.snap_tolerance_seconds)
            end = _snap_end(clip.end, timeline, rules.snap_tolerance_seconds)
            if video_duration is not None and video_duration > 0:
                end = min(end, float(video_duration))
            if (start, end) != (clip.start, clip.end):
                report.snapped += 1
            if end <= start:
                # Snapped onto a single point: let the duration rule extend it.
                end = start
            clip = clip.model_copy(update={"start": start, "end": end})
        elif clip.end - clip.start < min_length:
            report.too_short += 1
            continue

        in_range.append((index, clip))

    cap = target_count if isinstance(target_count, int) and target_count > 0 else None
    # Highest score first; ties keep the model's order (sorted is stable).
    ranked = sorted(in_range, key=lambda item: -item[1].virality_score)
    accepted: List[Tuple[int, ViralClip]] = []
    for index, clip in ranked:
        if any(_overlaps(clip, other) for _, other in accepted) or any(
            _overlaps(clip, other) for other in taken
        ):
            report.overlapping += 1
            continue
        if cap is not None and len(accepted) >= cap:
            report.excess += 1
            continue
        if timeline:
            # Higher scores are fitted first, so they keep priority on the timeline.
            others = [other for _, other in accepted] + taken
            fitted, outcome = _fit_duration(clip, timeline, rules, anchored_min, others)
            if fitted is None:
                report.duration_unmet += 1
                continue
            if outcome == "extended":
                report.extended += 1
            elif outcome == "trimmed":
                report.trimmed += 1
            clip = fitted
            if rules.refine_boundaries:
                video_end = float(video_duration) if video_duration and video_duration > 0 else None
                clip, done = _refine_boundaries(clip, timeline, rules, anchored_min, others, video_end)
                report.refined = True
                report.filler_trimmed += done["filler_trimmed"]
                report.sentence_snapped += done["sentence_snapped"]
                report.open_end += done["open_end"]
        accepted.append((index, clip))

    accepted.sort(key=lambda item: item[0])
    clips = [clip for _, clip in accepted]
    report.kept = len(clips)

    adjusted = report.clamped + report.snapped + report.extended + report.trimmed
    if report.dropped or adjusted:
        logger.info(
            "selection.clips_sanitized received=%d kept=%d invalid=%d out_of_range=%d "
            "too_short=%d overlapping=%d excess=%d clamped=%d anchored=%s snapped=%d "
            "extended=%d trimmed=%d duration_unmet=%d",
            report.received,
            report.kept,
            report.invalid,
            report.out_of_range,
            report.too_short,
            report.overlapping,
            report.excess,
            report.clamped,
            report.anchored,
            report.snapped,
            report.extended,
            report.trimmed,
            report.duration_unmet,
        )
    if report.refined:
        logger.info(
            "selection.clips_refined kept=%d filler_trimmed=%d sentence_snapped=%d open_end=%d",
            report.kept, report.filler_trimmed, report.sentence_snapped, report.open_end,
        )
    return clips, report
