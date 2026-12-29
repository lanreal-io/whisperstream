"""Cleanup chunk plan follows the active model until the user sets it."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from whisperstream.cleanup_chunker import (
    CLOUD_CHUNK_PLAN,
    FINETUNED_CHUNK_PLAN,
    STANDARD_CHUNK_PLAN,
)
from whisperstream.config_manager import (
    ConfigManager,
    WhisperstreamConfig,
    apply_chunk_plan_edit,
)
from whisperstream.enhancement_models import (
    chunk_plan_for_model,
    cleanup_chunk_plan,
    get_local_model,
)

FINETUNED_ID = "stream-1-mini"
GENERAL_LOCAL_ID = "gemma4-e2b-instruct"


def _local(model_id: str, **overrides) -> WhisperstreamConfig:
    return WhisperstreamConfig(
        enhancement_provider="local", enhancement_local_model=model_id, **overrides
    )


def test_catalog_metadata_selects_the_plan():
    assert get_local_model(FINETUNED_ID)["trained_modes"]
    assert chunk_plan_for_model(get_local_model(FINETUNED_ID)) == FINETUNED_CHUNK_PLAN
    assert chunk_plan_for_model(get_local_model(GENERAL_LOCAL_ID)) == STANDARD_CHUNK_PLAN
    assert chunk_plan_for_model(None) == STANDARD_CHUNK_PLAN


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        (_local(FINETUNED_ID), FINETUNED_CHUNK_PLAN),
        (_local(GENERAL_LOCAL_ID), STANDARD_CHUNK_PLAN),
        (_local("unknown-model"), STANDARD_CHUNK_PLAN),
        # A remembered fine-tuned local model does not apply to cloud cleanup.
        (
            WhisperstreamConfig(
                enhancement_provider="gemini", enhancement_local_model=FINETUNED_ID
            ),
            CLOUD_CHUNK_PLAN,
        ),
        (WhisperstreamConfig(enhancement_provider="openai"), CLOUD_CHUNK_PLAN),
        (WhisperstreamConfig(enhancement_provider="anthropic"), CLOUD_CHUNK_PLAN),
        (WhisperstreamConfig(enhancement_provider="ollama"), STANDARD_CHUNK_PLAN),
        (WhisperstreamConfig(enhancement_provider="custom"), STANDARD_CHUNK_PLAN),
        (WhisperstreamConfig(enhancement_provider="chatgpt"), STANDARD_CHUNK_PLAN),
    ],
)
def test_automatic_plan_follows_the_effective_model(config, expected):
    assert cleanup_chunk_plan(config) == expected


def test_lockdown_uses_the_local_model_that_actually_runs():
    config = WhisperstreamConfig(
        enhancement_provider="gemini",
        enhancement_local_model=FINETUNED_ID,
        lockdown_mode=True,
    )
    assert config.effective_provider() == "local"
    assert cleanup_chunk_plan(config) == FINETUNED_CHUNK_PLAN


def test_automatic_plan_ignores_stored_values():
    config = _local(
        FINETUNED_ID, enhancement_words_per_chunk=80, enhancement_limit_first_chunk=True
    )
    assert cleanup_chunk_plan(config) == FINETUNED_CHUNK_PLAN


def test_user_set_plan_applies_to_every_model():
    for model_id in (FINETUNED_ID, GENERAL_LOCAL_ID):
        config = _local(
            model_id,
            enhancement_words_per_chunk=200,
            enhancement_limit_first_chunk=False,
            enhancement_chunk_plan_custom=True,
        )
        plan = cleanup_chunk_plan(config)
        assert (plan.target_words, plan.limit_first_chunk) == (200, False)


def test_client_payload_reports_the_effective_plan():
    payload = ConfigManager.client_dict(_local(FINETUNED_ID))
    assert payload["enhancement_words_per_chunk"] == 150
    assert payload["enhancement_limit_first_chunk"] is False
    assert payload["enhancement_chunk_plan_custom"] is False

    payload = ConfigManager.client_dict(_local(GENERAL_LOCAL_ID))
    assert payload["enhancement_words_per_chunk"] == 120
    assert payload["enhancement_limit_first_chunk"] is True
    assert payload["enhancement_split_above_words"] == 120

    payload = ConfigManager.client_dict(WhisperstreamConfig(enhancement_provider="gemini"))
    assert payload["enhancement_words_per_chunk"] == 120
    assert payload["enhancement_split_above_words"] == 300


def test_cloud_plan_cleans_up_to_300_words_in_one_request():
    assert CLOUD_CHUNK_PLAN.split_above_words == 300
    assert STANDARD_CHUNK_PLAN.split_above_words == STANDARD_CHUNK_PLAN.target_words
    assert FINETUNED_CHUNK_PLAN.split_above_words == FINETUNED_CHUNK_PLAN.target_words


def test_user_set_plan_splits_at_the_users_chunk_size_on_cloud():
    config = WhisperstreamConfig(
        enhancement_provider="gemini",
        enhancement_words_per_chunk=200,
        enhancement_chunk_plan_custom=True,
    )
    assert cleanup_chunk_plan(config).split_above_words == 200


class TestApplyChunkPlanEdit:
    def _apply(self, previous, body):
        merged = previous.to_dict()
        merged.update(body)
        new_config = WhisperstreamConfig.from_dict(merged)
        apply_chunk_plan_edit(previous, new_config, body)
        return new_config

    def test_editing_words_marks_user_set_and_freezes_the_shown_limit(self):
        updated = self._apply(_local(FINETUNED_ID), {"enhancement_words_per_chunk": 250})
        assert updated.enhancement_chunk_plan_custom is True
        assert updated.enhancement_words_per_chunk == 250
        # The user saw "no first-chunk limit" for the fine-tuned model.
        assert updated.enhancement_limit_first_chunk is False

    def test_editing_limit_freezes_the_shown_word_count(self):
        updated = self._apply(
            _local(FINETUNED_ID), {"enhancement_limit_first_chunk": True}
        )
        assert updated.enhancement_chunk_plan_custom is True
        assert updated.enhancement_words_per_chunk == 150
        assert updated.enhancement_limit_first_chunk is True

    def test_unrelated_save_keeps_automatic(self):
        updated = self._apply(_local(FINETUNED_ID), {"enhancement_local_model": GENERAL_LOCAL_ID})
        assert updated.enhancement_chunk_plan_custom is False
        assert cleanup_chunk_plan(updated) == STANDARD_CHUNK_PLAN

    def test_explicit_reset_returns_to_automatic(self):
        previous = _local(
            FINETUNED_ID,
            enhancement_words_per_chunk=200,
            enhancement_chunk_plan_custom=True,
        )
        updated = self._apply(previous, {"enhancement_chunk_plan_custom": False})
        assert updated.enhancement_chunk_plan_custom is False
        assert cleanup_chunk_plan(updated) == FINETUNED_CHUNK_PLAN

    def test_user_set_values_survive_a_model_change(self):
        previous = _local(
            FINETUNED_ID,
            enhancement_words_per_chunk=200,
            enhancement_limit_first_chunk=False,
            enhancement_chunk_plan_custom=True,
        )
        updated = self._apply(previous, {"enhancement_local_model": GENERAL_LOCAL_ID})
        plan = cleanup_chunk_plan(updated)
        assert (plan.target_words, plan.limit_first_chunk) == (200, False)


@pytest.fixture
def _isolated_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("WHISPERSTREAM_DATA_DIR", str(tmp_path / "app-data"))


@pytest.mark.usefixtures("accepted_eula", "_isolated_data_dir")
def test_config_route_follows_model_until_user_edits():
    from whisperstream.server import WhisperstreamServer

    app = MagicMock()
    app.config = _local(FINETUNED_ID)
    app.parakeet = MagicMock()
    app.license_manager.status.return_value = {"is_pro": True}
    app.license_manager.maybe_revalidate = AsyncMock(return_value=None)
    app.dictation_state_snapshot.return_value = None
    app.reload_config.side_effect = lambda new: setattr(app, "config", new)
    server = WhisperstreamServer(app, port=0, register_hotkeys=False)

    with TestClient(server.fastapi) as client:
        shown = client.get("/api/config").json()
        assert (shown["enhancement_words_per_chunk"], shown["enhancement_limit_first_chunk"]) == (150, False)

        # Switching to a general model changes the automatic plan.
        saved = client.put(
            "/api/config", json={"enhancement_local_model": GENERAL_LOCAL_ID}
        ).json()
        assert (saved["enhancement_words_per_chunk"], saved["enhancement_limit_first_chunk"]) == (120, True)
        assert saved["enhancement_chunk_plan_custom"] is False

        # A user edit sticks across a later model change.
        saved = client.put("/api/config", json={"enhancement_words_per_chunk": 180}).json()
        assert saved["enhancement_chunk_plan_custom"] is True
        saved = client.put(
            "/api/config", json={"enhancement_local_model": FINETUNED_ID}
        ).json()
        assert (saved["enhancement_words_per_chunk"], saved["enhancement_limit_first_chunk"]) == (180, True)

        # Reset follows the model again.
        saved = client.put(
            "/api/config", json={"enhancement_chunk_plan_custom": False}
        ).json()
        assert (saved["enhancement_words_per_chunk"], saved["enhancement_limit_first_chunk"]) == (150, False)
