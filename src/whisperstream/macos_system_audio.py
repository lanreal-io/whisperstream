"""macOS meeting computer audio: Core Audio process tap through the native worker.

The native ``whisperstream-macos-stt-worker`` executable has a
``--system-audio-capture`` mode (``native/macos-stt-worker/swift/
WhisperstreamSystemAudioTap.swift``). It creates a private, listen-only mono
process tap of every process's output (macOS 14.2+) and streams float32 samples
with their host time at the rate its header declares: the aggregate device's
nominal rate, which is the output device's rate rather than the tap format's. ``MacProcessTapClient`` adapts
that stream to the ``LoopbackClient`` contract, so the platform-neutral
``LoopbackReader`` does the rest exactly as on Windows: resampling to 16 kHz,
placing packets on the meeting clock, zero-filling gaps, and reopening on a
default-output change or a helper exit (with a discontinuity event).

Permission. macOS asks for "System Audio Recording" the first time a tap
starts; the app's Info.plist carries ``NSAudioCaptureUsageDescription``. Apple
publishes no API to read that permission, and a denied tap delivers silence
rather than an error. Status therefore uses the TCC preflight call
(``TCCAccessPreflight`` for ``kTCCServiceAudioCapture``), read-only and
best-effort: any failure reports ``unknown``. The request action starts a short
tap so macOS shows its own prompt, and the recovery action opens Privacy &
Security in System Settings.

Audio content and device identities are never logged; diagnostics carry
stages, states, counts and exception classes only.
"""

from __future__ import annotations

import ctypes
import logging
import os
import platform
import queue
import struct
import subprocess
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import IO, Any

from .permission_contract import PermissionActionStatus, PermissionState

logger = logging.getLogger(__name__)

SYSTEM_AUDIO_TAP_MINIMUM_MACOS = (14, 2)
CAPTURE_FLAG = "--system-audio-capture"

WIRE_MAGIC = b"WSA1"
WIRE_VERSION = 1
_HEADER = struct.Struct("<4sIdIQ")   # magic, version, sample rate, channels, now ns
_PACKET = struct.Struct("<IIQ")      # frames, flags, host time ns
FLAG_HOST_TIME_MISSING = 0x1
MAX_PACKET_FRAMES = 1 << 16          # far above any IO cycle; guards a corrupt stream
# Host time and perf_counter both read mach_absolute_time, so the header's
# ``now`` differs from receipt only by pipe and thread-scheduling latency,
# which must never shift the reference on the timeline. Only an offset no
# scheduling delay reaches is treated as a different clock base.
CLOCK_OFFSET_THRESHOLD_NS = 1_000_000_000
# The tap delivers every IO cycle, silence included, so a gap this long means
# the helper stalled.
TAP_STALL_TIMEOUT_S = 2.0

# Privacy & Security, "Screen & System Audio Recording". Its "System Audio
# Recording Only" list holds apps that use process taps.
SYSTEM_AUDIO_SETTINGS_URL = (
    "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
)


class SystemAudioError(RuntimeError):
    """Base class for computer-audio tap failures. Carries no content."""


class SystemAudioProtocolError(SystemAudioError):
    """The helper sent a malformed stream."""


# --------------------------------------------------------------------------- #
# Wire format
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class TapHeader:
    sample_rate: float
    channels: int
    now_ns: int


@dataclass(frozen=True, slots=True)
class TapPacket:
    data: bytes          # float32 little-endian mono samples
    frames: int
    host_ns: int | None


def _read_exact(stream: IO[bytes], size: int) -> bytes | None:
    """``size`` bytes, or ``None`` at a clean EOF before the first byte."""
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            if remaining == size:
                return None
            raise SystemAudioProtocolError("truncated system audio frame")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_header(stream: IO[bytes]) -> TapHeader:
    raw = _read_exact(stream, _HEADER.size)
    if raw is None:
        raise SystemAudioProtocolError("system audio helper closed before its header")
    magic, version, rate, channels, now_ns = _HEADER.unpack(raw)
    if magic != WIRE_MAGIC or version != WIRE_VERSION:
        raise SystemAudioProtocolError("unexpected system audio header")
    if not (8_000 <= rate <= 384_000) or channels != 1:
        raise SystemAudioProtocolError("unsupported system audio format")
    return TapHeader(float(rate), int(channels), int(now_ns))


def read_packet(stream: IO[bytes]) -> TapPacket | None:
    """Next packet, or ``None`` at EOF."""
    raw = _read_exact(stream, _PACKET.size)
    if raw is None:
        return None
    frames, flags, host_ns = _PACKET.unpack(raw)
    if frames <= 0 or frames > MAX_PACKET_FRAMES:
        raise SystemAudioProtocolError("invalid system audio packet size")
    data = _read_exact(stream, frames * 4)
    if data is None:
        raise SystemAudioProtocolError("truncated system audio packet")
    return TapPacket(data, int(frames), None if flags & FLAG_HOST_TIME_MISSING else int(host_ns))


def encode_header(sample_rate: float, now_ns: int, channels: int = 1) -> bytes:
    """Test and probe helper mirroring the Swift writer."""
    return _HEADER.pack(WIRE_MAGIC, WIRE_VERSION, float(sample_rate), channels, now_ns)


def encode_packet(samples: bytes, host_ns: int | None) -> bytes:
    frames = len(samples) // 4
    flags = FLAG_HOST_TIME_MISSING if host_ns is None else 0
    return _PACKET.pack(frames, flags, host_ns or 0) + samples


# --------------------------------------------------------------------------- #
# Support and helper location
# --------------------------------------------------------------------------- #


def runtime_macos_version() -> tuple[int, int] | None:
    raw = platform.mac_ver()[0]
    try:
        major, minor, *_rest = (int(part) for part in raw.split("."))
    except (TypeError, ValueError):
        try:
            return (int(raw), 0) if raw else None
        except ValueError:
            return None
    return major, minor


def system_audio_helper_path() -> Path:
    """The native worker that hosts the capture mode (same lookup as STT)."""
    from .macos_stt_manager import default_macos_stt_worker_path

    return default_macos_stt_worker_path()


def system_audio_tap_supported(
    *,
    system: str | None = None,
    machine: str | None = None,
    runtime_macos: tuple[int, int] | None = None,
    helper: Path | None = None,
) -> bool:
    """True on Apple Silicon macOS 14.2+ with the native helper present."""
    if (system or platform.system()) != "Darwin":
        return False
    if (machine or platform.machine()) != "arm64":
        return False
    version = runtime_macos if runtime_macos is not None else runtime_macos_version()
    if version is None or version < SYSTEM_AUDIO_TAP_MINIMUM_MACOS:
        return False
    path = helper if helper is not None else system_audio_helper_path()
    return path.is_file() and os.access(path, os.X_OK)


# --------------------------------------------------------------------------- #
# LoopbackClient over the helper
# --------------------------------------------------------------------------- #


PopenFactory = Callable[..., Any]

# PIDs of running capture helpers, so the silent-tap check can ignore their own
# audio IO when it asks whether anything else is playing.
_helper_pids: set[int] = set()
_helper_pids_lock = threading.Lock()


def active_helper_pids() -> frozenset[int]:
    with _helper_pids_lock:
        return frozenset(_helper_pids)


class MacProcessTapClient:
    """``LoopbackClient`` backed by one helper process.

    ``start`` launches the helper and waits for its header; packets are read on
    a daemon thread into a queue. A helper that exits, stalls or sends a bad
    frame makes ``read`` raise, so the reader reopens with a discontinuity.
    """

    def __init__(
        self,
        *,
        helper: Path | None = None,
        popen: PopenFactory = subprocess.Popen,
        clock_ns: Callable[[], int] = time.perf_counter_ns,
        start_timeout_s: float = 5.0,
        stall_timeout_s: float = TAP_STALL_TIMEOUT_S,
        route: Callable[[], Any] | None = None,
    ) -> None:
        self._route = route
        self._helper = helper
        self._popen = popen
        self._clock = clock_ns
        self._start_timeout = start_timeout_s
        self._stall_ns = int(stall_timeout_s * 1_000_000_000)
        self._process: Any = None
        self._header: TapHeader | None = None
        self._offset_ns = 0
        self._packets: queue.SimpleQueue[TapPacket | BaseException | None] = queue.SimpleQueue()
        self._ready = threading.Event()
        self._arrived = threading.Event()
        self._thread: threading.Thread | None = None
        self._ended = False
        self._last_packet_ns = 0

    @property
    def mix_format(self) -> Any:
        from .windows_loopback_capture import MixFormat

        if self._header is None:
            raise SystemAudioError("system audio client not started")
        return MixFormat(int(round(self._header.sample_rate)), 1, "float32", 4)

    @property
    def output_route(self) -> Any:
        """Where computer audio plays, read when the reader opens this client.

        The echo-cancellation hook reads ``output_route`` on every open, so a
        device change re-evaluates it. Values follow ``echo_cancel.OutputRoute``
        (speakers, headphones, unknown); the plain string is returned when that
        module is absent.
        """
        from .macos_audio_route import aec_route_value, mac_output_route

        try:
            value = aec_route_value(self._route() if self._route is not None else mac_output_route())
        except Exception:  # noqa: BLE001 - the route is advisory
            value = "unknown"
        try:
            from .meetings.echo_cancel import OutputRoute
        except ImportError:
            return value
        return OutputRoute(value)

    def start(self) -> None:
        helper = self._helper if self._helper is not None else system_audio_helper_path()
        try:
            self._process = self._popen(
                [str(helper), CAPTURE_FLAG],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
        except OSError as exc:
            raise SystemAudioError("system audio helper could not start") from exc
        pid = getattr(self._process, "pid", None)
        if isinstance(pid, int):
            with _helper_pids_lock:
                _helper_pids.add(pid)
        self._thread = threading.Thread(target=self._read_loop, name="meeting-system-audio", daemon=True)
        self._thread.start()
        if not self._ready.wait(self._start_timeout) or self._header is None:
            stage = self._failure_stage()
            self.close()
            logger.warning("meeting system audio start failed stage=%s", stage)
            raise SystemAudioError("system audio helper did not start")
        self._last_packet_ns = self._clock()

    def _read_loop(self) -> None:
        stdout = self._process.stdout
        try:
            header = read_header(stdout)
            received_ns = self._clock()
            offset = received_ns - header.now_ns
            # Beyond any scheduling delay the clocks differ: translate.
            self._offset_ns = offset if abs(offset) > CLOCK_OFFSET_THRESHOLD_NS else 0
            if self._offset_ns:
                logger.info("meeting system audio clock offset applied")
            self._header = header
            self._ready.set()
            while True:
                packet = read_packet(stdout)
                if packet is None:
                    self._packets.put(None)
                    return
                self._packets.put(packet)
                self._arrived.set()
        except BaseException as exc:  # noqa: BLE001 - handed to read()
            self._packets.put(exc)
        finally:
            self._ready.set()
            self._arrived.set()

    def _failure_stage(self) -> str:
        """The helper's fixed ``stage=`` token, or a generic one. Content-free."""
        process = self._process
        if process is None or process.poll() is None or process.stderr is None:
            return "timeout"
        try:
            line = process.stderr.read(256).decode("ascii", errors="replace")
        except Exception:  # noqa: BLE001
            return "exited"
        for token in line.split():
            if token.startswith("stage="):
                stage = token[6:]
                return stage if stage.replace("_", "").isalnum() and len(stage) <= 32 else "exited"
        return "exited"

    def wait(self, timeout_ms: int) -> bool:
        fired = self._arrived.wait(max(0, timeout_ms) / 1000)
        self._arrived.clear()
        return fired

    def read(self) -> Iterable[Any]:
        from .windows_loopback_capture import LoopbackInvalidatedError, Packet

        packets: list[Any] = []
        while True:
            try:
                item = self._packets.get_nowait()
            except queue.Empty:
                break
            if item is None or isinstance(item, BaseException):
                self._ended = True
                break
            host = None if item.host_ns is None else item.host_ns + self._offset_ns
            packets.append(Packet(item.data, item.frames, host, 0))
        now = self._clock()
        if packets:
            self._last_packet_ns = now
            return packets
        if self._ended:
            logger.warning("meeting system audio helper ended stage=%s", self._failure_stage())
            raise LoopbackInvalidatedError("system audio helper ended")
        if now - self._last_packet_ns > self._stall_ns:
            # A running tap delivers every IO cycle, even silence.
            raise LoopbackInvalidatedError("system audio helper stalled")
        return packets

    def close(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        pid = getattr(process, "pid", None)
        with _helper_pids_lock:
            _helper_pids.discard(pid)  # type: ignore[arg-type]
        try:
            if process.stdin is not None:
                process.stdin.close()  # EOF asks the helper to stop and clean up
        except Exception:  # noqa: BLE001
            pass
        try:
            process.wait(timeout=2.0)
        except Exception:  # noqa: BLE001
            process.kill()
            try:
                process.wait(timeout=2.0)
            except Exception:  # noqa: BLE001
                logger.warning("meeting system audio helper did not exit")
        for pipe in (process.stdout, process.stderr):
            try:
                if pipe is not None:
                    pipe.close()
            except Exception:  # noqa: BLE001
                pass


# --------------------------------------------------------------------------- #
# Permission: status (passive) and actions (explicit)
# --------------------------------------------------------------------------- #

_TCC_FRAMEWORK = "/System/Library/PrivateFrameworks/TCC.framework/Versions/A/TCC"
_TCC_SERVICE = b"kTCCServiceAudioCapture"
_TCC_PREFLIGHT_STATES = {
    0: PermissionState.GRANTED,
    1: PermissionState.DENIED,
    2: PermissionState.NOT_DETERMINED,
}


def _tcc_preflight() -> int:
    """Raw ``TCCAccessPreflight`` result. Read-only: never prompts."""
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    tcc = ctypes.CDLL(_TCC_FRAMEWORK)
    cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    cf.CFStringCreateWithCString.restype = ctypes.c_void_p
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    cf.CFRelease.restype = None
    tcc.TCCAccessPreflight.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    tcc.TCCAccessPreflight.restype = ctypes.c_long
    service = cf.CFStringCreateWithCString(None, _TCC_SERVICE, 0x08000100)
    if not service:
        raise SystemAudioError("service string unavailable")
    try:
        return int(tcc.TCCAccessPreflight(service, None))
    finally:
        cf.CFRelease(service)


def map_preflight(raw: object) -> PermissionState:
    if type(raw) is not int:  # noqa: E721 - bool is not a native result
        return PermissionState.UNKNOWN
    return _TCC_PREFLIGHT_STATES.get(raw, PermissionState.UNKNOWN)


def system_audio_permission_state(
    *,
    system: str | None = None,
    runtime_macos: tuple[int, int] | None = None,
    preflight: Callable[[], int] = _tcc_preflight,
) -> PermissionState:
    """Passive status of the System Audio Recording permission."""
    if (system or platform.system()) != "Darwin":
        return PermissionState.NOT_REQUIRED
    version = runtime_macos if runtime_macos is not None else runtime_macos_version()
    if version is None or version < SYSTEM_AUDIO_TAP_MINIMUM_MACOS:
        return PermissionState.UNSUPPORTED
    try:
        return map_preflight(preflight())
    except Exception as exc:  # noqa: BLE001 - status is best effort
        logger.debug("meeting system audio preflight failed error_type=%s", type(exc).__name__)
        return PermissionState.UNKNOWN


class SystemAudioAction(str, Enum):
    REQUEST = "request"
    OPEN_SETTINGS = "open-settings"


@dataclass(frozen=True, slots=True)
class SystemAudioActionOutcome:
    """Content-free result, shaped like ``PermissionActionOutcome``."""

    action: SystemAudioAction
    status: PermissionActionStatus
    before: PermissionState
    after: PermissionState
    failure: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "kind": "system-audio",
            "action": self.action.value,
            "status": self.status.value,
            "before": self.before.value,
            "after": self.after.value,
            "failure": self.failure,
        }


_request_lock = threading.Lock()


def request_system_audio_access(
    *,
    state: Callable[[], PermissionState] = system_audio_permission_state,
    supported: Callable[[], bool] = system_audio_tap_supported,
    client_factory: Callable[[], Any] = MacProcessTapClient,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    timeout_s: float = 60.0,
    unknown_hold_s: float = 3.0,
    poll_s: float = 0.25,
) -> SystemAudioActionOutcome:
    """Show the macOS prompt by starting a short tap; call only on a user action.

    While the answer is pending the tap runs; it stops as soon as status leaves
    ``not-determined`` (or after ``unknown_hold_s`` when status is unreadable).
    Audio from this probe is discarded.
    """
    action = SystemAudioAction.REQUEST
    before = state()
    if before in (PermissionState.GRANTED, PermissionState.DENIED, PermissionState.RESTRICTED):
        return SystemAudioActionOutcome(action, PermissionActionStatus.UNCHANGED, before, before)
    if before in (PermissionState.NOT_REQUIRED, PermissionState.UNSUPPORTED) or not supported():
        return SystemAudioActionOutcome(
            action, PermissionActionStatus.UNSUPPORTED, before, before, "not-requestable"
        )
    if not _request_lock.acquire(blocking=False):
        return SystemAudioActionOutcome(action, PermissionActionStatus.UNCHANGED, before, before)
    try:
        client = client_factory()
        try:
            client.start()
        except Exception as exc:  # noqa: BLE001 - content-free failure
            logger.warning("meeting system audio request failed error_type=%s", type(exc).__name__)
            return SystemAudioActionOutcome(
                action, PermissionActionStatus.FAILED, before, state(), "native-error"
            )
        try:
            deadline = clock() + (timeout_s if before is PermissionState.NOT_DETERMINED else unknown_hold_s)
            after = before
            while clock() < deadline:
                try:
                    client.read()  # discard probe audio; keeps the pipe drained
                except Exception:  # noqa: BLE001
                    break
                after = state()
                if before is PermissionState.NOT_DETERMINED and after is not PermissionState.NOT_DETERMINED:
                    break
                sleep(poll_s)
        finally:
            client.close()
        after = state()
    finally:
        _request_lock.release()
    if after is PermissionState.GRANTED:
        status = PermissionActionStatus.COMPLETED
    elif after is PermissionState.DENIED:
        status = PermissionActionStatus.DECLINED
    else:
        status = PermissionActionStatus.UNCHANGED
    logger.info("meeting system audio request finished status=%s", status.value)
    return SystemAudioActionOutcome(action, status, before, after)


def open_system_audio_settings(
    *,
    state: Callable[[], PermissionState] = system_audio_permission_state,
    run: Callable[..., Any] = subprocess.run,
    system: str | None = None,
) -> SystemAudioActionOutcome:
    """Open Privacy & Security at Screen & System Audio Recording."""
    action = SystemAudioAction.OPEN_SETTINGS
    before = state()
    if (system or platform.system()) != "Darwin" or before in (
        PermissionState.NOT_REQUIRED, PermissionState.UNSUPPORTED
    ):
        return SystemAudioActionOutcome(
            action, PermissionActionStatus.UNSUPPORTED, before, before, "recovery-unavailable"
        )
    try:
        result = run(["/usr/bin/open", SYSTEM_AUDIO_SETTINGS_URL], timeout=10, check=False,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as exc:  # noqa: BLE001
        logger.warning("meeting system audio settings failed error_type=%s", type(exc).__name__)
        return SystemAudioActionOutcome(
            action, PermissionActionStatus.FAILED, before, before, "native-error"
        )
    if getattr(result, "returncode", 1) != 0:
        return SystemAudioActionOutcome(
            action, PermissionActionStatus.FAILED, before, before, "recovery-unavailable"
        )
    return SystemAudioActionOutcome(action, PermissionActionStatus.COMPLETED, before, state())


__all__ = [
    "CAPTURE_FLAG",
    "MacProcessTapClient",
    "SYSTEM_AUDIO_SETTINGS_URL",
    "SYSTEM_AUDIO_TAP_MINIMUM_MACOS",
    "SystemAudioAction",
    "SystemAudioActionOutcome",
    "SystemAudioError",
    "SystemAudioProtocolError",
    "TapHeader",
    "TapPacket",
    "active_helper_pids",
    "encode_header",
    "encode_packet",
    "map_preflight",
    "open_system_audio_settings",
    "read_header",
    "read_packet",
    "request_system_audio_access",
    "runtime_macos_version",
    "system_audio_permission_state",
    "system_audio_tap_supported",
]
