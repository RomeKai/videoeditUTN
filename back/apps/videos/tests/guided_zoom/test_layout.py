"""
Zoom guiado: el layout ``guided_zoom`` de punta a punta (layouts/guided_zoom.py, services/guided_zoom/render.py),
su enganche en RenderEngine.compose_clip y el interruptor AI_GUIDED_ZOOM_ENABLED.
"""
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from django.test import override_settings
from moviepy import VideoClip

from apps.videos.services import guided_zoom
from apps.videos.services.guided_zoom import render as layout_module
from apps.videos.services.guided_zoom import ocr
from apps.videos.services.guided_zoom.camera import Window
from apps.videos.services.guided_zoom.render import frame_difference, keyframe_times, read_keyframes, render_window
from apps.videos.services.layouts import LAYOUT_REGISTRY, get_layout_strategy
from apps.videos.services.layouts.guided_zoom import GuidedZoomLayout

from .slide import BOXES, say, shown, slide
from .test_ocr import needs_tesseract

ON = override_settings(AI_GUIDED_ZOOM_ENABLED=True)
SCRIPT = say([(1.0, "pasan por el balanceador de carga"), (6.0, "y los datos van a la base de datos")])


def slide_clip(duration=12.0, width=1920, height=1080):
    frame = slide(width, height)
    return VideoClip(lambda t: frame, duration=duration).with_fps(12)


def fake_reading(frame):
    """The words of the slide without Tesseract: one word per label word, where the slide draws it."""
    words = []
    scale = frame.shape[1] / 1920
    for x, y, _w, _h, (first, second) in BOXES.values():
        for row, text in enumerate((first, second)):
            cursor = x + 30
            for piece in text.split():
                width = 22 * len(piece)
                words.append(ocr.OcrWord(piece, round(cursor * scale), round((y + 30 + 65 * row) * scale),
                                         round(width * scale), round(36 * scale), 95.0))
                cursor += width + 14
    return words


def planned(clip, words=SCRIPT, target=(608, 1080), **kwargs):
    strategy = get_layout_strategy("guided_zoom", *target, **kwargs)
    strategy.set_spoken_words(words)
    with patch.object(ocr, "available", return_value=True), \
            patch.object(ocr, "read_frame", side_effect=fake_reading) as read:
        path = strategy.camera_path(clip)
    return path, read


def test_the_layout_is_registered():
    assert LAYOUT_REGISTRY["guided_zoom"] is GuidedZoomLayout
    assert guided_zoom.LAYOUT == "guided_zoom"


def test_the_setting_is_off_by_default():
    from django.conf import settings

    assert settings.AI_GUIDED_ZOOM_ENABLED is False
    assert guided_zoom.is_enabled() is False


@ON
def test_the_camera_goes_to_each_box_that_is_named_and_back_to_the_default():
    path, read = planned(slide_clip())

    assert read.call_count == 1  # the slide never changes: one reading for its twelve keyframes
    assert path.at(0.0) == Window(960, 540, 1920)
    at_balancer, at_database = path.at(5.0), path.at(10.0)
    # A 9:16 window this narrow still shows the column from top to bottom: the box below comes along.
    assert shown(at_balancer) == {"balanceador", "cola"} and at_balancer.w < 700
    assert shown(at_database) == {"base", "clientes"} and at_database.w < 700


@pytest.mark.parametrize("why", ["setting_off", "static", "no_words", "no_tesseract"])
def test_the_screen_is_not_read_and_the_frame_is_the_default(why):
    clip = slide_clip(duration=4.0, width=640, height=360)
    strategy = get_layout_strategy("guided_zoom", 360, 640, static=(why == "static"))
    strategy.set_spoken_words([] if why == "no_words" else SCRIPT)

    with override_settings(AI_GUIDED_ZOOM_ENABLED=(why != "setting_off")), \
            patch.object(ocr, "available", return_value=(why != "no_tesseract")), \
            patch.object(ocr, "read_frame") as read, patch.object(clip, "get_frame", wraps=clip.get_frame) as decode:
        path = strategy.camera_path(clip)

    read.assert_not_called()
    decode.assert_not_called()
    assert path.is_static and path.at(2.0) == Window(320, 180, 640)


@ON
@pytest.mark.parametrize("target", [(608, 1080), (406, 720), (360, 360), (640, 360)])
def test_the_output_is_exactly_the_target_size_through_the_whole_move(target):
    clip = slide_clip(duration=8.0, width=640, height=360)
    strategy = get_layout_strategy("guided_zoom", *target)
    strategy.set_spoken_words(SCRIPT)
    with patch.object(ocr, "available", return_value=True), patch.object(ocr, "read_frame", side_effect=fake_reading):
        result = strategy.apply(clip)

    assert tuple(result.size) == target
    assert result.duration == pytest.approx(8.0)
    for t in (0.0, 1.9, 2.4, 5.0, 7.9):
        frame = result.get_frame(t)
        assert frame.shape == (target[1], target[0], 3) and frame.dtype == np.uint8


@ON
def test_the_frame_changes_when_the_camera_zooms_in():
    clip = slide_clip(duration=8.0, width=640, height=360)
    strategy = get_layout_strategy("guided_zoom", 360, 640)
    strategy.set_spoken_words(SCRIPT)
    with patch.object(ocr, "available", return_value=True), patch.object(ocr, "read_frame", side_effect=fake_reading):
        result = strategy.apply(clip)

    idle, zoomed = result.get_frame(0.0), result.get_frame(5.0)
    # Idle: the whole slide in a band in the middle, the blurred (darker) copy above and below.
    assert idle[320, 180].min() > 200 and idle[40, 180].max() < 200
    # Zoomed: the slide fills the frame from top to bottom.
    assert zoomed[40, 180].min() > 200 and zoomed[600, 180].min() > 200


def test_the_default_frame_is_the_source_fitted_and_the_closest_one_a_plain_crop():
    frame = slide(640, 360)
    fitted = render_window(frame, Window(320, 180, 640), 360, 640)
    band = fitted[219:421]  # 640x360 scaled to 360 wide is 202 px tall, centred
    assert band.shape[0] == 202 and abs(float(band.mean()) - float(frame.mean())) < 6

    crop = render_window(frame, Window(200, 180, 202.5), 360, 640)  # 202.5 x 360: the full height
    assert crop.shape == (640, 360, 3)
    expected = frame[:, 99:301]
    assert abs(float(crop.mean()) - float(expected.mean())) < 4


def test_keyframes_are_a_second_apart_and_capped_for_a_long_clip():
    assert keyframe_times(3.5) == [0.0, 1.0, 2.0, 3.0]
    assert keyframe_times(0) == []
    long = keyframe_times(600.0)
    assert len(long) == layout_module.MAX_KEYFRAMES and long[1] == pytest.approx(5.0)


def test_a_new_slide_is_read_again_and_the_reading_stops_at_its_budget():
    first, second = slide(640, 360), np.full((360, 640, 3), 30, dtype=np.uint8)
    clip = VideoClip(lambda t: first if t < 3 else second, duration=6.0).with_fps(12)
    read = MagicMock(return_value=[])

    assert [k.time for k in read_keyframes(clip, read=read)] == [0.0, 1.0, 2.0, 3.0, 4.0, 5.0]
    assert read.call_count == 2

    with patch.object(layout_module, "OCR_BUDGET_SECONDS", -1.0):
        assert read_keyframes(clip, read=read) == []


@needs_tesseract
@ON
def test_with_the_real_ocr_the_camera_follows_the_slide():
    from django.core.cache import cache

    cache.clear()
    clip = slide_clip()
    strategy = get_layout_strategy("guided_zoom", 608, 1080)
    strategy.set_spoken_words(SCRIPT)

    path = strategy.camera_path(clip)

    at_balancer, at_database = path.at(5.0), path.at(10.0)
    assert shown(at_balancer) == {"balanceador", "cola"}
    assert shown(at_database) == {"base", "clientes"}


class _Project:
    render_layout = "guided_zoom"
    gameplay_position = camera_selection_position = "center"
    manual_camera_x, manual_camera_y, manual_camera_zoom = 0.5, 0.2, 1.0
    editing_style = "dynamic"
    add_subtitles = False
    transcript_data = say([(8.0, "antes del clip"), (11.0, "el balanceador de carga"), (30.0, "después")])

    def layout_options(self):
        return {}

    def current_brand_kit(self):
        return None


def test_the_render_gives_the_layout_the_words_of_the_clip_with_its_own_times():
    from apps.videos.services.render_engine import RenderEngine

    clip_obj = MagicMock(start_time=10.0, end_time=22.0)
    source = slide_clip(duration=40.0, width=640, height=360)
    with patch("apps.videos.services.render_engine.VideoFileClip", return_value=source), \
            patch.object(GuidedZoomLayout, "set_spoken_words", autospec=True) as given, \
            patch.object(GuidedZoomLayout, "apply", autospec=True, return_value="rendered"):
        _original, final = RenderEngine.compose_clip(_Project(), clip_obj, "source.mp4", 360, 640)

    assert final == "rendered"
    words = given.call_args.args[1]
    assert [w["text"] for w in words] == ["el", "balanceador", "de", "carga"]
    assert words[0]["start"] == pytest.approx(1.0)


def test_another_layout_is_not_given_words():
    from apps.videos.services.render_engine import RenderEngine

    project = _Project()
    project.render_layout = "fit"
    source = slide_clip(duration=40.0, width=640, height=360)
    with patch("apps.videos.services.render_engine.VideoFileClip", return_value=source), \
            patch.object(GuidedZoomLayout, "set_spoken_words", autospec=True) as given:
        RenderEngine.compose_clip(project, MagicMock(start_time=10.0, end_time=22.0), "source.mp4", 360, 640)

    given.assert_not_called()


@ON
@pytest.mark.parametrize("broken", ["read_keyframes", "pick_targets"])
def test_an_unexpected_error_while_planning_renders_the_default_frame(broken, caplog):
    """Review of #231: anything but an OSError from Tesseract failed the whole clip."""
    clip = slide_clip(duration=4.0, width=640, height=360)
    strategy = get_layout_strategy("guided_zoom", 360, 640)
    strategy.set_spoken_words(SCRIPT)

    with patch.object(ocr, "available", return_value=True), patch.object(ocr, "read_frame", side_effect=fake_reading), \
            patch.object(layout_module, broken, side_effect=ValueError("texto de la pantalla")), \
            caplog.at_level("WARNING"):
        result = strategy.apply(clip)

    assert tuple(result.size) == (360, 640)
    assert result.get_frame(2.0).shape == (640, 360, 3)
    assert strategy.camera_path(VideoClip(lambda t: slide(640, 360), duration=1.0)).is_static
    assert "guided_zoom.plan_failed error=ValueError" in caplog.text
    assert "texto de la pantalla" not in caplog.text


@ON
def test_the_time_limit_of_the_render_is_never_swallowed():
    from celery.exceptions import SoftTimeLimitExceeded
    from django.core.cache import cache

    clip = slide_clip(duration=4.0, width=640, height=360)
    strategy = get_layout_strategy("guided_zoom", 360, 640)
    strategy.set_spoken_words(SCRIPT)
    with patch.object(ocr, "available", return_value=True), \
            patch.object(layout_module, "read_keyframes", side_effect=SoftTimeLimitExceeded()):
        with pytest.raises(SoftTimeLimitExceeded):
            strategy.apply(clip)

    frame = np.full((90, 160, 3), 200, dtype=np.uint8)
    for method in ("get", "set"):
        cache.clear()
        with patch.object(ocr.cache, method, side_effect=SoftTimeLimitExceeded()), \
                patch.object(ocr, "_run_tesseract", return_value=""):
            with pytest.raises(SoftTimeLimitExceeded):
                ocr.read_frame(frame)


def test_a_line_added_to_the_same_slide_is_read_again():
    """Review of #231: one more bullet changes the whole frame too little; it changes its own corner a lot."""
    from PIL import Image, ImageDraw, ImageFont
    from django.conf import settings

    before = slide()
    image = Image.fromarray(before)
    font = ImageFont.truetype(f"{settings.FONTS_DIR}/Montserrat-Bold.ttf", 40)
    ImageDraw.Draw(image).text((120, 900), "Monitoreo y alertas", font=font, fill=(20, 24, 40))
    after = np.asarray(image)
    clip = VideoClip(lambda t: before if t < 2 else after, duration=4.0).with_fps(12)
    read = MagicMock(return_value=[])

    read_keyframes(clip, read=read)

    assert read.call_count == 2
    thumbs = [layout_module._thumb(frame) for frame in (before, after)]
    assert float(np.abs(thumbs[0] - thumbs[1]).mean()) < layout_module.SAME_FRAME_DIFFERENCE  # the old measure missed it
    assert frame_difference(*thumbs) > layout_module.SAME_FRAME_DIFFERENCE
    # Compression noise of the same slide is still the same slide.
    noisy = np.clip(before.astype(np.int16) + np.random.default_rng(7).integers(-3, 4, before.shape), 0, 255).astype(np.uint8)
    assert frame_difference(layout_module._thumb(before), layout_module._thumb(noisy)) < layout_module.SAME_FRAME_DIFFERENCE
