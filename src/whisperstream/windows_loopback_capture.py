"""Windows WASAPI loopback reader for meeting computer audio.

Captures what the default render endpoint plays (shared-mode ``IAudioClient``
with the loopback flag), converts it to float32 mono 16 kHz and emits one
continuous timeline. Loopback delivers no packets while nothing plays, so the
timeline comes from the stream clock (packet QPC positions and the reader's
clock), never from packet counts: silence is zero-filled. A change of default
output device, or an invalidated endpoint, reopens the stream on the new
default and reports a discontinuity at the output sample where it happened.
Each opened endpoint also reports its output route (speakers or headphones,
from the endpoint form factor and bus) so meeting echo cancellation can skip
headphones and re-evaluate on every device change.
``running_output_route`` widens that to every playing output: the default
endpoint plus each active render endpoint with an active audio session from
another process (``IAudioSessionManager2``), because a call app can play on a
device that is not the default. The meeting session polls it.

The format conversion, resampler, timeline and reopen logic are pure and
platform-neutral. Only ``_WasapiLoopbackClient`` and ``_DefaultRenderWatch``
touch COM, behind the guarded Windows imports below.

Audio content and device identities are never logged; diagnostics carry only
states, counts, rates and exception classes.
"""

from __future__ import annotations

import ctypes
import logging
import math
import sys
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Any, Literal, Protocol

import numpy as np

from .meetings.echo_cancel import OutputRoute, combine_output_routes

logger = logging.getLogger(__name__)

try:
    if sys.platform != "win32":
        raise ImportError("WASAPI loopback is Windows-only")
    import comtypes
    from comtypes import COMMETHOD, GUID, COMObject, IUnknown
    from ctypes import HRESULT, POINTER, c_uint32, c_uint64
    from ctypes.wintypes import BYTE, DWORD, WORD
    from pycaw.api.audioclient import IAudioClient
    from pycaw.api.audioclient.depend import WAVEFORMATEX
    from pycaw.api.audiopolicy import IAudioSessionControl2, IAudioSessionManager2
    from pycaw.api.mmdeviceapi import IMMDeviceEnumerator, IMMNotificationClient
    from pycaw.api.mmdeviceapi.depend.structures import PROPERTYKEY
    from pycaw.constants import CLSID_MMDeviceEnumerator

    _WINDOWS_LOOPBACK_AVAILABLE = True
except Exception:  # pragma: no cover - exercised on non-Windows hosts
    comtypes = None  # type: ignore[assignment]
    _WINDOWS_LOOPBACK_AVAILABLE = False


OUTPUT_SAMPLE_RATE = 16_000

WAVE_FORMAT_PCM = 0x0001
WAVE_FORMAT_IEEE_FLOAT = 0x0003
WAVE_FORMAT_EXTENSIBLE = 0xFFFE
KSDATAFORMAT_SUBTYPE_PCM = "{00000001-0000-0010-8000-00AA00389B71}"
KSDATAFORMAT_SUBTYPE_IEEE_FLOAT = "{00000003-0000-0010-8000-00AA00389B71}"

AUDCLNT_BUFFERFLAGS_DATA_DISCONTINUITY = 0x1
AUDCLNT_BUFFERFLAGS_SILENT = 0x2
AUDCLNT_BUFFERFLAGS_TIMESTAMP_ERROR = 0x4

_AUDCLNT_SHAREMODE_SHARED = 0
_AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
_AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x00040000
_BUFFER_DURATION_100NS = 2_000_000  # 200 ms shared-mode buffer
_E_RENDER = 0
_E_CONSOLE = 0
_CLSCTX_ALL = 0x17
_COINIT_MULTITHREADED = 0x0
_WAIT_OBJECT_0 = 0
_STGM_READ = 0
_DEVICE_STATE_ACTIVE = 0x1
_AUDIO_SESSION_STATE_ACTIVE = 1
# PKEY_AudioEndpoint_FormFactor (mmdeviceapi.h), an EndpointFormFactor value.
_PKEY_FORM_FACTOR = ("{1DA5D803-D492-4EDD-8C23-E0C0FFEE7F0E}", 0)
# PKEY_Device_EnumeratorName: the bus, e.g. "USB", "HDAUDIO", "BTHENUM".
_PKEY_ENUMERATOR_NAME = ("{A45C254E-DF1C-4EFD-8020-67D146A850E0}", 24)

_NS = 1_000_000_000

SampleFormat = Literal["float32", "int16", "int24", "int32"]


# --------------------------------------------------------------------------- #
# Typed errors and events
# --------------------------------------------------------------------------- #


class LoopbackError(RuntimeError):
    """Base class for loopback capture failures. Carries no content."""


class LoopbackUnavailableError(LoopbackError):
    """No usable render endpoint, unsupported format, or not Windows."""


class LoopbackInvalidatedError(LoopbackError):
    """The open endpoint stream stopped working and must be reopened."""


class LoopbackEventKind(str, Enum):
    DISCONTINUITY = "discontinuity"  # stream reopened; audio before/after is not continuous
    UNAVAILABLE = "unavailable"      # reopen failed; zero-filling and retrying
    RECOVERED = "recovered"          # a retry opened the endpoint again
    ROUTE = "route"                  # an endpoint opened; ``route`` says where it plays


@dataclass(frozen=True, slots=True)
class LoopbackEvent:
    kind: LoopbackEventKind
    sample: int  # output (16 kHz) sample index on the reader timeline
    route: OutputRoute | None = None  # set for ROUTE events


# EndpointFormFactor values (mmdeviceapi.h).
_FF_HEADPHONES = 3
_FORM_FACTOR_ROUTES = {
    1: OutputRoute.SPEAKERS,    # Speakers
    2: OutputRoute.SPEAKERS,    # LineLevel: usually external speakers
    5: OutputRoute.HEADPHONES,  # Headset (USB or Bluetooth hands-free)
    6: OutputRoute.HEADPHONES,  # Handset, held to the ear
    8: OutputRoute.SPEAKERS,    # SPDIF: an external receiver
    9: OutputRoute.SPEAKERS,    # DigitalAudioDisplayDevice: HDMI/DisplayPort monitor or TV
}


def output_route_from_endpoint(form_factor: int | None, enumerator: str | None = None) -> OutputRoute:
    """Classify a render endpoint for the echo-cancellation skip.

    Headset and Handset endpoints are worn. A Headphones endpoint is trusted
    only on Bluetooth (A2DP headphones): a wired jack or USB-C to 3.5 mm
    adapter reports Headphones whatever is plugged in, and on the development
    machine such an adapter fed speakers the microphone clearly heard. Those
    stay ``UNKNOWN`` so echo cancellation runs (harmless without echo).
    """
    if form_factor is None:
        return OutputRoute.UNKNOWN
    if int(form_factor) == _FF_HEADPHONES:
        bluetooth = (enumerator or "").strip().upper().startswith("BTH")
        return OutputRoute.HEADPHONES if bluetooth else OutputRoute.UNKNOWN
    return _FORM_FACTOR_ROUTES.get(int(form_factor), OutputRoute.UNKNOWN)


def running_output_route(
    read: Callable[[], tuple[OutputRoute, list[OutputRoute]]] | None = None,
) -> OutputRoute:
    """Route over every playing output: the default endpoint and each endpoint
    with an active session from another process. ``UNKNOWN`` when unreadable.

    ``read`` returns ``(default_route, active_endpoint_routes)``; it defaults to
    the COM reader and is injectable for tests.
    """
    try:
        default, active = (read or _read_running_routes)()
    except Exception as exc:  # noqa: BLE001 - the route is advisory
        logger.info("meeting loopback running routes unavailable error_type=%s", type(exc).__name__)
        return OutputRoute.UNKNOWN
    return combine_output_routes([default, *active])


@dataclass(frozen=True, slots=True)
class MixFormat:
    sample_rate: int
    channels: int
    sample_format: SampleFormat
    block_align: int


@dataclass(frozen=True, slots=True)
class Packet:
    """One captured packet. ``qpc_ns`` is the capture time on the QPC clock."""

    data: bytes
    frames: int
    qpc_ns: int | None
    flags: int


class LoopbackClient(Protocol):
    @property
    def mix_format(self) -> MixFormat: ...

    def start(self) -> None: ...

    def wait(self, timeout_ms: int) -> bool: ...

    def read(self) -> Iterable[Packet]: ...

    def close(self) -> None: ...


class DeviceWatch(Protocol):
    def consume(self) -> bool: ...

    def close(self) -> None: ...


def loopback_capture_available() -> bool:
    """True when this host can attempt WASAPI loopback capture."""
    return sys.platform == "win32" and _WINDOWS_LOOPBACK_AVAILABLE


# --------------------------------------------------------------------------- #
# Format conversion
# --------------------------------------------------------------------------- #


def parse_mix_format(
    *,
    tag: int,
    channels: int,
    rate: int,
    bits: int,
    block_align: int,
    subformat: str | None = None,
) -> MixFormat:
    """Map a WAVEFORMATEX(TENSIBLE) description to a supported ``MixFormat``."""
    if channels <= 0 or rate <= 0 or block_align <= 0:
        raise LoopbackUnavailableError("invalid mix format")
    if tag == WAVE_FORMAT_EXTENSIBLE:
        sub = (subformat or "").upper()
        if sub == KSDATAFORMAT_SUBTYPE_IEEE_FLOAT:
            tag = WAVE_FORMAT_IEEE_FLOAT
        elif sub == KSDATAFORMAT_SUBTYPE_PCM:
            tag = WAVE_FORMAT_PCM
        else:
            raise LoopbackUnavailableError("unsupported mix subformat")
    container_bits = block_align * 8 // channels
    if tag == WAVE_FORMAT_IEEE_FLOAT and container_bits == 32:
        sample_format: SampleFormat = "float32"
    elif tag == WAVE_FORMAT_PCM and container_bits in (16, 24, 32) and bits >= 16:
        sample_format = {16: "int16", 24: "int24", 32: "int32"}[container_bits]  # type: ignore[assignment]
    else:
        raise LoopbackUnavailableError("unsupported mix format")
    return MixFormat(rate, channels, sample_format, block_align)


def downmix_to_mono(raw: bytes, fmt: MixFormat) -> np.ndarray:
    """Convert interleaved device frames to float32 mono in [-1, 1]."""
    frames = len(raw) // fmt.block_align
    if frames == 0:
        return np.zeros(0, dtype=np.float32)
    raw = raw[: frames * fmt.block_align]
    if fmt.sample_format == "float32":
        data = np.frombuffer(raw, dtype="<f4").astype(np.float32)
    elif fmt.sample_format == "int16":
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif fmt.sample_format == "int32":
        data = (np.frombuffer(raw, dtype="<i4").astype(np.float64) / 2_147_483_648.0).astype(
            np.float32
        )
    else:  # packed 24-bit little endian
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        ints = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        ints = np.where(ints & 0x800000, ints - 0x1000000, ints)
        data = ints.astype(np.float32) / 8_388_608.0
    data = data.reshape(frames, fmt.channels)
    if fmt.channels == 1:
        return np.ascontiguousarray(data[:, 0], dtype=np.float32)
    return np.mean(data, axis=1, dtype=np.float32)


# --------------------------------------------------------------------------- #
# Streaming resampler
# --------------------------------------------------------------------------- #


class StreamResampler:
    """Stateful windowed-sinc resampler with exact rational positioning.

    Output sample ``k`` is centred on input position ``k * in_rate / out_rate``
    computed in integers, so long streams never drift. Downsampling scales the
    kernel to low-pass below the output Nyquist frequency.
    """

    def __init__(self, in_rate: int, out_rate: int = OUTPUT_SAMPLE_RATE, half_taps: int = 16) -> None:
        if in_rate <= 0 or out_rate <= 0:
            raise ValueError("sample rates must be positive")
        g = math.gcd(in_rate, out_rate)
        self._up = out_rate // g
        self._down = in_rate // g
        self._identity = in_rate == out_rate
        self.emitted = 0
        self._real_in = 0
        if self._identity:
            return
        ratio = min(1.0, out_rate / in_rate)
        self._w = int(math.ceil(half_taps / ratio))
        cutoff = 0.9 * ratio
        offsets = np.arange(-self._w + 1, self._w + 1, dtype=np.float64)
        table = np.empty((self._up, offsets.size), dtype=np.float64)
        for phase in range(self._up):
            x = offsets - phase / self._up
            window = 0.42 + 0.5 * np.cos(np.pi * x / self._w) + 0.08 * np.cos(2 * np.pi * x / self._w)
            window[np.abs(x) >= self._w] = 0.0
            h = cutoff * np.sinc(cutoff * x) * window
            table[phase] = h / h.sum()
        self._table = table.astype(np.float32)
        self._offsets = np.arange(-self._w + 1, self._w + 1, dtype=np.int64)
        # Input history; buf[0] is global input index ``_buf_start``. Leading
        # zeros stand in for the samples before the stream began.
        self._buf = np.zeros(self._w, dtype=np.float32)
        self._buf_start = -self._w

    def _target_total(self) -> int:
        return (self._real_in * self._up + self._down // 2) // self._down

    def _emit(self, available_end: int, limit: int) -> np.ndarray:
        # Outputs k whose kernel ends at or before ``available_end`` (exclusive).
        last_base = available_end - 1 - self._w
        if last_base < 0:
            return np.zeros(0, dtype=np.float32)
        k_end = min((last_base * self._up) // self._down + 1, limit)
        while k_end > self.emitted and (((k_end - 1) * self._down) // self._up) > last_base:
            k_end -= 1
        if k_end <= self.emitted:
            return np.zeros(0, dtype=np.float32)
        ks = np.arange(self.emitted, k_end, dtype=np.int64)
        num = ks * self._down
        bases = num // self._up
        phases = num % self._up
        idx = bases[:, None] + self._offsets[None, :] - self._buf_start
        out = np.einsum("ij,ij->i", self._buf[idx], self._table[phases]).astype(np.float32)
        self.emitted = k_end
        keep_from = (self.emitted * self._down) // self._up - self._w + 1
        drop = keep_from - self._buf_start
        if drop > 0:
            self._buf = self._buf[drop:]
            self._buf_start += drop
        return out

    def process(self, samples: np.ndarray) -> np.ndarray:
        samples = np.asarray(samples, dtype=np.float32).reshape(-1)
        if self._identity:
            self.emitted += samples.size
            self._real_in += samples.size
            return samples.copy()
        if samples.size == 0:
            return np.zeros(0, dtype=np.float32)
        self._real_in += samples.size
        self._buf = np.concatenate([self._buf, samples])
        return self._emit(self._buf_start + self._buf.size, self._target_total())

    def flush(self) -> np.ndarray:
        """Emit the tail so total output matches the input duration."""
        if self._identity:
            return np.zeros(0, dtype=np.float32)
        pad = self._w + self._down // self._up + 2
        self._buf = np.concatenate([self._buf, np.zeros(pad, dtype=np.float32)])
        return self._emit(self._buf_start + self._buf.size, self._target_total())


# --------------------------------------------------------------------------- #
# Stream-clock timeline
# --------------------------------------------------------------------------- #


class LoopbackTimeline:
    """Place packets on the stream clock, zero-filling silence in input frames.

    ``position`` is a packet's first frame on the epoch clock. Differences
    within ``tolerance_frames`` are jitter and left alone; a later packet gets
    a zero gap before it and an earlier one is trimmed where it overlaps audio
    already emitted. ``idle`` fills silence up to ``now - idle_margin``.
    ``fills`` and ``trims`` count those corrections: a steady stream of fills
    means the stream delivers fewer frames than its declared rate (a Mac tap
    declaring 48 kHz on a 44.1 kHz output did this), trims the reverse.
    """

    def __init__(self, *, tolerance_frames: int, idle_margin_frames: int) -> None:
        self.written = 0
        self.fills = 0
        self.trims = 0
        self._tolerance = max(0, int(tolerance_frames))
        self._margin = max(0, int(idle_margin_frames))

    def packet(
        self, data: np.ndarray, *, position: int | None, silent: bool = False
    ) -> list[np.ndarray]:
        data = np.asarray(data, dtype=np.float32).reshape(-1)
        if silent:
            data = np.zeros(data.size, dtype=np.float32)
        pieces: list[np.ndarray] = []
        if position is not None:
            delta = int(position) - self.written
            if delta > self._tolerance:
                pieces.append(np.zeros(delta, dtype=np.float32))
                self.written += delta
                self.fills += 1
            elif delta < -self._tolerance:
                data = data[-delta:]
                self.trims += 1
        if data.size:
            pieces.append(data)
            self.written += data.size
        return pieces

    def idle(self, *, now_position: int, margin: bool = True) -> list[np.ndarray]:
        target = int(now_position) - (self._margin if margin else 0)
        if target <= self.written:
            return []
        gap = target - self.written
        self.written = target
        return [np.zeros(gap, dtype=np.float32)]


# --------------------------------------------------------------------------- #
# Reader
# --------------------------------------------------------------------------- #


class _Epoch:
    """One open stream: client, format, resampler and timeline."""

    def __init__(
        self, client: LoopbackClient, origin_ns: int, start_out: int, tolerance_s: float, margin_s: float
    ) -> None:
        self.client = client
        self.format = client.mix_format
        self.origin_ns = origin_ns
        self.start_out = start_out
        rate = self.format.sample_rate
        self.resampler = StreamResampler(rate, OUTPUT_SAMPLE_RATE)
        self.timeline = LoopbackTimeline(
            tolerance_frames=int(tolerance_s * rate), idle_margin_frames=int(margin_s * rate)
        )

    def in_position(self, ns: int) -> int:
        return (ns - self.origin_ns) * self.format.sample_rate // _NS


class LoopbackReader:
    """Continuous 16 kHz mono loopback timeline with reopen and degradation.

    ``on_audio(block, start_sample)`` receives contiguous blocks; the first
    starts at sample 0, which is ``origin_ns`` on the session clock. Callbacks
    run on the reader thread (``start``) or the caller's thread (``begin`` /
    ``step`` / ``end``, used by tests).
    """

    def __init__(
        self,
        *,
        on_audio: Callable[[np.ndarray, int], None],
        on_event: Callable[[LoopbackEvent], None] | None = None,
        client_factory: Callable[[], LoopbackClient] | None = None,
        device_watch_factory: Callable[[], DeviceWatch | None] | None = None,
        clock_ns: Callable[[], int] = time.perf_counter_ns,
        origin_ns: int | None = None,
        wait_ms: int = 20,
        idle_margin_s: float = 0.2,
        tolerance_s: float = 0.05,
        retry_s: float = 2.0,
    ) -> None:
        self._on_audio = on_audio
        self._on_event = on_event
        self._client_factory = client_factory or _WasapiLoopbackClient
        self._watch_factory = device_watch_factory or _DefaultRenderWatch
        self._clock = clock_ns
        self._origin_ns = origin_ns
        self._wait_ms = wait_ms
        self._margin_s = idle_margin_s
        self._tolerance_s = tolerance_s
        self._retry_ns = int(retry_s * _NS)
        self._epoch: _Epoch | None = None
        self._watch: DeviceWatch | None = None
        self._out_written = 0
        self._next_retry_ns = 0
        self._degraded = False
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._start_error: BaseException | None = None

    # -- timeline helpers -------------------------------------------------- #

    @property
    def samples_written(self) -> int:
        return self._out_written

    @property
    def degraded(self) -> bool:
        return self._degraded

    def _out_position(self, ns: int) -> int:
        assert self._origin_ns is not None
        return max(0, (ns - self._origin_ns) * OUTPUT_SAMPLE_RATE // _NS)

    def _emit(self, block: np.ndarray) -> None:
        if block.size == 0:
            return
        start = self._out_written
        self._out_written += block.size
        self._on_audio(block, start)

    def _emit_zeros_to(self, target: int) -> None:
        if target > self._out_written:
            self._emit(np.zeros(target - self._out_written, dtype=np.float32))

    def _event(self, kind: LoopbackEventKind, sample: int, route: OutputRoute | None = None) -> None:
        if route is None:
            logger.info("meeting loopback event kind=%s", kind.value)
        else:
            logger.info("meeting loopback event kind=%s route=%s", kind.value, route.value)
        if self._on_event is not None:
            try:
                self._on_event(LoopbackEvent(kind, sample, route))
            except Exception as exc:
                logger.warning("meeting loopback event callback failed error_type=%s", type(exc).__name__)

    # -- epochs ------------------------------------------------------------ #

    def _open_epoch(self, now_ns: int) -> None:
        try:
            client = self._client_factory()
        except LoopbackError:
            raise
        except Exception as exc:
            raise LoopbackUnavailableError("loopback open failed") from exc
        try:
            client.start()
        except Exception as exc:
            try:
                client.close()
            except Exception:
                pass
            raise LoopbackUnavailableError("loopback start failed") from exc
        start_out = max(self._out_written, self._out_position(now_ns))
        self._emit_zeros_to(start_out)
        assert self._origin_ns is not None
        epoch_origin = self._origin_ns + start_out * _NS // OUTPUT_SAMPLE_RATE
        self._epoch = _Epoch(client, epoch_origin, start_out, self._tolerance_s, self._margin_s)
        fmt = self._epoch.format
        logger.info(
            "meeting loopback opened sample_rate=%d channels=%d format=%s",
            fmt.sample_rate, fmt.channels, fmt.sample_format,
        )
        # Only clients that classify their endpoint report a route (the WASAPI
        # client does; other platforms' clients report it through their source).
        route = getattr(client, "output_route", None)
        if isinstance(route, OutputRoute):
            self._event(LoopbackEventKind.ROUTE, start_out, route)

    def _feed(self, epoch: _Epoch, pieces: list[np.ndarray]) -> None:
        for piece in pieces:
            self._emit(epoch.resampler.process(piece))

    def _ingest_packets(self, epoch: _Epoch, packets: Iterable[Packet]) -> None:
        fmt = epoch.format
        for packet in packets:
            mono = downmix_to_mono(packet.data, fmt)[: packet.frames]
            position = epoch.in_position(packet.qpc_ns) if packet.qpc_ns is not None else None
            silent = bool(packet.flags & AUDCLNT_BUFFERFLAGS_SILENT)
            self._feed(epoch, epoch.timeline.packet(mono, position=position, silent=silent))

    def _close_epoch(self, now_ns: int, *, drain: bool) -> None:
        epoch, self._epoch = self._epoch, None
        if epoch is None:
            return
        if drain:
            try:
                self._ingest_packets(epoch, epoch.client.read())
            except Exception:
                pass
        self._feed(epoch, epoch.timeline.idle(now_position=epoch.in_position(now_ns), margin=False))
        self._emit(epoch.resampler.flush())
        logger.info(
            "meeting loopback timing fills=%d trims=%d", epoch.timeline.fills, epoch.timeline.trims
        )
        try:
            epoch.client.close()
        except Exception as exc:
            logger.warning("meeting loopback close failed error_type=%s", type(exc).__name__)

    def _reopen(self, now_ns: int, *, drain: bool) -> None:
        self._close_epoch(now_ns, drain=drain)
        self._event(LoopbackEventKind.DISCONTINUITY, self._out_written)
        try:
            self._open_epoch(now_ns)
        except LoopbackError as exc:
            logger.warning("meeting loopback reopen failed error_type=%s", type(exc).__name__)
            self._degraded = True
            self._next_retry_ns = now_ns + self._retry_ns
            self._event(LoopbackEventKind.UNAVAILABLE, self._out_written)

    # -- stepping API (thread-agnostic) ------------------------------------ #

    def begin(self) -> None:
        """Open the default render endpoint. Raises ``LoopbackUnavailableError``."""
        now = self._clock()
        if self._origin_ns is None:
            self._origin_ns = now
        try:
            self._watch = self._watch_factory()
        except Exception as exc:
            # Without the watch, a default-device switch is only noticed if the
            # old endpoint is invalidated; capture itself still works.
            logger.warning("meeting loopback device watch failed error_type=%s", type(exc).__name__)
            self._watch = None
        try:
            self._open_epoch(now)
        except LoopbackError:
            self._close_watch()
            raise

    def step(self) -> None:
        now = self._clock()
        if self._epoch is None:
            assert self._origin_ns is not None
            margin = int(self._margin_s * OUTPUT_SAMPLE_RATE)
            self._emit_zeros_to(self._out_position(now) - margin)
            if now >= self._next_retry_ns:
                try:
                    self._open_epoch(now)
                except LoopbackError:
                    self._next_retry_ns = now + self._retry_ns
                    return
                self._degraded = False
                self._event(LoopbackEventKind.RECOVERED, self._epoch.start_out)  # type: ignore[union-attr]
            return
        if self._watch is not None:
            try:
                changed = self._watch.consume()
            except Exception:
                changed = False
            if changed:
                self._reopen(now, drain=True)
                if self._epoch is None:
                    return
        epoch = self._epoch
        try:
            epoch.client.wait(self._wait_ms)
            packets = list(epoch.client.read())
        except Exception as exc:
            logger.warning("meeting loopback read failed error_type=%s", type(exc).__name__)
            self._reopen(self._clock(), drain=False)
            return
        self._ingest_packets(epoch, packets)
        now = self._clock()
        self._feed(epoch, epoch.timeline.idle(now_position=epoch.in_position(now)))

    def end(self) -> None:
        """Drain, fill to now, flush and close everything."""
        now = self._clock()
        if self._epoch is not None:
            self._close_epoch(now, drain=True)
        else:
            self._emit_zeros_to(self._out_position(now) if self._origin_ns is not None else 0)
        self._close_watch()

    def _close_watch(self) -> None:
        watch, self._watch = self._watch, None
        if watch is not None:
            try:
                watch.close()
            except Exception as exc:
                logger.warning("meeting loopback watch close failed error_type=%s", type(exc).__name__)

    # -- thread API -------------------------------------------------------- #

    def start(self, timeout_s: float = 5.0) -> None:
        """Start the COM reader thread; raise if the endpoint cannot open."""
        if self._thread is not None:
            raise RuntimeError("loopback reader already started")
        self._thread = threading.Thread(target=self._run, name="meeting-loopback", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout_s):
            self._stop.set()
            raise LoopbackUnavailableError("loopback start timed out")
        if self._start_error is not None:
            self._thread.join(timeout_s)
            raise self._start_error

    def stop(self, timeout_s: float = 5.0) -> bool:
        """Stop and join the reader thread. Returns False if it did not exit."""
        self._stop.set()
        thread = self._thread
        if thread is None:
            return True
        thread.join(timeout_s)
        return not thread.is_alive()

    def _run(self) -> None:
        com = comtypes is not None
        if com:
            comtypes.CoInitializeEx(_COINIT_MULTITHREADED)
        try:
            try:
                self.begin()
            except BaseException as exc:  # noqa: BLE001 - handed to start()
                self._start_error = exc
                self._ready.set()
                return
            self._ready.set()
            try:
                while not self._stop.is_set():
                    self.step()
            except Exception as exc:
                logger.error("meeting loopback loop failed error_type=%s", type(exc).__name__)
                self._degraded = True
                self._event(LoopbackEventKind.UNAVAILABLE, self._out_written)
            finally:
                self.end()
        finally:
            if com:
                comtypes.CoUninitialize()


# --------------------------------------------------------------------------- #
# COM glue (Windows only)
# --------------------------------------------------------------------------- #

if _WINDOWS_LOOPBACK_AVAILABLE:

    class IAudioCaptureClient(IUnknown):
        _iid_ = GUID("{C8ADBD64-E71E-48a0-A4DE-185C395CD317}")
        _methods_ = (
            COMMETHOD(
                [], HRESULT, "GetBuffer",
                (["out"], POINTER(POINTER(BYTE)), "ppData"),
                (["out"], POINTER(c_uint32), "pNumFramesToRead"),
                (["out"], POINTER(DWORD), "pdwFlags"),
                (["out"], POINTER(c_uint64), "pu64DevicePosition"),
                (["out"], POINTER(c_uint64), "pu64QPCPosition"),
            ),
            COMMETHOD([], HRESULT, "ReleaseBuffer", (["in"], c_uint32, "NumFramesRead")),
            COMMETHOD(
                [], HRESULT, "GetNextPacketSize",
                (["out"], POINTER(c_uint32), "pNumFramesInNextPacket"),
            ),
        )

    class _PackedWaveFormatEx(ctypes.Structure):
        # pycaw's WAVEFORMATEX is unpacked (20 bytes); the Windows layout is 18.
        _pack_ = 1
        _fields_ = [
            ("wFormatTag", WORD),
            ("nChannels", WORD),
            ("nSamplesPerSec", DWORD),
            ("nAvgBytesPerSec", DWORD),
            ("nBlockAlign", WORD),
            ("wBitsPerSample", WORD),
            ("cbSize", WORD),
        ]

    class _WAVEFORMATEXTENSIBLE(ctypes.Structure):
        _pack_ = 1
        _fields_ = [
            ("Format", _PackedWaveFormatEx),
            ("wValidBitsPerSample", WORD),
            ("dwChannelMask", DWORD),
            ("SubFormat", GUID),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateEventW.restype = ctypes.c_void_p
    _kernel32.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p]
    _kernel32.WaitForSingleObject.restype = DWORD
    _kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, DWORD]
    _kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    _ole32 = ctypes.OleDLL("ole32")
    _ole32.CoTaskMemFree.restype = None
    _ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]

    def _create_enumerator() -> Any:
        return comtypes.CoCreateInstance(
            CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER
        )

    def _endpoint_property(store: Any, fmtid_pid: tuple[str, int]) -> Any:
        key = PROPERTYKEY()
        key.fmtid = GUID(fmtid_pid[0])
        key.pid = fmtid_pid[1]
        value = store.GetValue(key)
        try:
            return value.GetValue()
        finally:
            value.clear()

    def _endpoint_route(device: Any) -> OutputRoute:
        """The endpoint's echo route; ``UNKNOWN`` when it cannot be read."""
        try:
            store = device.OpenPropertyStore(_STGM_READ)
            form_factor = _endpoint_property(store, _PKEY_FORM_FACTOR)
            try:
                enumerator = _endpoint_property(store, _PKEY_ENUMERATOR_NAME)
            except Exception:  # noqa: BLE001 - only refines Headphones
                enumerator = None
        except Exception as exc:  # noqa: BLE001 - the route is advisory
            logger.info("meeting loopback route unavailable error_type=%s", type(exc).__name__)
            return OutputRoute.UNKNOWN
        return output_route_from_endpoint(
            form_factor if isinstance(form_factor, int) else None,
            enumerator if isinstance(enumerator, str) else None,
        )

    def _has_active_session(device: Any, own_pid: int) -> bool:
        """Whether another process has an active audio session on ``device``."""
        unknown = device.Activate(IAudioSessionManager2._iid_, _CLSCTX_ALL, None)
        manager = unknown.QueryInterface(IAudioSessionManager2)
        sessions = manager.GetSessionEnumerator()
        for index in range(sessions.GetCount()):
            control = sessions.GetSession(index)
            if control is None or control.GetState() != _AUDIO_SESSION_STATE_ACTIVE:
                continue
            try:
                pid = control.QueryInterface(IAudioSessionControl2).GetProcessId()
            except Exception:  # noqa: BLE001 - an unknown owner still counts
                pid = None
            if pid != own_pid:
                return True
        return False

    def _read_running_routes() -> tuple[OutputRoute, list[OutputRoute]]:
        """COM read for ``running_output_route``; initializes COM on this thread."""
        import os

        initialized = False
        try:
            comtypes.CoInitializeEx(_COINIT_MULTITHREADED)
            initialized = True
        except OSError:
            pass  # already initialized in another mode on this thread
        try:
            enumerator = _create_enumerator()
            default = _endpoint_route(enumerator.GetDefaultAudioEndpoint(_E_RENDER, _E_CONSOLE))
            collection = enumerator.EnumAudioEndpoints(_E_RENDER, _DEVICE_STATE_ACTIVE)
            own_pid = os.getpid()
            active: list[OutputRoute] = []
            for index in range(collection.GetCount()):
                device = collection.Item(index)
                try:
                    playing = _has_active_session(device, own_pid)
                except Exception as exc:  # noqa: BLE001 - skip an endpoint we cannot read
                    logger.debug("meeting loopback session read failed error_type=%s", type(exc).__name__)
                    continue
                if playing:
                    active.append(_endpoint_route(device))
            return default, active
        finally:
            if initialized:
                comtypes.CoUninitialize()

    class _WasapiLoopbackClient:
        """Shared-mode event-driven loopback stream on the default render endpoint.

        Must be created, used and closed on one COM-initialized thread.
        """

        def __init__(self) -> None:
            self._event_handle = None
            self.output_route = OutputRoute.UNKNOWN
            try:
                enumerator = _create_enumerator()
                device = enumerator.GetDefaultAudioEndpoint(_E_RENDER, _E_CONSOLE)
                self.output_route = _endpoint_route(device)
                unknown = device.Activate(IAudioClient._iid_, _CLSCTX_ALL, None)
                client = unknown.QueryInterface(IAudioClient)
                fmt_ptr = client.GetMixFormat()
                try:
                    base = ctypes.cast(fmt_ptr, POINTER(_PackedWaveFormatEx)).contents
                    subformat = None
                    valid_bits = int(base.wBitsPerSample)
                    if base.wFormatTag == WAVE_FORMAT_EXTENSIBLE and base.cbSize >= 22:
                        ext = ctypes.cast(fmt_ptr, POINTER(_WAVEFORMATEXTENSIBLE)).contents
                        subformat = str(ext.SubFormat).upper()
                        valid_bits = int(ext.wValidBitsPerSample) or valid_bits
                    self._format = parse_mix_format(
                        tag=int(base.wFormatTag),
                        channels=int(base.nChannels),
                        rate=int(base.nSamplesPerSec),
                        bits=valid_bits,
                        block_align=int(base.nBlockAlign),
                        subformat=subformat,
                    )
                    client.Initialize(
                        _AUDCLNT_SHAREMODE_SHARED,
                        _AUDCLNT_STREAMFLAGS_LOOPBACK | _AUDCLNT_STREAMFLAGS_EVENTCALLBACK,
                        _BUFFER_DURATION_100NS,
                        0,
                        fmt_ptr,
                        None,
                    )
                finally:
                    _ole32.CoTaskMemFree(ctypes.cast(fmt_ptr, ctypes.c_void_p))
                handle = _kernel32.CreateEventW(None, 0, 0, None)
                if not handle:
                    raise OSError("CreateEventW failed")
                self._event_handle = handle
                client.SetEventHandle(handle)
                capture = client.GetService(IAudioCaptureClient._iid_).QueryInterface(
                    IAudioCaptureClient
                )
            except LoopbackError:
                self._close_handle()
                raise
            except Exception as exc:
                self._close_handle()
                raise LoopbackUnavailableError("loopback endpoint unavailable") from exc
            self._client = client
            self._capture = capture
            self._started = False

        @property
        def mix_format(self) -> MixFormat:
            return self._format

        def start(self) -> None:
            self._client.Start()
            self._started = True

        def wait(self, timeout_ms: int) -> bool:
            return _kernel32.WaitForSingleObject(self._event_handle, timeout_ms) == _WAIT_OBJECT_0

        def read(self) -> list[Packet]:
            packets: list[Packet] = []
            block_align = self._format.block_align
            try:
                while self._capture.GetNextPacketSize() > 0:
                    data_ptr, frames, flags, _device_pos, qpc = self._capture.GetBuffer()
                    nbytes = int(frames) * block_align
                    if frames and not flags & AUDCLNT_BUFFERFLAGS_SILENT and data_ptr:
                        raw = ctypes.string_at(data_ptr, nbytes)
                    else:
                        raw = bytes(nbytes)
                    self._capture.ReleaseBuffer(frames)
                    qpc_ns = None if flags & AUDCLNT_BUFFERFLAGS_TIMESTAMP_ERROR else int(qpc) * 100
                    packets.append(Packet(raw, int(frames), qpc_ns, int(flags)))
            except Exception as exc:
                raise LoopbackInvalidatedError("loopback stream invalidated") from exc
            return packets

        def _close_handle(self) -> None:
            if self._event_handle:
                _kernel32.CloseHandle(self._event_handle)
                self._event_handle = None

        def close(self) -> None:
            try:
                if self._started:
                    self._client.Stop()
            except Exception:
                pass
            self._capture = None
            self._client = None
            self._close_handle()

    class _NotificationClient(COMObject):
        _com_interfaces_ = [IMMNotificationClient]

        def __init__(self, changed: threading.Event) -> None:
            super().__init__()
            self._changed = changed

        def OnDeviceStateChanged(self, device_id, new_state):  # noqa: N802 - COM name
            return 0

        def OnDeviceAdded(self, device_id):  # noqa: N802 - COM name
            return 0

        def OnDeviceRemoved(self, device_id):  # noqa: N802 - COM name
            return 0

        def OnDefaultDeviceChanged(self, flow, role, device_id):  # noqa: N802 - COM name
            if flow == _E_RENDER and role == _E_CONSOLE:
                self._changed.set()
            return 0

        def OnPropertyValueChanged(self, device_id, key):  # noqa: N802 - COM name
            return 0

    class _DefaultRenderWatch:
        """Flags default render endpoint changes via ``IMMNotificationClient``."""

        def __init__(self) -> None:
            self._changed = threading.Event()
            self._enumerator = _create_enumerator()
            self._client = _NotificationClient(self._changed)
            self._pointer = self._client.QueryInterface(IMMNotificationClient)
            self._enumerator.RegisterEndpointNotificationCallback(self._pointer)

        def consume(self) -> bool:
            if self._changed.is_set():
                self._changed.clear()
                return True
            return False

        def close(self) -> None:
            if self._pointer is not None:
                try:
                    self._enumerator.UnregisterEndpointNotificationCallback(self._pointer)
                finally:
                    self._pointer = None
                    self._enumerator = None

else:  # pragma: no cover - non-Windows hosts

    def _WasapiLoopbackClient() -> LoopbackClient:  # noqa: N802 - mirrors the class name
        raise LoopbackUnavailableError("WASAPI loopback is Windows-only")

    def _read_running_routes() -> tuple[OutputRoute, list[OutputRoute]]:
        raise LoopbackUnavailableError("WASAPI loopback is Windows-only")

    def _DefaultRenderWatch() -> DeviceWatch | None:  # noqa: N802 - mirrors the class name
        return None
