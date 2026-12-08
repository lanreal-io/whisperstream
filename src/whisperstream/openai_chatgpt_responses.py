"""Responses API transport for requests billed to a ChatGPT plan.

Sign in with ChatGPT tokens work only with ``POST /v1/responses`` as a stream,
with ``store: false``. This module builds that request and reduces the event
stream to the same final-answer contract as the chat completion parsers.

TRANSCRIPT DATA - DO NOT LOG: instructions, input, deltas and response bodies
never reach a log or an exception message. Failures carry fixed codes only.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import httpx

from .configured_enhancement_provider import ProviderTransportFailure
from .enhancement_provider_contract import EnhancementFailure
from .enhancement_response import InvalidEnhancementResponse, _final_text

RESPONSES_URL = "https://api.openai.com/v1/responses"
MODELS_URL = "https://api.openai.com/v1/models"

EXPIRED = "expired"
USAGE_LIMIT = "usage_limit"
NOT_ELIGIBLE = "not_eligible"
# The selected model is not in the account's catalog. A model choice, not a
# session problem: the sign-in stays healthy.
MODEL_UNAVAILABLE = "model_unavailable"

_PLAN_CODES = {
    "subscription_sharing_usage_limit_exceeded": USAGE_LIMIT,
    "subscription_sharing_usage_unavailable": USAGE_LIMIT,
    "subscription_sharing_user_not_eligible": NOT_ELIGIBLE,
    "model_not_found": MODEL_UNAVAILABLE,
}


class ChatGptPlanFailure(ProviderTransportFailure):
    """A ChatGPT plan request the user must act on: expired, limit or plan."""

    def __init__(self, error_code: str) -> None:
        self.error_code = error_code
        super().__init__(EnhancementFailure.HTTP, error_code)


def reasoning_from_thinking(options: Mapping[str, Any]) -> dict[str, Any]:
    """Map chat-completions thinking options onto the Responses shape."""
    effort = options.get("reasoning_effort")
    return {"reasoning": {"effort": effort}} if isinstance(effort, str) else {}


def build_payload(
    model: str,
    instructions: str,
    user_content: str,
    *,
    thinking: Mapping[str, Any] | None = None,
    json_schema: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": model,
        "stream": True,
        "store": False,
        "instructions": instructions,
        "input": [{"role": "user", "content": [{"type": "input_text", "text": user_content}]}],
    }
    payload.update(reasoning_from_thinking(thinking or {}))
    if json_schema is not None:
        schema = dict(json_schema)
        payload["text"] = {"format": {
            "type": "json_schema",
            "name": str(schema.get("name") or "result"),
            "schema": schema.get("schema", schema),
            "strict": bool(schema.get("strict", True)),
        }}
    return payload


def _error_code(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    error = data.get("error", data)
    if isinstance(error, dict):
        code = error.get("code") or error.get("type")
        return code if isinstance(code, str) else ""
    return ""


def classify_http_failure(status: int, data: Any) -> ProviderTransportFailure:
    code = _error_code(data)
    if code in _PLAN_CODES:
        return ChatGptPlanFailure(_PLAN_CODES[code])
    if status == 401:
        return ChatGptPlanFailure(EXPIRED)
    return ProviderTransportFailure(EnhancementFailure.HTTP, f"HTTP {status}")


def _completed_text(response: Any) -> str | None:
    """Final text of a completed response object, or None when absent."""
    if not isinstance(response, dict):
        return None
    output = response.get("output")
    if not isinstance(output, list):
        return None
    parts: list[str] = []
    for item in output:
        if not isinstance(item, dict):
            raise InvalidEnhancementResponse()
        kind = item.get("type")
        if kind == "reasoning":
            continue
        if kind != "message":
            raise InvalidEnhancementResponse()
        for block in item.get("content") or []:
            if not isinstance(block, dict):
                raise InvalidEnhancementResponse()
            if block.get("type") == "output_text" and isinstance(block.get("text"), str):
                parts.append(block["text"])
            else:
                # Refusals and any other block fail closed.
                raise InvalidEnhancementResponse()
    return "".join(parts) if parts else None


def reduce_events(events: list[dict[str, Any]]) -> str:
    """Reduce parsed stream events to the final answer text."""
    deltas: list[str] = []
    for event in events:
        kind = event.get("type")
        if kind == "response.output_text.delta" and isinstance(event.get("delta"), str):
            deltas.append(event["delta"])
        elif kind == "response.refusal.delta":
            raise InvalidEnhancementResponse()
        elif kind == "response.completed":
            text = _completed_text(event.get("response"))
            return _final_text([text if text is not None else "".join(deltas)])
        elif kind == "response.incomplete":
            raise InvalidEnhancementResponse()
        elif kind in ("response.failed", "error"):
            failure = event.get("response", event)
            code = _error_code(failure)
            if code in _PLAN_CODES:
                raise ChatGptPlanFailure(_PLAN_CODES[code])
            raise ProviderTransportFailure(EnhancementFailure.HTTP, "response_failed")
    # A stream that ends without a terminal event is truncated.
    raise InvalidEnhancementResponse()


def _parse_sse_line(line: str, events: list[dict[str, Any]]) -> None:
    if not line.startswith("data:"):
        return
    raw = line[5:].strip()
    if not raw or raw == "[DONE]":
        return
    try:
        event = json.loads(raw)
    except ValueError as error:
        raise InvalidEnhancementResponse() from error
    if isinstance(event, dict):
        events.append(event)


async def stream_response(
    client: httpx.AsyncClient, access_token: str, payload: Mapping[str, Any],
) -> str:
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "text/event-stream",
        "Content-Type": "application/json",
    }
    async with client.stream("POST", RESPONSES_URL, json=dict(payload), headers=headers) as response:
        if response.status_code != 200:
            body = await response.aread()
            try:
                data = json.loads(body)
            except ValueError:
                data = None
            raise classify_http_failure(response.status_code, data)
        events: list[dict[str, Any]] = []
        async for line in response.aiter_lines():
            _parse_sse_line(line, events)
            if events and events[-1].get("type") in (
                "response.completed", "response.incomplete", "response.failed", "error",
            ):
                break
    return reduce_events(events)


async def list_account_models(client: httpx.AsyncClient, access_token: str) -> list[dict[str, Any]]:
    """Models the signed-in account may pick, as ``{id, label}`` rows."""
    response = await client.get(MODELS_URL, headers={"Authorization": f"Bearer {access_token}"})
    if response.status_code != 200:
        raise classify_http_failure(response.status_code, None)
    data = response.json()
    rows = data.get("models") if isinstance(data, dict) else None
    result: list[dict[str, Any]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("visibility") != "list":
            continue
        slug = row.get("slug")
        if isinstance(slug, str) and slug:
            label = row.get("display_name")
            result.append({"id": slug, "label": label if isinstance(label, str) and label else slug})
    return result
