"""Always-on listening worker: capture tap -> streaming detector -> cuts.

The capture callback only enqueues blocks (``tap``). A daemon worker batches
them into whole 32 ms frames, asks the dedicated streaming speech detector for
per-frame probabilities, computes matching RMS, and feeds the clock-free
segmenter. Cut decisions and detector failure are reported through callbacks
on the worker thread; the app owns every capture and lifecycle action.

Never logs audio or transcript content.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Callable, Protocol

import numpy as np

from .always_on_segmenter import FRAME_SAMPLES, AlwaysOnSegmenter, Cut

BATCH_FRAMES = 5  # ~160 ms per detector round trip
# Room echo and output latency outlast the playback call; keep ignoring the
# microphone briefly after agent speech ends.
MUTE_TAIL_S = 0.4
_MAX_PENDING_BLOCKS = 2_000  # ~minutes of audio; a stalled detector ends the session


class StreamingDetector(Protocol):
    def stream_probabilities(self, audio: np.ndarray) -> list[float]: ...
    def stream_reset(self) -> None: ...
    def close(self) -> None: ...


class AlwaysOnListener:
    def __init__(
        self,
        *,
        detector: StreamingDetector,
        segmenter: AlwaysOnSegmenter,
        on_cut: Callable[[Cut], None],
        on_failure: Callable[[str], None],
        logger: logging.Logger,
        mute_provider: Callable[[], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._detector = detector
        self._segmenter = segmenter
        self._on_cut = on_cut
        self._on_failure = on_failure
        self._logger = logger
        # Items: an audio block, ("reset", sample) after agent speech, or None.
        self._queue: queue.Queue = queue.Queue(maxsize=_MAX_PENDING_BLOCKS)
        self._mute_provider = mute_provider
        self._clock = clock
        self._mute_until = 0.0
        self._was_muted = False
        self._processed = 0
        self._stop = threading.Event()
        self._settings_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._pending = np.empty(0, dtype=np.float32)
        self._overflowed = False

    @property
    def segment_has_speech(self) -> bool:
        return self._segmenter.segment_has_speech

    def update_settings(self, *, pause_s: float, streaming: bool, chunk_s: float) -> None:
        with self._settings_lock:
            self._segmenter.update_settings(
                pause_s=pause_s, streaming=streaming, chunk_s=chunk_s
            )

    def _muted(self) -> bool:
        provider = self._mute_provider
        now = self._clock()
        try:
            if provider is not None and provider():
                self._mute_until = now + MUTE_TAIL_S
        except Exception:  # noqa: BLE001 - a broken probe must not stop capture
            pass
        return now < self._mute_until

    def tap(self, mono: np.ndarray, start_sample: int) -> None:
        """Audio-thread entry: enqueue only, never block.

        While agent speech plays (plus a short tail) the block is replaced by
        silence so the agent's voice is never detected or transcribed. When
        it ends, a reset marker tells the worker to discard everything up to
        this block and start listening fresh.
        """
        if self._stop.is_set():
            return
        muted = self._muted()
        items: list = []
        if self._was_muted and not muted:
            items.append(("reset", int(start_sample)))
        self._was_muted = muted
        items.append(np.zeros_like(mono) if muted else mono)
        try:
            for item in items:
                self._queue.put_nowait(item)
        except queue.Full:
            self._overflowed = True

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="always-on-listener", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Signal the worker to exit. Never joins, so it is safe under app locks."""
        self._stop.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass

    def join(self, timeout: float) -> bool:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
            return not thread.is_alive()
        return True

    def _run(self) -> None:
        try:
            self._detector.stream_reset()
            while not self._stop.is_set():
                item = self._queue.get()
                if item is None or self._stop.is_set():
                    break
                if self._overflowed:
                    raise RuntimeError("listener fell behind capture")
                if isinstance(item, tuple):
                    self._reset_after_mute(item[1])
                    continue
                blocks = [self._pending, item]
                marker = None
                while len(blocks) < 64:
                    try:
                        extra = self._queue.get_nowait()
                    except queue.Empty:
                        break
                    if extra is None:
                        self._stop.set()
                        break
                    if isinstance(extra, tuple):
                        marker = extra
                        break
                    blocks.append(extra)
                audio = np.concatenate(blocks)
                usable = (audio.size // FRAME_SAMPLES) * FRAME_SAMPLES
                if (
                    usable < FRAME_SAMPLES * BATCH_FRAMES
                    and marker is None
                    and not self._stop.is_set()
                ):
                    self._pending = audio
                    continue
                self._pending = audio[usable:]
                self._process(audio[:usable])
                if marker is not None:
                    self._reset_after_mute(marker[1])
        except Exception as exc:  # noqa: BLE001 - any failure ends the session safely
            if not self._stop.is_set():
                self._logger.warning(
                    "always_on listener failed error_type=%s action=end_session",
                    type(exc).__name__,
                )
                self._on_failure(type(exc).__name__)
        finally:
            try:
                self._detector.close()
            except Exception:  # noqa: BLE001 - best-effort child shutdown
                pass

    def _reset_after_mute(self, sample: int) -> None:
        """Discard audio captured during agent speech and listen afresh."""
        self._pending = np.empty(0, dtype=np.float32)
        if not self._stop.is_set():
            self._on_cut(Cut(sample, False, "silence"))
        with self._settings_lock:
            self._segmenter.restart(start_sample=sample)
        self._processed = sample
        self._detector.stream_reset()

    def _process(self, frames_audio: np.ndarray) -> None:
        if not frames_audio.size:
            return
        self._processed += frames_audio.size
        probabilities = self._detector.stream_probabilities(frames_audio)
        frames = frames_audio.reshape(-1, FRAME_SAMPLES)
        if len(probabilities) != frames.shape[0]:
            raise ValueError("detector frame count mismatch")
        rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1))
        with self._settings_lock:
            cuts = self._segmenter.feed(probabilities, rms.tolist())
        for cut in cuts:
            if self._stop.is_set():
                return
            self._on_cut(cut)
