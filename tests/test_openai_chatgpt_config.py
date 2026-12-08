"""Config choice and protected storage for the ChatGPT sign-in session."""
from __future__ import annotations

import json

import pytest

from whisperstream.config_manager import WhisperstreamConfig
from whisperstream.openai_chatgpt_store import ChatGptSessionStore, StoredSession
from whisperstream.protected_secret_contract import (
    ProtectedSecretError,
    ProtectedSecretFailure,
    ProtectedSecretOperation,
    ProtectedSecretPurpose,
    ProtectionAvailability,
)


class FakeStore:
    def __init__(self) -> None:
        self.items: dict[str, bytes] = {}
        self.purposes: list[ProtectedSecretPurpose] = []
        self.deleted: list[str] = []
        self.n = 0

    def availability(self):
        return ProtectionAvailability.AVAILABLE

    def store(self, secret: bytes, *, purpose):
        self.n += 1
        ref = f"enc:{self.n}"
        self.items[ref] = secret
        self.purposes.append(purpose)
        return ref

    def load(self, reference: str) -> bytes:
        if reference not in self.items:
            raise ProtectedSecretError(ProtectedSecretOperation.LOAD, ProtectedSecretFailure.NOT_FOUND)
        return self.items[reference]

    def delete(self, reference: str) -> None:
        self.deleted.append(reference)
        self.items.pop(reference, None)


def _session(**over) -> StoredSession:
    base = dict(
        client_id="oaiapp_x",
        access_token="at-secret",
        refresh_token="rt-secret",
        id_token="idt",
        expires_at=1000.0,
        email="sam@example.com",
        plan="plus",
    )
    base.update(over)
    return StoredSession(**base)


def test_openai_auth_defaults_to_api_key_and_validates():
    cfg = WhisperstreamConfig()
    assert cfg.enhancement_openai_auth == "api_key"
    cfg.enhancement_openai_auth = "chatgpt"
    cfg.validate()
    cfg.enhancement_openai_auth = "password"
    with pytest.raises(ValueError):
        cfg.validate()


def test_host_id_is_opaque_and_stable(tmp_path):
    store = ChatGptSessionStore(tmp_path, secret_store=FakeStore())
    first = store.host_id()
    assert first.startswith("urn:uuid:")
    assert ChatGptSessionStore(tmp_path, secret_store=FakeStore()).host_id() == first


def test_session_round_trip_keeps_tokens_out_of_plain_file(tmp_path):
    secrets = FakeStore()
    store = ChatGptSessionStore(tmp_path, secret_store=secrets)
    store.save_session(_session())
    raw = (tmp_path / "openai-chatgpt.json").read_text(encoding="utf-8")
    assert "at-secret" not in raw and "rt-secret" not in raw and "sam@example.com" not in raw
    assert secrets.purposes == [ProtectedSecretPurpose.OAUTH_SESSION]
    loaded = ChatGptSessionStore(tmp_path, secret_store=secrets).load_session()
    assert loaded == _session()


def test_rotation_deletes_previous_reference(tmp_path):
    secrets = FakeStore()
    store = ChatGptSessionStore(tmp_path, secret_store=secrets)
    store.save_session(_session())
    store.save_session(_session(access_token="at2", refresh_token="rt2"))
    assert secrets.deleted == ["enc:1"]
    assert store.load_session().refresh_token == "rt2"


def test_clear_keeps_host_id_and_drops_client(tmp_path):
    secrets = FakeStore()
    store = ChatGptSessionStore(tmp_path, secret_store=secrets)
    host = store.host_id()
    store.save_session(_session())
    store.clear_session()
    assert store.load_session() is None
    assert store.host_id() == host
    assert "enc:1" in secrets.deleted
    data = json.loads((tmp_path / "openai-chatgpt.json").read_text(encoding="utf-8"))
    assert data.get("reference") is None


def test_unreadable_session_loads_as_none(tmp_path):
    secrets = FakeStore()
    store = ChatGptSessionStore(tmp_path, secret_store=secrets)
    store.save_session(_session())
    secrets.items.clear()
    assert store.load_session() is None


def test_pending_client_id_survives_without_session(tmp_path):
    store = ChatGptSessionStore(tmp_path, secret_store=FakeStore())
    store.set_pending_client_id("oaiapp_y")
    assert store.pending_client_id() == "oaiapp_y"
    store.clear_session()
    assert store.pending_client_id() is None
