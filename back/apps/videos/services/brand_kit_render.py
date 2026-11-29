"""
What a render applies of the project's brand kit («solo lo básico»):

- the subtitles use the kit's ``primary_font`` (if it has one and it can be read; the app's
  font otherwise), ``primary_color`` as the text color when the project keeps the default
  subtitle color (a color the person chose wins) and ``secondary_color`` as the outline,
  thick enough to be seen (KIT_STROKE_RATIO of the size each text is drawn at);
- the kit's ``watermark_logo`` goes over the video in a top corner, small, with its own
  transparency. The plan's watermark (services/watermark.py) is at the bottom right and the
  subtitles never start above 20 % of the height, so the three never meet.

Not applied: ``secondary_font``, ``accent_color`` (the subtitles have no highlight), the
intro and the outro.

A kit is decoration, never a reason to lose a render: a font or a logo that is missing or
cannot be read is logged and left out, and the clip renders with the defaults. What counts
as a change of the video is VideoProject.kit_render_style (models.py).
"""
import contextlib
import logging
import os
import re
import shutil
import tempfile

import numpy as np
from django.conf import settings
from moviepy import CompositeVideoClip, ImageClip
from PIL import Image, ImageFont

logger = logging.getLogger(__name__)

DEFAULT_FONT = 'Montserrat-Bold.ttf'
# The outline of the subtitles with a kit, as a share of the font size (at least 1 px):
# the 1 px of a render without a kit would not show the kit's color.
KIT_STROKE_RATIO = 0.08
# The logo fits a square of this share of the frame's short side, this far from the corner.
LOGO_SIZE_RATIO = 0.12
LOGO_MARGIN_RATIO = 0.03

_HEX = re.compile(r'#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})')


def _color(value):
    """A color the subtitles can draw (``#RGB`` or ``#RRGGBB``), or None."""
    return value.strip() if isinstance(value, str) and _HEX.fullmatch(value.strip()) else None


def project_kit(project):
    """The project's kit, or None: without one, or deleted meanwhile."""
    try:
        return project.brand_kit
    except Exception as exc:  # a kit deleted between the project's read and this one
        logger.warning("render.kit_unavailable project_id=%s error=%s", project.pk, type(exc).__name__)
        return None


def _copy_to(field_file, path):
    """The stored file in ``path`` on this disk (any storage: local or R2)."""
    with field_file.storage.open(field_file.name, 'rb') as source, open(path, 'wb') as target:
        shutil.copyfileobj(source, target)


@contextlib.contextmanager
def kit_font(kit):
    """
    The path of the kit's font on this disk while the subtitles are drawn, or None when the
    kit has none or it cannot be used. A copy of its own per render: the fonts are cached by
    path (subtitle_engine._load_font), and a replaced file may keep its name.
    """
    if kit is None or not kit.primary_font:
        yield None
        return
    work_dir = tempfile.mkdtemp(prefix='kit_font_')
    try:
        path = os.path.join(work_dir, 'font' + (os.path.splitext(kit.primary_font.name)[1] or '.ttf'))
        try:
            _copy_to(kit.primary_font, path)
            ImageFont.truetype(path, 24).getbbox("Ag")
        except Exception as exc:
            logger.warning("render.kit_font_unusable brand_kit_id=%s error=%s", kit.pk, type(exc).__name__)
            path = None
        yield path
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def subtitle_look(project, kit, font_path=None):
    """
    How the subtitles are drawn, as StyleConfig takes it: ``font_path``, ``primary_color``,
    ``stroke_color`` and ``stroke_ratio``. Without a kit, what every render used before.
    """
    look = {
        'font_path': os.path.join(settings.FONTS_DIR, DEFAULT_FONT),
        'primary_color': project.subtitle_color,
    }
    if kit is None:
        return look
    from apps.videos.models import VideoProject, normalize_color

    if font_path:
        look['font_path'] = font_path
    kit_text = _color(kit.primary_color)
    if kit_text and normalize_color(project.subtitle_color) == VideoProject.DEFAULT_SUBTITLE_COLOR:
        look['primary_color'] = kit_text
    look['stroke_color'] = _color(kit.secondary_color) or 'black'
    look['stroke_ratio'] = KIT_STROKE_RATIO
    return look


def load_logo(kit):
    """The kit's logo as an RGBA image, or None when it has none or it cannot be read."""
    if kit is None or not kit.watermark_logo:
        return None
    try:
        with kit.watermark_logo.storage.open(kit.watermark_logo.name, 'rb') as source:
            image = Image.open(source)
            image.load()
        return image.convert('RGBA')
    except Exception as exc:
        logger.warning("render.kit_logo_unusable brand_kit_id=%s error=%s", kit.pk, type(exc).__name__)
        return None


def logo_box(frame_w, frame_h, logo_w, logo_h, corner='top-right'):
    """Where the logo goes: ``(x, y, width, height)``, inside the frame with its margin."""
    short = min(frame_w, frame_h)
    side = max(2, round(short * LOGO_SIZE_RATIO))
    scale = min(side / logo_w, side / logo_h)
    width, height = max(1, round(logo_w * scale)), max(1, round(logo_h * scale))
    margin = round(short * LOGO_MARGIN_RATIO)
    x = margin if corner.endswith('left') else frame_w - width - margin
    return x, margin, width, height


def logo_corner(project):
    """
    Top right, away from the subtitles and from the plan's watermark (bottom right). Top
    left when the camera inset of the «pip» layout is in the top right corner.
    """
    if project.render_layout == 'pip' and project.pip_corner == 'top-right':
        return 'top-left'
    return 'top-right'


def apply_brand_logo(clip, project, kit=None):
    """
    ``clip`` with the logo of the project's kit over it for its whole duration; ``clip``
    itself when there is no logo to draw. Never raises for a bad logo.
    """
    kit = kit if kit is not None else project_kit(project)
    image = load_logo(kit)
    if image is None:
        return clip
    try:
        x, y, width, height = logo_box(clip.w, clip.h, image.width, image.height, logo_corner(project))
        pixels = np.array(image.resize((width, height), Image.LANCZOS))
        logo = ImageClip(pixels, transparent=True).with_duration(clip.duration).with_position((x, y))
        stamped = CompositeVideoClip([clip, logo], size=clip.size).with_duration(clip.duration)
    except Exception as exc:
        logger.warning("render.kit_logo_failed brand_kit_id=%s error=%s", kit.pk, type(exc).__name__)
        return clip
    if clip.audio is not None:
        stamped = stamped.with_audio(clip.audio)
    return stamped
