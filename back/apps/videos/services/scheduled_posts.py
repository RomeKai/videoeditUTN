"""
Writes of the scheduled posts API (gap 8 of documents/producto/mapa-de-pantallas.md;
contract front/src/api/contracts/social.ts): create one post or a batch, edit,
cancel, retry, and ask the AI for a new text.

None of them talks to a social network. A post that has to go out is left
SCHEDULED with its `publish_at` (now, for "publish now"), and
dispatch_scheduled_posts_batch queues it, as it does with every scheduled post.
Celery Beat runs it every 5 minutes; a write that leaves a post due now also
asks for one run after its commit (dispatch_if_due), so "publish now" does not
wait for the beat. Publishing stays in tasks/social.py.

Races with the publisher. The dispatcher and upload_to_social_network change a
post under its row lock (`select_for_update`) and check its status again. Every
write here takes the same lock and decides on the status it reads under it, so
a post the dispatcher or the worker took a moment ago is never edited, deleted
or queued twice:

- Edit (PATCH): only DRAFT and SCHEDULED. A QUEUED post already has its
  publishing task in the broker, with the old time, so it is not changed.
- Cancel: deletes DRAFT, SCHEDULED, QUEUED and FAILED. A QUEUED post's task
  then finds no post and ends ("Post Deleted"). PROCESSING and PUBLISHED are
  409.
- Retry: FAILED, or PROCESSING stuck for POST_STUCK_AFTER with the
  publishing lock free. It goes back to SCHEDULED for now, so the dispatcher
  queues it: a second retry finds it SCHEDULED (or QUEUED) and is a 409.
- Dispatch after the commit: the request only asks for a run of the
  dispatcher, which locks and checks each post again like the beat's run. Two
  runs at once (two requests, or a request and the beat) queue a post once.

Lock order: project, clip, post (the same as the renders in views_clips), and
only the post for the writes that do not need the clip. The AI text budget of
a workspace is counted under an advisory lock of its own (lock_ai_budget), never
under the workspace's row: a paid render or a re-dispatch locks a project and
then its workspace, and deleting a workspace locks its projects and then the
workspace, so nothing may lock the workspace's row and then a project.
"""
import hashlib
import json
import logging
import uuid
import zlib
from datetime import timedelta
from math import ceil, floor

from django.conf import settings
from django.core.cache import cache, caches
from django.db import IntegrityError, connection, transaction
from django.db.models import F, Q
from django.db.models.functions import Now
from django.utils import timezone

from apps.videos.models import AIUsageRecord, PostIdempotencyKey, ScheduledPost, VideoClip, VideoProject

logger = logging.getLogger(__name__)

Status = ScheduledPost.Status
Platform = ScheduledPost.Platform

NETWORK = {
    Platform.TIKTOK: 'TikTok',
    Platform.INSTAGRAM_REELS: 'Instagram Reels',
    Platform.YOUTUBE_SHORTS: 'YouTube Shorts',
}
# The most hashtags each network takes (YouTube ignores every hashtag past 15).
HASHTAGS_MAX = {Platform.TIKTOK: 30, Platform.INSTAGRAM_REELS: 30, Platform.YOUTUBE_SHORTS: 15}
# The longest video each network takes for these formats (Ayrshare's media guidelines: TikTok
# 10 min through its API, Instagram Reels 15 min, YouTube Shorts 3 min).
MAX_DURATION_SECONDS = {Platform.TIKTOK: 600, Platform.INSTAGRAM_REELS: 900, Platform.YOUTUBE_SHORTS: 180}
# A saved trim this close to the rendered one is the same cut (render_outdated): float noise of the
# JSON round trip, far under a frame.
TRIM_TOLERANCE = 0.001
# A `publish_at` this close to now is "now": the clocks of the browser and the server differ a little.
NOW_TOLERANCE = timedelta(seconds=60)
BULK_MAX = 60
# Successful answers of an Idempotency-Key are kept at least this long (contract `social.createPost`).
IDEMPOTENCY_TTL = timedelta(hours=24)
IDEMPOTENCY_KEY_MAX = 255
IDEMPOTENCY_HEADER = 'Idempotency-Key'

# A PROCESSING post is stuck, and may be retried or cancelled, when its last
# attempt started (`updated_at`, written by upload_to_social_network when it sets
# PROCESSING) longer ago than this, and no worker holds its publishing lock
# (publish_lock_held). An attempt holds that lock for at most the slowest
# provider answer plus 300 s (apps.integrations.social.PUBLISH_LOCK_TTL_SECONDS,
# 600 s), so 15 min leaves room for a slow one.
POST_STUCK_AFTER = timedelta(minutes=15)
# Between two attempts the worker writes `error_log` "Retry n: ..." with an
# update() (`updated_at` does not move), drops the lock, and its retry waits for
# a free worker slot: the countdown (60, 120, 240 s) is only a minimum, and
# renders can hold every slot for hours. That post is a delivery on its way. It
# counts as stuck only once the broker would have delivered its retry again
# (CELERY_BROKER_TRANSPORT_OPTIONS['visibility_timeout']) plus the longest countdown,
# which the worker never exceeds (not even when the provider asks to wait longer).
PENDING_RETRY_PREFIX = 'Retry '
LONGEST_RETRY_COUNTDOWN = timedelta(seconds=240)

# Statuses
EDITABLE = (Status.DRAFT, Status.SCHEDULED)
# Posts that count as "published in that network" for the crossposting limit.
LIVE = (Status.SCHEDULED, Status.QUEUED, Status.PROCESSING, Status.PUBLISHED)
DELIVERABLE_CLIP = (VideoClip.Status.COMPLETED, VideoClip.Status.PUBLISHED)

# Messages (Spanish, voseo: the web app shows them as they come).
CLIP_MISSING = "El clip no existe."
CLIP_NOT_RENDERED = "El clip todavía no está renderizado."
# The editor's own words: its footer says «El recorte guardado todavía no se renderizó» after «Guardar»,
# and its button is «Volver a renderizar». The video that would go out is the old cut.
CLIP_RENDER_OUTDATED = "El recorte guardado de este clip todavía no se renderizó. Volvé a renderizarlo para publicarlo."
CLIP_RENDER_OUTDATED_CODE = 'clip_render_outdated'
DATE_PAST = "La fecha ya pasó."
SCHEDULING_DENIED = "Tu plan no incluye programar publicaciones: publicala ahora o cambiá de plan."
CROSSPOSTING_DENIED = "Tu plan permite publicar cada clip en una sola red. Para publicarlo en varias, cambiá de plan."
ACCOUNT_NOT_CONNECTED = "La cuenta de {network} no está conectada. Conectala para publicar."
ACCOUNT_EXPIRED = "La cuenta de {network} está vencida. Reconectala para publicar."
SEO_NOT_INCLUDED = "Este proyecto no tiene el texto con IA."
DUPLICATE_PAIR = "La misma publicación (clip y red) está dos veces."
BULK_SIZE = f"Mandá entre 1 y {BULK_MAX} publicaciones."
KEY_REUSED = "Esa clave ya se usó para otro pedido."
KEY_GONE = "Ese pedido ya se hizo y sus publicaciones ya no existen."
KEY_TOO_LONG = f"{IDEMPOTENCY_HEADER} admite hasta {IDEMPOTENCY_KEY_MAX} caracteres."
NOT_FOUND = "No encontramos esa publicación."
SEO_LIMITED = (
    "Este espacio pidió muchos textos con IA en la última hora. Escribilo vos, o regeneralo en un rato."
)
# Error code a post keeps when its AI text was not asked for because of the limit (seo_status "failed").
SEO_LIMITED_CODE = 'seo_rate_limited'
# Shown as it comes by every screen that sends a post (the panel asks its own question before it).
TEXT_MISSING = "No pudimos generar el texto con IA y esta publicación no tiene texto: escribilo o regeneralo."
TEXT_MISSING_CODE = 'post_text_missing'
# Codes of an AI text that never came, with the `seo_` prefix the API reads as `seo_status: "failed"`
# (and a later text clears): the broker did not take its task (signals.queue_post_seo), or its request
# outlived seo_request_window(), its message lost (fail_lost_ai_texts).
SEO_DISPATCH_FAILED_CODE = 'seo_dispatch_failed'
SEO_REQUEST_EXPIRED_CODE = 'seo_request_expired'
# A failed post of a project with the AI text, retried with no text and none on its way (retry_post).
SEO_TEXT_MISSING_CODE = 'seo_text_missing'
LOCK_UNKNOWN = "No pudimos comprobar si la publicación sigue saliendo. Probá de nuevo en unos minutos."

_CONFLICTS = {
    # (action, status) -> (code, message)
    'edit': {
        Status.QUEUED: ('post_in_flight', "La publicación ya está en cola: no se puede cambiar."),
        Status.PROCESSING: ('post_in_flight', "La publicación se está publicando: no se puede cambiar."),
        Status.PUBLISHED: ('post_published', "La publicación ya salió: no se puede cambiar."),
        Status.FAILED: ('post_failed', "La publicación falló: reintentala o cancelala."),
    },
    'cancel': {
        Status.PROCESSING: (
            'post_in_flight',
            "La publicación se está publicando: ya no se puede cancelar. Si en unos minutos sigue igual, vas a poder cancelarla.",
        ),
        Status.PUBLISHED: ('post_published', "La publicación ya salió: no se puede cancelar."),
    },
    'retry': {
        Status.DRAFT: ('post_not_failed', "La publicación no está en error: no hay nada que reintentar."),
        Status.SCHEDULED: ('post_not_failed', "La publicación no está en error: no hay nada que reintentar."),
        Status.QUEUED: ('post_not_failed', "La publicación no está en error: no hay nada que reintentar."),
        Status.PROCESSING: (
            'post_in_flight',
            "La publicación se está publicando. Si en unos minutos sigue igual, vas a poder reintentarla.",
        ),
        Status.PUBLISHED: ('post_published', "La publicación ya salió: no hay nada que reintentar."),
    },
    'seo': {
        Status.QUEUED: ('post_in_flight', "La publicación ya está saliendo: su texto no cambia."),
        Status.PROCESSING: ('post_in_flight', "La publicación ya está saliendo: su texto no cambia."),
        Status.PUBLISHED: ('post_published', "La publicación ya salió: su texto no cambia."),
    },
}


class PostRefused(Exception):
    """Ends the request (and its transaction) with ``status`` and ``body``."""

    def __init__(self, status, body):
        super().__init__(status)
        self.status = status
        self.body = body

    @classmethod
    def error(cls, status, message, code=None):
        body = {'error': message}
        if code:
            body['code'] = code
        return cls(status, body)

    @classmethod
    def invalid(cls, field, message, index=None):
        body = {field: [message]}
        if index is not None:
            body['index'] = index
        return cls(400, body)


def _conflict(action, status):
    code, message = _CONFLICTS[action][status]
    return PostRefused.error(409, message, code)


# --- Reads the serializer and the views share ---

def seo_request_window():
    """
    How long an AI text asked for by the API counts as on its way. Longer than
    the longest capacity wait plus the task's retries; process_video_seo clears
    the request as soon as it stores the text or fails, so this only matters
    when its message was lost.
    """
    return timedelta(seconds=settings.AI_CAPACITY_MAX_WAIT_SECONDS) + timedelta(minutes=15)


def seo_request_pending(post, now=None):
    requested = post.seo_requested_at
    if requested is None:
        return False
    return requested > (now or timezone.now()) - seo_request_window()


def seo_request_expired(post, now=None):
    """The AI text was asked for longer ago than seo_request_window() and never answered: its message was lost."""
    requested = post.seo_requested_at
    return requested is not None and requested <= (now or timezone.now()) - seo_request_window()


def has_text(post):
    """
    What goes out has some text: a caption or hashtags, the user's or the AI's (caption_to_publish,
    hashtags_to_publish). The one rule of "a post with text" for the API (_check_has_text) and for
    the AI text's failure (tasks/social._fail_seo_post, with HAS_TEXT).
    """
    return bool(post.caption_to_publish() or post.hashtags_to_publish())


# has_text as a filter, for the writers that decide in an UPDATE. A part the user emptied over the
# AI's (`*_cleared`) does not fall back to it.
HAS_TEXT = (
    Q(caption__gt='') | (Q(caption_cleared=False) & Q(generated_caption__gt='')) | ~Q(hashtags=[])
    | (Q(hashtags_cleared=False) & Q(generated_hashtags__isnull=False) & ~Q(generated_hashtags=[]))
)


def ai_text_failed(post, now=None):
    """
    The post's AI text failed (`seo_status: "failed"`): a code of SEO in `error_log`, the limit's
    included, or a request that outlived its window with no earlier text to keep.
    """
    from apps.videos.serializers_social import _seo_error_code

    if _seo_error_code(post):
        return True
    return seo_request_expired(post, now) and not (post.generated_caption and post.generated_hashtags is not None)


def waits_for_ai_text(post, now=None):
    """
    A post whose AI text is on its way (seo_request_pending) and will take the place of its caption
    does not go out yet: it has no caption of its own, or its caption is older than the request
    (`text_edited_at` missing or before `seo_requested_at`: a «Regenerar» replaces it, the rule of
    tasks/social._generate_post_metadata). Sent now it would go out with no text (or the old one),
    and the text that lands later would be thrown away: process_video_seo never changes a post that
    is QUEUED or later (_SEO_FROZEN_STATUSES). The dispatcher leaves it SCHEDULED
    (waiting_for_ai_text) until the text lands or its request ends (dispatch_after_ai_text). A
    request that passes seo_request_window() (its message was lost) is a failure of the text
    (fail_lost_ai_texts), never a reason to send the post empty.

    A caption the user saved with the request or after it (create_posts stamps `text_edited_at`
    with the request; a PATCH after it) does not wait: the AI can only add the hashtags, and the post
    goes out with what it has when the dispatcher queues it. Once QUEUED that text is final, so what
    goes out is what the API showed for the queued post. A caption the user emptied over the AI's
    (`caption_cleared`) is theirs too: the AI's never takes its place.
    """
    if not seo_request_pending(post, now):
        return False
    edited = post.text_edited_at
    return not has_own_caption(post) or edited is None or edited < post.seo_requested_at


def has_own_caption(post):
    """The caption that goes out is the user's: written, or emptied over the AI's (`caption_cleared`)."""
    return bool(post.caption) or post.caption_cleared


def waiting_for_ai_text(now):
    """waits_for_ai_text as a filter, for the dispatcher's queries."""
    return Q(seo_requested_at__gt=now - seo_request_window()) & (
        Q(caption='', caption_cleared=False) | Q(text_edited_at__isnull=True)
        | Q(text_edited_at__lt=F('seo_requested_at'))
    )


def ai_text_hold():
    """
    How close to its time a post with an AI text on its way is queued all the same
    (POST_AI_TEXT_HOLD_MINUTES, 30 by default). The dispatcher shares its worker with ingestion and
    renders: this is the slack it has to get a turn before the post's time, so the post is queued
    early and goes out at its exact ETA. Without the hold that slack was up to an hour; ten minutes
    were too few (review of #218: a busy worker queued the post after its time).
    """
    return timedelta(minutes=max(0, settings.POST_AI_TEXT_HOLD_MINUTES))


def holding_for_ai_text(now):
    """
    A filter for the dispatcher: posts it leaves SCHEDULED for a later run although they are inside
    its window (the next hour), because an AI text is on its way (seo_request_pending) and their time
    is more than ai_text_hold() away. Queued now, their text would be final an hour early, and the
    hashtags the AI adds to a caption of the user's would be thrown away (the #212 review). Unlike
    waiting_for_ai_text this never delays a post: within ai_text_hold() of its time (or past it) it is
    queued with what it has, with its exact ETA, as before. Until then it stays editable, and the API shows `pending`.
    """
    return Q(seo_requested_at__gt=now - seo_request_window(), publish_at__gt=now + ai_text_hold())


def publish_lock_key(post_id):
    """The lock upload_to_social_network holds while it sends the post (tasks/social.py)."""
    return f"lock_post_publish_{post_id}"


def publish_lock_held(post_id):
    """Whether a worker holds the publishing lock of the post. Raises if the cache does not answer."""
    return caches['locks'].get(publish_lock_key(post_id)) is not None


def stuck_after(post):
    """How long a PROCESSING post waits before it counts as stuck (see POST_STUCK_AFTER)."""
    if (post.error_log or '').startswith(PENDING_RETRY_PREFIX):
        visibility = settings.CELERY_BROKER_TRANSPORT_OPTIONS.get('visibility_timeout', 3600)
        return timedelta(seconds=visibility) + LONGEST_RETRY_COUNTDOWN
    return POST_STUCK_AFTER


def is_stuck(post, now=None):
    return post.status == Status.PROCESSING and post.updated_at < (now or timezone.now()) - stuck_after(post)


def _check_stuck(post, now, action):
    """A PROCESSING post may be retried or cancelled only once it is stuck and no worker holds it: 409 otherwise."""
    if not is_stuck(post, now):
        raise _conflict(action, post.status)
    try:
        held = publish_lock_held(post.pk)
    except Exception as exc:
        logger.warning("posts.lock_unknown post_id=%s action=%s error=%s", post.pk, action, type(exc).__name__)
        raise PostRefused.error(409, LOCK_UNKNOWN, 'post_lock_unavailable')
    if held:
        raise _conflict(action, post.status)


# --- Checks ---

def composed_length(caption, hashtags):
    from apps.videos.services.seo_engine import compose_caption

    return len(compose_caption(caption, hashtags))


def check_text(platform, caption, hashtags, index=None):
    """What goes out (the caption, a blank line and the hashtags) within the network's limits."""
    from apps.videos.services.seo_engine import caption_limit

    limit = caption_limit(platform)
    if composed_length(caption, hashtags) > limit:
        raise PostRefused.invalid(
            'caption', f"El texto supera el límite de {NETWORK[platform]} ({limit} caracteres).", index,
        )
    if len(hashtags) > HASHTAGS_MAX[platform]:
        raise PostRefused.invalid(
            'hashtags', f"{NETWORK[platform]} acepta hasta {HASHTAGS_MAX[platform]} hashtags.", index,
        )


def _when(publish_at, now, index=None):
    """(the `publish_at` to store, whether it is later than now): None and "about now" publish now."""
    if publish_at is None:
        return now, False
    if publish_at < now - NOW_TOLERANCE:
        raise PostRefused.invalid('publish_at', DATE_PAST, index)
    return publish_at, publish_at > now + NOW_TOLERANCE


def _check_scheduling(plan):
    """No plan means no plan limits, as in PricingEngine and seo_requested."""
    if plan is not None and not plan.allow_scheduling:
        raise PostRefused.error(403, SCHEDULING_DENIED, 'scheduling')


def _check_crossposting(plan, wanted, exclude=()):
    """
    ``wanted``: {clip_id: {platform, ...}} that will go out. Without
    `allow_crossposting` a clip goes out on one network only, counting its posts
    that are scheduled, queued, publishing or published (drafts and failures
    publish nothing). The caller holds the clip's row lock, so two requests for
    the same clip count one after the other.
    """
    if plan is None or plan.allow_crossposting or not wanted:
        return
    networks = {clip_id: set(platforms) for clip_id, platforms in wanted.items()}
    existing = ScheduledPost.objects.filter(video_clip_id__in=list(networks), status__in=LIVE).exclude(pk__in=exclude)
    for clip_id, platform in existing.values_list('video_clip_id', 'platform'):
        networks[clip_id].add(platform)
    if any(len(platforms) > 1 for platforms in networks.values()):
        raise PostRefused.error(403, CROSSPOSTING_DENIED, 'crossposting')


def _check_account(workspace, platforms):
    """
    Each network of ``platforms`` connected to the workspace's profile at the
    publishing provider, without calling the provider: by what it said the
    last time it was read (apps.integrations.social.accounts.network_status,
    which the networks screen and the publish panel refresh). Without it the
    worker would fail the post at its time. Expired asks to reconnect.
    """
    from apps.integrations.social import AccountStatus
    from apps.integrations.social.accounts import network_status
    from apps.integrations.social.direct import direct_account_connected

    for platform in [platform for platform in Platform.values if platform in platforms]:
        if direct_account_connected(workspace.pk, platform):
            continue
        status = network_status(workspace.pk, platform)
        if status == AccountStatus.EXPIRED:
            raise PostRefused.error(409, ACCOUNT_EXPIRED.format(network=NETWORK[platform]), 'account_not_connected')
        if status != AccountStatus.CONNECTED:
            raise PostRefused.error(409, ACCOUNT_NOT_CONNECTED.format(network=NETWORK[platform]), 'account_not_connected')


def rendered_trim(clip):
    """
    (start, end) of the file that goes out: the trim its render read (VideoClip.rendered_*), or the
    saved trim for a file rendered before those columns.
    """
    if clip.rendered_start_time is None or clip.rendered_end_time is None:
        return clip.start_time, clip.end_time
    return clip.rendered_start_time, clip.rendered_end_time


def render_outdated(clip):
    """
    The trim was saved after the render («Guardar» in the editor does not render): the file is the
    old cut. It does not go out until it is rendered again (CLIP_RENDER_OUTDATED, and the publisher's
    `clip_render_outdated`).
    """
    start, end = rendered_trim(clip)
    return abs(start - clip.start_time) > TRIM_TOLERANCE or abs(end - clip.end_time) > TRIM_TOLERANCE


def _check_clip(clip, index=None):
    if clip.status not in DELIVERABLE_CLIP:
        raise PostRefused.invalid('video_clip', CLIP_NOT_RENDERED, index)
    if render_outdated(clip):
        body = {'video_clip': [CLIP_RENDER_OUTDATED], 'code': CLIP_RENDER_OUTDATED_CODE}
        if index is not None:
            body['index'] = index
        raise PostRefused(400, body)


def overlong_clip_duration(clip, platform):
    """
    La duración en segundos, sin redondear, del recorte que leyó el render (``rendered_trim``), si
    pasa el límite de la red; si no, None.

    No es la duración del archivo: con «Quitar silencios» el archivo dura menos que su recorte.
    Mirar el recorte es conservador: nunca deja pasar un clip más largo que el límite, y puede
    rechazar uno que sin sus pausas hubiera entrado.
    """
    start, end = rendered_trim(clip)
    duration = end - start
    return duration if duration > MAX_DURATION_SECONDS[platform] else None


def _format_duration(seconds):
    # Match formatDuration in front/src/lib/format.ts (half seconds round up).
    hours, remainder = divmod(floor(seconds + 0.5), 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


def _check_duration(clip, platform, index=None):
    duration = overlong_clip_duration(clip, platform)
    if duration is not None:
        limit = _format_duration(MAX_DURATION_SECONDS[platform])
        # Rounded up: over the limit by less than half a second still reads longer than the limit
        # (180.4 s is «3:01», never «3:00 y acepta hasta 3:00»). The same rule as the E1 panel
        # (front/src/features/publicar/publish.ts, checkNetwork).
        raise PostRefused.invalid(
            'video_clip', f"El clip dura {_format_duration(ceil(duration))} y {NETWORK[platform]} acepta hasta {limit}.",
            index,
        )


def _check_tiktok(platform, options, index=None):
    from apps.videos.serializers_social import TIKTOK_PRIVACY_MISSING, tiktok_privacy_refusal

    if platform != Platform.TIKTOK:
        return
    if not options:
        raise PostRefused.invalid('tiktok', TIKTOK_PRIVACY_MISSING, index)
    # A post stored before this environment limited the levels (a draft sent now, a retry).
    refusal = tiktok_privacy_refusal(options.get('privacy_level') if isinstance(options, dict) else None)
    if refusal:
        raise PostRefused.invalid('tiktok', refusal, index)


def _check_has_text(post, allowed, now, index=None):
    """
    A post that goes out after its AI text failed (ai_text_failed) with no text at all (has_text)
    is a 400 `post_text_missing`, unless the request says it may go out that way
    (`allow_empty_text`). Sent anyway it would go out with an empty text that nobody chose. A text
    still on its way is no failure: the post waits for it (waits_for_ai_text). A project without the
    AI text promised none, so its posts are not checked. On YouTube the title is the clip's either way.
    """
    if allowed or has_text(post):
        return
    if seo_request_pending(post, now) or not ai_text_failed(post, now):
        return
    body = {'error': TEXT_MISSING, 'code': TEXT_MISSING_CODE}
    if index is not None:
        body['index'] = index
    raise PostRefused(400, body)


# --- AI text: what it costs ---
#
# Every AI text is one LLM call at the provider, free for the wallet (SEO is charged once, when the
# project is created) and on the same capacity buckets as the ingestion of every workspace. So the API
# asks for as few as it can: none when the post brings its own caption and hashtags, none when the
# same clip already has one for that network (reused), and at most AI_SEO_MAX_PER_WORKSPACE_PER_HOUR
# per workspace, counted under lock_ai_budget. The per-user limits of the views (creating,
# regenerating) come on top.

# A discarded draft's AI text, kept for the next draft of the same clip, network and trim (the E1
# panel creates its drafts again every time it opens).
AI_TEXT_CACHE_TTL = 24 * 3600


def _ai_text_cache_key(clip, platform):
    return f"posts:ai_text:{clip.pk}:{platform}:{clip.start_time}:{clip.end_time}"


def remember_ai_text(post, clip):
    """The AI text of a post that is being deleted, for the next draft of its clip and network."""
    keep_ai_text(clip, post.platform, post.generated_caption, post.generated_hashtags, post.pk)


def keep_ai_text(clip, platform, caption, hashtags, post_id=None):
    """
    Best effort: the cache may be down, and then the next draft generates its text again. Also for
    a text that lands after its draft was discarded (tasks/social._generate_post_metadata).
    """
    if not (caption and hashtags):
        return
    try:
        cache.set(
            _ai_text_cache_key(clip, platform), {'caption': caption, 'hashtags': list(hashtags)}, AI_TEXT_CACHE_TTL,
        )
    except Exception as exc:
        logger.warning("posts.ai_text_not_kept post_id=%s error=%s", post_id, type(exc).__name__)


def reusable_ai_text(clip, platform):
    """(caption, hashtags) the AI already wrote for this clip and network, or None."""
    done = (
        ScheduledPost.objects.filter(video_clip=clip, platform=platform, generated_caption__gt='')
        .exclude(generated_hashtags__isnull=True)
        .order_by('-updated_at').values_list('generated_caption', 'generated_hashtags').first()
    )
    if done:
        return done
    try:
        kept = cache.get(_ai_text_cache_key(clip, platform))
    except Exception:
        kept = None
    if isinstance(kept, dict) and kept.get('caption') and isinstance(kept.get('hashtags'), list):
        return kept['caption'], kept['hashtags']
    return None


def seo_budget(workspace, now):
    """
    How many AI texts the workspace may still ask for this hour: the limit, less
    the requests still on their way (`seo_requested_at` of the last hour) and
    the LLM calls already made for it (its AIUsageRecord rows of stage `seo`,
    one per call, which outlive a deleted post). The caller holds
    lock_ai_budget, so two requests count one after the other.
    """
    since = now - timedelta(hours=1)
    waiting = ScheduledPost.objects.filter(
        video_clip__project__workspace=workspace, seo_requested_at__gte=since,
    ).count()
    made = AIUsageRecord.objects.filter(
        stage=AIUsageRecord.Stage.SEO, role=AIUsageRecord.Role.PRIMARY,
        project__workspace_id=workspace.pk, created_at__gte=since,
    ).count()
    return settings.AI_SEO_MAX_PER_WORKSPACE_PER_HOUR - waiting - made


# Namespace (the first key) of the advisory locks of the AI text budget, fixed so they never meet
# another advisory lock of the database: pg_advisory_xact_lock(namespace, workspace key).
AI_BUDGET_LOCK_NAMESPACE = zlib.crc32(b'videos.scheduled_posts.ai_budget') - 2 ** 31


def _advisory_key(workspace_id):
    """The workspace's id folded into a signed 32-bit key. Two workspaces on one key only wait for each other."""
    return int.from_bytes(uuid.UUID(str(workspace_id)).bytes[:4], 'big', signed=True)


def lock_ai_budget(workspace):
    """
    Serializes the AI text budget of a workspace (seo_budget and what follows it)
    until the transaction ends: a transaction-scoped advisory lock, which no other
    code takes, so it can never be part of a cycle with the row locks. Without
    PostgreSQL (SQLite in a local setup, which writes one transaction at a time)
    there is nothing to take.
    """
    if connection.vendor != 'postgresql':
        return
    with connection.cursor() as cursor:
        cursor.execute(
            'SELECT pg_advisory_xact_lock(%s, %s)', [AI_BUDGET_LOCK_NAMESPACE, _advisory_key(workspace.pk)],
        )


# --- Idempotency-Key ---

def idempotency_key(request):
    key = (request.headers.get(IDEMPOTENCY_HEADER) or '').strip() or None
    if key is not None and len(key) > IDEMPOTENCY_KEY_MAX:
        raise PostRefused(400, {'detail': KEY_TOO_LONG})
    return key


def fingerprint(endpoint, body):
    text = json.dumps({'endpoint': endpoint, 'body': body}, sort_keys=True, default=str, separators=(',', ':'))
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _claim(workspace, key, print_):
    """
    Claims the key inside the caller's transaction: (row, True), or (the row
    of the request that already used it, False). A concurrent request with the
    same key waits on the unique index until this transaction ends: it then
    finds the posts this one created, or claims the key if this one failed.
    """
    try:
        with transaction.atomic():
            return PostIdempotencyKey.objects.create(workspace=workspace, key=key, fingerprint=print_), True
    except IntegrityError:
        return PostIdempotencyKey.objects.get(workspace=workspace, key=key), False


def _replayed(workspace, claim, print_):
    if claim.fingerprint != print_:
        raise PostRefused.error(409, KEY_REUSED, 'idempotency_key_reused')
    found = {
        str(post.pk): post
        for post in ScheduledPost.objects.filter(pk__in=claim.post_ids, video_clip__project__workspace=workspace)
    }
    posts = [found[post_id] for post_id in claim.post_ids if post_id in found]
    if not posts:
        raise PostRefused.error(409, KEY_GONE, 'idempotency_key_reused')
    logger.info("posts.replayed workspace_id=%s posts=%d", workspace.pk, len(posts))
    return posts


def forget_expired_keys(workspace):
    """Its own short transaction, before the request's: the rows of the keys that passed IDEMPOTENCY_TTL."""
    PostIdempotencyKey.objects.filter(workspace=workspace, created_at__lt=timezone.now() - IDEMPOTENCY_TTL).delete()


# --- Locks ---

def _lock_post(workspace, post_id, with_clip):
    """
    The post of the workspace under its row lock (404 otherwise). With
    ``with_clip``, its project and its clip are locked first, in the order the
    renders take them.
    """
    from rest_framework.exceptions import NotFound

    try:
        post_id = uuid.UUID(str(post_id))
    except ValueError:
        raise NotFound(NOT_FOUND)
    found = (
        ScheduledPost.objects.filter(pk=post_id, video_clip__project__workspace=workspace)
        .values('video_clip_id', 'video_clip__project_id').first()
    )
    if found is None:
        raise NotFound(NOT_FOUND)
    if with_clip:
        VideoProject.objects.select_for_update().filter(pk=found['video_clip__project_id']).first()
        VideoClip.objects.select_for_update().filter(pk=found['video_clip_id']).first()
    post = ScheduledPost.objects.select_for_update().filter(pk=post_id).first()
    if post is None:
        raise NotFound(NOT_FOUND)
    return post


# --- Publishing now ---

def _queue_dispatch():
    """
    One run of dispatch_scheduled_posts_batch, which queues the post as the
    beat's run would. A broker that does not take it never fails the request:
    the post stays SCHEDULED and the next beat run queues it. `retry=False`:
    no publishing retries in the request's thread (Celery's
    broker_connection_timeout bounds the connection). Only broker and
    connection errors are caught: anything else is a bug, and a test that runs
    the dispatcher inline (eager Celery) sees it.
    """
    import redis
    from kombu.exceptions import OperationalError as BrokerError

    from apps.videos.tasks import dispatch_scheduled_posts_batch

    try:
        dispatch_scheduled_posts_batch.apply_async(retry=False)
    except (BrokerError, OSError, redis.exceptions.ConnectionError, redis.exceptions.TimeoutError) as exc:
        logger.warning("posts.dispatch_not_queued error=%s", type(exc).__name__)
        return
    logger.info("posts.dispatch_queued")


def goes_out_now(post, now):
    """SCHEDULED for now: `publish_at` no later than NOW_TOLERANCE from ``now``, what _when calls "now"."""
    return post.status == Status.SCHEDULED and post.publish_at <= now + NOW_TOLERANCE


def dispatch_if_due(posts, now, waiting=()):
    """
    Call inside the write's transaction. When one of ``posts`` is SCHEDULED
    for now (`publish_at` no later than NOW_TOLERANCE from ``now``, what _when
    calls "now") and does not wait for its AI text (waits_for_ai_text, or its
    pk in ``waiting``: the posts this transaction asked a text for), the
    dispatcher runs once after the commit: "publish now" and a retry go out
    without waiting for the beat (up to 5 minutes). One run per request,
    however many posts. The dispatcher locks each post and checks its status,
    its window and its text again, so a run of another request or of the beat
    at the same time never queues it twice. Nothing runs if the transaction
    rolls back.
    """
    if any(
        goes_out_now(post, now) and post.pk not in waiting and not waits_for_ai_text(post, now)
        for post in posts
    ):
        transaction.on_commit(_queue_dispatch)


def fail_lost_ai_texts(now):
    """
    The AI texts whose request outlived seo_request_window() (the message was lost, or the task died
    without an answer) record their failure (SEO_REQUEST_EXPIRED_CODE), as a failed generation does
    (tasks/social._fail_seo_post): a post with no text turns FAILED instead of going out empty, a draft
    shows `seo_status: "failed"` and asks before it goes out, and one with a text of its own keeps it.
    dispatch_scheduled_posts_batch calls it before it queues anything. Returns how many it ended.

    A post that FAILED to publish keeps that failure (`outcome_unknown`…): only its request ends
    (_fail_seo_post). The ids are read first and each post is written with the same cutoff in its
    UPDATE, so a «Regenerar» or a text that lands in between is never ended by mistake.
    """
    from apps.videos.tasks.social import _SEO_PUBLISHING_STATUSES, _fail_seo_post

    cutoff = now - seo_request_window()
    lost = list(
        ScheduledPost.objects.filter(seo_requested_at__lte=cutoff).exclude(status__in=_SEO_PUBLISHING_STATUSES)
        .values_list('pk', flat=True)
    )
    ended = 0
    for post_id in lost:
        if _fail_seo_post(post_id, SEO_REQUEST_EXPIRED_CODE, redispatch=False, cutoff=cutoff):
            ended += 1
            logger.warning("posts.ai_text_lost post_id=%s", post_id)
    return ended


def dispatch_after_ai_text(post_id):
    """
    process_video_seo stored the post's AI text, or its request ended without
    one: a post that waited for it and is SCHEDULED for now goes out without
    waiting for the beat (after the commit, if there is a transaction).
    """
    post = (
        ScheduledPost.objects.filter(pk=post_id)
        .only('status', 'publish_at', 'caption', 'caption_cleared', 'seo_requested_at', 'text_edited_at').first()
    )
    if post is not None:
        dispatch_if_due([post], timezone.now())


# --- Create ---

def create_posts(workspace, items, *, key=None, print_=None, many=False):
    """
    Creates the posts of ``items`` (validated CreatePostSerializer data), all or
    nothing. Returns the posts; with a key already used, the posts its first
    request created (and nothing new).
    """
    from apps.videos.signals import queue_post_seo, seo_requested

    now = timezone.now()
    with transaction.atomic():
        if key:
            claim, claimed = _claim(workspace, key, print_)
            if not claimed:
                return _replayed(workspace, claim, print_)
        # The AI text budget's own lock first; then projects, clips and posts, never the workspace's row.
        lock_ai_budget(workspace)

        index_of = (lambda i: i) if many else (lambda i: None)
        pairs = set()
        for index, item in enumerate(items):
            pair = (item['video_clip'], item['platform'])
            if pair in pairs:
                raise PostRefused.invalid('posts', DUPLICATE_PAIR, index)
            pairs.add(pair)

        clip_ids = sorted({item['video_clip'] for item in items})
        project_ids = sorted(set(
            VideoClip.objects.filter(pk__in=clip_ids, project__workspace=workspace).values_list('project_id', flat=True)
        ))
        list(VideoProject.objects.select_for_update().filter(pk__in=project_ids).order_by('pk'))
        clips = {
            clip.pk: clip
            for clip in VideoClip.objects.select_for_update().filter(
                pk__in=clip_ids, project__workspace=workspace,
            ).order_by('pk')
        }
        projects = {project.pk: project for project in VideoProject.objects.filter(pk__in=project_ids).select_related(
            'workspace__subscription_plan',
        )}

        plans, later, going = [], False, {}
        for index, item in enumerate(items):
            clip = clips.get(item['video_clip'])
            if clip is None:
                raise PostRefused.invalid('video_clip', CLIP_MISSING, index_of(index))
            _check_clip(clip, index_of(index))
            platform = item['platform']
            _check_duration(clip, platform, index_of(index))
            caption, hashtags = item.get('caption', ''), item.get('hashtags', [])
            check_text(platform, caption, hashtags, index_of(index))
            draft = item.get('draft', False)
            if draft:
                publish_at, status = item.get('publish_at') or now, Status.DRAFT
            else:
                publish_at, scheduled_later = _when(item.get('publish_at'), now, index_of(index))
                _check_tiktok(platform, item.get('tiktok'), index_of(index))
                later = later or scheduled_later
                going.setdefault(clip.pk, set()).add(platform)
                status = Status.SCHEDULED
            plans.append((clip, item, status, publish_at))

        plan = workspace.subscription_plan
        if later:
            _check_scheduling(plan)
        _check_crossposting(plan, going)
        if going:
            _check_account(workspace, {platform for platforms in going.values() for platform in platforms})

        posts, budget, waiting = [], None, set()
        for index, (clip, item, status, publish_at) in enumerate(plans):
            post = ScheduledPost(
                video_clip=clip, platform=item['platform'], publish_at=publish_at, status=status,
                caption=item.get('caption', ''), hashtags=item.get('hashtags', []),
                tiktok=item.get('tiktok') if item['platform'] == Platform.TIKTOK else None,
            )
            # The API decides about the AI text here; the post_save signal leaves it alone.
            post.seo_decided = True
            seo = 'none'
            # A post that goes out now with a caption of its own goes out as this answer shows it: an AI
            # text asked for it could land before the dispatcher queues it (its message is sent first)
            # and add hashtags nobody saw. Scheduled for later, the text lands on a post the API shows
            # and the user can still change before it is queued.
            if (
                seo_requested(projects[clip.project_id]) and not (post.caption and post.hashtags)
                and not (post.caption and goes_out_now(post, now))
            ):
                reused = reusable_ai_text(clip, post.platform)
                if reused:
                    post.generated_caption, post.generated_hashtags = reused
                    seo = 'reused'
                else:
                    if budget is None:
                        budget = seo_budget(workspace, now)
                    if budget > 0:
                        budget -= 1
                        seo = 'asked'
                    else:
                        post.error_log = SEO_LIMITED_CODE
                        seo = 'limited'
            if status == Status.SCHEDULED:
                # Past the limit, a post with no text of its own would go out empty.
                _check_has_text(post, item.get('allow_empty_text', False), now, index_of(index))
                if seo == 'limited' and item.get('allow_empty_text') and not has_text(post):
                    # It goes out with no text because the request said so: the failure is over, as when
                    # a draft is sent (update_post), and a later reschedule does not ask again.
                    post.error_log = None
            post.save()
            if seo == 'asked':
                queue_post_seo(post.pk)
                if not post.caption:
                    # waits_for_ai_text: queue_post_seo wrote seo_requested_at in the database, not here.
                    waiting.add(post.pk)
                if post.caption or post.hashtags:
                    # The user's text came with the request: the AI only adds what it lacks, so the post
                    # does not wait for it (waits_for_ai_text), and a later «Regenerar» replaces it.
                    ScheduledPost.objects.filter(pk=post.pk).update(text_edited_at=F('seo_requested_at'))
            posts.append(post)
            logger.info("posts.created post_id=%s clip_id=%s status=%s seo=%s", post.pk, clip.pk, post.status, seo)
        if key:
            claim.post_ids = [str(post.pk) for post in posts]
            claim.save(update_fields=['post_ids'])
        dispatch_if_due(posts, now, waiting=waiting)
    return posts


# --- Edit ---

def update_post(workspace, post_id, data):
    """
    PATCH: the text, the TikTok options and `publish_at` (a date schedules or
    reschedules, None publishes now; absent keeps a draft a draft). Only
    DRAFT and SCHEDULED. A post that would go out with no text after its AI
    text failed needs `allow_empty_text` (_check_has_text).
    """
    now = timezone.now()
    with transaction.atomic():
        moves = 'publish_at' in data
        post = _lock_post(workspace, post_id, with_clip=moves)
        if post.status not in EDITABLE:
            raise _conflict('edit', post.status)
        fields = ['updated_at']
        caption = data.get('caption', post.caption_to_publish())
        hashtags = data.get('hashtags', post.hashtags_to_publish())
        check_text(post.platform, caption, hashtags)
        # A part emptied over the AI text the client showed (`replaces_ai_text`) was removed by the
        # user: it goes out empty (caption_to_publish, hashtags_to_publish). Rehearsal 8: all the AI
        # hashtags removed in the panel went out. Without the flag (a form opened while the text was on
        # its way, a tab with the previous web app, another API client) an empty part keeps the meaning
        # it had: one that was the AI's stays the AI's, so a text that landed while the form was open is
        # never removed by a form that did not show it; one already removed stays removed, so the old
        # tab's edit form, which sends both parts empty as it showed them, does not bring it back.
        replaces = data.get('replaces_ai_text', False)
        # The AI text the screen could be editing over: the one the post has, or the one on its way.
        # The panel lets the person write while the text is generated: a part they left empty then
        # (`replaces_ai_text`) is theirs, and the text that lands later never fills it (review of
        # #222: a caption typed before the text landed went out with AI hashtags nobody saw).
        # With neither a text nor a request, `replaces_ai_text` is ignored, as before.
        on_its_way = seo_request_pending(post, now)
        if 'caption' in data:
            post.caption = data['caption']
            over_ai_text = replaces and (bool(post.generated_caption) or on_its_way)
            post.caption_cleared = not post.caption and (over_ai_text or post.caption_cleared)
            fields += ['caption', 'caption_cleared']
        if 'hashtags' in data:
            post.hashtags = data['hashtags']
            over_ai_text = replaces and (bool(post.generated_hashtags) or on_its_way)
            post.hashtags_cleared = not post.hashtags and (over_ai_text or post.hashtags_cleared)
            fields += ['hashtags', 'hashtags_cleared']
        if on_its_way and not (post.caption or post.hashtags or post.generated_caption or post.generated_hashtags):
            # Nothing of the person's is left while the first text is on its way (typed and erased
            # before it landed, in one PATCH or in two): no part is theirs, also one marked before.
            # The post keeps waiting for the AI text (waits_for_ai_text) instead of going out empty
            # without `allow_empty_text` (reviews of #218 and #223).
            post.caption_cleared = post.hashtags_cleared = False
            fields += ['caption_cleared', 'hashtags_cleared']
        edited = 'caption' in data or 'hashtags' in data
        if edited:
            # The user's text wins over a "Regenerar" asked for before it: the task keeps it
            # (_generate_post_metadata). The request stays on, and keeps counting in seo_budget.
            # The database's clock, in the statement written under the post's row lock (Now() is
            # STATEMENT_TIMESTAMP() on PostgreSQL), like queue_post_seo's `seo_requested_at`: the two
            # follow the order in which the requests held the post. A clock read before the lock
            # could come out earlier than a "Regenerar" that held the post meanwhile.
            post.text_edited_at = Now()
            fields.append('text_edited_at')
        if 'tiktok' in data and post.platform == Platform.TIKTOK:
            post.tiktok = data['tiktok']
            fields.append('tiktok')
        was = post.status
        if moves:
            publish_at, later = _when(data['publish_at'], now)
            clip = post.video_clip
            _check_clip(clip)
            _check_duration(clip, post.platform)
            _check_tiktok(post.platform, post.tiktok)
            plan = workspace.subscription_plan
            if later:
                _check_scheduling(plan)
            _check_crossposting(plan, {clip.pk: {post.platform}}, exclude=[post.pk])
            _check_account(workspace, {post.platform})
            if post.status == Status.DRAFT or edited:
                # A draft that goes out, or a text that changes. Moving a SCHEDULED post to another
                # time sends the same text it was accepted with (a calendar drag asks nothing).
                _check_has_text(post, data.get('allow_empty_text', False), now)
            post.status, post.publish_at = Status.SCHEDULED, publish_at
            fields += ['status', 'publish_at']
            if post.error_log:
                # The text failure of a draft (seo_status "failed") is over once it is sent: with a text
                # of its own, one still on its way, or going out without one because the request said so.
                post.error_log = None
                fields.append('error_log')
        elif edited and post.status == Status.SCHEDULED:
            # Emptying the text of a post that goes out, after its AI text failed.
            _check_has_text(post, data.get('allow_empty_text', False), now)
        if (
            has_own_caption(post) and goes_out_now(post, now) and seo_request_pending(post, now)
            and (edited or not waits_for_ai_text(post, now))
        ):
            # It goes out now with a caption of its own (saved after the request, so it does not wait):
            # the AI text on its way no longer lands (process_video_seo stores a text only while its request
            # is on record), and it goes out as this answer shows it. The same rule as create_posts.
            post.seo_requested_at = None
            fields.append('seo_requested_at')
        post.save(update_fields=fields)
        if edited:
            post.refresh_from_db(fields=['text_edited_at'])
        dispatch_if_due([post], now)
    logger.info("posts.updated post_id=%s from=%s to=%s moved=%s", post.pk, was, post.status, moves)
    return post


# --- Cancel ---

def cancel_post(workspace, post_id):
    """
    Deletes a post that has not gone out. 409 once it went out, and while a
    worker may be sending it (PROCESSING). A stuck PROCESSING post (the rule of
    retry_post) can be cancelled: it may already be public, so the web app
    warns that this does not take it off the network. A late attempt of its
    worker then finds no post and publishes nothing.
    """
    now = timezone.now()
    with transaction.atomic():
        post = _lock_post(workspace, post_id, with_clip=False)
        if post.status == Status.PUBLISHED:
            raise _conflict('cancel', post.status)
        if post.status == Status.PROCESSING:
            _check_stuck(post, now, 'cancel')
        was = post.status
        clip = post.video_clip
        post.delete()
        # The next draft of this clip and network (the E1 panel creates them again) reuses its AI text.
        # Kept even if this transaction rolled back: it is the text of a post that still exists.
        remember_ai_text(post, clip)
    logger.info("posts.cancelled post_id=%s status=%s", post_id, was)


# --- Retry ---

def _retried_without_text(post, now):
    """
    A failed post that a retry would send with no text, in a project with the AI text, and with no
    text on its way: its AI text never came. A project without it promised none (it goes out as
    before), and a text on its way is waited for (waits_for_ai_text). A text the user emptied over
    the AI's (`caption_cleared`, `hashtags_cleared`) did come: going out without it was their choice.
    """
    from apps.videos.signals import seo_requested

    if has_text(post) or seo_request_pending(post, now) or post.caption_cleared or post.hashtags_cleared:
        return False
    return seo_requested(VideoProject.objects.select_related('workspace__subscription_plan').get(pk=post.video_clip.project_id))


def retry_post(workspace, post_id):
    """
    A failed post, or one stuck in PROCESSING (is_stuck, with its publishing
    lock free), goes back to SCHEDULED for now: the dispatcher queues it
    after the commit (dispatch_if_due). A post whose AI text failed never
    went out: it goes back to DRAFT, with its failure, for the user to write
    the text or ask for it again (ADR-013: a post is never re-scheduled on
    its own).

    Publishing again gets a new idempotency key (`publish_key_version`, and
    `publish_key_unclear` cleared): the provider refuses a used key forever,
    even after a failure, so the old one could never publish it. That is what the user asks for here, after the web
    app warned that a stuck or unknown attempt may be out already. The
    worker's own retries keep the key. `retry_count` does not change.
    """
    from apps.videos.serializers_social import _seo_error_code

    now = timezone.now()
    with transaction.atomic():
        post = _lock_post(workspace, post_id, with_clip=True)
        was = post.status
        if post.status == Status.PROCESSING:
            _check_stuck(post, now, 'retry')
        elif post.status != Status.FAILED:
            raise _conflict('retry', post.status)

        if post.status == Status.FAILED and _seo_error_code(post):
            post.status = Status.DRAFT
            post.save(update_fields=['status', 'updated_at'])
        elif post.status == Status.FAILED and _retried_without_text(post, now):
            # Its AI text never came (the request was lost or the broker refused it while the post was
            # FAILED, which kept its failure to publish): sent now it would go out empty without asking.
            # Back to a draft that says so, as an AI text failure, with a new key (it may have reached
            # the provider): the user writes the text, regenerates it or confirms (`allow_empty_text`).
            post.status, post.error_log = Status.DRAFT, SEO_TEXT_MISSING_CODE
            post.publish_key_version = F('publish_key_version') + 1
            post.publish_key_unclear = False
            post.publish_route = ''
            post.save(update_fields=[
                'status', 'error_log', 'publish_key_version', 'publish_key_unclear', 'publish_route', 'updated_at',
            ])
            post.refresh_from_db(fields=['publish_key_version'])
        else:
            clip = post.video_clip
            _check_clip(clip)
            _check_duration(clip, post.platform)
            _check_tiktok(post.platform, post.tiktok)
            _check_crossposting(workspace.subscription_plan, {clip.pk: {post.platform}}, exclude=[post.pk])
            _check_account(workspace, {post.platform})
            post.status, post.publish_at, post.error_log = Status.SCHEDULED, now, None
            post.publish_key_version = F('publish_key_version') + 1
            post.publish_key_unclear = False  # a key the provider never saw
            post.publish_route = ''
            post.save(update_fields=[
                'status', 'publish_at', 'error_log', 'publish_key_version', 'publish_key_unclear', 'publish_route', 'updated_at',
            ])
            post.refresh_from_db(fields=['publish_key_version'])
        dispatch_if_due([post], now)
    logger.info("posts.retried post_id=%s from=%s to=%s", post.pk, was, post.status)
    return post


# --- A network disconnected ---

def fail_network_posts(workspace, platform):
    """
    DELETE /social-accounts/:platform/: the workspace's SCHEDULED and QUEUED
    posts on that network will not go out, so they turn FAILED with
    `account_not_connected` (the user reconnects and retries them). Drafts
    stay as they are (sending one checks the account again); a post being
    published (PROCESSING) or out is not touched. A QUEUED post's task then
    finds it FAILED and publishes nothing.

    The ids are read first; then the posts are locked in pk order (the order
    the workspace delete locks them, so the two never deadlock) with their
    status checked again under the lock: a post the dispatcher or the worker
    took meanwhile is left to it. Only post rows are locked.
    """
    going = (Status.SCHEDULED, Status.QUEUED)
    ids = list(
        ScheduledPost.objects.filter(video_clip__project__workspace=workspace, platform=platform, status__in=going)
        .values_list('pk', flat=True)
    )
    with transaction.atomic():
        locked = list(
            ScheduledPost.objects.select_for_update().filter(pk__in=ids, status__in=going)
            .order_by('pk').values_list('pk', flat=True)
        )
        failed = ScheduledPost.objects.filter(pk__in=locked).update(
            status=Status.FAILED, error_log='account_not_connected (disconnected)', updated_at=Now(),
        )
        # Once the change commits, outside this lock (apps.notifications); never raises.
        from apps.notifications.services import notify_network_posts_failed

        notify_network_posts_failed(locked)
    logger.info("posts.network_disconnected workspace_id=%s platform=%s failed=%d", workspace.pk, platform, failed)
    return failed


# --- AI text ---

def regenerate_seo(workspace, post_id):
    """
    Asks process_video_seo for a new caption and hashtags. The previous text
    stays until the new one is stored (`seo_status: "pending"` meanwhile), and
    a failure keeps it. A request while one is on its way queues nothing more,
    so a double click never pays two generations.

    Free for the wallet: SEO is charged once, when the project is created
    (PricingEngine's `seo_optimization`), and neither the first generation of
    each post nor a regeneration reserves tokens. The throttle of the view
    limits what a user can spend at the provider.
    """
    from apps.videos.signals import queue_post_seo, seo_requested

    now = timezone.now()
    with transaction.atomic():
        lock_ai_budget(workspace)
        post = _lock_post(workspace, post_id, with_clip=False)
        if post.status in _CONFLICTS['seo']:
            raise _conflict('seo', post.status)
        project = VideoProject.objects.select_related('workspace__subscription_plan').get(pk=post.video_clip.project_id)
        if not seo_requested(project):
            raise PostRefused.error(403, SEO_NOT_INCLUDED, 'seo')
        if seo_request_pending(post, now):
            logger.info("posts.seo_regenerate post_id=%s queued=False", post.pk)
            return post
        if seo_budget(workspace, now) <= 0:
            raise PostRefused.error(429, SEO_LIMITED, SEO_LIMITED_CODE)
        post.save(update_fields=['updated_at'])
        queue_post_seo(post.pk, regenerate=True)
        post.refresh_from_db()
    logger.info("posts.seo_regenerate post_id=%s queued=True", post.pk)
    return post
