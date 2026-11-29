"""
Per-call LiteLLM options shared by the clip-selection paths (V2 provider and
the legacy selector), following the per-environment model profiles of ADR-012.

Reasoning control (AICORE-14, #66): ``AI_LLM_REASONING_EFFORT`` caps the
model's hidden reasoning, which Gemini bills as output tokens. LiteLLM maps
the value to Gemini 3's ``thinkingLevel`` (an older Gemini gets a thinking
budget). Unset means the provider default, exactly as before. The value is
only sent to models LiteLLM knows can reason, so a non-reasoning fallback
model never receives a parameter it would reject.

Temperature: Gemini 3 models are tuned for their default (1.0) and LiteLLM
warns on every call that a lower one "can cause infinite loops, degraded
reasoning performance". With ``AI_LLM_GEMINI_3_DEFAULT_TEMPERATURE`` on,
``temperature_kwargs`` leaves it out for them. It is OFF by default: every
rehearsal ran these models with the caller's temperature (0.1 selection, 0.7
post texts), and none has run without one. Every other model always gets the
caller's value.

First-attempt timeout: ``primary_timeout_seconds`` is how long the primary
model may take when a fallback can still answer (rehearsal 8: a primary that
hangs made every AI step wait the whole ``AI_LLM_TIMEOUT_SECONDS`` first).
"""

import logging
import re
from typing import Any, Dict, Optional

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

logger = logging.getLogger(__name__)

# Values every reasoning model accepts through LiteLLM. "minimal" falls back to
# the lowest level a model supports (gemini-3.8-flash: "low").
REASONING_EFFORTS = ("minimal", "low", "medium", "high")


def reasoning_effort_setting() -> Optional[str]:
    """
    The configured reasoning effort, or None when unset. A value outside
    ``REASONING_EFFORTS`` is a deployment error, raised before any paid call.
    """
    raw = str(getattr(settings, "AI_LLM_REASONING_EFFORT", "") or "").strip().lower()
    if not raw:
        return None
    if raw not in REASONING_EFFORTS:
        raise ImproperlyConfigured(
            f"Invalid AI_LLM_REASONING_EFFORT={raw!r}. "
            f"Expected one of: {', '.join(REASONING_EFFORTS)} (or empty for the provider default)."
        )
    return raw


def reasoning_kwargs(model: str, effort: Optional[str]) -> Dict[str, Any]:
    """``{"reasoning_effort": effort}`` for a model that can reason, else ``{}``."""
    if not effort:
        return {}
    import litellm

    try:
        supported = bool(litellm.supports_reasoning(model=model))
    except Exception:  # unknown model / provider: never send an unknown parameter
        supported = False
    if not supported:
        logger.info("llm.reasoning_effort_skipped model=%s reason=unsupported_model", model)
        return {}
    return {"reasoning_effort": effort}


# "gemini/gemini-3.8-flash", "gemini-3.5-flash-lite", "vertex_ai/gemini-3-pro".
_GEMINI_3_RE = re.compile(r"(^|/)gemini-3([.\-]|$)")


def is_gemini_3(model: str) -> bool:
    return bool(_GEMINI_3_RE.search(str(model or "").strip().lower()))


def temperature_kwargs(model: str, temperature: float) -> Dict[str, Any]:
    """
    ``{"temperature": temperature}``; or ``{}`` (the model's default stays) for
    a Gemini 3 model when ``AI_LLM_GEMINI_3_DEFAULT_TEMPERATURE`` is on.
    """
    if is_gemini_3(model) and bool(getattr(settings, "AI_LLM_GEMINI_3_DEFAULT_TEMPERATURE", False)):
        return {}
    return {"temperature": temperature}


DEFAULT_PRIMARY_TIMEOUT_SECONDS = 20.0


def primary_timeout_seconds(timeout: float) -> float:
    """
    Timeout of the primary model's attempt when a fallback follows it:
    ``AI_LLM_PRIMARY_TIMEOUT_SECONDS``, never above ``timeout`` (the long one,
    which the fallback and a primary without fallback keep). 0 or less turns
    it off: the primary gets the long timeout too.
    """
    try:
        configured = float(
            getattr(settings, "AI_LLM_PRIMARY_TIMEOUT_SECONDS", DEFAULT_PRIMARY_TIMEOUT_SECONDS)
        )
    except (TypeError, ValueError):
        raise ImproperlyConfigured("AI_LLM_PRIMARY_TIMEOUT_SECONDS must be a number of seconds.")
    if configured <= 0:
        return float(timeout)
    return min(configured, float(timeout))


def apply_litellm_defaults() -> None:
    """
    Process-wide LiteLLM defaults for the AI core. Thought summaries are not
    requested from Gemini: the pipeline never reads them, and the thinking
    itself is still capped (and billed) according to the reasoning effort.
    """
    import litellm

    litellm.gemini_include_thoughts_default = False
