import textwrap
import logging
from dataclasses import dataclass
from functools import lru_cache
from typing import List, Dict, Any, Tuple, Optional
from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel, Field, field_validator
from moviepy import TextClip, CompositeVideoClip
from django.conf import settings
import os
from apps.videos.utils.moviepy_utils import ensure_even

logger = logging.getLogger(__name__)

# --- Where a subtitle block may go (rehearsal 8: large words were cut at 9:16) ---
# The text box: 85 % of the width, so 7.5 % stays free on each side.
SAFE_WIDTH_RATIO = 0.85
# The block's top never goes below 70 % of the height (the old social safe zone).
MAX_TOP_RATIO = 0.70
# The block ends above 95 % of the height; moved up to fit, it never starts above 5 %.
SAFE_BOTTOM_RATIO = 0.95
SAFE_TOP_RATIO = 0.05
# Extra pixels between lines, as before.
INTERLINE = 10
# The smallest font a subtitle shrinks to (share of the height, at least 8 px). Only a word
# that is still wider than the box at that size is split, so it never leaves the frame.
MIN_FONT_RATIO = 0.012
MIN_FONT_PX = 8


@dataclass(frozen=True)
class SubtitleLayout:
    """How one subtitle is drawn: its lines (joined with "\\n"), font size, block height and outline in px."""
    text: str
    font_size: int
    lines: int
    height: int
    stroke_width: int = 1


@lru_cache(maxsize=128)
def _load_font(font_path: str, size: int):
    return ImageFont.truetype(font_path, size)


def _ink_width(draw, text: str, font, stroke_width: int, interline: int) -> int:
    """
    Width a text needs inside the box, as TextClip draws it: it centers the text's bounding box
    and then moves it ``stroke_width`` px to the right, so the side bearing of the first glyph
    counts twice. Measured with the same call TextClip uses (anchor "ls", the stroke included).
    """
    left, _, right, _ = draw.multiline_textbbox(
        (0, 0), text, font=font, spacing=interline, align="center", stroke_width=stroke_width, anchor="ls",
    )
    return int(right - left) + 2 * abs(stroke_width + int(left)) + 2


def _block_height(font, lines: int, stroke_width: int, interline: int, draw) -> int:
    """
    Height of the block: the first line from the font's ascent and the last one down to its
    descent, plus Pillow's line spacing in between. TextClip computes it from the glyphs drawn
    instead, which is shorter, and its last line lost its bottom (a «y» without its tail).
    """
    ascent, descent = font.getmetrics()
    line_spacing = draw.textbbox((0, 0), "A", font=font, stroke_width=stroke_width)[3] + stroke_width + interline
    return int(ascent + descent + 2 * stroke_width + (lines - 1) * line_spacing) + 1


def _split_word(word: str, fits) -> List[str]:
    """Last resort, at the smallest font: a word wider than the box goes in pieces that fit."""
    pieces, current = [], ""
    for char in word:
        if current and not fits(current + char):
            pieces.append(current)
            current = char
        else:
            current += char
    if current:
        pieces.append(current)
    return pieces


def _wrap_words(words: List[str], fits) -> List[str]:
    """Greedy wrap on spaces, never inside a word: each line takes words while it fits the box."""
    lines, current = [], ""
    for word in words:
        candidate = f"{current} {word}" if current else word
        if not current or fits(candidate):
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def layout_at(
    words: List[str], font_path: str, size: int, max_width: int, max_height: int,
    stroke_width: int, interline: int, min_font_size: int,
) -> Optional[SubtitleLayout]:
    """
    The layout of ``words`` at one font size, or None if it does not fit the box. At
    ``min_font_size`` (or below) it always returns one: a word still wider than the box is split.
    """
    draw = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    font = _load_font(font_path, size)

    def fits(candidate):
        return _ink_width(draw, candidate, font, stroke_width, interline) <= max_width

    smallest = size <= min_font_size
    if not smallest and not all(fits(word) for word in words):
        return None
    pieces = [piece for word in words for piece in (_split_word(word, fits) if smallest and not fits(word) else [word])]
    lines = _wrap_words(pieces, fits)
    wrapped = "\n".join(lines)
    height = _block_height(font, len(lines), stroke_width, interline, draw)
    if not smallest and (height > max_height or not fits(wrapped)):
        return None
    return SubtitleLayout(text=wrapped, font_size=size, lines=len(lines), height=height, stroke_width=stroke_width)


def fit_subtitle(
    text: str,
    font_path: str,
    font_size: int,
    max_width: int,
    max_height: int,
    stroke_width: int = 1,
    interline: int = INTERLINE,
    min_font_size: int = MIN_FONT_PX,
    stroke_ratio: Optional[float] = None,
) -> SubtitleLayout:
    """
    Lays out one subtitle inside a box of ``max_width`` x ``max_height`` px. The text wraps on
    spaces at ``font_size``; only when a word is wider than the box, or the lines are taller
    than it, the font shrinks to the largest size at which they fit. A text that already fits
    keeps its size and wraps as before. A word that does not fit even at ``min_font_size`` is
    split (never in practice).

    With ``stroke_ratio`` the outline is that share of the font size it is drawn at (at least
    1 px) instead of ``stroke_width``: a font that shrinks keeps its outline in proportion (a
    brand kit's), and is measured with it. The layout says which one it used.

    The size is binary-searched: a smaller font never needs more lines, so every size below one
    that fits fits too. Stepping down 1 px at a time wrapped every word again at each step, and a
    long segment (a whole-video burn-in) took seconds.
    """
    words = text.split()
    size = max(int(font_size), 1)
    min_size = max(1, min(int(min_font_size), size))
    found = {}

    def at(candidate):
        if candidate not in found:
            found[candidate] = layout_at(
                words, font_path, candidate, max_width, max_height,
                stroke_width if stroke_ratio is None else max(1, int(round(candidate * stroke_ratio))),
                interline, min_size,
            )
        return found[candidate]

    if at(size) is not None:
        return at(size)
    low, high = min_size, size - 1  # at(low) always fits; the answer is in [low, high]
    while low < high:
        middle = (low + high + 1) // 2
        if at(middle) is not None:
            low = middle
        else:
            high = middle - 1
    return at(low)


class SubtitleSegment(BaseModel):
    """
    Pydantic model representing a single subtitle segment with timing, text, and metadata.
    Consumes OpenAI enriched JSON.
    """
    start: float
    end: float
    text: str
    metadata: Dict[str, Any] = Field(default_factory=dict)

class StyleConfig(BaseModel):
    """
    Pydantic model for subtitle styling configuration.
    Defines the visual appearance and relative positioning of subtitles.
    """
    font_path: str
    font_size_percent: float = Field(default=0.05, description="Font size as a percentage of target height (0.01 to 0.2)")
    primary_color: str = Field(default="white")
    stroke_color: str = Field(default="black")
    stroke_width: float = Field(default=1.5, ge=0.0)
    # With it, the outline is this share of the size each text is drawn at (at least 1 px)
    # instead of stroke_width: the outline of a brand kit, which has to show its color at any
    # resolution without covering a text that shrank (fit_subtitle).
    stroke_ratio: Optional[float] = Field(default=None, ge=0.0, le=0.2)
    y_position_percent: float = Field(default=0.65, description="Vertical position as percentage of height (0.0 to 1.0)")

    @field_validator("font_size_percent", "y_position_percent")
    @classmethod
    def validate_percentages(cls, value: float) -> float:
        """Ensures percentage values are within the valid 0.0 to 1.0 range."""
        if not 0 <= value <= 1:
            raise ValueError("Percentage must be between 0 and 1")
        return value

class SubtitleEngine:
    """
    Advanced Subtitle Engine for Viral SaaS.
    Responsible for processing subtitle segments and generating MoviePy TextClips.
    Follows SOLID principles, MoviePy 2.0+ standards, and H.264 compatibility requirements.
    """

    def __init__(self, style_config: StyleConfig):
        """
        Initializes the engine with a specific style configuration.
        """
        self.style = style_config
        # Ensure font path is absolute if it's relative to assets
        if not os.path.isabs(self.style.font_path):
            self.style.font_path = os.path.join(settings.FONTS_DIR, self.style.font_path)

    @staticmethod
    def validate_even_dimension(value: float) -> int:
        """
        Utility to ensure that calculated dimensions and positions are even numbers (H.264 requirement).
        """
        val = int(round(value))
        return val if val % 2 == 0 else max(2, val - 1)

    def _wrap_text(self, text: str, max_chars: int = 25) -> str:
        """
        Applies word wrapping to long subtitle strings to ensure readability.
        """
        if not text:
            return ""
        return textwrap.fill(text, width=max_chars)

    def generate_subtitle_clips(
        self, 
        segments: List[SubtitleSegment], 
        target_w: int, 
        target_h: int
    ) -> List[TextClip]:
        """
        Transforms a list of SubtitleSegments into positioned MoviePy TextClips.

        Every block stays inside the frame and its safe margins, at any format, resolution,
        size and number of words (rehearsal 8): it wraps on spaces inside a box of
        SAFE_WIDTH_RATIO of the width, and shrinks its font only when a word or its lines
        do not fit (fit_subtitle). Its top is the subtitle position (at most MAX_TOP_RATIO
        of the height), moved up only if the block would end below SAFE_BOTTOM_RATIO.
        """
        # 1. Font size from the target height (the size a text that fits keeps).
        font_size = ensure_even(target_h * self.style.font_size_percent)

        # 2. Top of the block: the chosen position, never below the social safe zone.
        y_pos = ensure_even(target_h * min(self.style.y_position_percent, MAX_TOP_RATIO))
        top_limit = int(round(target_h * SAFE_TOP_RATIO))
        bottom_limit = int(target_h * SAFE_BOTTOM_RATIO)

        # 3. The text box (even, as before), and the room the block has below its top.
        max_clip_width = ensure_even(target_w * SAFE_WIDTH_RATIO)
        stroke_width = int(self.style.stroke_width)
        min_font_size = max(MIN_FONT_PX, int(round(target_h * MIN_FONT_RATIO)))

        clips: List[TextClip] = []

        for segment in segments:
            if not segment.text or not segment.text.strip():
                continue

            duration = segment.end - segment.start
            if duration <= 0:
                continue

            try:
                layout = fit_subtitle(
                    segment.text.strip(), self.style.font_path, font_size,
                    max_width=max_clip_width, max_height=bottom_limit - y_pos,
                    stroke_width=stroke_width, interline=INTERLINE, min_font_size=min_font_size,
                    stroke_ratio=self.style.stroke_ratio,
                )
                # The text comes already wrapped, and the height is the whole block's: drawn from
                # the top, the last line keeps its descenders (TextClip's own height cut them).
                # 'label' with both sizes draws the same image as 'caption' without wrapping it
                # again, which measured the whole text once per letter (slow on long segments).
                clip = TextClip(
                    text=layout.text,
                    font=self.style.font_path,
                    font_size=layout.font_size,
                    color=self.style.primary_color,
                    stroke_color=self.style.stroke_color,
                    stroke_width=layout.stroke_width,
                    method='label',
                    size=(max_clip_width, layout.height),
                    text_align="center",
                    vertical_align="top",
                    interline=INTERLINE,
                )

                # 4. A block that would end below the safe area goes up, never above it.
                y = max(top_limit, min(y_pos, bottom_limit - clip.h))
                clip = (
                    clip
                    .with_start(segment.start)
                    .with_duration(duration)
                    .with_position(("center", y))
                )

                clips.append(clip)
            except Exception as e:
                logger.error("Error creating TextClip for subtitle segment: %s", type(e).__name__)

        return clips

    def add_subtitles(self, video_clip, segments_data: List[Dict[str, Any]]):
        """
        Main entry point for the engine.
        Args:
            video_clip: The base MoviePy VideoClip.
            segments_data: List of dictionaries from OpenAI JSON.
        """
        # Parse segments into Pydantic models
        segments = [SubtitleSegment(**seg) for seg in segments_data]
        
        target_w, target_h = video_clip.size
        subtitle_clips = self.generate_subtitle_clips(segments, target_w, target_h)
        
        if not subtitle_clips:
            return video_clip

        final_composition = CompositeVideoClip([video_clip] + subtitle_clips, size=video_clip.size)
        final_composition.duration = video_clip.duration
        
        return final_composition
