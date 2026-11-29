"""A synthetic 16:9 slide with labelled boxes, for the guided zoom tests."""
from pathlib import Path

import numpy as np
from django.conf import settings
from PIL import Image, ImageDraw, ImageFont

# x, y, width, height at 1920x1080, and the two lines of each label.
BOXES = {
    "clientes": (120, 250, 520, 170, ("Clientes", "Navegador y app móvil")),
    "balanceador": (720, 250, 520, 170, ("Balanceador de carga", "Load balancer")),
    "servidores": (1320, 250, 480, 170, ("Servidores web", "Django y Gunicorn")),
    "base": (120, 640, 520, 170, ("Base de datos", "PostgreSQL")),
    "cola": (720, 640, 520, 170, ("Cola de tareas", "Celery workers")),
    "almacenamiento": (1320, 640, 480, 170, ("Almacenamiento", "Cloudflare R2")),
}


def slide(width=1920, height=1080) -> np.ndarray:
    """The slide as an RGB frame."""
    font = str(Path(settings.FONTS_DIR) / "Montserrat-Bold.ttf")
    scale = width / 1920
    image = Image.new("RGB", (width, height), (245, 246, 250))
    draw = ImageDraw.Draw(image)
    draw.text((int(120 * scale), int(70 * scale)), "Arquitectura del sistema",
              font=ImageFont.truetype(font, int(64 * scale)), fill=(20, 24, 40))
    big, small = ImageFont.truetype(font, int(40 * scale)), ImageFont.truetype(font, int(30 * scale))
    for x, y, w, h, (first, second) in BOXES.values():
        x, y, w, h = (int(value * scale) for value in (x, y, w, h))
        draw.rounded_rectangle((x, y, x + w, y + h), radius=int(18 * scale), fill=(255, 255, 255),
                               outline=(60, 90, 200), width=max(2, int(4 * scale)))
        draw.text((x + int(30 * scale), y + int(30 * scale)), first, font=big, fill=(20, 24, 40))
        draw.text((x + int(30 * scale), y + int(95 * scale)), second, font=small, fill=(90, 96, 120))
    return np.asarray(image)


def shown(window, aspect=9 / 16):
    """The labels whose text starts inside a camera window (their first 200 px, both lines)."""
    crop = window.box(aspect)
    return {
        name for name, (x, y, _w, _h, _lines) in BOXES.items()
        if crop.x <= x + 30 and x + 230 <= crop.x2 and crop.y <= y + 30 and y + 130 <= crop.y2
    }


def inside(name, x, y) -> bool:
    bx, by, bw, bh, _ = BOXES[name]
    return bx <= x <= bx + bw and by <= y <= by + bh


def say(sentences, word_seconds=0.38):
    """Transcript words (``{text, start, end}``) for ``(start, sentence)`` pairs."""
    words = []
    for start, sentence in sentences:
        for index, text in enumerate(sentence.split()):
            at = start + index * word_seconds
            words.append({"text": text, "start": round(at, 2), "end": round(at + word_seconds - 0.04, 2)})
    return words
