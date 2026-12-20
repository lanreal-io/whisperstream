"""Platform-neutral tests for macOS meeting capture.

The native tap, CoreAudio and TCC are replaced by fakes: the wire format,
the ``LoopbackClient`` adapter over the helper, the shared ``LoopbackReader``
timeline, route classification, permission status and actions, the Mac
sources, capability, the source factory and the permission routes.
Hardware behaviour is verified on a Mac before release.
"""

from __future__ import annotations

import io
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from whisperstream import macos_system_audio as msa
from whisperstream.capture_contract import CaptureSelection
from whisperstream.history_security_contract import SecurityAvailability
from whisperstream.macos_audio_route import (
    DATA_SOURCE_HEADPHONES,
    DATA_SOURCE_INTERNAL_SPEAKER,
    TERMINAL_HEADPHONES,
    TERMINAL_HEADSET,
    TERMINAL_SPEAKER,
    TRANSPORT_AIRPLAY,
    TRANSPORT_BLUETOOTH,
    TRANSPORT_BLUETOOTH_LE,
    TRANSPORT_BUILT_IN,
    TRANSPORT_HDMI,
    TRANSPORT_USB,
    MacDefaultOutputWatch,
    OutputRoute,
    aec_route_value,
    classify_output_route,
    combine_routes,
    mac_output_is_headphones,
    mac_output_route,
    mac_output_running_elsewhere,
)
from whisperstream.meetings import capture_session as cs
from whisperstream.meetings import controller as controller_module
from whisperstream.meetings.capture_session import (
    ComputerAudioStatus,
    MeetingCaptureCapability,
    MeetingCaptureSession,
    SourceEventKind,
)
from whisperstream.meetings.mac_sources import MacMicSource, MacSystemAudioSource, SilentTapDetector
from whisperstream.permission_contract import PermissionActionStatus, PermissionState
from whisperstream.server.routes.meetings import register_meeting_routes
from whisperstream.windows_loopback_capture import (
    LoopbackEventKind,
    LoopbackInvalidatedError,
    LoopbackReader,
)

_NS = 1_000_000_000


# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #


class Clock:
    def __init__(self, ns: int = 10 * _NS) -> None:
        self.ns = ns

    def __call__(self) -> int:
        return self.ns

    def advance(self, seconds: float) -> None:
        self.ns += int(seconds * _NS)


class FakePipe(io.RawIOBase):
    """A blocking-style pipe: reads wait until data is fed or it is closed."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self._cond = threading.Condition()
        self._eof = False

    def feed(self, data: bytes) -> None:
        with self._cond:
            self._buf.extend(data)
            self._cond.notify_all()

    def finish(self) -> None:
        with self._cond:
            self._eof = True
            self._cond.notify_all()

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        with self._cond:
            while not self._buf and not self._eof:
                self._cond.wait(2.0)
            if not self._buf:
                return b""
            n = len(self._buf) if size < 0 else min(size, len(self._buf))
            out = bytes(self._buf[:n])
            del self._buf[:n]
            return out


class FakeProcess:
    def __init__(self, stderr: bytes = b"") -> None:
        self.stdout = FakePipe()
        self.stderr = io.BytesIO(stderr)
        self.stdin = io.BytesIO()
        self.returncode: int | None = None
        self.killed = False
        self.args: list[str] | None = None

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.stdout.finish()
        self.returncode = 0 if self.returncode is None else self.returncode
        return self.returncode

    def kill(self) -> None:
        self.killed = True


def _samples(n: int, value: float = 0.5) -> bytes:
    return np.full(n, value, dtype="<f4").tobytes()


def _client(process: FakeProcess, clock: Clock, **kwargs) -> msa.MacProcessTapClient:
    def popen(args, **_kw):
        process.args = args
        return process

    return msa.MacProcessTapClient(helper=Path("/helper"), popen=popen, clock_ns=clock, **kwargs)


# --------------------------------------------------------------------------- #
# Wire format
# --------------------------------------------------------------------------- #


def test_wire_header_and_packets_round_trip():
    stream = io.BytesIO(
        msa.encode_header(48_000.0, 123)
        + msa.encode_packet(_samples(4), 5_000)
        + msa.encode_packet(_samples(2), None)
    )
    header = msa.read_header(stream)
    assert header == msa.TapHeader(48_000.0, 1, 123)
    first = msa.read_packet(stream)
    assert first.frames == 4 and first.host_ns == 5_000 and len(first.data) == 16
    second = msa.read_packet(stream)
    assert second.frames == 2 and second.host_ns is None
    assert msa.read_packet(stream) is None


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"XXXX" + msa.encode_header(48_000.0, 0)[4:],
        msa.encode_header(48_000.0, 0, channels=2),
        msa.encode_header(1_000.0, 0),
        msa.encode_header(48_000.0, 0)[:10],
    ],
)
def test_wire_header_rejects_bad_streams(raw):
    with pytest.raises(msa.SystemAudioProtocolError):
        msa.read_header(io.BytesIO(raw))


def test_wire_packet_rejects_truncated_and_oversized():
    with pytest.raises(msa.SystemAudioProtocolError):
        msa.read_packet(io.BytesIO(msa.encode_packet(_samples(4), 1)[:-3]))
    with pytest.raises(msa.SystemAudioProtocolError):
        msa.read_packet(io.BytesIO(msa._PACKET.pack(msa.MAX_PACKET_FRAMES + 1, 0, 0)))


# --------------------------------------------------------------------------- #
# Tap client
# --------------------------------------------------------------------------- #


def test_tap_client_starts_reads_and_ends():
    clock = Clock()
    process = FakeProcess()
    process.stdout.feed(msa.encode_header(48_000.0, clock.ns))
    client = _client(process, clock)
    client.start()
    assert process.args == [str(Path("/helper")), "--system-audio-capture"]
    assert client.mix_format.sample_rate == 48_000 and client.mix_format.channels == 1
    assert client.mix_format.sample_format == "float32"

    process.stdout.feed(msa.encode_packet(_samples(480), clock.ns + 7))
    assert client.wait(1000)
    packets = list(client.read())
    assert len(packets) == 1 and packets[0].frames == 480 and packets[0].qpc_ns == clock.ns + 7

    process.stdout.finish()
    client.wait(1000)
    with pytest.raises(LoopbackInvalidatedError):
        list(client.read())
    client.close()


def test_tap_client_translates_a_different_clock_base():
    clock = Clock()
    process = FakeProcess()
    helper_now = clock.ns - 5 * _NS  # host clock five seconds behind
    process.stdout.feed(msa.encode_header(48_000.0, helper_now))
    client = _client(process, clock)
    client.start()
    process.stdout.feed(msa.encode_packet(_samples(10), helper_now + 100))
    client.wait(1000)
    assert list(client.read())[0].qpc_ns == clock.ns + 100
    client.close()


def test_tap_client_does_not_shift_the_reference_by_a_late_header_read():
    # The reader thread got the header 300 ms after the helper wrote it (a
    # stalled thread or the GIL): same clock, so nothing is translated.
    clock = Clock()
    process = FakeProcess()
    helper_now = clock.ns - 300 * 1_000_000
    process.stdout.feed(msa.encode_header(48_000.0, helper_now))
    client = _client(process, clock)
    client.start()
    process.stdout.feed(msa.encode_packet(_samples(10), helper_now + 100))
    client.wait(1000)
    assert list(client.read())[0].qpc_ns == helper_now + 100
    client.close()


def test_tap_client_reports_a_stall():
    clock = Clock()
    process = FakeProcess()
    process.stdout.feed(msa.encode_header(48_000.0, clock.ns))
    client = _client(process, clock, stall_timeout_s=2.0)
    client.start()
    assert list(client.read()) == []
    clock.advance(2.5)
    with pytest.raises(LoopbackInvalidatedError):
        list(client.read())
    client.close()


def test_tap_client_start_failure_reports_only_the_stage(caplog):
    clock = Clock()
    process = FakeProcess(stderr=b"system_audio_failed stage=create_tap status=-50\n")
    process.returncode = 2
    process.stdout.finish()
    client = _client(process, clock, start_timeout_s=1.0)
    with caplog.at_level("WARNING"), pytest.raises(msa.SystemAudioError):
        client.start()
    assert "stage=create_tap" in caplog.text


def test_tap_client_close_signals_eof_on_stdin():
    clock = Clock()
    process = FakeProcess()
    process.stdout.feed(msa.encode_header(48_000.0, clock.ns))
    client = _client(process, clock)
    client.start()
    client.close()
    assert process.stdin.closed and not process.killed


# --------------------------------------------------------------------------- #
# Shared LoopbackReader timeline over the tap client
# --------------------------------------------------------------------------- #


def test_reader_places_tap_audio_on_the_meeting_clock_and_fills_gaps():
    clock = Clock()
    origin = clock.ns
    process = FakeProcess()
    process.stdout.feed(msa.encode_header(48_000.0, clock.ns))
    blocks: list[tuple[int, np.ndarray]] = []
    clients: list[msa.MacProcessTapClient] = []

    def factory():
        clients.append(_client(process, clock))
        return clients[-1]

    reader = LoopbackReader(
        on_audio=lambda block, start: blocks.append((start, block.copy())),
        client_factory=factory,
        device_watch_factory=lambda: None,
        clock_ns=clock,
        origin_ns=origin,
        idle_margin_s=0.0,
    )
    reader.begin()
    # One second of tone at t=0, then a one-second gap, then tone at t=2s.
    process.stdout.feed(msa.encode_packet(_samples(48_000, 0.5), origin))
    process.stdout.feed(msa.encode_packet(_samples(48_000, 0.5), origin + 2 * _NS))
    # Let the client's reader thread queue both packets before time moves on.
    deadline = time.monotonic() + 5
    while clients[0]._packets.qsize() < 2 and time.monotonic() < deadline:
        time.sleep(0.005)
    clock.advance(3.0)
    for _ in range(5):
        reader.step()
    reader.end()

    audio = np.concatenate([b for _, b in blocks])
    starts = [s for s, _ in blocks]
    assert starts[0] == 0 and all(b > a for a, b in zip(starts, starts[1:]))
    assert audio.size == pytest.approx(48_000, abs=64)  # 3 s at 16 kHz
    mid = audio[18_000:30_000]   # inside the gap (1.125 s to 1.875 s)
    assert np.allclose(mid, 0.0, atol=1e-3)
    assert np.mean(np.abs(audio[2_000:14_000])) > 0.4
    assert np.mean(np.abs(audio[34_000:46_000])) > 0.4


def test_reader_reopens_when_the_default_output_changes():
    clock = Clock()
    processes: list[FakeProcess] = []

    def factory():
        process = FakeProcess()
        process.stdout.feed(msa.encode_header(48_000.0, clock.ns))
        processes.append(process)
        return _client(process, clock)

    class Watch:
        changed = False

        def consume(self):
            fired, self.changed = self.changed, False
            return fired

        def close(self):
            pass

    watch = Watch()
    events = []
    reader = LoopbackReader(
        on_audio=lambda block, start: None, on_event=events.append,
        client_factory=factory, device_watch_factory=lambda: watch,
        clock_ns=clock, origin_ns=clock.ns,
    )
    reader.begin()
    clock.advance(1.0)
    watch.changed = True
    reader.step()
    reader.end()
    assert len(processes) == 2 and processes[0].stdin.closed
    timeline = [e.kind for e in events if e.kind.value != "route"]
    assert timeline == [LoopbackEventKind.DISCONTINUITY]


# --------------------------------------------------------------------------- #
# Output route
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("transport", "data_source", "terminals", "route"),
    [
        (TRANSPORT_BUILT_IN, DATA_SOURCE_INTERNAL_SPEAKER, (), OutputRoute.SPEAKERS),
        # A jack or USB-C adapter reports headphones whatever is plugged in.
        (TRANSPORT_BUILT_IN, DATA_SOURCE_HEADPHONES, (), OutputRoute.UNKNOWN),
        (TRANSPORT_BUILT_IN, None, (TERMINAL_HEADPHONES,), OutputRoute.UNKNOWN),
        (TRANSPORT_USB, None, (TERMINAL_HEADPHONES,), OutputRoute.UNKNOWN),
        (TRANSPORT_BUILT_IN, None, (), OutputRoute.SPEAKERS),
        (TRANSPORT_USB, None, (TERMINAL_HEADSET,), OutputRoute.HEADPHONES),
        (TRANSPORT_USB, None, (TERMINAL_SPEAKER,), OutputRoute.EXTERNAL),
        (TRANSPORT_HDMI, None, (), OutputRoute.EXTERNAL),
        (TRANSPORT_AIRPLAY, None, (), OutputRoute.EXTERNAL),
        (TRANSPORT_BLUETOOTH, None, (), OutputRoute.BLUETOOTH),
        (TRANSPORT_BLUETOOTH_LE, None, (), OutputRoute.BLUETOOTH),
        (TRANSPORT_BLUETOOTH, None, (TERMINAL_HEADPHONES,), OutputRoute.HEADPHONES),
        (None, None, (), OutputRoute.UNKNOWN),
        (int.from_bytes(b"virt", "big"), None, (), OutputRoute.UNKNOWN),
    ],
)
def test_classify_output_route(transport, data_source, terminals, route):
    assert classify_output_route(transport=transport, data_source=data_source, terminals=terminals) is route


def test_aec_route_values_only_skip_for_headphones():
    assert aec_route_value(OutputRoute.HEADPHONES) == "headphones"
    assert aec_route_value(OutputRoute.SPEAKERS) == "speakers"
    assert aec_route_value(OutputRoute.EXTERNAL) == "speakers"
    assert aec_route_value(OutputRoute.BLUETOOTH) == "unknown"
    assert aec_route_value(OutputRoute.UNKNOWN) == "unknown"


class FakeRouteBridge:
    def __init__(self, device=7, transport=TRANSPORT_BUILT_IN, source=DATA_SOURCE_HEADPHONES, terminals=()):
        self.device = device
        self.transport = transport
        self.source = source
        self.terminals = terminals

    def default_output_device(self):
        return self.device

    def transport_type(self, device):
        return self.transport

    def data_source(self, device):
        return self.source

    def output_terminal_types(self, device):
        return self.terminals


def test_mac_output_route_reads_the_default_device():
    headset = FakeRouteBridge(transport=TRANSPORT_USB, source=None, terminals=(TERMINAL_HEADSET,))
    assert mac_output_route(headset) is OutputRoute.HEADPHONES
    assert mac_output_is_headphones(headset) is True
    assert mac_output_is_headphones(FakeRouteBridge()) is False  # the jack: unknown
    speakers = FakeRouteBridge(source=DATA_SOURCE_INTERNAL_SPEAKER)
    assert mac_output_is_headphones(speakers) is False
    assert mac_output_route(FakeRouteBridge(device=None)) is OutputRoute.UNKNOWN

    class Broken(FakeRouteBridge):
        def transport_type(self, device):
            raise OSError("native")

    assert mac_output_route(Broken()) is OutputRoute.UNKNOWN
    assert mac_output_is_headphones(Broken()) is False


def test_default_output_watch_reports_changes_at_its_interval():
    bridge = FakeRouteBridge(device=7)
    now = [0.0]
    watch = MacDefaultOutputWatch(bridge, interval_s=0.25, clock=lambda: now[0])
    bridge.device = 9
    assert watch.consume() is False  # within the interval
    now[0] = 0.3
    assert watch.consume() is True
    now[0] = 0.6
    assert watch.consume() is False
    bridge.device = None
    now[0] = 0.9
    assert watch.consume() is False  # no default output is not a change
    watch.close()


# --------------------------------------------------------------------------- #
# Support and permission
# --------------------------------------------------------------------------- #


def test_tap_support_needs_apple_silicon_14_2_and_the_helper(tmp_path):
    helper = tmp_path / "worker"
    helper.write_bytes(b"")
    helper.chmod(0o755)
    ok = dict(system="Darwin", machine="arm64", runtime_macos=(14, 2), helper=helper)
    assert msa.system_audio_tap_supported(**ok) is True
    assert msa.system_audio_tap_supported(**{**ok, "runtime_macos": (14, 1)}) is False
    assert msa.system_audio_tap_supported(**{**ok, "runtime_macos": (15, 0)}) is True
    assert msa.system_audio_tap_supported(**{**ok, "machine": "x86_64"}) is False
    assert msa.system_audio_tap_supported(**{**ok, "system": "Windows"}) is False
    assert msa.system_audio_tap_supported(**{**ok, "helper": tmp_path / "missing"}) is False


@pytest.mark.parametrize(
    ("raw", "state"),
    [(0, PermissionState.GRANTED), (1, PermissionState.DENIED), (2, PermissionState.NOT_DETERMINED),
     (7, PermissionState.UNKNOWN), (True, PermissionState.UNKNOWN)],
)
def test_preflight_mapping(raw, state):
    assert msa.system_audio_permission_state(system="Darwin", runtime_macos=(15, 1), preflight=lambda: raw) is state


def test_permission_state_off_mac_and_on_old_macos():
    assert msa.system_audio_permission_state(system="Windows") is PermissionState.NOT_REQUIRED
    assert msa.system_audio_permission_state(
        system="Darwin", runtime_macos=(14, 1), preflight=lambda: 0
    ) is PermissionState.UNSUPPORTED

    def broken():
        raise OSError("TCC missing")

    assert msa.system_audio_permission_state(
        system="Darwin", runtime_macos=(15, 0), preflight=broken
    ) is PermissionState.UNKNOWN


class ProbeClient:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.started = False
        self.closed = False
        self.reads = 0

    def start(self):
        if self.fail:
            raise msa.SystemAudioError("boom")
        self.started = True

    def read(self):
        self.reads += 1
        return []

    def close(self):
        self.closed = True


def _request(states, client, **kwargs):
    sequence = list(states)

    def state():
        return sequence.pop(0) if len(sequence) > 1 else sequence[0]

    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    return msa.request_system_audio_access(
        state=state, supported=lambda: True, client_factory=lambda: client,
        sleep=sleep, clock=lambda: now[0], **kwargs,
    )


def test_request_runs_a_probe_until_the_person_answers():
    client = ProbeClient()
    nd, granted = PermissionState.NOT_DETERMINED, PermissionState.GRANTED
    outcome = _request([nd, nd, nd, granted], client)
    assert client.started and client.closed and client.reads >= 1
    assert outcome.status is PermissionActionStatus.COMPLETED
    assert outcome.as_dict() == {
        "kind": "system-audio", "action": "request", "status": "completed",
        "before": "not-determined", "after": "granted", "failure": None,
    }


def test_request_reports_a_declined_prompt():
    nd, denied = PermissionState.NOT_DETERMINED, PermissionState.DENIED
    outcome = _request([nd, denied], ProbeClient())
    assert outcome.status is PermissionActionStatus.DECLINED and outcome.after is denied


def test_request_does_not_probe_once_decided():
    for state in (PermissionState.GRANTED, PermissionState.DENIED):
        client = ProbeClient()
        outcome = _request([state], client)
        assert outcome.status is PermissionActionStatus.UNCHANGED and not client.started


def test_request_with_unreadable_status_holds_briefly_then_stops():
    client = ProbeClient()
    outcome = _request([PermissionState.UNKNOWN], client, unknown_hold_s=1.0)
    assert client.started and client.closed
    assert outcome.status is PermissionActionStatus.UNCHANGED


def test_request_failures_and_unsupported():
    outcome = _request([PermissionState.NOT_DETERMINED], ProbeClient(fail=True))
    assert outcome.status is PermissionActionStatus.FAILED and outcome.failure == "native-error"
    outcome = _request([PermissionState.UNSUPPORTED], ProbeClient())
    assert outcome.status is PermissionActionStatus.UNSUPPORTED


def test_open_settings_runs_open_with_the_privacy_pane():
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0)

    outcome = msa.open_system_audio_settings(
        state=lambda: PermissionState.DENIED, run=run, system="Darwin"
    )
    assert outcome.status is PermissionActionStatus.COMPLETED
    assert calls == [["/usr/bin/open", msa.SYSTEM_AUDIO_SETTINGS_URL]]
    off_mac = msa.open_system_audio_settings(state=lambda: PermissionState.NOT_REQUIRED, run=run, system="Windows")
    assert off_mac.status is PermissionActionStatus.UNSUPPORTED and len(calls) == 1


# --------------------------------------------------------------------------- #
# Mac sources
# --------------------------------------------------------------------------- #


class FakeStream:
    def __init__(self, sd, device, callback, finished, rate=16_000):
        self.device = device
        self.callback = callback
        self.finished_callback = finished
        self.samplerate = rate
        self.stopped = False
        self.closed = False
        sd.streams.append(self)

    def start(self):
        if self.device in self.sd_fail:
            raise RuntimeError("open failed")

    def stop(self):
        self.stopped = True

    def close(self, ignore_errors=False):
        self.closed = True


class FakeSd:
    def __init__(self, fail=()):
        self.streams: list[FakeStream] = []
        self.fail = set(fail)
        self.settings = []

    def CoreAudioSettings(self, **kwargs):  # noqa: N802 - sounddevice name
        self.settings.append(kwargs)
        return kwargs

    def InputStream(self, *, samplerate, channels, dtype, device, blocksize, latency, callback, finished_callback, extra_settings):  # noqa: N802
        from whisperstream.macos_capture import PORTAUDIO_BLOCK_FRAMES, PORTAUDIO_LATENCY

        assert (samplerate, channels, dtype) == (16_000, 1, "float32")
        # One device buffer size shared with dictation and speech output.
        assert (blocksize, latency) == (PORTAUDIO_BLOCK_FRAMES, PORTAUDIO_LATENCY)
        assert extra_settings["change_device_parameters"] is False
        stream = FakeStream(self, device, callback, finished_callback)
        stream.sd_fail = self.fail
        return stream


def test_mac_mic_never_prompts():
    for state in (PermissionState.NOT_DETERMINED, PermissionState.DENIED, PermissionState.RESTRICTED):
        source = MacMicSource(permission=lambda s=state: s, resolve=lambda sel: (), sd_module=FakeSd())
        with pytest.raises(PermissionError):
            source.start(origin_ns=0, on_audio=lambda *a: None, on_event=lambda e: None)


def test_mac_mic_opens_selected_device_then_falls_back_to_default():
    sd = FakeSd(fail={3})
    clock = Clock(ns=2 * _NS)
    source = MacMicSource(
        CaptureSelection(preferred_id="macos-input-abc"),
        clock_ns=clock,
        permission=lambda: PermissionState.GRANTED,
        resolve=lambda sel: (3,),
        sd_module=sd,
    )
    audio, events = [], []
    source.start(origin_ns=_NS, on_audio=lambda b, at: audio.append((b.size, at)), on_event=events.append)
    assert [s.device for s in sd.streams] == [3, None] and sd.streams[0].closed
    live = sd.streams[1]
    live.callback(np.ones((160, 1), dtype=np.float32), 160, None, None)
    live.callback(np.ones((160, 1), dtype=np.float32), 160, None, None)
    assert audio == [(160, 16_000 - 160), (160, None)]
    live.finished_callback()
    assert [e.kind for e in events] == [SourceEventKind.FAILED]
    source.stop()
    live.finished_callback()  # an expected stop is not a failure
    assert len(events) == 1 and live.stopped and live.closed


class _TimeInfo:
    def __init__(self, adc_s, current_s):
        self.inputBufferAdcTime = adc_s
        self.currentTime = current_s


class _Status:
    def __init__(self, overflow=False):
        self.input_overflow = overflow


def _timed_mic(clock):
    sd = FakeSd()
    source = MacMicSource(clock_ns=clock, permission=lambda: PermissionState.GRANTED,
                          resolve=lambda sel: (), sd_module=sd)
    audio = []
    source.start(origin_ns=0, on_audio=lambda b, at: audio.append((b.size, at)), on_event=lambda e: None)
    return source, sd.streams[-1], audio


def _call(stream, clock, *, adc_s, now_s, overflow=False):
    # The stream clock base (here offset by 1000 s) differs from the session clock.
    clock.ns = int(now_s * _NS)
    stream.callback(np.ones((320, 1), dtype=np.float32), 320, _TimeInfo(1000 + adc_s, 1000 + now_s),
                    _Status(overflow))


def test_mac_mic_places_blocks_by_capture_time_not_arrival():
    clock = Clock(ns=0)
    source, live, audio = _timed_mic(clock)
    # First block captured at 1.000 s, delivered 30 ms later: placed at its capture time.
    _call(live, clock, adc_s=1.0, now_s=1.03)
    # Normal jitter (5 ms late) stays contiguous.
    _call(live, clock, adc_s=1.025, now_s=1.06)
    assert audio == [(320, 16_000), (320, None)]
    source.stop()


def test_mac_mic_reanchors_after_lost_samples_and_logs_counts(caplog):
    caplog.set_level("INFO")
    clock = Clock(ns=0)
    source, live, audio = _timed_mic(clock)
    _call(live, clock, adc_s=1.0, now_s=1.01)
    # An overflow lost 100 ms: from 1.12 s every block is captured 100 ms
    # later than the count says. Once that has lasted the jitter window, the
    # timeline moves to it.
    for k in range(60):
        _call(live, clock, adc_s=1.12 + 0.02 * k, now_s=1.13 + 0.02 * k, overflow=k == 0)
    placed = [(i, at) for i, (_, at) in enumerate(audio) if at is not None]
    assert len(placed) == 2 and abs(placed[1][1] - (placed[1][0] * 320 + 16_000) - 1_600) <= 2
    source.stop()
    assert "meeting microphone timing overflows=1 reanchors=1" in caplog.text


def test_mac_mic_ignores_a_single_late_callback():
    # A callback held up 60 ms (the GIL) reads as captured late; the next
    # one is on time again. Neither moves the microphone on the timeline.
    clock = Clock(ns=0)
    source, live, audio = _timed_mic(clock)
    for k in range(80):
        late = 0.06 if k == 10 else 0.0
        _call(live, clock, adc_s=1.0 + 0.02 * k + late, now_s=1.01 + 0.02 * k + late)
    assert audio[0] == (320, 16_000) and all(at is None for _, at in audio[1:])
    source.stop()


def test_mac_mic_without_timing_info_falls_back_to_arrival():
    clock = Clock(ns=2 * _NS)
    source, live, audio = _timed_mic(clock)
    live.callback(np.ones((320, 1), dtype=np.float32), 320, None, None)
    assert audio == [(320, 2 * 16_000 - 320)]
    source.stop()


def test_mac_mic_raises_when_nothing_opens():
    sd = FakeSd(fail={None})
    refreshes = []
    source = MacMicSource(permission=lambda: PermissionState.GRANTED, resolve=lambda sel: (),
                          refresh=lambda: refreshes.append(1) or False, sd_module=sd)
    with pytest.raises(RuntimeError):
        source.start(origin_ns=0, on_audio=lambda *a: None, on_event=lambda e: None)
    # The reload was refused (another stream open), so nothing reopened.
    assert refreshes == [1] and [s.device for s in sd.streams] == [None]


def test_mac_mic_reloads_a_stale_device_list_and_retries():
    """A mic that re-enumerated (#107) fails to open from PortAudio's cached
    list; one reload re-resolves the selection and the meeting starts."""
    sd = FakeSd(fail={3, None})
    resolved = iter([(3,), (5,)])

    def reload() -> bool:
        sd.fail.clear()
        return True

    source = MacMicSource(
        CaptureSelection(preferred_id="macos-input-abc"),
        permission=lambda: PermissionState.GRANTED,
        resolve=lambda sel: next(resolved),
        refresh=reload,
        sd_module=sd,
    )
    source.start(origin_ns=0, on_audio=lambda *a: None, on_event=lambda e: None)
    assert [s.device for s in sd.streams] == [3, None, 5]
    assert sd.streams[0].closed and sd.streams[1].closed and not sd.streams[2].closed
    source.stop()


class FakeReader:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True
        return True


def test_mac_system_audio_maps_reader_events():
    readers = []

    def factory(**kwargs):
        reader = FakeReader(**kwargs)
        readers.append(reader)
        return reader

    source = MacSystemAudioSource(reader_factory=factory, permission=lambda: PermissionState.NOT_DETERMINED)
    audio, events = [], []
    source.start(origin_ns=5, on_audio=lambda b, at: audio.append(at), on_event=events.append)
    reader = readers[0]
    assert reader.started and reader.kwargs["origin_ns"] == 5
    from whisperstream.windows_loopback_capture import LoopbackEvent

    reader.kwargs["on_audio"](np.zeros(4, dtype=np.float32), 0)
    reader.kwargs["on_event"](LoopbackEvent(LoopbackEventKind.DISCONTINUITY, 10))
    reader.kwargs["on_event"](LoopbackEvent(LoopbackEventKind.UNAVAILABLE, 20))
    reader.kwargs["on_event"](LoopbackEvent(LoopbackEventKind.RECOVERED, 30))
    assert audio == [0]
    assert [(e.kind, e.sample) for e in events] == [
        (SourceEventKind.DISCONTINUITY, 10), (SourceEventKind.INTERRUPTED, 20), (SourceEventKind.RECOVERED, 30),
    ]
    source.stop()
    assert reader.stopped


def test_mac_system_audio_idle_fill_waits_out_a_tap_stall(monkeypatch):
    # The tap delivers every IO cycle, so idle zero fill must not overtake a
    # late backlog (it would be appended late, moving the reference behind
    # the echo); it only covers a stall the client reports.
    import whisperstream.windows_loopback_capture as wlc

    monkeypatch.setattr(wlc, "LoopbackReader", FakeReader)
    source = MacSystemAudioSource(permission=lambda: PermissionState.GRANTED)
    source.start(origin_ns=0, on_audio=lambda *a: None, on_event=lambda e: None)
    assert source._reader.kwargs["idle_margin_s"] > msa.TAP_STALL_TIMEOUT_S
    source.stop()


def test_mac_system_audio_route_hook():
    source = MacSystemAudioSource(route=lambda: OutputRoute.HEADPHONES)
    assert source.output_route() == "headphones"
    assert MacSystemAudioSource(route=lambda: OutputRoute.BLUETOOTH).output_route() == "unknown"
    assert MacSystemAudioSource(route=lambda: OutputRoute.SPEAKERS).output_route() == "speakers"


class StubStore:
    """Just enough store for a capture session that never writes audio."""

    def __init__(self) -> None:
        self.deleted = []

    def create_meeting(self, *, title, created_at):
        return "m1"

    def delete_meeting(self, meeting_id):
        self.deleted.append(meeting_id)


class QuietMic:
    def start(self, *, origin_ns, on_audio, on_event):
        pass

    def stop(self):
        pass


@pytest.mark.parametrize("state", [PermissionState.DENIED, PermissionState.RESTRICTED, PermissionState.UNSUPPORTED])
def test_denied_system_audio_degrades_the_meeting_to_microphone_only(state, monkeypatch):
    monkeypatch.setattr(cs, "SegmentWriter", lambda *a, **k: SimpleNamespace(open=lambda: None, manifest=SimpleNamespace()))
    source = MacSystemAudioSource(reader_factory=FakeReader, permission=lambda: state)
    session = MeetingCaptureSession(StubStore(), mic_source=QuietMic(), computer_source=source, run_threads=False)
    session.start()
    assert session.status.computer is ComputerAudioStatus.UNAVAILABLE


# --------------------------------------------------------------------------- #
# Capability, factory, controller state and routes
# --------------------------------------------------------------------------- #


def test_capability_on_mac_follows_tap_support(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(msa, "system_audio_tap_supported", lambda: True)
    assert cs.meeting_capture_capability() == MeetingCaptureCapability(True, True)
    monkeypatch.setattr(msa, "system_audio_tap_supported", lambda: False)
    # Older macOS or a missing helper still records the microphone.
    assert cs.meeting_capture_capability() == MeetingCaptureCapability(True, False)


def test_default_sources_on_mac_use_the_mac_factory(monkeypatch):
    calls = []
    monkeypatch.setattr(sys, "platform", "darwin")
    import whisperstream.meetings.mac_sources as mac_sources

    def fake(selection, *, computer_audio):
        calls.append((selection, computer_audio))
        return "mic", "computer"

    monkeypatch.setattr(mac_sources, "mac_capture_sources", fake)
    config = SimpleNamespace(audio_input_device="macos-input-0123")
    assert controller_module.default_capture_sources(config, True, True) == ("mic", "computer")
    assert calls[-1][0] == CaptureSelection(preferred_id="macos-input-0123") and calls[-1][1] is True
    legacy = SimpleNamespace(audio_input_device="USB Mic")
    controller_module.default_capture_sources(legacy, True, False)
    assert calls[-1] == (CaptureSelection(legacy_name="USB Mic"), False)
    mic, computer = controller_module.default_capture_sources(SimpleNamespace(audio_input_device=""), False, True)
    assert mic != "mic" and computer == "computer"


def _controller(permission, capability=MeetingCaptureCapability(True, True)):
    return controller_module.MeetingController(
        store=lambda: None, config=lambda: SimpleNamespace(), broadcast=lambda e: None,
        engine_factory=lambda: None,
        capability=lambda: capability, computer_audio_permission=permission,
    )


def test_state_reports_computer_audio_permission():
    assert _controller(lambda: "not-determined").state()["computer_audio_permission"] == "not-determined"
    no_tap = _controller(lambda: "granted", MeetingCaptureCapability(True, False))
    assert no_tap.state()["computer_audio_permission"] == "unsupported"

    def broken():
        raise OSError("x")

    assert _controller(broken).state()["computer_audio_permission"] == "unknown"


def test_default_permission_is_not_required_off_mac(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert controller_module._computer_audio_permission() == "not-required"


def _routes_client(controller, accepted=True):
    app = FastAPI()
    register_meeting_routes(
        app, controller=lambda: controller, current_store=lambda: None,
        request_grant=lambda r: None, acceptance_is_current=lambda g: accepted,
        blocked_response=lambda p: JSONResponse(status_code=403, content={"error": "eula"}),
        locked_response=lambda: None,
        history_availability=lambda: SecurityAvailability.READY,
        diagnostics_locked=lambda: False, note_activity=lambda: None,
        unavailable_response=lambda a: None,
    )
    return TestClient(app)


INTENT = {"X-Whisperstream-User-Intent": "permission-action-v1"}


def test_permission_routes_need_explicit_intent_and_acceptance(monkeypatch):
    calls = []
    monkeypatch.setattr(msa, "request_system_audio_access", lambda: calls.append("request") or msa.SystemAudioActionOutcome(
        msa.SystemAudioAction.REQUEST, PermissionActionStatus.COMPLETED,
        PermissionState.NOT_DETERMINED, PermissionState.GRANTED))
    monkeypatch.setattr(msa, "open_system_audio_settings", lambda: calls.append("open") or msa.SystemAudioActionOutcome(
        msa.SystemAudioAction.OPEN_SETTINGS, PermissionActionStatus.COMPLETED,
        PermissionState.DENIED, PermissionState.DENIED))
    events = []
    controller = _controller(lambda: "granted")
    controller._broadcast_fn = events.append
    client = _routes_client(controller)

    assert client.post("/api/meetings/computer-audio-permission/request").status_code == 403
    assert calls == []
    response = client.post("/api/meetings/computer-audio-permission/request", headers=INTENT)
    assert response.status_code == 200 and response.json()["status"] == "completed"
    assert client.post("/api/meetings/computer-audio-permission/open-settings", headers=INTENT).json()["action"] == "open-settings"
    assert client.post("/api/meetings/computer-audio-permission/other", headers=INTENT).status_code == 404
    assert calls == ["request", "open"]
    assert events and events[-1]["type"] == "meeting.state"
    assert _routes_client(controller, accepted=False).post(
        "/api/meetings/computer-audio-permission/request", headers=INTENT
    ).status_code == 403
    assert calls == ["request", "open"]


def test_tap_client_reports_the_output_route_for_echo_cancellation():
    client = msa.MacProcessTapClient(route=lambda: OutputRoute.HEADPHONES)
    assert getattr(client.output_route, "value", client.output_route) == "headphones"
    bluetooth = msa.MacProcessTapClient(route=lambda: OutputRoute.BLUETOOTH)
    assert getattr(bluetooth.output_route, "value", bluetooth.output_route) == "unknown"

    def broken():
        raise OSError("x")

    failed = msa.MacProcessTapClient(route=broken)
    assert getattr(failed.output_route, "value", failed.output_route) == "unknown"


def test_mac_system_audio_ignores_unmapped_reader_events():
    readers = []
    source = MacSystemAudioSource(
        reader_factory=lambda **kw: readers.append(FakeReader(**kw)) or readers[-1],
        permission=lambda: PermissionState.GRANTED,
    )
    events = []
    source.start(origin_ns=0, on_audio=lambda *a: None, on_event=events.append)
    readers[0].kwargs["on_event"](SimpleNamespace(kind="something-new", sample=0))
    assert events == []
    from whisperstream.windows_loopback_capture import LoopbackEvent

    readers[0].kwargs["on_event"](LoopbackEvent(LoopbackEventKind.ROUTE, 5, "headphones"))
    assert [(e.kind, e.sample, e.route) for e in events] == [(SourceEventKind.ROUTE, 5, "headphones")]


@pytest.mark.parametrize(
    ("route", "expected"),
    [(OutputRoute.HEADPHONES, "headphones"), (OutputRoute.SPEAKERS, "off"), (OutputRoute.BLUETOOTH, "off")],
)
def test_echo_cancellation_reads_the_mac_route(route, expected, monkeypatch):
    monkeypatch.setattr(cs, "SegmentWriter", lambda *a, **k: SimpleNamespace(open=lambda: None, manifest=SimpleNamespace()))
    source = MacSystemAudioSource(
        reader_factory=FakeReader, permission=lambda: PermissionState.GRANTED, route=lambda: route
    )
    session = MeetingCaptureSession(
        StubStore(), mic_source=QuietMic(), computer_source=source, run_threads=False, echo_cancellation=True
    )
    session.start()
    # Headphones skip the canceller; speakers and Bluetooth keep it on (it has
    # not run yet because no audio was committed).
    assert session.echo_state.value == expected


# --------------------------------------------------------------------------- #
# Route over every running output
# --------------------------------------------------------------------------- #


class MultiRouteBridge:
    """Default output plus other running output devices, each with its own kind."""

    def __init__(self, default, devices, running=(), processes=()):
        self.default = default
        self.devices = devices  # id -> (transport, data_source, terminals)
        self.running = running
        self.processes = processes  # (object id, pid, running output)

    def default_output_device(self):
        return self.default

    def transport_type(self, device):
        return self.devices[device][0]

    def data_source(self, device):
        return self.devices[device][1]

    def output_terminal_types(self, device):
        return self.devices[device][2]

    def running_output_devices(self):
        if isinstance(self.running, Exception):
            raise self.running
        return self.running

    def process_objects(self):
        return tuple(p[0] for p in self.processes)

    def process_pid(self, process):
        return next(p[1] for p in self.processes if p[0] == process)

    def process_running_output(self, process):
        return next(p[2] for p in self.processes if p[0] == process)


_JACK = (TRANSPORT_BUILT_IN, DATA_SOURCE_HEADPHONES, ())
_BT_HEADPHONES = (TRANSPORT_BLUETOOTH, None, (TERMINAL_HEADPHONES,))
_SPEAKER = (TRANSPORT_BUILT_IN, DATA_SOURCE_INTERNAL_SPEAKER, ())
_AIRPODS = (TRANSPORT_BLUETOOTH, None, ())
_USB_HEADSET = (TRANSPORT_USB, None, (TERMINAL_HEADSET,))


def test_route_is_headphones_only_when_every_running_output_is():
    both_headphones = MultiRouteBridge(1, {1: _BT_HEADPHONES, 2: _USB_HEADSET}, running=(1, 2))
    assert mac_output_route(both_headphones) is OutputRoute.HEADPHONES
    # Headphones are the default, but a call plays on the built-in speakers.
    speakers_too = MultiRouteBridge(1, {1: _USB_HEADSET, 2: _SPEAKER}, running=(1, 2))
    assert mac_output_route(speakers_too) is OutputRoute.SPEAKERS
    assert aec_route_value(mac_output_route(speakers_too)) == "speakers"
    # AirPods plus another running output: not headphones.
    airpods = MultiRouteBridge(3, {3: _AIRPODS, 1: _USB_HEADSET}, running=(3, 1))
    assert aec_route_value(mac_output_route(airpods)) == "unknown"
    # Idle devices do not count.
    idle = MultiRouteBridge(1, {1: _USB_HEADSET, 2: _SPEAKER}, running=(1,))
    assert mac_output_route(idle) is OutputRoute.HEADPHONES
    # The jack may drive speakers, so it never skips cancellation.
    jack = MultiRouteBridge(1, {1: _JACK}, running=(1,))
    assert aec_route_value(mac_output_route(jack)) == "unknown"
    # A failed read of the running devices falls back to the default output.
    failed = MultiRouteBridge(1, {1: _USB_HEADSET, 2: _SPEAKER}, running=OSError("native"))
    assert mac_output_route(failed) is OutputRoute.HEADPHONES


def test_combine_routes_prefers_the_most_echo_prone_kind():
    H, S, E, B, U = (OutputRoute.HEADPHONES, OutputRoute.SPEAKERS, OutputRoute.EXTERNAL,
                     OutputRoute.BLUETOOTH, OutputRoute.UNKNOWN)
    assert combine_routes([H, H]) is H
    assert combine_routes([H, B, S]) is S
    assert combine_routes([H, E, B]) is E
    assert combine_routes([H, B]) is B
    assert combine_routes([H, U]) is U
    assert combine_routes([]) is U


def test_output_running_elsewhere_ignores_our_own_processes():
    bridge = MultiRouteBridge(1, {}, processes=((10, 100, True), (11, 200, False)))
    assert mac_output_running_elsewhere(bridge) is True
    assert mac_output_running_elsewhere(bridge, exclude_pids={100}) is False
    other = MultiRouteBridge(1, {}, processes=((10, 100, True), (12, 300, True)))
    assert mac_output_running_elsewhere(other, exclude_pids={100}) is True

    class Broken(MultiRouteBridge):
        def process_objects(self):
            raise OSError("native")

    assert mac_output_running_elsewhere(Broken(1, {})) is False


def test_helper_pids_are_tracked_while_the_tap_runs():
    clock = Clock()
    process = FakeProcess()
    process.pid = 4242
    process.stdout.feed(msa.encode_header(48_000.0, clock.ns))
    client = _client(process, clock)
    client.start()
    assert 4242 in msa.active_helper_pids()
    client.close()
    assert 4242 not in msa.active_helper_pids()


# --------------------------------------------------------------------------- #
# Silent-tap warning
# --------------------------------------------------------------------------- #

_SR = 16_000


def test_silent_tap_detector_flags_long_digital_silence_while_audio_plays():
    running = [True]
    asks = []

    def output_running():
        asks.append(1)
        return running[0]

    detector = SilentTapDetector(output_running, threshold_s=12.0)
    zeros = np.zeros(_SR, dtype=np.float32)
    assert [detector.feed(zeros) for _ in range(11)] == [None] * 11
    assert asks == []  # not asked before the threshold
    assert detector.feed(zeros) is True and detector.suspect
    assert detector.feed(zeros) is None  # stays flagged, no repeat
    # The first non-zero sample clears it.
    sound = zeros.copy()
    sound[5] = 1e-4
    assert detector.feed(sound) is False and not detector.suspect
    assert detector.feed(sound) is None


def test_silent_tap_detector_needs_something_playing():
    running = [False]
    asks = []

    def output_running():
        asks.append(1)
        return running[0]

    detector = SilentTapDetector(output_running, threshold_s=12.0)
    zeros = np.zeros(_SR // 2, dtype=np.float32)
    results = [detector.feed(zeros) for _ in range(30)]  # 15 s of quiet with nothing playing
    assert set(results) == {None}
    assert len(asks) == 4  # at 12 s, then once a second (13, 14, 15)
    running[0] = True
    assert detector.feed(zeros) is None  # between checks
    assert detector.feed(zeros) is True

    def broken():
        raise OSError("native")

    failing = SilentTapDetector(broken, threshold_s=1.0)
    assert failing.feed(np.zeros(2 * _SR, dtype=np.float32)) is None


@pytest.mark.parametrize(
    ("state", "armed"),
    [(PermissionState.UNKNOWN, True), (PermissionState.NOT_DETERMINED, True), (PermissionState.GRANTED, False)],
)
def test_mac_system_audio_reports_a_silent_tap_only_when_permission_is_unconfirmed(state, armed):
    readers = []
    source = MacSystemAudioSource(
        reader_factory=lambda **kw: readers.append(FakeReader(**kw)) or readers[-1],
        permission=lambda: state,
        output_running=lambda: True,
        silence_threshold_s=1.0,
    )
    events, audio = [], []
    source.start(origin_ns=0, on_audio=lambda b, s: audio.append(s), on_event=events.append)
    feed = readers[0].kwargs["on_audio"]
    feed(np.zeros(_SR, dtype=np.float32), 0)
    feed(np.full(100, 0.1, dtype=np.float32), _SR)
    assert audio == [0, _SR]  # capture is never changed
    kinds = [(e.kind, e.sample) for e in events]
    if armed:
        assert kinds == [(SourceEventKind.SILENT, 0), (SourceEventKind.AUDIBLE, _SR)]
    else:
        assert kinds == []


def test_silent_suspect_reaches_the_capture_status_and_meeting_state(monkeypatch):
    monkeypatch.setattr(cs, "SegmentWriter", lambda *a, **k: SimpleNamespace(open=lambda: None, manifest=SimpleNamespace()))
    readers = []
    source = MacSystemAudioSource(
        reader_factory=lambda **kw: readers.append(FakeReader(**kw)) or readers[-1],
        permission=lambda: PermissionState.UNKNOWN,
        output_running=lambda: True,
        silence_threshold_s=1.0,
    )
    statuses = []
    session = MeetingCaptureSession(
        StubStore(), mic_source=QuietMic(), computer_source=source, run_threads=False,
        status_sink=statuses.append,
    )
    session.start()
    assert session.status.computer_silent_suspect is False
    feed = readers[0].kwargs["on_audio"]
    feed(np.zeros(_SR, dtype=np.float32), 0)
    assert session.status.computer_silent_suspect is True
    assert session.status.computer is ComputerAudioStatus.ACTIVE  # never downgraded
    assert statuses[-1].computer_silent_suspect is True
    feed(np.full(10, 0.2, dtype=np.float32), _SR)
    assert session.status.computer_silent_suspect is False

    controller = _controller(lambda: "unknown")
    assert controller.state()["computer_audio_silent_suspect"] is False
    controller._active = controller_module._ActiveMeeting(
        store=None, mic_requested=True, computer_requested=True, started_at=0.0,
        status=cs.CaptureStatus("m1", cs.SessionState.RECORDING, cs.MicStatus.ACTIVE,
                                ComputerAudioStatus.ACTIVE, cs.StorageStatus.OK, 0, True),
    )
    assert controller.state()["computer_audio_silent_suspect"] is True
    controller._active = None


def test_mac_switch_mic_does_not_fall_back_to_the_default():
    from whisperstream.meetings.mac_sources import mac_meeting_mic

    sd = FakeSd(fail={3})
    source = MacMicSource(
        CaptureSelection(preferred_id="macos-input-abc"),
        permission=lambda: PermissionState.GRANTED,
        resolve=lambda sel: (3,),
        refresh=lambda: False,
        sd_module=sd,
        fallback_to_default=False,
    )
    with pytest.raises(Exception):
        source.start(origin_ns=0, on_audio=lambda *a: None, on_event=lambda e: None)
    assert [s.device for s in sd.streams] == [3]
    # A chosen device that is not connected fails too.
    missing = MacMicSource(
        CaptureSelection(preferred_id="macos-input-gone"),
        permission=lambda: PermissionState.GRANTED, resolve=lambda sel: (), refresh=lambda: False,
        sd_module=FakeSd(), fallback_to_default=False,
    )
    with pytest.raises(RuntimeError):
        missing.start(origin_ns=0, on_audio=lambda *a: None, on_event=lambda e: None)
    # The factory keeps the default reachable when no device is chosen.
    assert mac_meeting_mic(CaptureSelection())._fallback is True
    assert mac_meeting_mic(CaptureSelection(preferred_id="macos-input-abc"))._fallback is False
