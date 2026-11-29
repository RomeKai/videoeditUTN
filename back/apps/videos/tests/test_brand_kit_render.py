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
        kit = self.kit(logo=False)
        expected = self.frame(*self.project(self.kit(font=False, logo=False)))
        for broken in ("not a font", None):
            with self.subTest(broken=broken):
                path = kit.primary_font.path
                os.remove(path)
                if broken:
                    with open(path, "w") as target:
                        target.write(broken)
                with self.assertLogs("apps.videos.services.brand_kit_render", level="WARNING") as logs:
                    frame = self.frame(*self.project(kit))
                self.assertTrue(any("render.kit_font_unusable" in line for line in logs.output))
                self.assertTrue(np.array_equal(frame, expected))  # the kit's colors, the app's font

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

    def test_a_logo_that_is_gone_or_broken_never_breaks_the_render(self):
        kit = self.kit(font=False)
        for broken in (b"not an image", None):
            with self.subTest(broken=broken):
                path = kit.watermark_logo.path
                os.remove(path)
                if broken:
                    with open(path, "wb") as target:
                        target.write(broken)
                project, clip = self.project(kit, add_subtitles=False)
                with self.assertLogs("apps.videos.services.brand_kit_render", level="WARNING") as logs:
                    frame = self.frame(project, clip)
                self.assertTrue(any("render.kit_logo_unusable" in line for line in logs.output))
                self.assertEqual(count(frame, BACKGROUND, tolerance=0), 406 * 720)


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
    """RenderEngine.render_clip, with MoviePy mocked: the kit is read, recorded, and never fatal."""

    def setUp(self):
        super().setUp()
        self.kit = BrandKit.objects.create(
            workspace=self.project.workspace, name="Marca", primary_color=MAGENTA, secondary_color=CYAN,
            primary_font="assets/fonts/k/marca.ttf", watermark_logo="assets/logos/k/logo.png",
        )

    def test_the_render_records_the_kit_it_applied(self):
        clip = self.make_clip()
        VideoProject.objects.filter(pk=clip.project_id).update(brand_kit=self.kit)

        with self.engine(), self.assertLogs("apps.videos.services.brand_kit_render", level="WARNING"):
            result = render_clip_task.apply(args=[str(clip.id)])  # the files are not there: defaults

        self.assertTrue(result.successful())
        clip.refresh_from_db()
        self.assertEqual(clip.status, VideoClip.Status.COMPLETED)
        self.assertEqual(
            {name: clip.rendered_style[name] for name in VideoProject.KIT_STYLE_FIELDS},
            {"kit_font": "assets/fonts/k/marca.ttf", "kit_primary_color": MAGENTA, "kit_secondary_color": CYAN,
             "kit_logo": "assets/logos/k/logo.png"},
        )
        project = VideoProject.objects.get(pk=clip.project_id)
        self.assertFalse(clip.style_outdated(project.render_style()))

    def test_a_clip_rendered_with_a_kit_that_was_deleted_renders_again_without_it(self):
        clip = self.make_clip()
        VideoProject.objects.filter(pk=clip.project_id).update(brand_kit=self.kit, add_subtitles=False)
        with self.engine(), self.assertLogs("apps.videos.services.brand_kit_render", level="WARNING"):
            render_clip_task.apply(args=[str(clip.id)])
        clip.refresh_from_db()
        self.assertEqual(clip.rendered_style["kit_logo"], "assets/logos/k/logo.png")

        self.kit.delete()

        project = VideoProject.objects.get(pk=clip.project_id)
        self.assertIsNone(project.brand_kit_id)
        # Its file still has the logo and the project no longer has a kit: it says so.
        self.assertTrue(clip.style_outdated(project.render_style()))
        VideoClip.objects.filter(pk=clip.pk).update(status=VideoClip.Status.DRAFT)
        VideoProject.objects.filter(pk=project.pk).update(status=VideoProject.Status.RENDERING)
        with self.engine():
            result = render_clip_task.apply(args=[str(clip.id)])
        self.assertTrue(result.successful())
        clip.refresh_from_db()
        self.assertEqual((clip.status, clip.rendered_style["kit_logo"]), (VideoClip.Status.COMPLETED, ""))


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
        # The old file is delivered again, without the logo the project now has.
        VideoClip.objects.filter(pk=clip.pk).update(status=DONE)
        VideoProject.objects.filter(pk=project.pk).update(status=VideoProject.Status.COMPLETED)
        self.assertEqual(self.flags(project), (True, [True]))

    def test_a_kit_that_changes_nothing_drawn_is_still_free_and_never_a_render(self):
        """Another name, accent, intro and outro; and, over a video without subtitles, other colors and font."""
        current = self.kit(watermark_logo="assets/logos/k/logo.png")
        project, _clip = self.whole_video()  # without subtitles
        VideoProject.objects.filter(pk=project.pk).update(brand_kit=current)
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
        project, (clip,) = self.finished(statuses=(DONE,), brand_kit=kit)  # rendered before the column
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
        project, _clips = self.finished(statuses=(DONE,), brand_kit=kit)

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
