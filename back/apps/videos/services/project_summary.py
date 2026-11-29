"""
What the project screens show about a project beyond its fields (D1 header,
Resumen and Actividad), read from what the backend already keeps:

- ``cost``: the creation reservation (``metadata['reservation_id']``), the
  Transaction that pays for processing the project: how much and whether it
  is still reserved, was charged or was returned.
- ``stage_timings``: ``metadata['stage_durations']`` (the last successful run
  of each stage, INFRA-02) and ``metadata['stage_finished_at']`` (when it
  ended). Stages that finished before ``stage_finished_at`` existed only have
  their duration. A stage that started and did not finish (the one running,
  or the one where the project failed) comes with its start alone, from
  ``metadata['stage_started_at']``.
- ``uploaded_by_detail``: who created the project, as a ``UserRef``.
- ``eta_seconds``: while a project is processing, how long until "Listo para
  revisar": the estimate for its duration (the same one Nuevo proyecto shows,
  apps.payments.services.estimate) minus what its finished stages took, plus
  the wait until the next attempt while it retries.
- ``rerender``: what ``POST projects/{id}/rerender/`` would render now (the
  ids of its clips and their seconds), by the same rule the view applies
  (``rerender_clips``): the web prices the rerender with it before asking.
- ``retry``: the retry the ingestion scheduled after a transient error
  (``metadata['pipeline_retry']``), while the project is still at the stage
  that failed: which attempt, out of how many, and when it starts.
"""
import math
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from django.db.models import QuerySet

from apps.payments.models import Transaction

from .project_activity import user_ref

CREATION_RESERVATION_KEY = 'reservation_id'
_CACHE_KEY = '_project_creation_reservations'
_ROOT_KEY = '_project_creation_reservations_root'
_MODEL_KEY = '_project_review_eta_model'

# No stage and no video lasts this long (115 days): a larger number in the
# metadata is not a duration, and it would overflow the dates and the ETA.
MAX_SECONDS = 10_000_000

_STATE = {
    Transaction.Status.RESERVED: 'reserved',
    Transaction.Status.COMPLETED: 'charged',
    Transaction.Status.FAILED: 'refunded',
}


def _metadata(project):
    """The project's metadata, or {} when it is not an object (it is written by many hands)."""
    metadata = project.metadata
    return metadata if isinstance(metadata, dict) else {}


def _seconds(value):
    """Whether a value of the metadata is a duration: a finite number from 0 to MAX_SECONDS."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, float) and not math.isfinite(value):
        return False
    return 0 <= value <= MAX_SECONDS


def creation_reservation_id(project):
    value = _metadata(project).get(CREATION_RESERVATION_KEY)
    if not isinstance(value, str):
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def creation_reservations(projects, context):
    """
    {transaction id: Transaction} of the creation reservations of ``projects``,
    read once per response and kept in the serializer ``context``: a page of
    projects costs one query, not one per project.
    """
    cache = context.setdefault(_CACHE_KEY, {})
    missing = {
        reservation_id for reservation_id in map(creation_reservation_id, projects)
        if reservation_id is not None and reservation_id not in cache
    }
    if missing:
        found = Transaction.objects.filter(pk__in=missing).only('id', 'status', 'amount')
        cache.update({transaction.pk: transaction for transaction in found})
        # Remember the ids that are gone too, so they are not asked for again.
        cache.update({reservation_id: None for reservation_id in missing if reservation_id not in cache})
    return cache


def response_cost(project, root_instance, context):
    """
    ``ProjectCost`` of one project of a response. ``root_instance`` is what the
    response serializes: its projects (a list or a queryset) are read together
    the first time, in one query, and after that each project only looks up
    its own reservation. A single project reads its own, and so does one
    nested in a response of something else (a list of clips or of dicts): only
    the projects of the root are read together.
    """
    from apps.videos.models import VideoProject

    if context.get(_ROOT_KEY) is not root_instance:
        context[_ROOT_KEY] = root_instance
        if isinstance(root_instance, (list, tuple, QuerySet)):
            creation_reservations(
                [item for item in root_instance if isinstance(item, VideoProject)], context,
            )
    reservation_id = creation_reservation_id(project)
    if reservation_id is None:
        return None
    reservations = context.setdefault(_CACHE_KEY, {})
    if reservation_id not in reservations:
        reservations = creation_reservations([project], context)
    return _cost(reservations.get(reservation_id))


def project_cost(project, reservations):
    """``ProjectCost`` of the contract, or None for a project without a creation reservation."""
    reservation_id = creation_reservation_id(project)
    return _cost(reservations.get(reservation_id) if reservation_id else None)


def _cost(transaction):
    if transaction is None:
        return None
    state = _STATE.get(transaction.status)
    if state is None:
        return None
    # ``amount`` is what was set aside for a reservation and for a refund
    # (rollback_reservation never rewrites it), and what was charged for a
    # charge: a partial one shows only that (the returned part is in the
    # project's activity).
    amount = transaction.amount
    return {
        'amount': format(Decimal(amount), 'f'),
        'state': state,
        'transaction_id': str(transaction.pk),
    }


def _parse(value):
    """An instant of the metadata, always with its offset: one written without it is UTC."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _iso(instant):
    try:
        return instant.isoformat() if instant else None
    except (OverflowError, ValueError):
        return None


def _started_at(finished_at, duration):
    if finished_at is None:
        return None
    try:
        return finished_at - timedelta(seconds=duration)
    except OverflowError:  # before the year 1
        return None


def stage_timings(project):
    """
    ``{stage: StageTiming}`` from the metadata: the stages that finished, with
    their duration, and the ones that started and did not finish, with their
    start and no duration. The stage a failed project stopped at also says
    when it stopped (``pipeline_error_at``).
    """
    from apps.videos.models import VideoProject

    metadata = _metadata(project)
    durations = metadata.get('stage_durations')
    durations = durations if isinstance(durations, dict) else {}
    finished = metadata.get('stage_finished_at')
    finished = finished if isinstance(finished, dict) else {}
    started = metadata.get('stage_started_at')
    started = started if isinstance(started, dict) else {}
    timings = {}
    for stage, duration in durations.items():
        if not _seconds(duration):
            continue
        finished_at = _parse(finished.get(stage))
        started_at = _started_at(finished_at, duration)
        if finished_at is None:
            # Finished before ``stage_finished_at`` existed: the start it wrote, if any.
            started_at = _parse(started.get(stage))
        timings[str(stage)] = {
            'started_at': _iso(started_at),
            'finished_at': _iso(finished_at),
            'duration_s': float(duration),
        }
    unfinished = {}
    for stage, value in started.items():
        started_at = _parse(value)
        if str(stage) not in timings and _iso(started_at) is not None:
            unfinished[str(stage)] = started_at
    # The failure stopped one stage: the last one that started. An older
    # unfinished start (left by another run) does not get its end.
    stopped_at = project.pipeline_error_at if project.status == VideoProject.Status.FAILED else None
    last = max(unfinished, key=unfinished.get) if unfinished else None
    for stage, started_at in unfinished.items():
        ended = stopped_at is not None and stage == last and started_at <= stopped_at
        timings[stage] = {
            'started_at': _iso(started_at),
            'finished_at': _iso(stopped_at) if ended else None,
            'duration_s': None,
        }
    return timings


def uploaded_by_detail(project):
    return user_ref(project.uploaded_by) if project.uploaded_by_id else None


PIPELINE_RETRY_KEY = 'pipeline_retry'
# More attempts than any configuration gives: a larger number is not a count.
MAX_ATTEMPTS = 1000


def retry_state(project):
    """
    ``{attempt, max_attempts, next_attempt_at}`` while the ingestion retries
    after a transient error, else None: not processing, never retried, the
    project already moved past the stage that failed (the retry worked), or
    what the metadata holds is not a retry.
    """
    from apps.videos.models import VideoProject

    if project.status not in (VideoProject.Status.UPLOADED, VideoProject.Status.INGESTING):
        return None
    state = _metadata(project).get(PIPELINE_RETRY_KEY)
    if not isinstance(state, dict) or state.get('stage') != project.pipeline_stage:
        return None
    attempt, max_attempts = state.get('attempt'), state.get('max_attempts')
    for count in (attempt, max_attempts):
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= MAX_ATTEMPTS:
            return None
    if attempt > max_attempts:
        return None
    return {
        'attempt': attempt,
        'max_attempts': max_attempts,
        'next_attempt_at': _iso(_parse(state.get('next_attempt_at'))),
    }


def _retry_wait_seconds(project, now=None):
    """Seconds until the next attempt of a project that retries; 0 once it is due."""
    state = retry_state(project)
    next_at = _parse(state['next_attempt_at']) if state else None
    if next_at is None:
        return 0
    try:
        wait = (next_at - (now or datetime.now(timezone.utc))).total_seconds()
    except (OverflowError, TypeError):
        return 0
    return wait if 0 < wait <= MAX_SECONDS else 0


def _review_model(context):
    """
    The ETA model (fixed seconds, seconds per second of video), read once per
    response and kept in the serializer ``context``: when the cache does not
    have it (or does not answer), a list of projects being processed costs
    one query, not one per project.
    """
    from apps.payments.services.estimate import review_eta_model

    if context is None:
        return review_eta_model()
    if _MODEL_KEY not in context:
        context[_MODEL_KEY] = review_eta_model()
    return context[_MODEL_KEY]


def eta_seconds(project, context=None):
    """
    Seconds until the review of a project still being processed, or None: not
    processing, a whole-video edit (its render comes after and is not in the
    estimate), past the selection, or no duration.
    """
    from apps.payments.services.estimate import REVIEW_STAGES, review_eta_seconds
    from apps.videos.models import VideoProject

    if project.status not in (VideoProject.Status.UPLOADED, VideoProject.Status.INGESTING):
        return None
    if project.project_type == VideoProject.Type.SINGLE_EDIT:
        return None
    metadata = _metadata(project)
    durations = metadata.get('stage_durations')
    durations = durations if isinstance(durations, dict) else {}
    if REVIEW_STAGES[-1] in durations:
        return None
    source = metadata.get('source_media')
    duration = metadata.get('priced_duration_s')
    if not _seconds(duration) or not duration:
        duration = source.get('duration_s') if isinstance(source, dict) else None
    if not _seconds(duration) or not duration:
        return None
    total = review_eta_seconds(duration, model=_review_model(context))
    if total is None:
        return None
    spent = sum(durations[stage] for stage in REVIEW_STAGES if _seconds(durations.get(stage)))
    # A retry waits before it runs: that wait is part of what is left.
    return max(0, int(round(total - spent))) + int(round(_retry_wait_seconds(project)))


def rerender_clips(project, clips):
    """
    Of ``clips`` (the project's), the ones a rerender renders, in their order:
    every clip of a whole video; in a clips project, the delivered and the
    failed ones and the drafts a render paid for and never delivered, never a
    suggestion of a review. The one rule of ProjectRerenderView and of the
    ``rerender`` field of the project: the web estimates what the view reserves.
    """
    from ..models import VideoClip
    from ..tasks.ingestion import _is_whole_video, _paid_clip_renders, _pays_for

    clips = list(clips)
    if _is_whole_video(project):
        return clips
    metadata = project.metadata or {}
    paid_renders = _paid_clip_renders(metadata)
    return [
        clip for clip in clips
        if clip.status != VideoClip.Status.DRAFT
        or any(_pays_for(metadata, paid, clip.pk) for paid in paid_renders)
    ]


def render_seconds(clips) -> float:
    """The seconds a paid render of ``clips`` prices (``_start_paid_render``)."""
    return round(sum(max(0.0, float(clip.end_time) - float(clip.start_time)) for clip in clips), 3)


def rerender_scope(project, clips) -> dict:
    """
    ``{clip_ids, seconds}`` of a rerender of the project asked for now (read
    without a lock: an estimate). ``clips``: the project's, as rows or as the
    serializer already wrote them (dicts), so the response reads them once.
    """
    from types import SimpleNamespace

    rows = [
        SimpleNamespace(
            pk=clip['id'], status=clip['status'], start_time=clip['start_time'], end_time=clip['end_time'],
            created_at=clip.get('created_at') or '',
        ) if isinstance(clip, dict) else clip
        for clip in clips
    ]
    rows.sort(key=lambda clip: (float(clip.start_time), str(clip.created_at)))
    if not isinstance(project.metadata, (dict, type(None))):
        # Metadata that is not an object pays for nothing: what was rendered or failed.
        from ..models import VideoClip
        picked = [clip for clip in rows if clip.status != VideoClip.Status.DRAFT]
    else:
        picked = rerender_clips(project, rows)
    return {'clip_ids': [str(clip.pk) for clip in picked], 'seconds': render_seconds(picked)}
