"""Meeting notes drafting through the shared Sign in with ChatGPT session."""
from __future__ import annotations

import pytest

from whisperstream.byok_consent import record_consent
from whisperstream.config_manager import WhisperstreamConfig
from whisperstream.enhancement_security import consent_target
from whisperstream.meetings.notes_service import MeetingNotesService, notes_route_config


@pytest.fixture()
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("WHISPERSTREAM_DATA_DIR", str(tmp_path))
    return tmp_path


def _service(config, signed_in):
    return MeetingNotesService(
        store=lambda: None, config=lambda: config, controller=lambda: None,
        broadcast=lambda _e: None, loop=lambda: None, acquire_local=lambda: None,
        cloud_enhancer=lambda _c: None, cloud_catalog=lambda: {
            "openai": [{"id": "gpt-6-luna", "label": "GPT-6 Luna", "notes_recommended": True}],
        },
        chatgpt_signed_in=lambda: signed_in,
    )


def _config(**kw):
    values = dict(enhancement_enabled=True, enhancement_provider="openai",
                  enhancement_openai_auth="chatgpt", enhancement_openai_model="gpt-6-luna")
    values.update(kw)
    return WhisperstreamConfig(**values)


def _consent(config, provider="openai"):
    target = consent_target(config, provider=provider)
    record_consent(provider, "Synthetic test consent", target=target)


def test_following_enhancement_is_usable_with_session_and_no_key(data_dir):
    config = _config()
    _consent(config)
    route = _service(config, signed_in=True).route()
    assert route.usable and route.provider == "openai"


def test_signed_out_session_is_not_a_credential(data_dir):
    config = _config(enhancement_openai_api_key="enc:synthetic")
    _consent(config)
    route = _service(config, signed_in=False).route()
    assert not route.usable and route.reason == "enhancement_unavailable"


def test_notes_model_openai_carries_auth_choice(data_dir):
    config = _config(enhancement_provider="gemini", enhancement_gemini_api_key="enc:synthetic",
                     meeting_notes_mode="model", meeting_notes_provider="openai",
                     meeting_notes_model="gpt-6-luna")
    provider, view, source = notes_route_config(config)
    assert (provider, source) == ("openai", "notes")
    assert view.enhancement_openai_auth == "chatgpt"
    _consent(view)
    route = _service(config, signed_in=True).route()
    assert route.usable and route.model == "gpt-6-luna"


def test_notes_picker_offers_openai_when_signed_in_without_key(data_dir):
    config = _config(enhancement_provider="gemini", enhancement_gemini_api_key="enc:synthetic")
    service = _service(config, signed_in=True)
    providers = service._notes_model(config, service.route())["providers"]
    assert any(p["id"] == "openai" for p in providers)
    signed_out = _service(config, signed_in=False)
    assert not any(p["id"] == "openai" for p in signed_out._notes_model(config, signed_out.route())["providers"])
