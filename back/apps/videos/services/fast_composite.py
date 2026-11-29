"""
The same frames as MoviePy's CompositeVideoClip, without its per-frame waste.

MoviePy composes every frame of a CompositeVideoClip over the whole picture: it turns the
background into an RGBA image, builds a transparent canvas of the frame's size for each layer
with a mask and blends the two, even when the layer is three words of subtitles or the logo in
a corner. A composite also has a mask of its own (the blend of its layers' masks, in float), and
the composite above evaluates it for every frame: the subtitles under the watermark, the layout
under the subtitles. In a render that was more than half of the time Python spent per frame.

``accelerate(clip)`` gives each plain CompositeVideoClip in ``clip`` (the watermark, the
subtitles and a layout made of panes) a frame function that does the same operations only where
they change something:

- a layer without a mask, or whose mask is 1.0 everywhere, is copied in place;
- a layer with a mask is blended with Pillow's ``alpha_composite``, as MoviePy does, but only
  over the rectangle it covers.

The pixels are the same ones MoviePy computes (``alpha_composite`` works pixel by pixel, and over
an opaque background a transparent pixel leaves it as it was): the tests compare both, frame by
frame. Whatever this module does not know how to do exactly (a frame that is not RGB, a mask of
another size than its picture) is left to MoviePy's own frame function, and so is the rest of
a clip after an unexpected error here.
"""
import logging

import numpy as np
from django.conf import settings
from moviepy import ColorClip, CompositeVideoClip, ImageClip, TextClip, VideoClip
from moviepy.tools import compute_position
from PIL import Image

logger = logging.getLogger(__name__)


_IMAGE_CLIPS = (ImageClip, ColorClip, TextClip)


class _Unsupported(Exception):
    """This frame needs MoviePy's own compositing."""


def _own_frames(clip):
    # A transform (image_transform, subclipped, an effect) returns a copy of the same class with
    # its frame function replaced: that one is not MoviePy's compositing any more.
    return 'frame_function' not in clip.__dict__


def _is_plain_composite(clip):
    return type(clip) is CompositeVideoClip and not clip.is_mask and _own_frames(clip)


def _constant_image(clip, t):
    """
    The array an image clip (an ImageClip, a ColorClip, a TextClip) returns for every frame, or
    None. Only those classes: an image clip with an effect over time becomes a VideoClip that
    still carries the old ``img``.
    """
    if type(clip) not in _IMAGE_CLIPS:
        return None
    image = getattr(clip, 'img', None)
    if not isinstance(image, np.ndarray) or clip.get_frame(t) is not image:
        return None
    return image


def _all_ones(image, known):
    """``image == 1.0`` everywhere, remembered per array in ``known`` (a render has a few constant masks)."""
    entry = known.get(id(image))
    if entry is None or entry[0] is not image:
        entry = (image, bool(np.all(image == 1.0)))
        known[id(image)] = entry  # holding the array keeps its id
    return entry[1]


def _mask_is_ones(mask, t, height, width, known):
    """
    True only when the frame of ``mask`` at ``t`` is certainly 1.0 in all its ``height`` x
    ``width``, without computing it:

    - the mask of a clip that had none (``with_mask()``: a constant image of ones);
    - the mask of a composite whose first playing layer covers it and is itself all ones.
      MoviePy blends masks as ``base + layer * (1 - base)`` from a base of zeros: after that first
      layer the base is exactly 1.0, and every later layer adds ``layer * 0``.
    """
    image = _constant_image(mask, t)
    if image is not None:
        return image.shape == (height, width) and _all_ones(image, known)
    if type(mask) is not CompositeVideoClip or not mask.is_mask or not _own_frames(mask):
        return False
    if tuple(mask.size) != (width, height):
        return False
    base = _constant_image(mask.bg, t - mask.bg.start)
    if base is None or base.shape != (height, width) or np.any(base):
        return False
    playing = mask.playing_clips(t)
    if not playing:
        return False
    first = playing[0]
    first_t = t - first.start
    if tuple(first.size) != (width, height):
        return False
    if compute_position((width, height), (width, height), first.pos(first_t), first.relative_pos) != (0, 0):
        return False
    return _mask_is_ones(first, first_t, height, width, known)


class _FastFrames:
    """The frame function ``accelerate`` installs on one CompositeVideoClip."""

    def __init__(self, composite, known):
        self.composite = composite
        self._known = known
        self.stock = composite.frame_function  # MoviePy's, bound to the same clip
        # The RGBA image of a layer whose frame and mask never change (a subtitle, the logo).
        self._overlays = {}
        self._broken = False

    def __call__(self, t):
        if self._broken:
            return self.stock(t)
        try:
            return self._frame(t)
        except _Unsupported:
            return self.stock(t)
        except Exception as exc:
            # Never the reason a render fails: from here on this composite is MoviePy's. An error
            # that is not ours (the decoder, a layer) is raised again by its frame function.
            self._broken = True
            logger.warning("render.fast_composite_failed error=%s", type(exc).__name__)
            return self.stock(t)

    def _frame(self, t):
        composite = self.composite
        background = composite.bg
        frame_w, frame_h = composite.size
        # A first clip used as the background (use_bgclip) with another size than the composite:
        # MoviePy's frame follows that clip, not ``size``.
        if not getattr(composite, 'created_bg', False) and tuple(background.size) != (frame_w, frame_h):
            raise _Unsupported()
        # The picture so far: RGB while every pixel is opaque, RGBA otherwise. A composite starts
        # on a transparent background (MoviePy's default), which the first layer normally covers.
        frame = None
        for clip in composite.playing_clips(t):
            clip_t = t - clip.start
            picture = self._rgb(clip.get_frame(clip_t))
            height, width = picture.shape[:2]
            x, y = compute_position((width, height), (frame_w, frame_h), clip.pos(clip_t), clip.relative_pos)
            mask = clip.mask
            opaque = mask is None or _mask_is_ones(mask, clip_t, height, width, self._known)
            if frame is None:
                if opaque and (x, y, width, height) == (0, 0, frame_w, frame_h):
                    frame = picture.copy()  # it hides the background: no need to draw it
                    continue
                frame = self._background(background, t, frame_w, frame_h)
            # The part of the layer inside the frame (MoviePy lets Pillow cut the rest).
            left, top = max(x, 0), max(y, 0)
            right, bottom = min(x + width, frame_w), min(y + height, frame_h)
            if right <= left or bottom <= top:
                continue
            inside = (slice(top - y, bottom - y), slice(left - x, right - x))
            target = (slice(top, bottom), slice(left, right))
            solid = frame.shape[2] == 3
            if opaque:
                if solid:
                    frame[target] = picture[inside]
                else:
                    frame[target + (slice(0, 3),)] = picture[inside]
                    frame[target + (3,)] = 255
                continue
            overlay = self._overlay(clip, mask, clip_t, picture)
            if (right - left, bottom - top) != overlay.size:
                overlay = overlay.crop((left - x, top - y, right - x, bottom - y))
            under = Image.fromarray(np.ascontiguousarray(frame[target]))
            if solid:
                under = under.convert('RGBA')
            blended = np.asarray(Image.alpha_composite(under, overlay))
            frame[target] = blended[:, :, :3] if solid else blended
        if frame is None:
            frame = self._background(background, t, frame_w, frame_h)
        return frame if frame.shape[2] == 3 else frame[:, :, :3]

    def _background(self, background, t, frame_w, frame_h):
        """
        A copy of the background's frame: RGB, or RGBA when it has a mask. MoviePy's default
        background is a transparent ColorClip: a black image with a mask of zeros.
        """
        background_t = t - background.start
        picture = self._rgb(background.get_frame(background_t))
        if picture.shape[:2] != (frame_h, frame_w):
            raise _Unsupported()
        mask = background.mask
        if mask is None:
            return picture.astype('uint8')  # always a copy
        values = self._alpha(mask, t - mask.start, picture)
        return np.dstack([picture, (values * 255).astype('uint8')])

    @staticmethod
    def _rgb(picture):
        if not isinstance(picture, np.ndarray) or picture.ndim != 3 or picture.shape[2] != 3:
            raise _Unsupported()
        return picture if picture.dtype == np.uint8 else picture.astype('uint8')

    @staticmethod
    def _alpha(mask, clip_t, picture):
        """The mask of a layer as MoviePy turns it into an alpha channel."""
        values = mask.get_frame(clip_t)
        if not isinstance(values, np.ndarray) or values.shape != picture.shape[:2]:
            # MoviePy crops or pads it from the top left corner: rare, left to it.
            raise _Unsupported()
        return values

    def _overlay(self, clip, mask, clip_t, picture):
        values = self._alpha(mask, clip_t, picture)
        cached = self._overlays.get(id(clip))
        if cached is not None and cached[0] is picture and cached[1] is values:
            return cached[2]
        alpha = Image.fromarray((values * 255).astype('uint8')).convert('L')
        overlay = Image.fromarray(picture).convert('RGBA')
        overlay.putalpha(alpha)
        # Only a constant layer returns the very same arrays again; holding them keeps their ids.
        if _constant_image(clip, clip_t) is picture and _constant_image(mask, clip_t) is values:
            self._overlays[id(clip)] = (picture, values, overlay)
        return overlay


def accelerate(clip):
    """
    Installs the fast frame function on ``clip`` and on the composites it is made of (its layers,
    and theirs). Returns ``clip``: the same object, with the same frames. A clip that is not a
    plain CompositeVideoClip is left as it is.

    A composite transformed after it was built (``image_transform``, ``subclipped``,
    ``with_opacity``, an effect) is not plain: MoviePy returns a copy of the same class whose
    frame function is the transform, and nothing inside it can be reached from here. It keeps
    its frames, composed by MoviePy. Whoever transforms a composite and wants it fast calls
    ``accelerate`` on it BEFORE the transform: the transform then reads the fast frames.
    """
    seen, known = set(), {}
    pending = [clip]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if _is_plain_composite(current):
            current.frame_function = _FastFrames(current, known)
        elif not isinstance(current.__dict__.get('frame_function'), _FastFrames):
            continue
        pending.extend(current.clips)
    return clip


def for_encoding(clip):
    """
    ``clip`` as the final encode of a render takes it: the same picture in the file, faster.

    - Its composites get the fast frame function (``accelerate``).
    - It goes without its mask. A CompositeVideoClip always has one, and MoviePy's writer computes
      it for every frame only to send FFmpeg an alpha channel that the render then throws away:
      the file is ``yuv420p`` (FFMPEG_PARAMS), which has no alpha, and FFmpeg converts the three
      colours the same way with or without it.

    ``RENDER_FAST_COMPOSITE=False`` turns both off (MoviePy's own path, as before). If anything
    here fails the clip is returned as it came: the render is slower, never different.
    """
    if not getattr(settings, 'RENDER_FAST_COMPOSITE', True) or not isinstance(clip, VideoClip):
        return clip
    try:
        accelerate(clip)
        return clip.without_mask() if clip.mask is not None else clip
    except Exception as exc:
        logger.warning("render.fast_composite_unavailable error=%s", type(exc).__name__)
        return clip
