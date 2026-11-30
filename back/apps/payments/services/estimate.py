"""
Prices for the web app before anything is created (C1 and the dialogs of D):

- ``pricing_values``: the numbers of PricingEngine and the upload limits
  (GET /api/v1/pricing/), so the browser estimates with the same formula.
- ``estimate``: what a configuration would cost the active workspace, with
  its plan and its balance (POST /api/v1/pricing/estimate/). The price and
  its refusals are the creation's own (price_new_project, in
  apps/videos/services/render_pricing.py).
- ``review_eta_seconds``: how long the pipeline takes to leave a video ready
  for the review: a fixed part plus a part per second of video, fitted to the
  stage times of the latest projects (measured defaults while there are none).
"""
import math
import statistics
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from ..models import Wallet
from .movements import money
from .pricing_engine import FeatureNotAllowedError, PlanLimitExceededError, PricingEngine

FILE_DURATION_ERROR = "Mandá la duración del archivo, en segundos."

# "Saldo bajo" (map 1.11): below what an average video costs, 20 minutes at
# 720p with the plan's discount.
LOW_BALANCE_REFERENCE_SECONDS = 1200

# The stages before the review; how many recent projects, of how many days,
# the ETA reads; and how long its numbers are kept in the cache.
REVIEW_STAGES = ('audio_extracted', 'transcribed', 'moderated', 'clips_selected')
ETA_SAMPLES = 50
ETA_WINDOW_DAYS = 30
ETA_CACHE_KEY = 'pricing:review-eta-model'
ETA_CACHE_SECONDS = 300
# The time to the review is NOT proportional to the video: every project pays
# a fixed part (queueing each stage, the moderation and the selection calls)
# and only the rest grows with its length. Measured with the real providers
# (rehearsal 8, 2026-11-29): a 15 s video took 9.8 s and a 129 s one 17.7 s,
# that is about 9 s plus 0.07 s per second of video. A plain ratio said
# "2 min" for the second one. These two numbers are the estimate while there
# is no history, and the slope while the history has videos of one length only.
ETA_BASE_SECONDS = 9.0
ETA_SECONDS_PER_SECOND = 0.07
# Two projects need lengths at least this far apart to say how the time grows.
ETA_MIN_SPREAD_SECONDS = 5.0
# Fewer projects than this say too little: two of 15 and 21 s, one of them
# slow, would give a 10-minute video an estimate of over an hour. Until then
# the estimate is the measured defaults.
ETA_MIN_SAMPLES = 5
# The fit never leaves these: more than one second of processing per second
# of video, or a fixed part of more than five minutes, is a bad sample.
ETA_MAX_SECONDS_PER_SECOND = 1.0
ETA_MAX_BASE_SECONDS = 300.0
# The example projects of ``seed_demo`` carry example stage times, not
# measured ones: they are never read as history.
DEMO_FIXTURE_KEY = 'demo_fixture'


class EstimateRefused(Exception):
    def __init__(self, status, body):
        super().__init__(status)
        self.status = status
        self.body = body


def pricing_values():
    from apps.core.upload_limits import max_upload_bytes
    from apps.videos.serializers import UPLOAD_EXTENSIONS
    from apps.videos.services.ai.clip_length import selection_v2_enabled
    from apps.videos.services.ai.prompt_parser import prompt_max_chars
    from apps.videos.services.ai.selection_criteria import MAX_SELECTION_CRITERIA_CHARS
    from apps.videos.services.layout_auto import auto_layout_enabled
    from apps.videos.services import guided_zoom

    return {
        'base_cost_per_second_720p': money(PricingEngine.BASE_COST_PER_SECOND_720P),
        'resolution_multipliers': {key: money(value) for key, value in PricingEngine.RESOLUTION_MULTIPLIERS.items()},
        'feature_costs': {key: money(value) for key, value in PricingEngine.FEATURE_COSTS.items()},
        'link_flat_cost': money(PricingEngine.LINK_FLAT_COST),
        'min_cost': money(PricingEngine.MIN_COST),
        'token_price_usd': money(Decimal(settings.TOKEN_PRICE_USD)),
        'single_edit_max_duration_seconds': int(getattr(settings, 'AI_SINGLE_EDIT_MAX_DURATION_SECONDS', 600)),
        'upload_max_duration_seconds': int(getattr(settings, 'AI_UPLOAD_MAX_DURATION_SECONDS', 10800)),
        'upload_max_size_bytes': max_upload_bytes(),
        'upload_extensions': list(UPLOAD_EXTENSIONS),
        'selection_criteria_max_chars': MAX_SELECTION_CRITERIA_CHARS,
        'prompt_max_chars': prompt_max_chars(),
        'auto_layout_enabled': auto_layout_enabled(),
        # Selection v2 (AI_SELECTION_V2_ENABLED): the web app offers «Duración de
        # los clips» only with it, and the creation reads `clip_length` only then.
        'clip_length_enabled': selection_v2_enabled(),
        'guided_zoom_enabled': guided_zoom.is_enabled(),
    }


def low_balance_threshold(plan):
    rate = plan.base_discount_rate if plan is not None else Decimal('0')
    cost = (
        Decimal(LOW_BALANCE_REFERENCE_SECONDS) * PricingEngine.BASE_COST_PER_SECOND_720P
        * PricingEngine.RESOLUTION_MULTIPLIERS['720p'] * (Decimal('1') - rate)
    )
    return cost.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def _plan_refusal(exc, plan):
    """The 403 of a plan limit, with the ``code`` the web app opens D3 with."""
    from apps.videos.services.media_validation import _format_duration

    code = getattr(exc, 'code', None)
    if code == 'duration':
        limit = plan.max_video_duration_seconds
        body = {'error': f"Tu plan {plan.name} permite videos de hasta {_format_duration(limit)}.", 'limit': limit}
    elif code == 'resolution':
        body = {'error': f"Tu plan {plan.name} renderiza hasta {plan.max_resolution}.", 'limit': plan.max_resolution}
    elif code == 'seo':
        body = {'error': f"Tu plan {plan.name} no incluye el SEO."}
    else:
        code, body = 'plan_limit', {'error': f"Tu plan {plan.name} no permite esta configuración."}
    return EstimateRefused(403, {**body, 'code': code})


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _review_samples():
    """
    ``[(video seconds, seconds the stages before the review took)]`` of the
    latest ETA_SAMPLES projects of the last ETA_WINDOW_DAYS that got there
    (``metadata['stage_durations']`` and the seconds priced), without the
    example projects of the demo.
    """
    from apps.videos.models import VideoProject

    since = timezone.now() - timedelta(days=ETA_WINDOW_DAYS)
    rows = (
        VideoProject.objects.filter(created_at__gte=since, metadata__stage_durations__has_key=REVIEW_STAGES[-1])
        .exclude(metadata__has_key=DEMO_FIXTURE_KEY)
        .order_by('-created_at')
        .values_list('metadata__stage_durations', 'metadata__priced_duration_s', 'metadata__source_media__duration_s')
        [:ETA_SAMPLES]
    )
    samples = []
    for stages, priced, measured in rows:
        video = priced if _number(priced) and priced > 0 else measured
        if not isinstance(stages, dict) or not _number(video) or video <= 0:
            continue
        spent = [stages.get(stage) for stage in REVIEW_STAGES]
        if all(_number(seconds) and seconds >= 0 for seconds in spent):
            samples.append((float(video), float(sum(spent))))
    return samples


def fit_review_model(samples):
    """
    ``(base seconds, seconds per second of video)`` that best describes
    ``samples``, or None with fewer than ETA_MIN_SAMPLES. A robust line
    (Theil-Sen): the median of the slopes between every two projects of
    different length, then the median of what is left as the fixed part, so
    one slow project does not move the estimate. The slope stays between 0
    and ETA_MAX_SECONDS_PER_SECOND and the fixed part between 0 and
    ETA_MAX_BASE_SECONDS. With videos of one length only, the slope is
    ETA_SECONDS_PER_SECOND.
    """
    if len(samples) < ETA_MIN_SAMPLES:
        return None
    slopes = [
        (spent_b - spent_a) / (video_b - video_a)
        for index, (video_a, spent_a) in enumerate(samples)
        for video_b, spent_b in samples[index + 1:]
        if abs(video_b - video_a) >= ETA_MIN_SPREAD_SECONDS
    ]
    slope = statistics.median(slopes) if slopes else ETA_SECONDS_PER_SECOND
    slope = min(max(0.0, slope), ETA_MAX_SECONDS_PER_SECOND)
    base = statistics.median(spent - slope * video for video, spent in samples)
    base = min(max(0.0, base), ETA_MAX_BASE_SECONDS)
    if not (math.isfinite(base) and math.isfinite(slope)):
        return None
    return (base, slope)


def _review_model():
    """The model of the history, or the measured defaults while it is too short."""
    return fit_review_model(_review_samples()) or (ETA_BASE_SECONDS, ETA_SECONDS_PER_SECOND)


def review_eta_model():
    """
    ``(base seconds, seconds per second of video)`` of ``_review_model``. It
    is the same for every estimate and moves slowly: it is kept in the default
    cache for ETA_CACHE_SECONDS, so the projects are read at most once in that
    time (a cache that does not answer is a miss, and it is computed again).
    """
    cached = cache.get(ETA_CACHE_KEY)
    if isinstance(cached, dict) and _valid_model(cached.get('model')):
        return tuple(cached['model'])
    model = _review_model()
    cache.set(ETA_CACHE_KEY, {'model': list(model)}, ETA_CACHE_SECONDS)
    return model


def _valid_model(model):
    return (
        isinstance(model, (list, tuple)) and len(model) == 2
        and all(_number(part) and part >= 0 for part in model)
    )


_READ_MODEL = object()


def review_eta_seconds(duration_seconds, model=_READ_MODEL):
    """
    Seconds until a video of ``duration_seconds`` is ready for the review:
    the fixed part plus the part that grows with its duration, at least 1.
    Only the stages' own time, not the wait in the queue. None for 0 s or for
    a number too large to be a duration.

    ``model``: the one ``review_eta_model`` gave, for a caller that estimates
    many videos in a row and reads it once.
    """
    if not _number(duration_seconds) or duration_seconds <= 0:
        return None
    if model is _READ_MODEL:
        model = review_eta_model()
    if not _valid_model(model):
        return None
    base, per_second = model
    try:
        return max(1, int(round(base + per_second * duration_seconds)))
    except (OverflowError, ValueError):
        return None


def estimate(workspace, *, source, duration_seconds=None, render_resolution=None, use_seo=False):
    """
    The contract's ``Estimate`` for ``workspace``, or EstimateRefused (400 or
    403): price_new_project, the price the creation reserves, with its refusals.
    """
    from apps.videos.services.render_pricing import NewProjectRefused, price_new_project

    plan = workspace.subscription_plan
    if source == 'file' and duration_seconds is None:
        raise EstimateRefused(400, {'duration_seconds': [FILE_DURATION_ERROR]})
    try:
        price = price_new_project(
            plan=plan, source=source, resolution=render_resolution or '720p',
            duration_seconds=duration_seconds, use_seo=bool(use_seo),
        )
    except NewProjectRefused as refused:
        raise EstimateRefused(400, refused.body)
    except (PlanLimitExceededError, FeatureNotAllowedError) as exc:
        raise _plan_refusal(exc, plan)
    eta = review_eta_seconds(int(duration_seconds)) if source == 'file' else None

    available = (
        Wallet.objects.filter(workspace_id=workspace.pk).values_list('available_balance', flat=True).first()
        or Decimal('0')
    )
    return {
        'base_cost': money(price.base),
        'add_ons_cost': money(price.add_ons),
        'discount_rate': money(plan.base_discount_rate if plan is not None else Decimal('0')),
        'discount_amount': money(max(Decimal('0'), price.base + price.add_ons - price.total)),
        'total': money(price.total),
        'available_balance': money(available),
        'balance_after': money(available - price.total),
        'sufficient': available >= price.total,
        'has_watermark': plan.has_watermark if plan is not None else True,
        'eta_seconds': eta,
    }
