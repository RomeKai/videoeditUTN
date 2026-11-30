"""
«Zoom guiado por lo que se dice» (layout ``guided_zoom``).

For talks and tutorials with slides, code or diagrams: the frame of the clip
pans and zooms to the text on screen that the speaker is naming.

- ``ocr``: reads the words on screen with Tesseract, locally (no LLM call).
- ``matching``: matches them with the spoken words and picks a target over time.
- ``camera``: turns the targets into a smooth path of crop windows.
- ``render``: reads the keyframes of a clip and renders each frame of that path.

The layout strategy is ``layouts/guided_zoom.py``.

Opt-in and behind ``AI_GUIDED_ZOOM_ENABLED`` (default False): while it is off
the API refuses the layout and the web app does not offer it.
"""

from django.conf import settings

LAYOUT = "guided_zoom"


def is_enabled() -> bool:
    return bool(getattr(settings, "AI_GUIDED_ZOOM_ENABLED", False))


def reraise_time_limit(exc: BaseException) -> None:
    """A render that ran out of time must stop: its time limit is never swallowed as a failure of the zoom."""
    from celery.exceptions import SoftTimeLimitExceeded, TimeLimitExceeded

    if isinstance(exc, (SoftTimeLimitExceeded, TimeLimitExceeded)):
        raise exc
