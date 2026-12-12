"""Echo classification for meeting capture: which microphone audio is loudspeaker echo.

Platform-neutral. With loudspeakers the microphone hears the computer audio a
moment later. WebRTC AEC3 (through the optional ``livekit`` package) cancels
that echo using the computer channel as the reference, but it also attenuates
the local talker during double-talk. So the cancelled signal is only used to
*decide* where microphone audio is echo; words are still transcribed from the
raw microphone, with the echo frames silenced before transcription windows
are formed (the hybrid the owner chose).

Pieces:

- ``FrameCanceller``: one 10 ms frame of mic and reference (int16, 16 kHz
  mono) in, the cancelled mic frame out. ``create_aec3`` builds the livekit
  engine, or returns ``None`` when the package or its native library is
  unavailable. Its fixed output latency (``AEC3_LATENCY_SAMPLES``) is
  compensated so decisions line up with the raw timeline.
- ``frame_features`` / ``decide_echo``: the pure per-frame rule, shared by the
  live gate and offline re-processing so both reach the same mask.
- ``EchoGate``: streams committed mic/reference blocks in lockstep on the
  meeting timeline, runs the canceller only inside active spans (skipped while
  output is headphones), and publishes a frame mask once each frame's
  lookahead is available (``decided``).
- ``EchoMask``: the per-frame result; ``apply`` silences echo frames of a mic
  window.
- ``OutputRoute``: the platform hook. Capture sources report where computer
  audio is playing; ``route_needs_aec`` says whether to run the canceller and
  ``combine_output_routes`` folds several playing outputs into one route.

Frames sit on an absolute 160-sample grid from the meeting origin and spans
start and end on that grid, so ``EchoGate`` replayed over the stored raw
channels (recovered meetings, failed live windows) reproduces the live mask.

Audio content is never logged; diagnostics carry states, counts and
exception classes only.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol

import numpy as np

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
FRAME_SAMPLES = SAMPLE_RATE // 100  # 10 ms
ENGINE_NAME = "webrtc-aec3"
# AEC3 through livekit delays its output by 128 samples (two 64-sample AEC3
# blocks): measured as the peak correlation (0.93) between a near-end-only
# input and the processed output; 127 and 129 samples correlate at 0.
AEC3_LATENCY_SAMPLES = 128

_INT16_FULL_SCALE = 32768.0


# --------------------------------------------------------------------------- #
# Output route (platform hook)
# --------------------------------------------------------------------------- #


class OutputRoute(str, Enum):
    """Where the computer audio is playing, as reported by the capture source."""

    SPEAKERS = "speakers"
    HEADPHONES = "headphones"  # headphones or a headset: no acoustic echo
    UNKNOWN = "unknown"


def route_needs_aec(route: OutputRoute) -> bool:
    """Run the canceller unless the output is known to be headphones."""
    return route is not OutputRoute.HEADPHONES


def combine_output_routes(routes: Iterable[OutputRoute]) -> OutputRoute:
    """One route for several outputs playing at once.

    Headphones only when every output is headphones (a call can play on a
    second device the microphone hears); any speakers make it speakers;
    anything else, or nothing, is unknown.
    """
    seen = list(routes)
    if seen and all(route is OutputRoute.HEADPHONES for route in seen):
        return OutputRoute.HEADPHONES
    if OutputRoute.SPEAKERS in seen:
        return OutputRoute.SPEAKERS
    return OutputRoute.UNKNOWN


# --------------------------------------------------------------------------- #
# Engine
# --------------------------------------------------------------------------- #


class FrameCanceller(Protocol):
    """One 10 ms frame in, one cancelled 10 ms frame out (int16 mono 16 kHz).

    Output lags input by the engine's fixed latency; ``EchoGate`` compensates.
    """

    def process(self, mic: np.ndarray, reference: np.ndarray) -> np.ndarray: ...


_rtc: Any = None
_rtc_checked = False
_rtc_lock = threading.Lock()


def _load_rtc() -> Any:
    """Import ``livekit.rtc`` once; ``None`` when unavailable.

    Deliberately lazy: the native library (about 25 MB plus a runtime) is only
    loaded when a meeting with computer audio starts, never for dictation.
    """
    global _rtc, _rtc_checked
    with _rtc_lock:
        if not _rtc_checked:
            _rtc_checked = True
            try:
                from livekit import rtc  # noqa: PLC0415 - guarded optional dependency

                _rtc = rtc
            except Exception as exc:  # noqa: BLE001 - missing wheel or native library
                logger.warning("meeting echo cancellation unavailable error_type=%s", type(exc).__name__)
                _rtc = None
        return _rtc


def aec_available() -> bool:
    """Whether the AEC3 engine can be created (imports livekit on first call)."""
    return _load_rtc() is not None


class _LivekitAec3:
    """WebRTC AEC3 through ``livekit.rtc.AudioProcessingModule``.

    Only echo cancellation and the high-pass filter are on; noise suppression
    and gain control would change the near-end level the gate compares.
    """

    def __init__(self, rtc: Any) -> None:
        self._rtc = rtc
        self._apm = rtc.AudioProcessingModule(
            echo_cancellation=True,
            noise_suppression=False,
            high_pass_filter=True,
            auto_gain_control=False,
        )

    def process(self, mic: np.ndarray, reference: np.ndarray) -> np.ndarray:
        rtc = self._rtc
        far = rtc.AudioFrame(np.ascontiguousarray(reference, dtype=np.int16).tobytes(), SAMPLE_RATE, 1, FRAME_SAMPLES)
        self._apm.process_reverse_stream(far)
        near = rtc.AudioFrame(np.ascontiguousarray(mic, dtype=np.int16).tobytes(), SAMPLE_RATE, 1, FRAME_SAMPLES)
        self._apm.process_stream(near)
        return np.frombuffer(bytes(near.data), dtype=np.int16).copy()


def create_aec3() -> FrameCanceller | None:
    """A fresh AEC3 instance, or ``None`` when the engine is unavailable."""
    rtc = _load_rtc()
    if rtc is None:
        return None
    try:
        return _LivekitAec3(rtc)
    except Exception as exc:  # noqa: BLE001 - native init failure disables AEC
        logger.warning("meeting echo cancellation init failed error_type=%s", type(exc).__name__)
        return None


# --------------------------------------------------------------------------- #
# Decision rule
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class EchoParams:
    """The echo rule; defaults tuned on an offline echo simulation and a real
    Mac laptop-speaker meeting.

    AEC3 pushes pure echo down to the noise floor, while local speech keeps
    most of its level even when it is attenuated during double-talk. So a frame
    is echo when the reference was playing, cancellation removed a lot, and
    what is left sits near the floor of the cancelled signal. Energy that
    survives cancellation in only one or two bands, with no broadband survival
    nearby, is residual echo rather than speech.
    """

    # The reference must have been audible within this many frames before
    # (covers the speaker-to-microphone delay).
    ref_hold_frames: int = 50
    ref_active_dbfs: float = -55.0
    # Cancellation removed at least this much of the frame's energy.
    suppression_db: float = 10.0
    # The cancelled floor is the lowest cancelled frame within this window.
    floor_frames: int = 300
    # Cancelled energy this far above the floor is surviving local speech...
    residual_db: float = 15.0
    # ...unless cancellation removed this much: then it is residual echo.
    # Local speech loses at most about 12-15 dB in double-talk; residual echo
    # on real loudspeakers lost 20-42 dB.
    survive_max_removed_db: float = 18.0
    # Surviving speech protects frames this close to it, so the edges of
    # local words are never silenced.
    protect_frames: int = 10
    # Survival only counts as local speech when it looks like speech nearby:
    # some surviving frame within ``confirm_frames`` kept at least
    # ``broad_bands`` of the ``BAND_EDGES_HZ`` bands (audible after
    # cancellation, less than ``band_survive_db`` removed). On laptop speakers
    # AEC3 sometimes leaves echo in one or two bands for up to a few hundred
    # milliseconds with the rest 20-40 dB down; local speech survives across
    # bands. Unconfirmed survival is residual echo where the reference played.
    band_survive_db: float = 15.0
    band_audible_dbfs: float = -90.0
    broad_bands: int = 3
    confirm_frames: int = 30
    # A broad frame confirms speech only inside a run of at least this many
    # surviving frames. Leftover echo on monitor speakers (Windows HDMI) came
    # back in broadband bursts of 20-50 ms about once a second, each of which
    # protected 300+ ms of echo; a spoken syllable survives longer than 60 ms.
    confirm_min_run: int = 6
    # Frames this quiet (mic or cancelled; below one int16 step) are digital
    # silence: a zero-filled capture gap, not the room. They never set the
    # cancelled floor, or the floor would sit ~30 dB under the room noise for
    # ``floor_frames`` and every noise frame would look like surviving speech.
    silence_dbfs: float = -96.0
    # The microphone reaches the canceller this much later than the
    # reference. AEC3 only cancels echo that trails its reference (by about
    # 5-500 ms); on Mac both channels are placed by capture time, so the echo
    # trails by only the output latency (10-20 ms measured) and a small
    # placement step makes it lead the reference, after which nothing is
    # cancelled. The lead keeps the path causal; decisions are unaffected
    # otherwise, since the delay is compensated like the engine latency.
    engine_mic_delay_samples: int = 1600

    @property
    def lookahead_frames(self) -> int:
        # A frame's decision can depend on a broad frame ``protect + confirm``
        # ahead, whose run must be known for ``confirm_min_run - 1`` more.
        return self.protect_frames + self.confirm_frames + max(0, self.confirm_min_run - 1)

    @property
    def lookback_frames(self) -> int:
        return max(self.ref_hold_frames, self.floor_frames) + 2 * self.lookahead_frames


DEFAULT_PARAMS = EchoParams()


# Bands for the speech-like survival test (Hz, lower edge inclusive).
BAND_EDGES_HZ = (100, 300, 600, 1200, 2400, 4000, 8000)
_WINDOW = np.hanning(FRAME_SAMPLES)
_BIN_HZ = np.fft.rfftfreq(FRAME_SAMPLES, 1.0 / SAMPLE_RATE)
_BAND_BINS = tuple(
    np.flatnonzero((_BIN_HZ >= lo) & (_BIN_HZ < hi)) for lo, hi in zip(BAND_EDGES_HZ[:-1], BAND_EDGES_HZ[1:])
)
# Windowed band energy of a full-scale sine, so band levels read as dBFS.
_BAND_FULL_SCALE_DB = 20.0 * np.log10(np.sum(_WINDOW) / 2.0)


def _band_db(samples: np.ndarray) -> np.ndarray:
    """Per-frame, per-band level (dBFS) of a float signal whose length is a frame multiple."""
    frames = samples.reshape(-1, FRAME_SAMPLES).astype(np.float64) * _WINDOW
    power = np.abs(np.fft.rfft(frames, axis=1)) ** 2
    return np.stack(
        [10.0 * np.log10(power[:, bins].sum(axis=1) + 1e-12) - _BAND_FULL_SCALE_DB for bins in _BAND_BINS], axis=1
    )


def surviving_band_counts(
    mic: np.ndarray, cancelled: np.ndarray, params: EchoParams = DEFAULT_PARAMS
) -> np.ndarray:
    """Per frame, how many bands kept audible energy through cancellation."""
    mic_bands = _band_db(mic)
    can_bands = _band_db(cancelled)
    kept = (can_bands > params.band_audible_dbfs) & (mic_bands - can_bands < params.band_survive_db)
    return np.count_nonzero(kept, axis=1).astype(np.int16)


def _frame_db(samples: np.ndarray) -> np.ndarray:
    """Per-frame energy in dBFS of a float signal whose length is a frame multiple."""
    frames = samples.reshape(-1, FRAME_SAMPLES).astype(np.float64)
    return 10.0 * np.log10(np.mean(frames * frames, axis=1) + 1e-12)


@dataclass(frozen=True, slots=True)
class FrameFeatures:
    mic_db: np.ndarray
    cancelled_db: np.ndarray
    ref_db: np.ndarray
    active: np.ndarray  # bool: canceller ran for this frame
    bands: np.ndarray  # int: bands that survived cancellation (``surviving_band_counts``)


def frame_features(
    mic: np.ndarray,
    reference: np.ndarray,
    cancelled: np.ndarray,
    active: np.ndarray,
    params: EchoParams = DEFAULT_PARAMS,
) -> FrameFeatures:
    """Features for whole frames of aligned float signals (full scale 1.0)."""
    n = (min(mic.size, reference.size, cancelled.size) // FRAME_SAMPLES) * FRAME_SAMPLES
    return FrameFeatures(
        mic_db=_frame_db(mic[:n]),
        cancelled_db=_frame_db(cancelled[:n]),
        ref_db=_frame_db(reference[:n]),
        active=np.asarray(active[: n // FRAME_SAMPLES], dtype=bool),
        bands=surviving_band_counts(mic[:n], cancelled[:n], params),
    )


def _trailing(values: np.ndarray, width: int, reduce: Callable[..., np.ndarray], fill: float) -> np.ndarray:
    """``out[k] = reduce(values[k-width+1 .. k])`` (window clipped at the start)."""
    width = max(1, int(width))
    if values.size == 0 or width == 1:
        return values.copy()
    padded = np.concatenate([np.full(width - 1, fill), values])
    return reduce(np.lib.stride_tricks.sliding_window_view(padded, width), axis=1)


def _dilate(flags: np.ndarray, radius: int) -> np.ndarray:
    out = flags.copy()
    for shift in range(1, min(radius, max(0, flags.size - 1)) + 1):
        out[shift:] |= flags[:-shift]
        out[:-shift] |= flags[shift:]
    return out


def _run_length(flags: np.ndarray) -> np.ndarray:
    """Length of the run of set flags each frame belongs to (0 where unset)."""
    edges = np.diff(np.concatenate([[0], flags.astype(np.int8), [0]]))
    starts, ends = np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)
    out = np.zeros(flags.size, dtype=np.int64)
    for start, end in zip(starts, ends):
        out[start:end] = end - start
    return out


def _near(flags: np.ndarray, radius: int) -> np.ndarray:
    """``out[k]``: some flag within ``radius`` frames of ``k`` (clipped at the ends)."""
    counts = np.concatenate([[0], np.cumsum(flags, dtype=np.int64)])
    idx = np.arange(flags.size)
    return counts[np.minimum(idx + radius + 1, flags.size)] - counts[np.maximum(idx - radius, 0)] > 0


def candidate_frames(features: FrameFeatures, params: EchoParams = DEFAULT_PARAMS) -> tuple[np.ndarray, np.ndarray]:
    """Per-frame ``(echo_candidate, surviving_speech)`` for active frames."""
    active = features.active
    ref_recent = _trailing(features.ref_db, params.ref_hold_frames, np.max, -np.inf) >= params.ref_active_dbfs
    audible = (features.mic_db > params.silence_dbfs) & (features.cancelled_db > params.silence_dbfs)
    cancelled = np.where(active & audible, features.cancelled_db, np.inf)
    floor = _trailing(cancelled, params.floor_frames, np.min, np.inf)
    removed = features.mic_db - features.cancelled_db
    survived = (
        active
        & (features.cancelled_db - floor >= params.residual_db)
        & (removed < params.survive_max_removed_db)
    )
    # Survival with no speech-like (broadband) survival nearby is residual echo.
    broad = survived & (features.bands >= params.broad_bands) & (_run_length(survived) >= params.confirm_min_run)
    surviving = survived & _near(broad, params.confirm_frames)
    residual = survived & ~surviving
    candidate = active & ref_recent & (((removed >= params.suppression_db) & ~survived) | residual)
    return candidate, surviving


def decide_echo(features: FrameFeatures, params: EchoParams = DEFAULT_PARAMS) -> np.ndarray:
    """Batch echo decision per frame: a candidate not next to surviving speech."""
    candidate, surviving = candidate_frames(features, params)
    return candidate & ~_dilate(surviving, params.protect_frames)


# --------------------------------------------------------------------------- #
# Mask
# --------------------------------------------------------------------------- #


class EchoMask:
    """Per-frame echo flags on the meeting timeline (frame k = samples 160k..)."""

    def __init__(self, flags: Iterable[bool] | np.ndarray = ()) -> None:
        self._lock = threading.Lock()
        self._flags = bytearray(np.asarray(list(flags), dtype=bool).astype(np.uint8).tobytes())

    def extend(self, flags: np.ndarray) -> None:
        with self._lock:
            self._flags.extend(np.asarray(flags, dtype=np.uint8).tobytes())

    @property
    def frames(self) -> int:
        with self._lock:
            return len(self._flags)

    @property
    def echo_frames(self) -> int:
        with self._lock:
            return int(np.count_nonzero(np.frombuffer(bytes(self._flags), dtype=np.uint8)))

    def flags(self, start_frame: int = 0, end_frame: int | None = None) -> np.ndarray:
        with self._lock:
            end = len(self._flags) if end_frame is None else min(end_frame, len(self._flags))
            if end <= start_frame:
                return np.zeros(0, dtype=bool)
            return np.frombuffer(bytes(self._flags[start_frame:end]), dtype=np.uint8).astype(bool)

    def apply(self, samples: np.ndarray, start_sample: int) -> np.ndarray:
        """Copy of ``samples`` (starting at ``start_sample``) with echo frames zeroed."""
        out = np.array(samples, copy=True)
        if out.size == 0:
            return out
        end_sample = start_sample + out.size
        first = start_sample // FRAME_SAMPLES
        last = (end_sample + FRAME_SAMPLES - 1) // FRAME_SAMPLES
        flags = self.flags(first, last)
        for offset in np.flatnonzero(flags):
            frame = first + int(offset)
            lo = max(frame * FRAME_SAMPLES, start_sample) - start_sample
            hi = min((frame + 1) * FRAME_SAMPLES, end_sample) - start_sample
            out[lo:hi] = 0.0
        return out


# --------------------------------------------------------------------------- #
# Streaming gate
# --------------------------------------------------------------------------- #


EngineFactory = Callable[[], "FrameCanceller | None"]


class EchoGate:
    """Streaming echo decisions for one meeting.

    ``push`` receives every committed sample of both channels from sample 0,
    in order and in equal lengths (int16 or float). ``set_active`` turns the
    canceller on or off from the next frame boundary; each active span gets a
    fresh engine so a replay over stored audio reproduces it. ``decided`` is
    the timeline sample up to which ``mask`` is final; ``finish`` decides the
    rest. Not thread-safe: the capture session calls it under its lock.
    """

    def __init__(
        self,
        engine_factory: EngineFactory = create_aec3,
        *,
        params: EchoParams = DEFAULT_PARAMS,
        latency_samples: int = AEC3_LATENCY_SAMPLES,
        active: bool = True,
    ) -> None:
        self._engine_factory = engine_factory
        self._params = params
        self._mic_delay = max(0, int(params.engine_mic_delay_samples))
        self._latency = int(latency_samples) + self._mic_delay
        self._engine_mic = np.zeros(0, dtype=np.int16)  # delayed mic awaiting the engine
        self._latency_frames = -(-self._latency // FRAME_SAMPLES)
        self.mask = EchoMask()
        self._want_active = active
        # Timeline sample from which an open span is replaced by a fresh one
        # (the microphone changed device mid-meeting).
        self._restart_at: int | None = None
        self._engine: FrameCanceller | None = None
        self._span_start: int | None = None
        self.spans: list[list[int]] = []  # [start_sample, end_sample]; end -1 while open
        self.failed = False
        self.unavailable = False
        self._finished = False
        # Input not yet a whole frame.
        self._mic_rem = np.zeros(0, dtype=np.int16)
        self._ref_rem = np.zeros(0, dtype=np.int16)
        self._frame = 0  # next input frame index
        # Engine output for the open span, waiting for latency compensation.
        self._out_pending = np.zeros(0, dtype=np.int16)
        self._mic_pending: list[np.ndarray] = []   # raw mic frames awaiting their output
        self._ref_db_pending: list[float] = []
        # Feature history (frames ``_hist_start ..``), for lookback/lookahead.
        self._hist_start = 0
        self._mic_db: list[float] = []
        self._can_db: list[float] = []
        self._ref_db: list[float] = []
        self._act: list[bool] = []
        self._bands: list[int] = []

    # -- control ----------------------------------------------------------- #

    @property
    def active(self) -> bool:
        return self._engine is not None

    @property
    def ran(self) -> bool:
        return bool(self.spans)

    def set_active(self, active: bool) -> None:
        """Run (or stop) the canceller from the next frame boundary."""
        self._want_active = bool(active)

    def restart_at(self, sample: int) -> None:
        """Give the canceller a fresh engine from the first frame at or after
        ``sample``: the open span ends there and a new one starts, so a replay
        over stored audio (one engine per span) does the same. No effect while
        inactive."""
        self._restart_at = max(0, int(sample))

    @property
    def decided(self) -> int:
        """Timeline samples whose echo decision is final."""
        return self.mask.frames * FRAME_SAMPLES

    # -- input ------------------------------------------------------------- #

    @staticmethod
    def _as_i16(block: np.ndarray) -> np.ndarray:
        block = np.asarray(block).reshape(-1)
        if block.dtype == np.int16:
            return block
        return np.clip(np.round(block.astype(np.float64) * 32767.0), -32768, 32767).astype(np.int16)

    def push(self, mic: np.ndarray, reference: np.ndarray) -> None:
        if self._finished:
            raise RuntimeError("echo gate finished")
        mic16, ref16 = self._as_i16(mic), self._as_i16(reference)
        if mic16.size != ref16.size:
            raise ValueError("mic and reference blocks must be the same length")
        mic16 = np.concatenate([self._mic_rem, mic16]) if self._mic_rem.size else mic16
        ref16 = np.concatenate([self._ref_rem, ref16]) if self._ref_rem.size else ref16
        whole = (mic16.size // FRAME_SAMPLES) * FRAME_SAMPLES
        for pos in range(0, whole, FRAME_SAMPLES):
            self._frame_in(mic16[pos : pos + FRAME_SAMPLES], ref16[pos : pos + FRAME_SAMPLES])
        self._mic_rem = mic16[whole:].copy()
        self._ref_rem = ref16[whole:].copy()
        self._decide(final=False)

    def finish(self) -> None:
        """Close any span and decide every pushed frame (a partial frame is not echo)."""
        if self._finished:
            return
        self._close_span()
        self._decide(final=True)
        if self._mic_rem.size:
            self.mask.extend(np.zeros(1, dtype=bool))
            self._mic_rem = np.zeros(0, dtype=np.int16)
            self._ref_rem = np.zeros(0, dtype=np.int16)
        self._finished = True

    # -- frames ------------------------------------------------------------ #

    def _open_span(self) -> None:
        engine = None
        try:
            engine = self._engine_factory()
        except Exception as exc:  # noqa: BLE001 - engine failure disables AEC
            logger.warning("meeting echo cancellation init failed error_type=%s", type(exc).__name__)
        if engine is None:
            self.unavailable = True
            self._want_active = False
            return
        self._engine = engine
        self._span_start = self._frame * FRAME_SAMPLES
        self.spans.append([self._span_start, -1])
        self._out_pending = np.zeros(0, dtype=np.int16)
        self._engine_mic = np.zeros(self._mic_delay, dtype=np.int16)

    def _close_span(self) -> None:
        if self._engine is None:
            return
        # Drain the engine latency with silent frames so every span frame has
        # its cancelled output; the drain is part of the span, so a replay
        # over stored audio performs exactly the same calls.
        zeros = np.zeros(FRAME_SAMPLES, dtype=np.int16)
        for _ in range(self._latency_frames):
            if self._engine is None:
                return  # failed while draining; _stop_engine closed the span
            self._run_engine(zeros, zeros)
        self._stop_engine()

    def _stop_engine(self) -> None:
        self._engine = None
        if self.spans and self.spans[-1][1] == -1:
            self.spans[-1][1] = self._frame * FRAME_SAMPLES
        self._span_start = None
        # Frames still waiting for output (only after an engine failure).
        while self._mic_pending:
            mic = self._mic_pending.pop(0)
            self._append_features(mic, mic, self._ref_db_pending.pop(0), active=False)

    def _frame_in(self, mic: np.ndarray, ref: np.ndarray) -> None:
        if self._restart_at is not None and self._frame * FRAME_SAMPLES >= self._restart_at:
            self._restart_at = None
            self._close_span()
        if self._want_active and self._engine is None and not self.unavailable:
            self._open_span()
        elif not self._want_active and self._engine is not None:
            self._close_span()
        ref_db = float(_frame_db(ref.astype(np.float64) / _INT16_FULL_SCALE)[0])
        if self._engine is None:
            self._append_features(mic, mic, ref_db, active=False)
        else:
            self._mic_pending.append(mic)
            self._ref_db_pending.append(ref_db)
            self._run_engine(mic, ref)
        self._frame += 1

    def _run_engine(self, mic: np.ndarray, ref: np.ndarray) -> None:
        engine = self._engine
        assert engine is not None
        if self._mic_delay:
            delayed = np.concatenate([self._engine_mic, mic])
            mic, self._engine_mic = delayed[:FRAME_SAMPLES], delayed[FRAME_SAMPLES:]
        try:
            out = np.asarray(engine.process(mic, ref), dtype=np.int16).reshape(-1)
            if out.size != FRAME_SAMPLES:
                raise ValueError("engine returned a partial frame")
        except Exception as exc:  # noqa: BLE001 - runtime failure stops AEC for the meeting
            logger.warning("meeting echo cancellation failed error_type=%s", type(exc).__name__)
            self.failed = True
            self._want_active = False
            self._stop_engine()
            return
        self._out_pending = np.concatenate([self._out_pending, out])
        # Cancelled sample i of the span is engine output i + latency.
        while self._mic_pending and self._out_pending.size >= self._latency + FRAME_SAMPLES:
            cancelled = self._out_pending[self._latency : self._latency + FRAME_SAMPLES]
            self._out_pending = self._out_pending[FRAME_SAMPLES:]
            self._append_features(self._mic_pending.pop(0), cancelled, self._ref_db_pending.pop(0), active=True)

    def _append_features(self, mic: np.ndarray, cancelled: np.ndarray, ref_db: float, *, active: bool) -> None:
        mic_f = mic.astype(np.float64) / _INT16_FULL_SCALE
        can_f = cancelled.astype(np.float64) / _INT16_FULL_SCALE
        self._mic_db.append(float(_frame_db(mic_f)[0]))
        self._can_db.append(float(_frame_db(can_f)[0]))
        self._ref_db.append(ref_db)
        self._act.append(bool(active))
        self._bands.append(int(surviving_band_counts(mic_f, can_f, self._params)[0]) if active else 0)

    # -- decisions ------------------------------------------------------- #

    def _decide(self, *, final: bool) -> None:
        """Extend the mask over frames whose lookahead is complete."""
        params = self._params
        have = self._hist_start + len(self._mic_db)  # frames with features
        target = have if final else have - params.lookahead_frames
        done = self.mask.frames
        if target <= done:
            return
        back = params.lookback_frames
        lo = max(self._hist_start, done - back)
        sl = slice(lo - self._hist_start, None)
        features = FrameFeatures(
            mic_db=np.asarray(self._mic_db[sl]),
            cancelled_db=np.asarray(self._can_db[sl]),
            ref_db=np.asarray(self._ref_db[sl]),
            active=np.asarray(self._act[sl], dtype=bool),
            bands=np.asarray(self._bands[sl], dtype=np.int16),
        )
        echo = decide_echo(features, params)
        self.mask.extend(echo[done - lo : target - lo])
        # Keep only the history later decisions can still look back on.
        keep_from = max(self._hist_start, target - back)
        drop = keep_from - self._hist_start
        if drop > 0:
            del self._mic_db[:drop], self._can_db[:drop], self._ref_db[:drop], self._act[:drop], self._bands[:drop]
            self._hist_start = keep_from


# --------------------------------------------------------------------------- #
# Replay over stored audio
# --------------------------------------------------------------------------- #


def replay_mask(
    read: Callable[[str, int, int], np.ndarray],
    frames: int,
    spans: Iterable[Iterable[int]],
    *,
    engine_factory: EngineFactory = create_aec3,
    params: EchoParams = DEFAULT_PARAMS,
    block_samples: int = SAMPLE_RATE * 10,
) -> EchoMask | None:
    """Recompute a meeting's echo mask from its stored raw channels.

    ``read(channel, start, end)`` returns float32 samples; ``spans`` are the
    recorded ``[start, end]`` pairs (``end`` -1 means "to the end", as left
    by a crash). Returns ``None`` when the engine is unavailable or no span
    ran, so callers transcribe the raw microphone as before.
    """
    ordered = sorted(
        (int(s), frames if int(e) < 0 else min(int(e), frames))
        for s, e in (tuple(span) for span in spans)
    )
    ordered = [(s, e) for s, e in ordered if e > s]
    if not ordered or not aec_available_for(engine_factory):
        return None
    gate = EchoGate(engine_factory, params=params, active=False)
    pos = 0
    for start, end in ordered + [(frames, frames)]:
        for seg_start, seg_end, on in ((pos, start, False), (start, end, True)):
            if seg_end <= seg_start:
                continue
            if on and gate.active:
                # Adjacent spans: live, ``restart_at`` closed the engine here
                # and opened a fresh one, so replay does the same.
                gate.restart_at(seg_start)
            gate.set_active(on)
            for lo in range(seg_start, seg_end, block_samples):
                hi = min(seg_end, lo + block_samples)
                gate.push(read("mic", lo, hi), read("computer", lo, hi))
        pos = max(pos, end)
    gate.finish()
    if gate.unavailable and not gate.ran:
        return None
    return gate.mask


def aec_available_for(engine_factory: EngineFactory) -> bool:
    """``aec_available`` for the default factory; injected factories are trusted."""
    return engine_factory is not create_aec3 or aec_available()


__all__ = [
    "AEC3_LATENCY_SAMPLES",
    "BAND_EDGES_HZ",
    "DEFAULT_PARAMS",
    "ENGINE_NAME",
    "FRAME_SAMPLES",
    "EchoGate",
    "EchoMask",
    "EchoParams",
    "FrameCanceller",
    "FrameFeatures",
    "OutputRoute",
    "aec_available",
    "candidate_frames",
    "combine_output_routes",
    "create_aec3",
    "decide_echo",
    "frame_features",
    "replay_mask",
    "route_needs_aec",
    "surviving_band_counts",
]
