"""Diarizer engine selection: order, availability, no fallback and config parity."""
from __future__ import annotations

import pytest

from whisperstream.config_manager import MEETING_DIARIZER_CHOICES
from whisperstream.meetings import diarizer_registry as reg


def _engine(engine_id, *, available=True):
    probe = (lambda: available) if not isinstance(available, Exception) else _raiser(available)
    return reg.DiarizerEngine(id=engine_id, available=probe, ensure=lambda **_: None, make=lambda: None)


def _raiser(exc):
    def probe():
        raise exc
    return probe


@pytest.fixture(autouse=True)
def clean_registry(monkeypatch):
    monkeypatch.setattr(reg, "_engines", {})
    monkeypatch.setattr(reg, "_platform_loaded", True)
    yield


def test_config_choices_mirror_registry():
    assert MEETING_DIARIZER_CHOICES == reg.SELECTIONS
    assert reg.ENGINE_IDS == ("nemotron3",)


def test_without_adapters_there_is_no_engine():
    assert reg.resolve_engines("auto") == []


@pytest.mark.parametrize("selection", ["auto", "nemotron3"])
def test_available_nemotron_is_the_only_engine(selection):
    reg.register_engine(_engine("nemotron3"))
    assert [e.id for e in reg.resolve_engines(selection)] == ["nemotron3"]


@pytest.mark.parametrize("available", [False, RuntimeError("probe")])
def test_unavailable_or_failing_probe_leaves_no_engine(available):
    reg.register_engine(_engine("nemotron3", available=available))
    assert reg.resolve_engines("nemotron3") == []


@pytest.mark.parametrize("value", [None, "", "bogus", 3, "sherpa"])
def test_unknown_or_removed_selection_is_auto(value):
    assert reg.normalized_selection(value) == "auto"


@pytest.mark.parametrize("engine_id", ["sherpa", "pyannote"])
def test_register_rejects_unknown_id(engine_id):
    with pytest.raises(ValueError):
        reg.register_engine(_engine(engine_id))


def test_missing_adapter_module_is_ignored(monkeypatch):
    monkeypatch.setattr(reg, "_platform_loaded", False)
    monkeypatch.setattr(reg, "_PLATFORM_ENGINE_MODULES", ("whisperstream.meetings._no_such_adapter",))
    assert reg.resolve_engines("auto") == []
