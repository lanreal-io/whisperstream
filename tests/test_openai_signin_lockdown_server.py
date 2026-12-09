"""Entering Lockdown through the server ends a pending Sign in with ChatGPT
and closes the session manager's egress guard."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from starlette.testclient import TestClient

from tests.test_history_recovery_api import _Keychain

pytestmark = pytest.mark.usefixtures("accepted_eula")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("WHISPERSTREAM_DATA_DIR", str(tmp_path))
    keychain = _Keychain()
    monkeypatch.setattr("whisperstream.transcript_crypto.get_protected_secret_store", lambda: keychain)

    from whisperstream.config_manager import WhisperstreamConfig
    from whisperstream.server import WhisperstreamServer

    app = MagicMock()
    app.config = WhisperstreamConfig()
    app.history_initializing = False
    app.reload_config.side_effect = lambda cfg: setattr(app, "config", cfg)
    app.openai_session.status.return_value = {"state": "pending"}
    server = WhisperstreamServer(app, port=0, register_hotkeys=False)
    monkeypatch.setattr(server, "_protected_secret_store", lambda: keychain)
    yield TestClient(server.fastapi), app


def test_entering_lockdown_ends_a_pending_sign_in(env) -> None:
    client, app = env
    guard = app.openai_session.set_egress_guard.call_args.args[0]
    assert guard() is False
    assert client.post("/api/lockdown/enable", json={"password": "test-pass-one", "keychain_consent": True}).status_code == 200
    app.openai_session.cancel.assert_called()
    assert guard() is True
