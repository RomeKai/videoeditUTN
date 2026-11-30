"""
Words on screen, read locally with the Tesseract CLI (Spanish and English).

``read_frame`` returns the words of one frame with their box and confidence.
It never raises for an OCR problem (no binary, a timeout, an unreadable
frame): it returns no words, and the layout keeps its default framing.

Results are cached by the hash of the frame that Tesseract reads: decoding
the same second of the same source gives the same pixels, so a rerender or
an overlapping clip does not read it again.
"""

import csv
import hashlib
import io
import logging
import os
import shutil
import subprocess
from dataclasses import dataclass
from typing import List, Optional

import cv2
import numpy as np
from django.conf import settings
from django.core.cache import cache

from . import reraise_time_limit

logger = logging.getLogger(__name__)

DEFAULT_LANGS = "spa+eng"
# Sparse text: finds labels scattered over a diagram, not only paragraphs.
PAGE_SEGMENTATION_MODE = "11"
MIN_CONFIDENCE = 60.0
# Tesseract reads the frame at a width in this range: a 4K frame is shrunk
# (time), a small one is enlarged (small letters are misread).
MAX_READ_WIDTH = 1920
MIN_READ_WIDTH = 1280
TIMEOUT_SECONDS = 15
# A day covers the rerenders of a working session; the words on screen are not kept longer.
CACHE_SECONDS = 24 * 3600
CACHE_VERSION = 1
_TSV_WORD_LEVEL = "5"


@dataclass(frozen=True)
class OcrWord:
    """A word on screen: its text, its box in pixels of the frame and its confidence (0 to 100)."""

    text: str
    x: int
    y: int
    w: int
    h: int
    conf: float


def binary() -> Optional[str]:
    return shutil.which("tesseract")


def available() -> bool:
    return binary() is not None


def languages() -> str:
    return str(getattr(settings, "AI_GUIDED_ZOOM_OCR_LANGS", DEFAULT_LANGS) or DEFAULT_LANGS)


def _read_width(width: int) -> int:
    if width > MAX_READ_WIDTH:
        return MAX_READ_WIDTH
    if width < MIN_READ_WIDTH:
        return min(MAX_READ_WIDTH, width * 2)
    return width


def _gray_for_reading(frame: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY) if frame.ndim == 3 else frame
    height, width = gray.shape[:2]
    read_w = _read_width(width)
    if read_w == width:
        return np.ascontiguousarray(gray)
    read_h = max(1, round(height * read_w / width))
    interpolation = cv2.INTER_AREA if read_w < width else cv2.INTER_CUBIC
    return cv2.resize(gray, (read_w, read_h), interpolation=interpolation)


def frame_key(gray: np.ndarray, langs: str) -> str:
    digest = hashlib.sha1(gray.tobytes())
    digest.update(f"{gray.shape[1]}x{gray.shape[0]}:{langs}".encode())
    return f"guided_zoom:ocr:v{CACHE_VERSION}:{digest.hexdigest()}"


def parse_tsv(tsv: str, scale: float = 1.0, min_confidence: float = MIN_CONFIDENCE) -> List[OcrWord]:
    """The words of Tesseract's TSV output, with their boxes multiplied by ``scale``."""
    words = []
    rows = csv.reader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE)
    for row in rows:
        if len(row) < 12 or row[0] != _TSV_WORD_LEVEL:
            continue
        text = row[11].strip()
        try:
            left, top, width, height = (int(value) for value in row[6:10])
            conf = float(row[10])
        except ValueError:
            continue
        if conf < min_confidence or width <= 0 or height <= 0 or not any(ch.isalnum() for ch in text):
            continue
        words.append(OcrWord(
            text=text, x=round(left * scale), y=round(top * scale),
            w=max(1, round(width * scale)), h=max(1, round(height * scale)), conf=conf,
        ))
    return words


def _run_tesseract(gray: np.ndarray, langs: str) -> Optional[str]:
    path = binary()
    if path is None:
        logger.warning("guided_zoom.ocr_unavailable reason=no_binary")
        return None
    encoded, png = cv2.imencode(".png", gray)
    if not encoded:
        return None
    try:
        done = subprocess.run(
            [path, "stdin", "stdout", "-l", langs, "--psm", PAGE_SEGMENTATION_MODE, "tsv"],
            input=png.tobytes(), capture_output=True, timeout=TIMEOUT_SECONDS, check=True,
            # One thread per call: the render already uses the worker's cores.
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("guided_zoom.ocr_failed error=%s", type(exc).__name__)
        return None
    return done.stdout.decode("utf-8", errors="replace")


def read_frame(frame: np.ndarray) -> List[OcrWord]:
    """The words on an RGB (or gray) frame, with boxes in pixels of that frame."""
    if frame is None or frame.size == 0:
        return []
    langs = languages()
    gray = _gray_for_reading(frame)
    scale = frame.shape[1] / gray.shape[1]
    key = frame_key(gray, langs)
    try:
        cached = cache.get(key)
    except Exception as exc:  # a cache that is down never stops a render
        reraise_time_limit(exc)
        logger.warning("guided_zoom.ocr_cache_failed error=%s", type(exc).__name__)
        cached = None
    if cached is not None:
        return [OcrWord(*item) for item in cached]
    tsv = _run_tesseract(gray, langs)
    if tsv is None:
        return []
    words = parse_tsv(tsv, scale=scale)
    try:
        cache.set(key, [(w.text, w.x, w.y, w.w, w.h, w.conf) for w in words], CACHE_SECONDS)
    except Exception as exc:
        reraise_time_limit(exc)
        logger.warning("guided_zoom.ocr_cache_failed error=%s", type(exc).__name__)
    return words
