"""Final-answer isolation and bounded, content-free workspace recovery."""
from __future__ import annotations

import re

from .configured_enhancement_provider import ProviderTransportFailure
from .enhancement_provider_contract import EnhancementFailure


class InvalidEnhancementResponse(ValueError):
    def __init__(self):
        super().__init__("Provider returned an incomplete or invalid answer")


class AnthropicWorkspaceFailure(ProviderTransportFailure):
    def __init__(self, error_code):
        self.error_code = error_code
        super().__init__(EnhancementFailure.HTTP, error_code)


class ConnectionCheckResult(tuple):
    """Keep the historical two-value API while carrying a safe optional code."""
    def __new__(cls, connected, message, error_code=None):
        result = super().__new__(cls, (connected, message))
        result.error_code = error_code
        return result


def _final_text(parts):
    text = "".join(parts).strip()
    # Some compatibility servers inline reasoning instead of separating it.
    # Reject the whole answer rather than guessing which substring to inject.
    if not text or re.search(r"</?(?:think|thinking|reasoning)(?:\s|>)", text, re.I):
        raise InvalidEnhancementResponse()
    return text


def parse_anthropic(data) -> str:
    if not isinstance(data, dict) or data.get("stop_reason") not in ("end_turn", "stop_sequence"):
        raise InvalidEnhancementResponse()
    blocks = data.get("content")
    if not isinstance(blocks, list):
        raise InvalidEnhancementResponse()
    parts = []
    for block in blocks:
        if not isinstance(block, dict):
            raise InvalidEnhancementResponse()
        kind = block.get("type")
        if kind == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
        elif kind not in {"thinking", "redacted_thinking"}:
            raise InvalidEnhancementResponse()
    return _final_text(parts)


def parse_openai(data) -> str:
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise InvalidEnhancementResponse()
    choice = choices[0]
    # Legacy compatibility endpoints omit finish_reason. Explicit non-final
    # reasons always fail closed, independently of optional output safeguards.
    if choice.get("finish_reason") not in (None, "stop"):
        raise InvalidEnhancementResponse()
    message = choice.get("message")
    if not isinstance(message, dict) or message.get("refusal") or message.get("tool_calls") or message.get("function_call"):
        raise InvalidEnhancementResponse()
    content = message.get("content")
    if isinstance(content, str):
        return _final_text([content])
    if not isinstance(content, list):
        raise InvalidEnhancementResponse()
    parts = []
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "text" or not isinstance(block.get("text"), str):
            raise InvalidEnhancementResponse()
        parts.append(block["text"])
    return _final_text(parts)


def workspace_error_code(status, data, *, has_workspace):
    error = data.get("error") if isinstance(data, dict) else None
    if not isinstance(error, dict):
        return None
    message = error.get("message")
    if not isinstance(message, str) or len(message) > 4096:
        return None
    message = message.lower()
    if status == 400 and error.get("type") == "invalid_request_error" and "anthropic-workspace-id" in message:
        if any(word in message for word in ("required", "requires", "missing", "must provide", "must include", "must send")):
            return "workspace_required"
        if any(word in message for word in ("invalid", "malformed", "format", "must be a valid workspace id")):
            return "workspace_invalid"
    if status == 404 and error.get("type") == "not_found_error" and has_workspace:
        if re.search(r"\bworkspace(?:\s+[`\"'][^`\"'\r\n]{1,128}[`\"'])?\s+(?:not found|does not exist|is not accessible|is unavailable)\b", message):
            return "workspace_unavailable"
    return None


# Why an off-device provider refused a request, for meeting-notes drafts. Each
# value is a fixed code; the body is read only to classify and never logged,
# stored or echoed.
QUOTA = "quota"
MODEL_UNAVAILABLE = "model_unavailable"
KEY_REJECTED = "key_rejected"

# Google ErrorInfo reasons meaning the key itself is invalid, expired or absent.
_GOOGLE_KEY_REASONS = frozenset({"API_KEY_INVALID", "API_KEY_EXPIRED", "CREDENTIALS_MISSING"})
_ANTHROPIC_SPEND_RE = re.compile(r"credit balance is too low|usage limits?\b")
_GEMINI_NO_FREE_TIER_RE = re.compile(r"free quota tier|\blimit: 0\b")


class ProviderRefusal(ProviderTransportFailure):
    """A non-200 answer classified as quota, model or key refusal."""

    def __init__(self, refusal):
        self.refusal = refusal
        super().__init__(EnhancementFailure.HTTP, refusal)


def _error_object(data):
    # Gemini's OpenAI-compatible endpoint wraps its error in a one-item list.
    if isinstance(data, list) and data:
        data = data[0]
    error = data.get("error") if isinstance(data, dict) else None
    return error if isinstance(error, dict) else {}


def _message(error):
    message = error.get("message")
    return message.lower() if isinstance(message, str) and len(message) <= 4096 else ""


def _google_details(error, type_suffix):
    details = error.get("details")
    if not isinstance(details, list):
        return []
    return [d for d in details if isinstance(d, dict) and str(d.get("@type", "")).endswith(type_suffix)]


def _gemini_refusal(status, error):
    reasons = {str(d.get("reason", "")) for d in _google_details(error, "google.rpc.ErrorInfo")}
    if status == 401 or reasons & _GOOGLE_KEY_REASONS:
        return KEY_REJECTED
    if status == 403 and "reported as leaked" in _message(error):
        return KEY_REJECTED
    if status == 404:
        return MODEL_UNAVAILABLE
    if status == 429:
        # A model without a free tier answers 429 with a zero free-tier limit.
        for failure in _google_details(error, "google.rpc.QuotaFailure"):
            for violation in failure.get("violations") or []:
                if isinstance(violation, dict) and str(violation.get("quotaValue", "")) == "0":
                    return MODEL_UNAVAILABLE
        if _GEMINI_NO_FREE_TIER_RE.search(_message(error)):
            return MODEL_UNAVAILABLE
        return QUOTA
    if status == 402:
        return QUOTA
    return None


def _openai_refusal(status, error):
    if status == 401:
        return KEY_REJECTED
    if status == 404 or (status == 403 and error.get("code") == "model_not_found"):
        return MODEL_UNAVAILABLE
    if status == 429:
        return QUOTA
    return None


def _anthropic_refusal(status, error, data, *, has_workspace):
    kind = error.get("type")
    if status == 401:
        return KEY_REJECTED
    if status == 404 and kind == "not_found_error":
        if workspace_error_code(status, data, has_workspace=has_workspace):
            return None
        return MODEL_UNAVAILABLE
    if status in (402, 429) or (
        status == 400 and kind == "invalid_request_error"
        and _ANTHROPIC_SPEND_RE.search(_message(error))
    ):
        return QUOTA
    return None


def provider_refusal(provider, status, data, *, has_workspace=False):
    """Classify a non-200 Gemini, OpenAI or Anthropic answer, or return None.

    ``data`` is the parsed JSON body (or None). Other providers return None.
    """
    error = _error_object(data)
    if provider == "gemini":
        return _gemini_refusal(status, error)
    if provider == "openai":
        return _openai_refusal(status, error)
    if provider == "anthropic":
        return _anthropic_refusal(status, error, data, has_workspace=has_workspace)
    return None
