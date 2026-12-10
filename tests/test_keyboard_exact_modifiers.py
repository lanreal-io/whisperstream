"""Regression coverage for exact modifier matching in global shortcuts."""

from __future__ import annotations

import logging
import sys
from unittest.mock import MagicMock

import pytest
if sys.platform != "win32":
    pytest.skip("Windows exact-modifier owner tests", allow_module_level=True)

from pynput.keyboard import Key, KeyCode

from whisperstream.keyboard_shortcuts import KeyboardShortcutManager, _canon_to_vk


def _manager() -> KeyboardShortcutManager:
    manager = KeyboardShortcutManager(
        logger=logging.getLogger("test.keyboard_exact_modifiers")
    )
    manager._start_listener = MagicMock()
    manager._queue = MagicMock()
    # Keys these tests press are physically held, as on a real keyboard.
    manager._physical_key_down = lambda vk: any(
        _canon_to_vk(key) == vk for key in manager._pressed
    )
    return manager


def _run_only_queued_action(manager: KeyboardShortcutManager) -> None:
    """Exercise the Mac-parity adapter's generation-guarded dispatch wrapper."""

    manager._queue.put.assert_called_once()
    manager._queue.put.call_args.args[0]()


def test_shift_then_right_ctrl_does_not_fire_standalone_toggle() -> None:
    manager = _manager()
    on_start = MagicMock()
    manager.register_toggle("right ctrl", on_start, MagicMock())

    manager._on_press(Key.shift)
    manager._on_press(Key.ctrl_r)

    manager._queue.put.assert_not_called()
    assert manager._toggle_active is False
    assert manager._toggle_debounce is False


def test_right_ctrl_then_shift_fires_standalone_toggle_once() -> None:
    manager = _manager()
    on_start = MagicMock()
    manager.register_toggle("right ctrl", on_start, MagicMock())

    manager._on_press(Key.ctrl_r)
    manager._on_press(Key.shift)

    _run_only_queued_action(manager)
    on_start.assert_called_once_with()
    assert manager._toggle_active is True


def test_multi_key_ptt_is_blocked_by_extra_modifier() -> None:
    manager = _manager()
    on_press = MagicMock()
    manager.register_push_to_talk("ctrl+k", on_press, MagicMock())

    manager._on_press(Key.shift)
    manager._on_press(Key.ctrl_l)
    manager._on_press(KeyCode.from_char("k"))

    manager._queue.put.assert_not_called()
    assert manager._ptt_pressed is False


def test_multi_key_ptt_fires_with_exact_modifier_set() -> None:
    manager = _manager()
    on_press = MagicMock()
    manager.register_push_to_talk("ctrl+k", on_press, MagicMock())

    manager._on_press(Key.ctrl_l)
    manager._on_press(KeyCode.from_char("k"))

    _run_only_queued_action(manager)
    on_press.assert_called_once_with()
    assert manager._ptt_pressed is True


@pytest.mark.parametrize("slot", ["extra", "profile"])
def test_tap_style_slots_are_blocked_by_extra_modifier(slot: str) -> None:
    manager = _manager()
    on_press = MagicMock()
    if slot == "extra":
        manager.register_extra_hotkey("ctrl+k", on_press)
    else:
        manager.register_profile_hotkeys(
            {"chat": "ctrl+k"}, lambda profile_id: on_press(profile_id)
        )

    manager._on_press(Key.shift)
    manager._on_press(Key.ctrl_l)
    manager._on_press(KeyCode.from_char("k"))

    manager._queue.put.assert_not_called()


def test_shortcut_without_modifier_target_ignores_held_modifiers() -> None:
    manager = _manager()
    on_press = MagicMock()
    manager.register_extra_hotkey("f9", on_press)

    manager._on_press(Key.shift)
    manager._on_press(Key.f9)

    _run_only_queued_action(manager)
    on_press.assert_called_once_with()


# ---------------------------------------------------------------------------
# Stale modifier repair and content-free rejection diagnostics
# ---------------------------------------------------------------------------


class _SyncLogQueue:
    def put(self, item) -> None:
        item()


def _diagnosing_manager(physically_down: set[int] | None = None) -> KeyboardShortcutManager:
    """A manager whose OS key state is *physically_down* and whose logs run inline."""

    manager = _manager()
    if physically_down is not None:
        manager._physical_key_down = lambda vk: vk in physically_down
    manager._logger = MagicMock()
    manager._log_queue = _SyncLogQueue()
    return manager


def _logged(manager: KeyboardShortcutManager) -> list[str]:
    return [
        call.args[1] % call.args[2:]
        for call in manager._logger.log.call_args_list
    ]


def _vk(key: Key) -> int:
    return int(key.value.vk)


@pytest.mark.parametrize(
    "stale",
    [
        pytest.param((Key.cmd,), id="win-l"),
        pytest.param((Key.ctrl_l, Key.alt_l), id="ctrl-alt-del"),
    ],
)
def test_stale_secure_desktop_modifier_no_longer_blocks_right_ctrl_toggle(stale) -> None:
    manager = _diagnosing_manager(physically_down=set())
    on_start = MagicMock()
    manager.register_toggle("right ctrl", on_start, MagicMock())
    for key in stale:
        manager._on_press(key)  # its release went to the secure desktop

    manager._on_press(Key.ctrl_r)

    _run_only_queued_action(manager)
    on_start.assert_called_once_with()
    assert manager._pressed == {Key.ctrl_r}
    assert any(line.startswith("hotkey modifier state repaired dropped=") for line in _logged(manager))


def test_genuinely_held_modifier_still_blocks_and_logs_once_per_cooldown() -> None:
    manager = _diagnosing_manager(physically_down={_vk(Key.shift)})
    manager.register_toggle("right ctrl", MagicMock(), MagicMock())
    manager._on_press(Key.shift)

    for _ in range(3):
        manager._on_press(Key.ctrl_r)
        manager._on_release(Key.ctrl_r)

    manager._queue.put.assert_not_called()
    assert Key.shift in manager._pressed
    assert _logged(manager) == [
        "hotkey press rejected key=right ctrl mode=toggle reason=extra_modifiers held=shift",
    ]


def test_profile_rejection_logs_slot_name_not_profile_identity() -> None:
    manager = _diagnosing_manager(physically_down={_vk(Key.shift)})
    manager.register_profile_hotkeys({"client-alpha": "ctrl+k"}, MagicMock())
    manager._on_press(Key.shift)
    manager._on_press(Key.ctrl_l)
    manager._on_press(KeyCode.from_char("k"))

    lines = _logged(manager)
    assert any("mode=profile reason=extra_modifiers" in line for line in lines)
    assert not any("client-alpha" in line for line in lines)


def test_missed_toggle_release_recovers_on_the_next_press(monkeypatch) -> None:
    from whisperstream import keyboard_shortcuts

    clock = [100.0]
    monkeypatch.setattr(keyboard_shortcuts.time, "monotonic", lambda: clock[0])
    manager = _diagnosing_manager(physically_down=set())
    on_start, on_stop = MagicMock(), MagicMock()
    manager.register_toggle("right ctrl", on_start, on_stop)

    manager._on_press(Key.ctrl_r)  # starts; its release is never delivered
    clock[0] += 5.0
    manager._on_press(Key.ctrl_r)  # next physical press

    for call in manager._queue.put.call_args_list:
        call.args[0]()
    on_start.assert_called_once_with()
    on_stop.assert_called_once_with()
    assert "hotkey press recovered key=right ctrl mode=toggle reason=already_active" in _logged(manager)


def test_auto_repeat_neither_recovers_nor_logs(monkeypatch) -> None:
    from whisperstream import keyboard_shortcuts

    clock = [100.0]
    monkeypatch.setattr(keyboard_shortcuts.time, "monotonic", lambda: clock[0])
    manager = _diagnosing_manager(physically_down={_vk(Key.shift)})
    on_start = MagicMock()
    manager.register_toggle("right ctrl", on_start, MagicMock())
    manager._on_press(Key.shift)
    manager._on_press(Key.ctrl_r)
    manager._diagnostic_at.clear()
    manager._logger.reset_mock()

    for _ in range(20):
        clock[0] += 0.03
        manager._on_press(Key.ctrl_r)

    assert _logged(manager) == []
    manager._queue.put.assert_not_called()


def test_hidden_recording_key_is_never_dropped_as_stale() -> None:
    """A suppressed held PTT key reads as up in GetAsyncKeyState but is held."""
    manager = _diagnosing_manager(physically_down=set())
    manager.register_push_to_talk("right shift", MagicMock(), MagicMock())
    manager.register_extra_hotkey("ctrl+alt+v", MagicMock(), key="paste_last")
    manager._on_press(Key.shift_r)
    manager._recording_suppressed_keys[_vk(Key.shift_r)] = Key.shift_r

    manager._on_press(Key.ctrl_l)
    manager._on_press(Key.alt_l)
    manager._on_press(KeyCode.from_char("v"))

    assert Key.shift_r in manager._pressed


def test_slowest_auto_repeat_does_not_restart_a_held_push_to_talk(monkeypatch) -> None:
    """Windows allows a 1 s repeat delay (2 s with FilterKeys)."""
    from whisperstream import keyboard_shortcuts

    clock = [100.0]
    monkeypatch.setattr(keyboard_shortcuts.time, "monotonic", lambda: clock[0])
    manager = _diagnosing_manager(physically_down={_vk(Key.ctrl_r)})
    on_press, on_release = MagicMock(), MagicMock()
    manager.register_push_to_talk("right ctrl", on_press, on_release)

    manager._on_press(Key.ctrl_r)
    for gap in (2.0, 2.0, 2.0):
        clock[0] += gap
        manager._on_press(Key.ctrl_r)

    for call in manager._queue.put.call_args_list:
        call.args[0]()
    on_press.assert_called_once_with()
    on_release.assert_not_called()
    assert not any("already_active" in line for line in _logged(manager))
