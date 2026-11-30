"""
«Diseño automático por escena» (layout ``auto``).

Un video 16:9 de una charla o un tutorial alterna entre una persona a cámara,
dos personas y pantallas (diapositivas, código). Un solo layout para todo el
clip falla: seguir la cara recorta las diapositivas, y el fondo borroso
desperdicia las partes habladas. Este paquete parte el clip en escenas, las
clasifica **en la máquina** (sin llamadas a un LLM) y arma cada escena con un
layout que ya existe:

- ``scenes``: dónde cambia la escena (diferencia entre cuadros) y el largo mínimo.
- ``classify``: cuántas caras hay (el detector de MediaPipe que ya usa el
  seguimiento de caras) y si hay «contenido de pantalla» (heurística de imagen).
- ``choose``: la tabla escena -> layout.
- ``layout``: ``AutoLayout``, la estrategia que ``LAYOUT_REGISTRY`` registra
  como ``auto``: aplica el layout de cada escena y los concatena.

Se ofrece solo con ``AI_AUTO_LAYOUT_ENABLED=True`` (``auto_layout_enabled``).
"""

from django.conf import settings

AUTO_LAYOUT = 'auto'
AUTO_LAYOUT_DISABLED = "El diseño automático por escena no está habilitado."


def reraise_time_limit(exc):
    """Un render que se quedó sin tiempo tiene que parar: el límite de la tarea nunca se traga."""
    from celery.exceptions import SoftTimeLimitExceeded, TimeLimitExceeded

    if isinstance(exc, (SoftTimeLimitExceeded, TimeLimitExceeded)):
        raise exc


def auto_layout_enabled() -> bool:
    return bool(getattr(settings, 'AI_AUTO_LAYOUT_ENABLED', False))
