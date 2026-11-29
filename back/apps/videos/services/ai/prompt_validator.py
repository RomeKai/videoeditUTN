"""
Prompt-to-Edit, second half (PTE-01b, #73): the config parsed from the user's
prompt is checked against the workspace plan and applied to the project at the
start of ingestion. Selection and render then run unchanged.

Decisions:

- **When it is parsed:** as the first step of the ingestion task, never inside
  the upload request, so creating a project does not depend on the LLM
  provider being up. The outcome is stored in ``metadata['pte']`` (visible in
  the project detail): ``applied`` (what changed), ``ignored`` (field and
  reason) and ``status``.
- **Plan:** the plan-gated requests (resolution and paid add-ons) are checked
  with ``PricingEngine`` against the workspace plan. What the plan forbids is
  ignored with reason ``plan``; it never fails the request.
- **Price:** the tokens were reserved when the project was created, so a
  request the plan allows but that would raise the price is ignored with
  reason ``cost``: a prompt never changes what the user pays.
- **Explicit wins:** a setting the user sent explicitly in the request is
  kept; the parsed value is ignored with reason ``explicit``.
- **Speaker tracking:** ``speaker_tracking=true`` without a layout in the
  prompt also sets ``render_layout='active'`` (the layout that follows the
  speaker), as the creation request does; an explicit layout still wins.
- **Clip length (selection v2):** with ``AI_SELECTION_V2_ENABLED``, "clips de
  30 segundos" sets ``metadata['clip_length']`` (the nearest range) and is no
  longer listed as unsupported. It does not change what was reserved at
  creation: the render is priced later by the seconds of the clips, and the
  review shows that price before the user approves.
- **What the product cannot do:** an ask no setting covers (background music,
  the brand's logo, a clip length...) is listed in ``ignored`` with reason
  ``unsupported``: the ones the fixed vocabulary names in the prompt
  (``prompt_hints.unsupported_asks``) by their key. With
  ``AI_PTE_MODEL_NOT_APPLIED`` on (off by default: never run against the
  real model), whatever else the model reports (``ProjectConfig.not_applied``)
  is added as ``field='other'`` with its ``text``. The screen never says everything was applied when the request had
  words that mapped to nothing.
- **Parser failure:** the project continues with its defaults; ``status`` is
  ``failed`` with a static ``error_code``. Usage rows are recorded either way.

Nothing the user or the model wrote is logged.
"""

import logging
import re
import math
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional

from django.db import transaction

from apps.videos.services.ai.contracts import PLAN_GATED_FIELDS, ProjectConfig

logger = logging.getLogger(__name__)

# ProjectConfig fields stored in VideoProject.metadata instead of a column.
METADATA_FIELDS = frozenset({
    "max_clips", "selection_criteria", "render_resolution", "use_seo", "use_ai_thumbnail",
    "clip_length",
})
# Base the creation price is computed with (the view passes no paid add-ons and
# no resolution tier PricingEngine knows, i.e. the 720p multiplier).
_BASE_RESOLUTION = "720p"
# Price comparisons only need relative costs; a known duration is not required.
_PRICE_PROBE_SECONDS = 60
# The layout that follows the speaker (VideoProject.Layout.ACTIVE).
SPEAKER_LAYOUT = "active"


@dataclass
class ValidationOutcome:
    applied: Dict[str, Any] = field(default_factory=dict)
    ignored: List[Dict[str, str]] = field(default_factory=list)


UNSUPPORTED_REASON = "unsupported"
OTHER_FIELD = "other"


def unsupported_entries(prompt: Any, config: ProjectConfig, outcome: ValidationOutcome) -> List[Dict[str, str]]:
    """
    ``ignored`` entries (reason ``unsupported``) for what the request asks and
    no setting covers.

    - The asks the fixed vocabulary names in the prompt, by key. Always.
    - With ``AI_PTE_MODEL_NOT_APPLIED`` on, the phrases the model reported
      (``config.not_applied``) as ``field='other'`` with their ``text``, but
      only the ones that say something new (``_reported_phrases``).
    """
    from apps.videos.services.ai.clip_length import selection_v2_enabled
    from apps.videos.services.ai.prompt_hints import unsupported_asks
    from apps.videos.services.ai.prompt_parser import model_not_applied_enabled

    asks = unsupported_asks(prompt)
    if selection_v2_enabled() and "clip_length" in set(outcome.applied) | {item["field"] for item in outcome.ignored}:
        # Selection v2 has a setting for it, and this request's length was
        # read: applied, or ignored for its own reason (sent explicitly).
        asks = [key for key in asks if key != "clip_duration"]
    entries = [{"field": key, "reason": UNSUPPORTED_REASON} for key in asks]
    if model_not_applied_enabled():
        entries += [
            {"field": OTHER_FIELD, "reason": UNSUPPORTED_REASON, "text": phrase}
            for phrase in _reported_phrases(prompt, config, outcome)
        ]
    return entries


_WORD = re.compile(r"\w+")
_CLIP_COUNT = re.compile(r"\b(?:\d+|un|una|dos|tres|cuatro|cinco)\s+(?:clips?|cortes?|videos?)\b")
_SUBTITLE_WORD = re.compile(r"\b(?:subtitul\w*|subs|letras?)\b")


def _reported_phrases(prompt: Any, config: ProjectConfig, outcome: ValidationOutcome) -> List[str]:
    """
    The phrases of ``config.not_applied`` worth showing. The model may list
    there what it also applied, or what nobody asked: a phrase is dropped when

    - it is not made of the request's own words (the model made it up);
    - the fixed vocabulary reads it as a known ask: the vocabulary already
      listed it if the request has it, and if it does not, nobody asked;
    - it names something that ended in ``applied`` or ``ignored``: an option
      the hints recognise, the number of clips, the subtitles, or the words of
      the selection criterion.
    """
    from apps.videos.services.ai.prompt_hints import normalize, recognised_options, unsupported_asks

    request_words = set(_WORD.findall(normalize(prompt)))
    handled = set(outcome.applied) | {item["field"] for item in outcome.ignored}
    criteria = normalize(outcome.applied.get("selection_criteria") or config.selection_criteria or "")
    phrases: List[str] = []
    for phrase in config.not_applied or ():
        text = normalize(phrase)
        words = _WORD.findall(text)
        if not words or not set(words) <= request_words:
            continue
        if unsupported_asks(phrase):
            continue
        options = recognised_options(phrase)
        if options and set(options) <= handled:
            continue
        if "max_clips" in handled and _CLIP_COUNT.search(text):
            continue
        if _SUBTITLE_WORD.search(text) and any(name.startswith("subtitle_") or name == "add_subtitles" for name in handled):
            continue
        if criteria and (text in criteria or criteria in text):
            continue
        phrases.append(phrase)
    return phrases


class ConfigValidator:
    """Cuts a parsed ProjectConfig down to what the plan, the price and the request allow."""

    @classmethod
    def validate(
        cls,
        config: ProjectConfig,
        plan: Any,
        explicit_fields: Iterable[str] = (),
    ) -> ValidationOutcome:
        explicit = set(explicit_fields or ())
        outcome = ValidationOutcome()
        for name, value in config.requested().items():
            if name in explicit:
                outcome.ignored.append({"field": name, "reason": "explicit"})
                continue
            if name in PLAN_GATED_FIELDS:
                reason = cls._gated_reason(name, value, plan)
                if reason:
                    outcome.ignored.append({"field": name, "reason": reason})
                    continue
            outcome.applied[name] = value
        cls._speaker_layout(config, explicit, outcome)
        return outcome

    @staticmethod
    def _speaker_layout(config: ProjectConfig, explicit: set, outcome: ValidationOutcome) -> None:
        """
        Following the speaker is the 'active' layout, as at creation: an
        applied ``speaker_tracking=true`` without a layout in the prompt sets
        it. A layout the request sent explicitly still wins; it is not listed
        in ``ignored``, which only holds what the prompt asked for.
        """
        if outcome.applied.get("speaker_tracking") is not True or config.render_layout is not None:
            return
        if "render_layout" not in explicit:
            outcome.applied["render_layout"] = SPEAKER_LAYOUT

    @staticmethod
    def _request(name: str, value: Any):
        resolution = value if name == "render_resolution" else _BASE_RESOLUTION
        features = {
            "seo_optimization": bool(value) if name == "use_seo" else False,
            "ai_thumbnail": bool(value) if name == "use_ai_thumbnail" else False,
        }
        return resolution, features

    @classmethod
    def _gated_reason(cls, name: str, value: Any, plan: Any) -> Optional[str]:
        from apps.payments.services.pricing_engine import (
            FeatureNotAllowedError,
            PlanLimitExceededError,
            PricingEngine,
        )

        resolution, features = cls._request(name, value)
        try:
            # Duration 0: the plan's duration limit was already enforced at creation.
            PricingEngine.calculate_render_cost(
                duration_seconds=0, resolution=resolution, features_requested=features, plan=plan
            )
        except (PlanLimitExceededError, FeatureNotAllowedError):
            return "plan"
        requested = PricingEngine.calculate_render_cost(
            duration_seconds=_PRICE_PROBE_SECONDS, resolution=resolution,
            features_requested=features, plan=None,
        )
        base = PricingEngine.calculate_render_cost(
            duration_seconds=_PRICE_PROBE_SECONDS, resolution=_BASE_RESOLUTION,
            features_requested={}, plan=None,
        )
        if Decimal(requested) > Decimal(base):
            return "cost"
        return None


# The ProjectConfig booleans and integers: an empty one (a form field left
# blank) is not sent, as at creation.
_BLANK_NOT_SENT = frozenset(
    name for name, info in ProjectConfig.model_fields.items()
    if info.annotation in (Optional[bool], Optional[int])
)


def _blank(value: Any) -> bool:
    return value is None or not str(value).strip()


def explicit_config_fields(raw: Any) -> List[str]:
    """
    ProjectConfig fields the request sent explicitly. ``layout`` is the alias
    of ``render_layout``; an empty one counts as not sent, as at creation. So
    does an empty boolean or integer: the creation keeps the default for it.
    """
    keys = set(getattr(raw, "keys", lambda: [])())
    layout = raw.get("layout") if "layout" in keys else None
    if layout is not None and str(layout).strip():
        keys.add("render_layout")
    keys -= {name for name in _BLANK_NOT_SENT & keys if _blank(raw.get(name))}
    from apps.videos.services.ai.clip_length import normalize_clip_length, selection_v2_enabled

    if "clip_length" in keys and not (selection_v2_enabled() and normalize_clip_length(raw.get("clip_length"))):
        keys.discard("clip_length")  # selection v2 off, or left blank: not sent
    return sorted(name for name in ProjectConfig.model_fields if name in keys)


def known_video_duration(metadata: Dict[str, Any]) -> Optional[float]:
    """
    Seconds of the source video when they are already known, else None. The
    parser runs before any stage, so the probe (``metadata['duration']``) is
    not there yet: an upload has the duration its validation measured
    (``metadata['source_media']['duration_s']``); a link project has none
    until it is downloaded. The parser uses it to tell the model the length
    and to cap ``max_clips``.
    """
    source_media = metadata.get("source_media")
    candidates = (
        source_media.get("duration_s") if isinstance(source_media, dict) else None,
        metadata.get("duration"),
    )
    for value in candidates:
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0:
            return float(value)
    return None


class PromptParseRetry(Exception):
    """
    A transient parser error while the parser still has retries of its own:
    the ingestion task re-queues itself (PTE-01b) without spending the
    retries its stages need.
    """


def apply_prompt_to_project(project_id, can_retry: bool = False, capacity=None) -> Optional[Dict[str, Any]]:
    """
    Parses ``metadata['pte_prompt']`` once and applies what is allowed. Returns
    the stored outcome, or None for a project created without a prompt or
    already handled (idempotent: a redelivered task does not parse again).

    - A transient provider error (429, 5xx, timeout) is raised while the
      parser still has retries of its own (``can_retry``): the ingestion
      re-queues itself without spending the stages' retries, and the prompt is
      not lost. A definitive error, or the last parser retry, stores
      ``status=failed`` and goes on with the defaults.
    - ``capacity`` (AICORE-11) reserves the call before it is made and settles
      it with the real usage; it may raise CapacityUnavailable (the task waits).
    """
    from apps.videos.models import VideoProject
    from apps.videos.services.ai.errors import is_retryable_error, is_task_time_limit
    from apps.videos.services.ai.prompt_parser import PromptParser, clean_prompt, record_prompt_parse_usage

    project = VideoProject.objects.select_related("workspace__subscription_plan").get(pk=project_id)
    metadata = project.metadata or {}
    prompt = metadata.get("pte_prompt")
    if prompt is None or metadata.get("pte"):
        return None

    # ADR-011 D-M2: the prompt is the user's own text and reaches the parser
    # LLM, so it is moderated before that call, not only by the later stage.
    _moderate_prompt(project, prompt)

    reservation = capacity.reserve(clean_prompt(prompt)) if capacity is not None and clean_prompt(prompt) else None
    try:
        result = PromptParser().parse(prompt, known_video_duration(metadata))
    except Exception as exc:
        if capacity is not None:
            capacity.settle(reservation, exc=exc)
        if is_task_time_limit(exc):
            raise
        record_prompt_parse_usage(project_id, exc)
        if can_retry and is_retryable_error(exc):
            logger.warning("prompt_parse.transient project_id=%s error=%s", project_id, type(exc).__name__)
            raise PromptParseRetry() from exc
        outcome = {"status": "failed", "error_code": type(exc).__name__, "applied": {}, "ignored": []}
        _store(project_id, {}, outcome)
        logger.warning("prompt_parse.failed project_id=%s error=%s", project_id, type(exc).__name__)
        return outcome

    if capacity is not None:
        capacity.settle(reservation, result=result)
    record_prompt_parse_usage(project_id, result)
    validation = ConfigValidator.validate(
        result.data, project.workspace.subscription_plan, metadata.get("pte_explicit") or (),
    )
    # What the request asks and no setting covers: listed, never passed over.
    validation.ignored.extend(unsupported_entries(prompt, result.data, validation))
    outcome = {
        "status": "applied" if result.attempts else "empty",
        "applied": validation.applied,
        "ignored": validation.ignored,
    }
    _store(project_id, validation.applied, outcome)
    logger.info(
        "prompt_parse.applied project_id=%s applied=%d ignored=%d",
        project_id, len(validation.applied), len(validation.ignored),
    )
    return outcome


def _moderate_prompt(project, prompt: str) -> None:
    """
    Moderates the raw prompt once per project, before the parser sees it.

    - Blocked content raises UnsafeContentError and a missing verdict raises a
      ModerationError: both reach the ingestion handler like the moderation
      stage's (the project fails and is refunded once no retry is left).
    - A passed check is remembered (``metadata['pte_moderated']``), so a
      parser retry or a capacity wait does not moderate it again.
    - A ModerationOverride lets it through, as in the moderation stage.
    - Only the outcome class and latency are logged and recorded, never text.
    """
    from apps.core.security import AI_Security_Shield
    from apps.videos.models import ModerationOverride, VideoProject
    from apps.videos.services.ai.usage_recorder import record_moderation_usage

    if (project.metadata or {}).get("pte_moderated"):
        return
    if ModerationOverride.objects.filter(project_id=project.pk).exists():
        logger.warning("prompt_parse.moderation_overridden project_id=%s", project.pk)
        return
    started = time.monotonic()
    try:
        AI_Security_Shield.check_content_safety(prompt)
    except Exception as exc:
        record_moderation_usage(project, time.monotonic() - started, exc)
        logger.warning(
            "prompt_parse.moderation_failed project_id=%s error=%s", project.pk, type(exc).__name__,
        )
        raise
    latency = time.monotonic() - started
    with transaction.atomic():
        locked = VideoProject.objects.select_for_update().get(pk=project.pk)
        metadata = dict(locked.metadata or {})
        metadata["pte_moderated"] = True
        VideoProject.objects.filter(pk=project.pk).update(metadata=metadata)
    record_moderation_usage(project, latency)


def give_up_prompt(project_id, error_code: str) -> Dict[str, Any]:
    """The prompt could not be parsed in time: the project keeps its settings."""
    outcome = {"status": "failed", "error_code": error_code, "applied": {}, "ignored": []}
    _store(project_id, {}, outcome)
    logger.warning("prompt_parse.failed project_id=%s error=%s", project_id, error_code)
    return outcome


def _store(project_id, applied: Dict[str, Any], outcome: Dict[str, Any]) -> None:
    """Writes the applied settings and the outcome together, under a row lock."""
    from apps.videos.models import VideoProject

    columns = {k: v for k, v in applied.items() if k not in METADATA_FIELDS}
    with transaction.atomic():
        project = VideoProject.objects.select_for_update().get(pk=project_id)
        metadata = dict(project.metadata or {})
        metadata.update({k: v for k, v in applied.items() if k in METADATA_FIELDS})
        metadata["pte"] = outcome
        VideoProject.objects.filter(pk=project_id).update(metadata=metadata, **columns)
