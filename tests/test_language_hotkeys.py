"""Per-language dictation shortcuts: config layer and the press handler.

``language_hotkeys`` maps an ISO language code to a tap-style shortcut. They are
the lowest-priority shortcuts: validation drops an entry that collides with a
global or profile shortcut, or with an earlier language entry, and drops codes
the app does not know. A press changes ``language`` only when the loaded model
honours a set language and keeps serving the new one without a swap.
"""

from __future__ import annotations

import tempfile
import tomllib
from pathlib import Path

from whisperstream.config_manager import ConfigManager, WhisperstreamConfig


def _manager(tmpdir: str) -> ConfigManager:
    return ConfigManager(
        config_path=Path(tmpdir) / "config.toml",
        models_root=Path(tmpdir) / "models",
    )


class TestConfig:
    def test_default_is_empty_and_valid(self):
        config = WhisperstreamConfig()
        assert config.language_hotkeys == {}
        config.validate()

    def test_from_dict_normalizes_and_drops_blanks(self):
        config = WhisperstreamConfig.from_dict(
            {"language_hotkeys": {"FR": "CTRL+ALT+2", "es": "", "": "ctrl+alt+3"}}
        )
        assert config.language_hotkeys == {"fr": "ctrl+alt+2"}

    def test_validate_drops_unknown_codes(self):
        config = WhisperstreamConfig.from_dict(
            {"language_hotkeys": {"fr": "ctrl+alt+2", "xx": "ctrl+alt+9"}}
        )
        config.validate()
        assert config.language_hotkeys == {"fr": "ctrl+alt+2"}

    def test_validate_drops_collisions_with_global_shortcuts(self):
        config = WhisperstreamConfig.from_dict(
            {
                "push_to_talk_shortcut": "ctrl+alt+1",
                "always_on_shortcut": "ctrl+alt+4",
                "language_hotkeys": {
                    "en": "ctrl+alt+1",
                    "fr": "ctrl+alt+2",
                    "de": "ctrl+alt+4",
                },
            }
        )
        config.validate()
        assert config.push_to_talk_shortcut == "ctrl+alt+1"
        assert config.always_on_shortcut == "ctrl+alt+4"
        assert config.language_hotkeys == {"fr": "ctrl+alt+2"}

    def test_validate_drops_collisions_with_profile_shortcuts(self):
        config = WhisperstreamConfig.from_dict(
            {
                "profiles": [{"id": "chat", "name": "Chat", "prompt": "c"}],
                "default_profile_id": "chat",
                "profile_hotkeys": {"chat": "ctrl+alt+5"},
                "language_hotkeys": {"fr": "ctrl+alt+5", "es": "ctrl+alt+6"},
            }
        )
        config.validate()
        assert config.profile_hotkeys == {"chat": "ctrl+alt+5"}
        assert config.language_hotkeys == {"es": "ctrl+alt+6"}

    def test_validate_keeps_first_of_duplicate_language_shortcuts(self):
        config = WhisperstreamConfig.from_dict(
            {"language_hotkeys": {"fr": "ctrl+alt+2", "es": "CTRL+ALT+2"}}
        )
        config.validate()
        assert config.language_hotkeys == {"fr": "ctrl+alt+2"}

    def test_toml_round_trip(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            manager = _manager(tmpdir)
            config = WhisperstreamConfig.from_dict(
                {"language_hotkeys": {"fr": "ctrl+alt+2", "es": "ctrl+alt+3"}}
            )
            manager.save(config)
            raw = tomllib.loads((Path(tmpdir) / "config.toml").read_text("utf-8"))
            assert raw["language_hotkeys"] == {"fr": "ctrl+alt+2", "es": "ctrl+alt+3"}
            assert manager.load().language_hotkeys == {"fr": "ctrl+alt+2", "es": "ctrl+alt+3"}

    def test_empty_map_writes_no_table(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            manager = _manager(tmpdir)
            manager.save(WhisperstreamConfig())
            text = (Path(tmpdir) / "config.toml").read_text("utf-8")
            assert "[language_hotkeys]" not in text


# --- Press handling -----------------------------------------------------------

from unittest.mock import MagicMock  # noqa: E402

import pytest  # noqa: E402

from whisperstream.main import WhisperstreamApp, _stt_artifact_id  # noqa: E402
from whisperstream.model_downloader import ModelId  # noqa: E402


def _app(cfg: WhisperstreamConfig, loaded: ModelId) -> WhisperstreamApp:
    app = WhisperstreamApp.__new__(WhisperstreamApp)
    app.config = cfg
    app._loaded_stt_artifact_id = loaded
    return app


def _manual_cohere(language="en"):
    return WhisperstreamConfig(
        language=language, stt_backend="cohere", stt_model_selection_mode="manual",
    )


def _automatic_nano(language="en"):
    return WhisperstreamConfig.from_dict(
        {"language": language, "stt_model_selection_mode": "automatic", "stt_automatic_lineup": 2}
    )


class TestPlanLanguageSwitch:
    def test_manual_cohere_switches_in_place(self):
        outcome, new_config = _app(_manual_cohere(), ModelId.COHERE_TRANSCRIBE_INT8).plan_language_switch("fr")
        assert outcome == "switched"
        assert new_config.language == "fr"
        assert new_config.stt_backend == "cohere"

    def test_same_language_is_unchanged(self):
        assert _app(_manual_cohere("fr"), ModelId.COHERE_TRANSCRIBE_INT8).plan_language_switch("fr") == ("unchanged", None)

    def test_language_outside_the_model_is_unsupported(self):
        assert _app(_manual_cohere(), ModelId.COHERE_TRANSCRIBE_INT8).plan_language_switch("ru") == ("unsupported", None)

    def test_automatic_nano_switches_between_its_languages(self):
        cfg = _automatic_nano()
        assert _stt_artifact_id(cfg) == ModelId.COHERE_TRANSCRIBE_2_NANO_INT8
        outcome, new_config = _app(cfg, ModelId.COHERE_TRANSCRIBE_2_NANO_INT8).plan_language_switch("ja")
        assert outcome == "switched" and new_config.language == "ja"

    def test_automatic_switch_that_needs_another_model_is_unsupported(self):
        cfg = _automatic_nano()
        # Russian is not a Cohere language; Automatic would pick another model.
        assert _app(cfg, ModelId.COHERE_TRANSCRIBE_2_NANO_INT8).plan_language_switch("ru") == ("unsupported", None)

    def test_parakeet_detects_the_language(self):
        cfg = WhisperstreamConfig(language="fr", stt_backend="parakeet", stt_model_selection_mode="manual")
        assert _app(cfg, ModelId.PARAKEET_V3_INT8).plan_language_switch("de") == ("detects", None)

    @pytest.mark.parametrize("forced,expected", [(True, "switched"), (False, "detects")])
    def test_qwen_honours_a_language_only_when_forced(self, forced, expected):
        cfg = WhisperstreamConfig(
            language="en", stt_backend="qwen", stt_model_selection_mode="manual",
            qwen_force_language=forced,
        )
        assert _app(cfg, ModelId.QWEN3_ASR_06B_INT8).plan_language_switch("ja")[0] == expected

    def test_transcribe_2_detecting_the_language_cannot_switch(self):
        cfg = _automatic_nano()
        cfg.cohere_detect_language = True
        assert _app(cfg, ModelId.COHERE_TRANSCRIBE_2_NANO_INT8).plan_language_switch("ja") == ("detects", None)

    def test_detect_setting_does_not_affect_transcribe_1(self):
        cfg = _manual_cohere()
        cfg.cohere_detect_language = True
        assert _app(cfg, ModelId.COHERE_TRANSCRIBE_INT8).plan_language_switch("fr")[0] == "switched"

    def test_busy_while_a_model_swap_runs(self):
        app = _app(_manual_cohere(), ModelId.COHERE_TRANSCRIBE_INT8)
        app._stt_swap_in_progress = True
        assert app.plan_language_switch("fr") == ("busy", None)


class TestHotkeyRegistration:
    def test_language_entries_join_the_profile_registry(self):
        app = _app(
            WhisperstreamConfig(
                profiles=[{"id": "chat", "name": "Chat", "prompt": "c"}],
                default_profile_id="chat",
                profile_hotkeys={"chat": "ctrl+alt+5"},
                language_hotkeys={"fr": "ctrl+alt+2"},
            ),
            ModelId.COHERE_TRANSCRIBE_INT8,
        )
        app.keyboard = MagicMock()
        app.logger = MagicMock()
        app._register_profile_hotkeys()
        hotkeys, callback = app.keyboard.register_profile_hotkeys.call_args.args
        assert hotkeys == {"chat": "ctrl+alt+5", "language:fr": "ctrl+alt+2"}
        assert callback == app._on_profile_or_language_hotkey

    def test_dispatch_routes_by_prefix(self):
        app = _app(_manual_cohere(), ModelId.COHERE_TRANSCRIBE_INT8)
        app.logger = MagicMock()
        app._require_acceptance = lambda *a, **k: True
        app.set_manual_profile = MagicMock()
        handler = MagicMock()
        app.set_language_hotkey_handler(handler)
        app._on_profile_or_language_hotkey("language:fr")
        app._on_profile_or_language_hotkey("chat")
        handler.assert_called_once_with("fr")
        app.set_manual_profile.assert_called_once_with("chat")


class TestServerSwitch:
    """The server coroutine saves only an in-place switch and always reports."""

    def _server(self, outcome, new_config):
        import asyncio
        from types import SimpleNamespace

        from whisperstream.server.app import WhisperstreamServer

        app = SimpleNamespace(
            config=WhisperstreamConfig(),
            plan_language_switch=MagicMock(return_value=(outcome, new_config)),
            config_manager=MagicMock(),
            reload_config=MagicMock(),
        )
        server = SimpleNamespace(
            _app=app, _logger=MagicMock(), broadcast=MagicMock(),
            _publish_config_change=MagicMock(),
        )
        asyncio.run(WhisperstreamServer._switch_language_from_shortcut(server, "fr"))
        return server, app

    def test_switch_saves_reloads_and_broadcasts(self):
        new_config = _manual_cohere("fr")
        server, app = self._server("switched", new_config)
        app.config_manager.save.assert_called_once_with(new_config)
        app.reload_config.assert_called_once_with(new_config)
        server.broadcast.assert_called_once_with(
            {"type": "language.switched", "language": "fr", "outcome": "switched"}
        )

    @pytest.mark.parametrize("outcome", ["unsupported", "unchanged"])
    def test_other_outcomes_report_without_saving(self, outcome):
        server, app = self._server(outcome, None)
        app.config_manager.save.assert_not_called()
        server.broadcast.assert_called_once_with(
            {"type": "language.switched", "language": "fr", "outcome": outcome}
        )

    def test_detects_names_the_model_family(self):
        server, app = self._server("detects", None)
        app.config_manager.save.assert_not_called()
        server.broadcast.assert_called_once_with(
            {"type": "language.switched", "language": "fr", "outcome": "detects", "model": "parakeet"}
        )

    def test_busy_is_silent(self):
        server, app = self._server("busy", None)
        server.broadcast.assert_not_called()
        app.config_manager.save.assert_not_called()
