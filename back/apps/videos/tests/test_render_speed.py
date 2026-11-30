"""
The render is faster without changing a pixel (the cloud demo: 2 vCPU, several minutes per clip).

- ``fast_composite`` composes the subtitles, the watermark and the panes of a layout only where
  they change the frame, and never evaluates the mask of an opaque composite. Its frames are
  compared here with MoviePy's own, value by value.
- ``RenderEngine.render_clip`` writes through it, with the preset and the quality of
  ``render_encode_options`` (``RENDER_FFMPEG_PRESET``, ``RENDER_FFMPEG_CRF``): without settings,
  the encode of always.
"""

import os
import tempfile
from unittest.mock import MagicMock, patch

import numpy as np
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from moviepy import ColorClip, CompositeVideoClip, ImageClip, VideoClip

from apps.users.models import Workspace
from apps.videos.models import VideoClip as ClipModel, VideoProject
from apps.videos.services import fast_composite
from apps.videos.services.fast_composite import accelerate, for_encoding
from apps.videos.services.render_engine import RenderEngine
from apps.videos.services.subtitle_engine import StyleConfig, SubtitleEngine
from apps.videos.services.watermark import apply_watermark
from apps.videos.utils.moviepy_utils import FFMPEG_PARAMS, RENDER_PRESET, RENDER_THREADS, render_encode_options

User = get_user_model()
ENGINE = "apps.videos.services.render_engine"
W, H = 202, 360
TIMES = (0.0, 0.25, 0.5, 0.99, 1.0, 1.5, 1.75, 2.4, 2.99)


def moving_video(width=W, height=H, duration=3.0):
    """A picture that changes with every pixel and every instant, so a misplaced layer shows."""
    yy, xx = np.mgrid[0:height, 0:width]

    def frame(t):
        shift = int(t * 40)
        return np.dstack([(xx + shift) % 256, (yy * 2 + shift) % 256, (xx + yy + 3 * shift) % 256]).astype("uint8")

    return VideoClip(frame, duration=duration).with_fps(24)


def soft_overlay(width, height, seed=3):
    """An image with a soft-edged mask (values all over 0..1), like antialiased text."""
    rng = np.random.default_rng(seed)
    picture = rng.integers(0, 256, size=(height, width, 3), dtype=np.uint8)
    mask = rng.random((height, width))
    mask[: height // 3] = 0.0
    mask[-(height // 3):] = 1.0
    return ImageClip(picture).with_mask(ImageClip(mask, is_mask=True))


def frames(clip, times=TIMES):
    return [np.array(clip.get_frame(t)) for t in times]


class FastCompositeFramesTests(SimpleTestCase):
    def assert_same_frames(self, build, times=TIMES):
        """``build()`` twice: MoviePy's frames of one, the accelerated frames of the other."""
        stock = frames(build(), times)
        fast_clip = accelerate(build())
        self.assertIsInstance(fast_clip.frame_function, fast_composite._FastFrames)
        fast = frames(fast_clip, times)
        for t, expected, got in zip(times, stock, fast):
            self.assertEqual(expected.shape, got.shape, f"t={t}")
            self.assertEqual(got.dtype, np.uint8)
            self.assertTrue(np.array_equal(expected, got), f"t={t}: the frame is not MoviePy's")
        return fast_clip

    def subtitled(self, video=None):
        video = video or moving_video()
        engine = SubtitleEngine(StyleConfig(
            font_path=os.path.join(settings.FONTS_DIR, "Montserrat-Bold.ttf"),
            font_size_percent=0.09, primary_color="#FFFF00", y_position_percent=0.85,
        ))
        return engine.add_subtitles(video, [
            {"text": "hola a todos", "start": 0.0, "end": 1.0},
            {"text": "esto es una prueba larguísima", "start": 1.0, "end": 1.75},
            {"text": "fin", "start": 2.0, "end": 3.0},
        ])

    def test_the_subtitles_and_the_watermark_of_a_render(self):
        clip = self.assert_same_frames(lambda: apply_watermark(self.subtitled()))
        # Both composites, the watermark and the subtitles under it, are accelerated.
        self.assertIsInstance(clip.clips[0].frame_function, fast_composite._FastFrames)

    def test_a_layout_made_of_panes_under_the_subtitles(self):
        def build():
            source = moving_video(320, 180)
            background = ColorClip(size=(W, H), color=(0, 0, 0), duration=3.0)
            top = source.cropped(x1=0, y1=0, width=160, height=180).resized(new_size=(W, H // 2))
            bottom = source.cropped(x1=160, y1=0, width=160, height=180).resized(new_size=(W - 40, H // 2 - 20))
            layout = CompositeVideoClip(
                [background, top.with_position((0, 0)), bottom.with_position((20, H // 2 + 10))], size=(W, H),
            )
            return apply_watermark(self.subtitled(layout))

        self.assert_same_frames(build)

    def test_layers_that_leave_the_frame_move_or_start_late(self):
        def build():
            return CompositeVideoClip([
                moving_video(),
                soft_overlay(120, 60).with_position((-40, -20)).with_duration(3.0),         # cut by the top left corner
                soft_overlay(120, 60, seed=5).with_position((W - 50, H - 30)).with_duration(3.0),  # by the bottom right
                soft_overlay(80, 40, seed=7).with_position((W + 10, 10)).with_duration(3.0),       # all outside
                soft_overlay(60, 60, seed=9).with_position(lambda t: (10 + 30 * t, 100 + 20 * t)).with_duration(3.0),
                ColorClip(size=(50, 30), color=(200, 10, 10)).with_position((W - 20, 150)).with_start(1.0).with_duration(1.0),
                soft_overlay(70, 50, seed=11).with_position(("center", "center")).with_start(0.5).with_duration(1.0),
            ], size=(W, H))

        self.assert_same_frames(build)

    def test_a_layer_whose_picture_and_mask_change_over_time(self):
        def build():
            yy, xx = np.mgrid[0:60, 0:90]
            picture = VideoClip(lambda t: np.dstack([xx + int(50 * t), yy, xx * 0 + 90]).astype("uint8"), duration=3.0)
            mask = VideoClip(lambda t: ((xx + yy + 40 * t) % 100) / 100.0, is_mask=True, duration=3.0)
            fading = soft_overlay(60, 30).with_duration(3.0)
            fading.mask = fading.mask.transform(lambda get_frame, t: get_frame(t) * min(1.0, t / 2.0))
            return CompositeVideoClip([
                moving_video(), picture.with_mask(mask).with_position((30, 40)), fading.with_position((100, 250)),
            ], size=(W, H))

        self.assert_same_frames(build)

    def test_a_translucent_layer_under_another_composite_keeps_its_transparency(self):
        # The inner composite does not cover its frame: its mask is not all ones and must be used.
        def build():
            inner = CompositeVideoClip(
                [soft_overlay(100, 80).with_position((20, 30)).with_duration(3.0),
                 ColorClip(size=(60, 60), color=(10, 200, 30), duration=3.0).with_position((90, 150))],
                size=(W, H),
            )
            return CompositeVideoClip([moving_video(), inner], size=(W, H))

        self.assert_same_frames(build)

    def test_a_frame_that_no_layer_covers_keeps_moviepys_transparent_background(self):
        def build():
            return CompositeVideoClip([
                ColorClip(size=(90, 70), color=(10, 200, 30)).with_position((30, 40)).with_start(0.5).with_duration(2.0),
                soft_overlay(100, 80).with_position((60, 80)).with_duration(1.5),
                moving_video(120, 100).with_position((70, 200)).with_start(1.0),
            ], size=(W, H)).with_duration(3.0)

        self.assert_same_frames(build)

    def test_a_first_clip_with_a_mask_used_as_the_background(self):
        def build():
            return CompositeVideoClip(
                [soft_overlay(W, H).with_duration(3.0), soft_overlay(50, 50, seed=4).with_position((5, 5)).with_duration(3.0)],
                size=(W, H), use_bgclip=True,
            )

        self.assert_same_frames(build)

    def test_what_it_cannot_do_exactly_is_left_to_moviepy(self):
        # A mask of another size than its picture (MoviePy crops or pads it) and a layer with four channels.
        def odd_mask():
            layer = ImageClip(np.full((40, 60, 3), 180, dtype=np.uint8))
            layer.mask = ImageClip(np.full((30, 50), 0.5), is_mask=True)
            return CompositeVideoClip([moving_video(), layer.with_position((10, 10)).with_duration(3.0)], size=(W, H))

        def four_channels():
            layer = VideoClip(lambda t: np.full((40, 60, 4), 120, dtype=np.uint8), duration=3.0)
            return CompositeVideoClip([moving_video(), layer.with_position((10, 10))], size=(W, H))

        for build in (odd_mask, four_channels):
            with self.subTest(build=build.__name__):
                clip = self.assert_same_frames(build)
                with patch.object(clip.frame_function, "stock", wraps=clip.frame_function.stock) as stock:
                    clip.get_frame(1.0)
                stock.assert_called_once()

    def test_an_unexpected_error_leaves_the_rest_of_the_clip_to_moviepy(self):
        stock = frames(apply_watermark(self.subtitled()))
        export = accelerate(apply_watermark(self.subtitled()))
        fast = export.frame_function
        with patch.object(fast, "_frame", side_effect=ZeroDivisionError("boom")) as broken, \
                self.assertLogs("apps.videos.services.fast_composite", level="WARNING") as logs:
            got = frames(export)
        broken.assert_called_once()  # after the first failure it does not try again
        self.assertEqual(len(logs.output), 1)
        self.assertIn("render.fast_composite_failed error=ZeroDivisionError", logs.output[0])
        self.assertNotIn("boom", logs.output[0])
        for expected, frame in zip(stock, got):
            self.assertTrue(np.array_equal(expected, frame))

    def test_an_error_of_a_layer_is_still_raised(self):
        armed = []

        def explode(t):
            if armed:
                raise OSError("the decoder died")
            return np.zeros((H, W, 3), dtype="uint8")

        export = accelerate(CompositeVideoClip([VideoClip(explode, duration=3.0).with_fps(24)], size=(W, H)))
        armed.append(True)
        with self.assertLogs("apps.videos.services.fast_composite", level="WARNING"), self.assertRaises(OSError):
            export.get_frame(1.0)

    def test_the_mask_of_an_opaque_composite_is_never_computed(self):
        # What made the render slow: the watermark evaluated the mask of the subtitles (and that
        # one the mask of the layout) for every frame, to find it was 1.0 everywhere.
        subtitled = self.subtitled()
        export = apply_watermark(subtitled)
        self.assertTrue(np.all(subtitled.mask.get_frame(1.2) == 1.0))
        accelerate(export)
        with patch.object(CompositeVideoClip, "frame_function", side_effect=AssertionError("MoviePy composed a frame")):
            for t in TIMES:
                export.get_frame(t)

    def test_a_subtitle_is_blended_over_its_own_rectangle_only(self):
        from PIL import Image

        export = accelerate(apply_watermark(self.subtitled()))
        sizes = []
        real = Image.alpha_composite

        def spy(under, over):
            sizes.append(under.size)
            return real(under, over)

        with patch("apps.videos.services.fast_composite.Image.alpha_composite", side_effect=spy):
            export.get_frame(1.2)
        self.assertEqual(len(sizes), 2)  # one subtitle and the logo
        self.assertTrue(all(w * h < W * H / 2 for w, h in sizes), sizes)

    # -- composites transformed after they were built (review of PR #235) --------------------
    # MoviePy returns a copy of the same class with its frame function replaced by the transform.

    @staticmethod
    def _stamp(picture):
        stamped = picture.copy()
        stamped[10:40, 10:60] = (255, 0, 255)
        return stamped

    def transformed(self):
        from moviepy.video.fx import CrossFadeIn

        return {
            "image_transform": lambda clip: clip.image_transform(self._stamp),
            "with_opacity": lambda clip: clip.with_opacity(0.5),
            "subclipped": lambda clip: clip.subclipped(0.5, 2.5),
            "CrossFadeIn": lambda clip: clip.with_effects([CrossFadeIn(1.0)]),
            "transform": lambda clip: clip.transform(lambda get_frame, t: get_frame(t)[::-1]),
        }

    def assert_transform_kept(self, build, times=(0.0, 0.3, 0.9, 1.2, 1.9)):
        stock = frames(build(), times)
        clip = accelerate(build())
        for t, expected, got in zip(times, stock, frames(clip, times)):
            self.assertTrue(np.array_equal(expected, got), f"t={t}: the transform was lost")
        return clip

    def test_a_transformed_composite_keeps_its_transform(self):
        for name, change in self.transformed().items():
            with self.subTest(transform=name):
                clip = self.assert_transform_kept(lambda: change(self.subtitled()))
                # with_opacity and CrossFadeIn only change the mask: the frames are still a composite's.
                if name in ("image_transform", "subclipped", "transform"):
                    self.assertNotIsInstance(clip.frame_function, fast_composite._FastFrames)

    def test_a_transformed_composite_under_the_watermark_keeps_its_transform(self):
        # The brand kit's logo (PR #230): image_transform over the subtitles, then the watermark.
        for name, change in self.transformed().items():
            with self.subTest(transform=name):
                clip = self.assert_transform_kept(lambda: apply_watermark(change(self.subtitled())))
                self.assertIsInstance(clip.frame_function, fast_composite._FastFrames)

    def test_a_transformed_mask_is_not_taken_for_ones(self):
        def build():
            layer = self.subtitled()
            layer.mask = layer.mask.image_transform(lambda values: values * 0.5)
            return CompositeVideoClip([ColorClip(size=(W, H), color=(200, 30, 30), duration=3.0), layer], size=(W, H))

        self.assert_transform_kept(build)

    def test_accelerating_before_the_transform_keeps_it_fast(self):
        stock = frames(apply_watermark(self.subtitled().image_transform(self._stamp)))
        subtitled = accelerate(self.subtitled())
        export = accelerate(apply_watermark(subtitled.image_transform(self._stamp)))
        with patch.object(CompositeVideoClip, "frame_function", side_effect=AssertionError("MoviePy composed a frame")):
            got = frames(export)
        for expected, frame in zip(stock, got):
            self.assertTrue(np.array_equal(expected, frame))

    def test_a_copy_of_an_accelerated_composite_still_has_its_layers_accelerated(self):
        inner = self.subtitled()
        outer = accelerate(apply_watermark(inner)).without_mask()
        inner.__dict__.pop("frame_function")
        accelerate(outer)
        self.assertIsInstance(inner.frame_function, fast_composite._FastFrames)

    def test_a_first_clip_of_another_size_used_as_the_background_is_left_to_moviepy(self):
        for size in ((120, 200), (W + 40, H + 60)):
            with self.subTest(size=size):
                def build():
                    return CompositeVideoClip(
                        [moving_video(*size), moving_video(),  # the second covers ``size``, not the background
                         soft_overlay(50, 50, seed=4).with_position((5, 5)).with_duration(3.0)],
                        size=(W, H), use_bgclip=True,
                    )

                self.assert_same_frames(build)

    def test_a_clip_that_is_not_a_composite_is_left_alone(self):
        video = moving_video()
        self.assertIs(accelerate(video), video)
        self.assertNotIsInstance(video.frame_function, fast_composite._FastFrames)


class ForEncodingTests(SimpleTestCase):
    def export(self):
        text = soft_overlay(80, 30).with_position((60, 300)).with_duration(3.0)
        return CompositeVideoClip([moving_video(), text], size=(W, H)).with_duration(3.0)

    def test_the_clip_goes_to_the_encoder_without_its_mask_and_with_the_same_frames(self):
        stock = frames(self.export())
        export = self.export()
        self.assertIsNotNone(export.mask)  # MoviePy's writer would compute it for every frame

        encoded = for_encoding(export)

        self.assertIsNone(encoded.mask)
        self.assertEqual(encoded.duration, export.duration)
        self.assertEqual(tuple(encoded.size), (W, H))
        for expected, got in zip(stock, frames(encoded)):
            self.assertTrue(np.array_equal(expected, got))

    def test_the_audio_goes_with_it(self):
        from moviepy import AudioClip

        export = self.export()
        export.audio = AudioClip(lambda t: 0 * t, duration=3.0, fps=44100)
        self.assertIs(for_encoding(export).audio.frame_function, export.audio.frame_function)

    @override_settings(RENDER_FAST_COMPOSITE=False)
    def test_the_setting_turns_it_off(self):
        export = self.export()
        self.assertIs(for_encoding(export), export)
        self.assertNotIn("frame_function", export.__dict__)
        self.assertIsNotNone(export.mask)

    def test_a_failure_leaves_the_clip_as_it_came(self):
        export = self.export()
        with patch("apps.videos.services.fast_composite.accelerate", side_effect=RuntimeError("boom")), \
                self.assertLogs("apps.videos.services.fast_composite", level="WARNING") as logs:
            self.assertIs(for_encoding(export), export)
        self.assertIn("render.fast_composite_unavailable error=RuntimeError", logs.output[0])
        self.assertNotIn("boom", logs.output[0])

    def test_something_that_is_not_a_moviepy_clip_is_returned_untouched(self):
        other = MagicMock()
        self.assertIs(for_encoding(other), other)
        other.without_mask.assert_not_called()

    def test_the_written_file_has_the_same_video_as_moviepys(self):
        """End to end, through FFmpeg: the H.264 stream is byte for byte the one MoviePy's path writes."""
        import hashlib
        import subprocess

        import imageio_ffmpeg

        def video_stream(clip, path):
            clip.write_videofile(path, codec="libx264", fps=24, preset="ultrafast", threads=1, audio=False,
                                 ffmpeg_params=["-pix_fmt", "yuv420p"], logger=None)
            raw = subprocess.run(
                [imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-i", path, "-c:v", "copy", "-bsf:v", "h264_mp4toannexb",
                 "-f", "h264", "-"], capture_output=True, check=True,
            ).stdout
            return hashlib.sha256(raw).hexdigest(), len(raw)

        def build():
            return CompositeVideoClip(
                [moving_video(96, 160, 0.5), soft_overlay(40, 20).with_position((30, 120)).with_duration(0.5)], size=(96, 160),
            ).with_duration(0.5)

        with tempfile.TemporaryDirectory() as folder:
            stock = video_stream(build(), os.path.join(folder, "stock.mp4"))
            fast = video_stream(for_encoding(build()), os.path.join(folder, "fast.mp4"))
        self.assertGreater(stock[1], 0)
        self.assertEqual(stock, fast)


class RenderEncodeOptionsTests(SimpleTestCase):
    DEFAULTS = {"preset": "medium", "threads": 4, "ffmpeg_params": ["-pix_fmt", "yuv420p"]}

    def test_by_default_the_encode_is_the_one_the_render_always_used(self):
        self.assertEqual(render_encode_options(), self.DEFAULTS)
        self.assertEqual((RENDER_PRESET, RENDER_THREADS, FFMPEG_PARAMS), ("medium", 4, ["-pix_fmt", "yuv420p"]))

    def test_the_settings_change_them(self):
        with override_settings(RENDER_FFMPEG_PRESET=" VeryFast ", RENDER_FFMPEG_CRF="21"):
            self.assertEqual(render_encode_options(), {
                "preset": "veryfast", "threads": 4, "ffmpeg_params": ["-pix_fmt", "yuv420p", "-crf", "21"],
            })
        self.assertEqual(FFMPEG_PARAMS, ["-pix_fmt", "yuv420p"])  # the constant is not touched

    def test_an_unknown_preset_is_logged_and_the_default_is_used(self):
        for value in ("rapidísimo", "placebo", "veryfast -crf 40"):
            with self.subTest(value=value), override_settings(RENDER_FFMPEG_PRESET=value), \
                    self.assertLogs("apps.videos.utils.moviepy_utils", level="WARNING") as logs:
                self.assertEqual(render_encode_options(), self.DEFAULTS)
            self.assertIn("render.unknown_preset", logs.output[0])
            self.assertNotIn(value, logs.output[0])

    def test_a_crf_inside_its_range_goes_to_ffmpeg_and_nothing_else_does(self):
        for value in (16, "18", 23, "30"):
            with self.subTest(value=value), override_settings(RENDER_FFMPEG_CRF=value):
                self.assertEqual(render_encode_options()["ffmpeg_params"], ["-pix_fmt", "yuv420p", "-crf", str(int(value))])
        for value in (0, 15, 31, 51, -1, "abc", "21 -vf scale=10:10", "21.5"):
            with self.subTest(value=value), override_settings(RENDER_FFMPEG_CRF=value), \
                    self.assertLogs("apps.videos.utils.moviepy_utils", level="WARNING") as logs:
                self.assertEqual(render_encode_options(), self.DEFAULTS)
            self.assertIn("render.bad_setting name=RENDER_FFMPEG_CRF", logs.output[0])
            self.assertNotIn(str(value), logs.output[0].split("name=")[0])
        for value in ("", None):
            with self.subTest(value=value), override_settings(RENDER_FFMPEG_CRF=value):
                self.assertEqual(render_encode_options(), self.DEFAULTS)

    def test_the_settings_exist_with_neutral_defaults(self):
        self.assertEqual((settings.RENDER_FFMPEG_PRESET, settings.RENDER_FFMPEG_CRF), ("", ""))
        self.assertIs(settings.RENDER_FAST_COMPOSITE, True)


class RenderClipEncodeTests(TestCase):
    """render_clip writes with those options, through for_encoding."""

    def setUp(self):
        user = User.objects.create_user(username="speed", email="speed@test.com", password="pw")
        workspace = Workspace.objects.create(name="Speed", owner=user)
        self.media = tempfile.TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        self.project = VideoProject.objects.create(
            workspace=workspace, uploaded_by=user, title="Speed",
            source_file="videos/raw/source.mp4", add_subtitles=False,
        )
        self.clip = ClipModel.objects.create(
            project=self.project, title="c", start_time=0, end_time=5, status=ClipModel.Status.RENDERING,
        )

    def render(self, rendered):
        layout = MagicMock()
        layout.apply.return_value = rendered
        with override_settings(MEDIA_ROOT=self.media.name), \
                patch(f"{ENGINE}.VideoFileClip") as video, \
                patch(f"{ENGINE}.get_layout_strategy", return_value=layout), \
                patch(f"{ENGINE}.project_needs_watermark", return_value=False), \
                patch("apps.videos.services.clip_media.make_clip_thumbnail", return_value=None), \
                patch("apps.videos.services.storage_service.CloudflareR2Manager.upload_video",
                      return_value="clips/key.mp4"):
            video.return_value.subclipped.return_value = MagicMock()
            return RenderEngine.render_clip(self.clip.id)

    def test_the_default_encode_is_the_same_as_before(self):
        rendered = MagicMock()
        self.assertTrue(self.render(rendered))
        kwargs = rendered.write_videofile.call_args.kwargs
        self.assertEqual(
            {k: kwargs[k] for k in ("codec", "audio_codec", "fps", "preset", "threads", "ffmpeg_params")},
            {"codec": "libx264", "audio_codec": "aac", "fps": 24, "preset": "medium", "threads": 4,
             "ffmpeg_params": ["-pix_fmt", "yuv420p"]},
        )

    @override_settings(RENDER_FFMPEG_PRESET="veryfast", RENDER_FFMPEG_CRF="21")
    def test_the_preset_and_the_quality_of_the_settings_reach_the_encoder(self):
        rendered = MagicMock()
        self.render(rendered)
        kwargs = rendered.write_videofile.call_args.kwargs
        self.assertEqual((kwargs["preset"], kwargs["threads"]), ("veryfast", 4))
        self.assertEqual(kwargs["ffmpeg_params"], ["-pix_fmt", "yuv420p", "-crf", "21"])
        # Nothing else of the encode changes: no bitrate, the same codecs and frame rate.
        self.assertNotIn("bitrate", kwargs)
        self.assertEqual((kwargs["codec"], kwargs["audio_codec"], kwargs["fps"]), ("libx264", "aac", 24))

    def test_a_real_composite_is_written_without_its_mask_and_accelerated(self):
        def build():
            return CompositeVideoClip(
                [moving_video(), soft_overlay(80, 30).with_position((60, 300)).with_duration(3.0)], size=(W, H),
            ).with_duration(3.0)

        written = []

        def write(clip, path, **kwargs):
            # What MoviePy's writer would see: the mask, the frame function and a frame.
            written.append((clip.mask, clip.frame_function, np.array(clip.get_frame(1.0))))
            with open(path, "wb") as handle:
                handle.write(b"video")

        with patch.object(VideoClip, "write_videofile", autospec=True, side_effect=write):
            self.assertTrue(self.render(build()))

        self.assertEqual(len(written), 1)
        mask, frame_function, frame = written[0]
        self.assertIsNone(mask)
        self.assertIsInstance(frame_function, fast_composite._FastFrames)
        self.assertTrue(np.array_equal(frame, build().get_frame(1.0)))

    @override_settings(RENDER_FFMPEG_PRESET="veryfast", RENDER_FFMPEG_CRF="20")
    def test_a_real_composite_is_encoded_with_the_options_of_the_settings(self):
        """No mocks between the composite and FFmpeg: the file exists, with the size and the frames of the clip."""
        from moviepy import VideoFileClip

        composite = CompositeVideoClip(
            [moving_video(96, 160, 1.0), soft_overlay(40, 20).with_position((30, 120)).with_duration(1.0)], size=(96, 160),
        ).with_duration(1.0)
        expected = np.array(composite.get_frame(0.5)).astype(int)
        seen = {}

        def upload(local_file_path, **kwargs):
            with VideoFileClip(local_file_path) as written:
                seen.update(size=tuple(written.size), fps=written.fps, frames=round(written.duration * written.fps),
                            frame=np.array(written.get_frame(0.5)).astype(int))
            return "clips/key.mp4"

        layout = MagicMock()
        layout.apply.return_value = composite
        with override_settings(MEDIA_ROOT=self.media.name), \
                patch(f"{ENGINE}.VideoFileClip") as video, \
                patch(f"{ENGINE}.get_layout_strategy", return_value=layout), \
                patch(f"{ENGINE}.project_needs_watermark", return_value=False), \
                patch("apps.videos.services.clip_media.make_clip_thumbnail", return_value=None), \
                patch(f"{ENGINE}.render_encode_options", wraps=render_encode_options) as options, \
                patch("apps.videos.services.storage_service.CloudflareR2Manager.upload_video", side_effect=upload):
            video.return_value.subclipped.return_value = MagicMock()
            self.assertTrue(RenderEngine.render_clip(self.clip.id))

        options.assert_called_once()
        self.assertEqual((seen["size"], seen["fps"], seen["frames"]), ((96, 160), 24, 24))
        # Lossy, but the same picture: the overlay and the video are where the composite has them.
        self.assertLess(np.abs(seen["frame"] - expected).mean(), 12)
