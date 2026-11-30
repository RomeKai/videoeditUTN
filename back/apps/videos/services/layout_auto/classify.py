"""
Qué hay en una escena: cuántas caras y si hay «contenido de pantalla».

**Caras.** El detector de MediaPipe que ya usa el seguimiento de caras
(``FaceTracker.detect``) sobre ``FRAMES_PER_SCENE`` cuadros de la escena. La
escena tiene la mediana de caras de esos cuadros: una cara que aparece en un
solo cuadro no cambia el diseño. Una cara de menos de ``MIN_FACE_HEIGHT_RATIO``
del alto no cuenta (público, una foto chica en una diapositiva).

El detector achica lo que recibe a un cuadrado chico: sobre el cuadro 16:9
entero una cara sale deformada y con puntaje bajo, y la de una cámara web en
una esquina de la pantalla no se ve. Por eso ``detect_faces`` mira **ventanas
cuadradas** del cuadro (``face_windows``): primero del alto del cuadro y, solo
si ahí no hay ninguna cara, de la mitad (la cámara web). Cuenta una cara desde
``MIN_FACE_SCORE``; la misma cara vista en dos ventanas es una sola (``merge_boxes``).

**Pantalla** (diapositiva, código, diagrama). Dos medidas simples del cuadro en
gris a ``ANALYSIS_WIDTH`` px de ancho, **fuera de las personas** (cada cara con
su cabeza y hombros se excluye):

- ``flat_ratio``: parte de los bloques de 8 x 8 px casi uniformes (desvío menor
  que ``FLAT_BLOCK_STD``). Una diapositiva o un editor tienen fondos lisos
  grandes; una toma de cámara tiene textura, ruido y degradés.
- ``edge_ratio``: parte de los píxeles con un salto de brillo fuerte
  (``SHARP_EDGE_DELTA``) respecto del vecino. El texto y las líneas de un
  diagrama son bordes finos de mucho contraste; una pared lisa no tiene ninguno.

Es pantalla cuando hay fondo liso **y** bordes finos
(``SCREEN_MIN_FLAT_RATIO`` y ``SCREEN_MIN_EDGE_RATIO``), en la mayoría de los
cuadros de la escena. Una persona delante de una pared lisa no lo es: fuera de
ella no quedan bordes.

Una pared lisa con un estante o un cuadro también da fondo liso y algunos
bordes. Por eso, cuando la cara es grande (``LARGE_FACE_HEIGHT_RATIO`` del alto
o más: la persona es el plano), hace falta la densidad de bordes de un texto
(``SCREEN_MIN_EDGE_RATIO_LARGE_FACE``). Con una cara chica (una cámara web, un
orador lejos junto a su proyección) alcanza con el mínimo.

Valores medidos en la fuente de prueba (1280 x 720, H.264): diapositiva con
título y cinco líneas, ``flat`` 0,59 a 0,65 y ``edge`` 0,12 a 0,15; persona
con fondo liso y objetos, ``flat`` 0,75 y ``edge`` 0,04; dos personas con
banderas detrás, ``flat`` 0,08 y ``edge`` 0,20.

Sin modelo y sin proveedor: todo corre en el worker de render.
"""

import logging
from dataclasses import dataclass
from statistics import median
from typing import List, Optional, Sequence, Tuple

import cv2
import numpy as np

from . import reraise_time_limit

logger = logging.getLogger(__name__)

FRAMES_PER_SCENE = 5
MIN_FACE_HEIGHT_RATIO = 0.04
# Puntaje mínimo del detector en una ventana cuadrada: una cara real da 0,85 o
# más; lo que no es una cara (un casco, un logo redondo) queda debajo de 0,55.
MIN_FACE_SCORE = 0.6
# Paso entre ventanas, en lados de ventana: se pisan, así una cara entra entera en alguna.
WINDOW_STRIDE = 0.4
# Dos detecciones son la misma cara si se pisan esto (IoU) o el centro de una cae en la otra.
SAME_FACE_IOU = 0.3

ANALYSIS_WIDTH = 320
FLAT_BLOCK = 8
FLAT_BLOCK_STD = 3.0
SHARP_EDGE_DELTA = 40
SCREEN_MIN_FLAT_RATIO = 0.40
SCREEN_MIN_EDGE_RATIO = 0.010
SCREEN_MIN_EDGE_RATIO_LARGE_FACE = 0.08
LARGE_FACE_HEIGHT_RATIO = 0.15
# Con menos que esto del cuadro fuera de las personas no se decide: no es pantalla.
MIN_MEASURED_SHARE = 0.25
# Lo que se excluye alrededor de una cara, en tamaños de cara: la cabeza entera
# hacia los lados y arriba, y los hombros hacia abajo.
PERSON_SIDE = 1.0
PERSON_ABOVE = 0.8
PERSON_BELOW = 3.0

Box = Tuple[float, float, float, float]  # x, y, w, h en píxeles del cuadro


@dataclass(frozen=True)
class ScreenFeatures:
    flat_ratio: float
    edge_ratio: float
    measured_share: float

    def is_screen(self, face_height_ratio: float = 0.0) -> bool:
        """``face_height_ratio``: alto de la cara más grande del cuadro sobre el alto del cuadro (0 sin caras)."""
        min_edges = (
            SCREEN_MIN_EDGE_RATIO_LARGE_FACE if face_height_ratio >= LARGE_FACE_HEIGHT_RATIO
            else SCREEN_MIN_EDGE_RATIO
        )
        return (
            self.measured_share >= MIN_MEASURED_SHARE
            and self.flat_ratio >= SCREEN_MIN_FLAT_RATIO
            and self.edge_ratio >= min_edges
        )


@dataclass(frozen=True)
class SceneInfo:
    """Lo que la tabla de ``choose`` necesita de una escena."""

    faces: int
    screen: bool
    # Centro x de cada cara, de 0 (izquierda) a 1 (derecha), en el cuadro más representativo.
    face_centers: Tuple[float, ...] = ()
    # La cara más grande de la escena (mediana de sus cuadros), en píxeles: x, y, w, h.
    main_face: Optional[Box] = None


def person_box(face: Box, frame_w: int, frame_h: int) -> Box:
    """La zona de una persona (cabeza y hombros) a partir de su cara, dentro del cuadro."""
    x, y, w, h = face
    x1 = max(0.0, x - PERSON_SIDE * w)
    y1 = max(0.0, y - PERSON_ABOVE * h)
    x2 = min(float(frame_w), x + w + PERSON_SIDE * w)
    y2 = min(float(frame_h), y + h + PERSON_BELOW * h)
    return x1, y1, max(0.0, x2 - x1), max(0.0, y2 - y1)


def screen_features(frame, faces: Sequence[Box] = ()) -> ScreenFeatures:
    """``flat_ratio`` y ``edge_ratio`` de un cuadro RGB, fuera de las personas de ``faces``."""
    frame = np.ascontiguousarray(frame, dtype=np.uint8)
    frame_h, frame_w = frame.shape[:2]
    scale = ANALYSIS_WIDTH / frame_w
    height = max(FLAT_BLOCK, int(round(frame_h * scale)))
    gray = cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY)
    gray = cv2.resize(gray, (ANALYSIS_WIDTH, height), interpolation=cv2.INTER_AREA).astype(np.int16)

    measured = np.ones(gray.shape, dtype=bool)
    for face in faces:
        x, y, w, h = person_box(face, frame_w, frame_h)
        measured[int(y * scale):int(np.ceil((y + h) * scale)), int(x * scale):int(np.ceil((x + w) * scale))] = False
    share = float(measured.mean())
    if share <= 0:
        return ScreenFeatures(0.0, 0.0, 0.0)

    rows, cols = height // FLAT_BLOCK, ANALYSIS_WIDTH // FLAT_BLOCK
    blocks = gray[:rows * FLAT_BLOCK, :cols * FLAT_BLOCK].reshape(rows, FLAT_BLOCK, cols, FLAT_BLOCK)
    block_std = blocks.std(axis=(1, 3))
    block_measured = measured[:rows * FLAT_BLOCK, :cols * FLAT_BLOCK].reshape(rows, FLAT_BLOCK, cols, FLAT_BLOCK).all(axis=(1, 3))
    flat_ratio = float((block_std[block_measured] < FLAT_BLOCK_STD).mean()) if block_measured.any() else 0.0

    sharp = np.zeros(gray.shape, dtype=bool)
    sharp[:, 1:] |= np.abs(np.diff(gray, axis=1)) >= SHARP_EDGE_DELTA
    sharp[1:, :] |= np.abs(np.diff(gray, axis=0)) >= SHARP_EDGE_DELTA
    edge_ratio = float(sharp[measured].mean())
    return ScreenFeatures(flat_ratio, edge_ratio, share)


def scene_sample_times(start: float, end: float, count: int = FRAMES_PER_SCENE) -> List[float]:
    """``count`` instantes repartidos en la escena, lejos de sus bordes (donde puede haber un fundido)."""
    span = end - start
    return [start + span * (i + 0.5) / count for i in range(count)]


def face_windows(frame_w: int, frame_h: int, side: int) -> List[Tuple[int, int]]:
    """Esquina de cada ventana cuadrada de ``side`` px que cubre el cuadro, pisándose."""
    side = min(side, frame_w, frame_h)
    stride = max(1, int(side * WINDOW_STRIDE))

    def starts(length):
        values = list(range(0, length - side + 1, stride))
        if values[-1] != length - side:
            values.append(length - side)
        return values

    return [(x, y) for y in starts(frame_h) for x in starts(frame_w)]


def _iou(a: Box, b: Box) -> float:
    ix = max(0.0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    union = a[2] * a[3] + b[2] * b[3] - ix * iy
    return ix * iy / union if union > 0 else 0.0


def _center_inside(a: Box, b: Box) -> bool:
    cx, cy = a[0] + a[2] / 2, a[1] + a[3] / 2
    return b[0] <= cx <= b[0] + b[2] and b[1] <= cy <= b[1] + b[3]


def merge_boxes(scored: Sequence[Tuple[float, Box]]) -> List[Box]:
    """Una caja por cara: de las que se pisan queda la de mayor puntaje. De izquierda a derecha."""
    kept: List[Box] = []
    for _score, box in sorted(scored, key=lambda item: -item[0]):
        if not any(_iou(box, other) >= SAME_FACE_IOU or _center_inside(box, other) or _center_inside(other, box)
                   for other in kept):
            kept.append(box)
    return sorted(kept)


def detect_faces(frame, tracker, t: float = 0.0) -> List[Box]:
    """Las caras de un cuadro RGB, buscadas en ventanas cuadradas (ver el comienzo del módulo)."""
    frame_h, frame_w = frame.shape[:2]
    min_h = MIN_FACE_HEIGHT_RATIO * frame_h
    side = min(frame_w, frame_h)
    for window_side in (side, side // 2):
        scored = []
        for x, y in face_windows(frame_w, frame_h, window_side):
            window = frame[y:y + window_side, x:x + window_side]
            for d in tracker.detect(window, t):
                if d.score >= MIN_FACE_SCORE and d.h >= min_h:
                    scored.append((d.score, (d.x + x, d.y + y, d.w, d.h)))
        if scored:
            return merge_boxes(scored)
    return []


def summarize(face_boxes_per_frame: Sequence[Sequence[Box]], screen_per_frame: Sequence[bool],
              frame_w: int) -> SceneInfo:
    """
    La escena a partir de sus cuadros: la mediana de caras (hacia abajo si queda
    entre dos valores), pantalla si lo es más de la mitad de los cuadros, dónde
    están las caras en el primer cuadro que tiene esa cantidad, y la cara principal.
    """
    if not face_boxes_per_frame:
        return SceneInfo(0, False)
    faces = int(median(len(boxes) for boxes in face_boxes_per_frame))
    screen = sum(1 for flag in screen_per_frame if flag) * 2 > len(screen_per_frame)
    centers: Tuple[float, ...] = ()
    for boxes in face_boxes_per_frame:
        if len(boxes) == faces:
            centers = tuple(sorted((x + w / 2) / frame_w for x, _y, w, _h in boxes))
            break
    main_face = None
    if faces > 0:
        largest = [max(boxes, key=lambda box: box[2] * box[3]) for boxes in face_boxes_per_frame if boxes]
        main_face = tuple(float(median(box[i] for box in largest)) for i in range(4))
    return SceneInfo(faces, screen, centers, main_face)


def classify_scene(clip, start: float, end: float, tracker=None) -> SceneInfo:
    """Clasifica la escena ``start``..``end`` de un clip de MoviePy. Sin detector, cuenta 0 caras."""
    frame_w, frame_h = clip.size
    detector_ok = tracker is not None and getattr(tracker, 'detector', None) is not None
    faces_per_frame, screen_per_frame = [], []
    failures = []
    for t in scene_sample_times(start, end):
        frame = clip.get_frame(t)
        boxes: List[Box] = []
        if detector_ok:
            try:
                boxes = detect_faces(frame, tracker, t)
            except Exception as exc:
                reraise_time_limit(exc)
                failures.append(type(exc).__name__)
                boxes = []
        faces_per_frame.append(boxes)
        largest = max((box[3] for box in boxes), default=0.0) / frame_h
        screen_per_frame.append(screen_features(frame, boxes).is_screen(largest))
    if failures:
        # Una vez por escena: sin el detector la escena cuenta 0 caras (sale con blurred).
        logger.warning(
            "layout.auto_detector_failed start=%.2f end=%.2f frames=%d error=%s",
            start, end, len(failures), failures[0],
        )
    return summarize(faces_per_frame, screen_per_frame, frame_w)
