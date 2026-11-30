import json
import math
import re
import subprocess
import logging
import os
import shutil
from fractions import Fraction
from typing import Optional, List, Tuple

logger = logging.getLogger(__name__)

class FFmpegManager:
    """
    Utility class for FFmpeg operations, optimized for web proxy generation.
    """

    # Upper bounds for the audio steps of AI ingestion: decoding a long video's
    # audio takes minutes, a probe takes seconds. A hung process otherwise holds
    # the worker (and the project lock, renewed by its heartbeat) indefinitely.
    AUDIO_EXTRACT_TIMEOUT_SECONDS = 1800
    PROBE_TIMEOUT_SECONDS = 120

    # Web proxy (CORE-04): it is only a 480p preview for the paper-edit UI, so
    # encoding speed matters more than compression. 'ultrafast' encodes several
    # times faster than 'fast' for a somewhat larger file. The proxy runs in its
    # own task (outside the ingestion time limit), so it gets its own timeout.
    PROXY_PRESET = 'ultrafast'
    PROXY_TIMEOUT_SECONDS = 1800

    @staticmethod
    def generate_web_proxy(input_path: str, output_path: str) -> str:
        """
        Generates an ultra-lightweight web proxy (<480p) optimized for streaming.
        
        Parameters:
        - Resolution: max 480p (scaled maintaining aspect ratio).
        - Video Codec: libx264, profile main, preset PROXY_PRESET (ultrafast), crf 28.
        - Audio Codec: aac, bitrate 96k.
        - Optimization: -movflags +faststart (for immediate playback).
        """
        if not os.path.exists(input_path):
            raise FileNotFoundError(f"Input file not found: {input_path}")

        # Command for generating web proxy
        # -vf scale=-2:480 ensures height is 480 and width is proportional (must be even for libx264)
        command = [
            'ffmpeg', '-y',
            '-i', input_path,
            '-vf', 'scale=-2:480',
            '-vcodec', 'libx264',
            '-profile:v', 'main',
            '-preset', FFmpegManager.PROXY_PRESET,
            '-crf', '28',
            '-acodec', 'aac',
            '-b:a', '96k',
            '-movflags', '+faststart',
            output_path
        ]

        logger.info(f"ðŸŽžï¸ [FFMPEG] Starting proxy generation: {input_path} -> {output_path}")
        
        try:
            # Use subprocess.run with capture_output=True to handle errors better
            result = subprocess.run(
                command, check=True, capture_output=True, text=True,
                timeout=FFmpegManager.PROXY_TIMEOUT_SECONDS,
            )
            logger.info("âœ… [FFMPEG] Proxy generated successfully.")
            return output_path
        except subprocess.TimeoutExpired as e:
            # subprocess.run already killed the process.
            logger.error("[FFMPEG] Proxy generation timed out after %ss", e.timeout)
            raise RuntimeError(f"FFmpeg proxy generation timed out after {e.timeout}s") from e
        except subprocess.CalledProcessError as e:
            error_msg = e.stderr or "Unknown error"
            logger.error(f"âŒ [FFMPEG] Failed to generate proxy: {error_msg}")
            raise RuntimeError(f"FFmpeg proxy generation failed: {error_msg}")
        except Exception as e:
            logger.error(f"âŒ [FFMPEG] Unexpected error: {str(e)}")
            raise e

    @staticmethod
    def cleanup_local_file(file_path: str):
        """Removes a local file if it exists."""
        try:
            if os.path.exists(file_path):
                os.remove(file_path)
                logger.info(f"ðŸ§¹ [FFMPEG] Cleaned up local file: {file_path}")
        except Exception as e:
            logger.warning(f"âš ï¸  [FFMPEG] Could not cleanup file {file_path}: {e}")

    @staticmethod
    def extract_flac_audio(
        input_path: str,
        output_path: str,
        start_time: Optional[float] = None,
        duration: Optional[float] = None
    ) -> str:
        """
        Extracts speech-optimized mono 16kHz FLAC audio from a media file.
        Uses: -vn -ac 1 -ar 16000 -c:a flac

        Args:
            input_path: Source video or audio file path.
            output_path: Target .flac file path.
            start_time: Optional start offset in seconds.
            duration: Optional segment duration in seconds.
        """
        if not os.path.exists(input_path):
            raise FileNotFoundError(f"Input file not found: {input_path}")

        command = ['ffmpeg', '-y']

        # Fast seeking with -ss before -i if start_time provided
        if start_time is not None and start_time > 0:
            command.extend(['-ss', str(start_time)])

        command.extend(['-i', input_path])

        if duration is not None and duration > 0:
            command.extend(['-t', str(duration)])

        # Audio extraction flags: no video, 1 audio channel, 16kHz sample rate, flac codec
        command.extend(['-vn', '-ac', '1', '-ar', '16000', '-c:a', 'flac', output_path])

        logger.info(f"🎙️ [FFMPEG] Extracting FLAC: {input_path} (start={start_time}, dur={duration}) -> {output_path}")

        try:
            subprocess.run(
                command, check=True, capture_output=True, text=True,
                timeout=FFmpegManager.AUDIO_EXTRACT_TIMEOUT_SECONDS,
            )
            return output_path
        except subprocess.TimeoutExpired as e:
            # subprocess.run already killed the process. Deterministic for the
            # same file in practice, so it is not retried (RuntimeError).
            logger.error("[FFMPEG] FLAC extraction timed out after %ss", e.timeout)
            raise RuntimeError(f"FFmpeg audio extraction timed out after {e.timeout}s") from e
        except subprocess.CalledProcessError as e:
            error_msg = e.stderr or "Unknown error"
            logger.error(f"❌ [FFMPEG] Failed to extract FLAC audio: {error_msg}")
            raise RuntimeError(f"FFmpeg audio extraction failed: {error_msg}")
        except Exception as e:
            logger.error(f"❌ [FFMPEG] Unexpected error extracting audio: {str(e)}")
            raise e

    @staticmethod
    def get_media_duration(file_path: str) -> float:
        """
        Retrieves the exact media duration in seconds using ffprobe.
        """
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"File not found: {file_path}")

        command = [
            'ffprobe',
            '-v', 'error',
            '-show_entries', 'format=duration',
            '-of', 'default=noprint_wrappers=1:nokey=1',
            file_path
        ]

        try:
            result = subprocess.run(
                command, check=True, capture_output=True, text=True,
                timeout=FFmpegManager.PROBE_TIMEOUT_SECONDS,
            )
            duration_str = result.stdout.strip()
            return float(duration_str)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError) as e:
            logger.error(f"❌ [FFMPEG] Failed to get duration for {file_path}: {e}")
            raise RuntimeError(f"Could not determine media duration for {file_path}: {e}")

    # --- Quitar silencios (jump cuts) ---
    # Una pausa es audio por debajo de SILENCE_NOISE_DB durante SILENCE_MIN_SECONDS o más.
    SILENCE_NOISE_DB = -30
    SILENCE_MIN_SECONDS = 0.5
    # Lo que se deja de cada pausa a cada lado, para no comerse el final ni el comienzo de
    # una palabra.
    SILENCE_MARGIN_SECONDS = 0.1
    # Un corte más chico que esto no se hace (los dos tramos quedan unidos), y un tramo más
    # corto que SILENCE_MIN_KEEP_SECONDS se descarta: sería un parpadeo.
    SILENCE_MIN_CUT_SECONDS = 0.1
    SILENCE_MIN_KEEP_SECONDS = 0.2
    # Con más tramos que estos el clip queda como está: el grafo de filtros crece con cada
    # tramo y un clip así no es un caso real de «Quitar silencios».
    SILENCE_MAX_SEGMENTS = 300
    # Topes de cada proceso, bien por debajo del límite de un render de clip
    # (RENDER_CLIP_SOFT_TIME_LIMIT, 2 h). Detectar solo decodifica el audio; cortar
    # re-codifica el clip entero.
    SILENCE_DETECT_TIMEOUT_SECONDS = 600
    SILENCE_CUT_TIMEOUT_SECONDS = 1800
    # Cuánto puede diferir la duración del archivo cortado de la esperada antes de
    # descartarlo.
    SILENCE_DURATION_TOLERANCE_SECONDS = 0.5

    @staticmethod
    def remove_silences_from_video(
        input_path: str,
        output_path: str,
        noise_threshold: float = SILENCE_NOISE_DB,
        duration: float = SILENCE_MIN_SECONDS,
        margin: float = SILENCE_MARGIN_SECONDS,
        min_cut: float = SILENCE_MIN_CUT_SECONDS,
        min_keep: float = SILENCE_MIN_KEEP_SECONDS,
    ) -> str:
        """
        Quita las pausas de un video (jump cuts) cortando video y audio en los mismos puntos.

        1. Detecta las pausas en el audio con ``silencedetect`` (``noise_threshold`` dB,
           ``duration`` segundos como mínimo).
        2. Arma los tramos a conservar (``keep_segments``) y los lleva a cuadros enteros.
        3. Corta los dos streams con ``trim``/``atrim`` + ``concat`` en un solo ffmpeg, con
           el codec y las opciones del render (``render_encode_options``).

        Devuelve ``output_path`` cuando escribió el video cortado, o ``input_path`` cuando
        no hay nada para quitar o algo falló (se loguea un warning y el clip sale sin
        cortar). ``output_path`` solo existe si quedó completo: se escribe en un archivo
        aparte y se renombra al final.

        Antes esto usaba ``silenceremove`` con ``-vcodec copy``: acortaba solo el audio, y
        cada pausa lo adelantaba un poco más respecto de la imagen y los subtítulos.
        """
        if not os.path.exists(input_path):
            raise FileNotFoundError(f"Input file not found: {input_path}")

        root, ext = os.path.splitext(output_path)
        partial_path = f"{root}.parcial{ext or '.mp4'}"
        try:
            fps, total, has_audio = FFmpegManager._probe_for_cut(input_path)
            if not has_audio:
                return input_path
            silences = FFmpegManager.detect_silences(input_path, noise_threshold, duration)
            keeps = FFmpegManager.keep_segments(silences, total, margin, min_cut, min_keep)
            frames = FFmpegManager._segments_to_frames(keeps, total, fps)
            if not frames:
                # Todo el clip es pausa: no se entrega un video vacío.
                logger.warning("render.silences_skipped reason=all_silence")
                return input_path
            if frames == [(0, None)]:
                return input_path
            if len(frames) > FFmpegManager.SILENCE_MAX_SEGMENTS:
                logger.warning("render.silences_skipped reason=too_many_segments segments=%d", len(frames))
                return input_path

            command = FFmpegManager._cut_command(input_path, partial_path, frames, fps)
            subprocess.run(
                command, check=True, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=FFmpegManager.SILENCE_CUT_TIMEOUT_SECONDS,
            )

            expected = sum(
                (total if end is None else float(end / fps)) - float(start / fps) for start, end in frames
            )
            if not os.path.isfile(partial_path) or os.path.getsize(partial_path) == 0:
                raise RuntimeError('silence_cut_not_written')
            written = FFmpegManager.get_media_duration(partial_path)
            if abs(written - expected) > FFmpegManager.SILENCE_DURATION_TOLERANCE_SECONDS:
                raise RuntimeError('silence_cut_wrong_duration')

            os.replace(partial_path, output_path)
            logger.info(
                "render.silences_removed segments=%d seconds_before=%.2f seconds_after=%.2f",
                len(frames), total, written,
            )
            return output_path
        except Exception as exc:
            _reraise_time_limit(exc)
            # Solo la clase del error: el stderr de ffmpeg lleva rutas del disco.
            logger.warning("render.silences_failed error=%s", type(exc).__name__)
            return input_path
        finally:
            # Nunca queda un archivo a medio escribir, tampoco si el render se corta por tiempo.
            try:
                if os.path.exists(partial_path):
                    os.remove(partial_path)
            except OSError:
                pass

    @staticmethod
    def _probe_for_cut(path: str) -> Tuple[Fraction, float, bool]:
        """Los cuadros por segundo del video, la duración del archivo y si tiene audio."""
        result = subprocess.run(
            [
                'ffprobe', '-v', 'error',
                '-show_entries', 'stream=codec_type,avg_frame_rate,r_frame_rate:format=duration',
                '-of', 'json', path,
            ],
            check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL,
            timeout=FFmpegManager.PROBE_TIMEOUT_SECONDS,
        )
        info = json.loads(result.stdout)
        streams = info.get('streams') or []
        video = next((s for s in streams if s.get('codec_type') == 'video'), None)
        if video is None:
            raise RuntimeError('silence_cut_no_video')
        fps = None
        for key in ('avg_frame_rate', 'r_frame_rate'):
            try:
                rate = Fraction(video.get(key) or '0')
            except (ValueError, ZeroDivisionError):
                continue
            if rate > 0:
                fps = rate
                break
        if fps is None:
            raise RuntimeError('silence_cut_no_frame_rate')
        total = float(info['format']['duration'])
        if not math.isfinite(total) or total <= 0:
            raise RuntimeError('silence_cut_no_duration')
        return fps, total, any(s.get('codec_type') == 'audio' for s in streams)

    @staticmethod
    def detect_silences(
        path: str, noise_threshold: float = SILENCE_NOISE_DB, duration: float = SILENCE_MIN_SECONDS,
    ) -> List[Tuple[float, Optional[float]]]:
        """
        Las pausas del audio de ``path`` como pares ``(inicio, fin)`` en segundos, en orden.
        El fin es None en una pausa que llega hasta el final del archivo sin que ffmpeg la
        cierre.
        """
        result = subprocess.run(
            [
                'ffmpeg', '-nostdin', '-hide_banner', '-nostats', '-i', path,
                '-map', '0:a:0', '-vn',
                '-af', f'silencedetect=noise={float(noise_threshold):g}dB:d={float(duration):g}',
                '-f', 'null', '-',
            ],
            check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL,
            timeout=FFmpegManager.SILENCE_DETECT_TIMEOUT_SECONDS,
        )
        return FFmpegManager.parse_silences(result.stderr or '')

    @staticmethod
    def parse_silences(stderr: str) -> List[Tuple[float, Optional[float]]]:
        """
        Las pausas que ``silencedetect`` dejó escritas en ``stderr``, entre las demás líneas
        de ffmpeg. Un comienzo sin su fin es una pausa que llega hasta el final (fin None).
        """
        silences: List[Tuple[float, Optional[float]]] = []
        start = None
        for kind, value in _SILENCE_LINE.findall(stderr):
            if kind == 'start':
                start = max(0.0, float(value))
            elif start is not None:
                silences.append((start, float(value)))
                start = None
        if start is not None:
            silences.append((start, None))
        return silences

    @staticmethod
    def keep_segments(
        silences, total: float,
        margin: float = SILENCE_MARGIN_SECONDS,
        min_cut: float = SILENCE_MIN_CUT_SECONDS,
        min_keep: float = SILENCE_MIN_KEEP_SECONDS,
    ) -> List[Tuple[float, float]]:
        """
        Los tramos ``(inicio, fin)`` que se conservan de un archivo de ``total`` segundos.

        - De cada pausa se deja ``margin`` a cada lado. En una pausa que toca el comienzo o
          el final del archivo, ese lado se quita entero: ahí no hay palabra que cuidar.
        - Un corte de menos de ``min_cut`` no se hace: los dos tramos quedan unidos.
        - Un tramo de menos de ``min_keep`` se descarta.

        Sin pausas para quitar devuelve ``[(0, total)]``; si todo es pausa, ``[]``.
        """
        edge = 1e-3
        cuts = []
        for start, end in sorted((s, total if e is None else e) for s, e in silences):
            start = 0.0 if start <= edge else start + margin
            end = total if end >= total - edge else end - margin
            start, end = max(0.0, start), min(total, end)
            if end - start < min_cut:
                continue
            if cuts and start <= cuts[-1][1]:
                cuts[-1] = (cuts[-1][0], max(cuts[-1][1], end))
            else:
                cuts.append((start, end))

        keeps, cursor = [], 0.0
        for start, end in cuts:
            keeps.append((cursor, start))
            cursor = end
        keeps.append((cursor, total))
        if not cuts:
            return keeps
        return [(start, end) for start, end in keeps if end - start >= min_keep]

    @staticmethod
    def _segments_to_frames(keeps, total: float, fps: Fraction) -> List[Tuple[int, Optional[int]]]:
        """
        Los tramos en cuadros enteros ``(primero, último + 1)``, abiertos hacia afuera, para
        que video y audio se corten en el mismo instante: el borde de un cuadro. None como
        fin es «hasta el final del archivo». Los tramos que se tocan quedan unidos.
        """
        frames: List[Tuple[int, Optional[int]]] = []
        for start, end in keeps:
            first = max(0, math.floor(start * fps + 1e-6))
            last = None if end >= total - 1e-3 else math.ceil(end * fps - 1e-6)
            if last is not None and last <= first:
                continue
            if frames and (frames[-1][1] is None or first <= frames[-1][1]):
                previous_first, previous_last = frames[-1]
                if previous_last is not None:
                    previous_last = None if last is None else max(previous_last, last)
                frames[-1] = (previous_first, previous_last)
            else:
                frames.append((first, last))
        return frames

    @staticmethod
    def _cut_command(input_path: str, output_path: str, frames, fps: Fraction) -> List[str]:
        """
        El ffmpeg que escribe los tramos ``frames`` de ``input_path`` uno atrás del otro.

        Cada tramo sale de los dos streams con el mismo comienzo y el mismo fin (``trim`` y
        ``atrim``) y ``concat`` los pega de a pares, así el audio nunca se corre respecto de
        la imagen. El video se pide medio cuadro antes de cada borde: ``trim`` compara
        tiempos, y así un redondeo nunca deja afuera el cuadro del borde. El audio se corta
        en el borde exacto.
        """
        # Las opciones del render, para que el clip cortado salga como cualquier otro.
        from apps.videos.utils.moviepy_utils import RENDER_AUDIO_CODEC, RENDER_CODEC, render_encode_options

        def seconds(frame, shift=Fraction(0)):
            return f"{max(0.0, float((frame + shift) / fps)):.6f}"

        count = len(frames)
        half = Fraction(-1, 2)
        graph = [
            f"[0:v:0]split={count}" + ''.join(f"[vi{i}]" for i in range(count)),
            f"[0:a:0]asplit={count}" + ''.join(f"[ai{i}]" for i in range(count)),
        ]
        for i, (first, last) in enumerate(frames):
            video = f"start={seconds(first, half)}"
            audio = f"start={seconds(first)}"
            if last is not None:
                video += f":end={seconds(last, half)}"
                audio += f":end={seconds(last)}"
            graph.append(f"[vi{i}]trim={video},setpts=PTS-STARTPTS[v{i}]")
            graph.append(f"[ai{i}]atrim={audio},asetpts=PTS-STARTPTS[a{i}]")
        graph.append(''.join(f"[v{i}][a{i}]" for i in range(count)) + f"concat=n={count}:v=1:a=1[v][a]")

        options = render_encode_options()
        return [
            'ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-y',
            '-i', input_path,
            '-filter_complex', ';'.join(graph),
            '-map', '[v]', '-map', '[a]',
            '-c:v', RENDER_CODEC, '-preset', options['preset'], '-threads', str(options['threads']),
            # La misma cadencia del archivo que entra: concat no la declara.
            '-r', f"{fps.numerator}/{fps.denominator}",
            *options['ffmpeg_params'],
            '-c:a', RENDER_AUDIO_CODEC,
            output_path,
        ]


# Las líneas que ``silencedetect`` escribe en stderr: «silence_start: 1.5» y «silence_end: 3.5 | ...».
# ffmpeg imprime el número con %.6g: uno muy chico sale con exponente («6.80272e-05»), y sin
# leer el exponente una pausa que empieza en el segundo 0 se leería como una en el 6,8.
_SILENCE_LINE = re.compile(r'silence_(start|end):\s*(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)')


def _reraise_time_limit(exc: BaseException) -> None:
    """El límite de tiempo del render nunca se traga como una falla de este paso."""
    from celery.exceptions import SoftTimeLimitExceeded, TimeLimitExceeded

    if isinstance(exc, (SoftTimeLimitExceeded, TimeLimitExceeded)):
        raise exc
