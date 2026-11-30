"""
«Quitar silencios» (``FFmpegManager.remove_silences_from_video``): las pausas se cortan
del video y del audio en los mismos puntos.

Antes el paso acortaba solo el audio (``silenceremove`` con ``-vcodec copy``): cada pausa
quitada adelantaba el audio un poco más respecto de la imagen y de los subtítulos quemados.

Las pruebas usan un video sintético hecho con ffmpeg, sin servicios externos: un destello
blanco y un pitido que empiezan juntos, separados por silencios de 2 s. Después del corte
se mide de verdad dónde quedó cada uno: el destello por el brillo de cada cuadro y el
pitido por la energía del audio.
"""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from fractions import Fraction
from unittest.mock import MagicMock, patch

import numpy as np
from celery.exceptions import SoftTimeLimitExceeded
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from moviepy import VideoFileClip

from apps.users.models import Workspace
from apps.videos.models import VideoClip, VideoProject
from apps.videos.services.render_engine import RenderEngine
from apps.videos.utils.ffmpeg_utils import FFmpegManager

RUN = "apps.videos.utils.ffmpeg_utils.subprocess.run"
REAL_RUN = subprocess.run
LOGGER = "apps.videos.utils.ffmpeg_utils"

FPS = 24
FRAME = 1 / FPS
DURATION = 10
# Dónde empieza cada destello y su pitido, y cuánto duran.
STARTS = (1.0, 3.5, 6.0, 8.5)
BEEP_SECONDS = 0.5
SAMPLE_RATE = 48000


def _run(command):
    return REAL_RUN(command, check=True, capture_output=True, timeout=120)


def make_video(path, starts=STARTS, tone_all_along=False):
    """
    Un video negro de DURATION segundos con un destello blanco de BEEP_SECONDS en cada
    ``starts``, y un pitido de 1 kHz en esos mismos momentos. Con ``tone_all_along`` el
    pitido suena de punta a punta: un clip sin pausas.
    """
    when = "+".join(f"between(t,{s},{s + BEEP_SECONDS})" for s in starts) or "0"
    # El pitido termina una muestra antes que el destello: `between` incluye los dos bordes.
    audible = "1" if tone_all_along else "+".join(f"gte(t,{s})*lt(t,{s + BEEP_SECONDS})" for s in starts) or "0"
    _run([
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"color=c=black:s=160x120:r={FPS}:d={DURATION}",
        "-f", "lavfi", "-i", f"aevalsrc='0.5*sin(2*PI*1000*t)*({audible})':s=44100:d={DURATION}",
        "-vf", f"drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='{when}'",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac",
        path,
    ])
    return path


def stream_durations(path):
    """La duración en segundos del stream de video y del de audio."""
    out = _run([
        "ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration", "-of", "json", path,
    ]).stdout
    return {s["codec_type"]: float(s["duration"]) for s in json.loads(out)["streams"]}


def frame_rate(path):
    out = _run([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=avg_frame_rate", "-of", "json", path,
    ]).stdout
    return Fraction(json.loads(out)["streams"][0]["avg_frame_rate"])


def flash_starts(path):
    """El segundo en que empieza cada destello: el primer cuadro claro después de uno oscuro."""
    times = [
        float(line) for line in _run([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "frame=best_effort_timestamp_time", "-of", "csv=p=0", path,
        ]).stdout.decode().replace(",", "").split()
    ]
    raw = _run([
        "ffmpeg", "-nostdin", "-v", "error", "-i", path, "-map", "0:v:0",
        "-vf", "scale=8:8,format=gray", "-fps_mode", "passthrough", "-f", "rawvideo", "-",
    ]).stdout
    brightness = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 64).mean(axis=1)
    assert len(brightness) == len(times), (len(brightness), len(times))
    bright = brightness > 128
    return [times[i] for i in range(len(bright)) if bright[i] and (i == 0 or not bright[i - 1])]


def beep_starts(path):
    """El segundo en que empieza cada pitido: la primera ventana de 1 ms con energía después de 50 ms sin ella."""
    raw = _run([
        "ffmpeg", "-nostdin", "-v", "error", "-i", path, "-map", "0:a:0",
        "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-",
    ]).stdout
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768
    window = SAMPLE_RATE // 1000
    usable = len(samples) - len(samples) % window
    rms = np.sqrt((samples[:usable].reshape(-1, window) ** 2).mean(axis=1))
    loud = rms > 0.1  # el pitido tiene 0,35 de RMS
    starts, quiet = [], 50
    for i in range(len(loud)):
        if loud[i]:
            if quiet >= 50:
                starts.append(i / 1000)
            quiet = 0
        else:
            quiet += 1
    return starts


def sha256(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


class SilenceVideoCase(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.fixtures = tempfile.mkdtemp(prefix="silencios-fixtures-")
        cls.addClassCleanup(shutil.rmtree, cls.fixtures, ignore_errors=True)
        cls.with_pauses = make_video(os.path.join(cls.fixtures, "con_pausas.mp4"))
        cls.without_pauses = make_video(os.path.join(cls.fixtures, "sin_pausas.mp4"), tone_all_along=True)

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="silencios-")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.source = shutil.copy(self.with_pauses, os.path.join(self.dir, "clip.mp4"))
        self.target = os.path.join(self.dir, "clip_processed.mp4")

    def files(self):
        return sorted(os.listdir(self.dir))


class SynchronisedCutTests(SilenceVideoCase):
    def test_the_fixture_is_measured_where_it_was_made(self):
        # Si la medición estuviera mal, las demás pruebas no dirían nada.
        self.assertEqual(len(flash_starts(self.source)), len(STARTS))
        for flash, beep, start in zip(flash_starts(self.source), beep_starts(self.source), STARTS):
            self.assertAlmostEqual(flash, start, delta=FRAME)
            self.assertAlmostEqual(beep, start, delta=FRAME)

    def test_video_and_audio_last_the_same_after_the_cut(self):
        result = FFmpegManager.remove_silences_from_video(self.source, self.target)

        self.assertEqual(result, self.target)
        durations = stream_durations(self.target)
        self.assertAlmostEqual(durations["video"], durations["audio"], delta=FRAME)
        # 4 pitidos de 0,5 s con 0,1 s de margen a cada lado, redondeado a cuadros hacia afuera.
        self.assertGreater(durations["video"], 2.7)
        self.assertLess(durations["video"], 2.8 + 8 * FRAME)

    def test_every_beep_still_starts_with_its_flash(self):
        FFmpegManager.remove_silences_from_video(self.source, self.target)

        flashes, beeps = flash_starts(self.target), beep_starts(self.target)
        self.assertEqual(len(flashes), len(STARTS))
        self.assertEqual(len(beeps), len(STARTS))
        for flash, beep in zip(flashes, beeps):
            self.assertAlmostEqual(beep, flash, delta=FRAME)
        # El último es el que más se corría: cada pausa quitada sumaba desfase.
        self.assertAlmostEqual(beeps[-1], flashes[-1], delta=FRAME)

    def test_the_cut_keeps_the_frame_rate_and_the_size(self):
        FFmpegManager.remove_silences_from_video(self.source, self.target)

        self.assertEqual(frame_rate(self.target), FPS)
        out = _run([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height,codec_name,pix_fmt", "-of", "json", self.target,
        ]).stdout
        self.assertEqual(
            json.loads(out)["streams"][0],
            {"codec_name": "h264", "width": 160, "height": 120, "pix_fmt": "yuv420p"},
        )

    def test_only_the_finished_file_is_left(self):
        FFmpegManager.remove_silences_from_video(self.source, self.target)

        self.assertEqual(self.files(), ["clip.mp4", "clip_processed.mp4"])


class NothingToCutTests(SilenceVideoCase):
    def test_a_clip_without_pauses_is_returned_as_it_is_without_encoding(self):
        source = shutil.copy(self.without_pauses, os.path.join(self.dir, "seguido.mp4"))
        before = sha256(source)

        with patch(RUN, side_effect=REAL_RUN) as run:
            result = FFmpegManager.remove_silences_from_video(source, self.target)

        self.assertEqual(result, source)
        self.assertEqual(sha256(source), before)
        self.assertFalse(os.path.exists(self.target))
        self.assertFalse(any("-filter_complex" in call.args[0] for call in run.call_args_list))

    def test_a_clip_that_is_all_silence_is_left_alone(self):
        source = make_video(os.path.join(self.dir, "mudo.mp4"), starts=())

        with self.assertLogs(LOGGER, level="WARNING") as logs:
            result = FFmpegManager.remove_silences_from_video(source, self.target)

        self.assertEqual(result, source)
        self.assertFalse(os.path.exists(self.target))
        self.assertIn("render.silences_skipped reason=all_silence", logs.output[0])

    def test_a_clip_without_audio_is_left_alone(self):
        source = os.path.join(self.dir, "sin_audio.mp4")
        _run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", self.source, "-an", "-c:v", "copy", source])

        self.assertEqual(FFmpegManager.remove_silences_from_video(source, self.target), source)
        self.assertFalse(os.path.exists(self.target))

    def test_with_too_many_segments_the_clip_is_left_alone(self):
        with patch.object(FFmpegManager, "SILENCE_MAX_SEGMENTS", 3), \
                self.assertLogs(LOGGER, level="WARNING") as logs:
            result = FFmpegManager.remove_silences_from_video(self.source, self.target)

        self.assertEqual(result, self.source)
        self.assertIn("reason=too_many_segments segments=4", logs.output[0])


def failing_cut(error, leave=b"medio archivo"):
    """Un ``subprocess.run`` que deja pasar todo salvo el corte: ahí escribe ``leave`` y falla con ``error``."""
    def run(command, **kwargs):
        if "-filter_complex" not in command:
            return REAL_RUN(command, **kwargs)
        if leave is not None:
            with open(command[-1], "wb") as handle:
                handle.write(leave)
        raise error
    return run


class FailureTests(SilenceVideoCase):
    def assert_original_untouched(self, result, before):
        self.assertEqual(result, self.source)
        self.assertEqual(sha256(self.source), before)
        self.assertEqual(self.files(), ["clip.mp4"])

    def test_when_ffmpeg_fails_the_original_comes_back(self):
        before = sha256(self.source)
        error = subprocess.CalledProcessError(1, ["ffmpeg"], stderr=f"{self.source}: Invalid data")

        with patch(RUN, side_effect=failing_cut(error)), self.assertLogs(LOGGER, level="WARNING") as logs:
            result = FFmpegManager.remove_silences_from_video(self.source, self.target)

        self.assert_original_untouched(result, before)
        # Solo la clase del error: ni rutas ni el stderr de ffmpeg.
        self.assertEqual(logs.output, [f"WARNING:{LOGGER}:render.silences_failed error=CalledProcessError"])

    def test_when_the_cut_times_out_the_original_comes_back(self):
        before = sha256(self.source)
        error = subprocess.TimeoutExpired(["ffmpeg"], 1800)

        with patch(RUN, side_effect=failing_cut(error)), self.assertLogs(LOGGER, level="WARNING") as logs:
            result = FFmpegManager.remove_silences_from_video(self.source, self.target)

        self.assert_original_untouched(result, before)
        self.assertIn("error=TimeoutExpired", logs.output[0])

    def test_when_the_detection_fails_the_original_comes_back(self):
        before = sha256(self.source)

        def run(command, **kwargs):
            if any("silencedetect" in str(part) for part in command):
                raise subprocess.CalledProcessError(1, command)
            return REAL_RUN(command, **kwargs)

        with patch(RUN, side_effect=run), self.assertLogs(LOGGER, level="WARNING"):
            result = FFmpegManager.remove_silences_from_video(self.source, self.target)

        self.assert_original_untouched(result, before)

    def test_a_cut_of_the_wrong_length_is_thrown_away(self):
        before = sha256(self.source)

        def run(command, **kwargs):
            if "-filter_complex" in command:
                # ffmpeg «termina bien», pero deja el clip entero en vez del cortado.
                shutil.copy(self.with_pauses, command[-1])
                return subprocess.CompletedProcess(command, 0)
            return REAL_RUN(command, **kwargs)

        with patch(RUN, side_effect=run), self.assertLogs(LOGGER, level="WARNING") as logs:
            result = FFmpegManager.remove_silences_from_video(self.source, self.target)

        self.assert_original_untouched(result, before)
        self.assertIn("error=RuntimeError", logs.output[0])

    def test_the_render_time_limit_is_not_swallowed_and_leaves_no_half_file(self):
        with patch(RUN, side_effect=failing_cut(SoftTimeLimitExceeded())):
            with self.assertRaises(SoftTimeLimitExceeded):
                FFmpegManager.remove_silences_from_video(self.source, self.target)

        self.assertEqual(self.files(), ["clip.mp4"])

    def test_every_process_has_a_timeout(self):
        with patch(RUN, side_effect=REAL_RUN) as run:
            FFmpegManager.remove_silences_from_video(self.source, self.target)

        self.assertGreaterEqual(run.call_count, 3)
        for call in run.call_args_list:
            self.assertGreater(call.kwargs.get("timeout") or 0, 0, call.args[0][:2])


class EncodeOptionsTests(SimpleTestCase):
    def command(self):
        return FFmpegManager._cut_command("in.mp4", "out.mp4", [(0, 12), (48, None)], Fraction(24))

    def test_the_cut_encodes_like_the_render(self):
        command = self.command()

        for option, value in (("-c:v", "libx264"), ("-preset", "medium"), ("-threads", "4"),
                              ("-pix_fmt", "yuv420p"), ("-c:a", "aac"), ("-r", "24/1")):
            self.assertEqual(command[command.index(option) + 1], value)
        self.assertNotIn("-crf", command)
        self.assertEqual(command[-1], "out.mp4")

    @override_settings(RENDER_FFMPEG_PRESET="veryfast", RENDER_FFMPEG_CRF="20")
    def test_the_cut_follows_the_render_settings(self):
        command = self.command()

        self.assertEqual(command[command.index("-preset") + 1], "veryfast")
        self.assertEqual(command[command.index("-crf") + 1], "20")

    def test_video_and_audio_are_cut_at_the_same_frame_edges(self):
        graph = self.command()[self.command().index("-filter_complex") + 1]

        # El video se pide medio cuadro antes del borde; el audio, en el borde.
        self.assertIn("[vi0]trim=start=0.000000:end=0.479167,setpts=PTS-STARTPTS[v0]", graph)
        self.assertIn("[ai0]atrim=start=0.000000:end=0.500000,asetpts=PTS-STARTPTS[a0]", graph)
        self.assertIn("[vi1]trim=start=1.979167,setpts=PTS-STARTPTS[v1]", graph)
        self.assertIn("[ai1]atrim=start=2.000000,asetpts=PTS-STARTPTS[a1]", graph)
        self.assertTrue(graph.endswith("[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]"))


class ParseSilencesTests(SimpleTestCase):
    """Lo que ``silencedetect`` deja en stderr, con un texto fijo: sin correr ffmpeg."""

    def test_start_and_end_pairs_are_read_in_order(self):
        stderr = (
            "[silencedetect @ 0x55d0] silence_start: 1.5093\n"
            "[silencedetect @ 0x55d0] silence_end: 3.50621 | silence_duration: 1.99692\n"
            "[silencedetect @ 0x55d0] silence_start: 4.01696\n"
            "[silencedetect @ 0x55d0] silence_end: 6.01406 | silence_duration: 1.9971\n"
        )
        self.assertEqual(FFmpegManager.parse_silences(stderr), [(1.5093, 3.50621), (4.01696, 6.01406)])

    def test_a_number_with_an_exponent_is_read_whole(self):
        # ffmpeg imprime con %.6g: una pausa que empieza a 68 microsegundos sale «6.80272e-05».
        # Sin el exponente se leía como 6,8 s, después de su propio fin.
        stderr = (
            "[silencedetect @ 0x55d0] silence_start: 6.80272e-05\n"
            "[silencedetect @ 0x55d0] silence_end: 3.00002 | silence_duration: 2.99995\n"
            "[silencedetect @ 0x55d0] silence_start: 1.2E+01\n"
            "[silencedetect @ 0x55d0] silence_end: 1.35e+01 | silence_duration: 1.5\n"
        )
        self.assertEqual(FFmpegManager.parse_silences(stderr), [(6.80272e-05, 3.00002), (12.0, 13.5)])
        # Y los tramos salen bien: la pausa del comienzo se quita entera.
        self.assertEqual(
            [(round(a, 3), round(b, 3)) for a, b in FFmpegManager.keep_segments([(6.80272e-05, 3.00002)], 8.0)],
            [(2.9, 8.0)],
        )

    def test_a_negative_start_counts_as_the_beginning(self):
        stderr = (
            "[silencedetect @ 0x55d0] silence_start: -0.0230385\n"
            "[silencedetect @ 0x55d0] silence_end: 1.02168 | silence_duration: 1.04472\n"
            "[silencedetect @ 0x55d0] silence_start: -2.5e-05\n"
            "[silencedetect @ 0x55d0] silence_end: 2 | silence_duration: 2\n"
        )
        self.assertEqual(FFmpegManager.parse_silences(stderr), [(0.0, 1.02168), (0.0, 2.0)])

    def test_a_start_without_its_end_runs_to_the_end_of_the_file(self):
        stderr = (
            "[silencedetect @ 0x55d0] silence_start: 1.5\n"
            "[silencedetect @ 0x55d0] silence_end: 3.5 | silence_duration: 2\n"
            "[silencedetect @ 0x55d0] silence_start: 9.00934\n"
        )
        self.assertEqual(FFmpegManager.parse_silences(stderr), [(1.5, 3.5), (9.00934, None)])

    def test_the_other_lines_of_ffmpeg_are_ignored(self):
        stderr = (
            "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'clip.mp4':\n"
            "  Duration: 00:00:10.00, start: 0.000000, bitrate: 85 kb/s\n"
            "  Stream #0:1[0x2](und): Audio: aac (LC), 44100 Hz, mono, fltp, 69 kb/s\n"
            "[silencedetect @ 0x55d0] silence_start: 0\n"
            "size=N/A time=00:00:00.99 bitrate=N/A speed=1.2e+03x\n"
            "[silencedetect @ 0x55d0] silence_end: 1.02168 | silence_duration: 1.02168\n"
            "[aac @ 0x7f] silence_end: no es un número\n"
            "video:0kB audio:1723kB subtitle:0kB other streams:0kB global headers:0kB\n"
        )
        self.assertEqual(FFmpegManager.parse_silences(stderr), [(0.0, 1.02168)])
        self.assertEqual(FFmpegManager.parse_silences(""), [])


class KeepSegmentsTests(SimpleTestCase):
    def keep(self, silences, total=10.0, **options):
        return [
            (round(a, 3), round(b, 3)) for a, b in FFmpegManager.keep_segments(silences, total, **options)
        ]

    def test_without_pauses_everything_is_kept(self):
        self.assertEqual(self.keep([]), [(0.0, 10.0)])

    def test_a_margin_is_left_on_each_side_of_a_pause(self):
        self.assertEqual(self.keep([(2.0, 4.0)]), [(0.0, 2.1), (3.9, 10.0)])
        self.assertEqual(self.keep([(2.0, 4.0)], margin=0.25), [(0.0, 2.25), (3.75, 10.0)])

    def test_a_pause_at_the_start_or_the_end_goes_whole_on_that_side(self):
        self.assertEqual(self.keep([(0.0, 1.0), (9.0, 10.0)]), [(0.9, 9.1)])
        # Una pausa que ffmpeg no cerró llega hasta el final.
        self.assertEqual(self.keep([(9.0, None)]), [(0.0, 9.1)])

    def test_segments_too_close_are_joined(self):
        # Con 0,25 s de margen, de la pausa de 0,55 s quedarían 0,05 s para cortar: no se corta.
        self.assertEqual(self.keep([(2.0, 2.55)], margin=0.25), [(0.0, 10.0)])
        self.assertEqual(self.keep([(2.0, 2.55), (5.0, 7.0)], margin=0.25), [(0.0, 5.25), (6.75, 10.0)])

    def test_segments_too_short_are_dropped(self):
        # Entre las dos pausas hay 0,05 s de sonido: con los márgenes no llega al mínimo de 0,3 s.
        self.assertEqual(
            self.keep([(1.0, 3.0), (3.05, 6.0)], min_keep=0.3), [(0.0, 1.1), (5.9, 10.0)],
        )
        # Con el mínimo por defecto (0,2 s) ese tramo se conserva.
        self.assertEqual(
            self.keep([(1.0, 3.0), (3.05, 6.0)]), [(0.0, 1.1), (2.9, 3.15), (5.9, 10.0)],
        )

    def test_all_silence_keeps_nothing(self):
        self.assertEqual(self.keep([(0.0, 10.0)]), [])
        self.assertEqual(self.keep([(0.0, None)]), [])

    def test_segments_go_to_whole_frames_outwards_and_touching_ones_are_joined(self):
        frames = FFmpegManager._segments_to_frames([(0.0, 2.1), (3.9, 10.0)], 10.0, Fraction(24))
        self.assertEqual(frames, [(0, 51), (93, None)])  # 2,1 s = 50,4 cuadros; 3,9 s = 93,6

        frames = FFmpegManager._segments_to_frames([(0.0, 2.01), (2.03, 10.0)], 10.0, Fraction(24))
        self.assertEqual(frames, [(0, None)])  # el corte no llega a un cuadro: no hay nada que cortar


class RenderEngineStepTests(SilenceVideoCase):
    """El paso del render: el clip cortado reemplaza al original de una vez, o no lo toca."""

    def test_the_cut_clip_replaces_the_render_output(self):
        RenderEngine._remove_silences(self.source, "clip-1")

        self.assertEqual(self.files(), ["clip.mp4"])
        durations = stream_durations(self.source)
        self.assertLess(durations["video"], 3.2)
        self.assertAlmostEqual(durations["video"], durations["audio"], delta=FRAME)

    def test_a_failed_cut_leaves_the_render_output_as_it_was(self):
        before = sha256(self.source)

        with patch(RUN, side_effect=failing_cut(subprocess.CalledProcessError(1, ["ffmpeg"]))):
            RenderEngine._remove_silences(self.source, "clip-1")

        self.assertEqual(self.files(), ["clip.mp4"])
        self.assertEqual(sha256(self.source), before)

    def test_a_half_written_file_never_replaces_the_render_output(self):
        # Aunque el paso dejara un archivo a medias y no lo devolviera, el render no lo usa y lo borra.
        before = sha256(self.source)

        def half_written(input_path, output_path, **kwargs):
            with open(output_path, "wb") as handle:
                handle.write(b"medio archivo")
            return input_path

        with patch.object(FFmpegManager, "remove_silences_from_video", side_effect=half_written):
            RenderEngine._remove_silences(self.source, "clip-1")

        self.assertEqual(self.files(), ["clip.mp4"])
        self.assertEqual(sha256(self.source), before)


class RenderClipTests(TestCase):
    """El render entero, con MoviePy y ffmpeg de verdad: lo que se sube ya está cortado y en sincronía."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.fixtures = tempfile.mkdtemp(prefix="silencios-render-")
        cls.addClassCleanup(shutil.rmtree, cls.fixtures, ignore_errors=True)
        cls.footage = make_video(os.path.join(cls.fixtures, "con_pausas.mp4"))

    def setUp(self):
        user = get_user_model().objects.create_user(username="sil", email="sil@test.com", password="pw")
        workspace = Workspace.objects.create(name="Silencios", owner=user)
        self.media = tempfile.mkdtemp(prefix="silencios-media-")
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        self.project = VideoProject.objects.create(
            workspace=workspace, uploaded_by=user, title="Silencios",
            source_file="videos/raw/source.mp4", add_subtitles=False,
        )
        self.clip = VideoClip.objects.create(
            project=self.project, title="c", start_time=0, end_time=DURATION, status=VideoClip.Status.RENDERING,
        )

    def render(self, thumbnail=None):
        """Renderiza el clip y devuelve lo que se midió del archivo que se subió."""
        seen = {}
        thumbnail = thumbnail or MagicMock(return_value=None)

        def upload(local_file_path, **kwargs):
            seen.update(
                durations=stream_durations(local_file_path),
                flashes=flash_starts(local_file_path),
                beeps=beep_starts(local_file_path),
                files=sorted(os.listdir(os.path.dirname(local_file_path))),
                name=os.path.basename(local_file_path),
            )
            return "clips/key.mp4"

        footage = VideoFileClip(self.footage)
        self.addCleanup(footage.close)
        layout = MagicMock()
        layout.apply.return_value = footage
        engine = "apps.videos.services.render_engine"
        with override_settings(MEDIA_ROOT=self.media), \
                patch(f"{engine}.VideoFileClip") as video, \
                patch(f"{engine}.get_layout_strategy", return_value=layout), \
                patch(f"{engine}.project_needs_watermark", return_value=False), \
                patch("apps.videos.services.clip_media.make_clip_thumbnail", thumbnail), \
                patch("apps.videos.services.storage_service.CloudflareR2Manager.upload_video", side_effect=upload):
            video.return_value.subclipped.return_value = MagicMock()
            self.assertTrue(RenderEngine.render_clip(self.clip.id))
        return seen

    def test_with_remove_silences_the_uploaded_clip_is_cut_and_in_sync(self):
        VideoProject.objects.filter(pk=self.project.pk).update(remove_silences=True)

        seen = self.render()

        self.assertLess(seen["durations"]["video"], 3.2)
        self.assertAlmostEqual(seen["durations"]["video"], seen["durations"]["audio"], delta=FRAME)
        self.assertEqual((len(seen["flashes"]), len(seen["beeps"])), (len(STARTS), len(STARTS)))
        for flash, beep in zip(seen["flashes"], seen["beeps"]):
            self.assertAlmostEqual(beep, flash, delta=FRAME)
        # Al subir, en el directorio temporal solo está el clip terminado; después, nada.
        self.assertEqual(seen["files"], [seen["name"]])
        self.assertEqual(os.listdir(os.path.join(self.media, "videos", "clips", "temp")), [])

    def test_the_stored_trim_of_the_clip_does_not_change(self):
        VideoProject.objects.filter(pk=self.project.pk).update(remove_silences=True)

        self.render()

        self.clip.refresh_from_db()
        self.assertEqual(
            (self.clip.start_time, self.clip.end_time, self.clip.rendered_start_time, self.clip.rendered_end_time),
            (0, DURATION, 0, DURATION),
        )

    def test_without_remove_silences_the_clip_keeps_its_pauses(self):
        with patch.object(FFmpegManager, "remove_silences_from_video") as step:
            seen = self.render()

        step.assert_not_called()
        self.assertAlmostEqual(seen["durations"]["video"], DURATION, delta=2 * FRAME)
        for flash, beep, start in zip(seen["flashes"], seen["beeps"], STARTS):
            self.assertAlmostEqual(flash, start, delta=FRAME)
            self.assertAlmostEqual(beep, start, delta=FRAME)

    def test_the_thumbnail_is_asked_with_the_duration_of_the_cut_file(self):
        VideoProject.objects.filter(pk=self.project.pk).update(remove_silences=True)
        thumbnail = MagicMock(return_value=None)

        seen = self.render(thumbnail)

        # El recorte dura 10 s; el archivo, 3 s. Con 10 s la miniatura se pedía donde ya no hay video
        # en un clip que queda en menos de 1 s.
        duration = thumbnail.call_args.args[3]
        self.assertAlmostEqual(duration, seen["durations"]["video"], delta=2 * FRAME)
        self.assertLess(duration, 3.2)

    def test_a_clip_cut_to_less_than_a_second_still_gets_its_thumbnail(self):
        from apps.videos.services import clip_media

        # Un solo pitido de 0,5 s: sin sus pausas quedan 0,7 s de un recorte de 10 s.
        self.footage = make_video(os.path.join(self.media, "un_pitido.mp4"), starts=(4.0,))
        VideoProject.objects.filter(pk=self.project.pk).update(remove_silences=True)
        made = {}

        def thumbnail(clip_id, video_path, clip_key, duration):
            image = os.path.join(self.media, "miniatura.jpg")
            clip_media.extract_frame(video_path, image, duration)
            made.update(duration=duration, size=os.path.getsize(image))
            return "clips/key.jpg"

        seen = self.render(thumbnail)

        self.assertLess(seen["durations"]["video"], 1.0)
        self.assertLess(made["duration"], 1.0)
        self.assertGreater(made["size"], 0)
        self.clip.refresh_from_db()
        self.assertEqual(self.clip.thumbnail_object_key, "clips/key.jpg")

    def test_without_remove_silences_the_thumbnail_uses_the_trim_without_probing_the_file(self):
        thumbnail = MagicMock(return_value=None)

        with patch.object(FFmpegManager, "get_media_duration") as probe:
            self.render(thumbnail)

        probe.assert_not_called()
        self.assertEqual(thumbnail.call_args.args[3], DURATION)

    def test_if_the_cut_file_cannot_be_probed_the_thumbnail_falls_back_to_the_trim(self):
        self.assertEqual(RenderEngine._file_seconds(os.path.join(self.media, "no_existe.mp4"), 7.5), 7.5)
