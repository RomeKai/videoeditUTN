import hashlib
import hmac
import html
import logging
import math
import re
import time
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from openai import OpenAI

logger = logging.getLogger(__name__)

class UnsafeContentError(ValidationError):
    """Exception raised when content fails safety or moderation checks."""
    pass

MODERATION_UNAVAILABLE = "moderation_unavailable"
MODERATION_MISCONFIGURED = "moderation_misconfigured"
MODERATION_QUOTA = "moderation_quota"

# HTTP statuses that may succeed on a later attempt.
_RETRYABLE_STATUSES = frozenset({408, 409, 429})


class ModerationError(Exception):
    """No moderation verdict could be obtained. Content must NOT be treated as safe.

    ``code`` is a short static identifier safe to persist or log; the message
    never carries provider text or user content.
    """

    retryable: bool = False
    default_code: str = MODERATION_MISCONFIGURED

    def __init__(self, code: str | None = None):
        self.code = code or self.default_code
        super().__init__(self.code)


class ModerationUnavailableError(ModerationError):
    """Transient: timeout, connection, 5xx, rate limit or unexpected failure."""

    retryable = True
    default_code = MODERATION_UNAVAILABLE


class ModerationBlockedError(ModerationError):
    """Permanent: missing/invalid key, forbidden, bad request or exhausted quota."""

    retryable = False
    default_code = MODERATION_MISCONFIGURED


def _classify_moderation_failure(exc: Exception) -> ModerationError:
    """Maps a failure of the moderation call to a typed error. Logs class/status only."""
    from openai import APIStatusError

    status = exc.status_code if isinstance(exc, APIStatusError) else None
    logger.error(
        "⚠️ [SECURITY] Moderation API error: %s status=%s", type(exc).__name__, status
    )

    if status is None:
        return ModerationUnavailableError()
    if status == 429 and getattr(exc, "code", None) == "insufficient_quota":
        return ModerationBlockedError(code=MODERATION_QUOTA)
    if status >= 500 or status in _RETRYABLE_STATUSES:
        return ModerationUnavailableError()
    return ModerationBlockedError(code=MODERATION_MISCONFIGURED)


# --- Rate limit of the provider (free-tier keys allow 3 requests per minute) ---
# A 429 that is a rate limit (never ``insufficient_quota``) is waited out inside
# the same check and the SAME block is retried, so a text of several blocks does
# not need one Celery attempt per block. Everything stays fail-closed: when the
# wait budget is spent the check raises ModerationUnavailableError as before.
RATE_LIMIT_DEFAULT_WAIT_SECONDS = 20.0
RATE_LIMIT_MAX_SINGLE_WAIT_SECONDS = 60.0
RATE_LIMIT_MAX_WAITS_PER_BLOCK = 3
DEFAULT_RATE_LIMIT_MAX_WAIT_SECONDS = 120.0
DEFAULT_PASSED_BLOCK_TTL_SECONDS = 3600
_RPM_WINDOW_SECONDS = 60.0
_RPM_WINDOW_KEY = "moderation:rpm_window"
_PASSED_BLOCK_KEY = "moderation:passed:"
# Bump when the verdict rules change, so remembered blocks are checked again.
_PASSED_BLOCK_VERSION = "1"

# Indirections the tests replace with a fake clock (no real sleeps in tests).
_sleep = time.sleep
_wall_clock = time.time

_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")
_DURATION_UNITS = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}


def _parse_duration(value):
    """Seconds from "20", "20.5", "20s", "1m0s" or "6ms"; None when it is none of those."""
    text = str(value or "").strip().lower()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        parts = _DURATION_PART.findall(text)
        if not parts or "".join(number + unit for number, unit in parts) != text:
            return None
        seconds = sum(float(number) * _DURATION_UNITS[unit] for number, unit in parts)
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


def _is_rate_limit(exc) -> bool:
    """A 429 that waiting can fix. ``insufficient_quota`` is not one: no wait refills it."""
    from openai import APIStatusError

    return (
        isinstance(exc, APIStatusError)
        and exc.status_code == 429
        and getattr(exc, "code", None) != "insufficient_quota"
    )


def _rate_limit_wait_seconds(exc) -> float:
    """
    How long the provider asks to wait: ``retry-after-ms``, ``retry-after`` or
    ``x-ratelimit-reset-requests``; a default without them. Never above the cap,
    never below one second. Reads headers only, never the body.
    """
    seconds = None
    try:
        headers = exc.response.headers
        millis = _parse_duration(headers.get("retry-after-ms"))
        if millis is not None:
            seconds = millis / 1000.0
        if seconds is None:
            seconds = _parse_duration(headers.get("retry-after"))
        if seconds is None:
            seconds = _parse_duration(headers.get("x-ratelimit-reset-requests"))
    except Exception:
        seconds = None
    if seconds is None:
        seconds = RATE_LIMIT_DEFAULT_WAIT_SECONDS
    return min(max(seconds, 1.0), RATE_LIMIT_MAX_SINGLE_WAIT_SECONDS)


def _passed_block_key(block: str, model: str, non_blocking) -> str:
    """
    Cache key of a block that passed, for this exact text, model and policy.
    A keyed hash: the text cannot be recovered or guessed from the cache.
    """
    material = "\x1f".join(
        [_PASSED_BLOCK_VERSION, str(model), ",".join(sorted(non_blocking)), block]
    )
    digest = hmac.new(
        str(settings.SECRET_KEY).encode("utf-8"), material.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return _PASSED_BLOCK_KEY + digest


def _remembered_pass(key, non_blocking):
    """
    The non-blocking categories a remembered block had flagged, or None when it
    has to be checked. Anything unexpected in the cache means "check it".
    """
    try:
        value = cache.get(key)
    except Exception:
        return None
    if not isinstance(value, list) or not all(isinstance(name, str) for name in value):
        return None
    flagged = set(value)
    # Only a verdict that passes under the CURRENT policy counts.
    if flagged - non_blocking:
        return None
    return flagged


def _remember_pass(key, flagged, ttl) -> None:
    """Stores the verdict of a block that passed: category names only, never text."""
    try:
        cache.set(key, sorted(flagged), ttl)
    except Exception:
        logger.warning("🛡️ [SECURITY] moderation.pass_not_remembered")


class _WaitBudget:
    """Total seconds one check may spend waiting for the provider's rate limit."""

    def __init__(self, total: float):
        self.total = max(float(total), 0.0)
        self.spent = 0.0
        self.waits = 0

    def wait(self, seconds: float, reason: str, block: int, blocks: int) -> bool:
        """Sleeps and returns True, or returns False when it does not fit the budget."""
        if seconds > self.total - self.spent:
            return False
        self.spent += seconds
        self.waits += 1
        logger.warning(
            "🛡️ [SECURITY] moderation.rate_limit_wait reason=%s block=%d/%d wait_s=%.1f waited_s=%.1f",
            reason, block, blocks, seconds, self.spent,
        )
        _sleep(seconds)
        return True


def _pace_requests(max_rpm: int, budget: _WaitBudget, block: int, blocks: int) -> None:
    """
    Proactive pacing (``MODERATION_MAX_RPM``): at most ``max_rpm`` calls in any
    60 s window, counted in the cache so every worker shares it. Best effort
    (not atomic): a 429 that slips through is still waited out by the caller.
    """
    while True:
        now = _wall_clock()
        try:
            stored = cache.get(_RPM_WINDOW_KEY)
        except Exception:
            stored = None
        recent = sorted(
            stamp for stamp in (stored if isinstance(stored, list) else [])
            if isinstance(stamp, (int, float)) and 0 <= now - stamp < _RPM_WINDOW_SECONDS
        )
        if len(recent) < max_rpm:
            try:
                cache.set(_RPM_WINDOW_KEY, recent + [now], int(_RPM_WINDOW_SECONDS) * 2)
            except Exception:
                pass
            return
        wait_s = max(recent[-max_rpm] + _RPM_WINDOW_SECONDS - now, 0.0) + 0.1
        if not budget.wait(wait_s, "max_rpm", block, blocks):
            raise ModerationUnavailableError()


# ADR-011 D-M6: the model is pinned so its category set cannot change silently.
DEFAULT_MODERATION_MODEL = "omni-moderation-latest"
# ADR-011 D-M5: flagged but frequent in gaming/streaming content ("lo maté",
# banter), so they are measured but never block. Any other flagged category
# blocks, including categories the API adds later.
DEFAULT_NON_BLOCKING_CATEGORIES = ("harassment", "violence", "self-harm", "illicit")


def _normalize_category(name) -> str:
    """API aliases ("self-harm/intent") and SDK field names ("self_harm_intent") compare equal."""
    return str(name).strip().lower().replace("/", "_").replace("-", "_")


def _flagged_categories(response) -> set:
    """
    Normalized names of the categories the verdict marks as true. Any shape
    error is a failure to moderate (never "safe"): it raises TypeError, which
    the caller classifies as a retryable ModerationError.
    """
    result = response.results[0]
    flagged = result.flagged
    if not isinstance(flagged, bool):
        raise TypeError("moderation verdict 'flagged' is not a bool")
    if not flagged:
        return set()

    categories = result.categories
    if hasattr(categories, "model_dump"):
        values = categories.model_dump(by_alias=True)
    elif categories is not None and hasattr(categories, "__dict__"):
        values = vars(categories)
    else:
        raise TypeError("moderation verdict has no categories")

    names = set()
    for name, value in values.items():
        if value is None:  # categories a model does not score
            continue
        if not isinstance(value, bool):
            raise TypeError("moderation category value is not a bool")
        if value:
            names.add(_normalize_category(name))
    # Flagged without any category: the verdict cannot be classified, so it
    # blocks (fail-closed) under a name that is never in the allow list.
    return names or {"unclassified"}


def split_into_blocks(text: str, max_chars: int) -> list:
    """
    Splits ``text`` into consecutive blocks of at most ``max_chars``, cut at
    the last whitespace inside each window so words are not split. A single
    token longer than the window is cut hard. Empty blocks are dropped.
    """
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    blocks = []
    remaining = text.strip()
    while remaining:
        if len(remaining) <= max_chars:
            blocks.append(remaining)
            break
        window = remaining[: max_chars + 1]
        cut = max(window.rfind(" "), window.rfind("\n"), window.rfind("\t"))
        if cut <= 0:
            cut = max_chars
        block = remaining[:cut].strip()
        if block:
            blocks.append(block)
        remaining = remaining[cut:].strip()
    return blocks


class AI_Security_Shield:
    """
    Middleware service to prevent Prompt Injection and ensure content safety.
    Acts as a firewall between user data and LLM services.
    """
    
    # Default block size (ADR-011 D-M1): the payload size this API already
    # moderated when only the first block was checked.
    MAX_CHARACTERS = 10000

    @staticmethod
    def check_content_safety(text_payload: str) -> bool:
        """
        Moderates the WHOLE text with the OpenAI Moderation API (ADR-011).

        - D-M1: the text is split into blocks of ``MODERATION_BLOCK_CHARS`` cut
          at whitespace; blocks are checked in order and the check stops at the
          first block that blocks.
        - D-M5: the verdict is per category. Categories listed in
          ``MODERATION_NON_BLOCKING_CATEGORIES`` (frequent in gaming content)
          never block; any other flagged category does, including categories
          the API adds later (fail-closed).
        - D-M4: no verdict for any block means the content does NOT pass
          (``ModerationError``, typed as retryable or not).
        - D-M7: logs carry block counts, latency and category names only.
        - Rate limit: a 429 that is not ``insufficient_quota`` is waited out
          (the provider's ``retry-after``) and the same block retried, within
          ``MODERATION_RATE_LIMIT_MAX_WAIT_SECONDS``; ``MODERATION_MAX_RPM``
          spaces the calls beforehand. A block that passed is remembered by a
          keyed hash for ``MODERATION_PASSED_BLOCK_TTL_SECONDS``, so a retry
          checks only the blocks that are left. Blocked verdicts are never
          remembered.

        Raises UnsafeContentError when a block is blocked.
        """
        if not text_payload or not text_payload.strip():
            return True

        # Fail closed: without a moderation verdict the content is NOT allowed.
        api_key = settings.OPENAI_API_KEY
        if not api_key:
            logger.error("🛡️ [SECURITY] Moderation misconfigured: OPENAI_API_KEY is not set")
            raise ModerationBlockedError(code=MODERATION_MISCONFIGURED)

        block_chars = int(
            getattr(settings, "MODERATION_BLOCK_CHARS", AI_Security_Shield.MAX_CHARACTERS)
        )
        blocks = split_into_blocks(text_payload, block_chars)
        model = getattr(settings, "MODERATION_MODEL", DEFAULT_MODERATION_MODEL)
        non_blocking = {
            _normalize_category(name)
            for name in getattr(
                settings, "MODERATION_NON_BLOCKING_CATEGORIES", DEFAULT_NON_BLOCKING_CATEGORIES
            )
        }

        max_wait = float(
            getattr(
                settings, "MODERATION_RATE_LIMIT_MAX_WAIT_SECONDS",
                DEFAULT_RATE_LIMIT_MAX_WAIT_SECONDS,
            )
        )
        max_rpm = int(getattr(settings, "MODERATION_MAX_RPM", 0) or 0)
        passed_ttl = int(
            getattr(settings, "MODERATION_PASSED_BLOCK_TTL_SECONDS", DEFAULT_PASSED_BLOCK_TTL_SECONDS)
        )
        budget = _WaitBudget(max_wait)

        started = time.monotonic()
        checked = 0
        resumed = 0
        flagged_seen = set()
        try:
            try:
                # Retries are owned by Celery, not by the SDK.
                client = OpenAI(
                    api_key=api_key,
                    timeout=float(settings.MODERATION_TIMEOUT_SECONDS),
                    max_retries=0,
                )
            except Exception as exc:
                raise _classify_moderation_failure(exc) from None
            for index, block in enumerate(blocks, start=1):
                # A block that already passed for this exact text, model and
                # policy (an earlier attempt of the same check) is not sent again.
                pass_key = _passed_block_key(block, model, non_blocking) if passed_ttl > 0 else None
                if pass_key is not None:
                    remembered = _remembered_pass(pass_key, non_blocking)
                    if remembered is not None:
                        checked += 1
                        resumed += 1
                        flagged_seen.update(remembered)
                        continue

                rate_limit_waits = 0
                while True:
                    if max_rpm > 0:
                        _pace_requests(max_rpm, budget, index, len(blocks))
                    rate_limited = None
                    try:
                        response = client.moderations.create(input=block, model=model)
                        flagged = _flagged_categories(response)
                    except Exception as exc:
                        if not _is_rate_limit(exc):
                            raise _classify_moderation_failure(exc) from None
                        rate_limited = exc
                    if rate_limited is None:
                        break
                    # The wait happens outside the ``except``: a soft time limit
                    # raised while sleeping is never mistaken for a provider error.
                    wait_s = _rate_limit_wait_seconds(rate_limited)
                    if (
                        rate_limit_waits >= RATE_LIMIT_MAX_WAITS_PER_BLOCK
                        or not budget.wait(wait_s, "429", index, len(blocks))
                    ):
                        raise _classify_moderation_failure(rate_limited) from None
                    rate_limit_waits += 1

                checked += 1
                flagged_seen.update(flagged)
                blocking = sorted(flagged - non_blocking)
                if blocking:
                    logger.warning(
                        "🚨 [SECURITY] moderation.blocked block=%d/%d categories=%s latency_s=%.3f",
                        checked, len(blocks), ",".join(blocking), time.monotonic() - started,
                    )
                    raise UnsafeContentError(
                        "El contenido proporcionado infringe las políticas de seguridad "
                        "y no puede ser procesado."
                    )
                if pass_key is not None:
                    _remember_pass(pass_key, flagged, passed_ttl)
        except ModerationError:
            logger.error(
                "🛡️ [SECURITY] moderation.failed blocks_checked=%d/%d resumed=%d "
                "rate_limit_waits=%d waited_s=%.1f latency_s=%.3f",
                checked, len(blocks), resumed, budget.waits, budget.spent,
                time.monotonic() - started,
            )
            raise

        logger.info(
            "🛡️ [SECURITY] moderation.passed blocks=%d resumed=%d rate_limit_waits=%d "
            "waited_s=%.1f latency_s=%.3f non_blocking_flagged=%s",
            len(blocks), resumed, budget.waits, budget.spent, time.monotonic() - started,
            ",".join(sorted(flagged_seen)) or "-",
        )
        return True

    @staticmethod
    def isolate_user_input(raw_text: str) -> str:
        """
        Sanitizes text to prevent XML/Tag-based Prompt Injection.
        Escapes < > and wraps in isolation tags.
        """
        if not raw_text:
            return "<user_input></user_input>"
            
        # 1. Escape XML characters
        # Replaces < with &lt; and > with &gt;
        sanitized = html.escape(raw_text)
        
        # 2. Wrap in protective tags
        return f"<user_input>\n{sanitized}\n</user_input>"
