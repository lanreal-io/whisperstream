"""Sign in with ChatGPT HTTP routes: start, status, cancel, sign-out, Lockdown."""
from __future__ import annotations

import urllib.parse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_openai_chatgpt_config import FakeStore
from tests.test_openai_chatgpt_session import FakeAuth
from whisperstream import byok_consent
from whisperstream.config_manager import WhisperstreamConfig
from whisperstream.openai_chatgpt_session import ChatGptSessionManager
from whisperstream.openai_chatgpt_store import ChatGptSessionStore, StoredSession
from whisperstream.server.routes.openai_signin import register_openai_signin_routes


@pytest.fixture
def env(tmp_path, monkeypatch):
    auth = FakeAuth()
    events: list[dict] = []
    store = ChatGptSessionStore(tmp_path, secret_store=FakeStore())
    mgr = ChatGptSessionManager(store, http_factory=auth.factory(), on_change=events.append, port=0)
    state = {"cfg": WhisperstreamConfig(), "locked": False, "saved": []}
    removed: list[str] = []
    monkeypatch.setattr(
        "whisperstream.server.routes.openai_signin.remove_provider",
        lambda provider: removed.append(provider) or 1,
    )

    def save(cfg):
        state["saved"].append(cfg)
        state["cfg"] = cfg

    api = FastAPI()
    register_openai_signin_routes(
        api, current_session=lambda: mgr, current_config=lambda: state["cfg"],
        save_config=save, reload_config=lambda cfg: None, locked=lambda: state["locked"],
    )
    with TestClient(api) as client:
        yield client, mgr, store, state, events, removed, auth
    mgr.close()


def _sign_in(store):
    store.save_session(StoredSession(client_id="oaiapp_issued", access_token="at", refresh_token="rt",
                                     id_token="i", expires_at=9e12, email="sam@example.com"))


def test_status_signed_out(env):
    client, *_ = env
    body = client.get("/api/enhancement/openai/sign-in").json()
    assert body["state"] == "signed_out" and body["locked"] is False


def test_start_returns_url_and_broadcasts_pending(env):
    client, mgr, store, state, events, *_ = env
    body = client.post("/api/enhancement/openai/sign-in").json()
    assert urllib.parse.urlparse(body["authorize_url"]).netloc == "auth.openai.com"
    assert body["state"] == "pending"
    assert events[-1]["state"] == "pending"


def test_cancel_returns_to_signed_out(env):
    client, *_ = env
    client.post("/api/enhancement/openai/sign-in")
    assert client.post("/api/enhancement/openai/sign-in/cancel").json()["state"] == "signed_out"


def test_lockdown_refuses_sign_in(env):
    client, mgr, store, state, *_ = env
    state["locked"] = True
    response = client.post("/api/enhancement/openai/sign-in")
    assert response.status_code == 403
    assert response.json()["error_code"] == "lockdown_provider_unavailable"
    assert mgr.status()["state"] == "signed_out"


def test_lockdown_keeps_existing_sign_in(env):
    client, mgr, store, state, *_ = env
    _sign_in(store)
    mgr2 = ChatGptSessionManager(store, port=0)
    assert mgr2.status()["state"] == "signed_in"
    state["locked"] = True
    assert store.load_session() is not None


def test_lockdown_sign_out_deletes_locally_without_contacting_openai(env):
    client, mgr, store, state, events, removed, auth = env
    _sign_in(store)
    host = store.host_id()
    state["locked"] = True
    assert client.post("/api/enhancement/openai/sign-out").status_code == 200
    assert store.load_session() is None
    assert auth.revoked == []
    assert store.host_id() != host


def test_sign_out_forgets_the_install_id(env):
    client, mgr, store, *_ = env
    _sign_in(store)
    host = store.host_id()
    client.post("/api/enhancement/openai/sign-out")
    assert store.host_id() != host


def test_sign_out_without_api_key_revokes_consent_and_stops_route(env):
    client, mgr, store, state, events, removed, auth = env
    _sign_in(store)
    cfg = WhisperstreamConfig()
    cfg.enhancement_provider = "openai"
    cfg.enhancement_openai_auth = "chatgpt"
    cfg.enhancement_enabled = True
    state["cfg"] = cfg
    body = client.post("/api/enhancement/openai/sign-out").json()
    assert body["state"] == "signed_out" and body["consent_records_removed"] == 1
    assert removed == ["openai"]
    assert store.load_session() is None
    assert state["cfg"].enhancement_enabled is False
    assert state["cfg"].enhancement_openai_auth == "chatgpt"


def test_sign_out_keeps_consent_when_api_key_remains(env):
    client, mgr, store, state, events, removed, auth = env
    _sign_in(store)
    cfg = WhisperstreamConfig()
    cfg.enhancement_provider = "gemini"
    cfg.enhancement_openai_api_key = "enc:synthetic"
    cfg.enhancement_enabled = True
    state["cfg"] = cfg
    body = client.post("/api/enhancement/openai/sign-out").json()
    assert body["consent_records_removed"] == 0 and removed == []
    assert state["saved"] == []


def test_status_exposes_only_content_free_fields(env):
    client, *_ = env
    client.post("/api/enhancement/openai/sign-in/cancel")
    body = client.get("/api/enhancement/openai/sign-in").json()
    assert set(body) <= {"state", "reason", "email", "plan", "problem", "authorize_url", "locked"}


def test_account_models_need_a_session(env):
    client, *_ = env
    response = client.get("/api/enhancement/openai/models")
    assert response.status_code == 409 and response.json()["error_code"] == "signed_out"


def test_account_models_refused_in_lockdown(env):
    client, mgr, store, state, *_ = env
    state["locked"] = True
    assert client.get("/api/enhancement/openai/models").status_code == 403


def test_status_under_lockdown_ends_a_pending_sign_in(env):
    client, mgr, store, state, *_ = env
    assert client.post("/api/enhancement/openai/sign-in").json()["state"] == "pending"
    state["locked"] = True
    body = client.get("/api/enhancement/openai/sign-in").json()
    assert body["state"] == "signed_out" and body["locked"] is True
