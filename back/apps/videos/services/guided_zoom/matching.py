"""
Which text on screen the speaker is naming, over time.

Pure functions, without video or OCR: the tests give them words and boxes.

1. ``build_lines`` groups the OCR words of a keyframe into lines (a label of
   a diagram, a bullet, a line of code) and gives each line a *target box*:
   the line with the lines right above and below it in the same block, so a
   two-line label is framed whole.
2. ``score_lines`` scores each line against the words spoken around a moment:
   normalised tokens (lowercase, no accents, plurals as their singular, a
   fuzzy match for OCR misreadings), weighted by how rare the token is on screen and how
   recently it was said, with a bonus for two words in a row.
3. ``pick_targets`` walks the clip and keeps one target at a time with
   hysteresis: a target stays at least ``MIN_DWELL_SECONDS``, another one
   replaces it only when it scores clearly higher, and after
   ``IDLE_SECONDS`` without being named the frame goes back to the default
   (unless another target comes within ``MIN_IDLE_GAP_SECONDS``).
"""

import math
import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Dict, List, NamedTuple, Optional, Sequence, Tuple

from .ocr import OcrWord

# The spoken words that count at a moment t: from LOOK_BEHIND before it to
# LOOK_AHEAD after it (a little ahead, so the frame arrives with the word).
LOOK_BEHIND_SECONDS = 1.5
LOOK_AHEAD_SECONDS = 0.5
STEP_SECONDS = 0.25
MIN_SCORE = 0.8
# A new target replaces the current one only if it scores this many times more.
SWITCH_RATIO = 1.25
MIN_DWELL_SECONDS = 1.5
IDLE_SECONDS = 3.0
# A return to the default framing shorter than this, between two targets, is skipped:
# the frame stays on the first one until the second is named.
MIN_IDLE_GAP_SECONDS = 2.0
BIGRAM_BONUS = 0.5
MIN_TOKEN_CHARS = 3
FUZZY_MIN_CHARS = 5
FUZZY_RATIO = 0.85
# Two target boxes that overlap this much are the same target.
SAME_TARGET_IOU = 0.6

STOPWORDS = frozenset("""
a al algo ante asi aun bien cada como con cual cuando de del desde donde dos el ella ellos en entre
era es esa ese eso esta este esto estos fue ha hace hacia han hasta hay la las le les lo los mas
me mi muy ni no nos o os otra otro para pero por porque que se sea ser si sin sobre son su sus
tambien te tiene todo todos tu un una uno unos va vamos ver y ya yo
about all also an and any are as at be been but by can do for from has have he her here his how
in into is it its just like more not now of on one or our out so some than that the their them
then there these they this to up us was we were what when which who will with you your
""".split())

_SPLIT = re.compile(r"[^0-9a-zñ]+")


class Box(NamedTuple):
    """A box in pixels of the source frame: top-left corner and size."""

    x: float
    y: float
    w: float
    h: float

    @property
    def x2(self) -> float:
        return self.x + self.w

    @property
    def y2(self) -> float:
        return self.y + self.h


def union(a: Box, b: Box) -> Box:
    x, y = min(a.x, b.x), min(a.y, b.y)
    return Box(x, y, max(a.x2, b.x2) - x, max(a.y2, b.y2) - y)


def iou(a: Box, b: Box) -> float:
    inter_w = min(a.x2, b.x2) - max(a.x, b.x)
    inter_h = min(a.y2, b.y2) - max(a.y, b.y)
    if inter_w <= 0 or inter_h <= 0:
        return 0.0
    inter = inter_w * inter_h
    return inter / (a.w * a.h + b.w * b.h - inter)


def same_target(a: Optional[Box], b: Optional[Box]) -> bool:
    if a is None or b is None:
        return a is b
    return iou(a, b) >= SAME_TARGET_IOU


def forms(token: str) -> Tuple[str, ...]:
    """A light stemming: the token and what it would be without a plural ending (-s, -es)."""
    found = [token]
    if token.endswith("s") and len(token) > MIN_TOKEN_CHARS:
        found.append(token[:-1])
        if token.endswith("es") and len(token) > MIN_TOKEN_CHARS + 1:
            found.append(token[:-2])
    return tuple(found)


def tokens(text: str) -> List[str]:
    """
    The tokens of a text that can identify something on screen: lowercase and
    without accents; no stopwords, nothing shorter than MIN_TOKEN_CHARS and
    no bare numbers.
    """
    lowered = unicodedata.normalize("NFKD", str(text).lower().replace("ñ", "\0"))
    plain = "".join(ch for ch in lowered if not unicodedata.combining(ch)).replace("\0", "ñ")
    found = []
    for raw in _SPLIT.split(plain):
        if len(raw) < MIN_TOKEN_CHARS or raw in STOPWORDS or raw.isdigit():
            continue
        found.append(raw)
    return found


@lru_cache(maxsize=20000)
def similar(a: str, b: str) -> bool:
    """
    The same token, one the plural of the other, or two long ones that differ
    in a letter or two (an OCR misreading, another ending).
    """
    if a == b or set(forms(a)) & set(forms(b)):
        return True
    if min(len(a), len(b)) < FUZZY_MIN_CHARS:
        return False
    return SequenceMatcher(None, a, b).ratio() >= FUZZY_RATIO


@dataclass(frozen=True)
class Line:
    """A line of text on screen: its own box, its tokens in reading order and the box to frame for it."""

    box: Box
    tokens: Tuple[str, ...]
    target: Box


def _word_box(word: OcrWord) -> Box:
    return Box(word.x, word.y, word.w, word.h)


def _same_line(a: Box, b: Box) -> bool:
    overlap = min(a.y2, b.y2) - max(a.y, b.y)
    if overlap < 0.5 * min(a.h, b.h):
        return False
    gap = max(a.x, b.x) - min(a.x2, b.x2)
    return gap <= 1.2 * max(a.h, b.h)


def _stacked(a: Box, b: Box) -> bool:
    """Two lines of the same block: one right under the other, sharing columns."""
    if min(a.x2, b.x2) - max(a.x, b.x) <= 0:
        return False
    gap = max(a.y, b.y) - min(a.y2, b.y2)
    return -0.5 * min(a.h, b.h) <= gap <= 1.3 * max(a.h, b.h)


def build_lines(words: Sequence[OcrWord]) -> List[Line]:
    """The lines of a keyframe (see the module docstring), top to bottom."""
    words = list(words)
    boxes = [_word_box(word) for word in words]
    parent = list(range(len(words)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(words)):
        for j in range(i):
            if _same_line(boxes[i], boxes[j]):
                parent[root(i)] = root(j)
    by_root: Dict[int, List[OcrWord]] = {}
    for i, word in enumerate(words):
        by_root.setdefault(root(i), []).append(word)
    groups = list(by_root.values())

    raw = []
    for group in groups:
        group.sort(key=lambda w: w.x)
        line_tokens = tuple(token for word in group for token in tokens(word.text))
        box = _word_box(group[0])
        for word in group[1:]:
            box = union(box, _word_box(word))
        raw.append((box, line_tokens))
    raw.sort(key=lambda item: (item[0].y, item[0].x))

    lines = []
    for index, (box, line_tokens) in enumerate(raw):
        if not line_tokens:
            continue
        target = box
        above = [other for j, (other, _) in enumerate(raw) if j != index and other.y < box.y and _stacked(box, other)]
        below = [other for j, (other, _) in enumerate(raw) if j != index and other.y >= box.y and _stacked(box, other)]
        if above:
            target = union(target, max(above, key=lambda other: other.y))
        if below:
            target = union(target, min(below, key=lambda other: other.y))
        lines.append(Line(box=box, tokens=line_tokens, target=target))
    return lines


@dataclass(frozen=True)
class SpokenToken:
    token: str
    time: float
    # Position among the spoken tokens: two in a row are a bigram.
    index: int


def spoken_tokens(words: Sequence[dict]) -> List[SpokenToken]:
    """The tokens of the transcript words (``{text, start, end}``, seconds of the clip), in order."""
    spoken = []
    for word in words or ():
        try:
            start = float(word.get("start"))
        except (AttributeError, TypeError, ValueError):
            continue
        if not math.isfinite(start):
            continue
        for token in tokens(word.get("text") or ""):
            spoken.append(SpokenToken(token=token, time=start, index=len(spoken)))
    return spoken


def _recency(now: float, said_at: float) -> float:
    """1 for a word said right now, down to 0.5 at the edges of the window, 0 outside."""
    delta = said_at - now
    span = LOOK_AHEAD_SECONDS if delta > 0 else LOOK_BEHIND_SECONDS
    if abs(delta) > span:
        return 0.0
    return 1.0 - 0.5 * abs(delta) / span


def score_lines(lines: Sequence[Line], spoken: Sequence[SpokenToken], now: float) -> List[float]:
    """The score of each line against the words spoken around ``now`` (0: not named)."""
    window = [(s, _recency(now, s.time)) for s in spoken if now - LOOK_BEHIND_SECONDS <= s.time <= now + LOOK_AHEAD_SECONDS]
    window = [(s, weight) for s, weight in window if weight > 0]
    if not window or not lines:
        return [0.0] * len(lines)

    # A token written on many lines says little about which one is meant.
    spread: Dict[str, int] = {}
    for line in lines:
        for token in set(line.tokens):
            spread[token] = spread.get(token, 0) + 1

    scores = []
    for line in lines:
        total, matched, previous = 0.0, 0, None
        seen = set()
        for token in line.tokens:
            best = None
            for s, weight in window:
                if similar(token, s.token) and (best is None or weight > best[1]):
                    best = (s, weight)
            if best is None:
                previous = None
                continue
            if token not in seen:
                seen.add(token)
                matched += 1
                total += best[1] / math.sqrt(spread.get(token, 1))
            if previous is not None and best[0].index == previous + 1:
                total += BIGRAM_BONUS
            previous = best[0].index
        if matched:
            coverage = matched / len(set(line.tokens))
            total *= 0.75 + 0.25 * coverage
        scores.append(total)
    return scores


@dataclass(frozen=True)
class Keyframe:
    """The lines read at ``time`` (seconds of the clip); they hold until the next keyframe."""

    time: float
    lines: Tuple[Line, ...]


@dataclass(frozen=True)
class TargetSpan:
    """From ``start`` to ``end`` the frame shows ``box``; None is the default framing."""

    start: float
    end: float
    box: Optional[Box]


def _keyframe_at(keyframes: Sequence[Keyframe], now: float) -> Optional[Keyframe]:
    current = None
    for keyframe in keyframes:
        if keyframe.time > now + 1e-9:
            break
        current = keyframe
    return current


def pick_targets(keyframes: Sequence[Keyframe], words: Sequence[dict], duration: float) -> List[TargetSpan]:
    """The target of each stretch of the clip (see the module docstring). The spans cover 0..duration."""
    duration = max(0.0, float(duration))
    spoken = spoken_tokens(words)
    keyframes = sorted(keyframes, key=lambda k: k.time)
    spans: List[TargetSpan] = []
    current: Optional[Box] = None
    since = 0.0
    last_named = 0.0

    def switch(box: Optional[Box], now: float):
        nonlocal current, since, last_named
        if now > since:
            spans.append(TargetSpan(since, now, current))
        current, since, last_named = box, now, now

    steps = int(math.ceil(duration / STEP_SECONDS)) if duration else 0
    for step in range(steps):
        now = step * STEP_SECONDS
        keyframe = _keyframe_at(keyframes, now)
        lines = keyframe.lines if keyframe else ()
        scores = score_lines(lines, spoken, now) if spoken else [0.0] * len(lines)

        current_score, visible = 0.0, False
        best_box, best_score = None, 0.0
        for line, score in zip(lines, scores):
            if current is not None and same_target(line.target, current):
                visible = True
                current_score = max(current_score, score)
            elif score > best_score:
                best_box, best_score = line.target, score

        if current is not None and current_score >= MIN_SCORE:
            last_named = now
        dwelt = current is None or now - since >= MIN_DWELL_SECONDS
        if best_box is not None and best_score >= MIN_SCORE and dwelt and best_score >= SWITCH_RATIO * current_score:
            switch(best_box, now)
        elif current is not None and dwelt and (not visible or now - last_named >= IDLE_SECONDS):
            # Not named for a while, or no longer on screen (the slide changed).
            switch(None, now)

    if duration > since or not spans:
        spans.append(TargetSpan(since, duration, current))
    return _without_short_gaps(spans)


def _without_short_gaps(spans: Sequence[TargetSpan]) -> List[TargetSpan]:
    """The spans without the short returns to the default between two targets (MIN_IDLE_GAP_SECONDS)."""
    result: List[TargetSpan] = []
    for index, span in enumerate(spans):
        short_gap = (
            span.box is None and result and result[-1].box is not None
            and index + 1 < len(spans) and span.end - span.start < MIN_IDLE_GAP_SECONDS
        )
        if short_gap or (result and same_target(result[-1].box, span.box)):
            result[-1] = TargetSpan(result[-1].start, span.end, result[-1].box)
        else:
            result.append(span)
    return result
