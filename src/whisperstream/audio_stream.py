"""Block-by-block audio decoding for file import.

Imports stream the file instead of decoding it whole, so length is not limited
by memory. Decoders are tried in order and the first that opens the file wins:

1. PCM WAV, read natively at its own sample rate.
2. miniaudio (bundled): MP3, FLAC, OGG Vorbis and other WAVs, at the file's
   own rate.
3. The OS decoder at 16 kHz: Media Foundation on Windows
   (``audio_decode_windows``), ExtAudioFile on Mac (``audio_decode_macos``).
   This is what reads M4A.
4. ffmpeg on PATH, at 16 kHz, for anything else (for example OGG Opus).

Falling back happens only when a decoder cannot open the file; a failure after
decoding started is an ``AudioDecodeError``. Blocks are float32 mono.

The HTTP upload path keeps ``main._load_audio_file`` and its limits.

This module never receives, returns, or logs transcript text.
"""
from __future__ import annotations

import logging
import queue
import subprocess
import sys
import threading
import wave
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

import numpy as np

BLOCK_SECONDS = 5
FFMPEG_SAMPLE_RATE = 16_000
# ffmpeg producing nothing for this long is treated as stuck, not slow.
FFMPEG_STALL_SECONDS = 120
_FFMPEG_FORMATS = "aac,mp3,mov,flac,ogg,wav,matroska"


class AudioDecodeError(RuntimeError):
    """The file could not be read as audio."""


class UnsupportedAudioFormat(AudioDecodeError):
    """No available decoder could open the file."""


class DecoderUnavailable(Exception):
    """A decoder cannot open this file; the next decoder should try."""


_logger = logging.getLogger(__name__)


class AudioStream:
    """An open audio source. ``blocks()`` yields float32 mono arrays."""

    sample_rate: int
    decoder: str = "unknown"

    def blocks(self) -> Iterator[np.ndarray]:  # pragma: no cover - interface
        raise NotImplementedError

    def close(self) -> None:  # pragma: no cover - interface
        pass


class _WavStream(AudioStream):
    decoder = "wav"

    def __init__(self, reader: wave.Wave_read) -> None:
        self._reader = reader
        self.sample_rate = reader.getframerate()
        self._channels = reader.getnchannels()
        self._width = reader.getsampwidth()

    def blocks(self) -> Iterator[np.ndarray]:
        frame_bytes = self._channels * self._width
        dtype, scale = (np.int16, 32768.0) if self._width == 2 else (np.int32, 2147483648.0)
        per_read = self.sample_rate * BLOCK_SECONDS
        while True:
            try:
                raw = self._reader.readframes(per_read)
            except (wave.Error, EOFError, OSError) as exc:
                raise AudioDecodeError("wav_read_failed") from exc
            # A truncated final frame is dropped rather than failing the file.
            raw = raw[: len(raw) - len(raw) % frame_bytes]
            if not raw:
                return
            data = np.frombuffer(raw, dtype=np.dtype(dtype).newbyteorder("<")).astype(np.float32) / scale
            if self._channels > 1:
                data = data.reshape(-1, self._channels).mean(axis=1, dtype=np.float32)
            yield data

    def close(self) -> None:
        self._reader.close()


class _MiniaudioStream(AudioStream):
    decoder = "miniaudio"

    def __init__(self, path: Path) -> None:
        import miniaudio

        try:
            info = miniaudio.get_file_info(str(path))
        except (miniaudio.MiniaudioError, OSError, ValueError):
            raise DecoderUnavailable("miniaudio") from None
        if not 0 < info.sample_rate <= 384_000 or info.nchannels < 1:
            raise DecoderUnavailable("miniaudio")
        self.sample_rate = info.sample_rate
        self._error_type = miniaudio.MiniaudioError
        # Mono at the file's own rate: miniaudio averages the channels and
        # does not resample.
        self._frames = miniaudio.stream_file(
            str(path),
            output_format=miniaudio.SampleFormat.FLOAT32,
            nchannels=1,
            sample_rate=info.sample_rate,
            frames_to_read=info.sample_rate * BLOCK_SECONDS,
        )

    def blocks(self) -> Iterator[np.ndarray]:
        try:
            for frames in self._frames:
                if len(frames):
                    yield np.frombuffer(frames, dtype=np.float32).copy()
        except self._error_type as exc:
            raise AudioDecodeError("miniaudio_decode_failed") from exc

    def close(self) -> None:
        self._frames.close()


class _FfmpegStream(AudioStream):
    decoder = "ffmpeg"

    def __init__(self, path: Path) -> None:
        self.sample_rate = FFMPEG_SAMPLE_RATE
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        try:
            self._proc = subprocess.Popen(
                [
                    "ffmpeg", "-nostdin", "-v", "error", "-threads", "1",
                    "-protocol_whitelist", "file,pipe",
                    "-format_whitelist", _FFMPEG_FORMATS,
                    "-i", str(path),
                    "-f", "s16le", "-acodec", "pcm_s16le",
                    "-ar", str(FFMPEG_SAMPLE_RATE), "-ac", "1", "-",
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
        except FileNotFoundError:
            raise DecoderUnavailable("ffmpeg") from None
        except OSError as exc:
            raise AudioDecodeError("ffmpeg_start_failed") from exc
        self._chunks: "queue.Queue[Optional[bytes]]" = queue.Queue(maxsize=4)
        self._stop = threading.Event()
        self._error: Optional[BaseException] = None
        self._reader = threading.Thread(target=self._pump, name="import-ffmpeg-reader", daemon=True)
        self._reader.start()

    def _put(self, item: Optional[bytes]) -> bool:
        while not self._stop.is_set():
            try:
                self._chunks.put(item, timeout=0.1)
                return True
            except queue.Full:
                continue
        return False

    def _pump(self) -> None:
        size = FFMPEG_SAMPLE_RATE * 2 * BLOCK_SECONDS
        try:
            while not self._stop.is_set():
                data = self._proc.stdout.read(size)
                if not data:
                    break
                if not self._put(data):
                    return
        except BaseException as exc:  # surfaced to the consumer as a decode error
            self._error = exc
        self._put(None)

    def blocks(self) -> Iterator[np.ndarray]:
        carry = b""
        while True:
            try:
                data = self._chunks.get(timeout=FFMPEG_STALL_SECONDS)
            except queue.Empty:
                raise AudioDecodeError("ffmpeg_stalled") from None
            if data is None:
                break
            data = carry + data
            usable = len(data) - len(data) % 2
            carry = data[usable:]
            if usable:
                yield np.frombuffer(data[:usable], dtype="<i2").astype(np.float32) / 32768.0
        if self._error is not None:
            raise AudioDecodeError("ffmpeg_read_failed") from self._error
        if self._proc.wait() != 0:
            raise AudioDecodeError("ffmpeg_decode_failed")

    def close(self) -> None:
        self._stop.set()
        if self._proc.poll() is None:
            self._proc.kill()
        try:
            self._proc.wait(timeout=5)
        except Exception:
            pass
        stdout = getattr(self._proc, "stdout", None)
        if stdout is not None:
            try:
                stdout.close()
            except Exception:
                pass
        self._reader.join(timeout=5)


def _open_wav(path: Path) -> Optional[_WavStream]:
    """Open a PCM WAV natively, or return None to let the fallbacks try it."""
    try:
        reader = wave.open(str(path), "rb")
    except (wave.Error, EOFError):
        return None
    if (
        reader.getsampwidth() not in (2, 4)
        or not 0 < reader.getframerate() <= 384_000
        or reader.getnchannels() < 1
    ):
        reader.close()
        return None
    return _WavStream(reader)


def _open_os_decoder(path: Path) -> AudioStream:
    if sys.platform == "win32":
        from .audio_decode_windows import MediaFoundationStream

        return MediaFoundationStream(path)
    if sys.platform == "darwin":
        from .audio_decode_macos import ExtAudioFileStream

        return ExtAudioFileStream(path)
    raise DecoderUnavailable("os")


_DECODERS = (
    ("miniaudio", _MiniaudioStream),
    ("os", _open_os_decoder),
    ("ffmpeg", _FfmpegStream),
)


def _open_fallback(path: Path) -> Optional[AudioStream]:
    """Return a stream from the first decoder that opens *path*, or None."""
    for name, opener in _DECODERS:
        try:
            return opener(path)
        except DecoderUnavailable:
            continue
        except AudioDecodeError:
            raise
        except Exception as exc:  # a broken decoder must not block the next one
            _logger.warning(
                "audio import decoder=%s status=open_failed error_type=%s",
                name,
                type(exc).__name__,
            )
    return None


@contextmanager
def open_audio_stream(path: str) -> Iterator[AudioStream]:
    """Open *path* for block decoding; always releases the decoder."""
    audio_path = Path(path)
    if not audio_path.is_file():
        raise AudioDecodeError("file_missing")
    is_wav = audio_path.suffix.lower() == ".wav"
    stream: Optional[AudioStream] = None
    if is_wav:
        try:
            stream = _open_wav(audio_path)
        except OSError as exc:
            raise AudioDecodeError("file_unreadable") from exc
    if stream is None:
        stream = _open_fallback(audio_path)
    if stream is None:
        # A .wav nothing can read is damaged, not an unsupported type.
        raise AudioDecodeError("wav_unsupported") if is_wav else UnsupportedAudioFormat("no_decoder")
    _logger.info("audio import decoder=%s sample_rate=%d", stream.decoder, stream.sample_rate)
    try:
        yield stream
    finally:
        stream.close()


class _Outcome:
    """A reader result that survives ``read_with``, which flattens exceptions."""

    __slots__ = ("value", "error")

    def __init__(self, value: "Optional[ImportedAudio]" = None, error: Optional[BaseException] = None) -> None:
        self.value = value
        self.error = error


class ImportedAudio:
    """A transcribed import: raw text, plus the audio when it is kept."""

    __slots__ = ("raw_text", "sample_rate", "samples")

    def __init__(self, raw_text: str, sample_rate: int, samples: Optional[np.ndarray]) -> None:
        self.raw_text = raw_text
        self.sample_rate = sample_rate
        # int16 mono at ``sample_rate`` when Save audio is on, else None.
        self.samples = samples


def _to_int16(block: np.ndarray) -> np.ndarray:
    return np.round(np.clip(block, -1.0, 1.0) * 32767.0).astype(np.int16)


def transcribe_audio_file(
    path: str,
    recognizer,
    *,
    keep_audio: bool,
    should_continue=None,
) -> ImportedAudio:
    """Decode *path* block by block and transcribe it in windows.

    Memory stays at about one window of audio unless *keep_audio*, in which
    case the audio is kept as int16 at its own rate for saving.
    """
    # ============================================================================
    # TRANSCRIPT DATA — DO NOT LOG
    # MAKE SURE you do not log transcript data anywhere. If you add a new function
    # that receives, returns, or passes transcript text, COPY this banner to it.
    # Use `log_transcription_event()` from whisperstream.logger for metadata only
    # (char count, word count, duration, stage name). Never pass `text`,
    # `transcription`, `transcript`, `processed`, or `chunk` as a logging arg.
    # ============================================================================
    from .chunking import transcribe_stream

    kept: list[np.ndarray] = []
    with open_audio_stream(path) as stream:
        def blocks() -> Iterator[np.ndarray]:
            for block in stream.blocks():
                if keep_audio:
                    kept.append(_to_int16(block))
                yield block

        raw_text = transcribe_stream(
            recognizer, blocks(), stream.sample_rate, should_continue=should_continue
        )
        sample_rate = stream.sample_rate
    samples = None
    if keep_audio:
        samples = np.concatenate(kept) if kept else np.zeros(0, dtype=np.int16)
    return ImportedAudio(raw_text, sample_rate, samples)


def capture_outcome(reader, *args, **kwargs) -> _Outcome:
    """Run *reader* and keep its exception for classification by the caller."""
    try:
        return _Outcome(value=reader(*args, **kwargs))
    except Exception as exc:  # re-raised by the caller outside read_with
        return _Outcome(error=exc)
