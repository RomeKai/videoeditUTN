"""
The clip length a person chooses for a project (selection v2).

``clip_length`` is stored in ``VideoProject.metadata``: ``short`` (15-30 s),
``medium`` (30-60 s), ``long`` (60-90 s) or ``auto``, which is the range of
the ``AI_CLIP_*`` settings (15-60 s), the one every project had before.

It is read only with ``AI_SELECTION_V2_ENABLED`` on: off, ``rules_for``
returns the settings' rules whatever the project stores, so the prompt and
the validation are the ones of before.

The longest clip is also capped by what a clip render finishes within its
soft time limit (``segments.max_render_segment_seconds``): a range can never
ask for a clip the render would refuse.
"""

from dataclasses import replace
from typing import Any, Dict, Optional, Tuple

from apps.videos.services.ai.clip_validation import ClipRules

AUTO = "auto"
# (min_seconds, max_seconds) of each choice, shortest first.
CLIP_LENGTH_RANGES: Dict[str, Tuple[float, float]] = {
    "short": (15.0, 30.0),
    "medium": (30.0, 60.0),
    "long": (60.0, 90.0),
}
CLIP_LENGTH_VALUES = (AUTO, *CLIP_LENGTH_RANGES)
METADATA_KEY = "clip_length"


def selection_v2_enabled() -> bool:
    """``AI_SELECTION_V2_ENABLED``: off by default."""
    from django.conf import settings

    return bool(getattr(settings, "AI_SELECTION_V2_ENABLED", False))


def normalize_clip_length(value: Any) -> Optional[str]:
    """One of ``CLIP_LENGTH_VALUES``, or None for anything else."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    return text if text in CLIP_LENGTH_VALUES else None


def clip_length_for_seconds(seconds: float) -> str:
    """
    The range nearest to a length in seconds ("clips de 30 segundos"): the
    one that holds it; between two that do (30, 60), the one whose middle is
    nearer and, on a tie, the shorter one, which is also the cheaper render.
    """
    seconds = float(seconds)

    def distance(item):
        low, high = item[1]
        outside = max(low - seconds, 0.0, seconds - high)
        return (outside, abs((low + high) / 2 - seconds), low)

    return min(CLIP_LENGTH_RANGES.items(), key=distance)[0]


def clip_length_at_most(seconds: float) -> str:
    """The longest range that never passes ``seconds`` ("de menos de un minuto"); the shortest if none."""
    fitting = [name for name, (_low, high) in CLIP_LENGTH_RANGES.items() if high <= float(seconds)]
    return fitting[-1] if fitting else next(iter(CLIP_LENGTH_RANGES))


def clip_length_at_least(seconds: float) -> str:
    """The shortest range that never goes under ``seconds`` ("de más de un minuto"); the longest if none."""
    fitting = [name for name, (low, _high) in CLIP_LENGTH_RANGES.items() if low >= float(seconds)]
    return fitting[0] if fitting else list(CLIP_LENGTH_RANGES)[-1]


def rules_for(clip_length: Any, force: bool = False) -> ClipRules:
    """
    The boundary rules of a project. ``force`` reads ``clip_length`` even with
    the setting off (the comparison command does).

    - Setting off, no choice, ``auto`` or an unknown value: ``ClipRules.from_settings()``.
    - A range: its minimum and maximum, the maximum lowered to what a clip
      render allows (and the minimum with it, so the rules stay valid).
    """
    rules = ClipRules.from_settings()
    choice = normalize_clip_length(clip_length)
    if choice in (None, AUTO) or not (force or selection_v2_enabled()):
        return rules
    from apps.videos.services.segments import max_render_segment_seconds

    low, high = CLIP_LENGTH_RANGES[choice]
    high = min(high, max_render_segment_seconds())
    return replace(rules, min_seconds=min(low, high), max_seconds=high)


def seconds_range(clip_length: Any, force: bool = False) -> Tuple[float, float]:
    rules = rules_for(clip_length, force=force)
    return rules.min_seconds, rules.max_seconds
