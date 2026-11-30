"""
The camera of the guided zoom: from targets to a smooth path of crop windows.

Pure functions on numbers, without video: the tests check the limits.

A ``Window`` is a crop of the source with the aspect of the output, given by
its centre and its width. The *default* window is the smallest one that holds
the whole frame: for a 16:9 source in a 9:16 output it is taller than the
frame, and the layout fills the rest with the blurred frame. Zooming in is a
narrower window.

- ``window_for`` frames a target box with a margin. It never zooms in beyond
  what stays sharp (``MAX_UPSCALE``: output pixels per source pixel) nor
  beyond ``MAX_ZOOM`` times the default, and it keeps the window inside the
  frame when it fits.
- ``build_path`` moves the window from target to target with a critically
  damped spring (no overshoot, no jump in speed) and a speed limit, sampled
  at ``PATH_FPS``. A target already inside the current window, at a similar
  zoom, does not move the camera.
"""

import math
from dataclasses import dataclass
from typing import List, NamedTuple, Optional, Sequence

import numpy as np

from .matching import Box, TargetSpan

# Margin around the target, as a fraction of its size on each side.
MARGIN = 0.18
# Output pixels per source pixel at the closest zoom: above ~2 the text looks pixelated.
MAX_UPSCALE = 2.0
# The closest window is the default one divided by this.
MAX_ZOOM = 4.0
# Time the spring takes to cover most of a move.
SMOOTH_SECONDS = 0.45
# Fastest pan and fastest change of width, in default-window widths per second.
MAX_PAN_SPEED = 0.9
MAX_ZOOM_SPEED = 0.9
PATH_FPS = 30
# A target this far inside the current window (fraction of the margin) does not move the camera.
KEEP_MARGIN = 0.5
# ...unless its own window is narrower than this fraction of the current one (it would read small).
KEEP_ZOOM = 0.7


class Window(NamedTuple):
    """A crop of the source with the output's aspect: centre and width, in source pixels."""

    cx: float
    cy: float
    w: float

    def height(self, aspect: float) -> float:
        return self.w / aspect

    def box(self, aspect: float) -> Box:
        h = self.height(aspect)
        return Box(self.cx - self.w / 2, self.cy - h / 2, self.w, h)


@dataclass(frozen=True)
class Frame:
    """The source frame and the output it is rendered to."""

    src_w: int
    src_h: int
    target_w: int
    target_h: int

    @property
    def aspect(self) -> float:
        return self.target_w / self.target_h

    @property
    def default(self) -> Window:
        """The smallest window that holds the whole source frame."""
        return Window(self.src_w / 2, self.src_h / 2, max(float(self.src_w), self.src_h * self.aspect))

    @property
    def min_width(self) -> float:
        """The narrowest window allowed (the closest zoom)."""
        return min(self.default.w, max(self.target_w / MAX_UPSCALE, self.default.w / MAX_ZOOM))


def _centre(value: float, size: float, limit: float) -> float:
    """A centre that keeps a span of ``size`` inside 0..limit; the middle when it does not fit."""
    if size >= limit:
        return limit / 2
    return max(size / 2, min(value, limit - size / 2))


def window_for(box: Optional[Box], frame: Frame) -> Window:
    """The window that shows ``box`` with its margin; the default one for None."""
    default = frame.default
    if box is None:
        return default
    needed = max(box.w * (1 + 2 * MARGIN), box.h * (1 + 2 * MARGIN) * frame.aspect)
    width = max(frame.min_width, min(needed, default.w))
    height = width / frame.aspect
    return Window(
        _centre(box.x + box.w / 2, width, frame.src_w),
        _centre(box.y + box.h / 2, height, frame.src_h),
        width,
    )


def holds(window: Window, box: Box, frame: Frame) -> bool:
    """True when ``box`` is inside ``window`` with KEEP_MARGIN of its margin to spare."""
    pad_x, pad_y = box.w * MARGIN * KEEP_MARGIN, box.h * MARGIN * KEEP_MARGIN
    inner = window.box(frame.aspect)
    return (
        inner.x <= box.x - pad_x and box.x2 + pad_x <= inner.x2
        and inner.y <= box.y - pad_y and box.y2 + pad_y <= inner.y2
    )


def _smooth_damp(current: float, target: float, velocity: float, max_speed: float, dt: float):
    """One step of a critically damped spring towards ``target`` (Game Programming Gems 4, 1.10)."""
    omega = 2.0 / SMOOTH_SECONDS
    x = omega * dt
    decay = 1.0 / (1.0 + x + 0.48 * x * x + 0.235 * x * x * x)
    max_change = max_speed * SMOOTH_SECONDS
    change = max(-max_change, min(current - target, max_change))
    temp = (velocity + omega * change) * dt
    new_velocity = (velocity - omega * temp) * decay
    new_value = (current - change) + (change + temp) * decay
    if (target - current > 0) == (new_value > target):  # never past the target
        new_value, new_velocity = target, 0.0
    step = new_value - current
    limit = max_speed * dt
    if abs(step) > limit:
        new_value = current + math.copysign(limit, step)
        new_velocity = math.copysign(max_speed, step)
    return new_value, new_velocity


class CameraPath:
    """The window at each moment of the clip, sampled at PATH_FPS and interpolated."""

    def __init__(self, times: np.ndarray, cx: np.ndarray, cy: np.ndarray, w: np.ndarray):
        self.times, self.cx, self.cy, self.w = times, cx, cy, w

    def at(self, t: float) -> Window:
        return Window(
            float(np.interp(t, self.times, self.cx)),
            float(np.interp(t, self.times, self.cy)),
            float(np.interp(t, self.times, self.w)),
        )

    @property
    def is_static(self) -> bool:
        return bool(np.ptp(self.cx) < 1e-6 and np.ptp(self.cy) < 1e-6 and np.ptp(self.w) < 1e-6)


def desired_windows(spans: Sequence[TargetSpan], frame: Frame) -> List[Window]:
    """The window each span asks for. A target already well inside the previous window keeps it."""
    windows: List[Window] = []
    previous: Optional[Window] = None
    for span in spans:
        if span.box is None:
            window = frame.default
            previous = None
        else:
            window = window_for(span.box, frame)
            if previous is not None and holds(previous, span.box, frame) and window.w >= KEEP_ZOOM * previous.w:
                window = previous
            previous = window
        windows.append(window)
    return windows


def build_path(spans: Sequence[TargetSpan], frame: Frame, duration: float, fps: int = PATH_FPS) -> CameraPath:
    """The camera path of a clip of ``duration`` seconds for its target spans."""
    duration = max(0.0, float(duration))
    count = max(2, int(math.ceil(duration * fps)) + 1)
    times = np.arange(count, dtype=float) / fps
    windows = desired_windows(spans, frame)
    default = frame.default
    pan_speed, zoom_speed = MAX_PAN_SPEED * default.w, MAX_ZOOM_SPEED * default.w

    def desired(t: float) -> Window:
        for span, window in zip(spans, windows):
            if span.start <= t < span.end:
                return window
        return windows[-1] if windows and spans and t >= spans[-1].end else default

    state = list(desired(0.0))
    velocity = [0.0, 0.0, 0.0]
    cx, cy, w = np.empty(count), np.empty(count), np.empty(count)
    dt = 1.0 / fps
    for index, t in enumerate(times):
        if index:
            goal = desired(t)
            for axis, speed in ((0, pan_speed), (1, pan_speed), (2, zoom_speed)):
                state[axis], velocity[axis] = _smooth_damp(state[axis], goal[axis], velocity[axis], speed, dt)
        cx[index], cy[index], w[index] = state
    return CameraPath(times, cx, cy, w)
