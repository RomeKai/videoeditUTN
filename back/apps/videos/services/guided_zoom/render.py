"""
The guided zoom on a clip: reads its keyframes, plans the targets and renders
each frame of the camera path. The layout strategy that uses it is
``layouts/guided_zoom.py``.

Without spoken words, with the feature off, in a preview (``static``) or when
nothing on screen is named, the frame is the default one: the whole source
fitted in the output over its own blurred copy, as the ``blurred`` layout.
"""

import logging
import time
from typing import List, Optional, Sequence

import cv2
import numpy as np

from . import is_enabled, ocr
from .camera import Window
from .matching import Keyframe, TargetSpan, build_lines, pick_targets, spoken_tokens

logger = logging.getLogger(__name__)

KEYFRAME_SECONDS = 1.0
# A long clip is read at most this many times: its keyframes are spaced out.
MAX_KEYFRAMES = 120
# Wall time for reading one clip. Past it the last reading is kept.
OCR_BUDGET_SECONDS = 120.0
# Two keyframes this alike are the same slide: the mean difference of gray levels of a small
# copy, in the tile where they differ most. By tile, because a line of text added to a slide
# changes one corner a lot and the whole frame very little.
SAME_FRAME_DIFFERENCE = 1.5
_COMPARE_SIZE = (160, 96)
_COMPARE_TILES = 8
_BACKGROUND_SHRINK = 8
_BACKGROUND_DARKEN = 0.6


def keyframe_times(duration: float) -> List[float]:
    if duration <= 0:
        return []
    interval = max(KEYFRAME_SECONDS, duration / MAX_KEYFRAMES)
    return [round(i * interval, 3) for i in range(int(duration / interval) + 1) if i * interval < duration]


def _thumb(frame: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY) if frame.ndim == 3 else frame
    return cv2.resize(gray, _COMPARE_SIZE, interpolation=cv2.INTER_AREA).astype(np.int16)


def frame_difference(a: np.ndarray, b: np.ndarray) -> float:
    """How unlike two thumbnails are: the largest mean difference among their tiles."""
    difference = np.abs(a - b).astype(np.float32)
    height, width = difference.shape
    tiles = difference.reshape(_COMPARE_TILES, height // _COMPARE_TILES, _COMPARE_TILES, width // _COMPARE_TILES)
    return float(tiles.mean(axis=(1, 3)).max())


def read_keyframes(clip, read=None) -> List[Keyframe]:
    """
    The lines on screen at each keyframe of the clip. A keyframe that looks
    like the previous one reuses its reading (a slide that stays).
    """
    read = read or ocr.read_frame
    keyframes: List[Keyframe] = []
    previous_thumb, previous_lines = None, ()
    started = time.monotonic()
    for at in keyframe_times(float(clip.duration or 0)):
        if time.monotonic() - started > OCR_BUDGET_SECONDS:
            logger.warning("guided_zoom.ocr_budget_exceeded keyframes=%s", len(keyframes))
            break
        frame = clip.get_frame(at)
        thumb = _thumb(frame)
        if previous_thumb is not None and frame_difference(thumb, previous_thumb) < SAME_FRAME_DIFFERENCE:
            lines = previous_lines
        else:
            lines = tuple(build_lines(read(frame)))
            previous_thumb = thumb
        previous_lines = lines
        keyframes.append(Keyframe(time=at, lines=lines))
    return keyframes


def _background(frame: np.ndarray, target_w: int, target_h: int) -> np.ndarray:
    """The frame covering the output, blurred and darkened."""
    h, w = frame.shape[:2]
    scale = max(target_w / w, target_h / h)
    crop_w, crop_h = min(w, max(1, round(target_w / scale))), min(h, max(1, round(target_h / scale)))
    x1, y1 = (w - crop_w) // 2, (h - crop_h) // 2
    small_size = (max(2, target_w // _BACKGROUND_SHRINK), max(2, target_h // _BACKGROUND_SHRINK))
    small = cv2.resize(frame[y1:y1 + crop_h, x1:x1 + crop_w], small_size, interpolation=cv2.INTER_AREA)
    small = cv2.GaussianBlur(small, (0, 0), sigmaX=4, sigmaY=4)
    big = cv2.resize(small, (target_w, target_h), interpolation=cv2.INTER_LINEAR)
    return (big.astype(np.float32) * _BACKGROUND_DARKEN).astype(np.uint8)


def render_window(frame: np.ndarray, window: Window, target_w: int, target_h: int) -> np.ndarray:
    """
    The output frame for a window of the source. Sub-pixel (an affine warp,
    not an integer crop), so a slow pan does not shake. Where the window
    goes beyond the source the blurred frame shows.
    """
    src_h, src_w = frame.shape[:2]
    aspect = target_w / target_h
    box = window.box(aspect)
    scale = target_w / box.w
    source = frame
    if scale < 0.75:
        # Shrinking with a plain bilinear warp skips pixels: reduce first.
        source = cv2.resize(frame, (max(1, round(src_w * scale)), max(1, round(src_h * scale))), interpolation=cv2.INTER_AREA)
    fx, fy = source.shape[1] / src_w, source.shape[0] / src_h
    matrix = np.float32([
        [scale / fx, 0, -box.x * scale],
        [0, scale / fy, -box.y * scale],
    ])
    inside = box.x >= -0.5 and box.y >= -0.5 and box.x2 <= src_w + 0.5 and box.y2 <= src_h + 0.5
    if inside:
        return cv2.warpAffine(source, matrix, (target_w, target_h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    out = _background(frame, target_w, target_h)
    cv2.warpAffine(source, matrix, (target_w, target_h), dst=out, flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_TRANSPARENT)
    return out


def plan(clip, spoken_words: Optional[Sequence[dict]], static: bool = False) -> List[TargetSpan]:
    """The targets of the clip; none when the screen cannot or must not be read."""
    duration = float(clip.duration or 0)
    idle = [TargetSpan(0.0, duration, None)]
    if static or not is_enabled() or not spoken_tokens(spoken_words or ()):
        return idle
    if not ocr.available():
        logger.warning("guided_zoom.ocr_unavailable reason=no_binary")
        return idle
    keyframes = read_keyframes(clip)
    spans = pick_targets(keyframes, spoken_words, duration)
    logger.info(
        "guided_zoom.planned keyframes=%s targets=%s",
        len(keyframes), sum(1 for span in spans if span.box is not None),
    )
    return spans
