"""
«Diseño automático por escena» (layout ``auto``, services/layout_auto).

- El corte en escenas: cortes, fundidos, largo mínimo.
- La clasificación sobre cuadros de prueba: una diapositiva y un editor de
  código dibujados acá, y una foto real (fixtures/layout_auto).
- La tabla escena -> layout y la unión de vecinas.
- El armado: los tramos cubren el clip entero y el audio es uno solo.
- El interruptor ``AI_AUTO_LAYOUT_ENABLED``: apagado, la API lo rechaza y
  /pricing/ dice que no se ofrece.
"""
import os
from types import SimpleNamespace

import numpy as np
import pytest
from django.conf import settings
from django.test import override_settings
from django.urls import reverse
from PIL import Image, ImageDraw, ImageFont
from rest_framework.test import APITestCase

from apps.videos.models import VideoProject
from apps.videos.serializers import VideoProjectSerializer
from apps.videos.services.layout_auto import AUTO_LAYOUT_DISABLED, auto_layout_enabled
from apps.videos.services.layout_auto import classify, layout as auto_layout
from apps.videos.services.layout_auto.choose import (
    BLURRED, FILL, SCREEN_FACE, VERSUS, PlannedScene, choose_layout, plan_scenes,
)
from apps.videos.services.layout_auto.classify import SceneInfo
from apps.videos.services.layout_auto.scenes import (
    MIN_SCENE_SECONDS, Scene, detect_scenes, find_cuts, frame_signature, refine_cut, split_scenes,
)
from apps.videos.services.layouts import LAYOUT_REGISTRY, get_layout_strategy

from .test_api import PrivateVideoProjectAPITests

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "layout_auto")
FONT = os.path.join(settings.FONTS_DIR, "Montserrat-Bold.ttf")
W, H = 1280, 720


# --- cuadros de prueba --------------------------------------------------------


def photo(w=W, h=H):
    """La foto de fixtures como toma de cámara 16:9 (recorte centrado)."""
    image = Image.open(os.path.join(FIXTURES, "astronauta.jpg")).convert("RGB")
    scale = max(w / image.width, h / image.height)
    image = image.resize((int(image.width * scale) + 1, int(image.height * scale) + 1), Image.LANCZOS)
    x, y = (image.width - w) // 2, (image.height - h) // 4
    return np.asarray(image.crop((x, y, x + w, y + h)))


def slide(lines=5, title=True):
    image = Image.new("RGB", (W, H), (250, 250, 247))
    draw = ImageDraw.Draw(image)
    if title:
        draw.rectangle((0, 0, W, 96), fill=(28, 63, 148))
        draw.text((60, 22), "Cómo funciona el diseño automático", font=ImageFont.truetype(FONT, 44), fill="white")
    font = ImageFont.truetype(FONT, 34)
    for i in range(lines):
        draw.text((90, 160 + i * 84), f"{i + 1}. Una línea de texto de la diapositiva", font=font, fill=(30, 30, 30))
    return np.asarray(image)


def code_screen():
    image = Image.new("RGB", (W, H), (30, 30, 36))
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(FONT, 20)
    for i in range(22):
        draw.text((40 + 30 * (i % 3), 20 + i * 31), f"def paso_{i}(clip): return clip.subclipped({i}, {i + 2})",
                  font=font, fill=(200, 220, 160))
    return np.asarray(image)


def plain_wall():
    """Una pared lisa con un degradé suave: fondo liso, ningún borde."""
    xs = np.linspace(150, 180, W, dtype=np.float32)
    return np.repeat(np.repeat(xs[None, :, None], H, axis=0), 3, axis=2).astype(np.uint8)


# --- escenas ------------------------------------------------------------------


class TestSplitScenes:
    def test_the_scenes_cover_the_clip_without_gaps(self):
        scenes = split_scenes([5.0, 10.0], 15.0)
        assert scenes == [Scene(0.0, 5.0), Scene(5.0, 10.0), Scene(10.0, 15.0)]
        assert all(a.end == b.start for a, b in zip(scenes, scenes[1:]))

    def test_a_cut_too_close_to_the_previous_one_is_dropped(self):
        # Un flash de medio segundo (corte en 5 y en 5,5): una sola escena cambia ahí.
        assert split_scenes([5.0, 5.5, 9.0], 12.0) == [Scene(0.0, 5.0), Scene(5.0, 9.0), Scene(9.0, 12.0)]

    def test_no_scene_is_shorter_than_the_minimum_at_either_end(self):
        scenes = split_scenes([1.0, 6.0, 11.5], 12.0)
        assert scenes == [Scene(0.0, 6.0), Scene(6.0, 12.0)]
        assert all(scene.duration >= MIN_SCENE_SECONDS for scene in scenes)

    def test_a_clip_without_cuts_is_one_scene(self):
        assert split_scenes([], 8.0) == [Scene(0.0, 8.0)]

    def test_many_cuts_never_flicker(self):
        cuts = [i * 0.25 for i in range(1, 80)]
        scenes = split_scenes(cuts, 20.0)
        assert all(scene.duration >= MIN_SCENE_SECONDS for scene in scenes)
        assert scenes[0].start == 0.0 and scenes[-1].end == 20.0


def _sig(level):
    return np.full((36, 64), level, dtype=np.float32)


class TestFindCuts:
    def test_a_hard_cut_is_where_the_frame_changes(self):
        times = [i * 0.25 for i in range(12)]
        sigs = [_sig(0.2)] * 6 + [_sig(0.8)] * 6
        assert find_cuts(times, sigs) == [6]

    def test_small_movement_is_not_a_cut(self):
        times = [i * 0.25 for i in range(12)]
        sigs = [_sig(0.2 + 0.01 * (i % 2)) for i in range(12)]
        assert find_cuts(times, sigs) == []

    def test_a_fade_is_one_cut_inside_it(self):
        # Un fundido de 2 s: ningún paso llega al umbral de corte, pero en un segundo cambió mucho.
        times = [i * 0.25 for i in range(40)]
        levels = [0.2] * 16 + [0.2 + 0.08 * i for i in range(1, 9)] + [0.84] * 16
        cuts = find_cuts(times, [_sig(level) for level in levels])
        assert cuts and all(16 <= cut <= 24 for cut in cuts)
        scenes = split_scenes([times[cut] for cut in cuts], 10.0)
        assert len(scenes) == 2
        assert 4.0 <= scenes[0].end <= 6.0

    def test_a_slow_pan_is_not_a_cut(self):
        times = [i * 0.25 for i in range(40)]
        sigs = [_sig(0.2 + 0.01 * i) for i in range(40)]  # 0,04 por segundo
        assert find_cuts(times, sigs) == []


def _two_color_clip(cut_at, duration, flash=None):
    from moviepy import VideoClip

    def make_frame(t):
        frame = np.zeros((90, 160, 3), dtype=np.uint8)
        if flash and flash[0] <= t < flash[1]:
            frame[:] = 255
        elif t >= cut_at:
            frame[:] = (200, 200, 200)
        else:
            frame[:] = (30, 30, 30)
        return frame

    return VideoClip(make_frame, duration=duration).with_fps(24)


class TestDetectScenes:
    def test_the_cut_is_found_to_the_frame(self):
        clip = _two_color_clip(cut_at=3.1, duration=8)
        scenes = detect_scenes(clip)
        assert len(scenes) == 2
        assert scenes[0].end == pytest.approx(3.1, abs=1 / 24 + 1e-6)
        assert scenes[0].end >= 3.1  # nunca un cuadro de la escena nueva con el layout de la anterior
        assert (scenes[0].start, scenes[1].end) == (0.0, 8.0)

    def test_a_flash_does_not_make_a_short_scene(self):
        # Medio segundo en blanco: a lo sumo parte el clip en dos, nunca deja una escena de medio segundo.
        clip = _two_color_clip(cut_at=99, duration=8, flash=(4.0, 4.5))
        scenes = detect_scenes(clip)
        assert len(scenes) <= 2
        assert all(scene.duration >= MIN_SCENE_SECONDS for scene in scenes)
        assert (scenes[0].start, scenes[-1].end) == (0.0, 8.0)

    def test_a_short_clip_is_one_scene_without_reading_frames(self):
        clip = SimpleNamespace(duration=3.0, get_frame=lambda t: pytest.fail("no debe leer cuadros"))
        assert detect_scenes(clip) == [Scene(0.0, 3.0)]

    def test_refine_cut_bisects_to_the_tolerance(self):
        calls = []

        def signature_at(t):
            calls.append(t)
            return _sig(0.9 if t >= 1.13 else 0.1)

        cut = refine_cut(signature_at, 1.0, 1.25)
        assert 1.13 <= cut <= 1.13 + 1 / 24
        assert len(calls) <= 6


# --- clasificación ------------------------------------------------------------


class TestScreenFeatures:
    def test_a_slide_is_screen(self):
        features = classify.screen_features(slide())
        assert features.flat_ratio >= 0.5 and features.edge_ratio >= 0.05
        assert features.is_screen()

    def test_a_code_editor_is_screen(self):
        assert classify.screen_features(code_screen()).is_screen()

    def test_a_slide_with_only_a_title_is_screen(self):
        assert classify.screen_features(slide(lines=0)).is_screen()

    def test_a_camera_shot_is_not_screen(self):
        features = classify.screen_features(photo())
        assert features.flat_ratio < classify.SCREEN_MIN_FLAT_RATIO
        assert not features.is_screen()

    def test_a_plain_wall_is_not_screen(self):
        features = classify.screen_features(plain_wall())
        assert features.flat_ratio > 0.9 and features.edge_ratio == 0
        assert not features.is_screen()

    def test_a_person_in_front_of_a_plain_wall_is_not_screen(self):
        # La persona tiene bordes; fuera de ella (lo que se mide) no queda ninguno.
        frame = plain_wall().copy()
        person = photo(400, 600)
        frame[120:720, 440:840] = person
        face = (560.0, 170.0, 160.0, 160.0)
        assert classify.screen_features(frame).edge_ratio > classify.SCREEN_MIN_EDGE_RATIO
        assert not classify.screen_features(frame, [(440.0, 300.0, 400.0, 140.0)]).is_screen(0.2)
        # Sin excluirla, una cara grande pide la densidad de bordes de un texto.
        assert not classify.screen_features(frame, [face]).is_screen(160 / 720)

    def test_a_slide_with_a_webcam_is_screen(self):
        frame = slide().copy()
        frame[110:350, 950:1250] = photo(300, 240)
        face = (1050.0, 150.0, 60.0, 60.0)
        assert classify.screen_features(frame, [face]).is_screen(60 / 720)

    def test_a_big_face_needs_the_edge_density_of_text(self):
        features = classify.ScreenFeatures(flat_ratio=0.75, edge_ratio=0.04, measured_share=0.7)
        assert features.is_screen(0.08)
        assert not features.is_screen(0.20)
        assert classify.ScreenFeatures(0.6, 0.12, 0.7).is_screen(0.20)

    def test_a_frame_full_of_people_is_not_measured(self):
        assert not classify.ScreenFeatures(flat_ratio=0.9, edge_ratio=0.2, measured_share=0.1).is_screen()


class FakeTracker:
    """El detector de FaceTracker: devuelve las caras cuyo centro cae en la ventana que recibe."""

    detector = object()

    def __init__(self, faces, frame_w=W):
        self.faces = faces  # [(x, y, w, h, score)] en el cuadro entero
        self.frame_w = frame_w
        self.windows = []

    def detect(self, window, t):
        # La ventana es una vista del cuadro: su posición sale de los punteros.
        base = window.base if window.base is not None else window
        offset = window.__array_interface__["data"][0] - base.__array_interface__["data"][0]
        y0, x0 = divmod(offset // 3, self.frame_w)
        h, w = window.shape[:2]
        self.windows.append((x0, y0, w, h))
        found = []
        for x, y, fw, fh, score in self.faces:
            cx, cy = x + fw / 2, y + fh / 2
            # Una cara se ve si entra en la ventana y no es demasiado chica para ella.
            if x0 <= cx < x0 + w and y0 <= cy < y0 + h and fh >= 0.12 * h:
                found.append(SimpleNamespace(x=x - x0, y=y - y0, w=fw, h=fh, score=score))
        return found


def _frame():
    return np.zeros((H, W, 3), dtype=np.uint8)


class TestDetectFaces:
    def test_the_windows_are_square_and_cover_the_frame(self):
        windows = classify.face_windows(W, H, H)
        assert all(0 <= x <= W - H and y == 0 for x, y in windows)
        assert windows[0] == (0, 0) and windows[-1] == (W - H, 0)
        xs = [x for x, _ in windows]
        assert all(b - a < H for a, b in zip(xs, xs[1:]))  # se pisan

    def test_a_face_seen_in_two_windows_is_one_face(self):
        tracker = FakeTracker([(560, 200, 160, 160, 0.9)])
        assert classify.detect_faces(_frame(), tracker) == [(560, 200, 160, 160)]
        assert len(tracker.windows) == len(classify.face_windows(W, H, H))  # sin segunda pasada

    def test_two_faces_side_by_side_are_two(self):
        tracker = FakeTracker([(200, 110, 150, 150, 0.95), (870, 95, 170, 170, 0.9)])
        assert classify.detect_faces(_frame(), tracker) == [(200, 110, 150, 150), (870, 95, 170, 170)]

    def test_a_webcam_face_is_found_in_the_small_windows(self):
        tracker = FakeTracker([(1050, 150, 60, 60, 0.9)])  # 8 % del alto: chica para la ventana grande
        assert classify.detect_faces(_frame(), tracker) == [(1050, 150, 60, 60)]
        assert any(w == H // 2 for _x, _y, w, _h in tracker.windows)

    def test_a_low_score_or_a_tiny_face_does_not_count(self):
        assert classify.detect_faces(_frame(), FakeTracker([(560, 200, 160, 160, 0.5)])) == []
        assert classify.detect_faces(_frame(), FakeTracker([(560, 200, 20, 20, 0.95)])) == []

    def test_the_real_detector_finds_the_face_of_the_fixture(self):
        from apps.videos.services.face_tracker import FaceTracker

        tracker = FaceTracker()
        if tracker.detector is None:
            pytest.skip("MediaPipe no está disponible")
        try:
            boxes = classify.detect_faces(photo(), tracker)
        except Exception as exc:  # sin libEGL/libGLES en la máquina
            pytest.skip(f"el detector no corre acá: {type(exc).__name__}")
        assert len(boxes) == 1
        x, _y, w, _h = boxes[0]
        assert 0.35 < (x + w / 2) / W < 0.65
        assert classify.detect_faces(slide(), tracker) == []


class TestSummarize:
    def test_the_scene_has_the_median_number_of_faces(self):
        face = (100.0, 100.0, 150.0, 150.0)
        other = (800.0, 100.0, 150.0, 150.0)
        info = classify.summarize([[face], [face], [], [face, other], [face]], [False] * 5, W)
        assert info.faces == 1
        assert info.face_centers == (pytest.approx(175 / W),)
        assert info.main_face == face

    def test_screen_needs_most_of_the_frames(self):
        assert classify.summarize([[]] * 5, [True, True, True, False, False], W).screen
        assert not classify.summarize([[]] * 5, [True, True, False, False, False], W).screen

    def test_classify_scene_samples_inside_the_scene(self):
        times = []
        frame = slide()
        clip = SimpleNamespace(size=(W, H), get_frame=lambda t: times.append(t) or frame)
        info = classify.classify_scene(clip, 10.0, 20.0, FakeTracker([(1050, 150, 60, 60, 0.9)]))
        assert info == SceneInfo(1, True, (pytest.approx(1080 / W),), (1050.0, 150.0, 60.0, 60.0))
        assert times == [11.0, 13.0, 15.0, 17.0, 19.0]

    def test_without_a_detector_there_are_no_faces(self):
        clip = SimpleNamespace(size=(W, H), get_frame=lambda t: slide())
        assert classify.classify_scene(clip, 0.0, 5.0, SimpleNamespace(detector=None)) == SceneInfo(0, True)


# --- tabla --------------------------------------------------------------------


@pytest.mark.parametrize("info, expected", [
    pytest.param(SceneInfo(1, False, (0.6,)), FILL, id="una cara"),
    pytest.param(SceneInfo(2, False, (0.2, 0.75)), VERSUS, id="dos caras, una en cada mitad"),
    pytest.param(SceneInfo(3, False, (0.2, 0.5, 0.8)), VERSUS, id="tres caras repartidas"),
    pytest.param(SceneInfo(2, False, (0.6, 0.85)), FILL, id="dos caras del mismo lado"),
    pytest.param(SceneInfo(1, True, (0.85,)), SCREEN_FACE, id="pantalla y una cara"),
    pytest.param(SceneInfo(2, True, (0.2, 0.8)), SCREEN_FACE, id="pantalla y dos caras"),
    pytest.param(SceneInfo(0, True), BLURRED, id="pantalla sin caras"),
    pytest.param(SceneInfo(0, False), BLURRED, id="ni caras ni pantalla"),
])
def test_choice_table(info, expected):
    assert choose_layout(info) == expected


def test_every_choice_has_a_strategy():
    auto = get_layout_strategy("auto", 360, 640)
    for name in (FILL, VERSUS, BLURRED, SCREEN_FACE):
        strategy = auto.strategy_for(PlannedScene(0, 3, name))
        assert (strategy.target_w, strategy.target_h) == (360, 640)
    assert auto.strategy_for(PlannedScene(0, 3, FILL)).use_facetracking
    assert not get_layout_strategy("auto", 360, 640, static=True).strategy_for(PlannedScene(0, 3, FILL)).use_facetracking


def test_neighbours_with_the_same_layout_are_one_scene():
    scenes = [Scene(0, 4), Scene(4, 7), Scene(7, 12), Scene(12, 15)]
    infos = [SceneInfo(1, False, (0.5,)), SceneInfo(1, False, (0.4,)), SceneInfo(0, True), SceneInfo(1, False, (0.5,))]
    assert plan_scenes(scenes, infos) == [
        PlannedScene(0, 7, FILL), PlannedScene(7, 12, BLURRED), PlannedScene(12, 15, FILL),
    ]


def test_screen_face_scenes_join_only_with_the_face_in_the_same_place():
    here, there = (1050.0, 150.0, 60.0, 60.0), (100.0, 500.0, 60.0, 60.0)
    scenes = [Scene(0, 4), Scene(4, 8), Scene(8, 12)]
    infos = [SceneInfo(1, True, (0.8,), here), SceneInfo(1, True, (0.8,), (1055.0, 152.0, 60.0, 60.0)),
             SceneInfo(1, True, (0.1,), there)]
    assert plan_scenes(scenes, infos) == [PlannedScene(0, 8, SCREEN_FACE, here), PlannedScene(8, 12, SCREEN_FACE, there)]


# --- armado -------------------------------------------------------------------


@pytest.fixture
def long_clip():
    """6 s, 640 x 360, con audio: oscuro hasta 2,5 s y una «diapositiva» clara después."""
    from moviepy import AudioClip, VideoClip

    def make_frame(t):
        frame = np.zeros((360, 640, 3), dtype=np.uint8)
        frame[:] = (40, 40, 40) if t < 2.5 else (230, 230, 230)
        return frame

    audio = AudioClip(lambda t: np.sin(2 * np.pi * 220 * t), duration=6, fps=8000)
    clip = VideoClip(make_frame, duration=6).with_fps(12).with_audio(audio)
    yield clip
    clip.close()


class TestCompose:
    PLAN = [PlannedScene(0.0, 2.5, FILL), PlannedScene(2.5, 6.0, BLURRED)]

    def compose(self, clip, plan=None, **kwargs):
        auto = get_layout_strategy("auto", 180, 320, static=True, **kwargs)
        return auto.compose(clip, plan or self.PLAN)

    def test_the_parts_cover_the_whole_clip_at_the_target_size(self, long_clip):
        result = self.compose(long_clip)
        assert tuple(result.size) == (180, 320)
        assert result.duration == pytest.approx(long_clip.duration)
        for t in (0.0, 2.4, 2.5, 2.6, 5.9):
            assert result.get_frame(t).shape == (320, 180, 3)

    def test_each_scene_shows_its_own_stretch_of_the_source(self, long_clip):
        result = self.compose(long_clip)
        # fill llena el cuadro con la fuente; cada tramo arranca en su instante de la fuente, no en 0.
        assert result.get_frame(2.4)[160, 90].tolist() == [40, 40, 40]
        assert result.get_frame(2.6)[160, 90].tolist() == [230, 230, 230]
        assert result.get_frame(5.9)[160, 90].tolist() == [230, 230, 230]

    def test_the_audio_is_the_clip_s_own_without_cuts(self, long_clip):
        result = self.compose(long_clip)
        assert result.audio is long_clip.audio
        assert result.audio.duration == pytest.approx(result.duration)

    def test_one_scene_is_that_layout_over_the_whole_clip(self, long_clip):
        result = self.compose(long_clip, [PlannedScene(0.0, 6.0, BLURRED)])
        assert result.duration == pytest.approx(6.0)
        assert result.audio is not None

    def test_screen_face_puts_the_content_on_top_and_the_face_below(self, long_clip):
        face = (500.0, 40.0, 40.0, 40.0)
        result = self.compose(long_clip, [PlannedScene(0.0, 6.0, SCREEN_FACE, face)])
        _bg, content, cam = result.clips
        cam_h = 144  # 45 % de 320, par
        assert tuple(cam.size) == (180, cam_h) and cam.pos(0) == ("center", "bottom")
        assert tuple(content.size) == (180, 320 - cam_h) and content.pos(0) == ("center", "top")

    def test_the_screen_face_camera_looks_where_the_face_is(self, long_clip):
        strategy = auto_layout.ScreenFaceLayout(180, 320, static=True, face=(500.0, 40.0, 40.0, 40.0))
        region = strategy.face_region(long_clip)
        assert (region.w, region.h) == (200, 200)
        assert region.x1 <= 500 and region.x1 + region.w >= 540 and region.y1 == 0

    def test_apply_analyzes_and_composes(self, long_clip, monkeypatch):
        auto = get_layout_strategy("auto", 180, 320, static=True)
        monkeypatch.setattr(auto, "analyze", lambda clip: self.PLAN)
        result = auto.apply(long_clip)
        assert auto.plan == self.PLAN
        assert result.duration == pytest.approx(6.0)

    def test_a_failed_analysis_renders_blurred_instead_of_failing(self, long_clip, monkeypatch, caplog):
        auto = get_layout_strategy("auto", 180, 320, static=True)
        monkeypatch.setattr(auto, "analyze", lambda clip: (_ for _ in ()).throw(RuntimeError("texto privado")))
        with caplog.at_level("ERROR"):
            result = auto.apply(long_clip)
        assert auto.plan == [PlannedScene(0.0, 6.0, BLURRED)]
        assert tuple(result.size) == (180, 320)
        assert "texto privado" not in caplog.text and "RuntimeError" in caplog.text

    def test_the_analysis_finds_the_cut_of_the_clip(self, long_clip, monkeypatch):
        monkeypatch.setattr(auto_layout, "FaceTracker", lambda: SimpleNamespace(detector=None, close=lambda: None))
        auto = get_layout_strategy("auto", 180, 320)
        # Sin caras las dos escenas son blurred: quedan unidas en una.
        assert auto.analyze(long_clip) == [PlannedScene(0.0, 6.0, BLURRED)]


def test_auto_is_registered_and_is_not_the_default():
    assert LAYOUT_REGISTRY["auto"] is auto_layout.AutoLayout
    assert VideoProject.Layout.AUTO == "auto"
    assert VideoProject._meta.get_field("render_layout").default == VideoProject.Layout.FILL
    assert auto_layout_enabled() is False  # apagado si nadie lo prende


def test_prompt_to_edit_cannot_choose_auto():
    """Un prompt no elige el diseño automático: es una opción del formulario, con el interruptor."""
    from typing import get_args

    from apps.videos.services.ai.contracts import LayoutValue

    assert "auto" not in get_args(LayoutValue)


# --- el interruptor -----------------------------------------------------------


class AutoLayoutSwitchTests(PrivateVideoProjectAPITests):
    def _patch(self, payload):
        return self.client.patch(reverse("project-detail", args=[self.project1.id]), payload, format="json")

    def test_off_the_api_refuses_it(self):
        res = self._patch({"render_layout": "auto"})
        self.assertEqual(res.status_code, 400, res.data)
        self.assertEqual(str(res.data["render_layout"][0]), AUTO_LAYOUT_DISABLED)
        self.assertEqual(res.data["render_layout"][0].code, "auto_layout_disabled")
        self.project1.refresh_from_db()
        self.assertEqual(self.project1.render_layout, "fill")

    def test_off_a_new_project_cannot_ask_for_it(self):
        from rest_framework import serializers

        serializer = VideoProjectSerializer(data={"title": "x", "render_layout": "auto"})
        self.assertFalse(serializer.is_valid())
        self.assertEqual(serializer.errors["render_layout"][0].code, "auto_layout_disabled")
        # `layout`, el alias crudo de render_layout al crear.
        with self.assertRaises(serializers.ValidationError) as raised:
            VideoProjectSerializer._validate_layout_alias({"layout": "auto"})
        self.assertEqual(raised.exception.detail["layout"].code, "auto_layout_disabled")

    def test_off_a_rerender_cannot_ask_for_it(self):
        res = self.client.post(
            reverse("project-rerender", args=[self.project1.id]), {"render_layout": "auto"}, format="json",
        )
        self.assertEqual(res.status_code, 400, res.data)
        self.assertEqual(res.data["render_layout"][0].code, "auto_layout_disabled")

    @override_settings(AI_AUTO_LAYOUT_ENABLED=True)
    def test_on_it_is_a_layout_like_any_other(self):
        res = self._patch({"render_layout": "auto"})
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["render_layout"], "auto")
        self.project1.refresh_from_db()
        self.assertEqual(self.project1.render_style()["render_layout"], "auto")
        # Las opciones de otros layouts no cuentan para su estilo, como en cualquier layout.
        effective = VideoProject.effective_render_style(self.project1.render_style())
        self.assertNotIn("pip_corner", effective)
        self.assertEqual(VideoProjectSerializer._validate_layout_alias({"layout": "auto"}), "auto")

    def test_a_project_that_already_has_it_keeps_working_when_it_is_turned_off(self):
        VideoProject.objects.filter(pk=self.project1.pk).update(render_layout="auto")
        res = self._patch({"render_layout": "auto", "subtitle_position": "top"})
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(self._patch({"render_layout": "blurred"}).status_code, 200)
        self.assertEqual(self._patch({"render_layout": "auto"}).status_code, 400)  # ya no puede volver


class AutoLayoutPricingFlagTests(APITestCase):
    def test_pricing_says_whether_it_is_offered(self):
        from django.contrib.auth import get_user_model

        user = get_user_model().objects.create_user(username="flag", email="flag@test.com", password="pw")
        self.client.force_authenticate(user=user)
        self.assertIs(self.client.get(reverse("pricing")).json()["auto_layout_enabled"], False)
        with override_settings(AI_AUTO_LAYOUT_ENABLED=True):
            self.assertIs(self.client.get(reverse("pricing")).json()["auto_layout_enabled"], True)
