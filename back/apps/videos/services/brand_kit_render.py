"""
What a render applies of the project's brand kit («solo lo básico»):

- the subtitles use the kit's ``primary_font`` (if it has one and it can be read; the app's
  font otherwise), ``primary_color`` as the text color when the project keeps the default
  subtitle color (a color the person chose wins) and ``secondary_color`` as the outline,
  thick enough to be seen (KIT_STROKE_RATIO of the size each text is drawn at);
- the kit's ``watermark_logo`` goes over the video in a top corner, small, with its own
  transparency. The plan's watermark (services/watermark.py) is at the bottom right and the
  subtitles never start above 20 % of the height, so the three never meet. Under the text
  of the «trending» layout the logo goes below it, inside the video (logo_box).

Not applied: ``secondary_font``, ``accent_color`` (the subtitles have no highlight), the
intro and the outro.

A kit is decoration, never a reason to lose a render: a font or a logo that is missing or
cannot be read is logged and left out, and the clip renders with the defaults. What counts
as a change of the video is VideoProject.kit_render_style (models.py); what a render could
not draw is left out of the style it records (drawn_style).
"""
import contextlib
import io
import logging
import os
import re
import shutil
import tempfile

import numpy as np
from django.conf import settings
from PIL import Image, ImageFont, UnidentifiedImageError

logger = logging.getLogger(__name__)

DEFAULT_FONT = 'Montserrat-Bold.ttf'
# The outline of the subtitles with a kit, as a share of the font size (at least 1 px):
# the 1 px of a render without a kit would not show the kit's color.
KIT_STROKE_RATIO = 0.08
# The logo fits a square of this share of the frame's short side, this far from the corner.
LOGO_SIZE_RATIO = 0.12
LOGO_MARGIN_RATIO = 0.03
# The largest logo a render opens: decoded, an image takes 4 bytes per pixel whatever its
# file weighs (a 13000 x 13000 PNG of 684 KB took 1.5 GB of a worker). The upload refuses
# a larger one too (BrandKitSerializer.validate_watermark_logo).
LOGO_MAX_SIDE = 4096
LOGO_MAX_PIXELS = 16_000_000
# Two colors closer than this (largest difference of a channel, 0-255) read as one: the
# outline of the subtitles then goes black or white, whichever the text is far from.
MIN_OUTLINE_CONTRAST = 48

_HEX = re.compile(r'#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})')


def _color(value):
    """A color the subtitles can draw (``#RGB`` or ``#RRGGBB``), or None."""
    return value.strip() if isinstance(value, str) and _HEX.fullmatch(value.strip()) else None


def project_kit(project):
    """The project's kit, or None: without one, or deleted meanwhile."""
    return project.current_brand_kit()


def _not_drawn(project, name):
    """Notes on ``project`` (this render's instance) that the kit's ``name`` could not be drawn."""
    if project is not None:
        project.__dict__.setdefault('_kit_not_drawn', set()).add(name)


def drawn_style(project):
    """
    The style a render that used ``project`` records with its file (VideoClip.rendered_style):
    the project's, without the font or the logo of the kit that the storage did not give this
    time (the clip then reads ``style_outdated``, and another render draws it). One that can
    never be drawn was marked on the kit (_mark_unusable) and is not in the project's style
    any more, so the clip is the saved style.
    """
    style = project.render_style()
    for name in project.__dict__.get('_kit_not_drawn', ()):
        style[name] = ''
    return style


class _Unusable(Exception):
    """The stored file, read whole, can never be drawn: the only reason a kit is marked (_mark_unusable)."""


def _reraise_time_limit(exc):
    """A render that ran out of time is not a verdict on a file, and must stop: never swallowed."""
    from celery.exceptions import SoftTimeLimitExceeded, TimeLimitExceeded

    if isinstance(exc, (SoftTimeLimitExceeded, TimeLimitExceeded)):
        raise exc


def _mark_unusable(kit, flag, field_file):
    """
    The stored file can never be drawn: the kit says so (``font_unusable`` / ``logo_unusable``)
    until it is uploaded again. From then on it is not part of the style of its projects
    (VideoProject.kit_render_style), so no clip is outdated for an asset no render can give
    it, and nobody pays a render again to get it. Only while the kit still has that file.

    A mark only goes away with a new upload, so it is only set on what is certain whatever
    the worker, the disk or the storage are doing (_Unusable): a logo over the size cap by
    its header, a whole file PIL does not know as an image or cannot decode, a whole file
    that does not start as a font. Anything else (a file that is not there, which is also what a worker without the
    media mount sees; a read cut short; no disk; no memory) leaves the kit as it was.
    """
    from apps.videos.models import BrandKit

    setattr(kit, flag, True)
    field = 'primary_font' if flag == 'font_unusable' else 'watermark_logo'
    try:
        BrandKit.objects.filter(pk=kit.pk, **{field: field_file.name}).update(**{flag: True})
    except Exception as exc:
        logger.warning("render.kit_flag_not_saved brand_kit_id=%s error=%s", kit.pk, type(exc).__name__)


_FONT_MAGIC = (b'\x00\x01\x00\x00', b'OTTO', b'true', b'ttcf', b'wOFF', b'wOF2')


def _starts_as_a_font(path):
    """True when the file begins as a TrueType, OpenType, collection or WOFF font does."""
    with open(path, 'rb') as source:
        return source.read(4) in _FONT_MAGIC


def _read_whole(field_file):
    """Every byte of the stored file, checked against the size the storage says it has (ValueError if not)."""
    with field_file.storage.open(field_file.name, 'rb') as source:
        data = source.read()
    if len(data) != field_file.storage.size(field_file.name):
        raise ValueError("incomplete read")
    return data


@contextlib.contextmanager
def kit_font(kit, project=None):
    """
    The path of the kit's font on this disk while the subtitles are drawn, or None when the
    kit has none or it cannot be used. A copy of its own per render: the fonts are cached by
    path (subtitle_engine._load_font).

    A font that could not be drawn this time is noted on ``project`` (drawn_style); the kit
    is only marked when the whole file is on this disk and is not a font.
    """
    if kit is None or not kit.primary_font or kit.font_unusable:
        yield None
        return
    work_dir = None
    path = None
    try:
        try:
            work_dir = tempfile.mkdtemp(prefix='kit_font_')
            path = os.path.join(work_dir, 'font' + (os.path.splitext(kit.primary_font.name)[1] or '.ttf'))
            with open(path, 'wb') as target:
                target.write(_read_whole(kit.primary_font))
            whole = os.path.getsize(path) == kit.primary_font.storage.size(kit.primary_font.name)
            try:
                ImageFont.truetype(path, 24).getbbox("Ag")
            except OSError as exc:
                # FreeType raises the same for a file that is not a font and for a worker out
                # of file descriptors. Only a whole file that does not even start as a font
                # is one for certain.
                if whole and not _starts_as_a_font(path):
                    raise _Unusable(type(exc).__name__) from exc
                raise
        except _Unusable as exc:
            logger.warning("render.kit_font_unusable brand_kit_id=%s error=%s", kit.pk, exc)
            _mark_unusable(kit, 'font_unusable', kit.primary_font)
            path = None
        except Exception as exc:
            _reraise_time_limit(exc)
            # Not drawn this time: the clip says it lacks the font, and a later render gives it.
            logger.warning("render.kit_font_unavailable brand_kit_id=%s error=%s", kit.pk, type(exc).__name__)
            _not_drawn(project, 'kit_font')
            path = None
        yield path
    finally:
        if work_dir:
            shutil.rmtree(work_dir, ignore_errors=True)


def _rgb(color):
    color = color.lstrip('#')
    if len(color) == 3:
        color = ''.join(char * 2 for char in color)
    return tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))


def readable_outline(text_color, outline_color):
    """
    ``outline_color``, unless the text would not stand out from it (the same color, or one
    very close): then black under a light text and white under a dark one. A text color that
    is not hexadecimal (a color name of an old project) keeps the outline as it is.
    """
    text, outline = _color(text_color), _color(outline_color)
    if not text or not outline:
        return outline_color
    text_rgb, outline_rgb = _rgb(text), _rgb(outline)
    if max(abs(a - b) for a, b in zip(text_rgb, outline_rgb)) >= MIN_OUTLINE_CONTRAST:
        return outline_color
    luminance = 0.299 * text_rgb[0] + 0.587 * text_rgb[1] + 0.114 * text_rgb[2]
    return '#000000' if luminance >= 128 else '#FFFFFF'


def subtitles_top(project, kit, frame_size, y_position_percent):
    """
    Where the block of subtitles starts, as a share of the height: the position the project
    chose, or just below the logo when the logo is in their way. That only happens with the
    text of the «trending» layout, which sends the logo down into the video (logo_inset), and
    the subtitles on top: they start under the square the logo may take, so neither covers
    the other. fit_subtitle gets the room that is left, as for any position.
    """
    if kit is None or not kit.watermark_logo or kit.logo_unusable or not frame_size:
        return y_position_percent
    frame_w, frame_h = frame_size
    _inset_x, inset_y = logo_inset(project, frame_w, frame_h)
    if not inset_y:
        return y_position_percent
    short = min(frame_w, frame_h)
    below_logo = inset_y + round(short * LOGO_MARGIN_RATIO) * 2 + round(short * LOGO_SIZE_RATIO)
    return max(y_position_percent, min(below_logo / frame_h, 1.0))


def subtitle_look(project, kit, font_path=None, y_position_percent=None, frame_size=None):
    """
    How the subtitles are drawn, as StyleConfig takes it: ``font_path``, ``primary_color``,
    ``stroke_color`` and ``stroke_ratio``, and ``y_position_percent`` when it is given (the
    position the project chose, moved below the logo if it must: subtitles_top). Without a
    kit, what every render used before.
    """
    look = {
        'font_path': os.path.join(settings.FONTS_DIR, DEFAULT_FONT),
        'primary_color': project.subtitle_color,
    }
    if y_position_percent is not None:
        look['y_position_percent'] = subtitles_top(project, kit, frame_size, y_position_percent)
    if kit is None:
        return look
    from apps.videos.models import VideoProject, normalize_color

    if font_path:
        look['font_path'] = font_path
    kit_text = _color(kit.primary_color)
    if kit_text and normalize_color(project.subtitle_color) == VideoProject.DEFAULT_SUBTITLE_COLOR:
        look['primary_color'] = kit_text
    look['stroke_color'] = readable_outline(look['primary_color'], _color(kit.secondary_color) or '#000000')
    look['stroke_ratio'] = KIT_STROKE_RATIO
    return look


def logo_too_large(width, height):
    """True for an image a render must not decode (LOGO_MAX_SIDE, LOGO_MAX_PIXELS)."""
    return width > LOGO_MAX_SIDE or height > LOGO_MAX_SIDE or width * height > LOGO_MAX_PIXELS


def _as_rgba(image):
    """``image`` as RGBA. A 16-bit one (a grayscale PNG) is scaled to 8 bits first: Pillow clips it to white."""
    if image.mode.startswith('I') or image.mode == 'F':
        values = np.asarray(image).astype(np.float64)
        top = values.max() if values.size else 0
        if top > 255:
            values = values * (255.0 / 65535.0)
        image = Image.fromarray(np.clip(values, 0, 255).astype(np.uint8), 'L')
    return image.convert('RGBA')


def load_logo(kit, project=None):
    """
    The kit's logo as an RGBA image, or None when it has none or it cannot be used (noted on
    ``project``: drawn_style). The size is read from the header before any pixel is decoded.
    """
    if kit is None or not kit.watermark_logo or kit.logo_unusable:
        return None
    try:
        data = _read_whole(kit.watermark_logo)
        try:
            image = Image.open(io.BytesIO(data))
        except UnidentifiedImageError as exc:  # the whole file, and not an image
            raise _Unusable(type(exc).__name__) from exc
        if logo_too_large(*image.size):
            raise _Unusable("too_large")
        try:
            image.load()
        except MemoryError:
            raise  # this worker, this time
        except Exception as exc:
            _reraise_time_limit(exc)
            # Every byte of the file is in memory (_read_whole) and it does not decode: a valid
            # header over pixel data cut short or corrupt. It never will.
            raise _Unusable(type(exc).__name__) from exc
        return _as_rgba(image)
    except _Unusable as exc:
        logger.warning("render.kit_logo_unusable brand_kit_id=%s error=%s", kit.pk, exc)
        _mark_unusable(kit, 'logo_unusable', kit.watermark_logo)
        return None
    except Exception as exc:
        _reraise_time_limit(exc)
        # Not drawn this time: the clip says it lacks the logo, and a later render gives it.
        logger.warning("render.kit_logo_unavailable brand_kit_id=%s error=%s", kit.pk, type(exc).__name__)
        _not_drawn(project, 'kit_logo')
        return None


def logo_box(frame_w, frame_h, logo_w, logo_h, corner='top-right', inset=(0, 0)):
    """
    Where the logo goes: ``(x, y, width, height)``, inside the frame with its margin.
    ``inset`` (x, y) is what the layout already takes from the side and from the top.
    """
    short = min(frame_w, frame_h)
    side = max(2, round(short * LOGO_SIZE_RATIO))
    scale = min(side / logo_w, side / logo_h)
    width, height = max(1, round(logo_w * scale)), max(1, round(logo_h * scale))
    margin = round(short * LOGO_MARGIN_RATIO)
    x = inset[0] + margin if corner.endswith('left') else frame_w - inset[0] - width - margin
    return x, inset[1] + margin, width, height


def logo_corner(project):
    """
    Top right, away from the subtitles and from the plan's watermark (bottom right). Top
    left when the camera inset of the «pip» layout is in the top right corner.
    """
    if project.render_layout == 'pip' and project.pip_corner == 'top-right':
        return 'top-left'
    return 'top-right'


def logo_inset(project, frame_w, frame_h):
    """
    What the layout takes from the side and the top before the logo: with the text of the
    «trending» layout, its border and its text band, so the logo goes below the text, inside
    the video. Nothing otherwise.
    """
    if project.render_layout != 'trending' or not str(project.trending_text or '').strip():
        return 0, 0
    from apps.videos.services.layouts.trending import trending_geometry

    border, band_h, _inner_w, _inner_h = trending_geometry(frame_w, frame_h, True)
    return border, border + band_h


def _fast(clip):
    """
    ``clip`` with its composites accelerated (fast_composite.accelerate), before the logo is
    stamped on it. The stamp is a transform of the frame: MoviePy returns a copy whose frames
    are the transform, and the final encode (for_encoding) cannot reach the composite under it
    any more, so the subtitles and the layout below the logo would be composed the slow way.
    Accelerated first, the transform reads the fast frames: the same pixels. Off with
    ``RENDER_FAST_COMPOSITE=False``, like the rest; never the reason a logo is not drawn.
    """
    if not getattr(settings, 'RENDER_FAST_COMPOSITE', True):
        return clip
    try:
        from apps.videos.services.fast_composite import accelerate

        return accelerate(clip)
    except Exception as exc:
        _reraise_time_limit(exc)
        logger.warning("render.fast_composite_unavailable error=%s", type(exc).__name__)
        return clip


def apply_brand_logo(clip, project, kit=None):
    """
    ``clip`` with the logo of the project's kit over it for its whole duration; ``clip``
    itself when there is no logo to draw. Never raises for a bad logo.

    Only the logo's box of each frame is blended (a transform of the frame): composing a
    whole frame for an image this small cost more than half of a short render.
    """
    kit = kit if kit is not None else project_kit(project)
    image = load_logo(kit, project)
    if image is None:
        return clip
    try:
        x, y, width, height = logo_box(
            clip.w, clip.h, image.width, image.height, logo_corner(project), logo_inset(project, clip.w, clip.h),
        )
        pixels = np.asarray(image.resize((width, height), Image.LANCZOS))
        if x < 0 or y < 0 or x + width > clip.w or y + height > clip.h:
            raise ValueError("logo outside the frame")
        alpha = pixels[..., 3:4].astype(np.float32) / 255.0
        premultiplied = pixels[..., :3].astype(np.float32) * alpha
        rest = 1.0 - alpha

        def stamp(frame):
            stamped = np.array(frame[..., :3], dtype=np.uint8)  # a copy: the source frame may be shared
            box = stamped[y:y + height, x:x + width].astype(np.float32)
            stamped[y:y + height, x:x + width] = (box * rest + premultiplied + 0.5).astype(np.uint8)
            return stamped

        return _fast(clip).image_transform(stamp)
    except Exception as exc:
        _reraise_time_limit(exc)
        logger.warning("render.kit_logo_failed brand_kit_id=%s error=%s", kit.pk, type(exc).__name__)
        _not_drawn(project, 'kit_logo')
        return clip
