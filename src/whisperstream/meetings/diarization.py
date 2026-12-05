"""Speaker diarization interface shared by every engine.

A ``Diarizer`` takes a prepared 16 kHz mono PCM16 WAV and returns timed speaker
turns; a ``DiarizerStream`` labels one channel live during a meeting. The
engines (Nemotron 3 on Windows and Mac) raise the typed errors below.

DO NOT LOG paths, turn timings or speaker counts per meeting; failures are
reported by exception class only.
"""
from __future__ import annotations

import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

SAMPLE_RATE = 16000


class DiarizationError(RuntimeError):
    """Base class for diarization failures."""


class DiarizationModelMissing(DiarizationError):
    """The engine's runtime or model is absent or unusable."""


class DiarizationAudioError(DiarizationError):
    """The input is not a readable 16 kHz mono PCM16 WAV."""


class DiarizationWorkerCrashed(DiarizationError):
    """The diarization child or helper exited before replying."""


class DiarizationTimeout(DiarizationError):
    """The diarization child did not reply in time."""


class DiarizationFailed(DiarizationError):
    """The child reported an error or returned an invalid result."""


@dataclass(frozen=True, slots=True)
class SpeakerTurn:
    start: float
    end: float
    speaker: int


@runtime_checkable
class Diarizer(Protocol):
    """Every engine's contract: a 16 kHz mono PCM16 WAV in, timed turns out.

    ``options`` is whatever the engine's ``ensure`` returned. Speaker labels are
    non-negative ints, stable within one call; the caller renumbers them.
    """

    def diarize(self, wav_path: Path, options: Any) -> list[SpeakerTurn]: ...


@runtime_checkable
class DiarizerStream(Protocol):
    """One channel's live diarization during a meeting (optional per engine).

    ``feed`` receives the channel's 16 kHz mono samples (int16 or float), in
    order and without gaps from sample 0: the same stored, gap-filled,
    echo-masked audio the after-meeting pass reads. ``poll`` returns turns
    finished since the last poll; ``finish`` flushes and returns the rest. Turn
    times are absolute seconds from the start of the meeting, and speaker labels
    stay stable for the whole stream. ``close`` releases resources and is safe to
    call more than once. Any method may raise; the caller then falls back to the
    after-meeting pass.
    """

    def feed(self, samples: Any) -> None: ...

    def poll(self) -> list[SpeakerTurn]: ...

    def finish(self) -> list[SpeakerTurn]: ...

    def close(self) -> None: ...


def wav_duration_seconds(wav_path: Path) -> float:
    """Validate a diarization input and return its duration."""

    try:
        with wave.open(str(wav_path), "rb") as reader:
            if (reader.getnchannels(), reader.getsampwidth(), reader.getframerate()) != (1, 2, SAMPLE_RATE):
                raise DiarizationAudioError("diarization needs 16 kHz mono PCM16 audio")
            return reader.getnframes() / SAMPLE_RATE
    except DiarizationAudioError:
        raise
    except (OSError, EOFError, wave.Error) as exc:
        raise DiarizationAudioError("diarization audio is unreadable") from exc


def _parse_turns(payload: Any) -> list[SpeakerTurn]:
    raw = payload.get("turns") if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        raise DiarizationFailed("diarization result has no turns")
    turns: list[SpeakerTurn] = []
    for item in raw:
        if not (isinstance(item, list) and len(item) == 3):
            raise DiarizationFailed("diarization turn is malformed")
        start, end, speaker = item
        if (not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (start, end))
                or type(speaker) is not int or speaker < 0 or not 0 <= start < end):
            raise DiarizationFailed("diarization turn is malformed")
        turns.append(SpeakerTurn(float(start), float(end), speaker))
    return sorted(turns, key=lambda t: (t.start, t.end, t.speaker))


__all__ = [
    "DiarizationAudioError", "DiarizationError", "DiarizationFailed", "DiarizationModelMissing",
    "DiarizationTimeout", "DiarizationWorkerCrashed", "Diarizer", "DiarizerStream",
    "SpeakerTurn", "wav_duration_seconds",
]
