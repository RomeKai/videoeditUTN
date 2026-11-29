"""
Social publishing and AI social metadata (ADR-013).
"""

import json
import os
import uuid
import logging
from celery import shared_task
from django.conf import settings
from django.core.files import File
from apps.videos.models import AIUsageRecord, VideoProject, VideoClip
from apps.payments.models import Transaction
from moviepy import VideoFileClip, concatenate_videoclips
from apps.videos.services.selection_engine import GeminiFlashStrategy, SelectionEngine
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
from datetime import datetime, timedelta
from django.utils import timezone
from django.db import DatabaseError, transaction
from django.db.models import BooleanField, Case, F, JSONField, Q, TextField, Value, When
from django.core.cache import caches
from apps.videos.models import VideoProject, VideoClip, ScheduledPost
from backend.celery import app as celery_app

from apps.videos.tasks.shared import (
    PostConfigurationError,
    _capacity_countdown,
    _capacity_gate,
    _is_retryable_pipeline_error,
    _llm_identity,
    _llm_usage_by_model,
    _record_call_failure,
    _retry_countdown,
    _selection_failure_usage,
    _selection_models,
)

logger = logging.getLogger(__name__)

@celery_app.task(name='apps.videos.tasks.dispatch_scheduled_posts_batch')
def dispatch_scheduled_posts_batch():
    """
    Orchestrator: dispatches the SCHEDULED posts due within the next hour, and
    those already overdue (the beat or the worker was down), which go out at once.
    Runs every 5 minutes via Celery Beat (CELERY_BEAT_SCHEDULE), once after
    each write of the posts API that leaves a post due now
    (services/scheduled_posts.dispatch_if_due), and once when a post's AI text
    lands or fails (dispatch_after_ai_text). Runs at the same time are safe:
    each post is locked and checked again before it is queued.

    A post with no caption of its own whose AI text is on its way waits for it
    (scheduled_posts.waits_for_ai_text): it stays SCHEDULED. So does, until its
    time is close, any post with a text on its way (holding_for_ai_text): queued
    an hour early, the hashtags the AI adds to the user's caption would be
    thrown away (a QUEUED post's text is final). One whose request
    outlived its window records the failure of its text first
    (scheduled_posts.fail_lost_ai_texts): it never goes out empty because of it.
    """
    from apps.videos.services.scheduled_posts import fail_lost_ai_texts, holding_for_ai_text, waiting_for_ai_text

    now = timezone.now()
    window_end = now + timedelta(hours=1)
    fail_lost_ai_texts(now)
    waiting = waiting_for_ai_text(now)
    # Not yet: its AI text is on its way and its time is not close (holding_for_ai_text).
    holding = holding_for_ai_text(now)

    # Batch query: everything due by the end of the window, overdue posts included
    scheduled_posts = ScheduledPost.objects.filter(
        status=ScheduledPost.Status.SCHEDULED,
        publish_at__lte=window_end
    ).exclude(waiting).exclude(holding)
    
    count = 0
    for post in scheduled_posts:
        with transaction.atomic():
            # Lock the row for update and check status, window and text again to prevent race conditions
            post_to_queue = ScheduledPost.objects.select_for_update().filter(
                id=post.id, status=ScheduledPost.Status.SCHEDULED, publish_at__lte=window_end,
            ).exclude(waiting).exclude(holding).first()
            if post_to_queue is None:
                continue
            post_to_queue.status = ScheduledPost.Status.QUEUED
            post_to_queue.save()

            # Send to worker with specific ETA
            upload_to_social_network.apply_async(
                args=[post_to_queue.id],
                eta=post_to_queue.publish_at
            )
            count += 1
    
    logger.info(f"🚀 [DISPATCHER] Queued {count} posts for distribution.")
    return f"Queued {count} posts."

def _notify_post_failed(post_id):
    """The bell and the email of a post that just turned FAILED (apps.notifications); never raises."""
    from apps.notifications.services import notify_post_failed

    notify_post_failed(post_id)


# What a delivery of upload_to_social_network can be working on. Any other status is a post that moved
# on after the message was queued: out (PUBLISHED), retried (SCHEDULED, DRAFT) or failed already.
_IN_FLIGHT = (ScheduledPost.Status.QUEUED, ScheduledPost.Status.PROCESSING)


def _fail_post(post_id, *, unread=False, **changes):
    """
    The post is FAILED with ``changes``, by id, with no lock: only from QUEUED
    or PROCESSING, the statuses a delivery works on. When this write is the one
    that failed it (the first UPDATE says so by itself), its people are told
    once. A post in any other status is left alone, and nobody is told: a late
    copy of the message (redelivered, or a retry of a post the user retried)
    that cannot read the row, because the publishing lock never comes or the
    database fails at the read, must never turn a PUBLISHED post FAILED, which
    «Reintentar» would send a second time, nor fail a post that moved on.

    Writing FAILED over FAILED changes the row and tells nobody; that second
    UPDATE only matches a post that is still FAILED, so a post a retry moved
    on in between is left alone instead of failing with nobody told. With
    ``unread`` (the caller never read the row) it is not written either: that
    copy knows nothing of the failure the post has, and its error is the
    warning the web app gives before «Reintentar» (`duplicate_content`…).
    """
    posts = ScheduledPost.objects.filter(id=post_id)
    failed = ScheduledPost.Status.FAILED
    if posts.filter(status__in=_IN_FLIGHT).update(status=failed, **changes):
        _notify_post_failed(post_id)
    elif not unread:
        posts.filter(status=failed).update(**changes)


def _unclear_log(reason):
    """`error_log` of a failure after an attempt with the current key that may have published."""
    from apps.integrations.social.errors import OUTCOME_UNKNOWN

    return f"{OUTCOME_UNKNOWN} ({reason})"


def _unless_unclear(error_log, unclear_log):
    """
    ``error_log``, or ``unclear_log`` when the row's `publish_key_unclear` is set: for an UPDATE
    that decides without the row loaded (the publishing lock never came, a database error).
    """
    return Case(
        When(publish_key_unclear=True, then=Value(unclear_log)), default=Value(error_log), output_field=TextField(),
    )


def _can_fallback_to_ayrshare(profile, platform, error, *, exhausted):
    from apps.integrations.social import AccountStatus, PermanentError, RetryableError
    from apps.integrations.social.direct import same_ayrshare_account
    from apps.integrations.social.errors import DUPLICATE_CONTENT

    return (
        profile is not None and profile.provider == 'ayrshare' and settings.AYRSHARE_API_KEY
        and (profile.networks or {}).get(platform) == AccountStatus.CONNECTED
        and error.code != DUPLICATE_CONTENT
        and (isinstance(error, PermanentError) or
             (exhausted and isinstance(error, RetryableError) and not error.maybe_sent))
        and same_ayrshare_account(profile.workspace_id, platform)
    )


@celery_app.task(name='apps.videos.tasks.upload_to_social_network', bind=True, max_retries=3)
def upload_to_social_network(self, post_id):
    """
    Worker: publishes through a connected direct account or the workspace's
    intermediary profile.
    Lifecycle:
    1. Lock (Redis): one attempt at a time per post.
    2. Under the post's row lock: only a QUEUED or PROCESSING post goes on.
       The route is recorded before sending. TikTok requires its options.
    3. The direct worker prepares the rendered file and asks the network for
       its result. An intermediary gets a presigned URL and an idempotency key.
    4. Direct retries use 1, 5 and 30 seconds. Intermediaries keep their
       60, 120 and 240 seconds. An uncertain direct result has no fallback.

    `publish_key_unclear` is what makes the key safe across attempts: it is
    set before each call and cleared only by a clear answer. While an earlier
    attempt with the current key is unclear (it may have published), the key
    never changes, so the provider refuses a second copy; and a refusal, or
    running out of retries, is an unknown outcome, never "try again".
    """
    from apps.integrations import social
    from apps.integrations.social import errors as codes
    from apps.integrations.social.direct import BACKOFF, DIRECT, INTERMEDIARY, direct_account_connected
    from apps.videos.services.publishing import PublishingEngine
    from apps.videos.services.scheduled_posts import (
        LONGEST_RETRY_COUNTDOWN, SEO_REQUEST_EXPIRED_CODE, has_text, overlong_clip_duration, render_outdated,
        seo_request_expired, seo_request_window, waits_for_ai_text,
    )
    from apps.videos.services.seo_engine import compose_caption
    from apps.videos.services.storage_service import provider_media_url

    lock_id = f"lock_post_publish_{post_id}"
    # The cache that raises (apps/core/cache.py): with Redis down the task fails
    # instead of publishing without the lock. Outlives the slowest provider call
    # (read timeout) plus the rest of the task, so a second delivery cannot
    # start while the first one is still sending.
    locks = caches['locks']
    try:
        acquired = locks.add(lock_id, "locked", social.PUBLISH_LOCK_TTL_SECONDS)
    except Exception as exc:
        # Redis did not answer: never published without the lock. Retried with
        # backoff; out of retries the post fails, instead of staying QUEUED
        # with no task behind it (the dispatcher only picks SCHEDULED).
        attempts = self.request.retries + 1
        logger.warning(
            "publish.lock_unavailable post_id=%s attempt=%d error=%s", post_id, attempts, type(exc).__name__,
        )
        if self.request.retries >= self.max_retries:
            # The row is not read here: it decides in the UPDATE whether an earlier attempt may have
            # published, and only a post still QUEUED or PROCESSING fails (_fail_post).
            _fail_post(post_id, unread=True, error_log=_unless_unclear(
                f"Lock unavailable after {attempts} attempts: {type(exc).__name__}",
                _unclear_log(f"lock unavailable after {attempts} attempts: {type(exc).__name__}"),
            ))
            raise
        raise self.retry(exc=exc, countdown=60 * (2 ** self.request.retries))
    if not acquired:
        logger.warning(f"🔒 [WORKER] Aborting post {post_id}: Already running.")
        return "Locked"

    # Whether an earlier attempt with the current key ended without a clear answer, and whether this
    # attempt is inside the provider call (an unexpected error there may come after it published).
    # loaded: the row was read under its lock (unclear_before is what it said). sending: inside the
    # provider call. published: the provider answered that it went out.
    unclear_before, loaded, sending, published = False, False, False, False
    route = ''
    try:
        with transaction.atomic():
            try:
                post = ScheduledPost.objects.select_for_update().get(id=post_id)
            except ScheduledPost.DoesNotExist:
                # Deleted after it was queued (with its clip, its project or its
                # workspace): nothing to publish, and nothing to mark as failed.
                logger.warning("publish.post_deleted post_id=%s when=before_publishing", post_id)
                return "Post Deleted"
            # Before this attempt sets it (below): what the earlier attempts left.
            unclear_before, loaded = post.publish_key_unclear, True
            if post.status == ScheduledPost.Status.PUBLISHED:
                return "Already Published"
            if post.status not in (ScheduledPost.Status.QUEUED, ScheduledPost.Status.PROCESSING):
                # It moved on after this message was queued (the user retried it and the beat
                # queues it again, its AI text failed): a late copy never publishes it.
                logger.warning("publish.skipped post_id=%s status=%s", post_id, post.status)
                return "Skipped"
            if post.status == ScheduledPost.Status.QUEUED and waits_for_ai_text(post):
                # Queued while its AI text is on its way (a new text asked for after it was queued, or a
                # dispatcher of an earlier release). Sent now it would go out with no text, and the text
                # would be thrown away. Back to SCHEDULED, untouched otherwise: the dispatcher queues it
                # again when the text lands or fails (dispatch_after_ai_text), or once the request passes
                # seo_request_window(). A PROCESSING post is not held: its AI text never lands.
                post.status = ScheduledPost.Status.SCHEDULED
                post.save(update_fields=['status', 'updated_at'])
                logger.info("publish.waiting_for_ai_text post_id=%s", post_id)
                return "Waiting for AI text"
            if post.status == ScheduledPost.Status.QUEUED and seo_request_expired(post) and not has_text(post):
                # Its AI text was asked for after it was queued and never came (the message was lost): the
                # failure of its text, as fail_lost_ai_texts records it, never a post sent empty.
                _fail_seo_post(
                    post.pk, SEO_REQUEST_EXPIRED_CODE, redispatch=False, cutoff=timezone.now() - seo_request_window(),
                )
                logger.warning("publish.ai_text_lost post_id=%s", post_id)
                return "AI text lost"

            clip = post.video_clip
            project = clip.project
            profile = social.ready_profile(project.workspace_id)
            route = post.publish_route
            if not route:
                route = (
                    DIRECT if not post.publish_key_unclear and direct_account_connected(project.workspace_id, post.platform)
                    else INTERMEDIARY
                )
            failure, tiktok = None, None
            if route == DIRECT and post.publish_key_unclear:
                failure = social.OutcomeUnknownError(detail='previous direct attempt may have published')
            elif route == INTERMEDIARY and profile is None:
                failure = social.PermanentError(codes.ACCOUNT_NOT_CONNECTED, 'no profile')
            elif render_outdated(clip):
                # The trim was saved without rendering: the file that would go out is the old cut.
                failure = social.PermanentError(codes.CLIP_RENDER_OUTDATED, 'saved trim differs from the render')
            elif overlong_clip_duration(clip, post.platform) is not None:
                failure = social.PermanentError(codes.CLIP_TOO_LONG, 'clip exceeds network duration limit')
            elif post.platform == ScheduledPost.Platform.TIKTOK:
                try:
                    tiktok = social.TikTokOptions.from_post(post.tiktok)
                except social.PermanentError as exc:
                    failure = exc
                else:
                    if tiktok.privacy_level not in social.allowed_tiktok_privacy_levels():
                        # Scheduled before this environment limited the levels (SOCIAL_TIKTOK_PRIVACY_LEVELS):
                        # it never goes out wider than the limit, whatever the API accepted then.
                        failure = social.PermanentError(codes.TIKTOK_OPTIONS_MISSING, 'privacy level not allowed here')
            if failure is not None:
                post.status = ScheduledPost.Status.FAILED
                post.error_log = str(failure)
                if unclear_before and failure.code != codes.OUTCOME_UNKNOWN:
                    # An earlier attempt with this key may have published: «it may be out», never a plain
                    # failure that «Reintentar» (a new key) would send a second time.
                    reason = f"{failure.code}: {failure.detail}" if failure.detail else failure.code
                    post.error_log = _unclear_log(reason)
                # updated_at too: auto_now only reaches the database when it is listed,
                # and the project's activity dates the failure with it.
                post.save(update_fields=['status', 'error_log', 'updated_at'])
                # Committed on exit of the atomic block; raised after so the task is not reported as SUCCESS.
            else:
                post.status = ScheduledPost.Status.PROCESSING
                # Unclear until the provider answers clearly: a worker that dies in the call leaves it set.
                post.publish_key_unclear = True
                post.publish_route = route
                post.save(update_fields=['status', 'publish_key_unclear', 'publish_route', 'updated_at'])
            key = social.idempotency_key(post.pk, post.publish_key_version)

        if failure is not None:
            logger.error("publish.not_sent post_id=%s code=%s unclear=%s", post_id, failure.code, unclear_before)
            _notify_post_failed(post_id)  # it was QUEUED or PROCESSING under its row lock
            raise PostConfigurationError(failure.code)

        if route == DIRECT:
            provider = PublishingEngine(project.workspace_id, post.pk, tiktok)
            sending = True
            try:
                result = provider.publish(clip.pk, post.platform, post.caption_to_publish(), post.hashtags_to_publish())
            except (social.PermanentError, social.RetryableError) as exc:
                if not _can_fallback_to_ayrshare(
                    profile, post.platform, exc, exhausted=self.request.retries >= self.max_retries,
                ):
                    raise
                sending = False
                # Record the route before sending. A retry will use the same
                # intermediary key if the response to this call is lost.
                changed = ScheduledPost.objects.filter(
                    pk=post_id, status=ScheduledPost.Status.PROCESSING, publish_key_version=post.publish_key_version,
                ).update(publish_route=INTERMEDIARY)
                if not changed:
                    return "Skipped"
                route = INTERMEDIARY
        if route == INTERMEDIARY:
            s3_key = clip.s3_object_key
            if not s3_key:
                raise ValueError("No s3_object_key found for the video clip.")
            provider = social.provider_for(profile)
            request = social.PublishRequest(
                platform=post.platform,
                media_url=provider_media_url(s3_key, expiration_seconds=3600),
                text=compose_caption(post.caption_to_publish(), post.hashtags_to_publish()),
                title=clip.title or project.title or '',
                idempotency_key=key,
                tiktok=tiktok,
            )
            sending = True
            result = provider.publish(profile, request)
        sending, published = False, True

        # 3. Out. A TikTok video the network still processes has no link yet (`post_url` null).
        post.status = ScheduledPost.Status.PUBLISHED
        post.post_url = result.post_url
        post.external_id = result.external_id
        post.error_log = None
        post.publish_key_unclear = False
        try:
            # Only these columns, and never an INSERT: a full save() of a row deleted
            # while the provider answered tries to insert it again and breaks on its clip.
            # In a savepoint: the error of a row that is gone must not break an outer transaction.
            with transaction.atomic():
                post.save(update_fields=[
                    'status', 'post_url', 'external_id', 'error_log', 'publish_key_unclear', 'updated_at',
                ])
        except DatabaseError:
            if ScheduledPost.objects.filter(id=post_id).exists():
                raise
            # Published, and its row went meanwhile: there is nowhere to record it.
            logger.warning("publish.post_deleted post_id=%s when=after_publishing", post_id)
            return f"Published via {provider.display_name}: {post.platform} (post deleted)"
        logger.info("publish.published post_id=%s provider=%s pending=%s", post_id, provider.name, result.pending)
        return f"Published via {provider.display_name}: {post.platform}"

    except social.RetryableError as exc:
        # Backoff with the same key. A new key only after a clear "nothing went out" (`key_spent`)
        # with no earlier attempt of this key unclear: otherwise the provider could publish twice.
        attempts = self.request.retries + 1
        if exc.maybe_sent:
            unclear = True  # this attempt may have published
        elif exc.key_spent and not unclear_before:
            unclear = False
        else:
            unclear = unclear_before  # nothing reached the provider, or an earlier attempt is still unclear
        new_key = exc.key_spent and not unclear_before
        logger.warning(
            "publish.retryable post_id=%s attempt=%d code=%s detail=%s unclear=%s new_key=%s",
            post_id, attempts, exc.code, exc.detail, unclear, new_key,
        )
        # Updated by id: `post` may not be bound if the failure happened before the fetch.
        changes = {'retry_count': F('retry_count') + 1, 'publish_key_unclear': unclear}
        if new_key:
            changes['publish_key_version'] = F('publish_key_version') + 1
        if self.request.retries >= self.max_retries:
            # Out of retries: FAILED, never left in PROCESSING with no task behind it. If an attempt
            # may have published, the user must check the network, not be told to try again.
            code = codes.OUTCOME_UNKNOWN if unclear else codes.PROVIDER_UNAVAILABLE
            _fail_post(post_id, error_log=f"{code} (after {attempts} attempts; {exc.detail})", **changes)
            raise
        # "Retry n: ..." tells the API that a retry is on its way (services/scheduled_posts.stuck_after).
        # Only on the post this attempt is sending (PROCESSING, under its publishing lock).
        ScheduledPost.objects.filter(id=post_id, status=ScheduledPost.Status.PROCESSING).update(
            error_log=f"Retry {attempts}: {exc}", **changes,
        )
        base_delay = BACKOFF[self.request.retries] if route == DIRECT else 60 * (2 ** self.request.retries)
        # Respect a longer wait requested by the provider, up to the existing safety cap.
        countdown = max(
            base_delay,
            min(exc.retry_after or 0, int(LONGEST_RETRY_COUNTDOWN.total_seconds())),
        )
        raise self.retry(exc=exc, countdown=countdown)

    except social.OutcomeUnknownError as exc:
        # Never retried: the post may already be public. A person checks and retries.
        logger.error("publish.outcome_unknown post_id=%s detail=%s", post_id, exc.detail)
        _fail_post(post_id, error_log=str(exc))
        raise

    except social.PermanentError as exc:
        # A clear refusal of this attempt. But if an earlier attempt with the same key is unclear, the
        # refusal may be the provider's answer to a repeated key (its code is not documented): it may be out.
        code = codes.OUTCOME_UNKNOWN if unclear_before else exc.code
        logger.error("publish.rejected post_id=%s code=%s detail=%s", post_id, code, exc.detail)
        _fail_post(
            post_id,
            retry_count=F('retry_count') + 1,
            publish_key_unclear=unclear_before,
            error_log=f"{code} ({exc.detail})" if exc.detail else code,
        )
        raise

    except PostConfigurationError:
        # Already persisted as FAILED above; deterministic, so never retried.
        raise

    except Exception as e:
        logger.error(
            "❌ [WORKER] Critical failure: %s sending=%s published=%s", type(e).__name__, sending, published,
        )
        if published:
            # Out, and only recording it failed (the row is still there): never "try again", or the
            # user's retry publishes a second copy. publish_key_unclear stays set from before the call.
            error_log = f"{codes.OUTCOME_UNKNOWN} (published, not recorded: {type(e).__name__})"
        elif sending:
            # Inside the provider call the request may already have published: never "try again".
            error_log = f"{codes.OUTCOME_UNKNOWN} (critical {type(e).__name__})"
        else:
            # Before the call: «it may be out» if an earlier attempt with this key may have published.
            # Read under the row lock when this attempt got that far; if not (a database error before
            # it), the row decides in the UPDATE, before this attempt could set the flag.
            error_log = f"Critical: {str(e)}"
            unclear = _unclear_log(f"critical {type(e).__name__}")
            if loaded:
                error_log = unclear if unclear_before else error_log
            else:
                error_log = _unless_unclear(error_log, unclear)
        changes = {'error_log': error_log}
        if loaded and not unclear_before and not sending and not published:
            # This attempt set the flag before a call it never made: nothing went out with this key, and
            # the flag would count it as «may be out» (integrations.admin.posts_in_flight).
            changes['publish_key_unclear'] = False
        # Not loaded: this copy may be a late one of a post that is out or moved on (_fail_post).
        _fail_post(post_id, unread=not loaded, **changes)
        # Re-raised so Celery records FAILURE instead of reporting a silent SUCCESS.
        raise

    finally:
        try:
            locks.delete(lock_id)
        except Exception as exc:
            # Its TTL frees it; the error must not hide the task's own outcome.
            logger.warning("publish.lock_release_failed post_id=%s error=%s", post_id, type(exc).__name__)

# --- The link of a post that went out without one ---
# TikTok accepts the video and processes it afterwards: the post is PUBLISHED with no `post_url`
# (PublishResult.pending). fill_post_links asks the provider for it later.
# How long after it went out a post is still asked about. A link that has not come by then is not
# coming by itself (a private TikTok video has none until the person makes it public).
POST_LINK_WINDOW = timedelta(hours=48)
# The provider needs a moment before it knows (Ayrshare: «usually 1-2 minutes»).
POST_LINK_FIRST_CHECK = timedelta(minutes=2)
# Provider calls per run, and how many posts a run looks at to find them.
POST_LINK_BATCH = 20
POST_LINK_CANDIDATES = 500
# A run stops asking after this long: a provider that answers slowly must not hold the worker
# (the one that ingests) for the whole batch.
POST_LINK_RUN_SECONDS = 60
# After a provider that did not answer (or an unexpected error): asked again on the next run, not
# after the pause of a post whose provider said «no link yet».
POST_LINK_RETRY_SECONDS = 4 * 60


def _post_link_key(post_id):
    return f"posts:link_asked:{post_id}"


def _post_link_pause(age):
    """
    Seconds until a post is asked about again: every run while the link is likely to come (the
    first half hour), every half hour for six hours, then every two hours. About 40 calls per
    post in the whole window, instead of one every run.
    """
    if age < timedelta(minutes=30):
        return 4 * 60
    if age < timedelta(hours=6):
        return 29 * 60
    return 119 * 60


def _post_link_mark(post_id, seconds):
    """The post is not asked about again for ``seconds``, whatever its mark said. Best effort."""
    from django.core.cache import cache

    try:
        cache.set(_post_link_key(post_id), 1, seconds)
    except Exception as exc:
        logger.warning("publish.link_mark_failed error=%s", type(exc).__name__)


@celery_app.task(name='apps.videos.tasks.fill_post_links')
def fill_post_links():
    """
    Fills `post_url` of the posts that went out without a link (TikTok, or any network whose
    answer had none): for each PUBLISHED post of the last POST_LINK_WINDOW with no link and an
    id at the provider, one read-only call (SocialProvider.post_link). Runs on the beat
    (`fill-post-links`).

    - It never publishes and never changes a status: the only write is `post_url`, on a post that
      is still PUBLISHED, still has no link and still has the same `external_id`.
    - One call per post per run, POST_LINK_BATCH calls per run at most (and no new call after
      POST_LINK_RUN_SECONDS), newest posts first; a
      post just asked about is not asked again until _post_link_pause passed (a mark in the
      cache, taken with `add`: two runs at once ask once; with the cache down, nobody asks).
    - A provider that does not answer (or is not configured) is left alone for the rest of the
      run, and the post it was asked about is asked about again on the next one. A video the
      network could not process is logged once and not asked about again. Posts sent straight to the network (`publish_route` direct) have no provider to ask.
    """
    from django.core.cache import cache

    from apps.integrations import social
    from apps.integrations.social import errors as codes
    from apps.integrations.social.direct import DIRECT

    now = timezone.now()
    missing = Q(post_url__isnull=True) | Q(post_url='')
    candidates = (
        ScheduledPost.objects.filter(
            missing, status=ScheduledPost.Status.PUBLISHED,
            updated_at__gt=now - POST_LINK_WINDOW, updated_at__lte=now - POST_LINK_FIRST_CHECK,
        )
        .exclude(external_id__isnull=True).exclude(external_id='').exclude(publish_route=DIRECT)
        .order_by('-updated_at')
        .values_list('id', 'platform', 'external_id', 'updated_at', 'video_clip__project__workspace_id')
    )[:POST_LINK_CANDIDATES]

    profiles, down = {}, set()
    asked = filled = 0
    started = time.monotonic()
    for post_id, platform, external_id, published_at, workspace_id in candidates:
        if asked >= POST_LINK_BATCH or time.monotonic() - started > POST_LINK_RUN_SECONDS:
            break
        if workspace_id not in profiles:
            profiles[workspace_id] = social.ready_profile(workspace_id)
        profile = profiles[workspace_id]
        if profile is None or profile.provider in down:
            continue
        try:
            if not cache.add(_post_link_key(post_id), 1, _post_link_pause(now - published_at)):
                continue  # asked a moment ago (or the cache is down: nobody asks)
        except Exception as exc:
            logger.warning("publish.link_mark_failed error=%s", type(exc).__name__)
            break
        asked += 1
        try:
            link = social.provider_for(profile).post_link(profile, platform, external_id)
        except social.RetryableError as exc:
            # The provider is not answering: the rest of its posts wait for the next run, and this
            # one is asked about again soon (its mark was taken for a provider that answers).
            logger.warning("publish.link_unavailable provider=%s detail=%s", profile.provider, exc.detail)
            down.add(profile.provider)
            _post_link_mark(post_id, POST_LINK_RETRY_SECONDS)
            continue
        except social.SocialProviderError as exc:
            logger.warning(
                "publish.link_not_read post_id=%s provider=%s code=%s detail=%s",
                post_id, profile.provider, exc.code, exc.detail,
            )
            if exc.code == codes.PROVIDER_NOT_CONFIGURED:
                down.add(profile.provider)
            continue
        except Exception as exc:
            logger.error("publish.link_not_read post_id=%s provider=%s error=%s", post_id, profile.provider, type(exc).__name__)
            _post_link_mark(post_id, POST_LINK_RETRY_SECONDS)
            continue
        if link is None:
            continue  # this provider cannot tell later
        if link.post_url:
            # Only the link, and only on the post as it was read: never a status, never a second link.
            written = ScheduledPost.objects.filter(
                missing, id=post_id, status=ScheduledPost.Status.PUBLISHED, external_id=external_id,
            ).update(post_url=link.post_url)
            if written:
                filled += 1
                logger.info("publish.link_filled post_id=%s provider=%s", post_id, profile.provider)
            else:
                # It moved on, or got its link, while the provider answered: nothing was written.
                logger.info("publish.link_not_stored post_id=%s provider=%s", post_id, profile.provider)
        elif link.failed:
            # The network could not process the video after accepting it. The post stays PUBLISHED
            # (a «Reintentar» would publish it again): this line, written once, is for a person to
            # look. Nobody asks about that post again: its mark lasts as long as the window.
            logger.warning("publish.link_network_failed post_id=%s provider=%s", post_id, profile.provider)
            _post_link_mark(post_id, int(POST_LINK_WINDOW.total_seconds()))
    logger.info("publish.links_asked asked=%d filled=%d", asked, filled)
    return f"Asked {asked}, filled {filled}."


# Social metadata (AICORE-17, ADR-013). One generation at a time per post, and
# the last generation kept until its output moderation passes, so a moderation
# retry never pays for a second generation.
SEO_LOCK_TTL_SECONDS = 600
SEO_PENDING_TTL_SECONDS = 3600
# A newer request (a «Regenerar») that finds the lock held by a run serving an older one waits for
# it (_seo_wait_for_lock): re-queued every SEO_BUSY_COUNTDOWN_SECONDS (up to 20 % more) until it
# waited AI_SEO_LOCK_WAIT_SECONDS. Then its request ends as a failure (SEO_BUSY_CODE).
SEO_BUSY_COUNTDOWN_SECONDS = 20
SEO_BUSY_CODE = 'seo_busy'


@celery_app.task(name='apps.videos.tasks.process_video_seo', bind=True, max_retries=3)
def process_video_seo(
    self, post_id, capacity_waited_s=0.0, regenerate=False, lock_waited_s=0.0, request_at=None, **unknown,
):
    """
    Caption and hashtags for one ScheduledPost from the clip's own transcript,
    for the post's platform (AICORE-17, ADR-013).

    - Idempotent: a post that already has them is not sent to the LLM again,
      unless ``regenerate`` (an explicit user request).
    - One generation at a time per post (Redis lock). A newer request than the
      one the lock's holder serves waits for it (``lock_waited_s``, and
      ``request_at``: the request it waits with), instead of being dropped.
    - Only for a request on record: every message comes from
      signals.queue_post_seo, which stamps one, so a message delivered again
      after its request ended (``acks_late``) generates nothing.
    - Arguments it does not know (a message of a later release, during a
      deploy) are ignored, so a new argument never breaks an older worker.
    - The clip transcript is moderated before the call; the generated text
      before it is stored.
    - Every attempt writes an AIUsageRecord with stage ``seo``.
    - A final failure leaves the post FAILED with a static code in
      ``error_log``; non-retryable errors are not retried.
    """
    from django.utils.dateparse import parse_datetime

    from apps.core.security import ModerationError

    if unknown:
        logger.warning("seo.unknown_arguments post_id=%s names=%s", post_id, ",".join(sorted(unknown)))

    # The request this run serves (the post's seo_requested_at as it read it): its failure ends that
    # one, never a «Regenerar» that lands meanwhile (_fail_seo_post's cutoff).
    served = _ANY_REQUEST
    waited_with = parse_datetime(request_at) if request_at else None

    def request_over():
        # No request for this message to serve. A message that waited for the lock serves the one it
        # waited with; any other, the one on record (queue_post_seo stamped it before sending).
        # Over: the run that held the lock served it, a newer one replaced it (with a message of its
        # own), or it ended and this is the same message delivered again.
        over = served != waited_with if request_at else served is None
        if over:
            logger.info("seo.skipped post_id=%s reason=request_over", post_id)
        return over

    try:
        post = ScheduledPost.objects.select_related('video_clip__project').get(id=post_id)
        served = post.seo_requested_at
        if not regenerate and post.generated_caption and post.generated_hashtags:
            return "SEO Already Generated"
        if request_over():
            return "SEO Skipped"
        with _seo_post_lock(post_id, served) as acquired:
            if not acquired:
                holder = _seo_lock_serves(post_id)
                if holder is not _ANY_REQUEST and (holder is None or served > holder):
                    # A newer request than the one being generated (a «Regenerar» meanwhile): it waits.
                    return _seo_wait_for_lock(
                        post_id, served, lock_waited_s, self.request.retries, regenerate, capacity_waited_s,
                    )
                # Another worker is generating this post, for this same request, right now.
                logger.info("seo.skipped post_id=%s reason=locked", post_id)
                return "SEO Busy"
            post.refresh_from_db()
            served = post.seo_requested_at
            if post.status in _SEO_FROZEN_STATUSES:
                # Queued, publishing or out: its text is final, and no text is on its way.
                _end_seo_request(post_id)
                logger.info("seo.skipped post_id=%s reason=%s", post_id, post.status)
                return "SEO Skipped"
            if not regenerate and post.generated_caption and post.generated_hashtags:
                return "SEO Already Generated"  # finished by another run before the lock
            if request_over():
                return "SEO Skipped"  # served by another run before the lock
            if regenerate and self.request.retries == 0 and not capacity_waited_s:
                _seo_pending_clear(post_id)  # a fresh request, not a retry of this one
            return _generate_post_metadata(self, post, capacity_waited_s, regenerate)

    except ScheduledPost.DoesNotExist:
        # Deleted before or while it was generated (a discarded draft, a cancelled
        # post): nothing to write, and not a failure of the task.
        logger.info("seo.skipped post_id=%s reason=deleted", post_id)
        return "Post Deleted"

    except ModerationError as mod_exc:
        # Fail closed: no moderation verdict => content does not pass. Must stay above
        # the generic handler, which would retry blindly with a fixed countdown.
        logger.error(
            "🛡️ [SEO SECURITY] Moderation failed for post %s: code=%s retryable=%s retries=%s",
            post_id, mod_exc.code, mod_exc.retryable, self.request.retries,
        )
        if mod_exc.retryable and self.request.retries < self.max_retries:
            raise self.retry(countdown=_retry_countdown(self.request.retries))
        # Static code only: never the provider message or any user text.
        _fail_seo_post(post_id, mod_exc.code, cutoff=served)
        return "Moderation Failed"

    except AIError as exc:
        # Classified provider errors: auth, configuration and 4xx stop here.
        will_retry = exc.is_retryable and self.request.retries < self.max_retries
        logger.error(
            "seo.failed post_id=%s error=%s retry=%s", post_id, type(exc).__name__, will_retry
        )
        if will_retry:
            raise self.retry(countdown=_retry_countdown(self.request.retries))
        _fail_seo_post(post_id, f"seo_generation_failed:{type(exc).__name__}", cutoff=served)
        return "SEO Failed"

    except Exception as exc:
        will_retry = (
            _is_retryable_pipeline_error(exc) and self.request.retries < self.max_retries
        )
        logger.error(
            "seo.failed post_id=%s error=%s retry=%s", post_id, type(exc).__name__, will_retry
        )
        if will_retry:
            raise self.retry(countdown=_retry_countdown(self.request.retries))
        _fail_seo_post(post_id, f"seo_failed:{type(exc).__name__}", cutoff=served)
        raise


# Codes this task writes to error_log; a later successful generation clears them.
_SEO_FAILURE_CODES = (
    'seo_no_clip_transcript', 'content_blocked', 'generated_content_blocked', 'capacity_timeout',
)


# Publishing started or finished: SEO never changes these posts, not even their status
# (_fail_seo_post, scheduled_posts.fail_lost_ai_texts).
_SEO_PUBLISHING_STATUSES = (ScheduledPost.Status.PROCESSING, ScheduledPost.Status.PUBLISHED)
# Their text is final: a QUEUED post too (the API says «su texto no cambia», and a PATCH is a 409),
# so what goes out is what the API showed once it was queued. The SEO run never writes their caption
# or hashtags, and its request ends (_end_seo_request). A post that waits for its text is never
# queued (scheduled_posts.waits_for_ai_text), and the worker sends one back to SCHEDULED.
_SEO_FROZEN_STATUSES = (ScheduledPost.Status.QUEUED, *_SEO_PUBLISHING_STATUSES)


# _fail_seo_post without a cutoff: whatever request the post has ends.
_ANY_REQUEST = object()


def _fail_seo_post(post_id, code, redispatch=True, cutoff=_ANY_REQUEST):
    """
    FAILED with a static code, unless publishing already started or finished
    (_SEO_PUBLISHING_STATUSES): a post published with another caption must never
    turn FAILED because of SEO. A QUEUED post is failed like a SCHEDULED one: its
    text does not change either way, and with no text at all it would go out empty.
    A failed regeneration keeps the caption it was replacing, and the post keeps
    its status: it can still be published. A DRAFT stays a DRAFT with the code
    (the API shows `seo_status: "failed"`): it was not going out, and the user
    writes the text and sends it. A post with a text of its own (a caption or
    hashtags: scheduled_posts.HAS_TEXT, the rule of the API's _check_has_text)
    keeps its status too: it does not need the AI's. A post that FAILED to
    publish (`outcome_unknown`, `account_not_connected`…) keeps that failure:
    it is what the user must see before retrying («it may be out»). Either way
    the API request is over (`seo_requested_at`). Without ``redispatch`` the
    caller is the dispatcher (or the worker) and decides about sending it itself.

    ``cutoff``: only a request asked for no later than that ends: the expired
    ones of scheduled_posts.fail_lost_ai_texts, or the one the caller served
    (process_video_seo, a send the broker refused). None: the caller served no
    request, and only a post that has none takes the failure. Each change is
    one UPDATE with every condition in it, so a «Regenerar» (a newer request)
    or a text stored between the caller's read and this write leaves the post
    alone. Returns whether a request ended.
    """
    from apps.videos.services.scheduled_posts import HAS_TEXT, dispatch_after_ai_text

    posts = ScheduledPost.objects.filter(id=post_id).exclude(status__in=_SEO_PUBLISHING_STATUSES)
    if cutoff is None:
        posts = posts.filter(seo_requested_at__isnull=True)
    elif cutoff is not _ANY_REQUEST:
        posts = posts.filter(seo_requested_at__lte=cutoff)
    earlier_text = Q(generated_caption__gt='', generated_hashtags__isnull=False)
    seo_code = (
        Q(error_log__in=_SEO_FAILURE_CODES) | Q(error_log__startswith='seo_') | Q(error_log__startswith='moderation_')
    )
    publish_failure = Q(status=ScheduledPost.Status.FAILED, error_log__isnull=False) & ~seo_code
    if posts.filter(earlier_text).update(seo_requested_at=None):
        logger.warning("seo.regenerate_failed post_id=%s code=%s", post_id, code)
        ended = True
    elif posts.filter(publish_failure).update(seo_requested_at=None):
        logger.warning("seo.failed_kept post_id=%s code=%s", post_id, code)
        ended = True
    else:
        keeps = Q(status=ScheduledPost.Status.DRAFT) | HAS_TEXT
        ending = posts.exclude(earlier_text).exclude(publish_failure)
        # The post this write fails (it was going out, with no text): its people are told once.
        # The same rule as the UPDATE below, which then finds nothing left to end.
        newly_failed = bool(
            ending.exclude(status=ScheduledPost.Status.FAILED)
            .annotate(fails=Case(When(keeps, then=Value(False)), default=Value(True), output_field=BooleanField()))
            .filter(fails=True)
            .update(status=ScheduledPost.Status.FAILED, error_log=code, seo_requested_at=None)
        )
        if newly_failed:
            _notify_post_failed(post_id)
        # Only a post that keeps its status (already FAILED, a draft, one with a text): never a new failure.
        ended = newly_failed or bool(ending.filter(Q(status=ScheduledPost.Status.FAILED) | keeps).update(
            status=Case(When(keeps, then=F('status')), default=Value(ScheduledPost.Status.FAILED)),
            error_log=code,
            seo_requested_at=None,
        ))
    if redispatch:
        # A post that waited for the text and still goes out (its earlier text) does not wait for the beat.
        dispatch_after_ai_text(post_id)
    return ended


def _end_seo_request(post_id):
    """
    No text is coming for a post that is queued, publishing or out (_SEO_FROZEN_STATUSES): its
    request ends, so the API stops showing it `pending` and a retry of that post (back to SCHEDULED)
    does not wait for it (scheduled_posts.waits_for_ai_text).
    """
    ScheduledPost.objects.filter(id=post_id, status__in=_SEO_FROZEN_STATUSES).update(seo_requested_at=None)


def _recover_seo_failed_post(post_id):
    """
    A post an earlier SEO failure left FAILED is recoverable (ADR-013): back to
    DRAFT, so the user reviews the caption and schedules it again. It is never
    re-scheduled on its own. A DRAFT that kept the failure loses it. Publishing
    failures are not touched.
    """
    seo_codes = (
        Q(error_log__in=_SEO_FAILURE_CODES)
        | Q(error_log__startswith='seo_')
        | Q(error_log__startswith='moderation_')
    )
    ScheduledPost.objects.filter(
        seo_codes, id=post_id, status__in=(ScheduledPost.Status.FAILED, ScheduledPost.Status.DRAFT),
    ).update(status=ScheduledPost.Status.DRAFT, error_log=None)


def _seo_lock_key(post_id):
    return f"lock:seo:post:{post_id}"


@contextmanager
def _seo_post_lock(post_id, served=None):
    """
    Yields whether this worker holds the post; Redis down is a retryable error.
    The lock's value names the request it serves («<token>|<seo_requested_at>»,
    empty for none): a newer request that finds it held waits (_seo_lock_serves).
    """
    import redis

    from apps.videos.services.ai.errors import RetryableAIError
    from apps.videos.services.ai.project_lock import get_redis_client

    lock = get_redis_client().lock(_seo_lock_key(post_id), timeout=SEO_LOCK_TTL_SECONDS)
    token = f"{uuid.uuid4().hex}|{served.isoformat() if served is not None else ''}"
    try:
        acquired = lock.acquire(blocking=False, token=token)
    except redis.exceptions.RedisError as exc:
        raise RetryableAIError(
            f"Redis unavailable, cannot lock post {post_id}", provider="redis"
        ) from exc
    try:
        yield acquired
    finally:
        if acquired:
            try:
                lock.release()
            except redis.exceptions.LockError:
                logger.warning("seo.lock_not_owned post_id=%s", post_id)


def _seo_lock_serves(post_id):
    """
    The request the run holding the post's lock serves (the value _seo_post_lock
    wrote): its seo_requested_at, or None (it served none, or the lock is free
    now). _ANY_REQUEST when that cannot be told: a lock of an earlier release,
    or Redis did not answer.
    """
    from django.utils.dateparse import parse_datetime

    from apps.videos.services.ai.project_lock import get_redis_client

    try:
        raw = get_redis_client().get(_seo_lock_key(post_id))
    except Exception as exc:
        logger.warning("seo.lock_unreadable post_id=%s error=%s", post_id, type(exc).__name__)
        return _ANY_REQUEST
    if raw is None:
        return None
    _, separator, stamp = (raw.decode() if isinstance(raw, bytes) else str(raw)).partition('|')
    if not separator:
        return _ANY_REQUEST
    return parse_datetime(stamp) if stamp else None


def _seo_wait_for_lock(post_id, served, waited_s, retries, regenerate, capacity_waited_s):
    """
    The run holding the post's lock serves an older request: this newer one
    (``served``) runs once that one is done, instead of being dropped. Re-queued
    after SEO_BUSY_COUNTDOWN_SECONDS plus up to 20 % jitter, with the request it
    waits with (``request_at``: if that request is over by then, it stops). Once
    it waited AI_SEO_LOCK_WAIT_SECONDS its request ends as a failure
    (SEO_BUSY_CODE): the post shows it failed, and «Regenerar» asks again.
    """
    if waited_s >= settings.AI_SEO_LOCK_WAIT_SECONDS:
        logger.warning("seo.lock_timeout post_id=%s waited_s=%.1f", post_id, waited_s)
        _fail_seo_post(post_id, SEO_BUSY_CODE, cutoff=served)
        return "Lock Timeout"
    countdown = SEO_BUSY_COUNTDOWN_SECONDS * (1 + random.uniform(0, 0.2))
    logger.info("seo.waiting_for_lock post_id=%s waited_s=%.1f countdown_s=%.1f", post_id, waited_s, countdown)
    kwargs = {'lock_waited_s': round(waited_s + countdown, 1), 'request_at': served.isoformat()}
    if regenerate:
        kwargs['regenerate'] = True
    if capacity_waited_s:
        kwargs['capacity_waited_s'] = capacity_waited_s
    process_video_seo.apply_async(args=[post_id], kwargs=kwargs, countdown=countdown, retries=retries)
    return "Waiting for lock"


def _seo_pending_key(post_id):
    return f"seo:pending:{post_id}"


def _seo_pending_get(post_id):
    from apps.videos.services.ai.project_lock import get_redis_client

    raw = get_redis_client().get(_seo_pending_key(post_id))
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _seo_pending_set(post_id, data):
    from apps.videos.services.ai.project_lock import get_redis_client

    try:
        get_redis_client().set(
            _seo_pending_key(post_id), json.dumps(data), ex=SEO_PENDING_TTL_SECONDS
        )
    except Exception as exc:  # the result is still used right away
        logger.warning("seo.pending_not_saved post_id=%s error=%s", post_id, type(exc).__name__)


def _seo_pending_clear(post_id):
    from apps.videos.services.ai.project_lock import get_redis_client

    try:
        get_redis_client().delete(_seo_pending_key(post_id))
    except Exception as exc:
        logger.warning("seo.pending_not_cleared post_id=%s error=%s", post_id, type(exc).__name__)


def _generate_post_metadata(task, post, capacity_waited_s, regenerate=False):
    """Generates (or reuses the pending generation), moderates the output and stores it."""
    from django.db.models import DateTimeField

    from apps.core.security import AI_Security_Shield, UnsafeContentError
    from apps.videos.services.scheduled_posts import dispatch_after_ai_text, keep_ai_text
    from apps.videos.services.seo_engine import SocialMetadata

    pending = _seo_pending_get(post.id)
    # The clip the text was written for, with the trim it had then: only when this run generated it.
    # A run that picks up a pending generation (a moderation retry) has not read the clip, and
    # reading it later can find it gone (deleted with its post while the moderation answered).
    clip = None
    if pending is None:
        outcome = _generate_social_metadata(task, post, capacity_waited_s, regenerate)
        if isinstance(outcome, str):  # waiting for capacity, or the post already failed
            return outcome
        pending = outcome
        clip = post.video_clip  # read by _generate_social_metadata: no query here
        _seo_pending_set(post.id, pending)

    metadata = SocialMetadata.model_validate(pending)
    try:
        AI_Security_Shield.check_content_safety(metadata.composed_caption())
    except UnsafeContentError:
        _seo_pending_clear(post.id)
        logger.error("seo.output_blocked post_id=%s", post.id)
        _fail_seo_post(post.id, "generated_content_blocked", cutoff=post.seo_requested_at)
        return "Security Abort"

    fields = {'generated_caption': metadata.caption, 'generated_hashtags': metadata.hashtags}
    # The request this run served ends (seo_requested_at as it read it under the lock). A newer one
    # (a «Regenerar» meanwhile) stays, and its own message generates again.
    served = post.seo_requested_at
    if served is not None:
        fields['seo_requested_at'] = Case(
            When(seo_requested_at__lte=served, then=Value(None)), default=F('seo_requested_at'),
            output_field=DateTimeField(),
        )
    if regenerate:
        # "Regenerar" replaces the text the user wrote too (empty: the API shows the AI's), unless the
        # user saved that text after asking for this one (`text_edited_at`,
        # services/scheduled_posts.update_post): then it stays.
        asked = Q(text_edited_at__isnull=True)
        if served is not None:
            asked |= Q(text_edited_at__lt=served)
        # A part the user had emptied over the AI's (`*_cleared`) is replaced too: the new text shows.
        fields.update(
            caption=Case(When(asked, then=Value('')), default=F('caption'), output_field=TextField()),
            hashtags=Case(When(asked, then=Value([], output_field=JSONField())), default=F('hashtags'), output_field=JSONField()),
            caption_cleared=Case(When(asked, then=Value(False)), default=F('caption_cleared'), output_field=BooleanField()),
            hashtags_cleared=Case(When(asked, then=Value(False)), default=F('hashtags_cleared'), output_field=BooleanField()),
        )
    target = ScheduledPost.objects.filter(id=post.id)
    if served is not None:
        # Only while its request is on record (this one, or a newer «Regenerar»): a request that ended
        # meanwhile (the post went out now with its own caption, scheduled_posts.update_post) waits for
        # no text, and the API already showed the post without it.
        target = target.filter(seo_requested_at__gte=served)
    stored = target.exclude(status__in=_SEO_FROZEN_STATUSES).update(**fields)
    if not stored:
        # Queued or publishing since this run read it (its text is final, _SEO_FROZEN_STATUSES), or its
        # request is over.
        over = served is not None and not ScheduledPost.objects.filter(id=post.id, seo_requested_at__gte=served).exists()
        if clip is not None and not ScheduledPost.objects.filter(id=post.id).exists():
            # Its draft was discarded while the model answered: the text is paid for and moderated, so
            # the next draft of this clip and network takes it instead of generating again
            # (scheduled_posts.reusable_ai_text), as with a draft cancelled after its text landed.
            keep_ai_text(clip, post.platform, metadata.caption, metadata.hashtags, post.id)
        _seo_pending_clear(post.id)
        _end_seo_request(post.id)
        logger.info("seo.skipped post_id=%s reason=%s", post.id, 'request_over' if over else 'publishing')
        return "SEO Skipped"
    _recover_seo_failed_post(post.id)
    _seo_pending_clear(post.id)
    logger.info("seo.persisted post_id=%s hashtags=%d", post.id, len(metadata.hashtags))
    # A post that waited for this text to go out now (waits_for_ai_text) does not wait for the beat.
    dispatch_after_ai_text(post.id)
    return "SEO Success"


def _generate_social_metadata(task, post, capacity_waited_s, regenerate=False):
    """
    One paid generation: clip transcript, capacity, input moderation, LLM call
    and usage rows. Returns the metadata as a dict, or a status string when the
    post waits for capacity or already failed.
    """
    from apps.core.security import AI_Security_Shield, ModerationError, UnsafeContentError
    from apps.videos.services.seo_engine import (
        SEOOptimizationService,
        SocialMetadataRequest,
        clip_transcript,
    )

    clip = post.video_clip
    project = clip.project
    if not regenerate:
        # Written meanwhile for this clip and network (another post of it, or a draft discarded while
        # its text was generated): the rule create_posts applies, checked again when the run starts.
        # A «Regenerar» asks for a new text, and always generates.
        reused = _reusable_metadata(post)
        if reused is not None:
            logger.info("seo.reused post_id=%s", post.id)
            return reused
    text = clip_transcript(project.transcript_data, clip.start_time, clip.end_time)
    if not text:
        # Never the whole project transcript as a substitute (ADR-013).
        logger.warning("seo.no_clip_transcript post_id=%s", post.id)
        _fail_seo_post(post.id, "seo_no_clip_transcript", cutoff=post.seo_requested_at)
        return "No Transcript"
    request = SocialMetadataRequest(
        clip_transcript=text,
        clip_title=clip.title or "",
        platform=post.platform,
        target_niche=(project.metadata or {}).get('niche') or 'general',
        language=getattr(settings, 'AI_SEO_LANGUAGE', 'es'),
    )

    # Capacity first (AICORE-11), so waiting for it never repeats the moderation call.
    gate = _capacity_gate()
    reservation, models = None, []
    if gate is not None:
        models = _selection_models(True)
        try:
            reservation = gate.reserve(_seo_demand(models, request), stage='seo')
        except CapacityUnavailable as capacity_exc:
            return _seo_wait_for_capacity(
                str(post.id), capacity_exc, capacity_waited_s, task.request.retries, regenerate,
                served=post.seo_requested_at,
            )

    try:
        AI_Security_Shield.check_content_safety(_seo_moderation_payload(request))
    except UnsafeContentError:
        _release_seo_capacity(gate, reservation)
        logger.error("seo.input_blocked post_id=%s", post.id)
        _fail_seo_post(post.id, "content_blocked", cutoff=post.seo_requested_at)
        return "Security Abort"
    except ModerationError:
        _release_seo_capacity(gate, reservation)  # the LLM was never called
        raise

    # The last look before the model: the capacity wait and the moderation took time, and a draft
    # discarded meanwhile (or a request replaced by a newer one) would hold this worker for a whole
    # model call, up to AI_LLM_TIMEOUT_SECONDS, for a text nobody stores.
    unwanted = _seo_unwanted(post)
    if unwanted:
        _release_seo_capacity(gate, reservation)
        return _drop_seo_generation(post, unwanted, 'before_model')

    def still_wanted():
        # Asked again between the primary and the fallback: a primary that hangs gives a minute to change one's mind.
        nonlocal unwanted
        unwanted = _seo_unwanted(post)
        return not unwanted

    service = SEOOptimizationService()
    service.before_fallback = still_wanted
    started = time.monotonic()
    try:
        result = service.generate_metadata(request)
    except Exception as exc:
        if gate is not None:
            gate.settle(reservation, _selection_failure_usage(models, exc))
        _record_call_failure(
            project.id, AIUsageRecord.Stage.SEO, AIUsageRecord.PipelineVersion.V2, exc,
            _llm_identity(getattr(settings, 'AI_DEFAULT_LLM_MODEL', 'unknown')), started,
        )
        if unwanted and getattr(exc, 'fallback_skipped', False) is True:
            # The primary failed and nobody waits for the text any more: not a failure of the post.
            return _drop_seo_generation(post, unwanted, 'before_fallback')
        raise
    if gate is not None:
        gate.settle(reservation, _llm_usage_by_model(models, result.attempts or [result.usage]))
    record_usages(
        project.id, AIUsageRecord.Stage.SEO, AIUsageRecord.PipelineVersion.V2,
        usages_for_success(result),
    )
    return result.data.model_dump()


def _reusable_metadata(post):
    """The text the AI already wrote for this post's clip and network, as SocialMetadata's dict, or None."""
    from apps.videos.services.scheduled_posts import reusable_ai_text
    from apps.videos.services.seo_engine import SocialMetadata

    found = reusable_ai_text(post.video_clip, post.platform)
    if not found:
        return None
    try:
        return SocialMetadata.model_validate({'caption': found[0], 'hashtags': list(found[1])}).model_dump()
    except Exception:
        return None  # a text of before the current rules (its hashtags, its length): generated again


def _seo_unwanted(post):
    """
    Why nobody waits any more for the text this run is about to pay for, or None. ``post`` is the
    row as the run read it under its lock (its `seo_requested_at` is the request it serves):
    `deleted` (a discarded draft, a cancelled post), its status once its text is final
    (_SEO_FROZEN_STATUSES), or `request_over` (the request ended, or a newer «Regenerar» replaced
    it: that one has its own message, which generates once this run frees the lock).
    """
    row = ScheduledPost.objects.filter(id=post.id).values_list('status', 'seo_requested_at').first()
    if row is None:
        return 'deleted'
    status, requested = row
    if status in _SEO_FROZEN_STATUSES:
        return status
    if requested != post.seo_requested_at:
        return 'request_over'
    return None


def _drop_seo_generation(post, reason, stage):
    """The run stops before a model call (``stage``) for ``reason`` (_seo_unwanted): nothing is written."""
    logger.info("seo.skipped post_id=%s reason=%s stage=%s", post.id, reason, stage)
    if reason == 'deleted':
        return "Post Deleted"
    _end_seo_request(post.id)  # only a post whose text is final: no text is coming for it
    return "SEO Skipped"


def _seo_moderation_payload(request):
    return "\n".join(part for part in (request.clip_title, request.clip_transcript) if part)


def _seo_demand(models, request):
    """
    SEO prompt ~ the clip title and transcript (~4 characters per token) plus the
    fixed prompt and output, on the primary and the fallback (refunded if unused).
    """
    tokens = (
        math.ceil((len(request.clip_transcript) + len(request.clip_title)) / 4)
        + settings.AI_CAPACITY_LLM_PROMPT_TOKENS
        + settings.AI_CAPACITY_LLM_OUTPUT_TOKENS
    )
    return {model: {'tokens': tokens, 'requests': 1} for model in models}


def _release_seo_capacity(gate, reservation):
    """Moderation stopped the post before the LLM call: the reservation goes back."""
    if gate is not None and reservation is not None:
        gate.settle(reservation, {
            bucket.model: {'tokens': 0, 'requests': 0} for bucket, _ in reservation.drawn
        })


def _seo_wait_for_capacity(post_id, exc, waited_s, retries, regenerate=False, served=_ANY_REQUEST):
    """
    Re-queues SEO generation after the capacity wait; fails the post past the max
    wait. The Celery retry count travels with the message: a call that keeps
    failing still runs out of retries even if capacity waits sit in between.
    """
    if waited_s + exc.wait_seconds > settings.AI_CAPACITY_MAX_WAIT_SECONDS:
        logger.error("seo.capacity_timeout post_id=%s waited_s=%.1f", post_id, waited_s)
        _fail_seo_post(post_id, 'capacity_timeout', cutoff=served)
        return "Capacity Timeout"
    countdown = _capacity_countdown(exc.wait_seconds)
    logger.info("seo.pending_capacity post_id=%s countdown_s=%.1f", post_id, countdown)
    kwargs = {'capacity_waited_s': round(waited_s + countdown, 1)}
    if regenerate:
        kwargs['regenerate'] = True  # or the re-queued run would see the old caption and stop
    process_video_seo.apply_async(
        args=[post_id], kwargs=kwargs, countdown=countdown, retries=retries,
    )
    return "Waiting for capacity"
