"""
Qué layout lleva cada escena. Una tabla, sin modelo:

| Caras | Pantalla | Layout de la escena |
|---|---|---|
| 0 | sí o no | ``blurred``: el cuadro entero al ancho sobre fondo desenfocado. Nada se recorta. |
| 1 | no | ``fill`` con seguimiento de cara. |
| 2 o más, una en cada mitad | no | ``versus``: la mitad izquierda arriba y la derecha abajo. |
| 2 o más, del mismo lado | no | ``fill`` con seguimiento (sigue a la cara principal). |
| 1 o más | sí | ``screen_face``: el contenido entero arriba y la cara abajo. |

Dos escenas vecinas con el mismo layout se unen: el seguimiento de cara es uno
solo y no hay salto en el corte. Dos ``screen_face`` se unen solo si la cara
está en el mismo lugar (la cámara web no se movió).
"""

from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from .classify import SceneInfo, _iou
from .scenes import Scene

FILL = 'fill'
VERSUS = 'versus'
BLURRED = 'blurred'
SCREEN_FACE = 'screen_face'
SCENE_LAYOUTS = (FILL, VERSUS, BLURRED, SCREEN_FACE)


@dataclass(frozen=True)
class PlannedScene:
    start: float
    end: float
    layout: str
    # Solo en ``screen_face``: la cara de la escena en la fuente (x, y, w, h).
    face: Optional[Tuple[float, float, float, float]] = None


def choose_layout(info: SceneInfo) -> str:
    if info.faces <= 0:
        return BLURRED
    if info.screen:
        return SCREEN_FACE
    if info.faces >= 2 and info.face_centers and min(info.face_centers) < 0.5 <= max(info.face_centers):
        return VERSUS
    return FILL


def plan_scenes(scenes: Sequence[Scene], infos: Sequence[SceneInfo]) -> List[PlannedScene]:
    """El layout de cada escena, con las vecinas de igual layout unidas."""
    plan: List[PlannedScene] = []
    for scene, info in zip(scenes, infos):
        layout = choose_layout(info)
        face = info.main_face if layout == SCREEN_FACE else None
        previous = plan[-1] if plan else None
        same = previous is not None and previous.layout == layout and (
            layout != SCREEN_FACE or (face and previous.face and _iou(face, previous.face) > 0)
        )
        if same:
            plan[-1] = PlannedScene(previous.start, scene.end, layout, previous.face)
        else:
            plan.append(PlannedScene(scene.start, scene.end, layout, face))
    return plan
