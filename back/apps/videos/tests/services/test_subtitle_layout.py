"""
Rehearsal 8: at 9:16 (406x720) the «Podcast» preset's large subtitles were cut at the frame
edges («video, toda», «subtitles. T»: TextClip broke long words in the middle and drew lines
wider than its box) and a three-line caption ran off the bottom. Its last line also lost its
descenders: TextClip measured the block from the glyphs drawn, shorter than the line it draws.

The block now wraps on spaces inside the safe box, shrinks only when a word or its lines do
not fit, and stays inside the frame at any format, resolution, size, position and number of
words (SubtitleEngine.generate_subtitle_clips, fit_subtitle).
"""
import os
import shutil
import tempfile
from unittest.mock import patch

import numpy as np
from django.conf import settings
from django.test import SimpleTestCase

from apps.videos.services.render_engine import RenderEngine
from apps.videos.services.subtitle_engine import (
    SAFE_BOTTOM_RATIO,
    SAFE_TOP_RATIO,
    SAFE_WIDTH_RATIO,
    StyleConfig,
    SubtitleEngine,
    MAX_TOP_RATIO,
    MIN_FONT_PX,
    MIN_FONT_RATIO,
    SubtitleSegment,
    _wrap_words,
    fit_subtitle,
    layout_at,
)
from apps.videos.utils.moviepy_utils import ensure_even

FONT = os.path.join(settings.FONTS_DIR, "Montserrat-Bold.ttf")
# The maps of RenderEngine.compose_clip.
SIZES = {"small": 0.04, "medium": 0.06, "large": 0.09}
POSITIONS = {"top": 0.20, "center": 0.50, "bottom": 0.85}
# Worst cases from 1 to 10 words: long words, the rehearsal's captions, accents and descenders.
TEXTS = (
    "internacionalización,",
    "demo video, today",
    "add subtitles. This",
    "Ágil, ¿jugás? Ñandú yogur",
    "¿Qué pasaría si todas las personas compartieran exactamente sus conocimientos?",
)

# A whole-video burn-in (render_video_segments) gives one segment per approved part: tens of words.
SPEECH = (
    "Hola a todos y bienvenidos de nuevo al canal hoy vamos a hablar de cómo ahorrar dinero todos los "
    "meses sin dejar de disfrutar de las cosas que más te gustan primero tenés que saber exactamente "
    "cuánto gastás porque si no medís no podés mejorar después armá un presupuesto realista"
).split()


def engine(size="large", position="bottom"):
    return SubtitleEngine(StyleConfig(
        font_path=FONT, font_size_percent=SIZES[size], primary_color="#FFFF00",
        y_position_percent=POSITIONS[position],
    ))


def clips_for(texts, width, height, size="large", position="bottom"):
    segments = [SubtitleSegment(start=i, end=i + 1, text=text) for i, text in enumerate(texts)]
    return engine(size, position).generate_subtitle_clips(segments, width, height)


class FitSubtitleTests(SimpleTestCase):
    def test_a_text_that_fits_keeps_its_size_and_its_lines(self):
        layout = fit_subtitle("yoga y juegos", FONT, 66, max_width=346, max_height=180)

        self.assertEqual((layout.font_size, layout.text), (66, "yoga y\njuegos"))

    def test_a_word_wider_than_the_box_shrinks_the_font_and_is_never_split(self):
        layout = fit_subtitle("internacionalización, responsabilidades", FONT, 66, max_width=346, max_height=180)

        self.assertLess(layout.font_size, 66)
        self.assertEqual(layout.text.split(), ["internacionalización,", "responsabilidades"])
        self.assertEqual(layout.lines, 2)

    def test_the_lines_never_go_past_the_height_of_the_box(self):
        text = TEXTS[-1]
        roomy = fit_subtitle(text, FONT, 66, max_width=346, max_height=540)
        tight = fit_subtitle(text, FONT, 66, max_width=346, max_height=180)

        self.assertLessEqual(roomy.height, 540)
        self.assertLessEqual(tight.height, 180)
        self.assertLess(tight.font_size, roomy.font_size)
        self.assertEqual(tight.text.split(), text.split())

    def test_the_old_breaks_inside_words_are_gone(self):
        # TextClip's own wrap gave «Welcom\ne to this» and «demo\nvideo, toda\ny».
        for text in ("Welcome to this", "demo video, today"):
            with self.subTest(text=text):
                layout = fit_subtitle(text, FONT, 66, max_width=346, max_height=180)
                self.assertEqual(layout.text.split(), text.split())

    def test_a_word_that_never_fits_is_split_only_at_the_smallest_font(self):
        word = "a" * 200
        layout = fit_subtitle(word, FONT, 66, max_width=346, max_height=180, min_font_size=9)

        self.assertEqual(layout.font_size, 9)
        self.assertEqual(layout.text.replace("\n", ""), word)
        self.assertGreater(layout.lines, 1)


class FontSearchTests(SimpleTestCase):
    """
    Review of #214: the size went down 1 px at a time, wrapping every word again at each step, and a
    whole-video burn-in of 60 segments x 40 words took 23-40 s instead of 7-12 s. It is binary-searched.
    """

    def boxes(self):
        for aspect in ("9:16", "1:1", "16:9"):
            for resolution in ("720p", "1080p"):
                width, height = RenderEngine._get_target_resolution(aspect, resolution)
                for size, ratio in SIZES.items():
                    for position, top in POSITIONS.items():
                        yield (aspect, resolution, size, position), ensure_even(height * ratio), {
                            "max_width": ensure_even(width * SAFE_WIDTH_RATIO),
                            "max_height": int(height * SAFE_BOTTOM_RATIO) - ensure_even(height * min(top, MAX_TOP_RATIO)),
                            "min_font_size": max(MIN_FONT_PX, round(height * MIN_FONT_RATIO)),
                        }

    def test_it_finds_the_size_a_step_by_step_search_finds(self):
        texts = TEXTS + (" ".join(SPEECH[:40]),)
        for case, base, box in self.boxes():
            for text in texts:
                words = text.split()

                def at(size, words=words, box=box):
                    return layout_at(words, FONT, size, box["max_width"], box["max_height"], 1, 10, box["min_font_size"])

                step_by_step = next(
                    (found for size in range(base, box["min_font_size"], -1) if (found := at(size)) is not None),
                    None,
                ) or at(box["min_font_size"])
                with self.subTest(case=case, words=len(words)):
                    self.assertEqual(fit_subtitle(text, FONT, base, **box), step_by_step)

    def test_a_long_segment_tries_a_few_sizes_only(self):
        words = " ".join((SPEECH * 3)[:120])
        width, height = RenderEngine._get_target_resolution("9:16", "1080p")
        with patch("apps.videos.services.subtitle_engine._wrap_words", wraps=_wrap_words) as wrapped:
            layout = fit_subtitle(
                words, FONT, ensure_even(height * SIZES["large"]), max_width=ensure_even(width * SAFE_WIDTH_RATIO),
                max_height=int(height * SAFE_BOTTOM_RATIO) - ensure_even(height * MAX_TOP_RATIO),
                min_font_size=max(MIN_FONT_PX, round(height * MIN_FONT_RATIO)),
            )

        self.assertLess(layout.font_size, 98)
        # The words are wrapped once per size tried: the first one, then a binary search between the
        # smallest and it (at most 1 + 7 for 98 px). Stepping down 1 px at a time wrapped them 50 times.
        self.assertLessEqual(wrapped.call_count, 8)


class SubtitleBlockStaysInsideTests(SimpleTestCase):
    def assert_inside(self, clip, width, height, text):
        mask = clip.mask.get_frame(0)
        clip_w, clip_h = clip.size
        x, y = clip.pos(0)
        x = (width - clip_w) / 2 if x == "center" else x
        # Nothing drawn on the border of the subtitle image: no letter was cut.
        for edge, name in ((mask[:, 0], "left"), (mask[:, -1], "right"), (mask[0], "top"), (mask[-1], "bottom")):
            self.assertLess(edge.max(), 0.02, f"{text!r} is cut on the {name}")
        # The box in the side margins, the block in the safe height.
        self.assertGreaterEqual(x, (width - ensure_even(width * SAFE_WIDTH_RATIO)) / 2 - 1)
        self.assertLessEqual(x + clip_w, width)
        self.assertGreaterEqual(y, round(height * SAFE_TOP_RATIO))
        self.assertLessEqual(y + clip_h, int(height * SAFE_BOTTOM_RATIO))

    def test_every_format_resolution_size_and_position(self):
        for aspect in ("9:16", "1:1", "16:9"):
            for resolution in ("720p", "1080p"):
                width, height = RenderEngine._get_target_resolution(aspect, resolution)
                for size in SIZES:
                    for position in POSITIONS:
                        clips = clips_for(TEXTS, width, height, size, position)
                        self.assertEqual(len(clips), len(TEXTS))
                        for clip, text in zip(clips, TEXTS):
                            with self.subTest(aspect=aspect, resolution=resolution, size=size, position=position, text=text):
                                self.assert_inside(clip, width, height, text)
                                self.assertEqual(clip.text.split(), text.split())

    def test_one_to_ten_words_per_segment(self):
        words = TEXTS[-1].split()
        width, height = RenderEngine._get_target_resolution("9:16", "720p")
        texts = [" ".join(words[:count]) for count in range(1, len(words) + 1)]
        for position in POSITIONS:
            for clip, text in zip(clips_for(texts, width, height, "large", position), texts):
                with self.subTest(position=position, words=len(text.split())):
                    self.assert_inside(clip, width, height, text)

    def test_a_text_that_fits_keeps_today_size_and_position(self):
        # 9:16 at 720p, large at the bottom: the font of 9 % of the height and the top at 70 %.
        clip, = clips_for(["yoga y juegos"], 406, 720)

        self.assertEqual(clip.pos(0), ("center", 504))
        self.assertEqual(clip.size[0], 346)
        self.assertEqual(clip.text, "yoga y\njuegos")


class RenderedFrameTests(SimpleTestCase):
    """A real encode, as RenderEngine.render_clip writes it, read back with ffmpeg."""

    def test_the_text_of_the_rendered_frames_stays_inside_the_margins(self):
        if shutil.which("ffmpeg") is None:
            self.skipTest("ffmpeg is not installed")
        from moviepy import ColorClip, VideoFileClip

        from apps.videos.utils.moviepy_utils import FFMPEG_PARAMS, RENDER_CODEC, RENDER_FPS

        width, height, background = 406, 720, (20, 40, 110)
        texts = ["internacionalización,", "demo video, today", TEXTS[-1]]
        segments = [{"text": text, "start": float(i), "end": i + 1.0} for i, text in enumerate(texts)]
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        path = os.path.join(folder, "subtitles.mp4")
        video = engine().add_subtitles(ColorClip((width, height), color=background, duration=len(texts)), segments)
        video.write_videofile(path, codec=RENDER_CODEC, fps=RENDER_FPS, preset="ultrafast", audio=False,
                              ffmpeg_params=FFMPEG_PARAMS, logger=None)

        margin = (width - ensure_even(width * SAFE_WIDTH_RATIO)) / 2
        with VideoFileClip(path) as rendered:
            for i, text in enumerate(texts):
                frame = rendered.get_frame(i + 0.5).astype(int)
                ys, xs = np.where(np.abs(frame - np.array(background)).sum(axis=2) > 60)
                with self.subTest(text=text):
                    self.assertTrue(len(xs), "no text in the frame")
                    self.assertGreaterEqual(xs.min(), margin - 1)
                    self.assertLessEqual(xs.max(), width - margin)
                    self.assertGreaterEqual(ys.min(), round(height * SAFE_TOP_RATIO))
                    self.assertLessEqual(ys.max(), int(height * SAFE_BOTTOM_RATIO))
