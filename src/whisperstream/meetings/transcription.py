"""Meeting transcription worker and live transcript.

A meeting decodes on dictation's own STT manager through
``SharedMeetingEngine``: one worker child serves both, and dictation goes first.
No meeting decode starts while dictation records or processes; windows wait on
the capture session's dispatch thread and catch up afterwards. A meeting never
shuts the shared manager down.

The capture session hands each committed window of one channel (16 kHz mono
float32 with its absolute start time) to ``MeetingTranscriber.transcribe_window``
(the ``MeetingWindowConsumer`` protocol). The window is decoded with
``transcribe_chunk_detailed``, turned into absolute timed words, and its seam
with the channel's previous window resolved by time. Words become final once
no later window can overlap them, which is everything before the last
``overlap_hold`` seconds of the newest window; ``flush`` (or ``close``) commits
the remaining tails. Final words are grouped into provisional turns whose
speaker is the channel, appended to the encrypted store as one batch, and
broadcast as a ``meeting.transcript`` event. These words are both the live view
and the meeting's final words; the speaker pass re-attributes them later.

DO NOT LOG transcript text, word timings or per-meeting counts that describe
content. Failures are logged by exception class only.
"""
from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable
from typing import Any, Protocol, runtime_checkable

import numpy as np

from ..chunking import CHUNK_OVERLAP_SECONDS
from ..stt_contracts import DetailedTranscriptionResult
from .alignment import (
    DecodedWindow,
    merge_window_words,
    provisional_turns_by_channel,
    timed_words_from_result,
)
from .model import COMPUTER, MIC, MeetingPayload, TimedWord, Turn

MEETING_TRANSCRIPT_EVENT = "meeting.transcript"
SAMPLE_RATE = 16_000
CHANNELS = (MIC, COMPUTER)
# One retry absorbs a supervised worker recovery; a second failure skips the
# window so a meeting never stops on one bad decode.
DECODE_ATTEMPTS = 2

# Adjacent seam copies of one word can touch without overlapping (40 ms
# apart on real Parakeet output); they still count as the same word.
SEAM_REPEAT_TOLERANCE_S = 0.25

# Gap recovery. Parakeet TDT can skip a whole sentence inside a long window
# (a 20 s window of a three-voice clip lost "Then let's plan to ship on
# Thursday afternoon." while shorter windows over the same audio kept it).
# A stretch of a window with no words that still carries speech energy is
# decoded again on its own and its words fill the gap.
RECOVERY_MIN_GAP_S = 1.5
RECOVERY_PAD_S = 0.3
RECOVERY_MIN_VOICED_S = 0.5
_FRAME_S = 0.02
# A frame is voiced above this RMS, or above a share of the window's loud
# frames when that is higher, so steady room noise does not count as speech.
_VOICED_FLOOR_RMS = 0.005
_VOICED_SHARE_OF_LOUD = 0.1

# Repeat signal. A window whose words hold one short pattern repeated this many
# times in a row leaves a content-free log line (channel and count only); the
# words are kept unchanged. Real meeting and dictation windows repeat a pattern
# at most 3 times; echo-masked mic windows have looped to 50 and 82. Counting
# these windows shows how often loops get past the decoder's repetition guard
# (cohere2_onnx.loop_cut).
REPEAT_SIGNAL_MIN = 10
_REPEAT_MAX_PATTERN_WORDS = 12


@runtime_checkable
class MeetingWindowConsumer(Protocol):
    """Consumer side of committed capture windows (Task 2.2 produces them)."""

    def transcribe_window(
        self, audio: np.ndarray, *, channel: str, start: float
    ) -> tuple[Turn, ...]:
        """Transcribe one 16 kHz mono float32 window of ``channel``.

        ``start`` is the window's absolute time in seconds from the start of
        the meeting. Windows of one channel arrive in increasing start order
        and overlap by at most the consumer's hold. Returns the provisional
        turns committed by this call.
        """
        ...

    def flush(self) -> tuple[Turn, ...]:
        """Commit every held tail once no further windows will arrive."""
        ...


class MeetingSttEngine(Protocol):
    """The slice of ``SupervisedSttManager`` a meeting uses."""

    def transcribe_chunk_detailed(
        self, audio: np.ndarray, *, sample_rate: int = 16_000
    ) -> DetailedTranscriptionResult: ...

    def shutdown(self) -> None: ...


class MeetingTurnStore(Protocol):
    def append_meeting_turns(self, meeting_id: str, turns: list[Any]) -> int: ...


Broadcast = Callable[[dict[str, Any]], None]


class SharedMeetingEngine:
    """A meeting's view of dictation's STT manager, with dictation first.

    No meeting decode starts while ``dictation_busy()`` is true (recording or
    processing); the meeting's window dispatch waits and its backlog catches up
    afterwards. A decode already in flight when dictation starts is not
    interrupted, so dictation waits for at most one meeting window.

    ``manager()`` is read on every decode, so a model swap during a meeting
    applies to later windows. While dictation has no manager (a swap in
    progress, a startup load) the decode waits up to ``unavailable_timeout_s``
    and then raises, which fails the window like any decode error. After one
    such timeout later decodes fail at once until a manager returns, so a
    missing model never stalls the meeting's window dispatch.
    ``shutdown`` only ends this view; the shared manager belongs to dictation.
    """

    def __init__(
        self,
        *,
        manager: Callable[[], MeetingSttEngine | None],
        dictation_busy: Callable[[], bool],
        logger: logging.Logger,
        poll_s: float = 0.05,
        unavailable_timeout_s: float = 30.0,
    ) -> None:
        self._manager = manager
        self._dictation_busy = dictation_busy
        self._logger = logger
        self._poll_s = poll_s
        self._unavailable_timeout_s = unavailable_timeout_s
        self._closed = threading.Event()
        self._unavailable = False

    def transcribe_chunk_detailed(
        self, audio: np.ndarray, *, sample_rate: int = SAMPLE_RATE
    ) -> DetailedTranscriptionResult:
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        self._yield_to_dictation()
        engine = self._current_manager()
        return engine.transcribe_chunk_detailed(audio, sample_rate=sample_rate)

    def shutdown(self) -> None:
        self._closed.set()

    def _yield_to_dictation(self) -> None:
        if not self._dictation_busy():
            return
        started = time.perf_counter()
        while self._dictation_busy():
            if self._closed.wait(self._poll_s):
                raise RuntimeError("meeting STT view closed")
        self._logger.info(
            "meeting stt yielded to dictation duration_ms=%d",
            int((time.perf_counter() - started) * 1000),
        )

    def _current_manager(self) -> MeetingSttEngine:
        timeout = 0.0 if self._unavailable else self._unavailable_timeout_s
        deadline = time.monotonic() + timeout
        while True:
            if self._closed.is_set():
                raise RuntimeError("meeting STT view closed")
            engine = self._manager()
            if engine is not None:
                self._unavailable = False
                return engine
            if time.monotonic() >= deadline or self._closed.wait(self._poll_s):
                self._unavailable = True
                raise RuntimeError("no STT manager available")


def _turn_dicts(turns: tuple[Turn, ...]) -> list[dict[str, Any]]:
    # ============================================================================
    # TRANSCRIPT DATA - DO NOT LOG
    # MAKE SURE you do not log transcript data anywhere. If you add a new function
    # that receives, returns, or passes transcript text, COPY this banner to it.
    # ============================================================================
    return MeetingPayload(turns=turns).to_dict()["turns"]


def _norm(text: str) -> str:
    # ============================================================================
    # TRANSCRIPT DATA - DO NOT LOG
    # MAKE SURE you do not log transcript data anywhere. If you add a new function
    # that receives, returns, or passes transcript text, COPY this banner to it.
    # ============================================================================
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def _drop_seam_repeats(words: list[TimedWord], earlier: DecodedWindow) -> list[TimedWord]:
    """Drop a later window's copy of a word the earlier window already heard.

    Two windows can time one seam word a few hundred milliseconds apart, so
    their midpoints straddle the nearest-centre cut and both survive
    ``merge_window_words``. When adjacent words from different windows overlap
    in time, or come within ``SEAM_REPEAT_TOLERANCE_S`` of it, and match
    ignoring case and punctuation, keep the earlier window's copy, which was
    decoded with the preceding context.
    """
    # ============================================================================
    # TRANSCRIPT DATA - DO NOT LOG
    # MAKE SURE you do not log transcript data anywhere. If you add a new function
    # that receives, returns, or passes transcript text, COPY this banner to it.
    # ============================================================================
    from_earlier = {id(word) for word in earlier.words}
    kept: list[TimedWord] = []
    for word in words:
        if kept:
            last = kept[-1]
            if (
                (id(last) in from_earlier) != (id(word) in from_earlier)
                and word.start < last.end + SEAM_REPEAT_TOLERANCE_S
                and last.start < word.end + SEAM_REPEAT_TOLERANCE_S
                and _norm(word.text) == _norm(last.text)
            ):
                if id(word) in from_earlier:
                    kept[-1] = word
                continue
        kept.append(word)
    return kept


def longest_repeat_run(words: tuple[TimedWord, ...] | list[TimedWord]) -> int:
    """Most consecutive copies of any 1-12 word pattern, anywhere in ``words``.

    Words compare case- and punctuation-insensitively; a single word counts as
    one copy of itself, and an empty window as 0.
    """
    # ============================================================================
    # TRANSCRIPT DATA - DO NOT LOG
    # MAKE SURE you do not log transcript data anywhere. If you add a new function
    # that receives, returns, or passes transcript text, COPY this banner to it.
    # ============================================================================
    keys = [_norm(word.text) for word in words]
    n = len(keys)
    best = 1 if n else 0
    for size in range(1, min(_REPEAT_MAX_PATTERN_WORDS, n // 2) + 1):
        # Matching positions i where keys[i] == keys[i + size]; a run of m of
        # them in a row holds m // size + 1 consecutive copies.
        streak = 0
        for i in range(n - size):
            if keys[i] == keys[i + size]:
                streak += 1
                best = max(best, streak // size + 1)
            else:
                streak = 0
    return best


def _wordless_spans(
    words: tuple[TimedWord, ...], start: float, end: float
) -> list[tuple[float, float]]:
    """Stretches of ``start..end`` at least ``RECOVERY_MIN_GAP_S`` long with no word."""
    spans: list[tuple[float, float]] = []
    cursor = start
    for word in sorted(words, key=lambda w: (w.start, w.end)):
        if word.start - cursor >= RECOVERY_MIN_GAP_S:
            spans.append((cursor, word.start))
        cursor = max(cursor, word.end)
    if end - cursor >= RECOVERY_MIN_GAP_S:
        spans.append((cursor, end))
    return spans


def _voiced_frames(waveform: np.ndarray) -> np.ndarray:
    """Boolean per ``_FRAME_S`` frame: loud enough to be speech."""
    frame = int(_FRAME_S * SAMPLE_RATE)
    count = waveform.size // frame
    if count == 0:
        return np.zeros(0, dtype=bool)
    frames = waveform[: count * frame].reshape(count, frame).astype(np.float64)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    threshold = max(_VOICED_FLOOR_RMS, _VOICED_SHARE_OF_LOUD * float(np.percentile(rms, 95)))
    return rms > threshold


class _ChannelState:
    __slots__ = ("previous", "committed_until", "last_start")

    def __init__(self) -> None:
        self.previous: DecodedWindow | None = None
        # Words whose midpoint is before this time are already committed.
        self.committed_until = float("-inf")
        self.last_start: float | None = None


class MeetingTranscriber:
    """Decodes committed meeting windows into a stored, broadcast live transcript."""

    def __init__(
        self,
        *,
        engine: MeetingSttEngine,
        store: MeetingTurnStore,
        meeting_id: str,
        broadcast: Broadcast | None,
        logger: logging.Logger,
        overlap_hold: float = CHUNK_OVERLAP_SECONDS,
    ) -> None:
        if overlap_hold < 0:
            raise ValueError("overlap_hold must not be negative")
        self._engine = engine
        self._store = store
        self._meeting_id = meeting_id
        self._broadcast = broadcast
        self._logger = logger
        self._hold = float(overlap_hold)
        self._channels = {channel: _ChannelState() for channel in CHANNELS}
        self._words: list[TimedWord] = []
        # Serializes seam state, store order and event order. The decode runs
        # outside it; the engine serializes its own decodes.
        self._commit_lock = threading.Lock()
        self._closed = False
        self.failed_windows = 0
        self.store_failures = 0
        self.repeat_windows = 0

    # ------------------------------------------------------------ public API

    def transcribe_window(
        self, audio: np.ndarray, *, channel: str, start: float
    ) -> tuple[Turn, ...]:
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        if channel not in self._channels:
            raise ValueError("unknown meeting channel")
        if not np.isfinite(start) or start < 0:
            raise ValueError("window start must be a non-negative time")
        waveform = np.asarray(audio, dtype=np.float32)
        if waveform.ndim != 1:
            raise ValueError("meeting windows must be mono")
        with self._commit_lock:
            if self._closed:
                raise RuntimeError("meeting transcription is closed")
            state = self._channels[channel]
            if state.last_start is not None and start <= state.last_start:
                raise ValueError("windows of a channel must arrive in start order")
            state.last_start = float(start)

        duration = waveform.size / SAMPLE_RATE
        result = self._decode(waveform)
        if result is None:
            return ()
        words = timed_words_from_result(
            result, window_start=float(start), window_duration=duration, channel=channel
        )
        words = self._recover_gaps(waveform, words, start=float(start), channel=channel)
        repeats = longest_repeat_run(words)
        if repeats >= REPEAT_SIGNAL_MIN:
            with self._commit_lock:
                self.repeat_windows += 1
            self._logger.warning(
                "meeting window repeated words channel=%s repeats=%d", channel, repeats
            )
        window = DecodedWindow(float(start), float(start) + duration, channel, words)

        with self._commit_lock:
            candidates = merge_window_words(
                [state.previous, window] if state.previous is not None else [window]
            )
            if state.previous is not None:
                candidates = _drop_seam_repeats(candidates, state.previous)
            settle_before = window.end - self._hold
            settled = [
                word
                for word in candidates
                if state.committed_until <= word.midpoint < settle_before
            ]
            state.previous = window
            state.committed_until = max(state.committed_until, settle_before)
            return self._commit_locked(settled)

    def flush(self) -> tuple[Turn, ...]:
        """Commit every channel's held tail. Later windows remain allowed."""
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        with self._commit_lock:
            tails: list[TimedWord] = []
            for state in self._channels.values():
                if state.previous is None:
                    continue
                tails.extend(
                    word
                    for word in state.previous.words
                    if word.midpoint >= state.committed_until
                )
                state.committed_until = max(
                    state.committed_until, math.nextafter(state.previous.end, math.inf)
                )
            return self._commit_locked(tails)

    def words(self) -> list[TimedWord]:
        """Every committed word of every channel, ordered by time."""
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        with self._commit_lock:
            return sorted(self._words, key=lambda word: (word.start, word.end))

    def close(self) -> None:
        """Flush held tails, then shut the meeting's STT worker down. Idempotent."""
        with self._commit_lock:
            if self._closed:
                return
        self.flush()
        with self._commit_lock:
            if self._closed:
                return
            self._closed = True
        try:
            self._engine.shutdown()
        except Exception as exc:  # noqa: BLE001 - closing must not raise
            self._logger.warning(
                "meeting stt shutdown failed reason=%s", type(exc).__name__
            )

    # ------------------------------------------------------------ internals

    def _decode(self, waveform: np.ndarray) -> DetailedTranscriptionResult | None:
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        if waveform.size == 0:
            return DetailedTranscriptionResult(text="")
        for attempt in range(1, DECODE_ATTEMPTS + 1):
            try:
                return self._engine.transcribe_chunk_detailed(
                    waveform, sample_rate=SAMPLE_RATE
                )
            except Exception as exc:  # noqa: BLE001 - a window never stops a meeting
                self._logger.warning(
                    "meeting window decode failed attempt=%d reason=%s",
                    attempt,
                    type(exc).__name__,
                )
        with self._commit_lock:
            self.failed_windows += 1
        return None

    def _recover_gaps(
        self, waveform: np.ndarray, words: tuple[TimedWord, ...], *, start: float, channel: str
    ) -> tuple[TimedWord, ...]:
        """Decode wordless stretches that carry speech again, on their own.

        Only words whose midpoint falls inside the gap are added, so the
        padding never duplicates a neighbouring word. A failed recovery
        decode keeps the window's own words and does not count as a lost
        window.
        """
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        duration = waveform.size / SAMPLE_RATE
        gaps = _wordless_spans(words, start, start + duration)
        if not gaps:
            return words
        voiced = _voiced_frames(waveform)
        recovered: list[TimedWord] = []
        for gap_start, gap_end in gaps:
            first = int((gap_start - start) / _FRAME_S)
            last = int((gap_end - start) / _FRAME_S)
            if voiced[first:last].sum() * _FRAME_S < RECOVERY_MIN_VOICED_S:
                continue
            seg_start = max(start, gap_start - RECOVERY_PAD_S)
            seg_end = min(start + duration, gap_end + RECOVERY_PAD_S)
            segment = waveform[int((seg_start - start) * SAMPLE_RATE):int((seg_end - start) * SAMPLE_RATE)]
            try:
                result = self._engine.transcribe_chunk_detailed(segment, sample_rate=SAMPLE_RATE)
            except Exception as exc:  # noqa: BLE001 - the window's own words stand
                self._logger.warning("meeting gap decode failed reason=%s", type(exc).__name__)
                continue
            found = timed_words_from_result(
                result, window_start=seg_start, window_duration=segment.size / SAMPLE_RATE,
                channel=channel,
            )
            recovered.extend(w for w in found if gap_start < w.midpoint < gap_end)
        if not recovered:
            return words
        self._logger.info("meeting gap recovery result=recovered")
        return tuple(sorted((*words, *recovered), key=lambda word: (word.start, word.end)))

    def _commit_locked(self, words: list[TimedWord]) -> tuple[Turn, ...]:
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        if not words:
            return ()
        self._words.extend(words)
        turns = provisional_turns_by_channel(words)
        payload = _turn_dicts(turns)
        try:
            self._store.append_meeting_turns(self._meeting_id, payload)
        except Exception as exc:  # noqa: BLE001 - live view continues; words stay in memory
            self.store_failures += 1
            self._logger.warning(
                "meeting turns append failed reason=%s", type(exc).__name__
            )
        if self._broadcast is not None:
            try:
                self._broadcast(
                    {
                        "type": MEETING_TRANSCRIPT_EVENT,
                        "meeting_id": self._meeting_id,
                        "turns": payload,
                    }
                )
            except Exception as exc:  # noqa: BLE001 - delivery is best effort
                self._logger.debug(
                    "meeting transcript broadcast failed reason=%s", type(exc).__name__
                )
        return turns


__all__ = [
    "MEETING_TRANSCRIPT_EVENT",
    "MeetingSttEngine",
    "MeetingTranscriber",
    "MeetingTurnStore",
    "MeetingWindowConsumer",
    "SharedMeetingEngine",
]
