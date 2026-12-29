"""Tuning settings follow the code default until the user changes them.

``user_set`` lists the following settings the user changed. Any other setting in
``FOLLOWS_DEFAULT_FIELDS`` takes the code default on load, so a new default
reaches existing installs without overriding a user's choice.
"""

from __future__ import annotations

from dataclasses import fields
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from whisperstream import config_manager as cm
from whisperstream.config_manager import (
    FOLLOWS_DEFAULT_FIELDS,
    ConfigManager,
    WhisperstreamConfig,
)


def _manager(tmp_path) -> ConfigManager:
    return ConfigManager(config_path=tmp_path / "config.toml", models_root=tmp_path / "models")


def _write(tmp_path, text: str) -> None:
    (tmp_path / "config.toml").write_text(text, encoding="utf-8")


def _with_default(monkeypatch, name: str, value) -> None:
    """Simulate a later release that changed one field's code default."""
    original = WhisperstreamConfig

    def patched(*args, **kwargs):
        kwargs.setdefault(name, value)
        return original(*args, **kwargs)

    monkeypatch.setattr(cm, "_default_config", lambda: patched())


def test_follow_list_names_real_fields_and_excludes_owner_fixed_settings():
    names = {f.name for f in fields(WhisperstreamConfig)}
    assert set(FOLLOWS_DEFAULT_FIELDS) <= names
    # Owner decisions: models, privacy, preferences and old flags never follow.
    for fixed in (
        "stt_backend", "parakeet_model", "enhancement_provider", "enhancement_local_model",
        "theme", "audio_feedback", "history_enabled", "transcript_retention_days",
        "lockdown_idle_lock_seconds", "input_style", "enhancement_words_per_chunk",
        "primary_shortcut", "claude_reply_auto_submit",
    ):
        assert fixed not in FOLLOWS_DEFAULT_FIELDS


def test_user_set_keeps_only_known_following_fields_in_order():
    cfg = WhisperstreamConfig.from_dict(
        {"user_set": ["model_timeout", "theme", 3, "model_timeout", "threads"]}
    )
    assert cfg.user_set == ["model_timeout", "threads"]
    assert WhisperstreamConfig.from_dict({"user_set": "model_timeout"}).user_set == []


def test_new_install_writes_an_empty_list(tmp_path):
    mgr = _manager(tmp_path)
    cfg = mgr.load()
    assert cfg.user_set == []
    mgr.save(cfg)
    assert "user_set = []" in (tmp_path / "config.toml").read_text(encoding="utf-8")


def test_pre_feature_file_marks_only_values_that_differ_from_default(tmp_path):
    # threads is stored as "" for None; 0 vs 0.0 mixes types. Neither is a choice.
    _write(
        tmp_path,
        'threads = ""\nmodel_timeout = 0\nenhancement_timeout_seconds = 8.0\n'
        "keystroke_delay_ms = 15\nalways_on_pause_s = 1.5\n",
    )
    cfg = _manager(tmp_path).load()
    assert set(cfg.user_set) == {"keystroke_delay_ms", "enhancement_timeout_seconds"}
    assert cfg.enhancement_timeout_seconds == 8.0
    assert cfg.keystroke_delay_ms == 15


def test_classification_runs_once(tmp_path):
    mgr = _manager(tmp_path)
    _write(tmp_path, "keystroke_delay_ms = 15\n")
    mgr.save(mgr.load())
    text = (tmp_path / "config.toml").read_text(encoding="utf-8")
    assert 'user_set = ["keystroke_delay_ms"]' in text


def test_untouched_setting_takes_a_new_default(tmp_path, monkeypatch):
    mgr = _manager(tmp_path)
    mgr.save(mgr.load())  # stores today's defaults with an empty user_set
    _with_default(monkeypatch, "enhancement_timeout_seconds", 9.0)
    assert mgr.load().enhancement_timeout_seconds == 9.0


def test_user_set_setting_keeps_its_value_after_a_default_change(tmp_path, monkeypatch):
    mgr = _manager(tmp_path)
    cfg = mgr.load()
    cfg.enhancement_timeout_seconds = 5.0  # equal to today's default, but chosen
    cfg.user_set = ["enhancement_timeout_seconds"]
    mgr.save(cfg)
    _with_default(monkeypatch, "enhancement_timeout_seconds", 9.0)
    reloaded = mgr.load()
    assert reloaded.enhancement_timeout_seconds == 5.0
    assert reloaded.user_set == ["enhancement_timeout_seconds"]


def test_client_payload_omits_user_set():
    assert "user_set" not in ConfigManager.client_dict(WhisperstreamConfig())


class TestSaveMarksChanges:
    def test_changed_value_marks(self, tmp_path):
        mgr = _manager(tmp_path)
        cfg = mgr.load()
        cfg.keystroke_delay_ms = 10
        mgr.save(cfg)
        assert cfg.user_set == ["keystroke_delay_ms"]
        assert mgr.load().keystroke_delay_ms == 10

    def test_default_value_does_not_mark(self, tmp_path):
        mgr = _manager(tmp_path)
        cfg = mgr.load()
        cfg.model_timeout = 0
        mgr.save(cfg)
        assert cfg.user_set == []

    def test_non_following_keys_never_mark(self, tmp_path):
        mgr = _manager(tmp_path)
        cfg = mgr.load()
        cfg.theme = "dark"
        mgr.save(cfg)
        assert cfg.user_set == []

    def test_marks_are_sticky(self, tmp_path):
        mgr = _manager(tmp_path)
        cfg = mgr.load()
        cfg.keystroke_delay_ms = 10
        mgr.save(cfg)
        cfg.keystroke_delay_ms = 0
        mgr.save(cfg)
        assert mgr.load().user_set == ["keystroke_delay_ms"]

    def test_client_payload_cannot_change_user_set(self, tmp_path):
        mgr = _manager(tmp_path)
        current = WhisperstreamConfig(user_set=["model_timeout"])
        decoded = mgr.config_from_client_dict({"user_set": ["threads"]}, current=current)
        assert decoded.user_set == ["model_timeout"]


@pytest.mark.usefixtures("accepted_eula")
def test_config_put_cannot_change_user_set(tmp_path, monkeypatch):
    monkeypatch.setenv("WHISPERSTREAM_DATA_DIR", str(tmp_path / "app-data"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    from whisperstream.server import WhisperstreamServer

    app = MagicMock()
    app.config = WhisperstreamConfig(user_set=["model_timeout"])
    app.parakeet = MagicMock()
    app.license_manager.status.return_value = {"is_pro": True}
    app.license_manager.maybe_revalidate = AsyncMock(return_value=None)
    app.dictation_state_snapshot.return_value = None
    app.reload_config.side_effect = lambda new: setattr(app, "config", new)
    server = WhisperstreamServer(app, port=0, register_hotkeys=False)
    with TestClient(server.fastapi) as client:
        response = client.put("/api/config", json={"keystroke_delay_ms": 25, "user_set": ["threads"]})
    assert response.status_code == 200
    assert server._app.config.keystroke_delay_ms == 25
    assert server._app.config.user_set == ["model_timeout"]
    assert "user_set" not in response.json()


def test_pre_feature_file_classifies_against_launch_defaults(tmp_path, monkeypatch):
    # A launch-era file still on the shipped value keeps following after a later
    # default change, even though load never rewrote it.
    mgr = _manager(tmp_path)
    _write(tmp_path, "enhancement_timeout_seconds = 5.0\n")
    mgr.load()
    assert (tmp_path / "config.toml").read_text(encoding="utf-8") == "enhancement_timeout_seconds = 5.0\n"
    _with_default(monkeypatch, "enhancement_timeout_seconds", 9.0)
    loaded = mgr.load()
    assert loaded.enhancement_timeout_seconds == 9.0
    assert loaded.user_set == []
