"""Meeting capture: microphone plus computer audio on one clock, durably.

``MeetingCaptureSession`` owns its own microphone stream (separate from
dictation's capture adapter, which keeps working during a meeting) and the
loopback reader. Both sources are placed on one session clock: sample 0 is the
session origin, and each source reports where its first block belongs. The
pump aligns them, writes encrypted one-minute segments through
``SegmentWriter`` and publishes committed transcription windows per channel.

Committed windows follow ``chunking``: 20 s windows with 2 s overlap
(``CHUNK_DURATION_SECONDS`` / ``CHUNK_OVERLAP_SECONDS``). A window is committed
once every sample in it is final on the session timeline. Only window
descriptors are queued; audio is materialized when the window is dispatched,
from memory or from the sealed segments, so memory stays bounded however far
transcription falls behind.

Computer-audio failure degrades to microphone only with a typed status; the
computer channel stays on the timeline as zeros. ``switch_mic`` moves the
microphone channel to another device mid-meeting: the new stream opens while
the old one keeps recording, then takes over on the same clock (a gap is
zero-filled, an overlap keeps the old audio), and echo cancellation gets a
fresh engine from the switch. A device that fails to open leaves the old
stream running. A microphone that cannot
open fails the start (the meeting row is removed). On startup,
``recover_interrupted_meetings`` finalizes meetings left in ``recording`` from
their segments and moves them to ``recovering``.

Echo cancellation (``echo_cancel``): with ``echo_cancellation=True`` and
computer audio, both committed channels stream through an ``EchoGate``
(WebRTC AEC3, computer audio as the reference) before microphone windows are
queued. Microphone windows wait until their echo decision is final and are
dispatched with echo frames silenced; the stored channels stay raw. The gate
is off while the computer source reports headphones (``OutputRoute``), and
the manifest records where it ran so re-processing replays the same mask.
A source that classifies its own route (``output_route()``) is polled about
once a second while the gate exists; after the first route, a change applies
only once the new route has held for ``route_hold_seconds`` (2 s), so a
Bluetooth headset switching into call mode does not flap the canceller.

A computer source may report ``SILENT`` / ``AUDIBLE`` (the Mac silent-tap
check); the session only mirrors it as ``CaptureStatus.computer_silent_suspect``
and never changes capture because of it.

Audio and meeting content are never logged.
"""

from __future__ import annotations

import logging
import queue
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol

import numpy as np

from ..chunking import CHUNK_DURATION_SECONDS, CHUNK_OVERLAP_SECONDS
from ..transcript_store import MeetingStoreUnavailableError
from .echo_cancel import ENGINE_NAME, EchoGate, EchoMask, OutputRoute, route_needs_aec
from .segment_writer import (
    CHANNELS,
    SAMPLE_RATE,
    SEGMENT_SECONDS,
    SegmentStorageError,
    SegmentWriter,
    quantize,
    rebuild_manifest,
)

logger = logging.getLogger(__name__)

_NS = 1_000_000_000
MIC = "mic"
COMPUTER = "computer"


# --------------------------------------------------------------------------- #
# Capability, statuses and errors
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class MeetingCaptureCapability:
    available: bool
    computer_audio: bool
    reason: str | None = None  # "unsupported_platform" when unavailable


def meeting_capture_capability() -> MeetingCaptureCapability:
    """Whether this platform can record meetings, and computer audio with them.

    Windows uses WASAPI loopback. macOS records the microphone everywhere and
    computer audio through a Core Audio process tap on Apple Silicon 14.2+
    (``macos_system_audio``); permission is checked per meeting, not here.
    """
    if sys.platform == "win32":
        from ..windows_loopback_capture import loopback_capture_available

        return MeetingCaptureCapability(True, loopback_capture_available())
    if sys.platform == "darwin":
        from ..macos_system_audio import system_audio_tap_supported

        return MeetingCaptureCapability(True, system_audio_tap_supported())
    return MeetingCaptureCapability(False, False, "unsupported_platform")


class MicStatus(str, Enum):
    ACTIVE = "active"
    FAILED = "failed"  # stream stopped mid-meeting; channel continues as zeros


class ComputerAudioStatus(str, Enum):
    ACTIVE = "active"
    DISABLED = "disabled"          # not requested
    UNAVAILABLE = "unavailable"    # could not open, or stopped for good
    INTERRUPTED = "interrupted"    # reopening after a device change or failure


class SessionState(str, Enum):
    RECORDING = "recording"
    STOPPED = "stopped"
    FAILED = "failed"


class StorageStatus(str, Enum):
    OK = "ok"
    PENDING = "pending"          # store locked; completed segments held in memory
    UNAVAILABLE = "unavailable"  # pending bound exceeded; capture stopped


class EchoCancelState(str, Enum):
    """Per-meeting echo cancellation outcome (content-free, kept in the manifest)."""

    OFF = "off"                    # not requested, or no computer audio
    RAN = "ran"                    # ran for at least part of the meeting
    HEADPHONES = "headphones"      # skipped: output was headphones throughout
    UNAVAILABLE = "unavailable"    # the engine could not load
    FAILED = "failed"              # stopped after a runtime error (spans kept)


class MeetingCaptureError(RuntimeError):
    """Base class for meeting capture failures. Carries no content."""


class MeetingCaptureUnavailableError(MeetingCaptureError):
    """This platform cannot record meetings."""


class MicrophoneUnavailableError(MeetingCaptureError):
    """The meeting microphone stream could not be opened."""


class MicrophoneSwitchError(MeetingCaptureError):
    """The chosen microphone could not be opened; the previous one keeps recording."""


@dataclass(frozen=True, slots=True)
class CaptureStatus:
    meeting_id: str
    state: SessionState
    mic: MicStatus
    computer: ComputerAudioStatus
    storage: StorageStatus
    frames: int
    # Computer audio has been digital silence while something plays and the
    # permission could not be confirmed (Mac). A warning only.
    computer_silent_suspect: bool = False


@dataclass(frozen=True, slots=True)
class CommittedWindow:
    """One final transcription window of one channel.

    ``start_sample``/``end_sample`` are on the meeting timeline (16 kHz), so
    ``start`` seconds is the offset to add to the window's token times.
    """

    channel: str
    index: int
    start_sample: int
    end_sample: int
    audio: np.ndarray
    silent: bool
    final: bool  # the tail window emitted at stop

    @property
    def start(self) -> float:
        return self.start_sample / SAMPLE_RATE

    @property
    def duration(self) -> float:
        return (self.end_sample - self.start_sample) / SAMPLE_RATE


@dataclass(frozen=True, slots=True)
class CaptureResult:
    meeting_id: str
    frames: int
    duration_ms: int
    mic: MicStatus
    computer: ComputerAudioStatus
    discontinuities: tuple[dict[str, Any], ...]
    windows: int
    echo_cancel: EchoCancelState = EchoCancelState.OFF


# --------------------------------------------------------------------------- #
# Sources
# --------------------------------------------------------------------------- #


class SourceEventKind(str, Enum):
    FAILED = "failed"              # source stopped for good
    INTERRUPTED = "interrupted"    # temporarily unavailable, still on the timeline
    RECOVERED = "recovered"
    DISCONTINUITY = "discontinuity"
    ROUTE = "route"                # computer audio now plays on ``route``
    SILENT = "silent"              # suspiciously silent (warning only)
    AUDIBLE = "audible"            # non-zero audio again; clears SILENT


@dataclass(frozen=True, slots=True)
class SourceEvent:
    kind: SourceEventKind
    sample: int | None = None
    route: OutputRoute | str | None = None  # ROUTE events only


def _coerce_route(value: Any) -> OutputRoute:
    if isinstance(value, OutputRoute):
        return value
    try:
        return OutputRoute(str(getattr(value, "value", value)))
    except ValueError:
        return OutputRoute.UNKNOWN


AudioCallback = Callable[[np.ndarray, "int | None"], None]
EventCallback = Callable[[SourceEvent], None]


class AudioSource(Protocol):
    """A capture source feeding float32 mono 16 kHz blocks.

    ``on_audio(block, at_sample)`` gives the block's position on the session
    timeline when known (at least for the first block); ``None`` means
    "directly after the previous block". Callbacks may come from any thread.
    """

    def start(self, *, origin_ns: int, on_audio: AudioCallback, on_event: EventCallback) -> None: ...

    def stop(self) -> None: ...


class _ChannelTrack:
    """Thread-safe receive buffer for one channel, positioned on the timeline."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._blocks: deque[np.ndarray] = deque()
        self._buffered = 0
        self.received = 0  # timeline position after the last received sample
        self.taken = 0     # timeline position already handed to the writer
        self.live = True
        # Overlap still to drop: a block placed further back than its own
        # length (a backward re-anchor or a mic switch) leaves the source
        # behind ``received``; the following unplaced blocks are trimmed until
        # the track is back where the source says it is.
        self._overlap = 0

    def ingest(self, block: np.ndarray, at_sample: int | None) -> None:
        block = np.asarray(block, dtype=np.float32).reshape(-1)
        with self._lock:
            if at_sample is not None:
                gap = int(at_sample) - self.received
                self._overlap = max(0, -gap - block.size)
                if gap > 0:
                    self._push(np.zeros(gap, dtype=np.float32))
                elif gap < 0:
                    block = block[-gap:]
            elif self._overlap:
                cut = min(self._overlap, block.size)
                self._overlap -= cut
                block = block[cut:]
            if block.size:
                self._push(block)

    def _push(self, block: np.ndarray) -> None:
        self._blocks.append(block)
        self._buffered += block.size
        self.received += block.size

    def fill_to(self, position: int) -> None:
        with self._lock:
            if position > self.received:
                self._push(np.zeros(position - self.received, dtype=np.float32))

    def take(self, n: int) -> np.ndarray:
        """Next ``n`` samples; zero-padded when the source is behind."""
        out = np.zeros(n, dtype=np.float32)
        with self._lock:
            pos = 0
            while pos < n and self._blocks:
                head = self._blocks[0]
                use = min(n - pos, head.size)
                out[pos : pos + use] = head[:use]
                pos += use
                if use == head.size:
                    self._blocks.popleft()
                else:
                    self._blocks[0] = head[use:]
                self._buffered -= use
            self.taken += n
            if self.received < self.taken:
                self.received = self.taken
        return out

    @property
    def buffered(self) -> int:
        with self._lock:
            return self._buffered


# --------------------------------------------------------------------------- #
# Session
# --------------------------------------------------------------------------- #


class MeetingCaptureSession:
    """Record one meeting: start, run, stop. Not reusable."""

    def __init__(
        self,
        store: Any,
        *,
        mic_source: AudioSource,
        computer_source: AudioSource | None,
        window_sink: Callable[[CommittedWindow], None] | None = None,
        status_sink: Callable[[CaptureStatus], None] | None = None,
        clock_ns: Callable[[], int] = time.perf_counter_ns,
        wall_ms: Callable[[], int] = lambda: int(time.time() * 1000),
        segment_seconds: float = SEGMENT_SECONDS,
        checkpoint_seconds: float = 5.0,
        window_seconds: float = CHUNK_DURATION_SECONDS,
        overlap_seconds: float = CHUNK_OVERLAP_SECONDS,
        max_lag_seconds: float = 10.0,
        max_pending_segments: int = 5,
        pump_interval_s: float = 0.25,
        run_threads: bool = True,
        echo_cancellation: bool = False,
        echo_gate_factory: Callable[[], EchoGate] = EchoGate,
        route_hold_seconds: float = 2.0,
        route_poll_seconds: float = 1.0,
    ) -> None:
        self._store = store
        self._mic_source = mic_source
        self._computer_source = computer_source
        self._window_sink = window_sink
        self._status_sink = status_sink
        self._clock = clock_ns
        self._wall_ms = wall_ms
        self._segment_seconds = segment_seconds
        self._checkpoint_ns = int(checkpoint_seconds * _NS)
        self._window = int(window_seconds * SAMPLE_RATE)
        self._hop = self._window - int(overlap_seconds * SAMPLE_RATE)
        if self._window <= 0 or self._hop <= 0:
            raise ValueError("invalid window/overlap")
        self._max_lag = int(max_lag_seconds * SAMPLE_RATE)
        self._max_pending = max_pending_segments
        self._pump_interval = pump_interval_s
        self._run_threads = run_threads

        self._lock = threading.RLock()
        self._tracks = {MIC: _ChannelTrack(), COMPUTER: _ChannelTrack()}
        self._writer: SegmentWriter | None = None
        self.meeting_id: str | None = None
        self._origin_ns = 0
        self._committed = 0
        self._last_checkpoint_ns = 0
        self._state = SessionState.RECORDING
        self._mic = MicStatus.ACTIVE
        self._computer = ComputerAudioStatus.DISABLED
        self._storage = StorageStatus.OK
        self._discontinuities: list[dict[str, Any]] = []
        self._next_window = {MIC: 0, COMPUTER: 0}
        self._window_index = {MIC: 0, COMPUTER: 0}
        self._windows_emitted = 0
        self._window_queue: queue.SimpleQueue[tuple[str, int, int, int, bool] | None] = queue.SimpleQueue()
        self._pump_thread: threading.Thread | None = None
        self._dispatch_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._started = False
        self._stopped = False
        self._last_status: CaptureStatus | None = None
        self._last_logged: tuple[str, str, str, str] | None = None
        self._echo_requested = echo_cancellation
        self._echo_gate_factory = echo_gate_factory
        self._gate: EchoGate | None = None
        self._route = OutputRoute.UNKNOWN
        self._route_seen = False
        self._route_hold_ns = int(route_hold_seconds * _NS)
        self._route_poll_ns = int(route_poll_seconds * _NS)
        self._route_pending: OutputRoute | None = None
        self._route_pending_ns = 0
        self._next_route_poll_ns = 0
        self._computer_silent_suspect = False
        # Microphone generations: callbacks of a replaced stream are dropped;
        # a stream being opened by ``switch_mic`` is held until it takes over.
        self._mic_gate = threading.Lock()
        self._mic_gen = 0
        self._mic_pending_gen: int | None = None
        self._mic_pending: list[tuple[np.ndarray, int | None]] = []
        self._mic_switch_lock = threading.Lock()
        self.mic_switches = 0

    # -- status ------------------------------------------------------------ #

    @property
    def status(self) -> CaptureStatus:
        with self._lock:
            return CaptureStatus(
                meeting_id=self.meeting_id or "",
                state=self._state,
                mic=self._mic,
                computer=self._computer,
                storage=self._storage,
                frames=self._committed,
                computer_silent_suspect=self._computer_silent_suspect,
            )

    @property
    def writer(self) -> SegmentWriter:
        assert self._writer is not None
        return self._writer

    def _publish_status(self) -> None:
        status = self.status
        if status == self._last_status or self._status_sink is None:
            self._last_status = status
            return
        self._last_status = status
        try:
            self._status_sink(status)
        except Exception as exc:
            logger.warning("meeting capture status sink failed error_type=%s", type(exc).__name__)

    def _set(self, **changes: Any) -> None:
        with self._lock:
            for name, value in changes.items():
                setattr(self, f"_{name}", value)
            if self._writer is not None:
                self._writer.manifest.mic_status = self._mic.value
                self._writer.manifest.computer_status = self._computer.value
                self._writer.manifest.echo_cancel = self._echo_manifest()
            logged = (self._mic.value, self._computer.value, self._storage.value, self._state.value)
            changed = logged != self._last_logged
            self._last_logged = logged
        # Every pump calls this; only a change is worth a log line.
        if changed:
            logger.info("meeting capture status mic=%s computer=%s storage=%s state=%s", *logged)
        self._publish_status()

    def _position_now(self) -> int:
        return max(0, (self._clock() - self._origin_ns) * SAMPLE_RATE // _NS)

    # -- source callbacks -------------------------------------------------- #

    def _mic_callbacks(self, gen: int) -> tuple[AudioCallback, EventCallback]:
        """Callbacks for one microphone stream (generation ``gen``)."""

        def on_audio(block: np.ndarray, at_sample: int | None) -> None:
            with self._mic_gate:
                if gen == self._mic_gen:
                    self._tracks[MIC].ingest(block, at_sample)
                elif gen == self._mic_pending_gen:
                    self._mic_pending.append((np.asarray(block, dtype=np.float32).reshape(-1).copy(), at_sample))

        def on_event(event: SourceEvent) -> None:
            if gen == self._mic_gen:
                self._mic_event(event)

        return on_audio, on_event

    def _computer_audio(self, block: np.ndarray, at_sample: int | None) -> None:
        self._tracks[COMPUTER].ingest(block, at_sample)

    def _mic_event(self, event: SourceEvent) -> None:
        if event.kind is SourceEventKind.FAILED:
            self._tracks[MIC].live = False
            self._set(mic=MicStatus.FAILED)

    def _computer_event(self, event: SourceEvent) -> None:
        if event.kind is SourceEventKind.DISCONTINUITY:
            with self._lock:
                sample = event.sample if event.sample is not None else self._tracks[COMPUTER].received
                self._discontinuities.append({"channel": COMPUTER, "sample": int(sample)})
                if self._writer is not None:
                    self._writer.manifest.discontinuities = list(self._discontinuities)
            self._poll_route()
        elif event.kind is SourceEventKind.INTERRUPTED:
            self._set(computer=ComputerAudioStatus.INTERRUPTED)
        elif event.kind is SourceEventKind.RECOVERED:
            self._set(computer=ComputerAudioStatus.ACTIVE)
            self._poll_route()
        elif event.kind is SourceEventKind.FAILED:
            self._tracks[COMPUTER].live = False
            self._set(computer=ComputerAudioStatus.UNAVAILABLE, computer_silent_suspect=False)
            with self._lock:
                if self._gate is not None:
                    self._gate.set_active(False)
        elif event.kind is SourceEventKind.ROUTE:
            # A source that classifies its own route is asked directly, so
            # one classification (all running outputs) is used throughout.
            if callable(getattr(self._computer_source, "output_route", None)):
                self._poll_route()
            else:
                self._observe_route(_coerce_route(event.route))
        elif event.kind is SourceEventKind.SILENT:
            self._set(computer_silent_suspect=True)
        elif event.kind is SourceEventKind.AUDIBLE:
            self._set(computer_silent_suspect=False)

    # -- echo cancellation ------------------------------------------------- #

    def _poll_route(self) -> None:
        """Ask a source that classifies its own route (``output_route()``)."""
        probe = getattr(self._computer_source, "output_route", None)
        if not callable(probe):
            return
        try:
            route = _coerce_route(probe())
        except Exception as exc:  # noqa: BLE001 - the route is advisory
            logger.info("meeting output route unavailable error_type=%s", type(exc).__name__)
            route = OutputRoute.UNKNOWN
        self._observe_route(route)

    def _observe_route(self, route: OutputRoute) -> None:
        """Take a route reading: the first applies at once, later changes must hold."""
        now = self._clock()
        with self._lock:
            if not self._route_seen:
                self._apply_route_locked(route)
                return
            if route is self._route:
                self._route_pending = None
            elif route is not self._route_pending:
                self._route_pending = route
                self._route_pending_ns = now
            self._settle_route_locked(now)

    def _settle_route_locked(self, now: int) -> None:
        pending = self._route_pending
        if pending is not None and now - self._route_pending_ns >= self._route_hold_ns:
            self._route_pending = None
            self._apply_route_locked(pending)

    def _apply_route_locked(self, route: OutputRoute) -> None:
        changed = route is not self._route or not self._route_seen
        self._route = route
        self._route_seen = True
        if self._gate is not None and self._tracks[COMPUTER].live:
            self._gate.set_active(route_needs_aec(route))
        if changed:
            logger.info("meeting output route route=%s", route.value)

    def _tick_route(self) -> None:
        """Poll a self-classifying source now and then; apply a held change."""
        if self._gate is None:
            return
        now = self._clock()
        probe = callable(getattr(self._computer_source, "output_route", None))
        if probe and self._tracks[COMPUTER].live and now >= self._next_route_poll_ns:
            self._next_route_poll_ns = now + self._route_poll_ns
            self._poll_route()
            return
        with self._lock:
            self._settle_route_locked(now)

    @property
    def echo_state(self) -> EchoCancelState:
        with self._lock:
            gate = self._gate
            if gate is None:
                return EchoCancelState.OFF
            if gate.failed:
                return EchoCancelState.FAILED
            if gate.ran:
                return EchoCancelState.RAN
            if gate.unavailable:
                return EchoCancelState.UNAVAILABLE
            return EchoCancelState.HEADPHONES if self._route is OutputRoute.HEADPHONES else EchoCancelState.OFF

    @property
    def echo_mask(self) -> EchoMask | None:
        """The microphone echo mask, when cancellation ran (for the speaker pass)."""
        with self._lock:
            gate = self._gate
            return gate.mask if gate is not None and gate.ran else None

    def _echo_manifest(self) -> dict[str, Any] | None:
        gate = self._gate
        if gate is None:
            return None
        return {
            "engine": ENGINE_NAME,
            "state": self.echo_state.value,
            "spans": [list(span) for span in gate.spans],
        }

    # -- lifecycle --------------------------------------------------------- #

    def start(self, *, title: str = "") -> str:
        """Create the meeting, open both sources and begin recording.

        Raises ``MeetingStoreUnavailableError`` (history locked) or
        ``MicrophoneUnavailableError``; computer-audio failure only degrades.
        """
        if self._started:
            raise RuntimeError("meeting capture session already started")
        self._started = True
        # The row must exist before its directory is written (orphan sweep).
        meeting_id = self._store.create_meeting(title=title, created_at=self._wall_ms())
        self.meeting_id = meeting_id
        writer = SegmentWriter(
            self._store, meeting_id,
            segment_seconds=self._segment_seconds, max_pending_segments=self._max_pending,
        )
        try:
            writer.open()
        except Exception:
            self._store.delete_meeting(meeting_id)
            raise
        self._writer = writer
        self._origin_ns = self._clock()
        self._last_checkpoint_ns = self._origin_ns
        try:
            on_audio, on_event = self._mic_callbacks(self._mic_gen)
            self._mic_source.start(origin_ns=self._origin_ns, on_audio=on_audio, on_event=on_event)
        except Exception as exc:
            logger.warning("meeting microphone open failed error_type=%s", type(exc).__name__)
            self._state = SessionState.FAILED
            self._store.delete_meeting(meeting_id)
            raise MicrophoneUnavailableError("meeting microphone unavailable") from exc
        if self._computer_source is None:
            self._tracks[COMPUTER].live = False
            computer = ComputerAudioStatus.DISABLED
        else:
            try:
                self._computer_source.start(
                    origin_ns=self._origin_ns,
                    on_audio=self._computer_audio,
                    on_event=self._computer_event,
                )
                computer = ComputerAudioStatus.ACTIVE
            except Exception as exc:
                logger.warning("meeting computer audio unavailable error_type=%s", type(exc).__name__)
                self._tracks[COMPUTER].live = False
                computer = ComputerAudioStatus.UNAVAILABLE
        if self._echo_requested and computer is ComputerAudioStatus.ACTIVE:
            with self._lock:
                # Active unless a route already said headphones; the engine
                # itself loads lazily on the first committed frame.
                self._gate = self._echo_gate_factory()
                self._gate.set_active(route_needs_aec(self._route))
            if not self._route_seen:
                self._poll_route()
            self._next_route_poll_ns = self._clock() + self._route_poll_ns
        self._set(computer=computer)
        if self._run_threads:
            self._pump_thread = threading.Thread(target=self._pump_loop, name="meeting-capture-pump", daemon=True)
            self._dispatch_thread = threading.Thread(
                target=self._dispatch_loop, name="meeting-window-dispatch", daemon=True
            )
            self._pump_thread.start()
            self._dispatch_thread.start()
        logger.info("meeting capture started computer=%s", computer.value)
        return meeting_id

    def stop(self) -> CaptureResult:
        """Stop sources, write the final segment and manifest, emit tail windows.

        The meeting stays in ``recording`` state with its duration and audio
        path set; the controller moves it to ``processing``.
        """
        if not self._started or self.meeting_id is None:
            raise RuntimeError("meeting capture session not started")
        if self._stopped:
            raise RuntimeError("meeting capture session already stopped")
        self._stopped = True
        self._stop_event.set()
        if self._pump_thread is not None:
            self._pump_thread.join(10.0)
        self._stop_sources()
        writer = self.writer
        storage_failed = False
        with self._lock:
            # Final alignment: bring every channel to the furthest one.
            end = max(t.received for t in self._tracks.values())
            try:
                self._commit_to(end)
                if self._gate is not None:
                    self._gate.finish()
                    self._queue_windows()
                writer.manifest.echo_cancel = self._echo_manifest()
                self._emit_tail_windows()
                writer.finalize()
            except (SegmentStorageError, MeetingStoreUnavailableError):
                storage_failed = True
        self._window_queue.put(None)
        if self._dispatch_thread is not None:
            self._dispatch_thread.join(30.0)
        else:
            self.drain_windows()
        frames = writer.frames
        duration_ms = frames * 1000 // SAMPLE_RATE
        if storage_failed:
            self._set(storage=StorageStatus.UNAVAILABLE, state=SessionState.FAILED)
        else:
            self._store.update_meeting(
                self.meeting_id,
                duration_ms=duration_ms,
                ended_at=self._wall_ms(),
                audio_path=f"meetings/{self.meeting_id}",
            )
            self._set(state=SessionState.STOPPED, storage=StorageStatus.OK)
        echo = self.echo_state
        mask = self.echo_mask
        logger.info(
            "meeting capture stopped duration_ms=%d windows=%d discontinuities=%d "
            "echo_cancel=%s echo_spans=%d echo_frames=%d",
            duration_ms, self._windows_emitted, len(self._discontinuities), echo.value,
            len(self._gate.spans) if self._gate is not None else 0,
            mask.echo_frames if mask is not None else 0,
        )
        return CaptureResult(
            meeting_id=self.meeting_id,
            frames=frames,
            duration_ms=duration_ms,
            mic=self._mic,
            computer=self._computer,
            discontinuities=tuple(self._discontinuities),
            windows=self._windows_emitted,
            echo_cancel=echo,
        )

    def switch_mic(self, source: AudioSource) -> None:
        """Move the microphone channel to ``source`` without stopping the meeting.

        The new stream opens while the old one keeps recording; once it is
        open, it takes over on the same session clock (its first block is
        placed by its own timing: a gap is zero-filled, an overlap keeps the
        old audio) and the old stream stops. Echo cancellation restarts with a
        fresh engine where the new device begins. Raises
        ``MicrophoneSwitchError`` when the new stream cannot open; the old
        stream keeps recording.
        """
        with self._mic_switch_lock:
            with self._lock:
                if not self._started or self._stopped or self._state is not SessionState.RECORDING:
                    raise RuntimeError("meeting capture session not recording")
            with self._mic_gate:
                gen = self._mic_gen + 1
                self._mic_pending_gen, self._mic_pending = gen, []
            on_audio, on_event = self._mic_callbacks(gen)
            try:
                source.start(origin_ns=self._origin_ns, on_audio=on_audio, on_event=on_event)
            except Exception as exc:
                with self._mic_gate:
                    self._mic_pending_gen, self._mic_pending = None, []
                logger.warning("meeting microphone switch failed error_type=%s", type(exc).__name__)
                raise MicrophoneSwitchError("meeting microphone switch failed") from exc
            track = self._tracks[MIC]
            with self._mic_gate:
                # From here the old stream's blocks are dropped.
                switch_at = track.received
                self._mic_gen = gen
                pending, self._mic_pending, self._mic_pending_gen = self._mic_pending, [], None
                for block, at_sample in pending:
                    track.ingest(block, at_sample)
            old, self._mic_source = self._mic_source, source
            try:
                old.stop()
            except Exception as exc:  # noqa: BLE001 - the new stream already records
                logger.warning("meeting capture source stop failed error_type=%s", type(exc).__name__)
            with self._lock:
                track.live = True
                self.mic_switches += 1
                self._discontinuities.append({"channel": MIC, "sample": int(switch_at), "reason": "device_change"})
                if self._writer is not None:
                    self._writer.manifest.discontinuities = list(self._discontinuities)
                if self._gate is not None:
                    self._gate.restart_at(switch_at)
            self._set(mic=MicStatus.ACTIVE)
            logger.info("meeting microphone switched switches=%d", self.mic_switches)

    def wait_for_windows(self, timeout: float | None = None) -> bool:
        """Wait until every queued window has reached the window sink.

        ``stop`` bounds its own wait; a transcriber that is far behind can
        still be dispatching afterwards. Returns ``True`` once dispatch is done.
        """
        thread = self._dispatch_thread
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def _stop_sources(self) -> None:
        for source in (self._mic_source, self._computer_source):
            if source is None:
                continue
            try:
                source.stop()
            except Exception as exc:
                logger.warning("meeting capture source stop failed error_type=%s", type(exc).__name__)

    # -- pump -------------------------------------------------------------- #

    def _pump_loop(self) -> None:
        while not self._stop_event.wait(self._pump_interval):
            try:
                self.pump()
            except Exception as exc:
                logger.error("meeting capture pump failed error_type=%s", type(exc).__name__)
                self._fail()
                return

    def _fail(self) -> None:
        self._set(state=SessionState.FAILED)
        self._stop_event.set()

    def pump(self) -> None:
        """Align channels, write committed audio and queue committed windows."""
        with self._lock:
            if self._state is not SessionState.RECORDING:
                return
            live = [t for t in self._tracks.values() if t.live]
            if live:
                lead = max(t.received for t in live)
                for name, track in self._tracks.items():
                    if track.live and lead - track.received > self._max_lag:
                        logger.warning("meeting capture channel stalled channel=%s", name)
                        track.live = False
                        if name == MIC:
                            self._mic = MicStatus.FAILED
                        else:
                            self._computer = ComputerAudioStatus.UNAVAILABLE
                live = [t for t in self._tracks.values() if t.live]
            frontier = min(t.received for t in live) if live else self._position_now()
            try:
                self._commit_to(frontier)
                now = self._clock()
                if now - self._last_checkpoint_ns >= self._checkpoint_ns:
                    self._last_checkpoint_ns = now
                    stored = self.writer.checkpoint()
                    storage = StorageStatus.OK if stored and not self.writer.pending_segments else StorageStatus.PENDING
                    if storage is not self._storage:
                        self._storage = storage
            except (SegmentStorageError, MeetingStoreUnavailableError):
                logger.error("meeting capture storage unavailable status=stopping")
                self._storage = StorageStatus.UNAVAILABLE
                self._state = SessionState.FAILED
                self._stop_event.set()
        self._tick_route()
        self._set()

    def _commit_to(self, frontier: int) -> None:
        n = frontier - self._committed
        if n <= 0:
            return
        for track in self._tracks.values():
            if not track.live:
                track.fill_to(frontier)
        block = np.stack([quantize(self._tracks[name].take(n)) for name in CHANNELS])
        self._committed += n
        self.writer.append(block)
        if self._gate is not None:
            # The stored int16 samples, so a replay over the segments matches.
            self._gate.push(block[CHANNELS.index(MIC)], block[CHANNELS.index(COMPUTER)])
        self._queue_windows()

    def _queue_windows(self) -> None:
        for channel in CHANNELS:
            limit = self._committed
            if channel == MIC and self._gate is not None:
                # Microphone windows wait for their final echo decision.
                limit = min(limit, self._gate.decided)
            while self._next_window[channel] + self._window <= limit:
                start = self._next_window[channel]
                self._queue(channel, start, start + self._window, final=False)
                self._next_window[channel] = start + self._hop

    def _emit_tail_windows(self) -> None:
        overlap = self._window - self._hop
        for channel in CHANNELS:
            start = self._next_window[channel]
            emitted_end = start + overlap if self._window_index[channel] else 0
            if self._committed > emitted_end and start < self._committed:
                self._queue(channel, start, self._committed, final=True)
                self._next_window[channel] = self._committed

    def _queue(self, channel: str, start: int, end: int, *, final: bool) -> None:
        index = self._window_index[channel]
        self._window_index[channel] = index + 1
        self._windows_emitted += 1
        self._window_queue.put((channel, index, start, end, final))

    # -- window dispatch --------------------------------------------------- #

    def _dispatch_one(self, item: tuple[str, int, int, int, bool]) -> None:
        channel, index, start, end, final = item
        audio = self.writer.read(channel, start, end)
        if channel == MIC and self._gate is not None:
            audio = self._gate.mask.apply(audio, start)
        window = CommittedWindow(
            channel=channel,
            index=index,
            start_sample=start,
            end_sample=end,
            audio=audio,
            silent=not bool(np.any(audio)),
            final=final,
        )
        if self._window_sink is None:
            return
        try:
            self._window_sink(window)
        except Exception as exc:
            logger.warning("meeting window sink failed error_type=%s", type(exc).__name__)

    def _dispatch_loop(self) -> None:
        while True:
            item = self._window_queue.get()
            if item is None:
                return
            self._dispatch_one(item)

    def drain_windows(self) -> int:
        """Dispatch queued windows on the caller's thread (``run_threads=False``)."""
        count = 0
        while True:
            try:
                item = self._window_queue.get_nowait()
            except queue.Empty:
                return count
            if item is None:
                continue
            self._dispatch_one(item)
            count += 1


# --------------------------------------------------------------------------- #
# Recovery
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class RecoveredMeeting:
    meeting_id: str
    frames: int
    duration_ms: int
    segments: int
    state: str  # "recovering", or "failed" when no audio survived


def recover_interrupted_meetings(
    store: Any,
    *,
    exclude: tuple[str, ...] | frozenset[str] = (),
    segment_seconds: float = SEGMENT_SECONDS,
) -> list[RecoveredMeeting]:
    """Finalize meetings left in ``recording`` by a crash, from their segments.

    Call at startup before any new meeting starts (or pass active ids in
    ``exclude``). Each meeting gets a rebuilt manifest, its duration and audio
    path, and moves to ``recovering`` for the controller to process; one with
    no readable audio moves to ``failed``. Raises
    ``MeetingStoreUnavailableError`` while history is locked; retry after
    unlock.
    """
    results: list[RecoveredMeeting] = []
    for meeting_id in store.meeting_ids_in_states(("recording",)):
        if meeting_id in exclude:
            continue
        manifest = rebuild_manifest(store, meeting_id, segment_seconds=segment_seconds)
        meeting = store.get_meeting(meeting_id)
        created_at = int(meeting["created_at"]) if meeting else 0
        duration_ms = manifest.frames * 1000 // SAMPLE_RATE
        state = "recovering" if manifest.frames > 0 else "failed"
        store.update_meeting(
            meeting_id,
            state=state,
            duration_ms=duration_ms,
            ended_at=created_at + duration_ms,
            audio_path=f"meetings/{meeting_id}" if manifest.frames > 0 else None,
        )
        logger.info(
            "meeting recovery finished state=%s segments=%d duration_ms=%d",
            state, len(manifest.segments), duration_ms,
        )
        results.append(
            RecoveredMeeting(meeting_id, manifest.frames, duration_ms, len(manifest.segments), state)
        )
    return results


# --------------------------------------------------------------------------- #
# Windows sources
# --------------------------------------------------------------------------- #


def _resolve_meeting_mic(selection: Any) -> int | None:
    """Resolve the configured microphone the same way dictation does.

    Mirrors ``WindowsCaptureAdapter._resolve_request`` (preferred logical id,
    then legacy name, MME preferred) without touching the dictation adapter.
    ``None`` is the system default.
    """
    from .. import audio_capture

    if selection is None or selection.uses_system_default:
        return None
    display = audio_capture._query_native_input_devices(display_only=True)
    name: str | None = None
    if selection.preferred_id is not None:
        record = next((r for r in display if r.logical_id == selection.preferred_id), None)
        if record is not None:
            name = record.name
    if name is None and selection.legacy_name is not None:
        name = selection.legacy_name
    if name is None:
        return None
    return audio_capture._resolve_device(name)


# Re-anchor the microphone timeline only past this much drift (20 ms, as on Mac).
MIC_REANCHOR_TOLERANCE_SAMPLES = 320
# Arrival jitter is judged over this much audio (about 1 s of callbacks).
MIC_ARRIVAL_WINDOW_SAMPLES = SAMPLE_RATE


class MicArrivalTimeline:
    """Places microphone blocks on the session clock from callback arrival time.

    MME reports no capture time, and counting samples drifts: the device clock
    runs at its own rate (34 ppm slow against QPC on the owner's USB mics), so
    over a long meeting the microphone slides against computer audio, which
    is placed by WASAPI capture time. A block's arrival is its capture plus a
    latency that jitter only ever makes larger, so the timeline follows the
    smallest arrival offset over about a second, and moves only when that
    floor is more than the tolerance away. A block that arrives earlier than
    the timeline allows cannot be jitter, so it re-anchors at once.
    """

    def __init__(
        self,
        *,
        tolerance: int = MIC_REANCHOR_TOLERANCE_SAMPLES,
        window: int = MIC_ARRIVAL_WINDOW_SAMPLES,
    ) -> None:
        self._tolerance = tolerance
        self._window = window
        self._expected: int | None = None
        self._floor: int | None = None
        self._seen = 0
        self.reanchors = 0

    def place(self, size: int, arrival: int) -> int | None:
        """``arrival``: session sample at which the block arrived (its end)."""
        measured = max(0, arrival - size)
        if self._expected is None:
            self._expected = measured + size
            return measured
        offset = measured - self._expected
        at_sample = None
        if offset < -self._tolerance:
            at_sample = measured
        else:
            self._floor = offset if self._floor is None else min(self._floor, offset)
            self._seen += size
            if self._seen >= self._window:
                if self._floor > self._tolerance:
                    at_sample = self._expected + self._floor
                self._floor, self._seen = None, 0
        if at_sample is not None:
            self.reanchors += 1
            self._floor, self._seen = None, 0
            self._expected = at_sample
        self._expected += size
        return at_sample

    def reset_window(self) -> None:
        """Forget the current jitter window (after an overflow lost samples)."""
        self._floor, self._seen = None, 0


class WindowsMicSource:
    """A separate MME microphone stream for meetings (16 kHz mono float32).

    Dictation keeps its own stream; two concurrent MME streams on one device
    were verified on the owner's hardware. Falls back to the system default
    when the selected device fails to open, like dictation, unless
    ``fallback_to_default`` is off (a mid-meeting switch to a chosen device
    must fail instead). Blocks are placed
    on the session clock by ``MicArrivalTimeline`` (MME gives no capture time),
    so device clock drift never accumulates past about 20 ms.
    """

    def __init__(
        self,
        selection: Any = None,
        *,
        clock_ns: Callable[[], int] = time.perf_counter_ns,
        sd_module: Any = None,
        fallback_to_default: bool = True,
    ) -> None:
        self._selection = selection
        self._clock = clock_ns
        self._sd = sd_module
        self._fallback = fallback_to_default
        self._stream: Any = None
        self._stopping = False
        self._overflows = 0
        self._timeline: MicArrivalTimeline | None = None

    def start(self, *, origin_ns: int, on_audio: AudioCallback, on_event: EventCallback) -> None:
        sd = self._sd
        if sd is None:
            import sounddevice as sd  # noqa: PLC0415 - native import only when recording

        timeline = self._timeline = MicArrivalTimeline()

        def callback(indata, frames, _time, status) -> None:
            block = np.asarray(indata, dtype=np.float32).reshape(-1).copy()
            if status is not None and getattr(status, "input_overflow", False):
                self._overflows += 1
                timeline.reset_window()
            arrival = int((self._clock() - origin_ns) * SAMPLE_RATE // _NS)
            on_audio(block, timeline.place(block.size, arrival))

        def finished() -> None:
            if not self._stopping:
                on_event(SourceEvent(SourceEventKind.FAILED))

        device = _resolve_meeting_mic(self._selection)
        chosen = self._selection is not None and not self._selection.uses_system_default
        if device is None and chosen and not self._fallback:
            raise RuntimeError("meeting microphone device not found")
        try:
            self._stream = self._open(sd, device, callback, finished)
        except Exception:
            if device is None or not self._fallback:
                raise
            logger.warning("meeting microphone selected device failed fallback=system_default")
            self._stream = self._open(sd, None, callback, finished)

    @staticmethod
    def _open(sd: Any, device: int | None, callback: Any, finished: Any) -> Any:
        stream = sd.InputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype="float32", device=device,
            callback=callback, finished_callback=finished,
        )
        try:
            stream.start()
        except Exception:
            stream.close(ignore_errors=True)
            raise
        if int(round(float(stream.samplerate))) != SAMPLE_RATE:
            stream.close(ignore_errors=True)
            raise RuntimeError("meeting microphone rejected the sample rate")
        return stream

    def stop(self) -> None:
        self._stopping = True
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close(ignore_errors=True)
                reanchors = self._timeline.reanchors if self._timeline is not None else 0
                if self._overflows or reanchors:
                    logger.info("meeting microphone timing overflows=%d reanchors=%d",
                                self._overflows, reanchors)


class WindowsLoopbackSource:
    """Adapts ``LoopbackReader`` to the ``AudioSource`` protocol."""

    def __init__(
        self,
        reader_factory: Callable[..., Any] | None = None,
        *,
        route: Callable[[], OutputRoute] | None = None,
    ) -> None:
        self._reader_factory = reader_factory
        self._route = route
        self._reader: Any = None

    def output_route(self) -> OutputRoute:
        """Route over every playing output (polled by the session for echo cancellation)."""
        if self._route is not None:
            return self._route()
        from ..windows_loopback_capture import running_output_route

        return running_output_route()

    def start(self, *, origin_ns: int, on_audio: AudioCallback, on_event: EventCallback) -> None:
        from ..windows_loopback_capture import LoopbackEventKind, LoopbackReader

        mapping = {
            LoopbackEventKind.DISCONTINUITY: SourceEventKind.DISCONTINUITY,
            LoopbackEventKind.UNAVAILABLE: SourceEventKind.INTERRUPTED,
            LoopbackEventKind.RECOVERED: SourceEventKind.RECOVERED,
            LoopbackEventKind.ROUTE: SourceEventKind.ROUTE,
        }
        factory = self._reader_factory or LoopbackReader
        self._reader = factory(
            on_audio=lambda block, start: on_audio(block, start),
            on_event=lambda ev: on_event(
                SourceEvent(mapping[ev.kind], ev.sample, getattr(ev, "route", None))
            ),
            origin_ns=origin_ns,
        )
        self._reader.start()

    def stop(self) -> None:
        reader, self._reader = self._reader, None
        if reader is not None and not reader.stop():
            logger.warning("meeting loopback reader did not stop in time")


def windows_meeting_mic(mic_selection: Any = None) -> AudioSource:
    """A mid-meeting replacement microphone: the chosen device or an error."""
    return WindowsMicSource(mic_selection, fallback_to_default=False)


def windows_capture_sources(
    mic_selection: Any = None, *, computer_audio: bool = True
) -> tuple[AudioSource, AudioSource | None]:
    """Production sources for ``MeetingCaptureSession`` on Windows."""
    capability = meeting_capture_capability()
    if not capability.available:
        raise MeetingCaptureUnavailableError("meeting capture unavailable on this platform")
    computer = WindowsLoopbackSource() if computer_audio and capability.computer_audio else None
    return WindowsMicSource(mic_selection), computer


__all__ = [
    "AudioSource",
    "CaptureResult",
    "CaptureStatus",
    "CommittedWindow",
    "EchoCancelState",
    "ComputerAudioStatus",
    "MeetingCaptureCapability",
    "MeetingCaptureError",
    "MeetingCaptureSession",
    "MeetingCaptureUnavailableError",
    "MicStatus",
    "MicrophoneSwitchError",
    "MicrophoneUnavailableError",
    "RecoveredMeeting",
    "SessionState",
    "SourceEvent",
    "SourceEventKind",
    "StorageStatus",
    "WindowsLoopbackSource",
    "WindowsMicSource",
    "meeting_capture_capability",
    "recover_interrupted_meetings",
    "windows_capture_sources",
    "windows_meeting_mic",
]
