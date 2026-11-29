import logging

# --- Rendering Constants ---
RENDER_FPS = 24
RENDER_CODEC = 'libx264'
RENDER_AUDIO_CODEC = 'aac'
RENDER_PRESET = 'medium'
RENDER_THREADS = 4
FFMPEG_PARAMS = ['-pix_fmt', 'yuv420p']
# The presets libx264 knows, fastest first ('placebo' is left out on purpose).
X264_PRESETS = ('ultrafast', 'superfast', 'veryfast', 'faster', 'fast', 'medium', 'slow', 'slower', 'veryslow')
# The constant quality (CRF) a setting may ask for: libx264's default is 23, lower is better and
# larger. Outside this range it is either wasteful or visibly bad.
MIN_CRF, MAX_CRF = 16, 30

logger = logging.getLogger(__name__)


def _int_setting(name):
    from django.conf import settings

    value = getattr(settings, name, None)
    if value in (None, ''):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        logger.warning('render.bad_setting name=%s', name)
        return None


def render_encode_options() -> dict:
    """
    ``preset``, ``threads`` and ``ffmpeg_params`` for the ``write_videofile`` of a final render.
    Without settings they are what the render always used: 'medium', 4 threads and FFMPEG_PARAMS
    (libx264 at its default constant quality, CRF 23).

    - ``RENDER_FFMPEG_PRESET``: one of X264_PRESETS. A faster preset is less CPU per clip; at
      the same CRF it also costs a little quality and changes the size of the file.
    - ``RENDER_FFMPEG_CRF``: the constant quality, MIN_CRF to MAX_CRF. A faster preset with a
      lower CRF keeps the quality of 'medium' in a larger file (measured: 'veryfast' at 20
      against 'medium' at 23), which is what a machine with few CPUs sets.

    The threads stay at RENDER_THREADS: with 2 CPUs, 2 threads or 4 cost the encoder the same.
    A value that is not valid is logged (its name, never the value) and ignored. None of this
    changes the resolution, the frame rate or the pixel format, nor anything that is charged.
    """
    from django.conf import settings

    preset = str(getattr(settings, 'RENDER_FFMPEG_PRESET', '') or '').strip().lower()
    if preset not in X264_PRESETS:
        if preset:
            logger.warning('render.unknown_preset fallback=%s', RENDER_PRESET)
        preset = RENDER_PRESET

    params = list(FFMPEG_PARAMS)
    crf = _int_setting('RENDER_FFMPEG_CRF')
    if crf is not None:
        if MIN_CRF <= crf <= MAX_CRF:
            params += ['-crf', str(crf)]
        else:
            logger.warning('render.bad_setting name=RENDER_FFMPEG_CRF')
    return {'preset': preset, 'threads': RENDER_THREADS, 'ffmpeg_params': params}


def ensure_even(val: float | int) -> int:
    """
    Ensures dimension is an even integer to prevent H.264 / libx264 codec crashes.
    Odd dimensions cause ffmpeg error: 'width not divisible by 2'.
    """
    val_int = int(round(val))
    return val_int if val_int % 2 == 0 else val_int + 1


def preparar_video_viral(input_path: str, output_path: str) -> None:
    """
    Prepares a video for viral sharing by resizing it to a vertical format.
    - Resizes the video to 1080x1920 resolution.
    - Ensures strict even-numbered dimensions for compatibility.
    - Uses H.264 codec for encoding.
    """
    from moviepy import VideoFileClip

    with VideoFileClip(input_path) as video:
        resized_video = video.resized(new_size=(1080, 1920))
        resized_video.write_videofile(
            output_path,
            codec=RENDER_CODEC,
            fps=RENDER_FPS,
            preset=RENDER_PRESET,
            ffmpeg_params=FFMPEG_PARAMS,
        )

