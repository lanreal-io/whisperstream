"""Always-on mode config: shortcut slot, timing ranges and conflicts."""

from __future__ import annotations

import pytest

from whisperstream.config_manager import WhisperstreamConfig


def test_defaults() -> None:
    conf = WhisperstreamConfig()
    assert conf.always_on_shortcut == ""
    assert conf.always_on_pause_s == 1.5
    assert conf.always_on_streaming is False
    assert conf.always_on_chunk_s == 10.0


def test_from_dict_normalizes_shortcut_and_rounds_times() -> None:
    conf = WhisperstreamConfig.from_dict(
        {
            "always_on_shortcut": "CTRL+ALT+H",
            "always_on_pause_s": "1.234",
            "always_on_streaming": 1,
            "always_on_chunk_s": 12.06,
        }
    )
    assert conf.always_on_shortcut == "ctrl+alt+h"
    assert conf.always_on_pause_s == 1.2
    assert conf.always_on_streaming is True
    assert conf.always_on_chunk_s == 12.1


def test_from_dict_garbage_times_fall_back_to_defaults() -> None:
    conf = WhisperstreamConfig.from_dict(
        {"always_on_pause_s": "soon", "always_on_chunk_s": None}
    )
    assert conf.always_on_pause_s == 1.5
    assert conf.always_on_chunk_s == 10.0


@pytest.mark.parametrize(
    "field,value",
    [
        ("always_on_pause_s", 0.4),
        ("always_on_pause_s", 5.1),
        ("always_on_chunk_s", 4.9),
        ("always_on_chunk_s", 30.1),
    ],
)
def test_out_of_range_times_rejected(field: str, value: float) -> None:
    conf = WhisperstreamConfig(**{field: value})
    with pytest.raises(ValueError):
        conf.validate()


@pytest.mark.parametrize(
    "field,value", [("always_on_pause_s", 0.5), ("always_on_pause_s", 5.0),
                    ("always_on_chunk_s", 5.0), ("always_on_chunk_s", 30.0)],
)
def test_range_bounds_accepted(field: str, value: float) -> None:
    WhisperstreamConfig(**{field: value}).validate()


@pytest.mark.parametrize(
    "other",
    [
        {"push_to_talk_shortcut": "ctrl+alt+h"},
        {"toggle_shortcut": "ctrl+alt+h"},
        {"paste_last_shortcut": "ctrl+alt+h"},
        {"paste_last_original_shortcut": "ctrl+alt+h"},
        {"claude_view_shortcut": "ctrl+alt+h"},
        {"profile_hotkeys": {"profile-1": "CTRL+ALT+H"}},
    ],
)
def test_always_on_shortcut_clears_on_conflict(other: dict) -> None:
    conf = WhisperstreamConfig(always_on_shortcut="ctrl+alt+h", **other)
    conf.validate()
    assert conf.always_on_shortcut == ""


@pytest.mark.parametrize("reserved", ["esc", "escape", "enter"])
def test_always_on_shortcut_rejects_reserved_keys(reserved: str) -> None:
    conf = WhisperstreamConfig(always_on_shortcut=reserved)
    conf.validate()
    assert conf.always_on_shortcut == ""


@pytest.mark.parametrize("slot", ["meeting_shortcut", "agents_toggle_shortcut"])
def test_later_slots_yield_to_always_on(slot: str) -> None:
    conf = WhisperstreamConfig(always_on_shortcut="ctrl+alt+h", **{slot: "ctrl+alt+h"})
    conf.validate()
    assert conf.always_on_shortcut == "ctrl+alt+h"
    assert getattr(conf, slot) == ""


def test_view_shortcut_yields_to_always_on() -> None:
    conf = WhisperstreamConfig(
        always_on_shortcut="ctrl+alt+h", claude_view_shortcut="ctrl+alt+h"
    )
    conf.validate()
    # The view slot is validated before always-on and keeps its key, so
    # always-on is the one that clears (mirrors the meeting slot's order).
    assert conf.claude_view_shortcut == "ctrl+alt+h"
    assert conf.always_on_shortcut == ""


def test_free_binding_kept() -> None:
    conf = WhisperstreamConfig(always_on_shortcut="ctrl+alt+h")
    conf.validate()
    assert conf.always_on_shortcut == "ctrl+alt+h"
