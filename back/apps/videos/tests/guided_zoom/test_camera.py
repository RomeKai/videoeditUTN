"""Zoom guiado: de los objetivos a un recorrido de cámara suave (services/guided_zoom/camera.py)."""
import numpy as np
import pytest

from apps.videos.services.guided_zoom import camera
from apps.videos.services.guided_zoom.camera import Frame, Window, build_path, desired_windows, window_for
from apps.videos.services.guided_zoom.matching import Box, TargetSpan

HD_TO_VERTICAL = Frame(src_w=1920, src_h=1080, target_w=1080, target_h=1920)
LEFT, RIGHT = Box(150, 290, 450, 90), Box(1350, 680, 360, 90)


def speeds(path, default_w):
    dt = np.diff(path.times)
    pan = np.hypot(np.diff(path.cx), np.diff(path.cy)) / dt / default_w
    zoom = np.abs(np.diff(path.w)) / dt / default_w
    return pan, zoom


def test_the_default_window_holds_the_whole_frame_whatever_the_output():
    assert HD_TO_VERTICAL.default == Window(960, 540, 1920)
    assert window_for(None, HD_TO_VERTICAL) == HD_TO_VERTICAL.default
    # A vertical source in a horizontal output: the height decides.
    wide = Frame(src_w=720, src_h=1280, target_w=1280, target_h=720)
    assert wide.default.height(wide.aspect) == pytest.approx(1280)
    assert wide.default.w >= 720


@pytest.mark.parametrize("box", [LEFT, RIGHT, Box(900, 500, 200, 40), Box(0, 0, 60, 20), Box(1800, 1040, 120, 40)])
def test_the_window_holds_the_target_with_margin_inside_the_frame(box):
    frame = HD_TO_VERTICAL
    window = window_for(box, frame)
    crop = window.box(frame.aspect)

    assert crop.w / crop.h == pytest.approx(9 / 16)
    assert crop.x <= box.x and box.x2 <= crop.x2 and crop.y <= box.y and box.y2 <= crop.y2
    assert 0 <= crop.x and crop.x2 <= frame.src_w
    if crop.h <= frame.src_h:
        assert 0 <= crop.y and crop.y2 <= frame.src_h
    else:
        assert window.cy == frame.src_h / 2


@pytest.mark.parametrize("frame", [
    HD_TO_VERTICAL,
    Frame(src_w=1920, src_h=1080, target_w=406, target_h=720),
    Frame(src_w=1280, src_h=720, target_w=1216, target_h=2160),
    Frame(src_w=640, src_h=360, target_w=360, target_h=360),
])
def test_the_zoom_is_capped_so_a_tiny_target_is_not_pixelated(frame):
    window = window_for(Box(300, 200, 12, 6), frame)

    assert frame.target_w / window.w <= camera.MAX_UPSCALE + 1e-9 or window.w == pytest.approx(frame.default.w)
    assert frame.default.w / window.w <= camera.MAX_ZOOM + 1e-9
    assert window.w <= frame.default.w


def test_a_target_wider_than_the_closest_zoom_gets_a_wider_window():
    wide = Box(200, 400, 1400, 60)
    window = window_for(wide, HD_TO_VERTICAL)

    assert window.w == pytest.approx(1400 * (1 + 2 * camera.MARGIN))
    assert window_for(Box(0, 0, 1920, 1080), HD_TO_VERTICAL) == HD_TO_VERTICAL.default


def test_without_targets_the_camera_does_not_move():
    path = build_path([TargetSpan(0.0, 8.0, None)], HD_TO_VERTICAL, 8.0)

    assert path.is_static
    assert path.at(0) == path.at(4.2) == path.at(8) == HD_TO_VERTICAL.default
    assert build_path([], HD_TO_VERTICAL, 0.0).at(0) == HD_TO_VERTICAL.default


def test_the_camera_reaches_each_target_and_comes_back():
    spans = [TargetSpan(0, 2, None), TargetSpan(2, 6, LEFT), TargetSpan(6, 10, RIGHT), TargetSpan(10, 16, None)]
    path = build_path(spans, HD_TO_VERTICAL, 16.0)

    assert path.at(1.9) == HD_TO_VERTICAL.default
    for moment, box in ((5.9, LEFT), (9.9, RIGHT)):
        window, wanted = path.at(moment), window_for(box, HD_TO_VERTICAL)
        assert window.cx == pytest.approx(wanted.cx, abs=2) and window.cy == pytest.approx(wanted.cy, abs=2)
        assert window.w == pytest.approx(wanted.w, abs=2)
    assert path.at(15.9).w == pytest.approx(1920, abs=3)
    assert not path.is_static


def test_the_camera_never_exceeds_its_speed_limits_nor_jumps():
    spans = [TargetSpan(0, 1, None), TargetSpan(1, 2.5, LEFT), TargetSpan(2.5, 4, RIGHT), TargetSpan(4, 5.5, LEFT), TargetSpan(5.5, 9, None)]
    path = build_path(spans, HD_TO_VERTICAL, 9.0)
    pan, zoom = speeds(path, HD_TO_VERTICAL.default.w)

    # Each axis is limited on its own: the diagonal is at most sqrt(2) times one.
    assert pan.max() <= camera.MAX_PAN_SPEED * np.sqrt(2) + 1e-6
    assert zoom.max() <= camera.MAX_ZOOM_SPEED + 1e-6
    # No jump in speed from one sample to the next (an eased move, not a cut).
    assert np.abs(np.diff(np.diff(path.cx))).max() < 0.02 * HD_TO_VERTICAL.default.w
    # The first sample after a change barely moves.
    start = int(1.0 * camera.PATH_FPS)
    assert abs(path.cx[start + 1] - path.cx[start]) < 0.01 * HD_TO_VERTICAL.default.w


def test_the_camera_does_not_overshoot_nor_shake_on_the_way():
    path = build_path([TargetSpan(0, 1, None), TargetSpan(1, 8, RIGHT)], HD_TO_VERTICAL, 8.0)
    wanted = window_for(RIGHT, HD_TO_VERTICAL)
    moving = path.times >= 1.0

    assert np.all(np.diff(path.cx[moving]) >= -1e-9) and path.cx.max() <= wanted.cx + 1e-6  # right, never back
    assert np.all(np.diff(path.w[moving]) <= 1e-9) and path.w.min() >= wanted.w - 1e-6  # in, never out
    # Still once it arrives.
    arrived = path.times >= 6.0
    assert np.ptp(path.cx[arrived]) < 0.5 and np.ptp(path.w[arrived]) < 0.5


def test_a_target_already_in_the_window_at_a_similar_zoom_does_not_move_the_camera():
    first = Box(700, 300, 420, 60)
    just_below = Box(700, 380, 420, 60)
    windows = desired_windows(
        [TargetSpan(0, 3, first), TargetSpan(3, 6, just_below), TargetSpan(6, 9, RIGHT)], HD_TO_VERTICAL,
    )

    assert windows[1] == windows[0]
    assert windows[2] != windows[0]
    # A small target inside a wide window is zoomed into, not left small.
    wide, small = Box(200, 400, 1400, 60), Box(800, 410, 150, 40)
    windows = desired_windows([TargetSpan(0, 3, wide), TargetSpan(3, 6, small)], HD_TO_VERTICAL)
    assert windows[1].w < camera.KEEP_ZOOM * windows[0].w
