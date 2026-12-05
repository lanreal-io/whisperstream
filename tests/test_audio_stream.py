"""Streaming import decode and windowed transcription (screen-reader fixes, issue 7).

Long imports used to decode the whole file into memory under the 15-minute
upload limits. The streaming path must produce exactly what the whole-waveform
path produces, while holding only about one window of audio at a time.
"""
from __future__ import annotations

import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest

from whisperstream.chunking import (
    CHUNK_DURATION_SECONDS,
    CHUNK_OVERLAP_SECONDS,
    StreamCancelled,
    transcribe_stream,
    transcribe_waveform,
)
from whisperstream.stt_contracts import DetailedTranscriptionResult, SttCapabilities


class _RecordingManager:
    """Unaligned manager: one word per window derived from its exact content."""

    def __init__(self):
        self.calls: list[tuple[int, float]] = []

    def transcribe_chunk(self, audio, *, sample_rate):
        self.calls.append((int(audio.size), round(float(np.sum(audio, dtype=np.float64)), 6)))
        return f"w{len(self.calls)}x{audio.size}"


class _RecordingTimedManager(_RecordingManager):
    capabilities = SttCapabilities(final_alignment=True)

    def transcribe_chunk_detailed(self, audio, *, sample_rate):
        word = self.transcribe_chunk(audio, sample_rate=sample_rate)
        return DetailedTranscriptionResult(text=word, tokens=(" " + word,), timestamps=(5.0,))


def _blocks(audio: np.ndarray, size: int):
    for start in range(0, audio.size, size):
        yield audio[start : start + size]


@pytest.mark.parametrize("manager_type", [_RecordingManager, _RecordingTimedManager])
@pytest.mark.parametrize("seconds", [0, 0.5, 19.9, 20, 20.1, 38, 39.5, 45, 61.3, 125])
@pytest.mark.parametrize("block", [1, 4_801, 16_000, 80_000, 400_000])
def test_streaming_matches_whole_waveform(manager_type, seconds, block):
    sr = 16_000
    rng = np.random.default_rng(int(seconds * 10) + block)
    audio = rng.uniform(-1, 1, int(seconds * sr)).astype(np.float32)
    if block == 1 and audio.size > sr:
        pytest.skip("single-sample blocks are covered by the sub-second lengths")

    whole = manager_type()
    expected = transcribe_waveform(whole, audio, sr)
    streamed = manager_type()
    actual = transcribe_stream(streamed, _blocks(audio, block), sr)

    assert streamed.calls == whole.calls
    assert actual == expected


def test_streaming_holds_about_one_window():
    sr = 16_000
    window = int(CHUNK_DURATION_SECONDS * sr)
    sizes: list[int] = []

    class _Watcher(_RecordingManager):
        def transcribe_chunk(self, audio, *, sample_rate):
            sizes.append(audio.size)
            return super().transcribe_chunk(audio, sample_rate=sample_rate)

    def blocks():
        # 30 minutes of audio produced lazily, never materialized.
        for _ in range(30 * 60 // 5):
            yield np.zeros(5 * sr, dtype=np.float32)

    import whisperstream.chunking as chunking

    peak = 0
    original = chunking._StreamWindows._extend

    def tracking(self, block):
        nonlocal peak
        original(self, block)
        peak = max(peak, self.buffered)

    chunking._StreamWindows._extend = tracking
    try:
        transcribe_stream(_Watcher(), blocks(), sr)
    finally:
        chunking._StreamWindows._extend = original
    assert max(sizes) == window
    assert peak <= window + 5 * sr


def test_streaming_stops_when_cancelled():
    sr = 16_000
    manager = _RecordingManager()
    keep_going = iter([True, True, False])

    with pytest.raises(StreamCancelled):
        transcribe_stream(
            manager,
            _blocks(np.zeros(120 * sr, dtype=np.float32), sr),
            sr,
            should_continue=lambda: next(keep_going, False),
        )
    assert len(manager.calls) == 2


# --- source decoding -------------------------------------------------------------


def _write_wav(path: Path, samples: np.ndarray, sr: int, channels: int = 1) -> None:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(samples.astype("<i2").tobytes())


def test_wav_streams_at_native_rate_and_downmixes(tmp_path):
    from whisperstream.audio_stream import open_audio_stream

    sr = 44_100
    left = np.full(sr * 12, 1000, dtype=np.int16)
    right = np.full(sr * 12, 3000, dtype=np.int16)
    path = tmp_path / "stereo.wav"
    _write_wav(path, np.column_stack([left, right]).reshape(-1), sr, channels=2)

    with open_audio_stream(str(path)) as stream:
        assert stream.sample_rate == sr
        blocks = list(stream.blocks())
    audio = np.concatenate(blocks)
    assert audio.size == sr * 12
    assert np.allclose(audio, 2000 / 32768.0)
    assert max(block.size for block in blocks) < sr * 12


def test_long_wav_has_no_duration_limit(tmp_path):
    from whisperstream.audio_limits import MAX_AUDIO_SECONDS
    from whisperstream.audio_stream import open_audio_stream

    sr = 8_000
    seconds = MAX_AUDIO_SECONDS + 60
    path = tmp_path / "long.wav"
    _write_wav(path, np.zeros(sr * seconds, dtype=np.int16), sr)

    with open_audio_stream(str(path)) as stream:
        total = sum(block.size for block in stream.blocks())
    assert total == sr * seconds


def test_non_wav_nothing_can_open_is_unsupported(tmp_path, monkeypatch):
    from whisperstream.audio_stream import UnsupportedAudioFormat, open_audio_stream

    path = tmp_path / "clip.mp3"
    path.write_bytes(b"ID3" + b"\x00" * 64)

    def missing(*_args, **_kwargs):
        raise FileNotFoundError("ffmpeg")

    monkeypatch.setattr(subprocess, "Popen", missing)
    with pytest.raises(UnsupportedAudioFormat):
        with open_audio_stream(str(path)) as stream:
            list(stream.blocks())


def test_unreadable_wav_is_a_decode_error(tmp_path, monkeypatch):
    from whisperstream.audio_stream import AudioDecodeError, open_audio_stream

    path = tmp_path / "broken.wav"
    path.write_bytes(b"RIFF\x00\x00\x00\x00WAVEjunk")

    def missing(*_args, **_kwargs):
        raise FileNotFoundError("ffmpeg")

    # A WAV the native reader cannot parse falls back to the other decoders;
    # when none opens it, it is reported as unreadable, not as unsupported.
    monkeypatch.setattr(subprocess, "Popen", missing)
    with pytest.raises(AudioDecodeError) as caught:
        with open_audio_stream(str(path)) as stream:
            list(stream.blocks())
    assert type(caught.value) is AudioDecodeError


def test_ffmpeg_failure_exit_is_a_decode_error(tmp_path, monkeypatch):
    from whisperstream.audio_stream import AudioDecodeError, open_audio_stream

    class _Proc:
        def __init__(self, *_args, **_kwargs):
            import io

            self.stdout = io.BytesIO(b"\x00\x01" * 100)
            self.returncode = None

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            self.returncode = 1
            return 1

        def kill(self):
            self.returncode = -9

    monkeypatch.setattr(subprocess, "Popen", _Proc)
    path = tmp_path / "clip.m4a"
    path.write_bytes(b"\x00" * 16)
    with pytest.raises(AudioDecodeError):
        with open_audio_stream(str(path)) as stream:
            list(stream.blocks())


def test_closing_a_stream_stops_ffmpeg(tmp_path, monkeypatch):
    from whisperstream.audio_stream import open_audio_stream

    killed: list[bool] = []

    class _Proc:
        def __init__(self, *_args, **_kwargs):
            import io

            self.stdout = io.BytesIO(b"\x00\x00" * 16_000 * 30)
            self.returncode = None

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            if self.returncode is None:
                self.returncode = 0
            return self.returncode

        def kill(self):
            killed.append(True)
            self.returncode = -9

    monkeypatch.setattr(subprocess, "Popen", _Proc)
    path = tmp_path / "clip.mp3"
    path.write_bytes(b"\x00" * 16)
    with open_audio_stream(str(path)) as stream:
        assert stream.sample_rate == 16_000
        next(iter(stream.blocks()))
    assert killed == [True]


def test_constants_are_the_locked_live_window():
    assert (CHUNK_DURATION_SECONDS, CHUNK_OVERLAP_SECONDS) == (20.0, 2.0)
