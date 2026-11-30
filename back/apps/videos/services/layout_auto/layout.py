"""
``AutoLayout``: la estrategia del layout ``auto``.

Reusa los layouts que ya existen, uno por escena, sobre el tramo de la fuente
que le toca (``clip.subclipped``), y los concatena. El audio es el del clip
entero, sin cortes: los tramos de video solo cambian el encuadre. Los
subtítulos los pone el render después, sobre el clip armado, como en cualquier
otro layout.

``screen_face`` es la única composición propia, hecha con piezas existentes:
el contenido con ``BlurredLayout`` (entero, al ancho) y la cara con la cámara
de ``split`` (``GamingLayout._camera``). ``pip`` y ``reaction`` recortan el
contenido al aspecto de su panel: en 9:16 se pierden los costados de una
diapositiva.
"""

import logging

from moviepy import ColorClip, CompositeVideoClip, concatenate_videoclips

from apps.videos.services.face_tracker import FaceTracker
from apps.videos.services.fast_composite import for_encoding
from apps.videos.services.layouts import LAYOUT_REGISTRY
from apps.videos.services.layouts.blur_pip import BlurredLayout
from apps.videos.services.layouts.camera import frame_box, place
from apps.videos.services.layouts.gaming import GamingLayout, camera_size, face_y_offset, tracked_box
from apps.videos.services.layouts.interface import BaseLayout
from apps.videos.services.layouts.pro import VersusLayout
from apps.videos.services.layouts.standard import FillLayout

from . import reraise_time_limit
from .choose import BLURRED, FILL, SCREEN_FACE, VERSUS, PlannedScene, plan_scenes
from .classify import classify_scene
from .scenes import detect_scenes

logger = logging.getLogger(__name__)

# Parte del alto para la cara en ``screen_face`` (el resto es el contenido).
SCREEN_FACE_CAMERA_SHARE = 0.45
# Lado de la zona donde la cámara de ``screen_face`` busca la cara, en tamaños de cara.
SCREEN_FACE_REGION = 5.0


def _even(value):
    value = int(value)
    return max(2, value - value % 2)


class ScreenFaceLayout(GamingLayout):
    """
    El contenido entero arriba (al ancho, sobre su fondo desenfocado) y la cara abajo.

    ``face`` es la cara que encontró la clasificación (x, y, w, h en la fuente).
    La cámara la busca solo en su zona (``face_region``): ahí el detector la ve
    aunque sea la cámara web chica de una esquina, y si no la ve, el recorte
    queda centrado en esa zona, que es donde está. Sin ``face``, la cámara es
    la de ``split``.
    """

    def __init__(self, *args, face=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.face = face

    def face_region(self, clip):
        """Un cuadrado de SCREEN_FACE_REGION caras de lado, centrado en la cara, dentro del cuadro."""
        x, y, w, h = self.face
        side = int(min(clip.w, clip.h, max(w, h) * SCREEN_FACE_REGION))
        return place(x + w / 2, y + h / 2, side, side, frame_box(clip.w, clip.h))

    def _camera(self, clip, aspect):
        if self.face is None:
            return super()._camera(clip, aspect)
        region = self.face_region(clip)
        face_h = self.face[3]
        path = None
        if self.use_facetracking:
            path = self._face_path(clip, region)
            _, tracked_h = path.get_average_size()
            # Sin detecciones el camino es el centro de la zona, con un tamaño que no es el de la cara.
            if len(path.points) > 1 and tracked_h > 0:
                face_h = tracked_h
        crop_w, crop_h = camera_size(clip.w, clip.h, aspect, face_h)
        y_offset = face_y_offset(face_h, clip.h)
        if path is None:
            box = tracked_box(region.x1 + region.w / 2, region.y1 + region.h / 2, crop_w, crop_h, y_offset, clip.w, clip.h)
            return clip.cropped(x1=box.x1, y1=box.y1, width=box.w, height=box.h)

        def get_face_frame(get_frame, t):
            frame = get_frame(t)
            face_x, face_y, _, _ = path.get_at(t)
            box = tracked_box(face_x + region.x1, face_y + region.y1, crop_w, crop_h, y_offset, clip.w, clip.h)
            return frame[box.y1:box.y1 + box.h, box.x1:box.x1 + box.w]
        return clip.transform(get_face_frame)

    def apply(self, clip, camera_pos=None):
        target_w, target_h = self.target_w, self.target_h
        cam_h = _even(target_h * SCREEN_FACE_CAMERA_SHARE)
        content_h = target_h - cam_h

        # Acelerado antes de copiarlo: una copia de un composite ya no se puede acelerar desde afuera.
        content = for_encoding(BlurredLayout(target_w, content_h, static=True).apply(clip)).without_audio()
        content = content.with_position(('center', 'top'))
        cam = self._camera(clip, target_w / cam_h)
        cam = cam.resized(new_size=(target_w, cam_h)).with_position(('center', 'bottom'))

        bg = ColorClip(size=(target_w, target_h), color=(0, 0, 0), duration=clip.duration)
        final = CompositeVideoClip([bg, content, cam], size=(target_w, target_h))
        if clip.audio:
            final = final.with_audio(clip.audio)
        return final


class AutoLayout(BaseLayout):
    """
    Layout ``auto`` («Automático (IA)»): parte el clip en escenas, clasifica
    cada una y le aplica su layout (ver ``choose``). ``plan`` queda con lo
    decidido después de ``apply``.

    No lee ``use_facetracking``: seguir la cara es parte del diseño, como en
    ``active``. Con ``static`` (la vista previa) las escenas se eligen igual y
    cada layout usa su recorte fijo. Si el análisis falla, el clip sale con
    ``blurred``, que no recorta nada.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.plan = []

    def analyze(self, clip):
        """El plan del clip: [PlannedScene]. Lee cuadros; no arma nada."""
        scenes = detect_scenes(clip)
        tracker = FaceTracker()
        try:
            infos = [classify_scene(clip, scene.start, scene.end, tracker) for scene in scenes]
        finally:
            tracker.close()
        return plan_scenes(scenes, infos)

    def strategy_for(self, scene):
        """El layout existente de una escena, con las opciones de este render."""
        layout = scene.layout
        common = dict(editing_style=self.editing_style, static=self.static, layout_options=self.layout_options)
        if layout == FILL:
            return FillLayout(self.target_w, self.target_h, use_facetracking=True, **common)
        if layout == VERSUS:
            return VersusLayout(self.target_w, self.target_h, **common)
        if layout == SCREEN_FACE:
            return ScreenFaceLayout(self.target_w, self.target_h, use_facetracking=True, face=scene.face, **common)
        return BlurredLayout(self.target_w, self.target_h, **common)

    def apply(self, clip):
        try:
            plan = self.analyze(clip)
        except Exception as exc:
            reraise_time_limit(exc)
            logger.error("layout.auto_failed stage=analysis error=%s", type(exc).__name__)
            plan = [PlannedScene(0.0, float(clip.duration), BLURRED)]
        self.plan = plan
        logger.info(
            "layout.auto scenes=%d plan=%s", len(plan),
            ",".join(f"{scene.layout}:{scene.start:.2f}-{scene.end:.2f}" for scene in plan),
        )
        return self.compose(clip, plan)

    def compose(self, clip, plan):
        """Cada escena con su layout, concatenadas, con el audio del clip entero."""
        if len(plan) == 1:
            return self.strategy_for(plan[0]).apply(clip)
        parts = []
        for scene in plan:
            part = self.strategy_for(scene).apply(clip.subclipped(scene.start, scene.end))
            # Como el clip entero antes de escribirse (fast_composite.for_encoding): cada tramo
            # arma sus cuadros por la vía rápida y sin su máscara. Concatenados ya no son un
            # composite que el render pueda acelerar desde afuera.
            part = for_encoding(part)
            parts.append(part.without_audio().with_duration(scene.end - scene.start))
        final = concatenate_videoclips(parts, method="chain").with_duration(clip.duration)
        if clip.audio:
            final = final.with_audio(clip.audio)
        return final


LAYOUT_REGISTRY['auto'] = AutoLayout
