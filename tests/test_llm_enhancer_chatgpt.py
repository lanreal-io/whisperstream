"""OpenAI requests through a signed-in ChatGPT plan (Responses API)."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from tests.test_llm_enhancer import make_config
from whisperstream.enhancement_response import InvalidEnhancementResponse
from whisperstream.llm_enhancer import LLMEnhancer
from whisperstream.openai_chatgpt_responses import (
    ChatGptPlanFailure,
    build_payload,
    list_account_models,
    reduce_events,
)
from whisperstream.openai_chatgpt_session import ChatGptSessionError


class FakeSession:
    def __init__(self, signed_in=True, token="tok-synthetic"):
        self.signed_in = signed_in
        self.token = token
        self.calls: list[str] = []

    def is_signed_in(self):
        return self.signed_in

    def access_token(self):
        if not self.signed_in:
            raise ChatGptSessionError("signed_out")
        return self.token

    def mark_expired(self):
        self.calls.append("expired")

    def note_problem(self, problem):
        self.calls.append(problem)

    def note_success(self):
        self.calls.append("ok")


def sse(*events):
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


def completed(text):
    return {"type": "response.completed", "response": {"output": [
        {"type": "reasoning", "summary": []},
        {"type": "message", "content": [{"type": "output_text", "text": text}]},
    ]}}


class Server:
    def __init__(self, status=200, body=None, json_body=None):
        self.requests: list[httpx.Request] = []
        self.status = status
        self.body = body if body is not None else sse(
            {"type": "response.output_text.delta", "delta": "Hello "},
            {"type": "response.output_text.delta", "delta": "there."},
            completed("Hello there."),
        )
        self.json_body = json_body

    def handler(self, request):
        self.requests.append(request)
        if self.json_body is not None:
            return httpx.Response(self.status, json=self.json_body)
        return httpx.Response(self.status, text=self.body, headers={"content-type": "text/event-stream"})

    def client(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


def chatgpt_config(**kw):
    return make_config(
        enhancement_enabled=True, enhancement_provider="openai",
        enhancement_openai_auth="chatgpt", enhancement_openai_model="gpt-6-luna", **kw,
    )


def enhancer_with(server, session, config=None):
    enhancer = LLMEnhancer(config or chatgpt_config(), chatgpt_session_provider=lambda: session)
    client = server.client()
    enhancer._get_client = lambda: client
    return enhancer


def run(coro):
    return asyncio.run(coro)


def test_request_shape_and_answer():
    server, session = Server(), FakeSession()
    enhancer = enhancer_with(server, session)
    assert run(enhancer._call_provider("um so hello there", "Clean it.", use_vocabulary=False)) == "Hello there."
    request = server.requests[0]
    assert str(request.url) == "https://api.openai.com/v1/responses"
    assert request.headers["authorization"] == "Bearer tok-synthetic"
    payload = json.loads(request.content)
    assert payload["stream"] is True and payload["store"] is False
    assert payload["model"] == "gpt-6-luna" and payload["instructions"] == "Clean it."
    assert payload["input"][0]["content"][0]["type"] == "input_text"
    assert "um so hello there" in payload["input"][0]["content"][0]["text"]
    assert payload["reasoning"] == {"effort": "none"}
    for forbidden in ("max_output_tokens", "temperature", "messages", "reasoning_effort"):
        assert forbidden not in payload
    assert session.calls == ["ok"]


def test_api_key_path_is_unchanged():
    server = Server(json_body={"choices": [{"finish_reason": "stop", "message": {"content": "Done."}}]})
    config = make_config(enhancement_enabled=True, enhancement_provider="openai",
                         enhancement_openai_api_key="sk-synthetic")
    enhancer = enhancer_with(server, FakeSession(), config)
    assert run(enhancer._call_provider("one two three four", "Clean it.", use_vocabulary=False)) == "Done."
    assert str(server.requests[0].url) == "https://api.openai.com/v1/chat/completions"


@pytest.mark.parametrize("status,code,expected", [
    (429, "subscription_sharing_usage_limit_exceeded", "usage_limit"),
    (429, "subscription_sharing_usage_unavailable", "usage_limit"),
    (403, "subscription_sharing_user_not_eligible", "not_eligible"),
    (401, "invalid_token", "expired"),
])
def test_http_failures_map_to_session_problems(status, code, expected):
    server = Server(status=status, json_body={"error": {"code": code, "message": "echoed text"}})
    session = FakeSession()
    enhancer = enhancer_with(server, session)
    with pytest.raises(ChatGptPlanFailure) as error:
        run(enhancer._call_provider("one two three four", "Clean it.", use_vocabulary=False))
    assert error.value.error_code == expected
    assert "echoed" not in str(error.value)
    assert session.calls == [expected]


def test_stream_failure_event_maps_usage_limit():
    server = Server(body=sse({"type": "response.failed", "response": {
        "error": {"code": "subscription_sharing_usage_limit_exceeded"}}}))
    session = FakeSession()
    with pytest.raises(ChatGptPlanFailure):
        run(enhancer_with(server, session)._call_provider("one two three four", "x", use_vocabulary=False))
    assert session.calls == ["usage_limit"]


def test_signed_out_skips_and_never_sends():
    server, session = Server(), FakeSession(signed_in=False)
    enhancer = enhancer_with(server, session)
    assert enhancer._skip_reason("one two three four five") == "no_api_key"
    assert enhancer.credential_available() is False
    assert run(enhancer.check_connection()) == (False, "Sign-in needed")
    assert server.requests == []


def test_signed_in_needs_no_api_key():
    enhancer = enhancer_with(Server(), FakeSession())
    assert enhancer._skip_reason("one two three four five") is None
    assert run(enhancer.check_connection()) == (True, "Connected")


def test_check_connection_reports_usage_limit():
    server = Server(status=429, json_body={"error": {"code": "subscription_sharing_usage_limit_exceeded"}})
    result = run(enhancer_with(server, FakeSession()).check_connection())
    assert tuple(result) == (False, "Usage limit reached")
    assert result.error_code == "chatgpt_usage_limit"


def test_model_outside_the_plan_catalog_keeps_the_session_healthy():
    # Real response shape for a model the account can't use (2026-12-08).
    server = Server(status=400, json_body={"error": {
        "type": "invalid_request_error", "code": "model_not_found",
        "message": "The 'gpt-4o-mini' model is not supported when using Codex with a ChatGPT account.",
    }})
    session = FakeSession()
    result = run(enhancer_with(server, session).check_connection())
    assert tuple(result) == (False, "Model not on your plan")
    assert result.error_code == "chatgpt_model_unavailable"
    assert session.calls == []


def test_structured_completion_uses_schema_without_token_cap(monkeypatch):
    server = Server(body=sse(completed('{"ok": true}')))
    enhancer = LLMEnhancer(chatgpt_config(), chatgpt_session_provider=FakeSession)
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(server.handler)))
    schema = {"name": "notes", "strict": True, "schema": {"type": "object"}}
    out = run(enhancer.structured_completion("Sys", "User", json_schema=schema, json_object_hint="JSON",
                                             max_tokens=900, timeout_seconds=5))
    assert out == '{"ok": true}'
    payload = json.loads(server.requests[0].content)
    assert payload["text"]["format"] == {"type": "json_schema", "name": "notes",
                                         "schema": {"type": "object"}, "strict": True}
    assert "max_output_tokens" not in payload and "max_tokens" not in payload


def test_reduce_events_rejects_incomplete_refusal_and_truncation():
    with pytest.raises(InvalidEnhancementResponse):
        reduce_events([{"type": "response.output_text.delta", "delta": "Hi"},
                       {"type": "response.incomplete", "response": {}}])
    with pytest.raises(InvalidEnhancementResponse):
        reduce_events([{"type": "response.completed", "response": {"output": [
            {"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}]}}])
    with pytest.raises(InvalidEnhancementResponse):
        reduce_events([{"type": "response.output_text.delta", "delta": "Hi"}])


def test_reduce_events_falls_back_to_deltas():
    assert reduce_events([{"type": "response.output_text.delta", "delta": "Hi."},
                          {"type": "response.completed", "response": {}}]) == "Hi."


def test_build_payload_without_thinking_has_no_reasoning():
    assert "reasoning" not in build_payload("m", "i", "u", thinking={})


def test_account_models_keep_listed_rows_only():
    body = {"models": [
        {"slug": "gpt-6-luna", "visibility": "list", "display_name": "GPT-6 Luna"},
        {"slug": "internal", "visibility": "hide"},
        {"slug": "gpt-6-sol", "visibility": "list"},
    ]}
    server = Server(json_body=body)
    rows = run(list_account_models(server.client(), "tok"))
    assert rows == [{"id": "gpt-6-luna", "label": "GPT-6 Luna"}, {"id": "gpt-6-sol", "label": "gpt-6-sol"}]
