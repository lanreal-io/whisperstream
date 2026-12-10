"""Windows synthetic-input exclusion by ``dwExtraInfo`` marker.

Every keystroke the shortcut adapter synthesizes carries
``_SYNTHETIC_EVENT_MARKER``. The low-level filter drops marked events before
shortcut matching (apps still receive them), while physical input, including
presses and releases made during a delivery, stays visible. This replaced the
old ``suppress_self_events`` depth/grace window that hid all input.

No real hook is installed: ``_deliver`` models the pynput hook by running the
adapter's own filter and, when it lets the event through, the callback pynput
would call.
"""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

if sys.platform != "win32":
    pytest.skip("Windows synthetic marker tests", allow_module_level=True)

import pynput._util.win32 as pynput_win32
from pynput.keyboard import Key, KeyCode

from whisperstream import keyboard_shortcuts
from whisperstream.keyboard_shortcuts import (
    KeyboardShortcutManager,
    _MarkedController,
    _SYNTHETIC_EVENT_MARKER,
)

pytestmark = pytest.mark.usefixtures("mock_shortcut_listeners")

_WM_KEYDOWN = 0x0100
_WM_KEYUP = 0x0101
_LLKHF_INJECTED = 0x10


def _make_manager() -> KeyboardShortcutManager:
    manager = KeyboardShortcutManager(logger=logging.getLogger("test.marker"))
    manager._start_listener = MagicMock()
    return manager


def _vk(key) -> int:
    if isinstance(key, KeyCode):
        return int(key.vk) if key.vk else ord(key.char.upper())
    return int(key.value.vk)


def _deliver(m, key, *, down: bool, marked: bool = False, injected: bool = False) -> bool:
    """Run one hook event through the filter; return whether callbacks saw it."""

    data = SimpleNamespace(
        vkCode=_vk(key),
        scanCode=0,
        flags=_LLKHF_INJECTED if (marked or injected) else 0,
        time=0,
        dwExtraInfo=_SYNTHETIC_EVENT_MARKER if marked else None,
    )
    if m._win32_event_filter(_WM_KEYDOWN if down else _WM_KEYUP, data) is False:
        return False
    (m._on_press if down else m._on_release)(key)
    return True


def _flush_queue(m) -> None:
    done = threading.Event()
    m._queue.put(done.set)
    assert done.wait(timeout=2.0)


class _HookingController:
    """Controller double that echoes each synthetic key back through the hook."""

    def __init__(self, manager, before_first_press=None) -> None:
        self._m = manager
        self._before_first_press = before_first_press
        self.sent: list[tuple[object, bool]] = []

    def press(self, key) -> None:
        if self._before_first_press is not None:
            hook, self._before_first_press = self._before_first_press, None
            hook()
        self.sent.append((key, True))
        _deliver(self._m, key, down=True, marked=True)

    def release(self, key) -> None:
        self.sent.append((key, False))
        _deliver(self._m, key, down=False, marked=True)


# ---------------------------------------------------------------------------
# Filter semantics
# ---------------------------------------------------------------------------


def test_marked_events_never_reach_shortcut_callbacks():
    m = _make_manager()
    assert _deliver(m, Key.shift, down=True, marked=True) is False
    assert _deliver(m, Key.insert, down=True, marked=True) is False
    assert m._pressed == set()


def test_unmarked_injected_events_still_reach_callbacks():
    """Other software's injected input keeps today's behavior."""
    m = _make_manager()
    assert _deliver(m, Key.shift, down=True, injected=True) is True
    assert Key.shift in m._pressed


def test_marked_release_does_not_drop_a_physically_held_key():
    m = _make_manager()
    _deliver(m, Key.shift, down=True)
    _deliver(m, Key.shift, down=False, marked=True)
    assert Key.shift in m._pressed


def test_marked_release_of_suppressed_recording_key_keeps_the_latch():
    """A marked release of a held standalone PTT key is ours, not the user's."""
    m = _make_manager()
    on_press, on_release = MagicMock(), MagicMock()
    m.register_push_to_talk("right ctrl", on_press, on_release)
    _deliver(m, Key.ctrl_r, down=True)
    _deliver(m, Key.ctrl_r, down=False, marked=True)
    _flush_queue(m)
    assert on_press.call_count == 1
    assert on_release.call_count == 0
    assert m._recording_suppressed_keys


def test_suppress_self_events_is_a_no_op():
    m = _make_manager()
    with m.suppress_self_events():
        _deliver(m, Key.shift, down=True)
    assert Key.shift in m._pressed


# ---------------------------------------------------------------------------
# Deliveries
# ---------------------------------------------------------------------------


def test_shift_insert_paste_does_not_fire_shift_push_to_talk():
    """The original phantom-recording case for PTT bound to Shift."""
    m = _make_manager()
    on_press, on_release = MagicMock(), MagicMock()
    m.register_push_to_talk("shift", on_press, on_release)
    m._controller = _HookingController(m)

    m.send("shift+insert")
    _flush_queue(m)

    assert len(m._controller.sent) == 4
    assert on_press.call_count == 0
    assert m._pressed == set()


def test_physical_release_during_a_paste_reaches_the_mirror():
    m = _make_manager()
    _deliver(m, Key.ctrl_r, down=True)
    m._controller = _HookingController(
        m, before_first_press=lambda: _deliver(m, Key.ctrl_r, down=False),
    )

    m.send("shift+insert")

    assert m._pressed == set()


def test_paste_last_releases_during_delivery_leave_no_phantom_keys():
    """A paste-last chord released during its own delivery cannot re-fire."""
    m = _make_manager()
    cb = MagicMock()
    m.register_extra_hotkey("ctrl+alt+v", cb, key="paste_last")
    v = KeyCode.from_vk(0x56)

    for key in (Key.ctrl_l, Key.alt_l, v):
        _deliver(m, key, down=True)
    _flush_queue(m)
    assert cb.call_count == 1

    def user_lets_go():
        for key in (v, Key.alt_l, Key.ctrl_l):
            _deliver(m, key, down=False)

    m._controller = _HookingController(m, before_first_press=user_lets_go)
    m.send("shift+insert")
    assert m._pressed == set()

    _deliver(m, Key.ctrl_l, down=True)
    _deliver(m, Key.ctrl_l, down=False)
    _deliver(m, Key.ctrl_l, down=True)
    _flush_queue(m)
    assert cb.call_count == 1


# ---------------------------------------------------------------------------
# The marker is actually stamped on SendInput
# ---------------------------------------------------------------------------


@pytest.fixture
def sent_inputs(monkeypatch):
    captured: list[int] = []

    def fake_send_input(count, inputs, size):
        target = getattr(inputs, "_obj", inputs)
        items = [target] if count == 1 and not isinstance(target, ctypes.Array) else list(target)
        for item in items:
            captured.append(int(item.value.ki.dwExtraInfo or 0))
        return count

    monkeypatch.setattr(pynput_win32, "SendInput", fake_send_input)
    return captured


def test_marked_controller_stamps_virtual_key_events(sent_inputs):
    controller = _MarkedController()
    controller.press(Key.shift)
    controller.release(Key.shift)
    controller.type("a")
    assert sent_inputs
    assert set(sent_inputs) == {_SYNTHETIC_EVENT_MARKER}


def test_marked_controller_stamps_surrogate_pairs(sent_inputs):
    controller = _MarkedController()
    controller.type("\U0001F600")
    assert len(sent_inputs) >= 4
    assert set(sent_inputs) == {_SYNTHETIC_EVENT_MARKER}


def test_unicode_injection_stamps_the_marker(sent_inputs):
    keyboard_shortcuts._inject_unicode_char("é")
    assert sent_inputs == [_SYNTHETIC_EVENT_MARKER, _SYNTHETIC_EVENT_MARKER]


def test_adapter_uses_the_marked_controller_by_default():
    m = KeyboardShortcutManager(logger=logging.getLogger("test.marker"))
    try:
        assert type(m._controller).__name__ == "_MarkedController"
    finally:
        m.close()


def test_push_to_talk_release_during_a_paste_ends_the_recording():
    """A physical PTT release made while delivery pastes reaches the shortcut."""
    from whisperstream.delivery_contract import DeliveryRoute, DeliveryStyle, DeliveryRequest
    from whisperstream.windows_delivery_adapter import WindowsDeliveryAdapter

    class _Clipboard:
        value = "owner-clipboard"

        def paste(self):
            return self.value

        def copy(self, value):
            self.value = value

    m = _make_manager()
    m._physical_key_down = lambda vk: False
    on_press, on_release = MagicMock(), MagicMock()
    m.register_push_to_talk("right ctrl", on_press, on_release)
    _deliver(m, Key.ctrl_r, down=True)
    m._controller = _HookingController(
        m, before_first_press=lambda: _deliver(m, Key.ctrl_r, down=False),
    )
    adapter = WindowsDeliveryAdapter(
        keyboard_manager=m,
        logger=logging.getLogger("test.marker"),
        clipboard=_Clipboard(),
        timer_factory=lambda delay, cb: MagicMock(),
        sleep=lambda _s: None,
        clipboard_behavior=True,
        clipboard_clear_delay=0.4,
        keystroke_delay_ms=0,
    )
    try:
        target = adapter.resolve_target("ptt-release", 1, DeliveryRoute.FOCUSED).target
        adapter.deliver(DeliveryRequest(
            request_id="ptt-release",
            generation=1,
            target=target,
            style=DeliveryStyle.CLIPBOARD,
            processed_text="synthetic-payload",
            submit=False,
        ))
    finally:
        adapter.close()
    _flush_queue(m)

    assert on_press.call_count == 1
    assert on_release.call_count == 1
    assert m._pressed == set()
    assert (Key.ctrl_r, True) not in m._controller.sent
