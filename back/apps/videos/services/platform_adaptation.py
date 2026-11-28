"""Choose a safe end point in the timeline of a rendered clip."""
import math

from apps.integrations.social.base import INSTAGRAM_REELS

# Leave room for ASR timestamp precision, video frames and AAC packet rounding.
SPEECH_MARGIN = 0.12
ENCODE_MARGIN = 0.20


def _speech(items):
    if not isinstance(items, list):
        return None
    intervals = []
    for item in items:
        try:
            start, end = float(item['start']), float(item['end'])
            text = item.get('text', '')
        except (KeyError, TypeError, ValueError):
            return None
        if not all(map(math.isfinite, (start, end))) or not 0 <= start < end:
            return None
        intervals.append((start, end, str(text)))
    return intervals


def clip_speech(clip, project):
    """Transcription intervals in render time, or None if its mapping is unknown."""
    source = _speech(project.transcript_data)
    if not source:
        return [] if source == [] and (project.metadata or {}).get('no_speech') is True else None
    ranges = [(clip.start_time, clip.end_time)]
    # Legacy paper edits concatenate several source ranges into a single
    # export. The slug/title is editable, so use the persisted export key.
    if clip.s3_object_key and clip.s3_object_key == project.final_export_r2_key:
        approved = project.approved_segments or (project.metadata or {}).get('approved_segments')
        intervals = _speech(approved)
        if not intervals or abs(sum(end - start for start, end, _ in intervals) - clip.end_time) > ENCODE_MARGIN:
            return None
        ranges = [(start, end) for start, end, _ in intervals]
    words, offset = [], 0.0
    for first, last in ranges:
        words.extend(
            (offset + max(start, first) - first, offset + min(end, last) - first, text)
            for start, end, text in source if start < last and end > first
        )
        offset += last - first
    return sorted(words)


def safe_trim_end(clip, project, platform, limit):
    """Latest supported gap before the platform limit, relative to the clip."""
    words = clip_speech(clip, project)
    if words is None:
        return None
    latest = min(limit, clip.end_time - clip.start_time) - ENCODE_MARGIN
    minimum = 3 + ENCODE_MARGIN if platform == INSTAGRAM_REELS else 1
    if not words:
        return latest if latest >= minimum else None

    safe_end, spoken_until = None, 0.0
    # Words may overlap. Keep the union of occupied time while scanning.
    for start, end, _ in words:
        candidate = min(latest, start - SPEECH_MARGIN)
        if spoken_until > 0 and candidate >= max(minimum, spoken_until + SPEECH_MARGIN):
            safe_end = candidate
        if end >= latest:
            return safe_end
        spoken_until = max(spoken_until, end)
    # With no later timestamp, cut just after the last observed speech.
    terminal = spoken_until + SPEECH_MARGIN
    return terminal if minimum <= terminal <= latest else safe_end
