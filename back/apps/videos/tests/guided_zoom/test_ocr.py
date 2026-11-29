"""
Zoom guiado: leer el texto en pantalla con Tesseract (services/guided_zoom/ocr.py).

Los tests marcados con ``needs_tesseract`` leen una imagen de verdad: se saltean
donde no está instalado (una máquina de desarrollo), pero el CI lo instala y con
``CI=true`` su falta es un fallo, no un salto.
"""
import os
import subprocess
from unittest.mock import patch

import numpy as np
import pytest
from django.core.cache import cache

from apps.videos.services.guided_zoom import ocr
from apps.videos.services.guided_zoom.matching import build_lines

from .slide import BOXES, inside, slide


def _tesseract_ready():
    if not ocr.available():
        return False
    listed = subprocess.run([ocr.binary(), "--list-langs"], capture_output=True, text=True).stdout.split()
    return {"spa", "eng"} <= set(listed)


def test_the_ci_has_tesseract_with_spanish_and_english():
    if not os.environ.get("CI"):
        pytest.skip("Solo se exige en el CI.")
    assert _tesseract_ready(), "El CI tiene que instalar tesseract-ocr, tesseract-ocr-spa y tesseract-ocr-eng."


needs_tesseract = pytest.mark.skipif(not _tesseract_ready(), reason="tesseract con spa y eng no está instalado")

TSV = "\n".join([
    "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
    "1\t1\t0\t0\t0\t0\t0\t0\t1920\t1080\t-1\t",
    "5\t1\t1\t1\t1\t1\t100\t50\t200\t40\t96.5\tBalanceador",
    "5\t1\t1\t1\t1\t2\t320\t50\t60\t40\t41.0\tdc",
    "5\t1\t1\t1\t1\t3\t400\t50\t90\t40\t91.0\t\"carga\"",
    "5\t1\t1\t1\t1\t4\t500\t50\t10\t40\t95.0\t|",
    "5\t1\t1\t1\t1\t5\t520\t50\tx\t40\t95.0\troto",
    "",
])


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()
    yield
    cache.clear()


def test_the_tsv_keeps_confident_words_with_their_boxes():
    words = ocr.parse_tsv(TSV, scale=2.0)

    assert [(w.text, w.x, w.y, w.w, w.h) for w in words] == [
        ("Balanceador", 200, 100, 400, 80), ('"carga"', 800, 100, 180, 80),
    ]
    assert words[0].conf == 96.5
    assert ocr.parse_tsv("") == [] and ocr.parse_tsv("not\ta\ttsv") == []


def test_a_frame_is_read_once_and_then_comes_from_the_cache():
    frame = np.full((90, 160, 3), 200, dtype=np.uint8)
    with patch.object(ocr, "_run_tesseract", return_value=TSV) as run:
        first = ocr.read_frame(frame)
        second = ocr.read_frame(frame.copy())
        other = frame.copy()
        other[10:20, 10:20] = 0
        ocr.read_frame(other)

    assert first == second and [w.text for w in first] == ["Balanceador", '"carga"']
    assert run.call_count == 2  # the same pixels once; another frame, again


def test_the_boxes_come_back_in_pixels_of_the_frame_whatever_size_was_read():
    small = np.full((360, 640, 3), 255, dtype=np.uint8)  # read at twice its size
    with patch.object(ocr, "_run_tesseract", return_value=TSV):
        words = ocr.read_frame(small)

    assert (words[0].x, words[0].y, words[0].w, words[0].h) == (50, 25, 100, 20)


def test_without_the_binary_or_on_a_failure_there_are_no_words_and_nothing_raises():
    frame = np.full((90, 160, 3), 200, dtype=np.uint8)
    with patch.object(ocr, "binary", return_value=None), patch.object(ocr.subprocess, "run") as run:
        assert ocr.read_frame(frame) == []
        run.assert_not_called()
    for failure in (subprocess.TimeoutExpired("tesseract", 15), subprocess.CalledProcessError(1, "tesseract"), OSError()):
        with patch.object(ocr, "binary", return_value="/usr/bin/tesseract"), \
                patch.object(ocr.subprocess, "run", side_effect=failure):
            assert ocr.read_frame(frame) == []
    # A failed reading is not cached: the next render tries again.
    with patch.object(ocr, "_run_tesseract", return_value=TSV) as run:
        assert len(ocr.read_frame(frame)) == 2
        run.assert_called_once()
    assert ocr.read_frame(None) == []


def test_a_cache_that_is_down_does_not_stop_the_reading():
    frame = np.full((90, 160, 3), 200, dtype=np.uint8)
    with patch.object(ocr.cache, "get", side_effect=ConnectionError()), \
            patch.object(ocr.cache, "set", side_effect=ConnectionError()), \
            patch.object(ocr, "_run_tesseract", return_value=TSV):
        assert len(ocr.read_frame(frame)) == 2


def test_the_reading_never_logs_the_text_on_screen(caplog):
    with patch.object(ocr, "binary", return_value="/usr/bin/tesseract"), \
            patch.object(ocr.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "t", stderr=b"secreto")):
        with caplog.at_level("DEBUG"):
            ocr.read_frame(np.full((90, 160, 3), 200, dtype=np.uint8))

    assert "guided_zoom.ocr_failed error=CalledProcessError" in caplog.text
    assert "secreto" not in caplog.text


@needs_tesseract
@pytest.mark.parametrize("width, height", [(1920, 1080), (1280, 720)])
def test_tesseract_reads_the_labels_of_a_slide_where_they_are(width, height):
    words = ocr.read_frame(slide(width, height))
    scale = 1920 / width

    found = {}
    for word in words:
        found.setdefault(word.text.lower().strip('.,"'), word)
    for text, box in (("balanceador", "balanceador"), ("clientes", "clientes"), ("postgresql", "base"),
                      ("almacenamiento", "almacenamiento"), ("balancer", "balanceador"), ("móvil", "clientes")):
        assert text in found, f"no leyó «{text}»"
        word = found[text]
        assert inside(box, (word.x + word.w / 2) * scale, (word.y + word.h / 2) * scale)
        assert word.conf >= ocr.MIN_CONFIDENCE


@needs_tesseract
def test_each_label_of_the_slide_is_one_target_with_its_two_lines():
    lines = build_lines(ocr.read_frame(slide()))

    by_tokens = {line.tokens: line for line in lines}
    spanish, english = by_tokens[("balanceador", "carga")], by_tokens[("load", "balancer")]
    assert spanish.target == english.target
    x, y, w, h, _ = BOXES["balanceador"]
    assert x <= spanish.target.x and spanish.target.x2 <= x + w and y <= spanish.target.y and spanish.target.y2 <= y + h
    # One target per box, plus the title.
    assert len({line.target for line in lines}) == len(BOXES) + 1
