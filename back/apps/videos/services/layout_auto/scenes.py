"""
Dónde cambia la escena dentro de un clip.

Se compara una firma chica de cada cuadro muestreado (gris, 64 x 36) con la del
anterior: la diferencia media entre dos cuadros de la misma toma es de pocas
milésimas; un corte la lleva por encima de ``HARD_CUT_THRESHOLD``.

Un fundido no tiene un cuadro donde todo cambia: se lo encuentra comparando con
el cuadro de ``SOFT_WINDOW_SECONDS`` atrás (``SOFT_CUT_THRESHOLD``, más alto: un
paneo lento también suma diferencia en un segundo).

Ninguna escena dura menos de ``MIN_SCENE_SECONDS``: un corte demasiado cerca del
anterior (o del final) se descarta, así el diseño no parpadea.

``split_scenes`` es Python puro sobre números (se prueba sin video);
``detect_scenes`` lee los cuadros de un clip de MoviePy.
"""

from dataclasses import dataclass
from typing import Callable, List, Optional, Sequence

import cv2
import numpy as np

# Cuadros por segundo que se comparan. Un corte queda ubicado a 1/4 s y después
# se afina (``refine_cut``).
SAMPLE_FPS = 4.0
SIGNATURE_SIZE = (64, 36)
# Diferencia media (0 a 1) entre dos muestras seguidas que cuenta como corte.
# Una persona hablando da 0,005 a 0,03; pasar de una cara a una diapositiva, más de 0,15.
HARD_CUT_THRESHOLD = 0.10
# Diferencia con la muestra de SOFT_WINDOW_SECONDS atrás que cuenta como fundido.
SOFT_CUT_THRESHOLD = 0.18
SOFT_WINDOW_SECONDS = 1.0
# Largo mínimo de una escena.
MIN_SCENE_SECONDS = 2.0
# Un corte se afina hasta este margen, mucho menos que medio cuadro a cualquier fps, y después
# se lleva al comienzo exacto del cuadro de la fuente (``refine_cut``).
REFINE_TOLERANCE_SECONDS = 1e-4


@dataclass(frozen=True)
class Scene:
    start: float
    end: float

    @property
    def duration(self) -> float:
        return self.end - self.start


def frame_signature(frame) -> np.ndarray:
    """Un cuadro RGB como gris de 64 x 36 en 0..1."""
    gray = cv2.cvtColor(np.ascontiguousarray(frame, dtype=np.uint8), cv2.COLOR_RGB2GRAY)
    small = cv2.resize(gray, SIGNATURE_SIZE, interpolation=cv2.INTER_AREA)
    return small.astype(np.float32) / 255.0


def frame_difference(a: np.ndarray, b: np.ndarray) -> float:
    """Diferencia media absoluta entre dos firmas: 0 iguales, 1 negro contra blanco."""
    return float(np.mean(np.abs(a - b)))


def find_cuts(times: Sequence[float], signatures: Sequence[np.ndarray],
              hard_threshold: float = HARD_CUT_THRESHOLD, soft_threshold: float = SOFT_CUT_THRESHOLD,
              soft_window: float = SOFT_WINDOW_SECONDS) -> List[int]:
    """
    Índices de muestra donde empieza una escena nueva. Un corte: la muestra
    difiere de la anterior. Un fundido: difiere de la de ``soft_window`` atrás
    sin un corte en el medio; va en el paso de mayor cambio de esa ventana.
    """
    steps = [0.0] + [frame_difference(signatures[i - 1], signatures[i]) for i in range(1, len(signatures))]
    cuts = [i for i in range(1, len(steps)) if steps[i] >= hard_threshold]
    hard = set(cuts)
    last_cut = 0
    for i in range(1, len(signatures)):
        if i in hard:
            last_cut = i
            continue
        back = i
        while back > last_cut and times[i] - times[back - 1] <= soft_window + 1e-9:
            back -= 1
        if back == i or any(back < c <= i for c in hard):
            continue
        if frame_difference(signatures[back], signatures[i]) >= soft_threshold:
            cut = max(range(back + 1, i + 1), key=lambda k: steps[k])
            cuts.append(cut)
            last_cut = i
    return sorted(set(cuts))


def split_scenes(cut_times: Sequence[float], duration: float,
                 min_scene: float = MIN_SCENE_SECONDS) -> List[Scene]:
    """
    Las escenas de un clip de ``duration`` segundos con cortes en ``cut_times``.
    Cubren el clip entero sin huecos ni solapes, y ninguna dura menos de
    ``min_scene`` (salvo un clip más corto que eso, que es una sola escena): un
    corte a menos de ``min_scene`` del anterior, del comienzo o del final se descarta.
    """
    kept: List[float] = []
    previous = 0.0
    for cut in sorted(float(c) for c in cut_times):
        if cut - previous >= min_scene and duration - cut >= min_scene:
            kept.append(cut)
            previous = cut
    bounds = [0.0, *kept, float(duration)]
    return [Scene(a, b) for a, b in zip(bounds, bounds[1:])]


def refine_cut(signature_at: Callable[[float], np.ndarray], before: float, after: float,
               tolerance: float = REFINE_TOLERANCE_SECONDS, fps: Optional[float] = None) -> float:
    """
    El instante del corte entre dos muestras, por bisección: el comienzo del
    primer cuadro que ya se parece más a ``after`` que a ``before``.

    La bisección deja el corte a menos de ``tolerance`` después del cambio de
    cuadro. Con ``fps`` (los de la fuente) se lo lleva al comienzo exacto de ese
    cuadro, ``k / fps``: si no, un cuadro de salida que cae justo ahí mostraría
    la escena nueva con el layout de la anterior. Si la grilla de la fuente no
    empieza en 0 (un clip que arranca entre dos cuadros) queda el de la bisección.
    """
    sig_before, sig_after = signature_at(before), signature_at(after)
    low, high = before, after
    while high - low > tolerance:
        middle = (low + high) / 2
        sig = signature_at(middle)
        if frame_difference(sig, sig_after) < frame_difference(sig, sig_before):
            high = middle
        else:
            low = middle
    if fps:
        on_grid = round(high * fps) / fps
        if low < on_grid <= high:
            return on_grid
    return high


def detect_scenes(clip, sample_fps: float = SAMPLE_FPS, min_scene: float = MIN_SCENE_SECONDS,
                  signatures: Optional[list] = None) -> List[Scene]:
    """Las escenas de un clip de MoviePy (una sola si dura menos de dos escenas mínimas)."""
    duration = float(clip.duration)
    if duration < 2 * min_scene:
        return [Scene(0.0, duration)]
    times = [float(t) for t in np.arange(0, duration, 1.0 / sample_fps)]
    sigs = [frame_signature(clip.get_frame(t)) for t in times]
    if signatures is not None:
        signatures.extend(zip(times, sigs))
    steps = find_cuts(times, sigs)
    cut_times = []
    for index in steps:
        if frame_difference(sigs[index - 1], sigs[index]) >= HARD_CUT_THRESHOLD:
            cut_times.append(refine_cut(
                lambda t: frame_signature(clip.get_frame(t)), times[index - 1], times[index],
                fps=getattr(clip, 'fps', None),
            ))
        else:
            cut_times.append(times[index])
    return split_scenes(cut_times, duration, min_scene)
