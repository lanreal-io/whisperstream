"""Shared diarization interface: input validation and turn parsing."""
from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from whisperstream.meetings.diarization import (
    DiarizationAudioError,
    DiarizationFailed,
    SpeakerTurn,
    _parse_turns,
    wav_duration_seconds,
)


def _write_wav(path: Path, samples: np.ndarray, rate: int = 16000, channels: int = 1) -> Path:
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(samples.astype("<i2").tobytes())
    return path


def test_wav_duration_of_a_16k_mono_pcm16_file(tmp_path):
    wav = _write_wav(tmp_path / "a.wav", np.zeros(24000, dtype=np.int16))
    assert wav_duration_seconds(wav) == pytest.approx(1.5)


@pytest.mark.parametrize("kind", ["missing", "stereo", "8k", "garbage"])
def test_unusable_audio_is_a_typed_error(tmp_path, kind):
    path = tmp_path / "bad.wav"
    if kind == "stereo":
        _write_wav(path, np.zeros(3200, dtype=np.int16), channels=2)
    elif kind == "8k":
        _write_wav(path, np.zeros(1600, dtype=np.int16), rate=8000)
    elif kind == "garbage":
        path.write_bytes(b"not a wav")
    with pytest.raises(DiarizationAudioError):
        wav_duration_seconds(path)


def test_turns_are_parsed_and_sorted():
    payload = {"turns": [[2.0, 3.0, 1], [0, 1.5, 0]]}
    assert _parse_turns(payload) == [SpeakerTurn(0.0, 1.5, 0), SpeakerTurn(2.0, 3.0, 1)]


@pytest.mark.parametrize("payload", [
    {"turns": [[0, 1]]}, {"turns": [[1.0, 0.5, 0]]}, {"turns": [[0, 1, -1]]},
    {"turns": [[0, 1, 1.5]]}, {"turns": [[True, 1, 0]]}, {"turns": "x"}, [],
])
def test_invalid_turn_payload_is_a_typed_failure(payload):
    with pytest.raises(DiarizationFailed):
        _parse_turns(payload)
