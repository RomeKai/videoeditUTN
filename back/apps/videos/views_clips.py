"""
Clip and render actions (gap 11 of documents/producto/mapa-de-pantallas.md;
front/src/api/contracts/clips.ts and projects.ts):

- ``GET``, ``PATCH`` and ``DELETE /api/v1/clips/{id}/``: one clip, its title
  and trim, and deleting it (ClipDetailView).
- ``POST /api/v1/clips/{id}/render/``: renders the clip again with its trim
  and the project's settings, from the editor (D4). Paid (ClipRenderView).
- ``POST /api/v1/clips/{id}/retry/``: renders a failed clip again (D3). Paid
  too: its share of the render was returned when it failed (ClipRetryView).
- ``POST /api/v1/projects/{id}/rerender/``: renders every clip again with a
  new style, the whole video of a single_edit included (D5). Paid
  (ProjectRerenderView). The brand kit alone is not a style: no render reads
  it yet, so it is a 400 and the project's PATCH saves it for free.
- ``POST /api/v1/projects/{id}/render/stop/``: stops the render the project
  is in (ProjectRenderStopView). The clips still in the queue leave it and
  are never charged; the ones already rendering finish and are charged.
- ``POST /api/v1/projects/{id}/redispatch/``: resumes a failed pipeline from
  its last finished stage (D1). Owner and admin (ProjectRedispatchView).

Money (documents/ia/06-render-caras-y-hablante.md): the three paid renders
reserve ``render_cost`` of their seconds before anything changes, under the
project row lock, and put the project back to render_dispatched with the
reservation, its clips and its seconds (``CLIP_RENDER`` in tasks/ingestion.py).
``finalize_project_render`` settles it by the seconds delivered, like an
approval; recover_stuck_renders and settle_stale_reservations know it. Only a
project that ended (completed, partial or failed) with no render reservation
still RESERVED can start one: a double click, a retry while a render runs or
a rerender while an approval is open get a 409, never a second charge.
"""

import logging
import math

from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import permissions, serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.permissions import WorkspaceRolePermission
from apps.core.workspace import resolve_active_workspace
from apps.payments.models import Transaction, Wallet
from apps.payments.services import wallet_service

from .models import ClipPreview, ScheduledPost, VideoClip, VideoProject
from .serializers import ProjectRenderingError, VideoClipSerializer, VideoProjectSerializer
from .services.project_summary import render_seconds

logger = logging.getLogger(__name__)

Status = VideoProject.Status
ClipStatus = VideoClip.Status

# Where a project can start a render the user pays for: it ended.
_ENDED = (Status.COMPLETED, Status.PARTIAL, Status.FAILED)
_ENDED_STAGES = (
    VideoProject.PipelineStage.COMPLETED, VideoProject.PipelineStage.PARTIAL, VideoProject.PipelineStage.FAILED,
)
# The pipeline is choosing or rendering what the clips are.
_PROCESSING = (Status.UPLOADED, Status.INGESTING)
_DELIVERED = (ClipStatus.COMPLETED, ClipStatus.PUBLISHED)

PROJECT_RENDERING = ProjectRenderingError.default_detail
PROJECT_PROCESSING = "El proyecto se está procesando: esperá a que termine."
CLIP_RENDERING = "El clip ya se está renderizando."
RENDER_UNSETTLED = "El render anterior de este proyecto todavía se está liquidando. Probá de nuevo en unos minutos."
INSUFFICIENT_FUNDS = "Saldo insuficiente para reservar los tokens."
POST_UPLOADING = "Una publicación de un clip de este proyecto se está subiendo: esperá a que termine para borrarlo."

# The fields of RerenderRequest (front/src/api/contracts/projects.ts) that the
# render reads: the style, with the options of its layout
# (VideoProject.layout_options). The resolution was priced at creation and
# never changes.
RERENDER_FIELDS = (
    'editing_style', 'render_layout', 'pip_corner', 'trending_color', 'trending_text', 'aspect_ratio',
    'add_subtitles', 'subtitle_color', 'subtitle_size', 'subtitle_position', 'subtitle_words_per_segment',
    'use_facetracking', 'remove_silences',
)
# The project's brand kit, saved with the style. The render applies its font, its two subtitle
# colors and its logo (VideoProject.KIT_STYLE_FIELDS, services/brand_kit_render.py): a kit that
# changes one of them is a change of style like any other. One that changes none of what the
# render reads (another kit with the same font, colors and logo; the same kit) gives the same
# video: sent with nothing else changing, the rerender is refused before anything is reserved
# (BRAND_KIT_NOT_RENDERED) and the project's PATCH saves it for free.
RERENDER_SAVED_FIELDS = ('brand_kit',)
BRAND_KIT_NOT_RENDERED = (
    "Ese brand kit no cambia nada de lo que se ve en los clips (la fuente, los colores de los subtítulos "
    "y el logo son los mismos): no necesita un render ni cuesta tokens. Guardalo en el proyecto."
)
# A project whose content moderation blocked is re-run by an override in the
# admin (documents/ia/03), never from here: moderating it again blocks it
# again. ModerationBlockedError is not one: it is a bad key or an exhausted
# quota, and the project resumes once operations fix it.
MODERATION_CODES = frozenset({'UnsafeContentError'})
# Failed and refunded because the broker never took its ingestion (the create
# view): the pipeline never resumes it, so it is created again.
INGESTION_NOT_QUEUED = 'IngestionNotQueued'
# A link longer than the app processes with any plan (tasks/shared.py): a
# resume downloads it and fails the same way. LinkTooLongError (over the plan)
# is not one: the plan may have changed since.
LINK_TOO_LONG_FOR_APP = 'LinkTooLongForAppError'
# Where a refunded re-dispatch keeps the error code it replaced.
REDISPATCH_PREVIOUS_CODE_KEY = 'redispatch_previous_error_code'
# Posts that may still publish the clip's file: a render replaces that file
# and deletes the old one.
_PENDING_POSTS = (ScheduledPost.Status.SCHEDULED, ScheduledPost.Status.QUEUED, ScheduledPost.Status.PROCESSING)
# Recovery counters of the previous render: a new paid render starts its own.
_RECOVERY_KEYS = ('render_recovery_requeues', 'render_recovery_requeues_total', 'render_recovery_requeued_at')
# Reservations of the project that a new one replaced in its key: listed so
# every movement of the project stays linked to it.
REPLACED_RESERVATIONS_KEY = 'replaced_reservation_ids'


def _error(code_status, message, code=None, **extra):
    body = {"error": message, **extra}
    if code:
        body["code"] = code
    return Response(body, status=code_status)


class _Refused(Exception):
    """Ends the request inside a transaction: rolls it back and answers ``response``."""

    def __init__(self, response):
        super().__init__(response.status_code)
        self.response = response


class _WorkspaceScoped(APIView):
    permission_classes = [permissions.IsAuthenticated, WorkspaceRolePermission]

    @staticmethod
    def _workspace(request):
        active = resolve_active_workspace(request)
        if active is None:
            raise Http404
        return active.workspace

    def get_clip(self, request, clip_id):
        """The clip, only in the active workspace (another workspace's is a 404)."""
        return get_object_or_404(
            VideoClip.objects.select_related('project'), pk=clip_id, project__workspace=self._workspace(request),
        )

    def get_project(self, request, pk):
        return get_object_or_404(VideoProject, pk=pk, workspace=self._workspace(request))


# --- Shared rules ------------------------------------------------------------

def _render_reservation_open(project):
    """
    A reservation that pays a render of the project is still RESERVED: the
    approval (also one from before), the auto-render, a render asked for
    later and, in a whole video, the creation. While it is, nothing new is
    reserved: its settle would count the same clips again.
    """
    from .tasks.ingestion import PAID_CLIP_RENDERS, _is_whole_video

    metadata = project.metadata or {}
    keys = [paid.reservation_key for paid in PAID_CLIP_RENDERS]
    if _is_whole_video(project):
        keys.append('reservation_id')
    ids = [str(metadata[key]) for key in keys if metadata.get(key)]
    return bool(ids) and Transaction.objects.filter(pk__in=ids, status=Transaction.Status.RESERVED).exists()


def _clip_in_render(project, clip):
    """The clip is being rendered, or waits (DRAFT) for a render that pays for it."""
    from .tasks.ingestion import _paid_clip_renders, _pays_for

    if clip.status == ClipStatus.RENDERING:
        return True
    if clip.status != ClipStatus.DRAFT or project.status != Status.RENDERING:
        return False
    metadata = project.metadata or {}
    return any(_pays_for(metadata, paid, clip.pk) for paid in _paid_clip_renders(metadata))


def _render_refusal(project, clips):
    """
    The 409 of a project that cannot start a paid render now, or None. Read
    under the project row lock.
    """
    if any(_clip_in_render(project, clip) for clip in clips):
        return _error(409, CLIP_RENDERING, 'clip_rendering')
    if project.status == Status.AWAITING_APPROVAL:
        # Approving the review renders (and pays) its clips: rendering one
        # here would charge it now and again at the approval.
        return _error(409, "Los clips de un proyecto en revisión se renderizan al aprobarla.", 'awaiting_approval')
    if project.status == Status.RENDERING:
        return _error(409, PROJECT_RENDERING, 'project_rendering')
    if project.status in _PROCESSING or project.status not in _ENDED or project.pipeline_stage not in _ENDED_STAGES:
        return _error(409, PROJECT_PROCESSING, 'project_processing')
    if _render_reservation_open(project):
        # The fan-out closed and its settle did not run yet (or failed):
        # settle_stale_reservations or the next finalize settles it.
        return _error(409, RENDER_UNSETTLED, 'render_unsettled')
    return None


def _posts_refusal(clips, before='renderizarlo de nuevo', whole_project=False):
    """
    The 409 of a clip with a file that a post may still publish (scheduled,
    queued or uploading): its render would replace that file and delete the
    old one under the post. The post is cancelled or published first. The
    trim of such a clip does not change either (ClipDetailView.patch): its
    file would no longer be its cut (scheduled_posts.render_outdated), and the
    post confirmed with it would fail at its time with no way out, since the
    render that fixes it is this same 409. ``before``: what the person wants
    to do, for the sentence.
    """
    with_file = [clip.pk for clip in clips if clip.s3_object_key or clip.status in _DELIVERED]
    if with_file and ScheduledPost.objects.filter(video_clip_id__in=with_file, status__in=_PENDING_POSTS).exists():
        if whole_project:
            # A rerender is of every clip: «este clip» would point at the one on screen.
            return _error(409, (
                "Hay clips con publicaciones programadas o en curso: cancelalas o esperá a que se publiquen "
                "antes de renderizar todo de nuevo."
            ), 'posts_pending')
        return _error(409, (
            "Este clip tiene publicaciones programadas o en curso: cancelalas o esperá a que se publiquen "
            f"antes de {before}."
        ), 'posts_pending')
    return None


def project_delete_decision(project):
    """
    What VideoProjectViewSet.destroy may do, read under the project's row lock,
    as ``(refusal, refund_ids)``:

    - A post of one of its clips is being uploaded (PROCESSING): 409
      ``post_processing``, as ClipDetailView.delete for that clip. Its worker
      reads the clip and the post while it sends; a stuck one is cancelled
      first (cancel_post). The posts are locked, as the publishing task locks
      its post, so one that starts uploading meanwhile is seen.
    - Nothing open (no creation or render reservation RESERVED, and it neither
      renders nor processes): ``(None, [])``, deleted.
    - Ended (completed, partial or failed) with a reservation still RESERVED:
      409 ``reservation_open``. The pipeline, recover_stuck_renders or
      settle_stale_reservations settle it soon; nothing would once its project
      is gone (the sweep only reports a reservation without one as unlinked).
    - Uploaded, ingesting or rendering: 409 ``project_processing`` while it may
      be in progress. Once it is stuck (``_stuck``: no worker holds its lock and
      nothing happened for RENDER_STUCK_AFTER_SECONDS) with nothing delivered
      under its open reservations (``_delivered_under``), those reservations
      are returned and it is deleted: ``(None, ids)``. A message lost for good
      would otherwise keep it, and its tokens, forever.
    """
    from .tasks.ingestion import PAID_CLIP_RENDERS

    posts = list(
        ScheduledPost.objects.select_for_update(of=('self',)).filter(video_clip__project=project)
        .order_by('pk').values_list('status', flat=True)
    )
    if ScheduledPost.Status.PROCESSING in posts:
        return _error(409, POST_UPLOADING, 'post_processing'), []
    metadata = project.metadata or {}
    keys = ['reservation_id', *(paid.reservation_key for paid in PAID_CLIP_RENDERS)]
    linked = {key: str(metadata[key]) for key in keys if metadata.get(key)}
    open_rows = dict(
        Transaction.objects.filter(pk__in=list(linked.values()), status=Transaction.Status.RESERVED)
        .values_list('pk', 'created_at')
    ) if linked else {}
    open_keys = [key for key, txn_id in linked.items() if any(str(pk) == txn_id for pk in open_rows)]
    busy = project.status in (Status.RENDERING, *_PROCESSING)
    if not busy and not open_keys:
        return None, []
    if not busy:
        return _error(409, (
            "El proyecto tiene tokens reservados que todavía no se liquidaron. Probá de nuevo en unos minutos."
        ), 'reservation_open'), []
    if _stuck(project, open_rows.values()) and not _delivered_under(project, open_keys):
        return None, [linked[key] for key in open_keys]
    return _error(409, "El proyecto se está procesando: esperá a que termine para borrarlo.", 'project_processing'), []


def _stuck(project, reserved_at):
    """
    No worker holds the project's lock and nothing happened for
    RENDER_STUCK_AFTER_SECONDS (longer than any task can live): no creation,
    reservation, recorded error, capacity wait, ingestion or render start, or
    re-queue of recover_stuck_renders.
    """
    from datetime import timedelta

    from django.conf import settings
    from django.utils import timezone

    from .services.ai.project_lock import project_lock_held
    from .tasks.ingestion import INGESTION_RECOVERY_REQUEUED_AT_KEY, INGESTION_STARTED_AT_KEY
    from .tasks.render_recovery import _when

    try:
        if project_lock_held(project.pk):
            return False
    except Exception:
        return False  # Redis down: it may be running
    metadata = project.metadata or {}
    moments = [project.created_at, project.pipeline_error_at, *reserved_at]
    for key in (
        'render_clip_started_at', 'render_started_at', 'render_recovery_requeued_at',
        INGESTION_STARTED_AT_KEY, INGESTION_RECOVERY_REQUEUED_AT_KEY,
    ):
        moments.append(_when(metadata.get(key)))
    moments.append(_when((metadata.get('capacity_wait') or {}).get('since')))
    last = max(moment for moment in moments if moment)
    return timezone.now() - last >= timedelta(seconds=settings.RENDER_STUCK_AFTER_SECONDS)


def _delivered_under(project, open_keys):
    """
    Something the open reservations (``open_keys``, metadata keys) pay for was
    delivered: returning them would give it for free. The rules of their
    settles: the clips of an ingestion, the video of a whole video, the clips
    of a clip-by-clip render (a new file for a render asked for later), the
    export of a paper edit of before.
    """
    from .services.ai.pipeline_state import STAGE_ORDER, PipelineStage
    from .tasks.ingestion import CLIP_RENDER, CLIP_RENDER_PREVIOUS_KEY, _is_whole_video, _paid_clip_renders

    metadata = project.metadata or {}
    clips = VideoClip.objects.filter(project_id=project.pk)
    by_key = {paid.reservation_key: paid for paid in _paid_clip_renders(metadata)}
    for key in open_keys:
        if key == 'reservation_id':
            if _is_whole_video(project):
                if clips.filter(status__in=_DELIVERED).exists():
                    return True
            elif clips.exists() or (
                project.pipeline_stage in STAGE_ORDER
                and STAGE_ORDER.index(project.pipeline_stage) >= STAGE_ORDER.index(PipelineStage.CLIPS_SELECTED)
            ):
                return True
            continue
        paid = by_key.get(key)
        if paid is None:
            # A paper edit of before (no clip ids): its export.
            if project.final_export_r2_key:
                return True
            continue
        ids = metadata.get(paid.clip_ids_key)
        paid_clips = clips if ids is None else clips.filter(pk__in=ids)
        previous = (metadata.get(CLIP_RENDER_PREVIOUS_KEY) or {}) if paid is CLIP_RENDER else {}
        for pk, key_now in paid_clips.filter(status__in=_DELIVERED).values_list('pk', 's3_object_key'):
            if not (str(pk) in previous and key_now == previous[str(pk)].get('key')):
                return True
    return False


def _length_refusal(clips):
    """A 400 for a clip longer than a render finishes within its soft time limit (check_segment_lengths)."""
    from .services.segments import max_render_segment_seconds

    max_seconds = max_render_segment_seconds()
    if any(float(clip.end_time) - float(clip.start_time) > max_seconds for clip in clips):
        return _error(400, (
            f"Cada clip puede durar hasta {int(max_seconds)} segundos para renderizarse. "
            "Acortalo en el editor."
        ))
    return None


def _price(project, seconds):
    """
    ``(cost, None)``, or ``(None, response)`` with the 403 of the plan limit
    (``code``: ``resolution`` or ``duration``, the codes the web app reads).
    """
    from apps.payments.services.pricing_engine import FeatureNotAllowedError, PlanLimitExceededError

    from .services.render_pricing import pricing_resolution, render_cost

    try:
        return render_cost(project, seconds), None
    except (PlanLimitExceededError, FeatureNotAllowedError):
        plan = project.workspace.subscription_plan
        resolution = pricing_resolution(project)
        rank = {'720p': 1, '1080p': 2, '4K': 3}
        if plan is not None and rank.get(resolution, 1) > rank.get(plan.max_resolution, 1):
            return None, _error(403, (
                f"Tu plan {plan.name} renderiza hasta {plan.max_resolution} y este proyecto es {resolution}."
            ), 'resolution')
        limit = plan.max_video_duration_seconds if plan is not None else None
        return None, _error(403, (
            f"Tu plan permite renderizar hasta {limit} segundos por vez. Acortá los clips o cambiá de plan."
        ), 'duration', limit=limit)


def _reserve(project, amount, user, description, category=Transaction.Category.RENDER):
    """
    The reservation, linked to the project with its ``category``, or
    ``_Refused`` with the 402 (the caller's transaction rolls back).
    """
    wallet, _ = Wallet.objects.get_or_create(workspace=project.workspace)
    try:
        return wallet_service.reserve_funds(
            wallet_id=wallet.id, amount=amount, user=user, description=description[:255],
            project=project, category=category,
        )
    except wallet_service.InsufficientFundsError:
        raise _Refused(_error(402, INSUFFICIENT_FUNDS, required=amount))


def _replaced(metadata, key):
    """The ids already replaced, plus the one in ``key`` (a settled reservation a new one replaces)."""
    replaced = list(metadata.get(REPLACED_RESERVATIONS_KEY) or [])
    if metadata.get(key) and str(metadata[key]) not in replaced:
        replaced.append(str(metadata[key]))
    return replaced


def _start_paid_render(request, project_id, pick, description, style=None, whole_project=False):
    """
    A render the user pays for, of the clips ``pick(project)`` returns (or a
    Response that refuses it), in one transaction under the project row lock:

    1. the project ended (completed, partial or failed) with no render
       reservation still RESERVED, and no clip is rendering;
    2. each clip fits a render (``check_segment_lengths``) and the plan allows
       their seconds and the resolution (``render_cost``: 403 otherwise);
    3. ``reserve_funds`` (402 without balance: nothing was written);
    4. the style (``rerender``), the clips back to DRAFT, the project back to
       render_dispatched (status rendering) and the CLIP_RENDER keys;
    5. one render_clip_task per clip once it commits (``_dispatch_approved_clips``:
       a clip that cannot be queued is queued by a resume of the pipeline, or by
       recover_stuck_renders).

    ``whole_project``: it renders every clip of the project («renderizar todo
    de nuevo»), not one. With the render of a whole video, it is the render
    the «Renderizar» step describes and the bell tells (CLIP_RENDER_SCOPE_KEY).

    Returns ``(project, clips, reservation)`` or the Response that refused it.
    """
    from .services.ai.pipeline_state import PipelineStage, advance
    from .tasks import finalize_project_render
    from .tasks.ingestion import (
        CLIP_RENDER, CLIP_RENDER_PREVIOUS_KEY, CLIP_RENDER_SCOPE_KEY, RENDER_SCOPE_CLIP, RENDER_SCOPE_PROJECT,
        _dispatch_approved_clips, _is_whole_video, _metadata_for_render_dispatch,
    )

    # A fan-out that closed and whose settle did not run (a worker that died
    # in between) is settled first: idempotent, the pipeline's own rule.
    finalize_project_render(project_id)
    try:
        with transaction.atomic():
            # Only the project's row (`of`): over the join, FOR UPDATE also locked the workspace's, after the
            # project's. A workspace delete deadlocked with it, and a token purchase made it wait.
            project = VideoProject.objects.select_for_update(of=('self',)).select_related('workspace').get(pk=project_id)
            picked = pick(project)
            if isinstance(picked, Response):
                raise _Refused(picked)
            ids = [clip.pk for clip in picked]
            clips = list(VideoClip.objects.select_for_update().filter(pk__in=ids, project_id=project_id))
            if len(clips) != len(ids):
                raise _Refused(_error(409, "El clip ya no existe.", 'clip_gone'))
            refusal = (
                _render_refusal(project, clips) or _posts_refusal(clips, whole_project=whole_project)
                or _length_refusal(clips)
            )
            if refusal is not None:
                raise _Refused(refusal)
            seconds = render_seconds(clips)
            cost, refusal = _price(project, seconds)
            if refusal is not None:
                raise _Refused(refusal)
            reservation = _reserve(project, cost, request.user, description(project, clips))

            if style:
                # This render may fail and leave a clip with its old file: it keeps the style of that file.
                project.keep_rendered_style(style)
                VideoProject.objects.filter(pk=project_id).update(**style)
            # The render reads the clip's bounds when it starts: they cannot
            # change while the project renders (ClipDetailView refuses it).
            # Compare-and-set over the locked rows: never a clip someone claimed.
            reset = VideoClip.objects.filter(
                pk__in=ids, status__in=[ClipStatus.DRAFT, ClipStatus.FAILED, *_DELIVERED],
            ).update(status=ClipStatus.DRAFT, render_claim_token=None, render_unfinished_starts=0)
            if reset != len(ids):
                raise _Refused(_error(409, CLIP_RENDERING, 'clip_rendering'))
            advance(project_id, project.pipeline_stage, PipelineStage.RENDER_DISPATCHED)
            metadata = {key: value for key, value in (project.metadata or {}).items() if key not in _RECOVERY_KEYS}
            # The «Renderizar» step is the render of the project: every clip
            # again, or the one clip of a whole video, starts it again; the
            # render of one clip leaves its times as they are.
            scope = RENDER_SCOPE_PROJECT if whole_project or _is_whole_video(project) else RENDER_SCOPE_CLIP
            metadata = _metadata_for_render_dispatch(metadata, scope == RENDER_SCOPE_PROJECT)
            metadata[REPLACED_RESERVATIONS_KEY] = _replaced(metadata, CLIP_RENDER.reservation_key)
            metadata.update({
                CLIP_RENDER.reservation_key: str(reservation.id),
                CLIP_RENDER.clip_ids_key: [str(pk) for pk in ids],
                CLIP_RENDER.seconds_key: seconds,
                CLIP_RENDER_SCOPE_KEY: scope,
                # What the user had: given back if the new render fails, and
                # never counted as delivered by this render.
                CLIP_RENDER_PREVIOUS_KEY: {
                    str(clip.pk): {"status": clip.status, "key": clip.s3_object_key}
                    for clip in clips if clip.status in _DELIVERED and clip.s3_object_key
                },
            })
            VideoProject.objects.filter(pk=project_id).update(
                status=Status.RENDERING, metadata=metadata, pipeline_error_code='', pipeline_error_at=None,
            )
            transaction.on_commit(lambda: _dispatch_approved_clips(project_id, ids))
    except _Refused as refused:
        return refused.response
    logger.info(
        "render.clip_render_reserved project_id=%s clips=%d seconds=%s", project_id, len(ids), seconds,
    )
    project.refresh_from_db()
    return project, clips, reservation


def _paid_response(reservation, body=None):
    return Response({
        **(body or {"message": "Render encolado."}),
        "final_cost": reservation.amount,
        "transaction_id": reservation.id,
    }, status=status.HTTP_202_ACCEPTED)


# --- Clip ---------------------------------------------------------------------

class ClipUpdateSerializer(serializers.Serializer):
    """Body of ``PATCH clips/{id}/`` (UpdateClipRequest): title and trim, each optional."""

    title = serializers.CharField(
        max_length=255, required=False,
        error_messages={
            'blank': "Poné un título para el clip.",
            'null': "Poné un título para el clip.",
            'max_length': "Máximo 255 caracteres.",
            'invalid': "Tiene que ser un texto.",
        },
    )
    start_time = serializers.FloatField(
        required=False, min_value=0,
        error_messages={
            'invalid': "Tiene que ser un número.", 'null': "Tiene que ser un número.",
            'min_value': "El inicio no puede ser negativo.",
        },
    )
    end_time = serializers.FloatField(
        required=False, error_messages={'invalid': "Tiene que ser un número.", 'null': "Tiene que ser un número."},
    )

    def validate(self, data):
        for name in ('start_time', 'end_time'):
            if name in data and not math.isfinite(data[name]):
                raise serializers.ValidationError({name: ["Tiene que ser un número."]})
        return data


class RetryClipResponseSerializer(VideoClipSerializer):
    """Body of ``POST clips/{id}/retry/``, for the OpenAPI schema: the clip (a queued DRAFT) and its reservation."""

    final_cost = serializers.DecimalField(max_digits=20, decimal_places=10, coerce_to_string=False, read_only=True)
    transaction_id = serializers.UUIDField(read_only=True)


def _source_duration(project):
    """Seconds of the source video, when the pipeline or the upload measured them."""
    metadata = project.metadata or {}
    for value in (metadata.get('duration'), (metadata.get('source_media') or {}).get('duration_s'),
                  metadata.get('priced_duration_s')):
        try:
            if value is not None and float(value) > 0:
                return float(value)
        except (TypeError, ValueError):
            continue
    return None


class ClipDetailView(_WorkspaceScoped):
    """
    ``GET clips/{id}/``: the clip as the project sends it (VideoClipSerializer).

    ``PATCH``: title and trim. It never renders (``render/`` does). The title
    can always change: the render does not read it. The trim cannot while the
    project renders or processes (409, ``code: project_rendering`` /
    ``project_processing``), nor while a render reservation that pays for the
    clip is open: what the render reads does not change under it, the rule of
    VideoProjectSerializer.update. 400 for an end at or before the start, past
    the end of the video or longer than a render allows. A new trim deletes
    the clip's previews (rows now, files after the commit): they show the old one.
    Its file stays the old cut (``rendered_start_time``/``rendered_end_time``), so
    the clip is not published until it is rendered again (scheduled_posts.render_outdated).
    So the trim does not change either while a post of the clip is scheduled,
    queued or uploading (409 ``posts_pending``, as its render): that post goes
    out with the file it was confirmed with.

    ``DELETE``: the clip with its scheduled posts, layers and previews, and its
    files after the commit. 409 while the project renders or processes (a
    delivered clip deleted mid-render would leave the settle short), or while a
    post of it is being uploaded.
    """

    workspace_actions = {'GET': 'project.view', 'PATCH': 'clip.edit', 'DELETE': 'clip.edit'}

    @extend_schema(responses={
        200: VideoClipSerializer, 404: OpenApiResponse(description='No existe o es de otro workspace.'),
    })
    def get(self, request, clip_id):
        return Response(VideoClipSerializer(self.get_clip(request, clip_id), context={'request': request}).data)

    @extend_schema(request=ClipUpdateSerializer, responses={
        200: VideoClipSerializer,
        400: OpenApiResponse(description='Por campo: recorte inválido, fuera del video o más largo que un render.'),
        409: OpenApiResponse(description=(
            'El recorte no cambia mientras el proyecto renderiza (`project_rendering`) o se procesa '
            '(`project_processing`), ni mientras el clip tiene publicaciones programadas, en cola o '
            'subiéndose (`posts_pending`).'
        )),
    })
    def patch(self, request, clip_id):
        found = self.get_clip(request, clip_id)
        body = ClipUpdateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        preview_files = []
        try:
            with transaction.atomic():
                # The project first, as the approval and the paid renders lock it.
                project = VideoProject.objects.select_for_update().get(pk=found.project_id)
                clip = VideoClip.objects.select_for_update().get(pk=found.pk)
                start = data.get('start_time', clip.start_time)
                end = data.get('end_time', clip.end_time)
                moved = (start, end) != (clip.start_time, clip.end_time)
                if moved:
                    self._check_trim(project, clip, start, end)
                fields = []
                if 'title' in data:
                    clip.title = data['title'].strip() or clip.title
                    fields.append('title')
                if moved:
                    if clip.s3_object_key and clip.rendered_start_time is None:
                        # A file rendered before VideoClip.rendered_* was recorded: it is the cut of the
                        # trim it had until now. Kept, or this trim would pass for the render's.
                        clip.rendered_start_time, clip.rendered_end_time = clip.start_time, clip.end_time
                        fields += ['rendered_start_time', 'rendered_end_time']
                    clip.start_time, clip.end_time = start, end
                    fields += ['start_time', 'end_time']
                    previews = ClipPreview.objects.select_for_update().filter(clip_id=clip.pk)
                    preview_files = [(pk, key) for pk, key in previews.values_list('pk', 'storage_key') if key]
                    previews.delete()
                if fields:
                    clip.save(update_fields=fields)
                if preview_files:
                    from .services.clip_preview import delete_preview_files

                    files = list(preview_files)
                    transaction.on_commit(lambda: delete_preview_files(files))
        except _Refused as refused:
            return refused.response
        clip.refresh_from_db()
        return Response(VideoClipSerializer(clip, context={'request': request}).data)

    @staticmethod
    def _check_trim(project, clip, start, end):
        from .services.segments import max_render_segment_seconds

        if (
            project.status == Status.RENDERING or clip.status == ClipStatus.RENDERING
            or _render_reservation_open(project)
        ):
            raise _Refused(_error(409, PROJECT_RENDERING, 'project_rendering'))
        if project.status in _PROCESSING:
            # An auto-render may have priced these bounds already.
            raise _Refused(_error(409, PROJECT_PROCESSING, 'project_processing'))
        # A post confirmed with this file goes out with it: its trim stays the file's (_posts_refusal).
        refusal = _posts_refusal([clip], before='cambiar su recorte')
        if refusal is not None:
            raise _Refused(refusal)
        if end <= start:
            raise _Refused(Response({"end_time": ["El fin tiene que ser mayor que el inicio."]}, status=400))
        duration = _source_duration(project)
        if duration is not None and end > duration + 0.5:
            raise _Refused(Response({"end_time": ["El recorte se pasa del final del video."]}, status=400))
        max_seconds = max_render_segment_seconds()
        if end - start > max_seconds:
            raise _Refused(Response(
                {"end_time": [f"El clip puede durar hasta {int(max_seconds)} segundos."]}, status=400,
            ))

    @extend_schema(responses={
        204: None,
        409: OpenApiResponse(description=(
            'El proyecto renderiza o se procesa (`project_rendering`), o un post del clip se sube (`post_processing`).'
        )),
    })
    def delete(self, request, clip_id):
        from .services.clip_media import delete_thumbnail
        from .services.clip_preview import delete_preview_files
        from .services.storage_service import CloudflareR2Manager

        found = self.get_clip(request, clip_id)
        with transaction.atomic():
            project = VideoProject.objects.select_for_update().get(pk=found.project_id)
            clip = VideoClip.objects.select_for_update().filter(pk=found.pk).first()
            if clip is None:
                raise Http404
            if (
                project.status in (Status.RENDERING, *_PROCESSING) or clip.status == ClipStatus.RENDERING
                or _render_reservation_open(project)
            ):
                return _error(409, "El proyecto se está renderizando: esperá a que termine para borrar el clip.",
                              'project_rendering')
            if ScheduledPost.objects.filter(video_clip=clip, status=ScheduledPost.Status.PROCESSING).exists():
                return _error(409, "Una publicación de este clip se está subiendo: esperá a que termine para borrarlo.",
                              'post_processing')
            previews = ClipPreview.objects.select_for_update().filter(clip_id=clip.pk)
            preview_files = [(pk, key) for pk, key in previews.values_list('pk', 'storage_key') if key]
            render_key, thumbnail_key = clip.s3_object_key, clip.thumbnail_object_key
            clip.delete()  # its posts, layers and previews go with it

            def delete_files():
                delete_preview_files(preview_files)
                if render_key:
                    try:
                        CloudflareR2Manager.delete_object(render_key)
                    except Exception as exc:
                        logger.warning("clip.file_not_deleted clip_id=%s error=%s", found.pk, type(exc).__name__)
                delete_thumbnail(found.pk, thumbnail_key)

            transaction.on_commit(delete_files)
        logger.info("clip.deleted clip_id=%s project_id=%s", found.pk, found.project_id)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ClipRenderView(_WorkspaceScoped):
    """
    ``POST clips/{id}/render/``: renders the clip again with its trim and the
    project's settings (D4), paid by ``render_cost`` of its seconds. 202 with
    ``{message, final_cost, transaction_id}``; 402 ``{error, required}``; 403
    ``{error, code}`` over the plan; 409 while the clip, its project or a render
    reservation of it is open, or while the project waits for its review.
    """

    workspace_actions = {'POST': 'clip.edit'}

    def post(self, request, clip_id):
        clip = self.get_clip(request, clip_id)
        started = _start_paid_render(
            request, clip.project_id, lambda project: [clip],
            lambda project, clips: f"Render de clip: {clips[0].title}",
        )
        if isinstance(started, Response):
            return started
        _project, _clips, reservation = started
        return _paid_response(reservation)


class ClipRetryView(_WorkspaceScoped):
    """
    ``POST clips/{id}/retry/``: renders a failed clip again (D3). Its share of
    the render was returned when it failed (the settle charges only what was
    delivered), so the retry reserves its render like ``render/``: the clip is
    paid once in all. 202 with the clip plus ``final_cost`` and
    ``transaction_id``; 409 when it is not failed or its project is busy. A
    clip that a render already took or waits for (the second click of a
    double click) is ``clip_rendering``, never ``not_failed``.
    """

    workspace_actions = {'POST': 'clip.edit'}

    @extend_schema(request=None, responses={
        202: RetryClipResponseSerializer,
        400: OpenApiResponse(description='El clip dura más de lo que un render termina: `{ error }`.'),
        402: OpenApiResponse(description='Saldo insuficiente: `{ error, required }`.'),
        403: OpenApiResponse(description='El plan no permite la resolución o la duración: `{ error, code }`.'),
        409: OpenApiResponse(description=(
            '`{ error, code }`: `clip_rendering` (el clip ya está en un render, como el segundo click de un doble '
            'click), `not_failed`, `project_rendering`, `project_processing`, `awaiting_approval`, '
            '`render_unsettled` o `posts_pending`.'
        )),
    })
    def post(self, request, clip_id):
        from .tasks.ingestion import render_queued_rule

        clip = self.get_clip(request, clip_id)

        def pick(project):
            current = VideoClip.objects.filter(pk=clip.pk).values_list('status', flat=True).first()
            if current != ClipStatus.FAILED:
                # Before "not failed": the first click put it back to DRAFT
                # for its render, which may have taken it already.
                if current == ClipStatus.RENDERING or (
                    current == ClipStatus.DRAFT and render_queued_rule(project)(clip.pk)
                ):
                    return _error(409, CLIP_RENDERING, 'clip_rendering')
                return _error(409, "El clip no está en error.", 'not_failed')
            return [clip]

        started = _start_paid_render(
            request, clip.project_id, pick, lambda project, clips: f"Reintento de clip: {clips[0].title}",
        )
        if isinstance(started, Response):
            return started
        _project, _clips, reservation = started
        fresh = VideoClip.objects.get(pk=clip.pk)
        return _paid_response(reservation, VideoClipSerializer(fresh, context={'request': request}).data)


# --- Project ------------------------------------------------------------------

class ProjectRerenderView(_WorkspaceScoped):
    """
    ``POST projects/{id}/rerender/``: renders every clip of the project again
    with the style in the body (RerenderRequest), paid by ``render_cost`` of
    their seconds. A whole video (single_edit) is its one clip; a clips
    project, the clips it delivered or failed (never a suggested DRAFT). The
    style is validated like the project's PATCH and saved in the same
    transaction as the reservation. 202 ``{message, final_cost,
    transaction_id}``; 402, 403 and 409 as ``clips/{id}/render/``.

    The brand kit (RERENDER_SAVED_FIELDS) is saved with the style and never
    changes the price: ``render_cost`` reads the seconds and the resolution.
    A kit whose font, subtitle colors or logo differ from what the project
    draws now is a change of style, rendered and charged like any other.
    Sent with nothing the render reads changing (the kit's applied parts
    included), and with every delivered file already drawn with that kit, it
    is a 400 ``{error, code: brand_kit_not_rendered}`` before anything is
    reserved: that render would give the same video. An empty
    body is still a render of the same style (a whole video that failed, for
    one).
    """

    workspace_actions = {'POST': 'project.review'}

    @staticmethod
    def _a_clip_lacks_the_kit(project, wanted):
        """
        True when a delivered file was not drawn with the kit of ``wanted`` (a render_style()):
        rendered before any render drew a kit (no style of its own, or one without the kit's
        fields), with another kit, or with a font or logo that could not be read. Rendering
        the same kit then gives another video, so it is not refused as «no cambia nada».
        """
        blank = VideoProject.kit_render_style(None)
        target = VideoProject.effective_render_style(wanted)
        delivered = VideoClip.objects.filter(project_id=project.pk, status__in=_DELIVERED).exclude(
            s3_object_key__isnull=True).exclude(s3_object_key='')
        for rendered in delivered.values_list('rendered_style', flat=True):
            had = rendered if isinstance(rendered, dict) else {}
            drawn = {**wanted, **{name: had.get(name, blank[name]) for name in VideoProject.KIT_STYLE_FIELDS}}
            if VideoProject.effective_render_style(drawn) != target:
                return True
        return False

    def post(self, request, pk):
        project = self.get_project(request, pk)
        raw = request.data if isinstance(request.data, dict) else {}
        accepted = (*RERENDER_FIELDS, *RERENDER_SAVED_FIELDS)
        style_data = {key: raw[key] for key in accepted if key in raw}
        validator = VideoProjectSerializer(
            project, data=style_data, partial=True, context={'workspace': project.workspace, 'request': request},
        )
        validator.is_valid(raise_exception=True)
        style = {key: value for key, value in validator.validated_data.items() if key in accepted}
        # As the render reads them (VideoProject.render_style_value): #ff2d55 for #FF2D55 is no change.
        current = project.render_style()
        rendered_changes = [
            key for key in RERENDER_FIELDS
            if key in style and VideoProject.render_style_value(key, style[key]) != current[key]
        ]
        if 'brand_kit' in style and not rendered_changes:
            # The kit alone: a change only when the video would differ (its font, colors or logo,
            # as this project draws them: no subtitle look without subtitles, no text color over
            # one the person chose).
            wanted = project.render_style(style)
            if VideoProject.effective_render_style(wanted) != VideoProject.effective_render_style(current) or (
                self._a_clip_lacks_the_kit(project, wanted)
            ):
                rendered_changes.append('brand_kit')
        if (
            any(key in style for key in RERENDER_SAVED_FIELDS) and not rendered_changes
            # While it renders, a second click is the 409 of any render (_start_paid_render:
            # `clip_rendering` or `project_rendering`), not
            # «no cuesta tokens» seconds after the first one reserved them.
            and project.status != Status.RENDERING
        ):
            # Also over clips whose style is outdated: this kit changes nothing of it, and a
            # rerender without a body is the one that applies the saved style.
            return _error(400, BRAND_KIT_NOT_RENDERED, 'brand_kit_not_rendered')

        def pick(locked):
            from .services.project_summary import rerender_clips

            # A whole video is its one clip; a clips project, what it delivered or failed and the
            # drafts a render paid for and never delivered (rerender_clips: also what the project's
            # `rerender` field tells the web, so its estimate is this reservation).
            clips = rerender_clips(
                locked, VideoClip.objects.filter(project_id=locked.pk).order_by('start_time', 'created_at'),
            )
            if not clips:
                return _error(409, "El proyecto no tiene clips para renderizar.", 'no_clips')
            return clips

        started = _start_paid_render(
            request, project.pk, pick, lambda locked, clips: f"Render con otro estilo: {locked.title}", style=style,
            whole_project=True,
        )
        if isinstance(started, Response):
            return started
        _project, _clips, reservation = started
        return _paid_response(reservation)


class RenderStopResponseSerializer(serializers.Serializer):
    """Body of ``POST projects/{id}/render/stop/``, for the OpenAPI schema."""

    message = serializers.CharField(read_only=True)
    stopped = serializers.IntegerField(read_only=True, help_text='Clips que estaban en cola y ya no se renderizan.')
    finishing = serializers.IntegerField(read_only=True, help_text='Clips que ya se estaban renderizando: terminan y se cobran.')
    refunded = serializers.DecimalField(
        max_digits=20, decimal_places=10, coerce_to_string=False, read_only=True,
        help_text='Tokens que ya volvieron al saldo.',
    )
    refund_pending = serializers.DecimalField(
        max_digits=20, decimal_places=10, coerce_to_string=False, read_only=True,
        help_text='Estimado de lo que vuelve cuando terminen los clips que se están renderizando.',
    )
    project_status = serializers.CharField(read_only=True)


NOT_RENDERING = "El proyecto no se está renderizando."
WHOLE_VIDEO_FIRST_RENDER = "El primer render del video completo no se puede detener: ya está pago con la creación del proyecto."


class ProjectRenderStopView(_WorkspaceScoped):
    """
    ``POST projects/{id}/render/stop/``: stops the render the project is in.

    Under the project row lock, with the rows of its clips locked:

    - A clip still in the queue (DRAFT with no owner, waiting for a render
      that pays for it: ``render_queued_rule``) goes to FAILED, the state no
      delivery ever claims (``_claim_clip_for_render``): its message, if it
      is still in the broker, renders nothing. Nothing is revoked (the task
      ids are not kept): the worker reads the row and skips it.
    - A clip already RENDERING is left alone: it finishes and is charged, as
      in any render.
    - The stop is written in ``metadata['render_stops']`` (RENDER_STOPS_KEY),
      so the close of the render says it was stopped and not that it failed.

    Race with a worker that starts the clip at the same time: the claim and
    the stop both write the clip under its row lock and only from DRAFT, so
    one of them wins. Claimed first, the clip is one of the ``finishing``;
    stopped first, the claim finds nothing to claim.

    Money: nothing new. The render has one reservation, settled by the
    seconds delivered (``_settle_clip_render_reservation``; the creation of a
    whole video, ``_settle_whole_video_reservation``) when its fan-out closes.
    A stopped clip is never delivered, so its share goes back in that settle,
    once (only a RESERVED transaction is settled): now when nothing is left
    rendering (``refunded``), or when the clips that are rendering finish
    (``refund_pending``, an estimate: the share of the stopped seconds). The
    first render of a whole video is the exception: its creation reservation
    pays the processing and the render together, all or nothing, so it is not
    stopped (409 ``whole_video_first_render``); one rendered again later
    (CLIP_RENDER) is stopped like any other. A
    clip rendered again that the stop took out goes back to the file it had
    (``_restore_rerendered_clips``); one never rendered stays FAILED and is
    rendered again with a retry or «renderizar todo de nuevo».

    200 ``{message, stopped, finishing, refunded, refund_pending,
    project_status}``; 409 ``{error, code}``: ``not_rendering`` when the
    project is not rendering (a second click after everything stopped), or
    ``whole_video_first_render``.
    """

    workspace_actions = {'POST': 'project.review'}

    @extend_schema(request=None, responses={
        200: RenderStopResponseSerializer,
        409: OpenApiResponse(description=(
            '`{ error, code }`: `not_rendering` (el proyecto no se está renderizando) o '
            '`whole_video_first_render` (el primer render de un video completo, pago con su creación, no se detiene).'
        )),
    })
    def post(self, request, pk):
        from decimal import ROUND_HALF_UP, Decimal

        from .services.ai.pipeline_state import PipelineStage
        from .tasks import finalize_project_render
        from .tasks.ingestion import (
            _metadata_with_render_stop, _open_render_reservation, render_queued_rule,
        )

        found = self.get_project(request, pk)
        try:
            with transaction.atomic():
                project = VideoProject.objects.select_for_update(of=('self',)).get(pk=found.pk)
                if project.status != Status.RENDERING or project.pipeline_stage != PipelineStage.RENDER_DISPATCHED:
                    raise _Refused(_error(409, NOT_RENDERING, 'not_rendering'))
                metadata = project.metadata or {}
                waits = render_queued_rule(project)
                # Locked in the order of the paid renders (the project, then its clips): a worker
                # that claims one of these clips now waits for this commit, and one that claimed
                # it first is read here as RENDERING.
                rows = list(
                    VideoClip.objects.select_for_update().filter(
                        project_id=project.pk, status__in=[ClipStatus.DRAFT, ClipStatus.RENDERING],
                    ).order_by('pk')
                )
                paying = _open_render_reservation(project, metadata)
                if paying is not None and paying[1] is None:
                    # The first render of a whole video is paid by its creation, all or nothing
                    # with its one clip: stopping it would give back the processing too (and a
                    # retry would then pay only the render). It is not stopped.
                    raise _Refused(_error(409, WHOLE_VIDEO_FIRST_RENDER, 'whole_video_first_render'))
                # Only under a reservation still RESERVED that pays this render. Without one
                # (an approval from before the clip-by-clip renders, whose drafts are the
                # suggestions of its review) nothing waits for a worker that would charge it.
                queued = [
                    clip for clip in rows
                    if paying is not None and clip.status == ClipStatus.DRAFT
                    and clip.render_claim_token is None and waits(clip.pk)
                ]
                finishing = sum(1 for clip in rows if clip.status == ClipStatus.RENDERING)
                stopped = VideoClip.objects.filter(
                    pk__in=[clip.pk for clip in queued], status=ClipStatus.DRAFT, render_claim_token__isnull=True,
                ).update(status=ClipStatus.FAILED, render_unfinished_starts=0)
                if stopped != len(queued):
                    raise RuntimeError("render stop: a locked clip changed")  # never: the rows are locked
                if queued:
                    VideoProject.objects.filter(pk=project.pk).update(metadata=_metadata_with_render_stop(
                        metadata, paying[0], [clip.pk for clip in queued], request.user.pk,
                    ))
                # Nothing left rendering: closes the render and settles it (what was delivered is
                # charged, the rest goes back). Otherwise the last clip to finish does. In this
                # transaction, under the project's lock: the stop, the close and the settle are
                # saved together or not at all, and a second stop that waited finds the project
                # ended (409), never a render with nothing left to render.
                finalize_project_render(project.pk)
        except _Refused as refused:
            return refused.response
        logger.info(
            "render.stopped project_id=%s stopped=%d finishing=%d", project.pk, stopped, finishing,
        )

        refunded, pending = Decimal('0'), Decimal('0')
        txn = Transaction.objects.filter(pk=paying[0]).first() if paying is not None else None
        if txn is not None and stopped:
            reserved = txn.reserved_amount if txn.reserved_amount is not None else txn.amount
            if txn.status == Transaction.Status.FAILED:
                refunded = reserved
            elif txn.status == Transaction.Status.COMPLETED:
                refunded = max(Decimal('0'), reserved - txn.amount)
            else:
                pending = self._pending(txn, paying[1], metadata, queued)
                pending = pending.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        if not stopped:
            message = (
                "No había clips en cola para detener. Los que ya se están renderizando terminan y se cobran."
                if finishing else "No había clips en cola para detener."
            )
        elif finishing:
            message = "Render detenido. Los clips que ya se estaban renderizando terminan y se cobran."
        else:
            message = "Render detenido."
        return Response({
            "message": message,
            "stopped": stopped,
            "finishing": finishing,
            "refunded": refunded,
            "refund_pending": pending,
            "project_status": VideoProject.objects.values_list('status', flat=True).get(pk=project.pk),
        })

    @staticmethod
    def _pending(txn, paid, metadata, queued):
        """
        What the stopped clips should give back when the render closes: their
        share of the seconds the reservation priced. An estimate: the settle
        charges what the clips still rendering deliver.
        """
        from decimal import Decimal

        try:
            reserved_seconds = float(metadata.get(paid.seconds_key) or 0)
        except (TypeError, ValueError):
            reserved_seconds = 0.0
        if reserved_seconds <= 0:
            return Decimal('0')
        seconds = sum(max(0.0, float(clip.end_time) - float(clip.start_time)) for clip in queued)
        return Decimal(txn.amount) * Decimal(str(min(1.0, seconds / reserved_seconds)))


class ProjectRedispatchView(_WorkspaceScoped):
    """
    ``POST projects/{id}/redispatch/``: queues the pipeline of a failed project
    again; it resumes from its last finished stage (``_run_ingestion``, the
    same as the admin's re-dispatch). Owner and admin only.

    Money: what a failed project paid for was returned when it failed. If the
    work left needs it again (a stage before the clips are selected, or a whole
    video, whose creation pays its render), the same amount is reserved again
    in ``metadata['reservation_id']`` before queueing (402 without balance), and
    the pipeline settles it as at creation. A reservation still RESERVED is
    reused. A project with its clips selected resumes free: its render pays
    itself (the auto-render reserves again; a review waits for its approval).
    409 when it is not failed, its content was blocked by moderation
    (UnsafeContentError), its ingestion was never queued at creation, its link
    is longer than the app processes (LinkTooLongForAppError), its clips
    render one by one (their render was settled: each is retried from Clips)
    or its whole video was rendered already (``rerender/``). If the broker
    refuses the message, what was reserved goes back with REDISPATCH_NOT_QUEUED
    (503), which the pipeline never resumes until another re-dispatch pays.
    Each request stores a new chain (tasks/ingestion.py, INGESTION_CHAIN_KEY)
    and sends it with its message: only that message reopens the project, so
    the first of a double click, or an older copy that was only delayed, runs
    nothing.
    """

    workspace_actions = {'POST': 'members.manage'}

    def post(self, request, pk):
        from .tasks import process_initial_ingestion
        from .tasks.ingestion import INGESTION_CHAIN_KEY, REDISPATCH_NOT_QUEUED, new_ingestion_chain

        project = self.get_project(request, pk)
        reservation = None
        # Only this request's message reopens the project: a copy of an older
        # one that was only delayed runs nothing (tasks/ingestion.py,
        # INGESTION_CHAIN_KEY), and neither does the first of a double click.
        chain = new_ingestion_chain()
        try:
            with transaction.atomic():
                # Only the project's row, as in _start_paid_render: never the workspace's after it.
                project = VideoProject.objects.select_for_update(of=('self',)).select_related('workspace').get(pk=project.pk)
                if project.status != Status.FAILED or project.pipeline_stage != VideoProject.PipelineStage.FAILED:
                    raise _Refused(_error(409, "El proyecto ya está en curso o terminó.", 'not_failed'))
                amount = self._amount_to_reserve(project)
                metadata = dict(project.metadata or {})
                previous_chain = metadata.get(INGESTION_CHAIN_KEY)
                updates = {}
                if project.pipeline_error_code == REDISPATCH_NOT_QUEUED:
                    # A re-dispatch refunded before: this one queues it, so
                    # the pipeline must not skip it any more.
                    updates['pipeline_error_code'] = metadata.pop(REDISPATCH_PREVIOUS_CODE_KEY, '') or ''
                if amount is not None:
                    reservation = _reserve(
                        project, amount, request.user, f"Procesamiento: {project.title}", Transaction.Category.PROJECT,
                    )
                    metadata[REPLACED_RESERVATIONS_KEY] = _replaced(metadata, 'reservation_id')
                    metadata['reservation_id'] = str(reservation.id)
                metadata[INGESTION_CHAIN_KEY] = chain
                VideoProject.objects.filter(pk=project.pk).update(metadata=metadata, **updates)
        except _Refused as refused:
            return refused.response

        try:
            process_initial_ingestion.delay(str(project.pk), chain=chain)
        except Exception as exc:
            logger.error("pipeline.redispatch_not_queued project_id=%s error=%s", project.pk, type(exc).__name__)
            if reservation is None:
                # Nothing was reserved: an earlier re-dispatch (a double
                # click) reserved it and its message may be queued. Its chain
                # goes back, or that message would run nothing either.
                self._restore_chain(project.pk, chain, previous_chain)
                return _error(503, "No pudimos volver a procesar el proyecto. Probá de nuevo en unos minutos.")
            if self._give_back(project.pk, reservation):
                return _error(503, "No pudimos volver a procesar el proyecto. Probá de nuevo en unos minutos.")
            # The message got through after all: the pipeline already took
            # the project, and the reservation pays for that run.
        logger.info("pipeline.redispatch_requested project_id=%s reserved=%s", project.pk, reservation is not None)
        project.refresh_from_db()
        data = VideoProjectSerializer(project, context={'request': request}).data
        if reservation is not None:
            data['cost_details'] = {"tokens_reserved": reservation.amount, "transaction_id": reservation.id}
        return Response(data, status=status.HTTP_202_ACCEPTED)

    @staticmethod
    def _amount_to_reserve(project):
        """
        The amount to reserve again (the creation's), None when nothing is
        needed, or ``_Refused`` with the 409 of a project that cannot resume.
        """
        from .services.ai.pipeline_state import STAGE_ORDER, PipelineStage, last_completed_stage
        from .tasks.ingestion import APPROVED_RENDER, CLIP_RENDER, _is_whole_video, _paid_clip_renders

        if project.pipeline_error_code in MODERATION_CODES:
            raise _Refused(_error(
                409, "El contenido no pasó la moderación: no se puede volver a procesar. Si creés que es un error, escribinos.",
                'moderation_blocked',
            ))
        if project.pipeline_error_code == INGESTION_NOT_QUEUED:
            # Refunded at creation and never resumed by the pipeline.
            raise _Refused(_error(
                409, "Este proyecto no llegó a procesarse y se devolvió lo reservado: creá uno nuevo.", 'not_queued',
            ))
        if project.pipeline_error_code == LINK_TOO_LONG_FOR_APP:
            # Reserving again would only fail and refund it again.
            raise _Refused(_error(409, (
                "El video del link dura más de lo que podemos procesar, con cualquier plan: no se puede volver "
                "a procesar. Creá un proyecto con un video más corto."
            ), 'duration_app'))
        metadata = project.metadata or {}
        resume = last_completed_stage(project)
        whole = _is_whole_video(project)
        before_clips = STAGE_ORDER.index(resume) < STAGE_ORDER.index(PipelineStage.CLIPS_SELECTED)
        if not whole and not before_clips:
            per_clip = [paid for paid in _paid_clip_renders(metadata) if paid in (APPROVED_RENDER, CLIP_RENDER)]
            reserved = Transaction.objects.filter(
                pk__in=[metadata[paid.reservation_key] for paid in per_clip], status=Transaction.Status.RESERVED,
            ).exists()
            if resume == PipelineStage.RENDER_DISPATCHED and per_clip and not reserved:
                # A resume would only fail its clips as unpaid.
                raise _Refused(_error(
                    409, "El render de estos clips ya se liquidó: reintentá cada clip desde Clips.", 'render_settled',
                ))
            return None  # the ingestion was paid; the render pays itself
        if whole and VideoClip.objects.filter(
            project_id=project.pk, status__in=[*_DELIVERED, ClipStatus.FAILED],
        ).exists():
            raise _Refused(_error(
                409, "Este video ya se renderizó: para hacerlo de nuevo, usá «Volver a renderizar».", 'use_rerender',
            ))
        creation = None
        if metadata.get('reservation_id'):
            creation = Transaction.objects.filter(pk=metadata['reservation_id']).first()
        if creation is None:
            raise _Refused(_error(409, "Este proyecto no se puede volver a procesar: creá uno nuevo.", 'no_reservation'))
        if creation.status != Transaction.Status.FAILED:
            return None  # still reserved (it pays the resume) or already charged
        return creation.amount

    @staticmethod
    def _restore_chain(project_id, chain, previous):
        """
        Puts back the chain this request replaced, only while the project is
        still failed and its own chain is still the stored one (compare-and-set
        under the row lock, the rule of ``_give_back``): if its message got
        through after all and a worker reopened the project, that run keeps
        its chain. Never raises: at worst nothing runs until the next
        re-dispatch.
        """
        from .tasks.ingestion import INGESTION_CHAIN_KEY

        try:
            with transaction.atomic():
                project = VideoProject.objects.select_for_update().get(pk=project_id)
                if project.pipeline_stage != VideoProject.PipelineStage.FAILED:
                    logger.warning("pipeline.redispatch_chain_kept project_id=%s reason=resumed", project_id)
                    return
                metadata = dict(project.metadata or {})
                if metadata.get(INGESTION_CHAIN_KEY) != chain:
                    return
                if previous:
                    metadata[INGESTION_CHAIN_KEY] = previous
                else:
                    metadata.pop(INGESTION_CHAIN_KEY, None)
                VideoProject.objects.filter(pk=project_id).update(metadata=metadata)
        except Exception as exc:
            logger.error(
                "pipeline.redispatch_chain_not_restored project_id=%s error=%s", project_id, type(exc).__name__,
            )

    @staticmethod
    def _give_back(project_id, reservation):
        """
        The pipeline could not be queued: its new reservation goes back, in one
        transaction with REDISPATCH_NOT_QUEUED (the error code it replaces kept
        in metadata), so a late copy of the message never runs it for free
        (``_run_ingestion``). Under the row lock that the pipeline's reopen
        takes: if the message got through and the pipeline already reopened the
        project, the reservation pays for that run and stays. Returns whether
        it gave it back. A refund that fails leaves it RESERVED for the
        pipeline or settle_stale_reservations.
        """
        from .tasks.ingestion import REDISPATCH_NOT_QUEUED

        try:
            with transaction.atomic():
                project = VideoProject.objects.select_for_update().get(pk=project_id)
                if project.pipeline_stage != VideoProject.PipelineStage.FAILED:
                    logger.warning("pipeline.redispatch_refund_skipped project_id=%s reason=resumed", project_id)
                    return False
                wallet_service.rollback_reservation(reservation.id)
                metadata = dict(project.metadata or {})
                if project.pipeline_error_code != REDISPATCH_NOT_QUEUED:
                    metadata[REDISPATCH_PREVIOUS_CODE_KEY] = project.pipeline_error_code
                VideoProject.objects.filter(pk=project_id).update(
                    pipeline_error_code=REDISPATCH_NOT_QUEUED, metadata=metadata,
                )
        except Exception as exc:
            logger.error(
                "pipeline.redispatch_refund_failed transaction_id=%s error=%s", reservation.id, type(exc).__name__,
            )
        return True
