"""
Render tasks: one clip per task, the fan-out close, and the paper-edit render
of the approvals from before the review rendered clip by clip.
"""

import json
import os
import uuid
import logging
from celery import shared_task
from celery.exceptions import Reject
from django.conf import settings
from django.core.files import File
from apps.videos.models import AIUsageRecord, VideoProject, VideoClip
from apps.payments.models import Transaction
from apps.notifications.services import (
    notify_clip_render_finished, notify_project_failed, notify_render_finished, notify_render_stopped,
)
from moviepy import VideoFileClip, concatenate_videoclips
from apps.videos.services.selection_engine import GeminiFlashStrategy, SelectionEngine
from apps.videos.services.watermark import apply_watermark, project_needs_watermark
from apps.videos.services.ai.contracts import ProviderUsage
from apps.videos.services.ai.usage_recorder import (
    record_usages,
    usages_for_failure,
    usages_for_success,
)
from apps.videos.services.ai.errors import (
    AIEmptySelectionError,
    AIError,
    NonRetryableAIError,
    is_retryable_error,
    is_task_time_limit,
)
from apps.videos.services.ai.pipeline_state import (
    STAGE_ORDER,
    TERMINAL_STAGES,
    PipelineConflictError,
    PipelineStage,
    PipelineStateError,
    StageStatus,
    advance,
    advance_to,
    infer_completed_stage,
    last_completed_stage,
    mark_failed,
    record_error,
    reopen,
    set_stage_status,
)
from apps.videos.services.segments import InvalidSegmentsError, validate_approved_segments
from apps.videos.services.ai.capacity import CapacityUnavailable
from apps.videos.services.ai.project_lock import (
    ProjectLockedError,
    ProjectLockLostError,
    project_lock,
)
import math
import time
import random
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from django.utils import timezone
from django.db import DatabaseError, transaction
from django.db.models import F, Q, Value
from django.db.models.functions import Greatest
from django.core.cache import cache
from apps.videos.models import VideoProject, VideoClip, ScheduledPost
from backend.celery import app as celery_app

from apps.videos.tasks.shared import (
    PIPELINE_LOCK_MAX_RETRIES,
    PIPELINE_LOCK_RETRY_SECONDS,
    _is_retryable_pipeline_error,
    _is_transient_storage_connection_error,
    _merge_metadata,
    _publish_requeue,
    _retry_countdown,
)


logger = logging.getLogger(__name__)

def finalize_project_render(project_id):
    """
    Closes the render fan-out once every clip reached a final state: all rendered
    -> COMPLETED, any failed -> PARTIAL (never COMPLETED with failures). Safe to
    call after every clip: counting happens under the project row lock, so only
    the call that sees the last clip finish transitions the project.

    A whole-video project (``single_edit``) is paid by its creation reservation;
    an auto-rendered one by its auto-render reservation, and an approved review
    by its approval: all are settled here from where the project ended. Every
    call checks them, so they are settled even if the project left
    render_dispatched another way.

    The call that closes it tells the workspace (the bell and its email): the
    render of the project, how it ended (one that gave nothing and was
    returned whole says so, never that it finished); the render of one clip
    (its editor, a retry), only when it gave nothing and was returned; a
    render someone stopped (views_clips.ProjectRenderStopView), only when the
    clips that were already rendering left something.
    """
    from apps.videos.tasks.ingestion import (
        RENDER_SCOPE_CLIP, _restore_rerendered_clips, _settle_clip_render_reservations,
        _settle_whole_video_reservation,
    )

    refunds_since = timezone.now()
    # First: a delivered clip whose new render failed is the user's again.
    _restore_rerendered_clips(project_id)
    closed = {}
    stage = _close_render_fan_out(project_id, closed)
    _settle_whole_video_reservation(project_id)
    _settle_clip_render_reservations(project_id)
    if stage:
        outcome = closed.get('outcome') or {}
        if outcome.get('stopped'):
            # Someone stopped it (projects/{id}/render/stop/): never «terminó
            # el render» nor «no se pudo renderizar» for clips nobody rendered.
            notify_render_stopped(project_id, outcome)
        elif outcome.get('scope') == RENDER_SCOPE_CLIP:
            # The render of one clip is not the project's: the bell only says
            # when it gave nothing (notifications.notify_clip_render_finished).
            notify_clip_render_finished(project_id, outcome['reservation'])
        else:
            notify_render_finished(project_id, since=refunds_since, outcome=outcome)
    return stage


def _close_render_fan_out(project_id, closed=None):
    """
    Ends the project when no clip of the render is left to render, under the
    project row lock, and returns the stage it ended at (None: nothing
    closed). ``closed['outcome']`` gets how the render that closed ended
    (``_render_outcome``), the entry it also saves in RENDER_OUTCOMES_KEY.
    """
    from apps.videos.tasks.ingestion import (
        APPROVED_RENDER, CLIP_RENDER, _clip_render_reserved, _metadata_with_render_finished,
        _metadata_with_render_outcome, _render_outcome, _renders_per_clip,
    )

    with transaction.atomic():
        project = VideoProject.objects.select_for_update().get(pk=project_id)
        if project.pipeline_stage != PipelineStage.RENDER_DISPATCHED:
            return None

        metadata = project.metadata or {}
        clips = VideoClip.objects.filter(project_id=project_id)
        clip_render_ids = list(metadata.get(CLIP_RENDER.clip_ids_key) or [])
        if _renders_per_clip(metadata):
            # An approved review is what the user asked for: a clip failed by
            # an earlier auto-render is not part of it. A clip rendered again
            # later (CLIP_RENDER) is.
            clips = clips.filter(pk__in=[*metadata[APPROVED_RENDER.clip_ids_key], *clip_render_ids])
        statuses = set(clips.values_list('status', flat=True))
        waiting = statuses
        if _clip_render_reserved(metadata):
            # A render asked for after the project ended waits only for its
            # own clips: a draft an earlier, settled render left is not queued.
            waiting = set(
                VideoClip.objects.filter(project_id=project_id, pk__in=clip_render_ids)
                .values_list('status', flat=True)
            )
        if waiting & {VideoClip.Status.DRAFT, VideoClip.Status.RENDERING}:
            return None

        # A clip of the project left out of the render that just closed (a
        # draft a settled render never delivered) makes it partial too: it
        # can still be rendered from its editor or a rerender.
        if statuses & {VideoClip.Status.FAILED, VideoClip.Status.DRAFT, VideoClip.Status.RENDERING}:
            stage, status = PipelineStage.PARTIAL, VideoProject.Status.PARTIAL
        else:
            stage, status = PipelineStage.COMPLETED, VideoProject.Status.COMPLETED

        try:
            advance(project_id, PipelineStage.RENDER_DISPATCHED, stage)
        except PipelineConflictError:
            return None
        # When the render ended and how long it took, for the «Renderizar» step
        # of the web app: in the write that closes it, under the same row lock.
        changes = {'status': status}
        finished = _metadata_with_render_finished(metadata)
        # How it ended, for the activity of the project: one entry per render.
        outcome = _render_outcome(project, metadata)
        if outcome is not None:
            finished = _metadata_with_render_outcome(finished, outcome)
            if closed is not None:
                closed['outcome'] = outcome
        if finished is not metadata:
            changes['metadata'] = finished
        VideoProject.objects.filter(pk=project_id).update(**changes)

    logger.info(
        "pipeline.render_finalized project_id=%s stage=%s", project_id, stage,
        extra={'project_id': str(project_id), 'stage': str(stage)},
    )
    return stage


class ClipRenderTask(celery_app.Task):
    """
    Marks the clip (and possibly the project) as failed when a render task
    fails for good. Celery calls it only after the last attempt (a retry
    calls ``on_retry``), within the request of the failed delivery, so it
    reads that delivery's claim (``_held_claim``). It never touches a clip
    another delivery owns:

    - With a claim, the clip is marked FAILED while this delivery still owns
      it. If not, it is left alone (a redelivered copy took it over, or handed
      it back for its own retry), except when this delivery's own hand back
      raised (``_RELEASE_RAISED_REQUEST_ATTR``): the update may have committed
      before the driver failed, so a DRAFT clip with no owner is failed.
    - Without one (it failed before claiming, or after handing the claim back
      for a retry that could not be queued), the clip is marked FAILED only if
      it is DRAFT with no owner: nobody is rendering it, and otherwise the
      project would stay open forever. That is for good: a later message for
      it is skipped (``_claim_clip_for_render`` never claims a FAILED clip).
    - A delivery with an unused takeover right (``TakeoverRight``: it was
      redelivered and failed before claiming) also fails the clip if it is
      still RENDERING under the owner it found when the message came back, in
      the same write that clears that token: that owner's worker may be dead
      and would never finish it. The trade-off: after a broker blip, that
      owner's render is discarded even if it was alive (it can no longer
      save). A clip claimed by anyone since then is left alone.

    A clip already delivered is never marked failed. The fan-out close always
    runs: it is harmless while a clip is still DRAFT or RENDERING.
    """

    def on_failure(self, exc, task_id, args, kwargs, einfo):
        clip_id = args[0] if args else kwargs.get('clip_id')
        token = _held_claim(self.request)
        try:
            clip = VideoClip.objects.get(pk=clip_id)
            if token is None:
                claimed = getattr(self.request, _CLAIMED_REQUEST_ATTR, False)
                takeover = None if claimed else _resolve_takeover(self.request, clip)
                _fail_unclaimed_clip(clip_id, takeover=takeover)
            elif not _fail_owned_clip(clip_id, token) and not (
                getattr(self.request, _RELEASE_RAISED_REQUEST_ATTR, False) and _fail_unclaimed_clip(clip_id)
            ):
                # Taken over by a redelivered copy that is rendering it: its
                # outcome decides. This start ended, so it is not a lost worker.
                logger.warning("render.claim_lost clip_id=%s", clip_id)
                _end_unfinished_start(clip_id)
            finalize_project_render(clip.project_id)
        except (DatabaseError, VideoClip.DoesNotExist) as record_exc:
            logger.error(
                "render.failure_not_recorded clip_id=%s error=%s", clip_id, type(record_exc).__name__
            )


@dataclass(frozen=True)
class ClipClaim:
    """A delivery's hold on a RENDERING clip: its owner token and the unfinished starts, this one included."""
    token: uuid.UUID
    starts: int


# Attributes of the task request (ClipRenderTask.on_failure runs within the
# same request): the token of the claim this delivery owns, whether it ever
# claimed the clip, its takeover right once resolved, and whether its own
# hand back raised (the update may have committed anyway).
_CLAIM_REQUEST_ATTR = 'render_claim_token'
_CLAIMED_REQUEST_ATTR = 'render_claimed'
_TAKEOVER_REQUEST_ATTR = 'render_takeover_right'
_RELEASE_RAISED_REQUEST_ATTR = 'render_release_raised'
# Custom message header that carries the takeover right of a redelivered
# delivery into its retry: a retry is a new message, never "redelivered". Its
# value pins the owner the right is for (``TakeoverRight.header_value``), or
# asks the retry to pin it (``TAKEOVER_OBSERVE``: the delivery could not read
# the clip). A header, not a kwarg: a worker running the previous code ignores
# unknown headers, while an unknown kwarg would fail the task (TypeError)
# during a rolling deploy.
RENDER_TAKEOVER_HEADER = 'render_takeover'
TAKEOVER_OBSERVE = 'observe'
TAKEOVER_UNOWNED = 'unowned'


@dataclass(frozen=True)
class TakeoverRight:
    """
    The right of a redelivered message to take the clip over from the owner it
    found RENDERING when it came back: ``token`` (None: a clip claimed by a
    worker on the previous code, with no token). Only that owner: a clip
    claimed by anyone since (its retry, after handing it back) is not its to
    take.
    """
    token: uuid.UUID | None

    def header_value(self):
        return str(self.token) if self.token else TAKEOVER_UNOWNED

    @classmethod
    def from_header(cls, value):
        if value == TAKEOVER_UNOWNED:
            return cls(None)
        try:
            return cls(uuid.UUID(str(value)))
        except (TypeError, ValueError):
            return None


def _held_claim(request):
    """The token of the clip claim this delivery holds, or None."""
    return getattr(request, _CLAIM_REQUEST_ATTR, None)


def _hold_claim(request, token):
    setattr(request, _CLAIM_REQUEST_ATTR, token)
    if token is not None:
        setattr(request, _CLAIMED_REQUEST_ATTR, True)


def _is_redelivered(request):
    """The broker delivered this message before and never got its ack (acks_late)."""
    return bool((request.delivery_info or {}).get('redelivered'))


def _resolve_takeover(request, clip):
    """
    The ``TakeoverRight`` of this delivery, or None, resolved once and kept on
    the request. A redelivered message (or a retry asked to observe) pins the
    owner the clip has at its first read, if it is RENDERING: its worker may
    be dead. A retry that carries a pin keeps it. Redelivery wins over the
    header: a retry whose own worker died finds its own claim to take over.
    """
    if hasattr(request, _TAKEOVER_REQUEST_ATTR):
        return getattr(request, _TAKEOVER_REQUEST_ATTR)
    value = (request.headers or {}).get(RENDER_TAKEOVER_HEADER)
    if _is_redelivered(request) or value == TAKEOVER_OBSERVE:
        rendering = clip.status == VideoClip.Status.RENDERING
        right = TakeoverRight(clip.render_claim_token) if rendering else None
    else:
        right = TakeoverRight.from_header(value) if value else None
    setattr(request, _TAKEOVER_REQUEST_ATTR, right)
    return right


def _retry_takeover_header(request):
    """
    The headers of this delivery's retry: its unused takeover right, pinned to
    the same owner. None once it claimed the clip (the clip is DRAFT when it
    hands it back). If it never read the clip, the retry pins the owner itself.
    """
    if getattr(request, _CLAIMED_REQUEST_ATTR, False):
        return {}
    if hasattr(request, _TAKEOVER_REQUEST_ATTR):
        right = getattr(request, _TAKEOVER_REQUEST_ATTR)
        return {RENDER_TAKEOVER_HEADER: right.header_value()} if right else {}
    value = (request.headers or {}).get(RENDER_TAKEOVER_HEADER)
    if _is_redelivered(request) or value == TAKEOVER_OBSERVE:
        return {RENDER_TAKEOVER_HEADER: TAKEOVER_OBSERVE}
    right = TakeoverRight.from_header(value) if value else None
    return {RENDER_TAKEOVER_HEADER: right.header_value()} if right else {}


def _taken_over(takeover):
    """
    The RENDERING clip a delivery may take over, as a Q (None: none). ``True``
    takes any (tests, tools); a ``TakeoverRight`` only the owner it pins.
    """
    if takeover is True:
        return Q(status=VideoClip.Status.RENDERING)
    if takeover:
        return Q(status=VideoClip.Status.RENDERING, render_claim_token=takeover.token)
    return None


def _max_clip_starts():
    """RENDER_CLIP_MAX_STARTS, never below 2: with 1, one broker blip would fail a healthy clip."""
    return max(2, int(getattr(settings, 'RENDER_CLIP_MAX_STARTS', 3)))


def _claim_clip_for_render(clip_id, takeover=None):
    """
    Compare-and-set DRAFT -> RENDERING under the row lock. Only one delivery
    wins; a duplicate finds the clip RENDERING (or COMPLETED) and must skip. A
    redelivered message (``takeover``: its ``TakeoverRight``) may also take
    over the clip from the owner it found RENDERING when it came back: that
    worker may have died (acks_late) and nothing else would finish it.

    A FAILED clip is never claimed: it failed for good and its share of the
    reservation was settled with it, so a duplicate or late message would only
    render (and charge) it again. No path queues one on purpose: the dispatch,
    the resume and recover_stuck_renders queue DRAFT clips (and RENDERING ones
    with a takeover right). A user retry or re-render of a failed clip (the
    proposed ``clips/:id/retry/``) must reserve its render and put the clip
    back to DRAFT before queueing it.

    The winner writes a new owner token (``render_claim_token``): a takeover
    replaces the previous owner's, so that copy can no longer write to the
    clip. It also counts a start (``render_unfinished_starts``). Returns the
    ``ClipClaim``, or None when the clip was not claimable.
    """
    claimable = Q(status=VideoClip.Status.DRAFT)
    taken_over = _taken_over(takeover)
    if taken_over is not None:
        claimable |= taken_over
    token = uuid.uuid4()
    with transaction.atomic():
        before = (
            VideoClip.objects.select_for_update()
            .filter(claimable, pk=clip_id)
            .values_list('render_unfinished_starts', flat=True)
            .first()
        )
        if before is None:
            return None
        VideoClip.objects.filter(pk=clip_id).update(
            status=VideoClip.Status.RENDERING,
            render_claim_token=token,
            render_unfinished_starts=before + 1,
        )
    return ClipClaim(token=token, starts=before + 1)


def _record_clip_start(project_id):
    """
    When a clip render of the project last started (``metadata
    ['render_clip_started_at']``): recover_stuck_renders leaves alone a
    project whose renders started within RENDER_STUCK_AFTER_SECONDS, longer
    than any render can live (RENDER_CLIP_TIME_LIMIT). So no render runs
    without it: a database error is logged and raised, and the task hands the
    claim back for a retry like any transient error. Unrecorded, the render
    could be taken over by the recovery while it is alive.
    """
    try:
        _merge_metadata(project_id, {'render_clip_started_at': timezone.now().isoformat()})
    except DatabaseError as exc:
        logger.error("render.start_not_recorded project_id=%s error=%s", project_id, type(exc).__name__)
        raise


def _release_clip_claim(clip_id, token):
    """
    RENDERING -> DRAFT, so the retry of this task can claim the clip again,
    only while this delivery still owns it (``token``). The start ended, so it
    stops counting. Returns False when a redelivered copy took the clip over
    meanwhile: that claim is live, and resetting it would render the clip again.
    """
    return VideoClip.objects.filter(
        pk=clip_id, status=VideoClip.Status.RENDERING, render_claim_token=token,
    ).update(
        status=VideoClip.Status.DRAFT,
        render_claim_token=None,
        render_unfinished_starts=Greatest(F('render_unfinished_starts') - 1, Value(0)),
    ) == 1


def _fail_owned_clip(clip_id, token):
    """
    RENDERING -> FAILED only while this delivery owns the clip (``token``). An
    owned clip is always RENDERING, so a COMPLETED or PUBLISHED clip is never
    touched. Final state: the token and the start count are cleared. Returns
    False when the clip is no longer this delivery's.
    """
    return VideoClip.objects.filter(
        pk=clip_id, status=VideoClip.Status.RENDERING, render_claim_token=token,
    ).update(
        status=VideoClip.Status.FAILED, render_claim_token=None, render_unfinished_starts=0,
    ) == 1


def _fail_unclaimed_clip(clip_id, takeover=None):
    """
    Fails a clip that no delivery owns: DRAFT, with no token. A delivery with
    a ``TakeoverRight`` also takes over the clip if it is still RENDERING under
    the owner that right pins (its worker may have died) and fails it in the
    same write: the token is cleared, so that owner can no longer save it.
    Returns whether it failed the clip.
    """
    stale = Q(status=VideoClip.Status.DRAFT, render_claim_token__isnull=True)
    taken_over = _taken_over(takeover)
    if taken_over is not None:
        stale |= taken_over
    return VideoClip.objects.filter(stale, pk=clip_id).update(
        status=VideoClip.Status.FAILED, render_claim_token=None, render_unfinished_starts=0,
    ) == 1


def _end_unfinished_start(clip_id):
    """
    This delivery's start ended without a write to the clip (it lost the clip
    to a redelivered copy): it is not a lost worker, so it stops counting.
    """
    try:
        VideoClip.objects.filter(pk=clip_id, render_unfinished_starts__gt=0).update(
            render_unfinished_starts=F('render_unfinished_starts') - 1,
        )
    except DatabaseError as exc:
        # Left counted as a lost start: conservative, never blocks the outcome.
        logger.error("render.start_not_closed clip_id=%s error=%s", clip_id, type(exc).__name__)


# Transient errors (R2 throttling, a dropped connection, a database blip) retry
# with the pipeline's backoff; anything else fails the clip at once.
RENDER_CLIP_MAX_RETRIES = 2


def _is_retryable_render_error(exc):
    """
    The pipeline's transient errors (``_is_retryable_pipeline_error``) minus
    its generic OSError rule: MoviePy and FFmpeg report an unreadable source or
    a failed encode as a plain OSError, and rendering again cannot fix it.
    Connection and timeout errors (OSError subclasses) still retry, and so do
    botocore's transport errors with R2 (ReadTimeoutError, SSLError... also
    subclass OSError) and a throttled or failed upload (S3UploadFailedError).
    The task's soft time limit never retries: the render hung or ran too long.
    """
    if is_task_time_limit(exc):
        return False
    if _is_transient_storage_connection_error(exc):
        return True
    if isinstance(exc, OSError) and not isinstance(exc, (ConnectionError, TimeoutError)):
        return False
    return _is_retryable_pipeline_error(exc)


# acks_late + reject_on_worker_lost: a worker killed mid-render (OOM in MoviePy)
# gets the message redelivered instead of losing the clip. Safe because:
# - the clip is claimed with a CAS and a COMPLETED clip is a no-op;
# - a message can come back while its worker is still rendering (a broker
#   connection blip): the redelivered copy takes the clip over with a new owner
#   token, and every later write of a delivery (hand back, FAILED, COMPLETED)
#   only applies while it still owns the clip, so the copy that lost it writes
#   nothing and deletes what it uploaded;
# - starts whose delivery never ended are capped (RENDER_CLIP_MAX_STARTS), so a
#   clip that always kills its worker fails instead of coming back forever.
# The soft time limit (RENDER_CLIP_SOFT_TIME_LIMIT) fails the clip for good
# (on_failure, its claim cleared): a hung render never keeps its claim. The
# hard limit only kills a worker that ignored it; Celery acks that message and
# recover_stuck_renders takes the clip over. Both stay below
# RENDER_STUCK_AFTER_SECONDS, so the recovery never takes over a live render.
@celery_app.task(name='apps.videos.tasks.render_clip_task',
    bind=True,
    base=ClipRenderTask,
    acks_late=True,
    reject_on_worker_lost=True,
    max_retries=RENDER_CLIP_MAX_RETRIES,
    soft_time_limit=getattr(settings, 'RENDER_CLIP_SOFT_TIME_LIMIT', 2 * 3600),
    time_limit=getattr(settings, 'RENDER_CLIP_TIME_LIMIT', 2 * 3600 + 300),
)
def render_clip_task(self, clip_id):
    """
    Task wrapper for the RenderEngine.render_clip method.
    Renders one clip on the dedicated `render` queue. Errors propagate (the task
    is reported as FAILURE, never as a SUCCESS string); on_failure records them.
    Idempotent: re-running a rendered clip is a no-op, and duplicate deliveries
    of the same clip render only once.

    A transient error retries with backoff: the claim is handed back (DRAFT)
    first, so the retry claims the clip like any delivery and a duplicate never
    renders it twice. A DRAFT clip keeps the project open: finalize_project_render
    waits for it. Only the last attempt reaches on_failure (clip FAILED). If a
    redelivered copy took the clip over meanwhile, this delivery leaves it to
    that copy: no hand back, no retry, no FAILED.
    """
    logger.info(f"🎬 [RENDER TASK START] Rendering Clip {clip_id}")
    from apps.videos.services.render_engine import RenderEngine
    from apps.videos.services.storage_service import CloudflareR2Manager

    try:
        clip = VideoClip.objects.get(pk=clip_id)
        if clip.status == VideoClip.Status.COMPLETED and clip.s3_object_key:
            logger.info(f"⏭️ [RENDER TASK] Clip {clip_id} already rendered, skipping")
            finalize_project_render(clip.project_id)
            return f"Clip {clip_id} already rendered"

        # The owner this delivery may replace, pinned when the message came back.
        takeover = _resolve_takeover(self.request, clip)
        from apps.videos.tasks.ingestion import _whole_video_render_allowed

        if not _whole_video_render_allowed(clip.project_id, clip_id=clip_id):
            # A paid project (whole video, auto-render) that failed and was
            # refunded while this message waited in the queue, or a clip its
            # reservation does not pay for: nothing is rendered for free.
            _fail_unclaimed_clip(clip_id, takeover=takeover)
            finalize_project_render(clip.project_id)
            logger.warning("render.skipped_unpaid clip_id=%s project_id=%s", clip_id, clip.project_id)
            return f"Clip {clip_id} not rendered: the project is not payable"

        claim = _claim_clip_for_render(clip_id, takeover=takeover)
        if not claim:
            logger.info(f"⏭️ [RENDER TASK] Clip {clip_id} is being rendered by another delivery, skipping")
            return f"Clip {clip_id} already claimed"
        # From here on, on_failure fails the clip only with this claim.
        _hold_claim(self.request, claim.token)
        # Checked again after every claim, retries included: the project may
        # have failed and been refunded between the check and the claim.
        if not _whole_video_render_allowed(clip.project_id, clip_id=clip_id):
            if not _fail_owned_clip(clip_id, claim.token):
                _end_unfinished_start(clip_id)  # taken over meanwhile: left to that copy
            _hold_claim(self.request, None)
            finalize_project_render(clip.project_id)
            logger.warning("render.skipped_unpaid clip_id=%s project_id=%s", clip_id, clip.project_id)
            return f"Clip {clip_id} not rendered: the project is not payable"

        lost_starts = claim.starts - 1
        if lost_starts:
            logger.warning("render.restarted clip_id=%s lost_starts=%d", clip_id, lost_starts)
        if claim.starts > _max_clip_starts():
            # A clip that keeps killing its worker (an OOM): on_failure fails it.
            logger.error("render.worker_lost clip_id=%s lost_starts=%d", clip_id, lost_starts)
            raise NonRetryableAIError(
                "The clip render lost its worker too many times.",
                provider="render", metadata={'code': 'render_worker_lost'},
            )
        _record_clip_start(clip.project_id)

        previous_key, previous_thumbnail = clip.s3_object_key, clip.thumbnail_object_key
        saved = RenderEngine.render_clip(clip_id, claim_token=claim.token)
        # Saved (the clip is COMPLETED) or taken over by a redelivered copy:
        # either way this delivery no longer holds a claim.
        _hold_claim(self.request, None)
        if not saved:
            # The engine wrote nothing and deleted its upload: the copy that
            # owns the clip delivers it (and closes the fan-out).
            _end_unfinished_start(clip_id)
            finalize_project_render(clip.project_id)
            return f"Clip {clip_id} not saved: another delivery took it over"

        new_key, new_thumbnail = VideoClip.objects.values_list(
            's3_object_key', 'thumbnail_object_key',
        ).get(pk=clip_id)
        if previous_thumbnail and previous_thumbnail != new_thumbnail:
            # The thumbnail of the file this render replaced.
            from apps.videos.services.clip_media import delete_thumbnail

            delete_thumbnail(clip_id, previous_thumbnail)
        if previous_key and previous_key != new_key:
            # Re-render after a failure: do not leave the old upload orphaned in R2.
            try:
                CloudflareR2Manager.delete_object(previous_key)
            except Exception as delete_exc:
                logger.error(
                    "⚠️ [RENDER TASK] Could not delete orphan R2 object for clip %s error=%s",
                    clip_id, type(delete_exc).__name__,
                )

        finalize_project_render(clip.project_id)
        return f"Clip {clip_id} rendered successfully"
    except Exception as exc:
        if not _is_retryable_render_error(exc) or self.request.retries >= self.max_retries:
            raise  # last attempt: on_failure fails the clip if it is ours or DRAFT with no owner
        token = _held_claim(self.request)
        released = False
        if token is not None:
            try:
                released = _release_clip_claim(clip_id, token)
            except DatabaseError as release_exc:
                # The retry could not claim a clip left in RENDERING: fail it
                # now. The update may have committed before the driver failed:
                # on_failure then fails the DRAFT clip it left.
                setattr(self.request, _RELEASE_RAISED_REQUEST_ATTR, True)
                logger.error(
                    "render.release_failed clip_id=%s error=%s", clip_id, type(release_exc).__name__,
                )
                raise exc
            _hold_claim(self.request, None)
            if not released:
                # A redelivered copy took the clip over and is rendering it:
                # its outcome decides, and a retry would only find it claimed.
                logger.warning("render.claim_lost clip_id=%s", clip_id)
                _end_unfinished_start(clip_id)
                finalize_project_render(clip.project_id)
                return f"Clip {clip_id} left to the delivery that took it over"
        logger.warning(
            "render.retrying clip_id=%s attempt=%d error=%s",
            clip_id, self.request.retries + 1, type(exc).__name__,
        )
        # A delivery that failed before using its takeover right passes it on,
        # pinned to the same owner: otherwise its retry would find the clip
        # RENDERING under a dead owner's token and skip it for good. One that
        # claimed does not.
        headers = _retry_takeover_header(self.request)
        try:
            raise self.retry(
                exc=exc, countdown=_retry_countdown(self.request.retries), headers=headers,
            )
        except Reject:
            # The retry could not be queued (broker down): Celery would drop the
            # message without on_failure, leaving the clip DRAFT and the project
            # open forever. The original error runs on_failure instead: this
            # delivery holds no claim now, so it fails the clip if it is still
            # DRAFT with no owner (or, with an unused takeover right, still
            # RENDERING under the owner it pins), and closes the fan-out.
            logger.error(
                "render.retry_not_queued clip_id=%s error=%s", clip_id, type(exc).__name__,
            )
            raise exc


def _resolve_approved_segments(project):
    """
    Segments to render: the ``approved_segments`` column, falling back to
    ``metadata['approved_segments']`` for projects approved before the column
    became the single source. Missing or malformed segments are deterministic
    failures, so they raise a non-retryable error with a static message.
    """
    raw = project.approved_segments
    if not raw:
        raw = (project.metadata or {}).get('approved_segments')
    if not raw:
        raise NonRetryableAIError(
            "No segments approved for rendering.",
            provider="render", metadata={'code': 'no_approved_segments'},
        )
    try:
        return validate_approved_segments(raw)
    except InvalidSegmentsError as exc:
        raise NonRetryableAIError(
            f"Approved segments are invalid: {exc}",
            provider="render", metadata={'code': 'invalid_approved_segments'},
        ) from None


def _settle_render_reservation(project_id, charge):
    """
    Settles the tokens reserved when the paper edit was approved (``metadata
    ['render_reservation_id']``): charged when the render is delivered,
    returned when it fails for good. Idempotent and never raises: a missing or
    already settled reservation is skipped, and a payment error is only logged
    so it never masks the render's own outcome. Returns True only when this
    call charged (or returned) the reservation.
    """
    from django.core.exceptions import ValidationError
    from django.db import DatabaseError

    from apps.payments.services.wallet_service import (
        PaymentError, commit_reservation, rollback_reservation,
    )
    from apps.videos.tasks.ingestion import _renders_per_clip

    reservation_id = None
    try:
        metadata = VideoProject.objects.filter(pk=project_id).values_list('metadata', flat=True).first() or {}
        if _renders_per_clip(metadata):
            # Settled by what its clips deliver (finalize_project_render).
            logger.info("render.settle_skipped project_id=%s reason=per_clip", project_id)
            return False
        reservation_id = metadata.get('render_reservation_id')
        if not reservation_id or not Transaction.objects.filter(
            pk=reservation_id, status=Transaction.Status.RESERVED
        ).exists():
            logger.info("render.settle_skipped project_id=%s reason=not_reserved", project_id)
            return False
        if charge:
            commit_reservation(reservation_id)
            logger.info("render.charged project_id=%s", project_id)
        else:
            rollback_reservation(reservation_id)
            logger.info("render.refunded project_id=%s", project_id)
        return True
    except PaymentError as exc:
        # Lost the race to another settle (the status is re-checked under a lock).
        if reservation_id and Transaction.objects.filter(pk=reservation_id).exclude(
            status=Transaction.Status.RESERVED
        ).exists():
            logger.info("render.settle_skipped project_id=%s reason=already_settled", project_id)
        else:
            logger.error(
                "render.settle_failed project_id=%s charge=%s error=%s",
                project_id, charge, type(exc).__name__,
            )
    except (DatabaseError, ValidationError) as exc:
        logger.error(
            "render.settle_failed project_id=%s charge=%s error=%s",
            project_id, charge, type(exc).__name__,
        )
    return False


# Starts of the paper-edit render that never finished (their worker died) and
# that may still be followed by another one. A render that always kills its
# worker (an OOM on a long 4K edit) would otherwise come back forever with its
# tokens reserved: past this many, the project fails and the render
# reservation is returned. Only starts count, never a redelivery that did not
# reach the render (a broker blip, a warm shutdown, a busy lock).
RENDER_SEGMENTS_MAX_REDELIVERIES = 2
# Custom message header with the lock-busy re-queues so far. A header, not a
# kwarg: a worker running the previous code ignores unknown headers, while an
# unknown kwarg would fail the task (TypeError) during a rolling deploy.
RENDER_LOCK_RETRIES_HEADER = 'render_lock_retries'


def _render_lock_retries(request):
    """Lock-busy re-queues so far, from the message header (0 when absent)."""
    try:
        return max(0, int((request.headers or {}).get(RENDER_LOCK_RETRIES_HEADER) or 0))
    except (TypeError, ValueError):
        return 0


def _bump_unfinished_starts(project_id, delta):
    """
    Adds ``delta`` to ``metadata['render_unfinished_starts']`` under the row
    lock and returns the value it had before: +1 when a render starts, -1 when
    that start ends (delivered or with a handled error). What is left are the
    starts whose worker died. A start also records when it happened
    (``metadata['render_started_at']``): recover_stuck_renders leaves alone a
    project that started within RENDER_STUCK_AFTER_SECONDS.
    """
    with transaction.atomic():
        project = VideoProject.objects.select_for_update().get(pk=project_id)
        metadata = dict(project.metadata or {})
        before = int(metadata.get('render_unfinished_starts') or 0)
        metadata['render_unfinished_starts'] = max(0, before + delta)
        if delta > 0:
            metadata['render_started_at'] = timezone.now().isoformat()
        VideoProject.objects.filter(pk=project_id).update(metadata=metadata)
    return before


def _close_start(project_id, attempt):
    """This delivery's start ended (delivered or a handled error): it is not a lost worker."""
    if not attempt.get('started'):
        return
    attempt['started'] = False
    try:
        _bump_unfinished_starts(project_id, -1)
    except DatabaseError as exc:
        # Left counted as a lost start: conservative, never blocks the outcome.
        logger.error("render.start_not_closed project_id=%s error=%s", project_id, type(exc).__name__)


def _render_delivered(project_id):
    """The paper edit was delivered: COMPLETED with its export saved."""
    return VideoProject.objects.filter(
        pk=project_id, status=VideoProject.Status.COMPLETED, final_export_r2_key__gt='',
    ).exists()


def _render_reservation_open(project):
    """The render reservation is still RESERVED, or there is none to protect."""
    from django.core.exceptions import ValidationError

    reservation_id = (project.metadata or {}).get('render_reservation_id')
    if not reservation_id:
        return True
    try:
        return Transaction.objects.filter(
            pk=reservation_id, status=Transaction.Status.RESERVED,
        ).exists()
    except ValidationError:
        # Not a transaction id: no reservation of ours can be at stake.
        return True


def _fail_render(project_id, code):
    """
    Final failure of the paper edit: FAILED (never over a delivered render),
    the error code and the render reservation returned. Race-free even without
    the lock, because a delivery is only saved over a RENDERING project: once
    FAILED, no other copy can deliver it, and one that delivered first keeps
    its charge. Never a project approved clip by clip: its clips decide.
    """
    from apps.videos.tasks.ingestion import _renders_per_clip

    if _renders_per_clip(VideoProject.objects.filter(pk=project_id).values_list('metadata', flat=True).first()):
        logger.warning("render.fail_skipped project_id=%s reason=per_clip", project_id)
        return
    # Counted without the already failed: only the call that fails it notifies.
    failed_now = VideoProject.objects.filter(pk=project_id).exclude(
        status__in=[VideoProject.Status.COMPLETED, VideoProject.Status.FAILED],
    ).update(status=VideoProject.Status.FAILED)
    if _render_delivered(project_id):
        return
    record_error(project_id, code)
    refunds_since = timezone.now()
    _settle_render_reservation(project_id, charge=False)
    if failed_now:
        notify_project_failed(project_id, since=refunds_since, rendering=True)


def _discard_upload(project_id, key):
    """Deletes an export that will not be saved, so it is not left orphaned in R2."""
    from apps.videos.services.storage_service import CloudflareR2Manager

    try:
        CloudflareR2Manager.delete_object(key)
    except Exception as exc:
        logger.warning(
            "render.orphan_not_deleted project_id=%s error=%s", project_id, type(exc).__name__,
        )


def _render_final_edit(project_id, lock, attempt):
    """
    The paper-edit render, run while holding the project lock. Raises on
    error; render_video_segments handles it under the same lock.
    ``attempt['started']`` tells the handler that this delivery counted a start.
    """
    from apps.videos.services.storage_service import CloudflareR2Manager
    from apps.videos.services.render_engine import RenderEngine
    from apps.videos.tasks.ingestion import _renders_per_clip
    from moviepy import VideoFileClip, concatenate_videoclips
    import tempfile

    if _render_delivered(project_id):
        # Redelivered after the export was saved: never render or charge again.
        # A worker lost between saving and charging is charged here, once.
        logger.info("render.already_delivered project_id=%s", project_id)
        _settle_render_reservation(project_id, charge=True)
        return f"Render already delivered for {project_id}"

    project = VideoProject.objects.get(pk=project_id)
    if _renders_per_clip(project.metadata):
        # Approved clip by clip: its clips render with render_clip_task and
        # its reservation is settled by what they deliver. One export of every
        # segment would render (and charge) the approval twice.
        logger.warning("render.skipped project_id=%s reason=per_clip", project_id)
        return f"Skipped {project_id}: approved clip by clip"
    if project.status != VideoProject.Status.RENDERING:
        # A copy of a render that already failed for good: rendering it now
        # would deliver it for free.
        logger.warning("render.skipped project_id=%s reason=not_rendering", project_id)
        return f"Skipped {project_id}: not rendering"
    if not _render_reservation_open(project):
        logger.warning("render.skipped project_id=%s reason=reservation_settled", project_id)
        return f"Skipped {project_id}: reservation settled"

    lost_starts = _bump_unfinished_starts(project_id, +1)
    attempt['started'] = True
    if lost_starts:
        logger.warning(
            "render.restarted project_id=%s lost_starts=%d", project_id, lost_starts,
        )
    if lost_starts > RENDER_SEGMENTS_MAX_REDELIVERIES:
        raise NonRetryableAIError(
            "The render lost its worker too many times.",
            provider="render", metadata={'code': 'render_worker_lost'},
        )

    output_path = None
    final_s3_key = None
    persisted = 0
    try:
        approved_segments = _resolve_approved_segments(project)

        # 1. DOWNLOAD ORIGINAL FROM R2 (Temporary)
        r2_key = project.original_r2_key
        if not r2_key: raise Exception("No original_r2_key found.")

        # The source copy lives in a TemporaryDirectory so it is removed on every
        # exit path, not only on success (Bug 4).
        with tempfile.TemporaryDirectory() as work_dir:
            local_high_res_path = os.path.join(work_dir, 'source.mp4')
            CloudflareR2Manager.get_client().download_file(
                settings.CLOUDFLARE_R2_BUCKET_NAME,
                r2_key,
                local_high_res_path
            )

            # 2. NON-LINEAR EDITING (Cuts)
            with VideoFileClip(local_high_res_path) as original_clip:
                subclips = []
                for seg in approved_segments:
                    start = float(seg['start'])
                    end = float(seg['end'])
                    # MoviePy 2.0+ subclipped method
                    subclips.append(original_clip.subclipped(start, end))

                # Concatenate all approved parts
                edited_clip = concatenate_videoclips(subclips)
            
                # 3. APPLY LAYOUT & SUBTITLES (Reuse RenderEngine Logic)
                target_w, target_h = RenderEngine._get_target_resolution(
                    project.aspect_ratio, (project.metadata or {}).get('render_resolution'),
                )
                use_ft = project.use_facetracking
                gp_pos = project.gameplay_position
            
                from apps.videos.services.layouts import get_layout_strategy
                layout_strategy = get_layout_strategy(
                    project.render_layout, target_w, target_h, use_facetracking=use_ft,
                    gameplay_pos=gp_pos, camera_selection_pos=project.camera_selection_position,
                    manual_camera_coords={
                        'x': project.manual_camera_x, 'y': project.manual_camera_y,
                        'zoom': project.manual_camera_zoom,
                    },
                    editing_style=project.editing_style,
                    layout_options=project.layout_options(),
                )
                video_layout_processed = layout_strategy.apply(edited_clip)

                # Burn Subtitles if requested
                from apps.videos.services.brand_kit_render import (
                    apply_brand_logo, kit_font, project_kit, subtitle_look,
                )
                kit = project_kit(project)
                if project.add_subtitles:
                    from apps.videos.services.subtitle_engine import SubtitleEngine, StyleConfig
                    # Mapping settings
                    size_map = {"small": 0.04, "medium": 0.06, "large": 0.09}
                    pos_map = {"top": 0.20, "center": 0.50, "bottom": 0.85}
                
                    # IMPORTANT: In Paper Edit, the transcription timings must be RE-CALCULATED
                    # because the final video is shorter. For simplicity, we use the original text
                    # from the segments provided by the user.
                    final_segments = []
                    curr_t = 0.0
                    for seg in approved_segments:
                        dur = float(seg['end']) - float(seg['start'])
                        final_segments.append({"text": seg.get('text', ''), "start": curr_t, "end": curr_t + dur})
                        curr_t += dur

                    # Drawn with the project's brand kit, as every clip (services/brand_kit_render.py).
                    with kit_font(kit, project) as kit_font_path:
                        sub_config = StyleConfig(
                            font_size_percent=size_map.get(project.subtitle_size, 0.06),
                            **subtitle_look(
                                project, kit, kit_font_path,
                                y_position_percent=pos_map.get(project.subtitle_position, 0.85),
                                frame_size=video_layout_processed.size,
                            ),
                        )
                        final_clip = SubtitleEngine(style_config=sub_config).add_subtitles(
                            video_layout_processed, final_segments,
                        )
                else:
                    final_clip = video_layout_processed
                final_clip = apply_brand_logo(final_clip, project, kit)

                # The plan's watermark (PAY-01): decided here, never by the request. If it
                # cannot be applied the export fails; the video is not delivered unmarked.
                if project_needs_watermark(project):
                    final_clip = apply_watermark(final_clip)

                # 4. EXPORT & S3 UPLOAD
                output_filename = f"final_{project.id}.mp4"
                output_dir = os.path.join(settings.MEDIA_ROOT, 'videos', 'final')
                os.makedirs(output_dir, exist_ok=True)
                output_path = os.path.join(output_dir, output_filename)

                final_clip.write_videofile(
                    output_path,
                    codec='libx264',
                    audio_codec='aac',
                    fps=24,
                    preset='slow', # High quality for final
                    threads=4,
                    logger=None
                )

                user_id = str(project.uploaded_by.id) if project.uploaded_by else "system"
                final_s3_key = CloudflareR2Manager.upload_video(output_path, user_id, f"{project.id}/final")

                # 5. FINAL PERSISTENCE, only while this delivery still owns the
                # project: the export and the clip row that shows it are saved
                # together, over a project that is still RENDERING with no
                # export, so a copy that lost the lock (or a project failed
                # meanwhile) never delivers twice or for free.
                if lock.lost.is_set():
                    _discard_upload(project_id, final_s3_key)
                    raise ProjectLockLostError(f"Lock for project {project_id} was lost before saving")
                with transaction.atomic():
                    persisted = VideoProject.objects.filter(
                        pk=project_id, status=VideoProject.Status.RENDERING,
                    ).filter(
                        Q(final_export_r2_key__isnull=True) | Q(final_export_r2_key=''),
                    ).update(
                        final_export_r2_key=final_s3_key, status=VideoProject.Status.COMPLETED,
                    )
                    if persisted == 1:
                        VideoClip.objects.create(
                            project=project,
                            title="VIDEO FINAL EDITADO",
                            start_time=0,
                            end_time=edited_clip.duration,
                            rendered_start_time=0,
                            rendered_end_time=edited_clip.duration,
                            s3_object_key=final_s3_key,
                            status=VideoClip.Status.COMPLETED
                        )
    finally:
        # The rendered output is written under MEDIA_ROOT, outside the temporary
        # directory, so it is removed explicitly on every exit path.
        if output_path and os.path.exists(output_path):
            try:
                os.remove(output_path)
            except OSError as cleanup_exc:
                logger.warning(
                    "render.cleanup_failed project_id=%s error=%s",
                    project_id, type(cleanup_exc).__name__,
                )

    # Charged only once MoviePy and the temporary files are closed: an error
    # while closing them reaches the handler, which sees the delivery and charges.
    _close_start(project_id, attempt)
    if persisted == 1:
        logger.info(f"✅ [FINAL RENDER] Success for project {project_id}")
        _settle_render_reservation(project_id, charge=True)
        notify_render_finished(project_id)
        return f"Render Success: {final_s3_key}"
    _discard_upload(project_id, final_s3_key)
    if _render_delivered(project_id):
        logger.info("render.already_delivered project_id=%s", project_id)
        _settle_render_reservation(project_id, charge=True)
        return f"Render already delivered for {project_id}"
    logger.warning("render.not_persisted project_id=%s", project_id)
    return f"Render not saved for {project_id}: the project is no longer rendering"


def _handle_render_error(task, project_id, exc, attempt):
    """
    What a failed paper-edit delivery does, under the project lock when it has
    it: deliver (the export was already saved), retry, or fail for good. The
    project stays RENDERING while a retry is pending; only the final failure
    marks it FAILED and returns the reservation.
    """
    _close_start(project_id, attempt)
    if isinstance(exc, NonRetryableAIError):
        # Deterministic failure (bad or missing segments, a worker lost too
        # many times): retrying cannot fix it.
        logger.error(f"❌ [FINAL RENDER ERROR] project {project_id}: {exc.message}")
        _fail_render(project_id, exc.metadata.get('code', 'render_failed'))
        raise exc
    logger.error(
        "❌ [FINAL RENDER ERROR] project_id=%s error=%s", project_id, type(exc).__name__
    )
    if _render_delivered(project_id):
        # Failed after the export was saved (e.g. closing MoviePy): the
        # render was delivered, so it is charged and never retried.
        _settle_render_reservation(project_id, charge=True)
        return f"Render delivered for {project_id}"
    if not is_task_time_limit(exc) and task.request.retries < task.max_retries:
        try:
            # A retry is a new delivery of the render: a fresh lock budget
            # (the header is dropped) and the project stays RENDERING.
            raise task.retry(exc=exc, countdown=60, headers={})
        except Reject:
            # Not queued (broker down): the message would be dropped with the
            # project RENDERING and its tokens reserved. Fail it for good.
            logger.error(
                "render.retry_not_queued project_id=%s error=%s", project_id, type(exc).__name__,
            )
    if isinstance(exc, ProjectLockLostError):
        # The last attempt lost its lock: fail it anyway, or the project would
        # stay RENDERING with its tokens reserved. Safe even if another copy
        # owns it now: _fail_render never touches a COMPLETED project, and a
        # delivery is only saved over a RENDERING one, so that copy cannot
        # deliver after this.
        logger.warning("render.lock_lost project_id=%s", project_id)
    # Out of retries, or the task's time limit: nothing was delivered.
    _fail_render(project_id, type(exc).__name__)
    raise exc


# acks_late + reject_on_worker_lost, like the ingestion: a worker killed
# mid-render (OOM in MoviePy) gets the message back instead of leaving the
# project RENDERING with its tokens reserved. Safe on redelivery because:
# - the project lock (renewed by a heartbeat) keeps a second copy off a render
#   that is still running: a message can come back while its worker is alive
#   (it waited for its countdown or in the worker's prefetch, so the time
#   limit alone does not keep it under the broker's visibility timeout);
# - a copy only renders a project that is RENDERING with its reservation
#   still RESERVED, and only saves over a project that is still RENDERING
#   with no export; a delivered project is only settled (_render_final_edit);
# - starts that never finished are capped (RENDER_SEGMENTS_MAX_REDELIVERIES),
#   so a render that always kills its worker fails and is refunded.
# The soft time limit (RENDER_SEGMENTS_SOFT_TIME_LIMIT) is a final failure with
# refund; both limits stay below CELERY_VISIBILITY_TIMEOUT. A worker killed by
# the hard limit gets no redelivery (Celery acks it), and neither does a lost
# redelivery: recover_stuck_renders (render_recovery.py) re-queues or fails
# those projects.
@celery_app.task(name='apps.videos.tasks.render_video_segments',
    bind=True,
    max_retries=2,
    acks_late=True,
    reject_on_worker_lost=True,
    soft_time_limit=getattr(settings, 'RENDER_SEGMENTS_SOFT_TIME_LIMIT', 3 * 3600),
    time_limit=getattr(settings, 'RENDER_SEGMENTS_TIME_LIMIT', 3 * 3600 + 300),
)
def render_video_segments(self, project_id):
    """
    Task: High-Quality Non-Linear Rendering (Paper Edit Phase 2)
    1. Download Original from S3.
    2. Extract and concatenate approved segments (Float precision).
    3. Apply Layout & Subtitles.
    4. S3 Upload & Final Cleanup.

    A busy project lock re-queues the task with its own budget, carried in
    the ``render_lock_retries`` message header (RENDER_LOCK_RETRIES_HEADER).

    Only for approvals made before the review rendered clip by clip (no
    ``render_clip_ids``), still in flight at deploy: an approval now renders
    each segment as its own clip (render_clip_task) and is skipped here. It
    can go, with recover_stuck_renders, once none of those is left with its
    render reservation RESERVED.
    """
    logger.info(f"🎬 [FINAL RENDER] Starting for project {project_id}")
    lock_retries = _render_lock_retries(self.request)
    attempt = {'started': False}
    in_lock = False
    try:
        with project_lock(project_id) as lock:
            in_lock = True
            try:
                return _render_final_edit(project_id, lock, attempt)
            except Exception as exc:
                return _handle_render_error(self, project_id, exc, attempt)
    except ProjectLockedError:
        if lock_retries < PIPELINE_LOCK_MAX_RETRIES:
            logger.warning(
                "render.lock_busy_retrying project_id=%s lock_retry=%d", project_id, lock_retries + 1,
            )
            # Not published (broker down): this message goes back to the
            # broker instead of being acked away (_publish_requeue).
            _publish_requeue(
                self,
                lambda: render_video_segments.apply_async(
                    args=[str(project_id)],
                    headers={RENDER_LOCK_RETRIES_HEADER: lock_retries + 1},
                    countdown=PIPELINE_LOCK_RETRY_SECONDS,
                    retries=self.request.retries,
                ),
                "render.requeue_not_published", project_id, "lock",
            )
            return f"Lock busy, re-queued {project_id}"
        # Still held after outlasting the TTL: a live worker is rendering it.
        logger.warning("render.skipped project_id=%s reason=lock_busy", project_id)
        return f"Skipped {project_id}: lock busy"
    except Exception as exc:
        if in_lock:
            raise  # already handled under the lock (a retry, or the final error)
        # The lock could not be taken (e.g. Redis down): nothing ran yet.
        return _handle_render_error(self, project_id, exc, attempt)


# --- Clip previews (PTE-03) ---------------------------------------------------

@celery_app.task(name='apps.videos.tasks.render_clip_preview_task', ignore_result=True)
def render_clip_preview_task(preview_id):
    """
    Renders a free 360p preview of a clip (PTE-03). Never retried: a failed
    preview is stored as ``failed`` and the user can ask for a new one.
    """
    from apps.videos.services.clip_preview import render_preview

    render_preview(preview_id)


@celery_app.task(name='apps.videos.tasks.cleanup_expired_previews', ignore_result=True)
def cleanup_expired_previews():
    """Deletes expired previews and their files (CELERY_BEAT_SCHEDULE, every 15 min)."""
    from apps.videos.services.clip_preview import cleanup_expired_previews_now

    return cleanup_expired_previews_now()
