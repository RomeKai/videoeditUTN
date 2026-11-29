"""
The brand kit in the render («solo lo básico»).

Until now the kit was saved with the project and no render read it. Now:

- the subtitles are drawn with the kit's font and colors: the text in ``primary_color`` when the
  project keeps the default subtitle color (a color the person chose wins), the outline in
  ``secondary_color``, and they stay inside the frame with that font (fit_subtitle);
- the kit's logo goes over every render in a top corner, small, with its transparency, away
  from the subtitles and from the plan's watermark;
- a kit that changes one of those is a change of style: the clips read ``style_outdated`` and a
  rerender with it is charged like any other. A kit that changes none of them (another name,
  accent, intro...) is still free and still refused as a render;
- a kit or a file that is gone never breaks a render.

Frames are drawn by the real engine (RenderEngine._with_subtitles, SubtitleEngine, MoviePy)
over a flat background, and checked pixel by pixel.
"""
import io
import os
import shutil
import tempfile
from decimal import Decimal
from unittest.mock import patch

import numpy as np
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse
from moviepy import ColorClip
from PIL import Image, ImageDraw
from rest_framework.test import APITestCase

from apps.payments.models import SubscriptionPlan, Transaction
from apps.users.models import Workspace
from apps.videos.models import BrandKit, VideoClip, VideoProject
from apps.videos.services import brand_kit_render
from apps.videos.services.brand_kit_render import LOGO_MARGIN_RATIO, LOGO_SIZE_RATIO, apply_brand_logo, logo_box
from apps.videos.services.render_engine import RenderEngine
from apps.videos.services.subtitle_engine import SAFE_BOTTOM_RATIO, SAFE_TOP_RATIO, SAFE_WIDTH_RATIO
from apps.videos.services.watermark import (
    WATERMARK_MARGIN_RATIO, WATERMARK_WIDTH_RATIO, apply_watermark,
)
from apps.videos.tasks import render_clip_task
from apps.videos.tests.fakes import CapturedTaskFailures
from apps.videos.tests.test_clip_actions import DONE, RESERVED, ClipActionsHarness, project_url
from apps.videos.tests.test_render_clip_claims import ClaimHarness

User = get_user_model()

KIT_FONT = os.path.join(settings.FONTS_DIR, "Roboto-Black.ttf")  # not the app's Montserrat
BACKGROUND = (40, 60, 80)
MAGENTA, CYAN, GREEN = "#FF00FF", "#00FFFF", "#00FF00"
LOGO_RED = (255, 0, 0)


def rgb(color):
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


def logo_png(size=(200, 100)):
    """A red disc on a transparent canvas: the corners of the image have alpha 0."""
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(image).ellipse((0, 0, size[0] - 1, size[1] - 1), fill=(*LOGO_RED, 255))
    data = io.BytesIO()
    image.save(data, format="PNG")
    return data.getvalue()


def count(frame, color, tolerance=12):
    """How many pixels of ``frame`` are ``color`` (within ``tolerance`` per channel)."""
    return int((np.abs(frame.astype(int) - np.array(color)).max(axis=2) <= tolerance).sum())


def ink_box(frame):
    """The bounding box (left, top, right, bottom) of everything that is not the background."""
    drawn = np.abs(frame.astype(int) - np.array(BACKGROUND)).max(axis=2) > 12
    rows, columns = np.where(drawn.any(axis=1))[0], np.where(drawn.any(axis=0))[0]
    return int(columns[0]), int(rows[0]), int(columns[-1]), int(rows[-1])


class KitRenderHarness(TestCase):
    def setUp(self):
        media = tempfile.mkdtemp(prefix="kit-render-")
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        media_settings = override_settings(MEDIA_ROOT=media)
        media_settings.enable()
        self.addCleanup(media_settings.disable)
        self.user = User.objects.create_user(username="marca", email="marca@test.com", password="pw")
        self.workspace = Workspace.objects.create(name="Marca", owner=self.user)

    def kit(self, font=True, logo=True, **fields):
        fields = {"primary_color": MAGENTA, "secondary_color": CYAN, "accent_color": GREEN, **fields}
        kit = BrandKit.objects.create(workspace=self.workspace, user=self.user, name="Marca", **fields)
        if font:
            with open(KIT_FONT, "rb") as source:
                kit.primary_font.save("marca.ttf", ContentFile(source.read()), save=False)
        if logo:
            kit.watermark_logo.save("logo.png", ContentFile(logo_png()), save=False)
        kit.save()
        return kit

    def project(self, kit=None, text="Hola mundo", **fields):
        project = VideoProject.objects.create(
            workspace=self.workspace, uploaded_by=self.user, title="Con kit", brand_kit=kit,
            source_file="videos/raw/source.mp4", subtitle_words_per_segment=10,
            transcript_data=[{"text": text, "start": 0.0, "end": 2.0}], **fields,
        )
        clip = VideoClip.objects.create(project=project, title="c", start_time=0, end_time=2)
        return project, clip

    def frame(self, project, clip, size=(406, 720), watermark=False):
        """One frame as RenderEngine.compose_clip draws it over the layout: subtitles, logo, plan watermark."""
        base = ColorClip(size=size, color=BACKGROUND, duration=2)
        kit = brand_kit_render.project_kit(project)
        composed = apply_brand_logo(RenderEngine._with_subtitles(project, clip, base, kit), project, kit)
        if watermark:
            composed = apply_watermark(composed)
        return composed.get_frame(0.5)


class KitSubtitlesTests(KitRenderHarness):
    def test_the_subtitles_take_the_colors_of_the_kit(self):
        without = self.frame(*self.project())
        with_kit = self.frame(*self.project(self.kit(logo=False)))

        # Before: yellow text, whatever the kit.
        self.assertGreater(count(without, rgb("#FFFF00")), 200)
        self.assertEqual((count(without, rgb(MAGENTA)), count(without, rgb(CYAN))), (0, 0))
        # The text in the kit's primary color, its outline in the secondary one.
        self.assertGreater(count(with_kit, rgb(MAGENTA)), 200)
        self.assertGreater(count(with_kit, rgb(CYAN)), 200)
        self.assertEqual(count(with_kit, rgb("#FFFF00")), 0)
        self.assertEqual(count(with_kit, rgb(GREEN)), 0)  # the accent is not applied: no highlight

    def test_a_subtitle_color_the_person_chose_wins_over_the_kit(self):
        frame = self.frame(*self.project(self.kit(logo=False), subtitle_color="#ff8800"))

        self.assertGreater(count(frame, rgb("#FF8800")), 200)
        self.assertEqual(count(frame, rgb(MAGENTA)), 0)
        self.assertGreater(count(frame, rgb(CYAN)), 200)  # the outline is still the kit's

    def test_the_subtitles_are_drawn_with_the_font_of_the_kit(self):
        text = "Ágil yogur"
        default_font = self.frame(*self.project(self.kit(font=False, logo=False), text=text))
        kit_font = self.frame(*self.project(self.kit(logo=False), text=text))

        self.assertGreater(count(kit_font, rgb(MAGENTA)), 200)
        self.assertFalse(np.array_equal(default_font, kit_font))
        # The same glyphs as the kit's own file draws them: Roboto Black is wider than Montserrat.
        self.assertNotEqual(ink_box(default_font), ink_box(kit_font))

    def test_with_the_font_of_the_kit_the_text_stays_inside_the_frame(self):
        """fit_subtitle measures with the kit's font and its outline: nothing leaves the safe box."""
        kit = self.kit(logo=False)
        texts = ("internacionalización, responsabilidades", "¿Qué pasaría si todas las personas compartieran sus conocimientos?")
        for aspect, size in (("9:16", (406, 720)), ("1:1", (720, 720)), ("16:9", (1280, 720)), ("9:16", (608, 1080))):
            for subtitle_size in ("small", "large"):
                for text in texts:
                    with self.subTest(aspect=aspect, size=size, subtitle_size=subtitle_size, text=text[:12]):
                        project, clip = self.project(kit, text=text, subtitle_size=subtitle_size)
                        left, top, right, bottom = ink_box(self.frame(project, clip, size=size))
                        width, height = size
                        margin = width * (1 - SAFE_WIDTH_RATIO) / 2
                        self.assertGreaterEqual(left, margin - 1)
                        self.assertLessEqual(right, width - margin + 1)
                        self.assertGreaterEqual(top, height * SAFE_TOP_RATIO - 1)
                        self.assertLessEqual(bottom, height * SAFE_BOTTOM_RATIO + 1)

    def test_without_a_kit_the_frame_is_the_one_of_before(self):
        project, clip = self.project()
        base = ColorClip(size=(406, 720), color=BACKGROUND, duration=2)
        from apps.videos.services.subtitle_engine import StyleConfig, SubtitleEngine

        before = SubtitleEngine(StyleConfig(
            font_path=os.path.join(settings.FONTS_DIR, "Montserrat-Bold.ttf"), font_size_percent=0.06,
            primary_color=project.subtitle_color, y_position_percent=0.85,
        )).add_subtitles(base, [{"text": "Hola mundo", "start": 0.0, "end": 2.0}]).get_frame(0.5)

        self.assertTrue(np.array_equal(self.frame(project, clip), before))

    def test_a_font_that_cannot_be_read_falls_back_to_the_default_one(self):
        expected = self.frame(*self.project(self.kit(font=False, logo=False)))
        for broken in ("not a font", None):
            with self.subTest(broken=broken):
                kit = self.kit(logo=False)
                path = kit.primary_font.path
                os.remove(path)
                if broken:
                    with open(path, "w") as target:
                        target.write(broken)
                with self.assertLogs("apps.videos.services.brand_kit_render", level="WARNING") as logs:
                    frame = self.frame(*self.project(kit))
                # A whole file that is not a font is one for good; one that is not there may be a worker without the media.
                event = "render.kit_font_unusable" if broken else "render.kit_font_unavailable"
                self.assertTrue(any(event in line for line in logs.output), logs.output)
                self.assertTrue(np.array_equal(frame, expected))  # the kit's colors, the app's font
                kit.refresh_from_db()
                self.assertEqual(kit.font_unusable, bool(broken))  # the kit says so until the font is uploaded again

    def test_an_outline_of_the_color_of_the_text_becomes_one_that_shows_it(self):
        """Review of #230: a kit with the same text and background color drew blobs nobody could read."""
        light = self.frame(*self.project(self.kit(font=False, logo=False, primary_color="#FFFFFF", secondary_color="#FAFAFA")))
        dark = self.frame(*self.project(self.kit(font=False, logo=False, primary_color="#101010", secondary_color="#101010")))

        self.assertGreater(count(light, (255, 255, 255)), 200)
        self.assertGreater(count(light, (0, 0, 0)), 200)  # a black outline under the light text
        self.assertGreater(count(dark, (16, 16, 16)), 200)
        self.assertGreater(count(dark, (255, 255, 255)), 200)  # a white one under the dark text
        for text, outline, expected in (
            ("#FFFFFF", "#000000", "#000000"), (MAGENTA, CYAN, CYAN), ("#FF8800", "#FF8810", "#000000"),
            ("#203040", "#102030", "#FFFFFF"), ("yellow", "#FFFF00", "#FFFF00"),
        ):
            self.assertEqual(brand_kit_render.readable_outline(text, outline), expected, (text, outline))

    def test_a_color_that_is_not_one_is_left_out(self):
        kit = self.kit(font=False, logo=False, primary_color="nope", secondary_color="")

        frame = self.frame(*self.project(kit))

        self.assertGreater(count(frame, rgb("#FFFF00")), 200)  # the project's color, a black outline


class KitLogoTests(KitRenderHarness):
    def test_the_logo_goes_in_the_top_right_corner_small_and_with_its_transparency(self):
        for size in ((406, 720), (720, 720), (1280, 720), (1080, 1920)):
            with self.subTest(size=size):
                project, clip = self.project(self.kit(font=False), add_subtitles=False)
                width, height = size
                frame = self.frame(project, clip, size=size)

                short = min(size)
                x, y, w, h = logo_box(width, height, 200, 100)
                margin = round(short * LOGO_MARGIN_RATIO)
                self.assertEqual((x + w, y), (width - margin, margin))
                self.assertEqual(w, round(short * LOGO_SIZE_RATIO))  # 12 % of the short side, its ratio kept
                self.assertEqual(h, round(w / 2))
                # The disc is there...
                self.assertEqual(tuple(frame[y + h // 2, x + w // 2]), LOGO_RED)
                # ...and the transparent corners of the image show the video.
                for corner in ((y, x), (y, x + w - 1), (y + h - 1, x), (y + h - 1, x + w - 1)):
                    self.assertEqual(tuple(frame[corner]), BACKGROUND)
                # Nothing else changed: everything drawn is inside the logo's box.
                self.assertEqual(count(frame, LOGO_RED, tolerance=60), count(frame[y:y + h, x:x + w], LOGO_RED, tolerance=60))
                left, top, right, bottom = ink_box(frame)
                self.assertTrue(x <= left and right < x + w and y <= top and bottom < y + h)

    def test_without_a_kit_or_without_a_logo_nothing_is_drawn(self):
        for kit in (None, self.kit(font=False, logo=False)):
            project, clip = self.project(kit, add_subtitles=False)
            base = ColorClip(size=(406, 720), color=BACKGROUND, duration=2)

            self.assertIs(apply_brand_logo(base, project), base)

    def test_the_logo_the_subtitles_and_the_plan_watermark_never_meet(self):
        kit = self.kit()
        for size in ((406, 720), (720, 720), (1280, 720)):
            for position in ("top", "center", "bottom"):
                with self.subTest(size=size, position=position):
                    width, height = size
                    project, clip = self.project(
                        kit, subtitle_position=position, subtitle_size="large",
                        text="¿Qué pasaría si todas las personas compartieran sus conocimientos?",
                    )
                    x, y, w, h = logo_box(width, height, 200, 100)
                    frame = self.frame(project, clip, size=size, watermark=True)
                    # The logo is whole: no subtitle over it.
                    self.assertEqual(tuple(frame[y + h // 2, x + w // 2]), LOGO_RED)
                    self.assertEqual(count(frame[y:y + h, x:x + w], rgb(MAGENTA)) + count(frame[y:y + h, x:x + w], rgb(CYAN)), 0)
                    # The subtitles start below it.
                    subtitles = np.where((np.abs(frame.astype(int) - np.array(rgb(MAGENTA))).max(axis=2) <= 12).any(axis=1))[0]
                    self.assertGreater(int(subtitles[0]), y + h)
                    # The plan's watermark is in the bottom right corner: another corner.
                    mark_w = round(width * WATERMARK_WIDTH_RATIO)
                    mark_left = width - mark_w - round(width * WATERMARK_MARGIN_RATIO)
                    without_mark = self.frame(project, clip, size=size)
                    changed = np.where((frame != without_mark).any(axis=2))
                    self.assertGreater(len(changed[0]), 0)
                    self.assertGreaterEqual(int(changed[1].min()), mark_left)
                    self.assertGreater(int(changed[0].min()), height // 2)
                    self.assertGreater(int(changed[0].min()), y + h)

    def test_the_camera_inset_in_the_top_right_corner_moves_the_logo_to_the_left(self):
        project, clip = self.project(self.kit(font=False), add_subtitles=False, render_layout="pip", pip_corner="top-right")

        frame = self.frame(project, clip)

        x, y, w, h = logo_box(406, 720, 200, 100, "top-left")
        self.assertEqual(x, round(406 * LOGO_MARGIN_RATIO))
        self.assertEqual(tuple(frame[y + h // 2, x + w // 2]), LOGO_RED)

    def test_a_huge_logo_is_never_decoded(self):
        """
        Review of #230: a 13000 x 13000 PNG of 684 KB passed the 2 MB cap and took 1.5 GB of the
        worker for each clip. Its size is read from the header, and it is left out.
        """
        kit = self.kit(font=False)
        huge = io.BytesIO()
        Image.new("L", (brand_kit_render.LOGO_MAX_SIDE + 1, 64)).save(huge, format="PNG")
        with open(kit.watermark_logo.path, "wb") as target:
            target.write(huge.getvalue())
        project, clip = self.project(kit, add_subtitles=False)

        with patch("PIL.ImageFile.ImageFile.load") as decode, \
                self.assertLogs("apps.videos.services.brand_kit_render", level="WARNING") as logs:
            frame = self.frame(project, clip)

        decode.assert_not_called()
        self.assertTrue(any("render.kit_logo_unusable" in line and "too_large" in line for line in logs.output))
        self.assertEqual(count(frame, BACKGROUND, tolerance=0), 406 * 720)
        self.assertEqual(brand_kit_render.drawn_style(project)["kit_logo"], "")
        kit.refresh_from_db()
        self.assertTrue(kit.logo_unusable)
        for width, height, refused in ((4096, 3906, False), (4097, 10, True), (10, 4097, True), (4096, 4096, True)):
            self.assertIs(brand_kit_render.logo_too_large(width, height), refused, (width, height))

    def test_under_the_text_of_the_trending_layout_the_logo_goes_below_it(self):
        """
        Review of #230: the logo covered the end of the text (720 x 1280: text x 67-654, y 80-122;
        logo x 612-698, y 22-108). The real «trending» layout, with its text, and the logo.
        """
        from apps.videos.services.layouts import get_layout_strategy
        from apps.videos.services.layouts.trending import trending_geometry

        text = "ESTO ES UN TEXTO LARGO DE TENDENCIA QUE OCUPA TODO EL ANCHO"
        for size in ((406, 720), (720, 720), (1280, 720)):
            with self.subTest(size=size):
                width, height = size
                project, clip = self.project(
                    self.kit(font=False), add_subtitles=False, render_layout="trending", trending_text=text,
                )
                source = ColorClip(size=(640, 360), color=BACKGROUND, duration=2)
                layout = get_layout_strategy(
                    "trending", width, height, use_facetracking=False, static=True, layout_options=project.layout_options(),
                ).apply(source)
                plain = layout.get_frame(0.5)
                frame = apply_brand_logo(layout, project).get_frame(0.5)

                border, band_h, inner_w, _inner_h = trending_geometry(width, height, True)
                x, y, w, h = logo_box(width, height, 200, 100, "top-right", brand_kit_render.logo_inset(project, width, height))
                # Below the band of the text and inside the video.
                self.assertGreaterEqual(y, border + band_h)
                self.assertLessEqual(x + w, border + inner_w)
                self.assertEqual(tuple(frame[y + h // 2, x + w // 2]), LOGO_RED)
                # The band of the text is exactly as the layout drew it, and so is everything outside the logo.
                band = slice(0, border + band_h)
                self.assertGreater(count(plain[band], (255, 255, 255)), 50)  # the text is there
                self.assertTrue(np.array_equal(frame[band], plain[band]))
                outside = np.ones(frame.shape[:2], dtype=bool)
                outside[y:y + h, x:x + w] = False
                self.assertTrue(np.array_equal(frame[outside], plain[outside]))
        # Without text there is no band: the corner of the frame, as in any layout.
        no_text, _clip = self.project(None, render_layout="trending")
        self.assertEqual(brand_kit_render.logo_inset(no_text, 406, 720), (0, 0))

    def test_a_16_bit_grayscale_logo_keeps_its_grays(self):
        """Review of #230: Pillow clips a 16-bit image to white when it converts it; the logo was a white box."""
        kit = self.kit(font=False)
        values = np.zeros((100, 200), dtype=np.uint16)
        values[:, :100], values[:, 100:] = 16384, 49152  # a dark half and a light half
        data = io.BytesIO()
        Image.fromarray(values).save(data, format="PNG")
        with open(kit.watermark_logo.path, "wb") as target:
            target.write(data.getvalue())
        project, clip = self.project(kit, add_subtitles=False)

        frame = self.frame(project, clip)

        x, y, w, h = logo_box(406, 720, 200, 100)
        dark, light = frame[y + h // 2, x + w // 4], frame[y + h // 2, x + 3 * w // 4]
        self.assertTrue(all(abs(int(v) - 64) <= 3 for v in dark), dark)
        self.assertTrue(all(abs(int(v) - 191) <= 3 for v in light), light)

    def test_the_logo_is_blended_on_its_box_only_and_the_audio_stays(self):
        """Review of #230: a full-frame composition for an 86 px image took a 3 s render from 3.4 s to 5.5 s."""
        from moviepy import AudioClip, CompositeVideoClip

        project, clip = self.project(self.kit(font=False), add_subtitles=False)
        base = ColorClip(size=(406, 720), color=BACKGROUND, duration=2)
        base = base.with_audio(AudioClip(lambda t: 0 * t, duration=2, fps=44100))

        stamped = apply_brand_logo(base, project)

        self.assertNotIsInstance(stamped, CompositeVideoClip)
        self.assertIsNotNone(stamped.audio)
        self.assertEqual((stamped.size, stamped.duration), (base.size, base.duration))
        # The source frame is not written over: another reader of the clip gets it clean.
        self.assertEqual(count(base.get_frame(0.5), BACKGROUND, tolerance=0), 406 * 720)

    def test_the_logo_is_in_the_file_with_the_fast_compositing_on_and_off(self):
        """
        The review of #235: stamped on the composite of the subtitles, the logo was a transform
        the fast path dropped, and the file came out without it while the clip said it had it.
        The frames the encoder gets (for_encoding), with the plan's watermark around the logo
        and without, with subtitles and without (the logo over the layout's own composite).
        """
        from moviepy import CompositeVideoClip

        from apps.videos.services import fast_composite
        from apps.videos.services.fast_composite import for_encoding

        kit = self.kit()
        size = (406, 720)
        x, y, w, h = logo_box(*size, 200, 100)

        def encoded(project, clip, fast, watermark, layered):
            base = ColorClip(size=size, color=BACKGROUND, duration=2)
            if layered:  # a layout made of panes: a composite of its own under the logo
                pane = ColorClip(size=(100, 100), color=(10, 200, 10), duration=2).with_position((20, 300))
                base = CompositeVideoClip([base, pane], size=size)
            with override_settings(RENDER_FAST_COMPOSITE=fast):
                composed = apply_brand_logo(RenderEngine._with_subtitles(project, clip, base, kit), project, kit)
                export = for_encoding(apply_watermark(composed) if watermark else composed)
                return [export.get_frame(t) for t in (0.0, 0.5, 1.5)]

        for subtitles in (True, False):
            for watermark in (True, False):
                for layered in (True, False):
                    with self.subTest(subtitles=subtitles, watermark=watermark, layered=layered):
                        project, clip = self.project(kit, add_subtitles=subtitles)
                        slow = encoded(project, clip, False, watermark, layered)
                        fast = encoded(project, clip, True, watermark, layered)
                        for expected, frame in zip(slow, fast):
                            # The logo is there, whole, with its transparent corners...
                            self.assertEqual(tuple(frame[y + h // 2, x + w // 2]), LOGO_RED)
                            self.assertEqual(tuple(frame[y, x]), BACKGROUND)
                            self.assertEqual(count(frame[y:y + h, x:x + w], LOGO_RED), count(expected[y:y + h, x:x + w], LOGO_RED))
                            # ...and the whole frame is the one MoviePy composes.
                            self.assertTrue(np.array_equal(expected[..., :3], frame[..., :3]))
                        if subtitles:
                            self.assertGreater(count(fast[1], rgb(MAGENTA)), 200)

        # Fast means fast: under the logo, no frame is composed by MoviePy.
        project, clip = self.project(kit)
        base = CompositeVideoClip([ColorClip(size=size, color=BACKGROUND, duration=2)], size=size)
        composed = apply_brand_logo(RenderEngine._with_subtitles(project, clip, base, kit), project, kit)
        export = for_encoding(apply_watermark(composed))
        with patch.object(CompositeVideoClip, "frame_function", side_effect=AssertionError("MoviePy composed a frame")):
            frame = export.get_frame(0.5)
        self.assertEqual(tuple(frame[y + h // 2, x + w // 2]), LOGO_RED)
        del fast_composite

    def test_a_logo_that_is_gone_or_broken_never_breaks_the_render(self):
        for broken in (b"not an image", None):
            with self.subTest(broken=broken):
                kit = self.kit(font=False)
                path = kit.watermark_logo.path
                os.remove(path)
                if broken:
                    with open(path, "wb") as target:
                        target.write(broken)
                project, clip = self.project(kit, add_subtitles=False)
                with self.assertLogs("apps.videos.services.brand_kit_render", level="WARNING") as logs:
                    frame = self.frame(project, clip)
                event = "render.kit_logo_unusable" if broken else "render.kit_logo_unavailable"
                self.assertTrue(any(event in line for line in logs.output), logs.output)
                self.assertEqual(count(frame, BACKGROUND, tolerance=0), 406 * 720)
                kit.refresh_from_db()
                self.assertEqual(kit.logo_unusable, bool(broken))

    def test_on_top_under_the_trending_text_the_subtitles_start_below_the_logo(self):
        """
        Second review of #230: sent below the text of «trending», the logo landed on the first
        line of subtitles placed on top (720 x 720: it covered «si»). They start under it.
        """
        from apps.videos.services.layouts import get_layout_strategy
        from apps.videos.services.layouts.trending import trending_geometry

        kit = self.kit()
        text = "¿Qué pasaría si todas las personas compartieran exactamente sus conocimientos, yoga y juegos?"
        for size in ((406, 720), (720, 720), (1280, 720)):
            for subtitle_size in ("medium", "large"):
                with self.subTest(size=size, subtitle_size=subtitle_size):
                    width, height = size
                    project, clip = self.project(
                        kit, text=text, subtitle_position="top", subtitle_size=subtitle_size,
                        render_layout="trending", trending_text="ESTO ES UN TEXTO LARGO DE TENDENCIA QUE OCUPA TODO EL ANCHO",
                    )
                    layout = get_layout_strategy(
                        "trending", width, height, use_facetracking=False, static=True, layout_options=project.layout_options(),
                    ).apply(ColorClip(size=(640, 360), color=BACKGROUND, duration=2))
                    plain = layout.get_frame(0.5)
                    frame = apply_brand_logo(RenderEngine._with_subtitles(project, clip, layout, kit), project, kit).get_frame(0.5)

                    border, band_h, _inner_w, _inner_h = trending_geometry(width, height, True)
                    x, y, w, h = logo_box(width, height, 200, 100, "top-right", brand_kit_render.logo_inset(project, width, height))
                    # The logo is whole: the same pixels as over the video without subtitles.
                    alone = apply_brand_logo(layout, project, kit).get_frame(0.5)
                    self.assertTrue(np.array_equal(frame[y:y + h, x:x + w], alone[y:y + h, x:x + w]))
                    self.assertEqual(tuple(frame[y + h // 2, x + w // 2]), LOGO_RED)
                    # Every pixel the subtitles drew is below the logo, inside the safe box.
                    drawn = np.where((frame != alone).any(axis=2))
                    self.assertGreater(len(drawn[0]), 500)
                    self.assertGreater(int(drawn[0].min()), y + h)
                    self.assertLessEqual(int(drawn[0].max()), height * SAFE_BOTTOM_RATIO + 1)
                    margin = width * (1 - SAFE_WIDTH_RATIO) / 2
                    self.assertGreaterEqual(int(drawn[1].min()), margin - 1)
                    self.assertLessEqual(int(drawn[1].max()), width - margin + 1)
                    # No word is cut: the whole text is in the layout, wrapped on spaces.
                    self.assertGreater(count(frame, rgb(MAGENTA)), 500)
                    # The band of the trending text is as the layout drew it.
                    self.assertTrue(np.array_equal(frame[:border + band_h], plain[:border + band_h]))

    def test_the_subtitles_only_move_when_the_logo_is_in_their_way(self):
        kit, no_logo = self.kit(), self.kit(logo=False)
        trending = dict(render_layout="trending", trending_text="Hola")
        for options, frame_size, moved in (
            (dict(subtitle_position="top", **trending), (406, 720), True),
            (dict(subtitle_position="center", **trending), (406, 720), False),
            (dict(subtitle_position="bottom", **trending), (406, 720), False),
            (dict(subtitle_position="top", render_layout="trending"), (406, 720), False),  # no text: the logo is in the corner
            (dict(subtitle_position="top"), (406, 720), False),
        ):
            with self.subTest(options=options):
                project, _clip = self.project(kit, **options)
                chosen = {"top": 0.20, "center": 0.50, "bottom": 0.85}[options["subtitle_position"]]
                top = brand_kit_render.subtitles_top(project, kit, frame_size, chosen)
                self.assertEqual(top > chosen, moved)
                self.assertEqual(brand_kit_render.subtitles_top(project, no_logo, frame_size, chosen), chosen)
                self.assertEqual(brand_kit_render.subtitles_top(project, None, frame_size, chosen), chosen)


class KitStyleTests(KitRenderHarness):
    """What counts as a change of the video (VideoProject.kit_render_style, effective_render_style)."""

    def effective(self, project, **changes):
        return VideoProject.effective_render_style(project.render_style(changes))

    def test_what_the_render_applies_of_the_kit_is_part_of_the_style(self):
        kit = self.kit()
        project, _clip = self.project(kit)

        style = project.render_style()

        self.assertEqual(
            {name: style[name] for name in VideoProject.KIT_STYLE_FIELDS},
            {"kit_font": kit.primary_font.name, "kit_primary_color": MAGENTA, "kit_secondary_color": CYAN,
             "kit_logo": kit.watermark_logo.name},
        )
        self.assertEqual(
            {name: self.project()[0].render_style()[name] for name in VideoProject.KIT_STYLE_FIELDS},
            dict.fromkeys(VideoProject.KIT_STYLE_FIELDS, ""),
        )

    def test_only_what_is_drawn_changes_the_video(self):
        kit = self.kit()
        project, _clip = self.project(kit)
        current = self.effective(project)

        def other(**fields):
            return BrandKit.objects.create(workspace=self.workspace, user=self.user, **{
                "name": "Otra", "primary_color": MAGENTA, "secondary_color": CYAN, "accent_color": GREEN,
                "primary_font": kit.primary_font.name, "watermark_logo": kit.watermark_logo.name, **fields,
            })

        # The name, the accent, the secondary font, the intro and the outro are not drawn.
        same = other(name="Otro nombre", accent_color="#123456", secondary_font="assets/fonts/x/otra.ttf",
                     intro_video="assets/videos/x/intro.mp4", outro_video="assets/videos/x/outro.mp4")
        self.assertEqual(self.effective(project, brand_kit=same), current)
        for change in (
            {"primary_color": "#010203"}, {"secondary_color": "#010203"},
            {"primary_font": "assets/fonts/x/otra.ttf"}, {"primary_font": ""},
            {"watermark_logo": "assets/logos/x/otro.png"}, {"watermark_logo": ""},
        ):
            with self.subTest(change=change):
                self.assertNotEqual(self.effective(project, brand_kit=other(**change)), current)
        self.assertNotEqual(self.effective(project, brand_kit=None), current)

    def test_without_subtitles_only_the_logo_counts(self):
        kit = self.kit()
        project, _clip = self.project(kit, add_subtitles=False)
        current = self.effective(project)

        recolored = BrandKit.objects.create(
            workspace=self.workspace, user=self.user, name="Otra", primary_color="#010203", secondary_color="#040506",
            watermark_logo=kit.watermark_logo.name,
        )
        self.assertEqual(self.effective(project, brand_kit=recolored), current)
        recolored.watermark_logo = ""
        self.assertNotEqual(self.effective(project, brand_kit=recolored), current)

    def test_over_a_color_the_person_chose_the_primary_color_of_the_kit_does_not_count(self):
        kit = self.kit(font=False, logo=False)
        project, _clip = self.project(kit, subtitle_color="#FF8800")
        kit.primary_color = "#010203"

        self.assertEqual(self.effective(project, brand_kit=kit), self.effective(project))
        # Over the default color it is the text color.
        default, _clip = self.project(self.kit(font=False, logo=False))
        self.assertNotEqual(self.effective(default, brand_kit=kit), self.effective(default))


class RenderWithAKitTests(ClaimHarness, TestCase):
    """
    RenderEngine.render_clip with the kit's real files: the source and the layout are mocked
    (a flat clip comes out of the layout), the subtitles, the logo and the encode are real.
    """

    SIZE = (406, 720)

    def setUp(self):
        super().setUp()
        media_settings = override_settings(MEDIA_ROOT=self.media)
        media_settings.enable()
        self.addCleanup(media_settings.disable)
        self.layout.apply.return_value = ColorClip(size=self.SIZE, color=BACKGROUND, duration=1)
        self.kit = BrandKit.objects.create(
            workspace=self.project.workspace, name="Marca", primary_color=MAGENTA, secondary_color=CYAN,
        )
        with open(KIT_FONT, "rb") as source:
            self.kit.primary_font.save("marca.ttf", ContentFile(source.read()), save=False)
        self.kit.watermark_logo.save("logo.png", ContentFile(logo_png()), save=False)
        self.kit.save()
        VideoProject.objects.filter(pk=self.project.pk).update(
            brand_kit=self.kit, transcript_data=[{"text": "Hola mundo", "start": 0.0, "end": 5.0}],
        )

    def render(self, clip):
        """Renders ``clip`` through its task; returns the frame the engine sent to the encoder."""
        frames = []

        def write(composed, path, *args, **kwargs):
            frames.append(composed.get_frame(0.5))

        with self.engine(), patch("moviepy.video.VideoClip.VideoClip.write_videofile", autospec=True, side_effect=write):
            result = render_clip_task.apply(args=[str(clip.id)])
        self.assertTrue(result.successful(), result.result)
        clip.refresh_from_db()
        self.assertEqual(clip.status, VideoClip.Status.COMPLETED)
        return frames[0]

    def kit_style(self, clip):
        return {name: clip.rendered_style[name] for name in VideoProject.KIT_STYLE_FIELDS}

    def test_the_render_draws_the_kit_and_records_what_it_drew(self):
        clip = self.make_clip()

        frame = self.render(clip)

        x, y, w, h = logo_box(*self.SIZE, 200, 100)
        self.assertEqual(tuple(frame[y + h // 2, x + w // 2]), LOGO_RED)
        self.assertGreater(count(frame, rgb(MAGENTA)), 200)
        self.assertGreater(count(frame, rgb(CYAN)), 200)
        self.assertEqual(self.kit_style(clip), {
            "kit_font": self.kit.primary_font.name, "kit_primary_color": MAGENTA, "kit_secondary_color": CYAN,
            "kit_logo": self.kit.watermark_logo.name,
        })
        self.assertFalse(clip.style_outdated(VideoProject.objects.get(pk=clip.project_id).render_style()))

    def test_an_asset_that_can_never_be_drawn_is_not_asked_of_the_clips(self):
        """
        Second review of #230: a stored font PIL cannot read, or a stored logo too large to
        decode, made every render fall back, be charged, and leave the clip outdated again,
        with the dialog promising «este render lo aplica». The kit says the asset cannot be
        used, and the clips are not outdated for lacking what no render can give them.
        """
        with open(self.kit.primary_font.path, "wb") as target:
            target.write(b"MZ not a font")
        huge = io.BytesIO()
        Image.new("L", (5000, 64)).save(huge, format="PNG")  # drew before the cap of 4096 px
        with open(self.kit.watermark_logo.path, "wb") as target:
            target.write(huge.getvalue())
        logger = "apps.videos.services.brand_kit_render"

        first = self.make_clip()
        with self.assertLogs(logger, level="WARNING") as logs:
            frame = self.render(first)

        self.assertTrue(any("render.kit_font_unusable" in line for line in logs.output))
        self.assertTrue(any("render.kit_logo_unusable" in line for line in logs.output))
        self.assertEqual(count(frame, LOGO_RED), 0)
        self.assertGreater(count(frame, rgb(MAGENTA)), 200)  # the colors are still the kit's
        self.kit.refresh_from_db()
        self.assertEqual((self.kit.font_unusable, self.kit.logo_unusable), (True, True))
        blank = {"kit_font": "", "kit_primary_color": MAGENTA, "kit_secondary_color": CYAN, "kit_logo": ""}
        self.assertEqual(self.kit_style(first), blank)
        project = VideoProject.objects.get(pk=first.project_id)
        self.assertEqual({name: project.render_style()[name] for name in VideoProject.KIT_STYLE_FIELDS}, blank)
        self.assertFalse(first.style_outdated(project.render_style()))

        # A second render: the same video, nothing tried again, nothing outdated.
        second = self.make_clip()
        with self.assertNoLogs(logger, level="WARNING"):
            self.render(second)
        project = VideoProject.objects.get(pk=first.project_id)
        for clip in (first, second):
            self.assertFalse(clip.style_outdated(project.render_style()))

    def assert_not_marked_and_drawn_next_time(self, clip, logs, missing):
        """``missing`` (kit_font / kit_logo) was not drawn this time; the kit is as it was, and the next render draws it."""
        self.assertTrue(any(f"render.{missing}_unavailable" in line for line in logs.output), logs.output)
        self.assertFalse(any("_unusable" in line for line in logs.output), logs.output)
        self.kit.refresh_from_db()
        self.assertEqual((self.kit.font_unusable, self.kit.logo_unusable), (False, False))
        self.assertEqual(clip.rendered_style[missing], "")
        project = VideoProject.objects.get(pk=clip.project_id)
        self.assertTrue(clip.style_outdated(project.render_style()))  # the project still asks for it
        # A healthy render next: everything of the kit is drawn, and nothing is outdated.
        again = self.make_clip()
        frame = self.render(again)
        x, y, w, h = logo_box(*self.SIZE, 200, 100)
        self.assertEqual(tuple(frame[y + h // 2, x + w // 2]), LOGO_RED)
        self.assertEqual(self.kit_style(again), {
            "kit_font": self.kit.primary_font.name, "kit_primary_color": MAGENTA, "kit_secondary_color": CYAN,
            "kit_logo": self.kit.watermark_logo.name,
        })
        self.assertFalse(again.style_outdated(project.render_style()))

    def render_failing(self, target, side_effect, **patch_kwargs):
        clip = self.make_clip()
        with patch(target, side_effect=side_effect, **patch_kwargs), \
                self.assertLogs("apps.videos.services.brand_kit_render", level="WARNING") as logs:
            self.render(clip)
        return clip, logs

    def test_a_healthy_logo_is_never_marked_for_what_happened_to_one_render(self):
        """
        Third review of #230: anything after the storage opened the file marked it unusable for
        good (no memory, a read cut short, a worker without the media mount), and a healthy logo
        was skipped until someone uploaded it again.
        """
        from django.core.files.storage import Storage

        logo_name, real_open, real_size = self.kit.watermark_logo.name, Storage.open, Storage.size

        def only_the_logo(error):
            def fail(storage, name, *args, **kwargs):
                if name == logo_name:
                    raise error
                return real_open(storage, name, *args, **kwargs)
            return fail

        def cut_short(storage, name, *args, **kwargs):
            opened = real_open(storage, name, *args, **kwargs)
            return io.BytesIO(opened.read()[:40]) if name == logo_name else opened

        cases = {
            "storage down": ("django.core.files.storage.Storage.open", only_the_logo(ConnectionError("down")), {"autospec": True}),
            "no media mount": ("django.core.files.storage.Storage.open", only_the_logo(FileNotFoundError(logo_name)), {"autospec": True}),
            "read cut short": ("django.core.files.storage.Storage.open", cut_short, {"autospec": True}),
            "no memory": ("PIL.ImageFile.ImageFile.load", MemoryError(), {}),
            "size unknown": ("django.core.files.storage.FileSystemStorage.size", OSError("stat failed"), {}),
        }
        del real_size
        for name, (target, side_effect, kwargs) in cases.items():
            with self.subTest(case=name):
                clip, logs = self.render_failing(target, side_effect, **kwargs)
                self.assert_not_marked_and_drawn_next_time(clip, logs, "kit_logo")

    def truncated_jpeg(self):
        """A valid JPEG cut to a third: its header reads (size, format), its pixels do not."""
        whole = io.BytesIO()
        Image.effect_noise((400, 300), 80).convert("RGB").save(whole, format="JPEG", quality=95)
        data = whole.getvalue()[:len(whole.getvalue()) // 3]
        self.assertEqual(Image.open(io.BytesIO(data)).size, (400, 300))
        return data

    def test_a_stored_logo_that_does_not_decode_is_marked_and_not_asked_of_the_clips(self):
        """
        Fifth review of #230: a logo with a valid header and its pixel data cut short was
        never drawn and never marked: every render left the clip outdated, with nothing on
        the screen saying «subilo de nuevo». Read whole, a decode that fails is for good.
        """
        with open(self.kit.watermark_logo.path, "wb") as target:
            target.write(self.truncated_jpeg())
        logger = "apps.videos.services.brand_kit_render"

        first = self.make_clip()
        with self.assertLogs(logger, level="WARNING") as logs:
            frame = self.render(first)

        self.assertTrue(any("render.kit_logo_unusable" in line for line in logs.output), logs.output)
        self.assertEqual(count(frame, LOGO_RED), 0)
        self.kit.refresh_from_db()
        self.assertEqual((self.kit.logo_unusable, self.kit.font_unusable), (True, False))
        project = VideoProject.objects.get(pk=first.project_id)
        self.assertEqual(first.rendered_style["kit_logo"], "")
        self.assertEqual(first.rendered_style["kit_font"], self.kit.primary_font.name)  # the font was drawn
        self.assertFalse(first.style_outdated(project.render_style()))
        second = self.make_clip()
        with self.assertNoLogs(logger, level="WARNING"):
            self.render(second)
        self.assertFalse(second.style_outdated(VideoProject.objects.get(pk=first.project_id).render_style()))

    def test_a_font_that_starts_as_one_is_not_marked_when_freetype_refuses_it(self):
        """FreeType raises the same OSError for a worker out of file descriptors: only a bad start is a verdict."""
        clip, logs = self.render_failing(
            "apps.videos.services.brand_kit_render.ImageFont.truetype", OSError("cannot open resource"),
        )
        self.assert_not_marked_and_drawn_next_time(clip, logs, "kit_font")

    def test_a_healthy_font_is_never_marked_for_what_happened_to_one_render(self):
        from django.core.files.storage import Storage

        font_name, real_open = self.kit.primary_font.name, Storage.open

        def only_the_font(error):
            def fail(storage, name, *args, **kwargs):
                if name == font_name:
                    raise error
                return real_open(storage, name, *args, **kwargs)
            return fail

        def cut_short(storage, name, *args, **kwargs):
            opened = real_open(storage, name, *args, **kwargs)
            return io.BytesIO(opened.read()[:200]) if name == font_name else opened

        cases = {
            "storage down": ("django.core.files.storage.Storage.open", only_the_font(ConnectionError("down")), {"autospec": True}),
            "no media mount": ("django.core.files.storage.Storage.open", only_the_font(FileNotFoundError(font_name)), {"autospec": True}),
            "read cut short": ("django.core.files.storage.Storage.open", cut_short, {"autospec": True}),
            # No space left on this disk for the copy the render draws from.
            "disk full": ("apps.videos.services.brand_kit_render.tempfile.mkdtemp", OSError(28, "No space left on device"), {}),
            "no memory": ("apps.videos.services.brand_kit_render.ImageFont.truetype", MemoryError(), {}),
        }
        for name, (target, side_effect, kwargs) in cases.items():
            with self.subTest(case=name):
                clip, logs = self.render_failing(target, side_effect, **kwargs)
                self.assert_not_marked_and_drawn_next_time(clip, logs, "kit_font")

    def test_a_copy_of_the_font_that_is_not_whole_is_not_a_verdict(self):
        """FreeType refuses a copy cut short on this disk like a file that is not a font: marked only when the sizes match."""
        clip = self.make_clip()
        with patch("apps.videos.services.brand_kit_render.os.path.getsize", return_value=1), \
                patch("apps.videos.services.brand_kit_render.ImageFont.truetype", side_effect=OSError("unknown file format")), \
                self.assertLogs("apps.videos.services.brand_kit_render", level="WARNING") as logs:
            self.render(clip)

        self.assert_not_marked_and_drawn_next_time(clip, logs, "kit_font")

    def test_a_render_out_of_time_stops_and_marks_nothing(self):
        """Third review of #230: SoftTimeLimitExceeded was swallowed as one more bad file, and the kit marked."""
        from celery.exceptions import SoftTimeLimitExceeded

        for target in (
            "PIL.ImageFile.ImageFile.load",  # while the logo is decoded
            "apps.videos.services.brand_kit_render.ImageFont.truetype",  # while the font is opened
        ):
            with self.subTest(target=target):
                clip = self.make_clip()
                with self.engine(), patch(target, side_effect=SoftTimeLimitExceeded()), \
                        self.assertRaises(SoftTimeLimitExceeded):
                    RenderEngine.render_clip(clip.id)
                self.kit.refresh_from_db()
                self.assertEqual((self.kit.font_unusable, self.kit.logo_unusable), (False, False))

    def test_a_kit_deleted_while_the_clip_renders_does_not_lose_the_render(self):
        """Review of #230: render_style() raised DoesNotExist after the whole render."""
        clip = self.make_clip()
        kit_pk = self.kit.pk
        real_apply = brand_kit_render.apply_brand_logo

        def delete_then_apply(composed, project, kit=None):
            # Past the API (which refuses it while the project renders): an admin, a cascade.
            BrandKit.objects.filter(pk=kit_pk).delete()
            project.__dict__.get("_state").fields_cache.pop("brand_kit", None)
            return real_apply(composed, project, None)

        with patch("apps.videos.services.render_engine.apply_brand_logo", side_effect=delete_then_apply):
            self.render(clip)

        self.assertEqual(self.kit_style(clip), dict.fromkeys(VideoProject.KIT_STYLE_FIELDS, ""))

    def test_a_clip_rendered_with_a_kit_that_was_deleted_renders_again_without_it(self):
        clip = self.make_clip()
        self.render(clip)
        self.assertEqual(clip.rendered_style["kit_logo"], self.kit.watermark_logo.name)

        self.kit.delete()

        project = VideoProject.objects.get(pk=clip.project_id)
        self.assertIsNone(project.brand_kit_id)
        # Its file still has the logo and the project no longer has a kit: it says so.
        self.assertTrue(clip.style_outdated(project.render_style()))
        again = self.make_clip()
        frame = self.render(again)
        self.assertEqual(count(frame, LOGO_RED), 0)
        self.assertGreater(count(frame, rgb("#FFFF00")), 200)
        self.assertEqual(self.kit_style(again), dict.fromkeys(VideoProject.KIT_STYLE_FIELDS, ""))


class KitMoneyTests(CapturedTaskFailures, ClipActionsHarness, APITestCase):
    """A kit that changes the video is a change of style: free to save, charged to render, once."""

    def kit(self, name="Marca", **fields):
        return BrandKit.objects.create(workspace=self.workspace, user=self.user, name=name, **fields)

    def patch_project(self, project, body):
        return self.client.patch(reverse("project-detail", args=[project.pk]), body, format="json")

    def flags(self, project):
        data = self.client.get(reverse("project-detail", args=[project.pk])).data
        return data["render_outdated"], [clip["style_outdated"] for clip in data["clips"]]

    def assert_nothing_reserved(self):
        self.assertFalse(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).exists())
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))

    def test_a_rerender_with_a_kit_that_changes_the_video_is_charged_like_any_other_style(self):
        with_logo = self.kit(watermark_logo="assets/logos/k/logo.png")
        project, clip = self.whole_video()
        other, _clip = self.whole_video()

        response, delay = self.post(project_url(project, "rerender"), {"brand_kit": str(with_logo.pk)})
        style, _delay = self.post(project_url(other, "rerender"), {"render_layout": "blurred"})

        self.assertEqual(response.status_code, 202, response.content[:300])
        delay.assert_called_once_with(str(clip.pk))
        # The same price as a rerender of the style: the seconds and the resolution, never the kit.
        self.assertEqual(response.data["final_cost"], style.data["final_cost"])
        self.assertEqual(response.data["final_cost"], Decimal("15.00"))
        project.refresh_from_db()
        self.assertEqual(project.brand_kit, with_logo)
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).count(), 2)  # one each

        self.render_with(clip)
        txn = self.clip_render(project)
        self.assertEqual((txn.status, txn.amount), (Transaction.Status.COMPLETED, Decimal("15.00")))  # once

    def test_a_kit_render_that_fails_is_refunded_and_its_clip_stays_outdated(self):
        with_logo = self.kit(watermark_logo="assets/logos/k/logo.png")
        project, clip = self.whole_video()

        response, _delay = self.post(project_url(project, "rerender"), {"brand_kit": str(with_logo.pk)})
        self.render_with(clip, side_effect=RuntimeError("bad encode"))

        self.assertEqual(response.status_code, 202, response.content[:300])
        self.assertEqual(self.clip_render(project).status, Transaction.Status.FAILED)
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))
        # The clip goes back as it was, with its old file, without the logo the project now has.
        clip.refresh_from_db()
        self.assertEqual((clip.status, clip.s3_object_key), (DONE, "videos/whole-old.mp4"))
        self.assertEqual(self.flags(project), (True, [True]))

    def test_a_kit_that_changes_nothing_drawn_is_still_free_and_never_a_render(self):
        """Another name, accent, intro and outro; and, over a video without subtitles, other colors and font."""
        current = self.kit(watermark_logo="assets/logos/k/logo.png")
        project, clip = self.whole_video()  # without subtitles
        VideoProject.objects.filter(pk=project.pk).update(brand_kit=current)
        # Its file was rendered with that kit.
        VideoClip.objects.filter(pk=clip.pk).update(rendered_style=VideoProject.objects.get(pk=project.pk).render_style())
        same = self.kit(
            "Otro nombre", watermark_logo="assets/logos/k/logo.png", accent_color="#123456",
            primary_color="#010203", secondary_color="#040506", primary_font="assets/fonts/k/otra.ttf",
            intro_video="assets/videos/k/intro.mp4", outro_video="assets/videos/k/outro.mp4",
        )

        for kit in (same, current):
            with self.subTest(kit=kit.name):
                response, delay = self.post(project_url(project, "rerender"), {"brand_kit": str(kit.pk)})

                self.assertEqual((response.status_code, response.data.get("code")), (400, "brand_kit_not_rendered"))
                self.assertIn("no necesita un render ni cuesta tokens", response.data["error"])
                delay.assert_not_called()
        self.assert_nothing_reserved()
        # Saved with the project's PATCH, for free, and nothing is outdated.
        saved = self.patch_project(project, {"brand_kit": str(same.pk)})
        self.assertEqual(saved.status_code, 200, saved.content[:300])
        self.assertEqual(self.flags(project), (False, [False]))
        self.assert_nothing_reserved()

    def test_the_same_kit_over_files_that_do_not_have_it_is_a_render(self):
        """
        Review of #230: a file from before any render drew a kit was stamped as if it had the
        project's, so rendering it with that kit was refused as «no cambia nada».
        """
        kit = self.kit(watermark_logo="assets/logos/k/logo.png")
        for rendered_style in (None, {"render_layout": "fill"}, "unreadable"):
            with self.subTest(rendered_style=rendered_style):
                project, clip = self.whole_video()
                VideoProject.objects.filter(pk=project.pk).update(brand_kit=kit)
                if rendered_style == "unreadable":  # rendered with this kit, and its logo could not be read
                    rendered_style = {**VideoProject.objects.get(pk=project.pk).render_style(), "kit_logo": ""}
                VideoClip.objects.filter(pk=clip.pk).update(rendered_style=rendered_style)

                response, delay = self.post(project_url(project, "rerender"), {"brand_kit": str(kit.pk)})

                self.assertEqual(response.status_code, 202, response.content[:300])
                delay.assert_called_once_with(str(clip.pk))
                self.render_with(clip)

    def test_files_from_before_the_kit_are_kept_as_rendered_without_one(self):
        """Review of #230: they were stamped with the kit the project had, which no render had drawn."""
        kit = self.kit(watermark_logo="assets/logos/k/logo.png")
        project, (clip,) = self.finished(statuses=(DONE,), brand_kit=kit)  # rendered before the column
        self.assertEqual(self.flags(project), (False, [False]))  # nothing is flagged by itself

        removed = self.client.patch(reverse("brandkit-detail", args=[kit.pk]), {"watermark_logo": None}, format="json")

        self.assertEqual(removed.status_code, 200, removed.content[:300])
        clip.refresh_from_db()
        self.assertEqual({name: clip.rendered_style[name] for name in VideoProject.KIT_STYLE_FIELDS},
                         dict.fromkeys(VideoProject.KIT_STYLE_FIELDS, ""))
        # Its file never had the logo: taking the logo out of the kit leaves it as the saved style.
        self.assertEqual(self.flags(project), (False, [False]))

    def test_the_kit_says_what_cannot_be_used_until_it_is_uploaded_again(self):
        """The API of the kit shows the marks of the render; a new file, or none, clears them."""
        media = tempfile.mkdtemp(prefix="kit-upload-")
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        with override_settings(MEDIA_ROOT=media):
            kit = self.kit(watermark_logo="assets/logos/k/logo.png", primary_font="assets/fonts/k/marca.ttf")
            url = reverse("brandkit-detail", args=[kit.pk])
            self.assertEqual((self.client.get(url).data["font_unusable"], self.client.get(url).data["logo_unusable"]), (False, False))
            BrandKit.objects.filter(pk=kit.pk).update(font_unusable=True, logo_unusable=True)
            listed = next(row for row in self.client.get(reverse("brandkit-list")).data if row["id"] == str(kit.pk))
            self.assertEqual((listed["font_unusable"], listed["logo_unusable"]), (True, True))

            # Never from the request.
            named = self.client.patch(url, {"name": "Otro", "font_unusable": False, "logo_unusable": False}, format="json")
            self.assertEqual((named.data["font_unusable"], named.data["logo_unusable"]), (True, True))
            with self.captureOnCommitCallbacks(execute=True):
                logo = self.client.patch(url, {"watermark_logo": ContentFile(logo_png(), name="logo.png")}, format="multipart")
            self.assertEqual((logo.status_code, logo.data["font_unusable"], logo.data["logo_unusable"]), (200, True, False))
            with self.captureOnCommitCallbacks(execute=True):
                font = self.client.patch(url, {"primary_font": ""}, format="multipart")
            self.assertEqual((font.status_code, font.data["font_unusable"]), (200, False))

    def test_a_new_name_of_the_kit_leaves_every_clip_as_it_was(self):
        """Second review of #230: an edit of the name stamped the files from before the kit, and they read outdated."""
        kit = self.kit(watermark_logo="assets/logos/k/logo.png")
        project, (clip,) = self.finished(statuses=(DONE,), brand_kit=kit)  # rendered before the column
        url = reverse("brandkit-detail", args=[kit.pk])

        for body in ({"name": "Otro nombre"}, {"accent_color": "#123456", "description": "x"}, {"primary_color": kit.primary_color.lower()}):
            with self.subTest(body=body):
                response = self.client.patch(url, body, format="json")
                self.assertEqual(response.status_code, 200, response.content[:300])
                clip.refresh_from_db()
                self.assertIsNone(clip.rendered_style)
                self.assertEqual(self.flags(project), (False, [False]))

    def test_the_kit_is_decided_with_its_projects_locked(self):
        """
        Second review of #230: the 409 read the projects without a lock, so a render could start
        between the check and the save. The edit locks the rows a render start locks first.
        """
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        kit = self.kit(watermark_logo="assets/logos/k/logo.png")
        self.finished(statuses=(DONE,), brand_kit=kit)
        url = reverse("brandkit-detail", args=[kit.pk])

        def project_locks(send):
            with CaptureQueriesContext(connection) as queries:
                send()
            return [q["sql"] for q in queries if 'FROM "videos_videoproject"' in q["sql"] and "FOR UPDATE" in q["sql"]]

        drawn = project_locks(lambda: self.client.patch(url, {"primary_color": "#010203"}, format="json"))
        self.assertEqual(len(drawn), 1, drawn)
        self.assertIn('FOR UPDATE OF "videos_videoproject"', drawn[0])  # never the workspace's or the kit's row
        self.assertEqual(project_locks(lambda: self.client.patch(url, {"name": "Otro"}, format="json")), [])
        self.assertEqual(len(project_locks(lambda: self.client.delete(url))), 1)

    def test_the_folder_of_an_upload_goes_with_its_file(self):
        """Second review of #230: each replaced or deleted file left its «<kit>/<12 hex>/» folder empty."""
        media = tempfile.mkdtemp(prefix="kit-upload-")
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)

        def folders():
            return sorted(os.path.relpath(folder, media) for folder, _dirs, _files in os.walk(media) if folder != media)

        with override_settings(MEDIA_ROOT=media):
            with self.captureOnCommitCallbacks(execute=True):
                created = self.client.post(reverse("brandkit-list"), {
                    "name": "Marca", "watermark_logo": ContentFile(logo_png(), name="logo.png"),
                }, format="multipart")
            kit = BrandKit.objects.get(pk=created.data["id"])
            url = reverse("brandkit-detail", args=[kit.pk])
            first = os.path.dirname(kit.watermark_logo.name)
            self.assertIn(first, folders())

            with self.captureOnCommitCallbacks(execute=True):
                self.client.patch(url, {"watermark_logo": ContentFile(logo_png((120, 120)), name="logo.png")}, format="multipart")
            kit.refresh_from_db()
            second = os.path.dirname(kit.watermark_logo.name)
            self.assertNotIn(first, folders())
            self.assertIn(second, folders())

            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self.client.delete(url).status_code, 204)
            # Nothing of the kit is left: neither its file, nor the folder of the upload, nor its own.
            self.assertEqual([folder for folder in folders() if str(kit.pk) in folder], [])

    def test_a_kit_waits_while_a_project_that_uses_it_renders(self):
        """Review of #230: one paid rerender came out with two versions of the kit, or with and without it."""
        kit = self.kit(watermark_logo="assets/logos/k/logo.png")
        project, _clips = self.finished(statuses=(DONE, DONE), brand_kit=kit)
        url = reverse("brandkit-detail", args=[kit.pk])
        rendering, _delay = self.post(project_url(project, "rerender"))
        self.assertEqual(rendering.status_code, 202, rendering.content[:300])

        for body in ({"primary_color": "#010203"}, {"secondary_color": "#010203"}, {"watermark_logo": None}):
            with self.subTest(body=body):
                response = self.client.patch(url, body, format="json")
                self.assertEqual((response.status_code, response.data["code"]), (409, "brand_kit_rendering"))
                self.assertIn("se está renderizando", response.data["detail"])
        deleted = self.client.delete(url)
        self.assertEqual((deleted.status_code, deleted.data["code"]), (409, "brand_kit_rendering"))
        kit.refresh_from_db()
        self.assertEqual((kit.primary_color, kit.watermark_logo.name), ("#FFFFFF", "assets/logos/k/logo.png"))
        # What no render draws still changes.
        named = self.client.patch(url, {"name": "Otro", "accent_color": "#123456", "primary_color": "#ffffff"}, format="json")
        self.assertEqual(named.status_code, 200, named.content[:300])
        # Once the render is over, the kit changes again.
        VideoProject.objects.filter(pk=project.pk).update(status=VideoProject.Status.COMPLETED)
        self.assertEqual(self.client.patch(url, {"primary_color": "#010203"}, format="json").status_code, 200)
        self.assertEqual(self.client.delete(url).status_code, 204)

    def test_with_subtitles_the_colors_and_the_font_of_the_kit_are_a_change(self):
        for change in ({"primary_color": "#010203"}, {"secondary_color": "#040506"}, {"primary_font": "assets/fonts/k/otra.ttf"}):
            with self.subTest(change=change):
                project, clip = self.whole_video()
                VideoProject.objects.filter(pk=project.pk).update(add_subtitles=True, brand_kit=self.kit())

                response, delay = self.post(project_url(project, "rerender"), {"brand_kit": str(self.kit("Otra", **change).pk)})

                self.assertEqual(response.status_code, 202, response.content[:300])
                delay.assert_called_once_with(str(clip.pk))
                self.render_with(clip)

    def test_saving_a_kit_that_changes_the_video_is_free_and_the_clips_say_they_do_not_have_it(self):
        project, (clip,) = self.finished(statuses=(DONE,))
        movements = Transaction.objects.filter(wallet=self.wallet).count()

        response = self.patch_project(project, {"brand_kit": str(self.kit(watermark_logo="assets/logos/k/logo.png").pk)})

        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertEqual((response.data["render_outdated"], response.data["clips"][0]["style_outdated"]), (True, True))
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet).count(), movements)
        clip.refresh_from_db()
        self.assertEqual(clip.rendered_style["kit_logo"], "")  # the file it has: no logo
        # Without the kit again: the clips are the saved style.
        self.patch_project(project, {"brand_kit": None})
        self.assertEqual(self.flags(project), (False, [False]))

    def test_editing_a_kit_leaves_the_clips_of_its_projects_outdated_only_for_what_is_drawn(self):
        kit = self.kit(watermark_logo="assets/logos/k/logo.png")
        project, (clip,) = self.finished(statuses=(DONE,), brand_kit=kit)
        VideoClip.objects.filter(pk=clip.pk).update(rendered_style=project.render_style())  # rendered with it
        url = reverse("brandkit-detail", args=[kit.pk])

        named = self.client.patch(url, {"name": "Otro nombre", "accent_color": "#123456"}, format="json")
        self.assertEqual(named.status_code, 200, named.content[:300])
        self.assertEqual(self.flags(project), (False, [False]))

        logo = self.client.patch(url, {"watermark_logo": None}, format="json")
        self.assertEqual(logo.status_code, 200, logo.content[:300])
        self.assertEqual(self.flags(project), (True, [True]))
        clip.refresh_from_db()
        self.assertEqual(clip.rendered_style["kit_logo"], "assets/logos/k/logo.png")
        self.assert_nothing_reserved()

    def test_deleting_a_kit_leaves_the_clips_that_had_it_outdated(self):
        kit = self.kit(watermark_logo="assets/logos/k/logo.png")
        project, (clip,) = self.finished(statuses=(DONE,), brand_kit=kit)
        VideoClip.objects.filter(pk=clip.pk).update(rendered_style=project.render_style())  # rendered with it

        response = self.client.delete(reverse("brandkit-detail", args=[kit.pk]))

        self.assertEqual(response.status_code, 204, response.content[:300])
        self.assertEqual(self.flags(project), (True, [True]))
        # And a rerender without a body applies the style the project has: no kit.
        rerender, delay = self.post(project_url(project, "rerender"))
        self.assertEqual(rerender.status_code, 202, rerender.content[:300])
        delay.assert_called_once()

    def test_the_kit_is_read_once_for_all_the_clips_of_a_response(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        kit = self.kit(watermark_logo="assets/logos/k/logo.png")
        project, _clips = self.finished(statuses=(DONE, DONE, DONE), brand_kit=kit)
        VideoClip.objects.filter(project=project).update(rendered_style={"render_layout": "fill"})
        listed = reverse("project-list")
        for url in (reverse("project-detail", args=[project.pk]), listed):
            self.client.get(url)
            with CaptureQueriesContext(connection) as queries:
                self.client.get(url)
            reads = [query["sql"] for query in queries if 'FROM "videos_brandkit"' in query["sql"]]
            self.assertLessEqual(len(reads), 1, reads)

    def upload(self, body, kit=None):
        media = tempfile.mkdtemp(prefix="kit-upload-")
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        with override_settings(MEDIA_ROOT=media), self.captureOnCommitCallbacks(execute=True):
            if kit is None:
                return self.client.post(reverse("brandkit-list"), {"name": "Subido", **body}, format="multipart")
            return self.client.patch(reverse("brandkit-detail", args=[kit.pk]), body, format="multipart")

    def test_a_font_that_cannot_be_read_is_refused_when_it_is_uploaded(self):
        """Review of #230: any bytes were stored as a font (an .exe, a .woff2 renamed), rendered without it and charged."""
        for field in ("primary_font", "secondary_font"):
            for name, data in (("virus.ttf", b"MZ\x90\x00 this is a program"), ("fuente.woff2", b"wOF2" + b"\x00" * 64)):
                with self.subTest(field=field, name=name):
                    response = self.upload({field: ContentFile(data, name=name)})

                    self.assertEqual(response.status_code, 400, response.content[:300])
                    self.assertEqual(response.data[field][0].code, "invalid_font")
                    self.assertIn("no se puede leer", str(response.data[field][0]))
        self.assertFalse(BrandKit.objects.filter(name="Subido").exists())
        with open(KIT_FONT, "rb") as source:
            accepted = self.upload({"primary_font": ContentFile(source.read(), name="marca.ttf")})
        self.assertEqual(accepted.status_code, 201, accepted.content[:300])

    def test_a_logo_too_large_to_open_is_refused_when_it_is_uploaded(self):
        huge = io.BytesIO()
        Image.new("L", (13000, 13000)).save(huge, format="PNG")  # a few KB on disk, 169 MP decoded
        self.assertLess(len(huge.getvalue()), 2 * 1024 * 1024)

        response = self.upload({"watermark_logo": ContentFile(huge.getvalue(), name="enorme.png")})

        self.assertEqual(response.status_code, 400, response.content[:300])
        self.assertEqual(response.data["watermark_logo"][0].code, "logo_too_large")
        self.assertIn("4096 px", str(response.data["watermark_logo"][0]))
        accepted = self.upload({"watermark_logo": ContentFile(logo_png(), name="logo.png")})
        self.assertEqual(accepted.status_code, 201, accepted.content[:300])

    def test_a_logo_whose_pixels_do_not_decode_is_refused_when_it_is_uploaded(self):
        """Fifth review of #230: the upload read the header only, and a JPEG cut to a third was stored."""
        whole = io.BytesIO()
        Image.effect_noise((400, 300), 80).convert("RGB").save(whole, format="JPEG", quality=95)
        cut = whole.getvalue()[:len(whole.getvalue()) // 3]

        response = self.upload({"watermark_logo": ContentFile(cut, name="logo.jpg")})

        self.assertEqual(response.status_code, 400, response.content[:300])
        self.assertEqual(response.data["watermark_logo"][0].code, "invalid_image")
        self.assertIn("dañado o incompleto", str(response.data["watermark_logo"][0]))
        self.assertFalse(BrandKit.objects.filter(name="Subido").exists())
        accepted = self.upload({"watermark_logo": ContentFile(whole.getvalue(), name="logo.jpg")})
        self.assertEqual(accepted.status_code, 201, accepted.content[:300])

    def test_the_colors_of_a_kit_are_six_digit_hexadecimal(self):
        for field in ("primary_color", "secondary_color", "accent_color"):
            for value in ("red", "#FFF", "#GGGGGG", "FF00FF", ""):
                with self.subTest(field=field, value=value):
                    response = self.client.post(reverse("brandkit-list"), {"name": "Color", field: value}, format="json")
                    self.assertEqual(response.status_code, 400, response.content[:300])
                    self.assertIn(field, response.data)
        self.assertFalse(BrandKit.objects.filter(name="Color").exists())
        accepted = self.client.post(reverse("brandkit-list"), {"name": "Color", "primary_color": "#ff00ff"}, format="json")
        self.assertEqual((accepted.status_code, accepted.data["primary_color"]), (201, "#FF00FF"))

    def test_another_logo_uploaded_with_the_same_name_is_another_logo(self):
        """
        Review of #230: the logo removed and another «logo.png» uploaded got the same storage name,
        so the clips read as up to date with a logo they did not have. The same with the font.
        """
        media = tempfile.mkdtemp(prefix="kit-upload-")
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        with override_settings(MEDIA_ROOT=media):
            with open(KIT_FONT, "rb") as source:
                font = source.read()
            created = self.client.post(reverse("brandkit-list"), {
                "name": "Marca", "watermark_logo": ContentFile(logo_png(), name="logo.png"),
                "primary_font": ContentFile(font, name="marca.ttf"),
            }, format="multipart")
            self.assertEqual(created.status_code, 201, created.content[:300])
            kit = BrandKit.objects.get(pk=created.data["id"])
            first = (kit.watermark_logo.name, kit.primary_font.name)
            project, (clip,) = self.finished(statuses=(DONE,), brand_kit=kit)
            VideoProject.objects.filter(pk=project.pk).update(add_subtitles=True)
            project.refresh_from_db()
            VideoClip.objects.filter(pk=clip.pk).update(rendered_style=project.render_style())  # rendered with it
            url = reverse("brandkit-detail", args=[kit.pk])

            for field, name, data in (
                ("watermark_logo", "logo.png", logo_png((120, 120))), ("primary_font", "marca.ttf", font),
            ):
                with self.subTest(field=field), self.captureOnCommitCallbacks(execute=True):
                    self.assertEqual(self.client.patch(url, {field: ""}, format="multipart").status_code, 200)
                    again = self.client.patch(url, {field: ContentFile(data, name=name)}, format="multipart")
                    self.assertEqual(again.status_code, 200, again.content[:300])
                    kit.refresh_from_db()
                    stored = getattr(kit, field).name
                    self.assertNotIn(stored, first)
                    self.assertTrue(stored.endswith(f"/{name}"))  # the name the person sees
                    self.assertTrue(again.data[field].endswith(f"/{name}"))
                    self.assertEqual(self.flags(project), (True, [True]))
                    VideoClip.objects.filter(pk=clip.pk).update(rendered_style=VideoProject.objects.get(pk=project.pk).render_style())

    def test_the_plan_watermark_and_the_logo_of_the_kit_are_both_drawn(self):
        """The plan decides its watermark; the kit never replaces it nor hides it."""
        from apps.videos.services.watermark import project_needs_watermark

        plan = SubscriptionPlan.objects.create(name="Gratis kit", has_watermark=True)
        Workspace.objects.filter(pk=self.workspace.pk).update(subscription_plan=plan)
        project, _clip = self.whole_video()
        VideoProject.objects.filter(pk=project.pk).update(brand_kit=self.kit(watermark_logo="assets/logos/k/logo.png"))
        project = VideoProject.objects.get(pk=project.pk)

        self.assertTrue(project_needs_watermark(project))
        self.assertEqual(brand_kit_render.logo_corner(project), "top-right")
