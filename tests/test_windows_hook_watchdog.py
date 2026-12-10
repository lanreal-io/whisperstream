"""Windows low-level hook watchdog tests with injected tick and input sources.

No native hook is installed: listeners are synthetic, and the tick, last-input
and foreground sources are fakes, so live input on this machine is never read.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

if sys.platform != "win32":
    pytest.skip("Windows hook watchdog", allow_module_level=True)

from pynput.keyboard import Key, KeyCode

from whisperstream import keyboard_shortcuts
from whisperstream.keyboard_shortcuts import (
    WindowsShortcutAdapter,
    _canon_to_vk,
    _tick_delta,
)

_WM_KEYDOWN = 0x0100
_WM_MOUSEMOVE = 0x0200


@dataclass
class _Listener:
    kwargs: dict[str, object]
    started: bool = False
    stopped: bool = False
    dead: bool = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def join(self, timeout: float | None = None) -> None:
        return None

    def is_alive(self) -> bool:
        return self.started and not self.stopped and not self.dead

    def suppress_event(self) -> None:
        return None


@dataclass
class _Factory:
    created: list[_Listener] = field(default_factory=list)

    def __call__(self, **kwargs: object) -> _Listener:
        listener = _Listener(kwargs)
        self.created.append(listener)
        return listener


class _Controller:
    def press(self, _key: object) -> None:
        return None

    def release(self, _key: object) -> None:
        return None


class _Sources:
    def __init__(self) -> None:
        self.now = 1_000_000
        self.last_input: int | None = None
        self.unseen = False

    def tick_ms(self) -> int:
        return self.now & 0xFFFFFFFF

    def last_input_ms(self) -> int | None:
        return None if self.last_input is None else self.last_input & 0xFFFFFFFF

    def foreground_unseen(self) -> bool:
        return self.unseen


def _adapter(
    sources: _Sources | None = None,
) -> tuple[WindowsShortcutAdapter, _Factory, _Factory, _Sources, MagicMock]:
    sources = sources or _Sources()
    keyboard, mouse = _Factory(), _Factory()
    adapter = WindowsShortcutAdapter(
        logger=logging.getLogger("test.hook-watchdog"),
        keyboard_listener_factory=keyboard,
        mouse_listener_factory=mouse,
        controller_factory=_Controller,
        hook_sources=sources,
    )
    logger = MagicMock()
    adapter._logger = logger
    adapter._physical_key_down = lambda _vk: False
    return adapter, keyboard, mouse, sources, logger


def _flush(adapter: WindowsShortcutAdapter) -> None:
    done = threading.Event()
    adapter._queue.put(done.set)
    assert done.wait(2.0)


def _logged(adapter: WindowsShortcutAdapter, logger: MagicMock) -> list[str]:
    _flush(adapter)
    return [call.args[1] % call.args[2:] for call in logger.log.call_args_list]


def _mouse_event(adapter: WindowsShortcutAdapter, at: int) -> None:
    adapter._win32_mouse_event_filter(_WM_MOUSEMOVE, SimpleNamespace(time=at & 0xFFFFFFFF))


def _missed_key(sources: _Sources, mouse_at: int) -> None:
    """Mouse seen at T, a key the hook never saw at T+300, checked at T+1000."""
    sources.last_input = mouse_at + 300
    sources.now = mouse_at + 1000


def _toggle(adapter: WindowsShortcutAdapter) -> tuple[MagicMock, MagicMock]:
    on_start, on_stop = MagicMock(), MagicMock()
    adapter.register_toggle("right ctrl", on_start, on_stop)
    return on_start, on_stop


def test_dead_listener_is_restarted() -> None:
    adapter, keyboard, mouse, _sources, logger = _adapter()
    try:
        _toggle(adapter)
        keyboard.created[0].dead = True

        adapter._watchdog_tick()

        assert len(keyboard.created) == len(mouse.created) == 2
        assert keyboard.created[0].stopped and adapter._listener is keyboard.created[1]
        assert "hotkey listener restarted reason=listener_dead" in _logged(adapter, logger)
    finally:
        adapter.close()


def test_input_the_hook_never_saw_restarts_it() -> None:
    adapter, keyboard, _mouse, sources, logger = _adapter()
    try:
        _toggle(adapter)
        t = sources.now + 100
        _mouse_event(adapter, t)
        _missed_key(sources, t)

        adapter._watchdog_tick()

        assert len(keyboard.created) == 2
        assert "hotkey listener restarted reason=missed_input" in _logged(adapter, logger)
    finally:
        adapter.close()


@pytest.mark.parametrize(
    ("unrecorded_ms", "age_ms"),
    [
        pytest.param(40, 1000, id="within-skew-tolerance"),
        pytest.param(0, 1000, id="hook-current"),
        pytest.param(300, 300, id="input-too-recent"),
    ],
)
def test_no_restart_while_the_hook_keeps_up(unrecorded_ms: int, age_ms: int) -> None:
    adapter, keyboard, _mouse, sources, _logger = _adapter()
    try:
        _toggle(adapter)
        t = sources.now + 100
        _mouse_event(adapter, t)
        sources.last_input = t + unrecorded_ms
        sources.now = sources.last_input + age_ms

        adapter._watchdog_tick()

        assert len(keyboard.created) == 1
    finally:
        adapter.close()


def test_elevated_or_absent_foreground_rebaselines_without_restart() -> None:
    adapter, keyboard, _mouse, sources, _logger = _adapter()
    try:
        _toggle(adapter)
        t = sources.now + 100
        _mouse_event(adapter, t)
        _missed_key(sources, t)
        sources.unseen = True

        adapter._watchdog_tick()

        assert len(keyboard.created) == 1
        assert adapter._last_hook_event_time == sources.last_input
        sources.unseen = False
        adapter._watchdog_tick()
        assert len(keyboard.created) == 1
    finally:
        adapter.close()


def test_missed_input_restart_waits_for_a_hook_event_before_repeating() -> None:
    adapter, keyboard, _mouse, sources, _logger = _adapter()
    try:
        _toggle(adapter)
        t = sources.now + 100
        _mouse_event(adapter, t)
        _missed_key(sources, t)
        adapter._watchdog_tick()
        assert len(keyboard.created) == 2

        # Still blind after the restart, well past the rate limit.
        sources.last_input = sources.now + 40_000
        sources.now = sources.last_input + 1000
        adapter._watchdog_tick()
        assert len(keyboard.created) == 2

        # The new hook delivers an event, then misses one again.
        t = sources.now + 100
        adapter._win32_event_filter(
            _WM_KEYDOWN, SimpleNamespace(vkCode=0x41, flags=0, time=t)
        )
        _missed_key(sources, t)
        adapter._watchdog_tick()
        assert len(keyboard.created) == 3
    finally:
        adapter.close()


@pytest.mark.parametrize("state", ["unhooked", "capture-pending", "closed"])
def test_no_restart_when_shortcuts_are_not_listening(state: str) -> None:
    adapter, keyboard, _mouse, sources, _logger = _adapter()
    try:
        _toggle(adapter)
        if state == "unhooked":
            adapter.unhook_all()
        elif state == "capture-pending":
            adapter._mode = "capture-pending"
        else:
            adapter.close()
        created = len(keyboard.created)
        keyboard.created[-1].dead = True
        t = sources.now + 100
        _mouse_event(adapter, t)
        _missed_key(sources, t)

        adapter._watchdog_tick()

        assert len(keyboard.created) == created
    finally:
        adapter.close()


def test_input_from_before_start_is_not_a_miss() -> None:
    sources = _Sources()
    sources.last_input = sources.now - 2000
    adapter, keyboard, _mouse, sources, _logger = _adapter(sources)
    try:
        _toggle(adapter)
        sources.now += 1000

        adapter._watchdog_tick()

        assert len(keyboard.created) == 1
    finally:
        adapter.close()


def test_restarts_are_rate_limited() -> None:
    adapter, keyboard, _mouse, sources, _logger = _adapter()
    try:
        _toggle(adapter)
        keyboard.created[0].dead = True
        adapter._watchdog_tick()
        keyboard.created[1].dead = True
        sources.now += 10_000
        adapter._watchdog_tick()
        assert len(keyboard.created) == 2

        sources.now += 25_000
        adapter._watchdog_tick()
        assert len(keyboard.created) == 3
    finally:
        adapter.close()


def test_a_failed_restart_is_retried_after_the_rate_limit() -> None:
    adapter, keyboard, _mouse, sources, logger = _adapter()
    try:
        _toggle(adapter)
        original = adapter._keyboard_listener_factory

        def failing(**kwargs: object) -> _Listener:
            raise OSError("synthetic hook install failure")

        adapter._keyboard_listener_factory = failing
        keyboard.created[0].dead = True
        adapter._watchdog_tick()
        assert adapter._listener is None
        assert any(
            line.startswith("hotkey listener restart failed")
            for line in _logged(adapter, logger)
        )

        adapter._keyboard_listener_factory = original
        sources.now += 5_000
        adapter._watchdog_tick()
        assert adapter._listener is None

        sources.now += 30_000
        adapter._watchdog_tick()
        assert adapter._listener is keyboard.created[-1]
        assert len(keyboard.created) == 2
    finally:
        adapter.close()


def _held_ptt(adapter: WindowsShortcutAdapter) -> tuple[MagicMock, MagicMock]:
    on_press, on_release = MagicMock(), MagicMock()
    adapter.register_push_to_talk("ctrl+k", on_press, on_release)
    adapter._on_press(Key.ctrl_l)
    adapter._on_press(KeyCode.from_char("k"))
    _flush(adapter)
    on_press.assert_called_once_with()
    return on_press, on_release


def test_held_push_to_talk_survives_a_restart() -> None:
    adapter, keyboard, _mouse, _sources, _logger = _adapter()
    held = {_canon_to_vk(Key.ctrl_l), _canon_to_vk(ord("k"))}
    try:
        on_press, on_release = _held_ptt(adapter)
        adapter._physical_key_down = lambda vk: vk in held
        keyboard.created[0].dead = True

        adapter._watchdog_tick()
        _flush(adapter)

        assert len(keyboard.created) == 2
        on_release.assert_not_called()
        assert {Key.ctrl_l, ord("k")} <= adapter._pressed

        held.discard(_canon_to_vk(ord("k")))
        adapter._on_release(KeyCode.from_char("k"))
        _flush(adapter)
        on_release.assert_called_once_with()
        on_press.assert_called_once_with()
    finally:
        adapter.close()


def test_push_to_talk_key_released_during_the_outage_ends_the_hold() -> None:
    adapter, keyboard, _mouse, _sources, _logger = _adapter()
    try:
        _on_press, on_release = _held_ptt(adapter)
        keyboard.created[0].dead = True  # both keys came up while it was gone

        adapter._watchdog_tick()
        _flush(adapter)

        on_release.assert_called_once_with()
        assert adapter._pressed == set()
    finally:
        adapter.close()


def test_slow_hook_events_are_logged_with_a_cooldown() -> None:
    adapter, _keyboard, _mouse, sources, logger = _adapter()
    try:
        _toggle(adapter)
        for _ in range(3):
            adapter._win32_event_filter(
                _WM_KEYDOWN, SimpleNamespace(vkCode=0x41, flags=0, time=sources.now - 450)
            )
        assert _logged(adapter, logger).count("hotkey hook slow lag_ms=450") == 1
    finally:
        adapter.close()


def test_close_stops_the_watchdog_thread_promptly() -> None:
    adapter, _keyboard, _mouse, _sources, _logger = _adapter()
    adapter._watchdog_thread_enabled = True
    _toggle(adapter)
    thread = adapter._watchdog_thread
    assert thread is not None and thread.is_alive()

    started = time.monotonic()
    adapter.close()

    assert time.monotonic() - started < 1.0
    assert not thread.is_alive()


def test_tick_arithmetic_survives_wrap_around() -> None:
    assert _tick_delta(0x0000_0100, 0xFFFF_FF00) == 0x200
    assert _tick_delta(0xFFFF_FF00, 0x0000_0100) == -0x200

    adapter, keyboard, _mouse, sources, _logger = _adapter()
    try:
        _toggle(adapter)
        _mouse_event(adapter, 0xFFFF_FF00)
        sources.last_input = 0x0000_0100
        sources.now = 0x0000_0400

        adapter._watchdog_tick()

        assert len(keyboard.created) == 2
    finally:
        adapter.close()


def test_real_sources_never_start_a_thread_for_fake_listeners(mock_shortcut_listeners) -> None:
    # Another test may have replaced the module; use the one the fixture patched.
    from whisperstream import keyboard_shortcuts as patched

    adapter = patched.WindowsShortcutAdapter(logger=logging.getLogger("test.hook-watchdog"))
    try:
        adapter.register_toggle("right ctrl", MagicMock(), MagicMock())
        assert adapter._watchdog_thread is None
    finally:
        adapter.close()


def test_real_win32_sources_answer() -> None:
    sources = keyboard_shortcuts._Win32HookSources()
    assert 0 <= sources.tick_ms() <= 0xFFFFFFFF
    last = sources.last_input_ms()
    assert last is None or 0 <= last <= 0xFFFFFFFF
    assert isinstance(sources.foreground_unseen(), bool)
