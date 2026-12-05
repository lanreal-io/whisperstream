"""Cloud meeting-notes drafts report why a provider refused (quota, model, key).

Bodies follow each provider's documented error shape; every body carries a
marker so the tests can prove response text never reaches the log.
"""
from __future__ import annotations

import asyncio
import logging

import httpx
import pytest

from whisperstream import llm_enhancer
from whisperstream.byok_consent import record_consent
from whisperstream.config_manager import WhisperstreamConfig
from whisperstream.enhancement_security import consent_target
from whisperstream.meetings import notes_drafter as nd

MARKER = "SECRET-BODY-MARKER"


def _google(code, status, *, details=(), message=""):
    # Gemini's OpenAI-compatible endpoint wraps the Google error in a list.
    return [{"error": {"code": code, "status": status, "message": f"{message} {MARKER}",
                       "details": list(details)}}]


def _error_info(reason):
    return {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": reason,
            "domain": "googleapis.com"}


def _quota_failure(value=None):
    violation = {"quotaMetric": "generativelanguage.googleapis.com/generate_content_free_tier_requests",
                 "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}
    if value is not None:
        violation["quotaValue"] = value
    return {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [violation]}


def _openai(code, kind="invalid_request_error"):
    return {"error": {"message": MARKER, "type": kind, "param": None, "code": code}}


def _anthropic(kind, message=MARKER):
    return {"type": "error", "error": {"type": kind, "message": f"{message} {MARKER}"},
            "request_id": "req_test"}


CASES = [
    # Gemini (OpenAI-compatible endpoint).
    ("gemini", 429, _google(429, "RESOURCE_EXHAUSTED", details=[_quota_failure("250")]), "provider_quota"),
    ("gemini", 429, _google(429, "RESOURCE_EXHAUSTED", details=[_quota_failure("0")]),
     "provider_model_unavailable"),
    ("gemini", 429, _google(429, "RESOURCE_EXHAUSTED", details=[_quota_failure()],
                            message="Gemini 9 Pro doesn't have a free quota tier."),
     "provider_model_unavailable"),
    ("gemini", 402, _google(402, "PAYMENT_REQUIRED"), "provider_quota"),
    ("gemini", 404, _google(404, "NOT_FOUND", message="models/x is not found for API version v1beta"),
     "provider_model_unavailable"),
    ("gemini", 400, _google(400, "INVALID_ARGUMENT", details=[_error_info("API_KEY_INVALID")]),
     "provider_key_rejected"),
    ("gemini", 400, _google(400, "INVALID_ARGUMENT", details=[_error_info("API_KEY_EXPIRED")]),
     "provider_key_rejected"),
    ("gemini", 401, _google(401, "UNAUTHENTICATED"), "provider_key_rejected"),
    ("gemini", 403, _google(403, "PERMISSION_DENIED", message="Your API key was reported as leaked."),
     "provider_key_rejected"),
    ("gemini", 403, _google(403, "PERMISSION_DENIED", message="Your project has been denied access."),
     "provider_error"),
    ("gemini", 503, _google(503, "UNAVAILABLE"), "provider_error"),
    # OpenAI.
    ("openai", 429, _openai("insufficient_quota", "insufficient_quota"), "provider_quota"),
    ("openai", 429, _openai("rate_limit_exceeded", "requests"), "provider_quota"),
    ("openai", 404, _openai("model_not_found"), "provider_model_unavailable"),
    ("openai", 403, _openai("model_not_found"), "provider_model_unavailable"),
    ("openai", 403, _openai("unsupported_country_region_territory"), "provider_error"),
    ("openai", 401, _openai("invalid_api_key"), "provider_key_rejected"),
    ("openai", 500, _openai(None, "server_error"), "provider_error"),
    # Anthropic.
    ("anthropic", 429, _anthropic("rate_limit_error"), "provider_quota"),
    ("anthropic", 402, _anthropic("billing_error"), "provider_quota"),
    ("anthropic", 400, _anthropic("invalid_request_error",
                                  "Your credit balance is too low to access the Anthropic API."),
     "provider_quota"),
    ("anthropic", 404, _anthropic("not_found_error", "model: claude-retired"), "provider_model_unavailable"),
    ("anthropic", 401, _anthropic("authentication_error", "invalid x-api-key"), "provider_key_rejected"),
    ("anthropic", 403, _anthropic("permission_error"), "provider_error"),
    ("anthropic", 529, _anthropic("overloaded_error"), "provider_error"),
    ("anthropic", 400, _anthropic("invalid_request_error", "max_tokens: too large"), "provider_error"),
]


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("WHISPERSTREAM_DATA_DIR", str(tmp_path))
    return tmp_path


def _config(provider, **extra):
    cfg = WhisperstreamConfig.from_dict({
        "enhancement_provider": provider, "enhancement_enabled": True,
        f"enhancement_{provider}_api_key": "synthetic-key", **extra,
    })
    target = consent_target(cfg)
    record_consent(target.provider, "Synthetic test consent", target=target)
    return cfg


def _draft(monkeypatch, cfg, respond):
    real_client = httpx.AsyncClient
    monkeypatch.setattr(llm_enhancer.httpx, "AsyncClient",
                        lambda **kwargs: real_client(transport=httpx.MockTransport(respond)))
    transport = nd.CloudTransport(llm_enhancer.LLMEnhancer(cfg), guard=lambda: None)
    with pytest.raises(nd.NotesDraftError) as raised:
        asyncio.run(transport.complete("system", "user", max_tokens=100))
    return raised.value.code


@pytest.mark.parametrize(("provider", "status", "body", "expected"), CASES)
def test_cloud_refusals_map_to_typed_codes_without_logging_the_body(
        data_dir, monkeypatch, caplog, provider, status, body, expected):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(status, json=body)

    with caplog.at_level(logging.DEBUG):
        code = _draft(monkeypatch, _config(provider), respond)
    assert code == expected
    assert MARKER not in caplog.text
    # A refused 400 is not retried as json_object; an unclassified 400 is.
    retried = provider != "anthropic" and status == 400 and expected == "provider_error"
    assert len(calls) == (2 if retried else 1)


def test_anthropic_workspace_404_stays_a_provider_error(data_dir, monkeypatch):
    body = _anthropic("not_found_error", "Workspace 'wrkspc_x' not found")

    code = _draft(monkeypatch, _config("anthropic", enhancement_anthropic_workspace_id="wrkspc_x"),
                  lambda request: httpx.Response(404, json=body))
    assert code == "provider_error"


def test_non_json_error_body_stays_a_provider_error(data_dir, monkeypatch):
    code = _draft(monkeypatch, _config("openai"),
                  lambda request: httpx.Response(502, text=f"<html>{MARKER}</html>"))
    assert code == "provider_error"

