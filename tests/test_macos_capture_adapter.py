"""macOS device/capture conformance without unattended microphone access."""

from __future__ import annotations

import math
import platform
import subprocess
import sys
import threading
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

import whisperstream.capture as capture_selector
import whisperstream.macos_capture as capture_module
from whisperstream.capture_contract import (
    CAPTURE_CHANNELS,
    CAPTURE_DTYPE,
    CAPTURE_SAMPLE_RATE,
    CaptureAdapter,
    CaptureCompletionStatus,
    CaptureFailure,
    CaptureRequest,
    CaptureSelection,
    CaptureSelectionResolution,
    CaptureSession,
    CaptureTerminalEvent,
)
from whisperstream.macos_capture import MacosCaptureAdapter
from whisperstream.macos_tts_playback import MacOSSpeechPlaybackAdapter
from whisperstream.meetings.mac_sources import MacMicSource
from whisperstream.permission_contract import PermissionState




class FakeBridge:
    def __init__(self, devices) -> None:
        self.devices = tuple(devices)

    def enumerate_devices(self):
        return self.devices

    def stream_input_uid(self, stream) -> str:
        return stream.uid


class FakeStream:
    def __init__(
        self,
        kwargs: dict,
        *,
        uid: str,
        fail_start: bool = False,
        fail_stop: bool = False,
    ) -> None:
        self.kwargs = kwargs
        self.uid = uid
        self.samplerate = float(kwargs["samplerate"])
        self.fail_start = fail_start
        self.fail_stop = fail_stop
        self.started = False
        self.stopped = False
        self.closed = False

    @property
    def callback(self):
        return self.kwargs["callback"]

    @property
    def finished_callback(self):
        return self.kwargs["finished_callback"]

    def start(self) -> None:
        if self.fail_start:
            raise OSError("synthetic open failure")
        self.started = True

    def stop(self, *, ignore_errors=False) -> None:
        self.stopped = True
        if self.fail_stop:
            raise OSError("synthetic stop failure")
        self.finished_callback()

    def close(self, *, ignore_errors=False) -> None:
        self.closed = True


@pytest.fixture
def capture_stack(monkeypatch):
    built_in = capture_module._CoreAudioDevice(
        object_id=101,
        uid="reviewed-coreaudio-uid-built-in",
        name="Built-in Test Input",
        nominal_sample_rate=48_000.0,
        available_sample_rate_ranges=((16_000.0, 16_000.0), (48_000.0, 48_000.0)),
        is_default=True,
    )
    virtual = capture_module._CoreAudioDevice(
        object_id=202,
        uid="reviewed-coreaudio-uid-virtual",
        name="Reviewed Virtual Input",
        nominal_sample_rate=48_000.0,
        available_sample_rate_ranges=((44_100.0, 96_000.0),),
        is_default=False,
    )
    bridge = FakeBridge((built_in, virtual))
    state = SimpleNamespace(
        portaudio=(
            {
                "index": 7,
                "name": built_in.name,
                "max_input_channels": 1,
                "default_sample_rate": 48_000.0,
                "is_portaudio_default": True,
            },
            {
                "index": 9,
                "name": virtual.name,
                "max_input_channels": 2,
                "default_sample_rate": 48_000.0,
                "is_portaudio_default": False,
            },
        ),
        default_index=7,
        uid_by_index={
            7: built_in.uid,
            9: virtual.uid,
        },
        fail_start=set(),
        fail_stop=set(),
    )
    created: list[FakeStream] = []

    monkeypatch.setattr(capture_module, "_portaudio_inputs", lambda: state.portaudio)
    monkeypatch.setattr(
        capture_module.sd,
        "CoreAudioSettings",
        lambda **kwargs: ("coreaudio-settings", kwargs),
    )

    def input_stream(**kwargs):
        device = kwargs["device"]
        effective = state.default_index if device is None else device
        stream = FakeStream(
            kwargs,
            uid=state.uid_by_index[effective],
            fail_start=effective in state.fail_start,
            fail_stop=effective in state.fail_stop,
        )
        created.append(stream)
        return stream

    monkeypatch.setattr(capture_module.sd, "InputStream", input_stream)
    # Never reinitialize the real PortAudio from a unit test. A test that
    # simulates a stale device list replaces ``state.refresh``.
    state.refresh = lambda: True
    state.refreshes = 0
    monkeypatch.setattr(capture_module, "_portaudio_coreaudio_view", None)

    def refresh() -> bool:
        state.refreshes += 1
        return state.refresh()

    monkeypatch.setattr(capture_module, "_reload_locked", refresh)

    adapters = []

    def adapter(**kwargs):
        instance = MacosCaptureAdapter(
            _bridge=bridge,
            _permission_state=lambda: PermissionState.GRANTED,
            **kwargs,
        )
        adapters.append(instance)
        return instance

    yield SimpleNamespace(
        adapter=adapter,
        bridge=bridge,
        state=state,
        created=created,
        built_in=built_in,
        virtual=virtual,
    )
    for instance in adapters:
        instance.close()


def _start(adapter: MacosCaptureAdapter, request: CaptureRequest | None = None):
    outcome = adapter.start_capture(request or CaptureRequest("capture", 1))
    assert outcome.failure is None
    assert outcome.session is not None
    return outcome.session


def _fixture_audio() -> np.ndarray:
    """Generate deterministic samples without a recording or private corpus."""
    return np.tile(np.array([0.0, 0.125, -0.125, 0.0], dtype=np.float32), 16_000)


@pytest.mark.skipif(
    platform.system() != "Darwin" or platform.machine() != "arm64",
    reason="native CoreAudio enumeration requires Apple Silicon",
)
def test_native_coreaudio_enumeration_is_prompt_free_and_stable(monkeypatch) -> None:
    opened = MagicMock(side_effect=AssertionError("enumeration opened an input stream"))
    monkeypatch.setattr(capture_module.sd, "InputStream", opened)

    bridge = capture_module._NativeCoreAudioBridge()
    native_devices = bridge.enumerate_devices()
    first = capture_module.enumerate_input_devices()
    second = capture_module.enumerate_input_devices()

    assert native_devices
    assert any(device.name == "BlackHole 2ch" for device in native_devices)
    assert first.devices
    assert [device.logical_id for device in first.devices] == [
        device.logical_id for device in second.devices
    ]
    assert len({device.logical_id for device in first.devices}) == len(first.devices)
    assert sum(device.is_default for device in first.devices) <= 1
    assert all(device.logical_id.startswith("macos-input-") for device in first.devices)
    assert not any(
        device.logical_id == native.uid
        for device in first.devices
        for native in native_devices
    )
    opened.assert_not_called()


def test_platform_selector_and_runtime_protocol_use_macos_adapter(capture_stack) -> None:
    adapter = capture_stack.adapter()
    assert isinstance(adapter, CaptureAdapter)
    assert isinstance(adapter, MacosCaptureAdapter)
    assert capture_selector._adapter_module("Darwin") is capture_module
    assert (adapter.sample_rate, adapter.channels, adapter.dtype) == (
        CAPTURE_SAMPLE_RATE,
        CAPTURE_CHANNELS,
        CAPTURE_DTYPE,
    )
    assert "sounddevice" not in sys.modules.get(
        "whisperstream.capture_contract"
    ).__dict__


def test_main_import_keeps_macos_capture_adapter_lazy() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; import whisperstream.main; "
                "raise SystemExit('whisperstream.macos_capture' in sys.modules)"
            ),
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr


def test_uid_identity_survives_reorder_and_default_change(capture_stack) -> None:
    adapter = capture_stack.adapter()
    first = adapter.enumerate_input_devices()
    first_ids = {device.display_name: device.logical_id for device in first.devices}
    assert next(device.display_name for device in first.devices if device.is_default) == capture_stack.built_in.name

    capture_stack.bridge.devices = (
        replace(capture_stack.virtual, is_default=True),
        replace(capture_stack.built_in, is_default=False),
    )
    capture_stack.state.portaudio = tuple(
        {**record, "is_portaudio_default": record["index"] == 9}
        for record in reversed(capture_stack.state.portaudio)
    )
    capture_stack.state.default_index = 9

    second = adapter.enumerate_input_devices()
    second_ids = {device.display_name: device.logical_id for device in second.devices}
    assert second_ids == first_ids
    assert next(device.display_name for device in second.devices if device.is_default) == capture_stack.virtual.name

    session = _start(adapter, CaptureRequest("new-default", 2))
    assert session.device_id == first_ids[capture_stack.virtual.name]
    assert session.selection_resolution is CaptureSelectionResolution.SYSTEM_DEFAULT
    adapter.cancel_capture(session)


def test_remembered_selection_missing_and_open_failure_fallback(capture_stack) -> None:
    adapter = capture_stack.adapter()
    inventory = adapter.enumerate_input_devices()
    virtual_id = next(
        device.logical_id
        for device in inventory.devices
        if device.display_name == capture_stack.virtual.name
    )
    selected = _start(
        adapter,
        CaptureRequest(
            "selected",
            3,
            selection=CaptureSelection(preferred_id=virtual_id),
        ),
    )
    assert selected.device_id == virtual_id
    assert selected.selection_resolution is CaptureSelectionResolution.SELECTED
    assert capture_stack.created[-1].kwargs["device"] == 9
    adapter.cancel_capture(selected)

    missing = _start(
        adapter,
        CaptureRequest(
            "missing",
            4,
            selection=CaptureSelection(preferred_id="macos-input-missing"),
        ),
    )
    assert missing.selection_resolution is CaptureSelectionResolution.FALLBACK_MISSING
    assert capture_stack.created[-1].kwargs["device"] is None
    adapter.cancel_capture(missing)

    capture_stack.state.fail_start.add(9)
    fallback = _start(
        adapter,
        CaptureRequest(
            "open-fallback",
            5,
            selection=CaptureSelection(legacy_name=capture_stack.virtual.name),
        ),
    )
    assert fallback.selection_resolution is CaptureSelectionResolution.FALLBACK_OPEN_FAILED
    assert capture_stack.created[-2].closed
    assert capture_stack.created[-1].kwargs["device"] is None
    adapter.cancel_capture(fallback)


def _simulate_reenumerated_built_in(state) -> None:
    """The built-in mic's cached PortAudio entry (index 7) now fails to open,
    as after a USB re-enumeration gives it a new CoreAudio ID (#107). A
    PortAudio reload lists it again under a new index."""
    state.fail_start.add(7)

    def reload() -> bool:
        state.portaudio = (dict(state.portaudio[0], index=11), state.portaudio[1])
        state.uid_by_index[11] = state.uid_by_index[7]
        state.default_index = 11
        return True

    state.refresh = reload


def _reconciled_adapter(capture_stack):
    """An adapter whose first-use PortAudio reload has already happened."""
    adapter = capture_stack.adapter()
    adapter.enumerate_input_devices()
    assert capture_stack.state.refreshes == 1
    capture_stack.state.refreshes = 0
    return adapter


@pytest.mark.parametrize("legacy_name", [None, "Built-in Test Input"])
def test_stale_portaudio_device_list_is_reloaded_and_retried(
    capture_stack, legacy_name
) -> None:
    adapter = _reconciled_adapter(capture_stack)
    _simulate_reenumerated_built_in(capture_stack.state)

    session = _start(
        adapter,
        CaptureRequest("stale", 30, selection=CaptureSelection(legacy_name=legacy_name)),
    )

    assert capture_stack.state.refreshes == 1
    opened = capture_stack.created[-1]
    assert opened.started and not opened.closed
    assert all(stream.closed for stream in capture_stack.created[:-1])
    if legacy_name is None:
        assert opened.kwargs["device"] is None
        assert session.selection_resolution is CaptureSelectionResolution.SYSTEM_DEFAULT
    else:
        assert opened.kwargs["device"] == 11
        assert session.selection_resolution is CaptureSelectionResolution.SELECTED
    adapter.cancel_capture(session)
    # A later recording uses the reloaded list without another reload.
    _start(adapter, CaptureRequest("after", 31))
    assert capture_stack.state.refreshes == 1


def test_stale_device_stays_failed_when_reload_is_refused(capture_stack) -> None:
    """With another stream open, the reload is refused and the open fails as
    before rather than cutting that stream off."""
    adapter = _reconciled_adapter(capture_stack)
    _simulate_reenumerated_built_in(capture_stack.state)
    capture_stack.state.refresh = lambda: False

    outcome = adapter.start_capture(CaptureRequest("refused", 32))

    assert outcome.failure is CaptureFailure.OPEN_FAILED
    assert capture_stack.state.refreshes == 1
    assert len(capture_stack.created) == 1 and capture_stack.created[0].closed
    assert adapter.capture_available


def test_changed_default_input_reloads_portaudio_before_opening(capture_stack) -> None:
    """PortAudio keeps the default input it loaded with; a default changed in
    System Settings must not keep recording the old mic."""
    adapter = _reconciled_adapter(capture_stack)
    state = capture_stack.state
    capture_stack.bridge.devices = (
        replace(capture_stack.built_in, is_default=False),
        replace(capture_stack.virtual, is_default=True),
    )

    def reload() -> bool:
        state.portaudio = (
            dict(state.portaudio[0], is_portaudio_default=False),
            dict(state.portaudio[1], is_portaudio_default=True),
        )
        state.default_index = 9
        return True

    state.refresh = reload
    session = _start(adapter)

    assert state.refreshes == 1
    assert len(capture_stack.created) == 1  # no failed open first
    assert capture_stack.created[0].uid == capture_stack.virtual.uid
    assert session.device_id == next(
        device.logical_id
        for device in adapter.enumerate_input_devices().devices
        if device.display_name == capture_stack.virtual.name
    )
    adapter.cancel_capture(session)
    # Nothing changed since, so the next recording does not reload again.
    adapter.cancel_capture(_start(adapter, CaptureRequest("again", 41)))
    assert state.refreshes == 1


def test_new_coreaudio_device_reloads_and_refused_reload_is_retried(capture_stack) -> None:
    adapter = _reconciled_adapter(capture_stack)
    state = capture_stack.state
    usb = replace(capture_stack.virtual, object_id=303, uid="reviewed-coreaudio-uid-usb",
                  name="Reviewed USB Input")
    capture_stack.bridge.devices = (*capture_stack.bridge.devices, usb)
    state.refresh = lambda: False  # a stream is open elsewhere

    assert usb.name not in {
        device.display_name for device in adapter.enumerate_input_devices().devices
    }
    assert state.refreshes == 1

    def reload() -> bool:
        state.portaudio = (*state.portaudio, dict(state.portaudio[1], index=12, name=usb.name))
        state.uid_by_index[12] = usb.uid
        return True

    state.refresh = reload
    assert usb.name in {
        device.display_name for device in adapter.enumerate_input_devices().devices
    }
    assert state.refreshes == 2
    adapter.enumerate_input_devices()
    assert state.refreshes == 2


_REAL_RELOAD = capture_module._reload_locked


def _fake_portaudio_lifecycle(monkeypatch, calls: list[str]) -> None:
    """Record PortAudio reloads instead of running them, tracking ``_initialized``."""
    monkeypatch.setattr(capture_module, "_open_portaudio_streams", lambda: 0)
    monkeypatch.setattr(capture_module.sd, "_initialized", 1)

    def terminate() -> None:
        calls.append("terminate")
        capture_module.sd._initialized = 0

    def initialize() -> None:
        calls.append("initialize")
        capture_module.sd._initialized = 1

    monkeypatch.setattr(capture_module.sd, "_terminate", terminate)
    monkeypatch.setattr(capture_module.sd, "_initialize", initialize)


def assert_portaudio_reload_refused(monkeypatch) -> None:
    """No path may reinitialize PortAudio once capture has quarantined."""
    calls: list[str] = []
    _fake_portaudio_lifecycle(monkeypatch, calls)
    monkeypatch.setattr(capture_module, "_reload_locked", _REAL_RELOAD)
    monkeypatch.setattr(capture_module, "_portaudio_coreaudio_view", None)
    assert capture_module._portaudio_opens_in_flight == 0
    assert capture_module.refresh_portaudio_devices() is False
    devices = (SimpleNamespace(object_id=1, is_default=True),)
    monkeypatch.setattr(capture_module, "_portaudio_inputs", lambda: ())
    capture_module._portaudio_inputs_in_step(devices)
    assert calls == []


def test_concurrent_first_resolutions_reload_once_and_never_under_a_query(monkeypatch) -> None:
    calls: list[str] = []
    _fake_portaudio_lifecycle(monkeypatch, calls)
    monkeypatch.setattr(capture_module, "_portaudio_coreaudio_view", None)
    querying = 0
    overlaps: list[str] = []

    def terminate() -> None:
        if querying:
            overlaps.append("terminate during query")
        calls.append("terminate")
        threading.Event().wait(0.02)

    def query() -> tuple:
        nonlocal querying
        querying += 1
        threading.Event().wait(0.02)
        querying -= 1
        return ()

    monkeypatch.setattr(capture_module.sd, "_terminate", terminate)
    monkeypatch.setattr(capture_module, "_portaudio_inputs", query)
    devices = (SimpleNamespace(object_id=1, is_default=True),)
    barrier = threading.Barrier(2)

    def resolve() -> None:
        barrier.wait()
        capture_module._portaudio_inputs_in_step(devices)

    threads = [threading.Thread(target=resolve) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(2)
    assert calls == ["terminate", "initialize"]
    assert overlaps == []


def test_portaudio_reload_waits_for_an_open_in_flight(monkeypatch) -> None:
    calls: list[str] = []
    _fake_portaudio_lifecycle(monkeypatch, calls)
    # The stream does not count as open until Pa_OpenStream returns.
    with capture_module.portaudio_open_guard():
        assert capture_module.refresh_portaudio_devices() is False
    assert calls == []
    assert capture_module.refresh_portaudio_devices() is True
    assert calls == ["terminate", "initialize"]


def test_portaudio_left_uninitialized_is_repaired_at_next_resolution(monkeypatch) -> None:
    calls: list[str] = []
    _fake_portaudio_lifecycle(monkeypatch, calls)
    monkeypatch.setattr(capture_module, "_portaudio_coreaudio_view", None)
    monkeypatch.setattr(capture_module, "_portaudio_inputs", lambda: ())
    devices = (SimpleNamespace(object_id=1, is_default=True),)
    capture_module._portaudio_inputs_in_step(devices)
    assert calls == ["terminate", "initialize"]

    def failing_initialize() -> None:
        calls.append("initialize failed")
        raise capture_module.sd.PortAudioError("synthetic init failure")

    monkeypatch.setattr(capture_module.sd, "_initialize", failing_initialize)
    assert capture_module.refresh_portaudio_devices() is False
    assert capture_module.sd._initialized == 0

    monkeypatch.setattr(
        capture_module.sd, "_initialize",
        lambda: calls.append("initialize") or setattr(capture_module.sd, "_initialized", 1),
    )
    capture_module._portaudio_inputs_in_step(devices)  # CoreAudio unchanged
    assert calls[-1] == "initialize"
    assert capture_module.sd._initialized == 1


def test_portaudio_reload_only_runs_with_no_stream_open(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(capture_module.sd, "_terminate", lambda: calls.append("terminate"))
    monkeypatch.setattr(capture_module.sd, "_initialize", lambda: calls.append("initialize"))
    monkeypatch.setattr(capture_module.sd, "_initialized", 1)

    ffi = capture_module.sd._ffi
    baseline = capture_module._open_portaudio_streams()
    # A stream whose open failed keeps a placeholder pointer; it is not open.
    failed_open = object.__new__(capture_module.sd.InputStream)
    failed_open._ptr = ffi.new("PaStream **")
    assert capture_module._open_portaudio_streams() == baseline
    # A stream that is still open, such as a meeting microphone, blocks it.
    open_stream = object.__new__(capture_module.sd.InputStream)
    open_stream._ptr = ffi.cast("PaStream *", 1)
    try:
        assert capture_module._open_portaudio_streams() == baseline + 1
        assert capture_module.refresh_portaudio_devices() is False
        assert calls == []
    finally:
        open_stream._ptr = ffi.NULL
    del open_stream, failed_open

    monkeypatch.setattr(capture_module, "_open_portaudio_streams", lambda: 0)
    assert capture_module.refresh_portaudio_devices() is True
    assert calls == ["terminate", "initialize"]


def test_open_failure_retains_unclean_stream_and_blocks_next_start(
    monkeypatch,
    capture_stack,
) -> None:
    capture_stack.state.fail_start.add(capture_stack.state.default_index)
    close_attempts = 0

    def _persistent_close(stream: FakeStream, *, ignore_errors=False) -> None:
        nonlocal close_attempts
        close_attempts += 1
        if close_attempts < 3:
            raise OSError("synthetic persistent close failure")
        stream.closed = True

    monkeypatch.setattr(FakeStream, "close", _persistent_close)
    adapter = capture_stack.adapter()

    outcome = adapter.start_capture(CaptureRequest("unclean-open", 16))

    assert outcome.failure is CaptureFailure.CLEANUP_FAILED
    retained = adapter.active_session
    assert retained is None
    assert adapter.capture_available is False
    assert adapter.stream_open
    blocked = adapter.start_capture(CaptureRequest("blocked-open", 17))
    assert blocked.failure is CaptureFailure.NATIVE_ERROR
    with pytest.raises(capture_module.AudioCaptureError):
        adapter.start()
    assert adapter.active_session is retained
    assert len(capture_stack.created) == 1
    assert adapter.close() is False
    assert close_attempts == 1
    assert adapter.active_session is None
    assert adapter.stream_open


@pytest.mark.parametrize(
    ("state", "failure"),
    [
        (PermissionState.NOT_DETERMINED, CaptureFailure.OPEN_FAILED),
        (PermissionState.RESTRICTED, CaptureFailure.OPEN_FAILED),
        (PermissionState.DENIED, CaptureFailure.OPEN_FAILED),
        (PermissionState.UNKNOWN, CaptureFailure.NATIVE_ERROR),
        (PermissionState.UNSUPPORTED, CaptureFailure.NATIVE_ERROR),
    ],
)
def test_permission_gate_is_typed_and_never_opens(
    capture_stack, monkeypatch, state, failure
) -> None:
    opened = MagicMock()
    monkeypatch.setattr(capture_module.sd, "InputStream", opened)
    adapter = MacosCaptureAdapter(
        _bridge=capture_stack.bridge,
        _permission_state=lambda: state,
    )

    outcome = adapter.start_capture(CaptureRequest("permission", 6))

    assert outcome.failure is failure
    assert outcome.session is None
    opened.assert_not_called()
    assert not adapter.stream_open
    assert not adapter.chunk_worker_alive


def test_synthetic_samples_normalize_levels_chunks_preview_and_stop(capture_stack) -> None:
    levels: list[float] = []
    chunks: list[np.ndarray] = []
    previews = 0

    def preview() -> None:
        nonlocal previews
        previews += 1

    adapter = capture_stack.adapter(
        chunk_duration=0.5,
        chunk_overlap=0.1,
    )
    adapter.set_preview_callback(preview, max_duration=1.0)
    session = adapter.start_capture(
        CaptureRequest("reviewed-fixture", 7),
        on_level=levels.append,
        on_chunk=lambda chunk: chunks.append(chunk.copy()),
    ).session
    assert session is not None
    audio = _fixture_audio()
    capture_stack.created[-1].callback(audio.reshape(-1, 1), audio.size, None, None)
    snapshot = adapter.preview_snapshot()
    completion = adapter.stop_capture(session)

    assert completion.status is CaptureCompletionStatus.STOPPED
    assert completion.audio is not None
    assert completion.audio.dtype == np.float32
    assert completion.audio.ndim == 1
    np.testing.assert_array_equal(completion.audio, audio)
    assert levels and all(0.0 <= level <= 1.0 for level in levels)
    assert chunks and all(chunk.dtype == np.float32 for chunk in chunks)
    assert sum(chunk.size for chunk in chunks) >= audio.size
    assert previews == 1
    assert snapshot.total_samples == audio.size
    assert snapshot.audio.size == CAPTURE_SAMPLE_RATE
    assert capture_stack.created[-1].stopped and capture_stack.created[-1].closed
    assert not adapter.stream_open
    assert not adapter.chunk_worker_alive


def test_cancel_stale_generation_device_loss_and_callback_failure_close(capture_stack) -> None:
    terminal_events: list[CaptureTerminalEvent] = []
    adapter = capture_stack.adapter(terminal_callback=terminal_events.append)
    session = _start(adapter, CaptureRequest("cancel", 8))
    stream = capture_stack.created[-1]
    stream.callback(np.ones((32, 1), dtype=np.float32), 32, None, None)
    stale = CaptureSession(
        request_id="stale",
        generation=7,
        device_id="opaque-stale",
        selection_resolution=CaptureSelectionResolution.SYSTEM_DEFAULT,
    )
    assert adapter.cancel_capture(stale).failure is CaptureFailure.STALE_GENERATION
    assert adapter.stream_open and not stream.closed
    cancelled = adapter.cancel_capture(session)
    assert cancelled.status is CaptureCompletionStatus.CANCELLED
    assert cancelled.audio is None
    assert stream.closed and not adapter.stream_open

    lost_session = _start(adapter, CaptureRequest("lost", 9))
    lost_stream = capture_stack.created[-1]
    lost_stream.finished_callback()
    lost_stream.finished_callback()
    assert terminal_events == [
        CaptureTerminalEvent(
            request_id="lost",
            generation=9,
            failure=CaptureFailure.DEVICE_LOST,
            owner_epoch=adapter.owner_epoch,
        )
    ]
    lost = adapter.stop_capture(lost_session)
    assert lost.status is CaptureCompletionStatus.FAILED
    assert lost.failure is CaptureFailure.DEVICE_LOST
    assert lost_stream.closed and not adapter.stream_open

    failing = capture_stack.adapter()
    failed_session = failing.start_capture(
        CaptureRequest("callback", 10),
        on_level=lambda _level: (_ for _ in ()).throw(RuntimeError("synthetic")),
    ).session
    assert failed_session is not None
    failed_stream = capture_stack.created[-1]
    failed_stream.callback(np.ones((8, 1), dtype=np.float32), 8, None, None)
    failed = failing.stop_capture(failed_session)
    assert failed.status is CaptureCompletionStatus.STOPPED
    assert failed_stream.closed and not failing.stream_open


def test_device_loss_close_failure_is_authoritative_and_quarantined(
    monkeypatch,
    capture_stack,
) -> None:
    adapter = capture_stack.adapter()
    session = _start(adapter, CaptureRequest("loss-close-failure", 14))
    stream = capture_stack.created[-1]
    stream.finished_callback()
    attempts = 0

    def flaky_close(*, ignore_errors=False) -> None:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise OSError("synthetic close failure")
        stream.closed = True

    stream.close = flaky_close
    completion = adapter.cancel_capture(session)

    assert completion.failure is CaptureFailure.CLEANUP_FAILED
    assert adapter.active_session is session
    assert adapter.stream_open
    assert adapter.close() is False
    assert adapter.active_session is session
    created_before = len(capture_stack.created)
    blocked = adapter.start_capture(CaptureRequest("blocked-after-cleanup", 15))
    assert blocked.failure is CaptureFailure.NATIVE_ERROR
    with pytest.raises(capture_module.AudioCaptureError):
        adapter.start()
    assert len(capture_stack.created) == created_before
    assert adapter.close() is False
    assert attempts == 1
    assert adapter.active_session is session
    assert adapter.stream_open
    assert_portaudio_reload_refused(monkeypatch)


def test_device_loss_worker_timeout_is_authoritative_and_quarantined(
    monkeypatch,
    capture_stack,
) -> None:
    monkeypatch.setattr(capture_module, "CAPTURE_STOP_TIMEOUT_SECONDS", 0.01)
    started = threading.Event()
    release = threading.Event()

    def slow_chunk(_chunk: np.ndarray) -> None:
        started.set()
        assert release.wait(2.0)

    adapter = capture_stack.adapter(
        chunk_duration=4 / CAPTURE_SAMPLE_RATE,
        chunk_overlap=0.0,
    )
    session = adapter.start_capture(
        CaptureRequest("loss-worker-timeout", 15),
        on_chunk=slow_chunk,
    ).session
    assert session is not None
    stream = capture_stack.created[-1]
    stream.callback(np.ones((8, 1), dtype=np.float32), 8, None, None)
    assert started.wait(2.0)
    stream.finished_callback()

    completion = adapter.cancel_capture(session)
    assert completion.failure is CaptureFailure.TIMEOUT
    assert adapter.active_session is session
    assert adapter.chunk_worker_alive
    assert adapter.close() is False
    assert adapter.active_session is session
    blocked = adapter.start_capture(CaptureRequest("blocked-worker", 16))
    assert blocked.failure is CaptureFailure.NATIVE_ERROR
    with pytest.raises(capture_module.AudioCaptureError):
        adapter.start()
    release.set()
    adapter._context.released.wait(2)
    assert adapter.close() is False
    assert adapter.capture_available is False
    assert not adapter.chunk_worker_alive


def test_stream_closes_after_stt_failure_cleanup_failure_and_app_shutdown(
    capture_stack,
) -> None:
    callback_seen = threading.Event()

    def failing_stt(_chunk: np.ndarray) -> None:
        callback_seen.set()
        raise RuntimeError("synthetic downstream STT failure")

    adapter = capture_stack.adapter(
        chunk_duration=4 / CAPTURE_SAMPLE_RATE,
        chunk_overlap=0.0,
    )
    session = adapter.start_capture(
        CaptureRequest("stt-failure", 11),
        on_chunk=failing_stt,
    ).session
    assert session is not None
    stream = capture_stack.created[-1]
    stream.callback(np.ones((8, 1), dtype=np.float32), 8, None, None)
    completion = adapter.stop_capture(session)
    assert callback_seen.is_set()
    assert completion.status is CaptureCompletionStatus.STOPPED
    assert stream.closed and not adapter.chunk_worker_alive

    cleanup_adapter = capture_stack.adapter()
    cleanup_session = _start(cleanup_adapter, CaptureRequest("cleanup", 12))
    cleanup_stream = capture_stack.created[-1]
    cleanup_stream.fail_stop = True
    cleanup = cleanup_adapter.stop_capture(cleanup_session)
    assert cleanup.failure is CaptureFailure.CLEANUP_FAILED
    assert cleanup_stream.closed and not cleanup_adapter.stream_open

    shutdown_adapter = capture_stack.adapter()
    _start(shutdown_adapter, CaptureRequest("shutdown", 13))
    shutdown_stream = capture_stack.created[-1]
    shutdown_adapter.close()
    shutdown_adapter.close()
    assert shutdown_stream.closed and not shutdown_adapter.stream_open
    assert not shutdown_adapter.chunk_worker_alive


def test_device_names_and_reviewed_audio_are_absent_from_adapter_diagnostics(
    capture_stack, caplog
) -> None:
    caplog.set_level("DEBUG")
    capture_stack.state.fail_start.add(9)
    adapter = capture_stack.adapter(device=capture_stack.virtual.name)
    adapter.start()
    adapter.cancel()

    assert capture_stack.built_in.name not in caplog.text
    assert capture_stack.virtual.name not in caplog.text
    assert "reviewed-coreaudio-uid" not in caplog.text


class _SharedDeviceBuffer:
    """CoreAudio's IO buffer size for one device, as PortAudio sets it (T042, T043).

    Measured on Mac hardware: every open writes a size to the device, and
    CoreAudio keeps one size per device for the whole process, so a stream
    already running stops for good when another open changes it. PortAudio's
    size is the smallest multiple of the block covering suggested latency x
    rate (CoreAudio's own pick without a block); its CoreAudio format check
    opens the device with 1024 frames. Default latencies are the built-in
    mic's and speakers' measured "high" values.
    """

    UNSPECIFIED = 15
    FORMAT_CHECK = 1024
    DEFAULT_LATENCY = {"input": 0.0522, "output": 0.0245}

    def __init__(self) -> None:
        self.size: int | None = None
        self.running: list[tuple[object, object]] = []

    def write(self, size: int) -> None:
        if self.size is not None and size != self.size:
            stopped, self.running = self.running, []
            for _stream, finished in stopped:
                finished()
        self.size = size

    def opened(self, direction: str, kwargs: dict, stream):
        block = kwargs.get("blocksize") or 0
        latency = kwargs.get("latency")
        if not isinstance(latency, (int, float)):
            latency = self.DEFAULT_LATENCY[direction]
        frames = max(1, math.ceil(latency * kwargs["samplerate"]))
        self.write(math.ceil(frames / block) * block if block else self.UNSPECIFIED)
        finished = kwargs.get("finished_callback")
        if finished is not None:
            self.running.append((stream, finished))
        close = stream.close

        def tracked_close(*args, **kw):
            self.running = [entry for entry in self.running if entry[0] is not stream]
            return close(*args, **kw)

        stream.close = tracked_close
        return stream


def test_dictation_meeting_mic_and_speech_share_one_device_buffer(monkeypatch, capture_stack) -> None:
    """Opening one never stops another on the same device, in either order."""
    device = _SharedDeviceBuffer()
    fixture_open = capture_module.sd.InputStream
    monkeypatch.setattr(capture_module.sd, "InputStream", lambda **kw: device.opened("input", kw, fixture_open(**kw)))
    monkeypatch.setattr(capture_module.sd, "check_input_settings", lambda **kw: device.write(device.FORMAT_CHECK))
    uid = capture_stack.built_in.uid
    meeting_sd = SimpleNamespace(
        CoreAudioSettings=lambda **kw: kw,
        InputStream=lambda **kw: device.opened("input", kw, FakeStream(kw, uid=uid)),
    )
    speech_sd = SimpleNamespace(OutputStream=lambda **kw: device.opened("output", kw, FakeStream(kw, uid=uid)))
    speech = MacOSSpeechPlaybackAdapter(sounddevice_module=speech_sd, current_output_resolver=lambda: 7)

    def start_meeting():
        events: list = []
        source = MacMicSource(permission=lambda: PermissionState.GRANTED, resolve=lambda sel: (), sd_module=meeting_sd)
        source.start(origin_ns=0, on_audio=lambda *a: None, on_event=events.append)
        return source, events

    def play_speech():
        # A headset is one device for mic and speaker; Supertonic and Kokoro rates.
        for rate in (44_100, 24_000):
            speech.open_output_stream(rate).close_once()

    # A meeting is recording when dictation starts, then a reply is spoken.
    meeting, events = start_meeting()
    adapter = capture_stack.adapter()
    session = _start(adapter, CaptureRequest("over-meeting", 1))
    play_speech()
    assert adapter.stop_capture(session).failure is None
    assert events == []
    meeting.stop()

    # Dictation is recording when a meeting starts, then a reply is spoken.
    session = _start(adapter, CaptureRequest("under-meeting", 2))
    meeting, events = start_meeting()
    play_speech()
    assert events == []
    assert adapter.stop_capture(session).failure is None
    meeting.stop()
    speech.close()
