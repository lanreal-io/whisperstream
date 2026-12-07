"""Clock-free cut decisions for always-on dictation.

Fed per-frame speech probabilities (32 ms Silero frames) and per-frame RMS in
capture order, the segmenter decides where the continuous capture should be
split into dictation segments. It owns no audio, threads or timers: the caller
feeds it from a worker and applies each ``Cut`` with a capture rollover.

Cut kinds:
- ``pause``: speech followed by at least ``pause_s`` of non-speech.
- ``word_gap``: streaming only; after ``chunk_s`` in the segment, the first
  short non-speech run, split in its middle.
- ``forced``: streaming only; no gap within ``FALLBACK_S`` after ``chunk_s``,
  split at the least speech-like (then quietest) frame of that window.
- ``silence``: no speech for ``SILENCE_FLUSH_S``; dropped by the caller, it
  keeps memory bounded. ``PREROLL_S`` of audio stays with the next segment so
  a soft onset is not lost.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Literal, Sequence

SAMPLE_RATE = 16_000
FRAME_SAMPLES = 512
SPEECH_PROBABILITY = 0.5
MIN_SPEECH_FRAMES = 3  # ~96 ms, matches the admission gate's minimum
WORD_GAP_S = 0.25
FALLBACK_S = 3.0
SILENCE_FLUSH_S = 5.0
PREROLL_S = 0.5

_FPS = SAMPLE_RATE / FRAME_SAMPLES

CutReason = Literal["pause", "word_gap", "forced", "silence"]


def _frames(seconds: float) -> int:
    return max(1, math.ceil(seconds * _FPS - 1e-9))


@dataclass(frozen=True)
class Cut:
    split_sample: int  # absolute capture sample where the next segment begins
    had_speech: bool  # whether the segment before the split contains speech
    reason: CutReason


class AlwaysOnSegmenter:
    def __init__(self, *, pause_s: float, streaming: bool, chunk_s: float,
                 start_sample: int = 0) -> None:
        self._origin = int(start_sample)
        self._next_frame = 0
        self.update_settings(pause_s=pause_s, streaming=streaming, chunk_s=chunk_s)
        self._begin(0)

    @property
    def segment_has_speech(self) -> bool:
        """Whether the open segment (since the last cut) contains speech."""
        return self._speech_seen

    def restart(self, *, start_sample: int) -> None:
        """Start a fresh segment at ``start_sample``, forgetting all frames."""
        self._origin = int(start_sample)
        self._next_frame = 0
        self._begin(0)

    def update_settings(self, *, pause_s: float, streaming: bool, chunk_s: float) -> None:
        self._pause_frames = _frames(pause_s)
        self._streaming = bool(streaming)
        self._chunk_frames = _frames(chunk_s)

    def _begin(self, start_frame: int) -> None:
        self._seg_start = start_frame
        self._history: list[tuple[int, float, float]] = []
        self._speech_run = 0
        self._silence_run = 0
        self._speech_seen = False

    def feed(self, probabilities: Sequence[float], rms: Sequence[float]) -> list[Cut]:
        if len(probabilities) != len(rms):
            raise ValueError("probabilities and rms must have one value per frame")
        cuts: list[Cut] = []
        for probability, level in zip(probabilities, rms):
            record = (self._next_frame, float(probability), float(level))
            self._next_frame += 1
            queue = deque([record])
            while queue:
                decision = self._observe(queue.popleft())
                if decision is None:
                    continue
                split, reason = decision
                had_speech = self._speech_before(split)
                carried = [h for h in self._history if h[0] >= split]
                self._begin(split)
                queue.extendleft(reversed(carried))
                cuts.append(Cut(self._origin + split * FRAME_SAMPLES, had_speech, reason))
        return cuts

    def _speech_before(self, split: int) -> bool:
        run = 0
        for frame, probability, _ in self._history:
            if frame >= split:
                break
            run = run + 1 if probability >= SPEECH_PROBABILITY else 0
            if run >= MIN_SPEECH_FRAMES:
                return True
        return False

    def _observe(self, record: tuple[int, float, float]) -> tuple[int, CutReason] | None:
        frame, probability, _ = record
        self._history.append(record)
        if probability >= SPEECH_PROBABILITY:
            self._speech_run += 1
            self._silence_run = 0
            if self._speech_run >= MIN_SPEECH_FRAMES:
                self._speech_seen = True
        else:
            self._speech_run = 0
            self._silence_run += 1

        elapsed = frame - self._seg_start + 1
        if not self._speech_seen:
            if elapsed >= _frames(SILENCE_FLUSH_S):
                return frame + 1 - _frames(PREROLL_S), "silence"
            return None
        if self._silence_run >= self._pause_frames:
            return frame + 1, "pause"
        if not self._streaming or elapsed < self._chunk_frames:
            return None
        if self._silence_run >= _frames(WORD_GAP_S):
            return frame + 1 - self._silence_run // 2, "word_gap"
        if elapsed >= self._chunk_frames + _frames(FALLBACK_S):
            window_start = self._seg_start + self._chunk_frames
            window = [h for h in self._history if h[0] >= window_start]
            best = min(window, key=lambda h: (h[1], h[2], h[0]))
            return best[0], "forced"
        return None
