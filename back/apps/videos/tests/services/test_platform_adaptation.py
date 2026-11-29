import re
import shutil
import subprocess
import time
from types import SimpleNamespace

import pytest

from apps.integrations.social.base import INSTAGRAM_REELS, YOUTUBE_SHORTS
from apps.videos.services.platform_adaptation import clip_speech, safe_trim_end
from apps.videos.services.publishing import _encode


def source(words, *, start=0, end=200, metadata=None, export=None, approved=None):
    clip = SimpleNamespace(start_time=start, end_time=end, s3_object_key='clips/a.mp4')
    project = SimpleNamespace(
        transcript_data=[{'start': a, 'end': b, 'text': str(a)} for a, b in words] if words is not None else None,
        metadata=metadata or {}, final_export_r2_key=export, approved_segments=approved,
    )
    return clip, project


def test_uses_the_latest_safe_gap_and_converts_source_to_render_time():
    clip, project = source([(10, 11), (68, 69), (69.5, 71), (71, 73)], start=10, end=100)
    assert safe_trim_end(clip, project, YOUTUBE_SHORTS, 60) == pytest.approx(59.38)


def test_overlapping_segments_never_make_a_cut_inside_a_word():
    clip, project = source([(0, 40), (10, 58), (57, 65)], end=100)
    assert safe_trim_end(clip, project, YOUTUBE_SHORTS, 60) is None


def test_missing_or_invalid_timestamps_refuse_automatic_trim():
    clip, project = source(None)
    assert safe_trim_end(clip, project, YOUTUBE_SHORTS, 60) is None
    project.transcript_data = [{'start': 'bad', 'end': 60}]
    assert safe_trim_end(clip, project, YOUTUBE_SHORTS, 60) is None


def test_verified_silence_can_be_shortened_but_reels_keeps_its_minimum():
    clip, project = source([], metadata={'no_speech': True})
    assert safe_trim_end(clip, project, INSTAGRAM_REELS, 90) == pytest.approx(89.8)
    assert safe_trim_end(clip, project, INSTAGRAM_REELS, 3) is None


def test_concatenated_export_maps_each_source_range():
    clip, project = source(
        [(12, 15), (112, 116)], end=80, export='clips/a.mp4',
        approved=[{'start': 10, 'end': 60}, {'start': 100, 'end': 130}],
    )
    assert clip_speech(clip, project) == [(2, 5, '12'), (62, 66, '112')]
    assert safe_trim_end(clip, project, YOUTUBE_SHORTS, 60) == pytest.approx(59.8)
    project.approved_segments = None
    assert safe_trim_end(clip, project, YOUTUBE_SHORTS, 60) is None


@pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='FFmpeg is not installed')
def test_reencode_produces_a_decodable_mp4_and_stops_before_next_word(tmp_path):
    source_path, target = tmp_path / 'synthetic.mp4', tmp_path / 'trimmed.mp4'
    subprocess.run([
        'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=blue:s=180x320:r=25',
        '-f', 'lavfi', '-i', 'sine=f=440:r=48000', '-t', '2.4', '-c:v', 'libx264', '-c:a', 'aac', str(source_path),
    ], check=True, timeout=30)
    original = source_path.read_bytes()
    clip, project = source([(0.1, 0.8), (1.3, 2.3)], end=2.4)
    cut = safe_trim_end(clip, project, YOUTUBE_SHORTS, 1.4)
    assert cut == pytest.approx(1.18)
    _encode(source_path, target, cut, 256_000_000, time.monotonic() + 30, trim_at=cut)
    decoded = subprocess.run([
        'ffmpeg', '-v', 'error', '-i', str(target), '-progress', 'pipe:1', '-f', 'null', '-',
    ], check=True, capture_output=True, text=True, timeout=30)
    duration = int(re.findall(r'out_time_us=(\d+)', decoded.stdout)[-1]) / 1_000_000
    assert 0.8 < duration < 1.3
    assert source_path.read_bytes() == original
