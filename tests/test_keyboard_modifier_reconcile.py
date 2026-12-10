"""Regression tests for the keyboard modifier-mirror desync bugs.

- **Bug A (keystroke contamination):** the ``_pressed`` mirror can miss a
  physically-held Ctrl/Alt (a press the hook never saw), so the injector's
  modifier-release guard would release nothing and keystroke-mode typing would
  run with the modifier held. ``snapshot_held_modifiers`` is authoritative on
  the real OS key state (``GetAsyncKeyState``), unioned with the mirror.

- **Bug B (phantom paste_last):** releases made during an injection used to be
  swallowed by a suppression window, leaving phantom keys that re-fired
  paste_last. Synthetic input is now excluded by marker instead
  (``test_windows_synthetic_marker.py``), so those releases reach the mirror.

These tests monkeypatch ``_physical_key_down`` so the OS oracle is deterministic.
"""

from __future__ import annotations

import logging
import sys
from unittest.mock import MagicMock

import pytest

if sys.platform != "win32":
    pytest.skip(
        "Windows GetAsyncKeyState modifier reconciliation tests",
        allow_module_level=True,
    )

from pynput.keyboard import Key, KeyCode

from whisperstream.keyboard_shortcuts import (
    KeyboardShortcutManager,
    _canon_to_vk,
)

pytestmark = pytest.mark.usefixtures("mock_shortcut_listeners")

_requires_windows = pytest.mark.skipif(
    sys.platform != "win32",
    reason="GetAsyncKeyState reconciliation is Windows-only",
)


def _make_manager() -> KeyboardShortcutManager:
    manager = KeyboardShortcutManager(logger=logging.getLogger("test.reconcile"))
    manager._start_listener = MagicMock()
    return manager


def _press(m: KeyboardShortcutManager, *keys) -> None:
    for k in keys:
        m._on_press(k)


def _release(m: KeyboardShortcutManager, *keys) -> None:
    for k in keys:
        m._on_release(k)


def _flush_queue(m: KeyboardShortcutManager) -> None:
    """Drain the dispatch queue synchronously (callbacks run on a daemon thread)."""
    done = __import__("threading").Event()
    m._queue.put(done.set)
    done.wait(timeout=2.0)


def _vk(key: Key) -> int:
    return int(key.value.vk)


# ---------------------------------------------------------------------------
# _canon_to_vk mapping
# ---------------------------------------------------------------------------

class TestCanonToVk:
    def test_key_enum_uses_value_vk(self):
        assert _canon_to_vk(Key.ctrl_l) == _vk(Key.ctrl_l)

    def test_letter_lowercase_ordinal_maps_to_uppercase_vk(self):
        # 'v' is stored as ord('v')=118; the Windows VK for V is 0x56 == 86.
        assert _canon_to_vk(ord("v")) == 0x56

    def test_digit_ordinal_maps_to_digit_vk(self):
        # '5' is stored as ord('5')=53, which equals VK_5.
        assert _canon_to_vk(ord("5")) == 0x35

    @pytest.mark.parametrize(
        ("physical_name", "vk"),
        [("/", 0xBF), ("\\", 0xDC), ("`", 0xC0)],
    )
    def test_oem_punctuation_ordinal_maps_to_stable_vk(self, physical_name, vk):
        assert _canon_to_vk(ord(physical_name)) == vk

    def test_unmappable_entry_returns_none(self):
        assert _canon_to_vk(ord("§")) is None


# ---------------------------------------------------------------------------
# Bug A: snapshot_held_modifiers is authoritative on the OS state
# ---------------------------------------------------------------------------

class TestSnapshotUsesOsState:
    def test_snapshot_includes_physically_held_modifier_missing_from_mirror(self):
        """The held-Ctrl press was swallowed during a suppression window, so the
        mirror is empty -- but snapshot must still report Ctrl as held so the
        injector releases it before keystroke typing."""
        m = _make_manager()
        assert m._pressed == set()
        down = {_vk(Key.ctrl_l)}
        m._physical_key_down = lambda vk: vk in down

        held = m.snapshot_held_modifiers()

        assert Key.ctrl_l in held

    def test_snapshot_unions_mirror_and_physical(self):
        """A stale-mirror modifier (physically up) AND a physically-down modifier
        missing from the mirror both appear -- the union never subtracts the
        mirror, preserving the stale-mirror re-press gate."""
        m = _make_manager()
        m._pressed.add(Key.shift_r)  # mirror says shift_r (e.g. physically up)
        down = {_vk(Key.ctrl_l)}     # OS says ctrl_l is down
        m._physical_key_down = lambda vk: vk in down

        held = set(m.snapshot_held_modifiers())

        assert Key.shift_r in held
        assert Key.ctrl_l in held

    def test_snapshot_empty_when_nothing_held(self):
        m = _make_manager()
        m._physical_key_down = lambda vk: False
        assert m.snapshot_held_modifiers() == []


# ---------------------------------------------------------------------------
# Bug B: no spurious paste_last on a bare Ctrl after a paste_last
# ---------------------------------------------------------------------------

class TestNoSpuriousPasteLast:
    def test_bare_ctrl_does_not_refire_paste_last(self):
        m = _make_manager()
        cb = MagicMock()
        m.register_extra_hotkey("ctrl+alt+v", cb, key="paste_last")
        m._physical_key_down = lambda vk: False

        _press(m, Key.ctrl_l, Key.alt_l, KeyCode.from_char("v"))
        _flush_queue(m)
        assert cb.call_count == 1

        # Releases made while paste_last delivers are ordinary physical events.
        with m.suppress_self_events():
            _release(m, KeyCode.from_char("v"), Key.alt_l, Key.ctrl_l)
        assert m._pressed == set()

        _press(m, Key.ctrl_l)
        _flush_queue(m)
        _release(m, Key.ctrl_l)
        _press(m, Key.ctrl_l)
        _flush_queue(m)

        assert cb.call_count == 1
