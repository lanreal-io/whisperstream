"""Import decoders that work without FFmpeg (native-audio-import).

Encoded files are made at test time with ffmpeg when it is installed (audio
formats are gitignored), then decoded with ffmpeg hidden, which is what a user
without FFmpeg gets. Chain order and the Mac binding are tested with fakes.
"""
from __future__ import annotations

import ctypes
import functools
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from whisperstream import audio_stream
from whisperstream.audio_stream import (
    AudioDecodeError,
    AudioStream,
    DecoderUnavailable,
    UnsupportedAudioFormat,
    open_audio_stream,
)

TONE_SECONDS = 2.0
_FFMPEG = shutil.which("ffmpeg")


@functools.cache
def _ffmpeg_encoders() -> frozenset[str]:
    """Encoder names this machine's ffmpeg was built with (builds differ by platform)."""
    listing = subprocess.run(
        [_FFMPEG, "-hide_banner", "-encoders"], capture_output=True, text=True, check=True
    ).stdout
    return frozenset(
        parts[1] for line in listing.splitlines()
        if len(parts := line.split()) >= 2 and len(parts[0]) == 6 and parts[0][0] == "A"
    )


def _tone(rate: int = 44_100) -> np.ndarray:
    t = np.arange(int(rate * TONE_SECONDS)) / rate
    return (0.5 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)


def _write_float_wav(path: Path, samples: np.ndarray, rate: int) -> None:
    """IEEE-float WAV, which the stdlib reader rejects."""
    data = samples.astype("<f4").tobytes()
    fmt = struct.pack("<HHIIHH", 3, 1, rate, rate * 4, 4, 32)
    path.write_bytes(
        b"RIFF" + struct.pack("<I", 4 + 8 + len(fmt) + 8 + len(data)) + b"WAVE"
        + b"fmt " + struct.pack("<I", len(fmt)) + fmt
        + b"data" + struct.pack("<I", len(data)) + data
    )


@pytest.fixture
def no_ffmpeg(monkeypatch):
    def missing(*_args, **_kwargs):
        raise FileNotFoundError("ffmpeg")

    monkeypatch.setattr(subprocess, "Popen", missing)


def _decode(path: Path) -> tuple[str, int, np.ndarray]:
    with open_audio_stream(str(path)) as stream:
        audio = np.concatenate(list(stream.blocks()))
        return stream.decoder, stream.sample_rate, audio


def test_float_wav_decodes_without_ffmpeg(tmp_path, no_ffmpeg):
    path = tmp_path / "float.wav"
    _write_float_wav(path, _tone(), 44_100)
    decoder, rate, audio = _decode(path)
    assert decoder == "miniaudio"
    assert rate == 44_100
    np.testing.assert_allclose(audio, _tone(), atol=1e-6)


_OS_DECODER = {"win32": "media_foundation", "darwin": "ext_audio_file"}.get(sys.platform)


@pytest.mark.skipif(_FFMPEG is None, reason="ffmpeg is needed to make encoded test files")
@pytest.mark.parametrize(
    ("suffix", "codec", "expected"),
    [
        ("mp3", ["-c:a", "libmp3lame"], "miniaudio"),
        ("flac", ["-c:a", "flac"], "miniaudio"),
        ("ogg", ["-c:a", "libvorbis"], "miniaudio"),
        ("m4a", ["-c:a", "aac"], _OS_DECODER),
        ("m4a", ["-c:a", "alac"], _OS_DECODER),
    ],
)
def test_encoded_formats_decode_without_ffmpeg(tmp_path, monkeypatch, suffix, codec, expected):
    if expected is None:
        pytest.skip("no OS decoder on this platform")
    # The encoder only makes the fixture. Homebrew's ffmpeg, for one, ships
    # without libvorbis; that says nothing about the app's decoder.
    if codec[-1] not in _ffmpeg_encoders():
        pytest.skip(f"this ffmpeg cannot encode {codec[-1]} test files")
    source = tmp_path / "tone.wav"
    _write_float_wav(source, _tone(), 44_100)
    encoded = tmp_path / f"tone.{suffix}"
    subprocess.run(
        [_FFMPEG, "-nostdin", "-v", "error", "-y", "-i", str(source), *codec, str(encoded)],
        check=True,
    )

    def missing(*_args, **_kwargs):
        raise FileNotFoundError("ffmpeg")

    monkeypatch.setattr(subprocess, "Popen", missing)
    decoder, rate, audio = _decode(encoded)
    assert decoder == expected
    # Encoder priming can add a few tens of milliseconds.
    assert abs(audio.size / rate - TONE_SECONDS) < 0.15
    assert 0.25 < float(np.sqrt(np.mean(audio**2))) < 0.45


def test_unreadable_file_without_ffmpeg_is_unsupported(tmp_path, no_ffmpeg):
    path = tmp_path / "clip.mp3"
    path.write_bytes(b"ID3" + b"\x00" * 64)
    with pytest.raises(UnsupportedAudioFormat):
        _decode(path)


class _FakeStream(AudioStream):
    decoder = "fake"
    sample_rate = 8_000

    def __init__(self, _path):
        self.closed = False

    def blocks(self):
        yield np.zeros(8, dtype=np.float32)

    def close(self):
        self.closed = True


def test_first_decoder_that_opens_the_file_wins(tmp_path, monkeypatch):
    tried: list[str] = []

    def unavailable(_path):
        tried.append("unavailable")
        raise DecoderUnavailable("x")

    def broken(_path):
        tried.append("broken")
        raise RuntimeError("native failure")

    def never(_path):
        tried.append("never")
        raise AssertionError("must not be tried")

    monkeypatch.setattr(
        audio_stream,
        "_DECODERS",
        (("a", unavailable), ("b", broken), ("c", _FakeStream), ("d", never)),
    )
    path = tmp_path / "clip.m4a"
    path.write_bytes(b"\x00")
    with open_audio_stream(str(path)) as stream:
        assert stream.decoder == "fake"
        opened = stream
    assert tried == ["unavailable", "broken"]
    assert opened.closed


def test_decode_errors_at_open_are_not_swallowed(tmp_path, monkeypatch):
    def failing(_path):
        raise AudioDecodeError("damaged")

    monkeypatch.setattr(audio_stream, "_DECODERS", (("a", failing), ("b", _FakeStream)))
    path = tmp_path / "clip.m4a"
    path.write_bytes(b"\x00")
    with pytest.raises(AudioDecodeError, match="damaged"):
        _decode(path)


def test_damaged_wav_nothing_opens_is_unreadable_not_unsupported(tmp_path, monkeypatch):
    def unavailable(_path):
        raise DecoderUnavailable("x")

    monkeypatch.setattr(audio_stream, "_DECODERS", (("a", unavailable),))
    path = tmp_path / "broken.wav"
    path.write_bytes(b"RIFF\x00\x00\x00\x00WAVEjunk")
    with pytest.raises(AudioDecodeError) as caught:
        _decode(path)
    assert type(caught.value) is AudioDecodeError


@pytest.mark.skipif(sys.platform != "win32", reason="Media Foundation is Windows only")
def test_media_foundation_rejects_non_audio_and_closes_cleanly(tmp_path):
    from whisperstream.audio_decode_windows import MediaFoundationStream

    path = tmp_path / "notes.m4a"
    path.write_text("not audio", encoding="utf-8")
    with pytest.raises(DecoderUnavailable):
        MediaFoundationStream(path)


@pytest.mark.skipif(sys.platform != "win32", reason="Media Foundation is Windows only")
def test_media_foundation_resamples_wav_to_16k_mono(tmp_path):
    import wave

    from whisperstream.audio_decode_windows import MediaFoundationStream

    path = tmp_path / "stereo.wav"
    tone = _tone(48_000)
    stereo = np.stack([tone, tone], axis=1)
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(2)
        writer.setsampwidth(2)
        writer.setframerate(48_000)
        writer.writeframes((stereo * 32767).astype("<i2").tobytes())
    stream = MediaFoundationStream(path)
    try:
        audio = np.concatenate(list(stream.blocks()))
    finally:
        stream.close()
        stream.close()  # idempotent
    assert stream.sample_rate == 16_000
    assert abs(audio.size / 16_000 - TONE_SECONDS) < 0.05


# --- Mac ExtAudioFile binding, with a fake AudioToolbox -----------------------


class _FakeCore:
    def __init__(self):
        self.released: list[int] = []

    def CFURLCreateFromFileSystemRepresentation(self, _alloc, path, length, _is_dir):
        assert len(path) == length
        return 0xC0FFEE

    def CFRelease(self, ref):
        self.released.append(ref)


class _FakeToolbox:
    def __init__(self, frames: int, *, open_status=0, format_status=0, read_status=0):
        self.remaining = frames
        self.open_status = open_status
        self.format_status = format_status
        self.read_status = read_status
        self.client_format = None
        self.disposed: list[int] = []

    def ExtAudioFileOpenURL(self, url, out):
        assert url == 0xC0FFEE
        if self.open_status == 0:
            out._obj.value = 0xF11E
        return self.open_status

    def ExtAudioFileSetProperty(self, handle, prop, size, data):
        from whisperstream.audio_decode_macos import AudioStreamBasicDescription

        assert prop == int.from_bytes(b"cfmt", "big")
        assert size == ctypes.sizeof(AudioStreamBasicDescription)
        self.client_format = AudioStreamBasicDescription.from_buffer_copy(data._obj)
        return self.format_status

    def ExtAudioFileRead(self, handle, frames_ref, buffers_ref):
        if self.read_status:
            return self.read_status
        frames = frames_ref._obj
        buffer = buffers_ref._obj.mBuffers[0]
        count = min(frames.value, self.remaining)
        payload = np.full(count, 0.25, dtype=np.float32).tobytes()
        ctypes.memmove(buffer.mData, payload, len(payload))
        frames.value = count
        self.remaining -= count
        return 0

    def ExtAudioFileDispose(self, handle):
        self.disposed.append(getattr(handle, "value", handle))
        return 0


def _mac_stream(monkeypatch, tmp_path, toolbox):
    from whisperstream import audio_decode_macos

    core = _FakeCore()
    monkeypatch.setattr(audio_decode_macos, "_libraries", lambda: (core, toolbox))
    path = tmp_path / "memo.m4a"
    path.write_bytes(b"\x00")
    return audio_decode_macos.ExtAudioFileStream(path), core


def test_mac_struct_layouts_match_audiotoolbox():
    from whisperstream.audio_decode_macos import (
        AudioBuffer,
        AudioBufferList,
        AudioStreamBasicDescription,
        client_format,
    )

    assert ctypes.sizeof(AudioStreamBasicDescription) == 40
    assert ctypes.sizeof(AudioBuffer) == 8 + ctypes.sizeof(ctypes.c_void_p)
    assert AudioBufferList.mBuffers.offset == ctypes.sizeof(ctypes.c_void_p)
    fmt = client_format()
    assert (fmt.mSampleRate, fmt.mChannelsPerFrame, fmt.mBitsPerChannel) == (16_000.0, 1, 32)
    assert fmt.mFormatID == int.from_bytes(b"lpcm", "big")
    assert fmt.mFormatFlags == 0b1001  # float, packed
    assert fmt.mBytesPerFrame == fmt.mBytesPerPacket == 4


def test_mac_reads_blocks_until_end_and_disposes_once(monkeypatch, tmp_path):
    toolbox = _FakeToolbox(frames=16_000 * 7)
    stream, core = _mac_stream(monkeypatch, tmp_path, toolbox)
    assert core.released == [0xC0FFEE]
    assert toolbox.client_format.mSampleRate == 16_000.0
    blocks = list(stream.blocks())
    assert [b.size for b in blocks] == [16_000 * 5, 16_000 * 2]
    assert np.all(np.concatenate(blocks) == np.float32(0.25))
    stream.close()
    stream.close()
    assert toolbox.disposed == [0xF11E]


def test_mac_open_failure_lets_the_next_decoder_try(monkeypatch, tmp_path):
    with pytest.raises(DecoderUnavailable):
        _mac_stream(monkeypatch, tmp_path, _FakeToolbox(frames=0, open_status=-43))


def test_mac_format_failure_disposes_the_file(monkeypatch, tmp_path):
    toolbox = _FakeToolbox(frames=0, format_status=1718449215)
    with pytest.raises(DecoderUnavailable):
        _mac_stream(monkeypatch, tmp_path, toolbox)
    assert toolbox.disposed == [0xF11E]


def test_mac_read_failure_is_a_decode_error(monkeypatch, tmp_path):
    stream, _core = _mac_stream(monkeypatch, tmp_path, _FakeToolbox(frames=10, read_status=-50))
    with pytest.raises(AudioDecodeError):
        list(stream.blocks())
    stream.close()
