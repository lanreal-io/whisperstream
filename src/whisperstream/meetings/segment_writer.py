"""Encrypted, segmented meeting audio under ``meetings/<id>/``.

A meeting recording is two aligned 16 kHz channels (``mic``, ``computer``)
written as one-minute segments plus a manifest. Every file is sealed with the
transcript store's data key (``TranscriptStore.seal_meeting_blob``), bound to
its meeting id and file label. Files are replaced atomically, and the open
segment is checkpointed every few seconds, so a crash loses at most the last
checkpoint interval. Each segment is self-describing, so ``rebuild_manifest``
can recover a recording from its segments alone.

Segment plaintext: ``MAGIC`` + little-endian u32 header length + JSON header
(index, start sample, frame count, rate, channels) + planar int16 samples, one
channel after the other.

Audio content is never logged; diagnostics carry counts and exception classes.
"""

from __future__ import annotations

import json
import logging
import re
import struct
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import numpy as np

from ..atomic_io import atomic_write_bytes
from ..transcript_store import MeetingStoreUnavailableError

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
CHANNELS: tuple[str, ...] = ("mic", "computer")
SEGMENT_SECONDS = 60
MANIFEST_LABEL = "manifest"
MANIFEST_FILE = "manifest.bin"
MANIFEST_VERSION = 1
SEGMENT_VERSION = 1
MAGIC = b"WSMSEG1\0"
_SEGMENT_RE = re.compile(r"seg-(\d{6})\.bin")
_INT16_SCALE = 32767.0


class SegmentStorageError(RuntimeError):
    """Sealed segments could not be persisted and the pending bound is exceeded."""


def segment_label(index: int) -> str:
    return f"seg-{index:06d}"


def segment_file(index: int) -> str:
    return f"{segment_label(index)}.bin"


def quantize(samples: np.ndarray) -> np.ndarray:
    """float32 [-1, 1] to int16 (the stored representation)."""
    clipped = np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0)
    return np.round(clipped * _INT16_SCALE).astype(np.int16)


def dequantize(samples: np.ndarray) -> np.ndarray:
    return (np.asarray(samples, dtype=np.int16).astype(np.float32)) / _INT16_SCALE


@dataclass(frozen=True, slots=True)
class SegmentInfo:
    index: int
    start: int
    frames: int


@dataclass(frozen=True, slots=True)
class DecodedSegment:
    info: SegmentInfo
    data: np.ndarray  # int16, shape (channels, frames)


def encode_segment(index: int, start: int, data: np.ndarray) -> bytes:
    """Plaintext bytes for one segment. ``data`` is int16 ``(channels, frames)``."""
    data = np.ascontiguousarray(data, dtype="<i2")
    if data.ndim != 2 or data.shape[0] != len(CHANNELS):
        raise ValueError("segment data must be (channels, frames)")
    header = json.dumps(
        {
            "v": SEGMENT_VERSION,
            "index": int(index),
            "start": int(start),
            "frames": int(data.shape[1]),
            "rate": SAMPLE_RATE,
            "channels": list(CHANNELS),
        },
        separators=(",", ":"),
    ).encode("ascii")
    return MAGIC + struct.pack("<I", len(header)) + header + data.tobytes()


def decode_segment(plaintext: bytes) -> DecodedSegment | None:
    """Parse segment plaintext; ``None`` if it is malformed."""
    try:
        if not plaintext.startswith(MAGIC):
            return None
        offset = len(MAGIC)
        (header_len,) = struct.unpack_from("<I", plaintext, offset)
        offset += 4
        header = json.loads(plaintext[offset : offset + header_len].decode("ascii"))
        offset += header_len
        if (
            header.get("v") != SEGMENT_VERSION
            or header.get("rate") != SAMPLE_RATE
            or header.get("channels") != list(CHANNELS)
        ):
            return None
        frames = int(header["frames"])
        payload = plaintext[offset:]
        if frames < 0 or len(payload) != frames * len(CHANNELS) * 2:
            return None
        data = np.frombuffer(payload, dtype="<i2").reshape(len(CHANNELS), frames).astype(np.int16)
        info = SegmentInfo(int(header["index"]), int(header["start"]), frames)
        if info.index < 0 or info.start < 0:
            return None
        return DecodedSegment(info, data)
    except (ValueError, KeyError, TypeError, struct.error, UnicodeDecodeError):
        return None


@dataclass
class Manifest:
    """Recording layout and capture status. Sealed like the segments."""

    segment_frames: int
    segments: list[SegmentInfo] = field(default_factory=list)
    frames: int = 0
    complete: bool = False
    recovered: bool = False
    mic_status: str = "active"
    computer_status: str = "active"
    discontinuities: list[dict[str, Any]] = field(default_factory=list)
    # Echo cancellation outcome: {"engine", "state", "spans": [[start, end]]},
    # end -1 while open; None when it was not requested. Content-free.
    echo_cancel: dict[str, Any] | None = None

    def to_json(self) -> bytes:
        return json.dumps(
            {
                "v": MANIFEST_VERSION,
                "rate": SAMPLE_RATE,
                "channels": list(CHANNELS),
                "segment_frames": self.segment_frames,
                "segments": [
                    {"index": s.index, "start": s.start, "frames": s.frames} for s in self.segments
                ],
                "frames": self.frames,
                "complete": self.complete,
                "recovered": self.recovered,
                "mic_status": self.mic_status,
                "computer_status": self.computer_status,
                "discontinuities": self.discontinuities,
                "echo_cancel": self.echo_cancel,
            },
            separators=(",", ":"),
        ).encode("utf-8")

    @classmethod
    def from_json(cls, raw: bytes) -> "Manifest | None":
        try:
            data = json.loads(raw.decode("utf-8"))
            if data.get("v") != MANIFEST_VERSION or data.get("channels") != list(CHANNELS):
                return None
            return cls(
                segment_frames=int(data["segment_frames"]),
                segments=[
                    SegmentInfo(int(s["index"]), int(s["start"]), int(s["frames"]))
                    for s in data["segments"]
                ],
                frames=int(data["frames"]),
                complete=bool(data["complete"]),
                recovered=bool(data.get("recovered", False)),
                mic_status=str(data.get("mic_status", "active")),
                computer_status=str(data.get("computer_status", "active")),
                discontinuities=list(data.get("discontinuities", [])),
                echo_cancel=data.get("echo_cancel") if isinstance(data.get("echo_cancel"), dict) else None,
            )
        except (ValueError, KeyError, TypeError, UnicodeDecodeError):
            return None


def _write_sealed(store: Any, meeting_dir: Path, meeting_id: str, label: str, name: str, plaintext: bytes) -> None:
    atomic_write_bytes(meeting_dir / name, store.seal_meeting_blob(meeting_id, label, plaintext))


def _read_segment_file(store: Any, meeting_id: str, path: Path, index: int) -> DecodedSegment | None:
    try:
        blob = path.read_bytes()
    except OSError:
        return None
    plaintext = store.open_meeting_blob(meeting_id, segment_label(index), blob)
    if plaintext is None:
        return None
    decoded = decode_segment(plaintext)
    if decoded is None or decoded.info.index != index:
        return None
    return decoded


def read_manifest(store: Any, meeting_id: str) -> Manifest | None:
    """Decrypt a meeting's manifest; ``None`` if absent or unreadable."""
    path = store.meeting_dir(meeting_id) / MANIFEST_FILE
    try:
        blob = path.read_bytes()
    except OSError:
        return None
    plaintext = store.open_meeting_blob(meeting_id, MANIFEST_LABEL, blob)
    return Manifest.from_json(plaintext) if plaintext is not None else None


class SegmentWriter:
    """Append aligned two-channel audio and persist it as sealed segments.

    Thread-safe: the capture pump appends while a transcription dispatcher
    reads committed ranges. Memory holds the open segment, sealed segments
    that could not be written yet (bounded) and one decoded segment cache.
    """

    def __init__(
        self,
        store: Any,
        meeting_id: str,
        *,
        segment_seconds: float = SEGMENT_SECONDS,
        max_pending_segments: int = 5,
    ) -> None:
        self._store = store
        self._meeting_id = meeting_id
        self._dir = store.meeting_dir(meeting_id)
        self._segment_frames = int(segment_seconds * SAMPLE_RATE)
        if self._segment_frames <= 0:
            raise ValueError("segment length must be positive")
        self._max_pending = max(1, int(max_pending_segments))
        self._lock = threading.RLock()
        self._buf = np.zeros((len(CHANNELS), self._segment_frames), dtype=np.int16)
        self._fill = 0
        self._total = 0
        self._index = 0
        self._segments: list[SegmentInfo] = []  # completed segments
        self._pending: dict[int, np.ndarray] = {}  # completed but not yet on disk
        self._cache: DecodedSegment | None = None
        self.manifest = Manifest(segment_frames=self._segment_frames)

    # -- properties -------------------------------------------------------- #

    @property
    def meeting_dir(self) -> Path:
        return self._dir

    @property
    def frames(self) -> int:
        with self._lock:
            return self._total

    @property
    def pending_segments(self) -> int:
        with self._lock:
            return len(self._pending)

    @property
    def buffered_frames(self) -> int:
        """Frames held in memory (open segment plus unwritten segments)."""
        with self._lock:
            return self._fill + sum(d.shape[1] for d in self._pending.values())

    # -- writing ----------------------------------------------------------- #

    def open(self) -> None:
        """Create the meeting directory and an initial manifest.

        The meeting row must already exist, or the store's orphan sweep would
        remove the directory.
        """
        with self._lock:
            self._dir.mkdir(parents=True, exist_ok=True)
            self._write_manifest()

    def append(self, block: np.ndarray) -> None:
        """Append int16 ``(channels, frames)`` aligned audio."""
        block = np.asarray(block, dtype=np.int16)
        if block.ndim != 2 or block.shape[0] != len(CHANNELS):
            raise ValueError("block must be (channels, frames)")
        with self._lock:
            pos = 0
            total = block.shape[1]
            while pos < total:
                take = min(total - pos, self._segment_frames - self._fill)
                self._buf[:, self._fill : self._fill + take] = block[:, pos : pos + take]
                self._fill += take
                self._total += take
                pos += take
                if self._fill == self._segment_frames:
                    self._complete_segment()
            self._flush_pending()

    def _complete_segment(self) -> None:
        start = self._index * self._segment_frames
        info = SegmentInfo(self._index, start, self._segment_frames)
        self._pending[self._index] = self._buf.copy()
        self._segments.append(info)
        self._index += 1
        self._fill = 0

    def _flush_pending(self) -> None:
        """Write completed segments; keep them in memory while the key is locked."""
        if not self._pending:
            return
        wrote = False
        for index in sorted(self._pending):
            data = self._pending[index]
            try:
                _write_sealed(
                    self._store, self._dir, self._meeting_id, segment_label(index),
                    segment_file(index), encode_segment(index, index * self._segment_frames, data),
                )
            except MeetingStoreUnavailableError:
                break
            del self._pending[index]
            wrote = True
        if wrote:
            self._write_manifest_quietly()
        if len(self._pending) > self._max_pending:
            raise SegmentStorageError("meeting audio cannot be stored")

    def checkpoint(self) -> bool:
        """Persist the open segment and manifest. Returns False while locked."""
        with self._lock:
            self._flush_pending()
            try:
                if self._fill:
                    start = self._index * self._segment_frames
                    _write_sealed(
                        self._store, self._dir, self._meeting_id, segment_label(self._index),
                        segment_file(self._index),
                        encode_segment(self._index, start, self._buf[:, : self._fill]),
                    )
                self._write_manifest()
            except MeetingStoreUnavailableError:
                return False
            return True

    def finalize(self) -> Manifest:
        """Write the final partial segment and a complete manifest."""
        with self._lock:
            if self._fill:
                start = self._index * self._segment_frames
                self._pending[self._index] = self._buf[:, : self._fill].copy()
                self._segments.append(SegmentInfo(self._index, start, self._fill))
                self._index += 1
                self._fill = 0
            self.manifest.complete = True
            self._flush_pending()
            if self._pending:
                raise SegmentStorageError("meeting audio cannot be stored")
            self._write_manifest()
            return self.manifest

    def _manifest_segments(self) -> list[SegmentInfo]:
        segments = [s for s in self._segments if s.index not in self._pending]
        if self._fill and not self.manifest.complete:
            segments.append(SegmentInfo(self._index, self._index * self._segment_frames, self._fill))
        return segments

    def _write_manifest(self) -> None:
        self.manifest.segments = self._manifest_segments()
        self.manifest.frames = sum(s.frames for s in self.manifest.segments)
        _write_sealed(
            self._store, self._dir, self._meeting_id, MANIFEST_LABEL, MANIFEST_FILE,
            self.manifest.to_json(),
        )

    def _write_manifest_quietly(self) -> None:
        try:
            self._write_manifest()
        except MeetingStoreUnavailableError:
            pass

    # -- reading ----------------------------------------------------------- #

    def _segment_data(self, index: int) -> np.ndarray:
        if index == self._index:
            return self._buf[:, : self._fill]
        if index in self._pending:
            return self._pending[index]
        cache = self._cache
        if cache is not None and cache.info.index == index:
            return cache.data
        decoded = _read_segment_file(self._store, self._meeting_id, self._dir / segment_file(index), index)
        if decoded is None:
            logger.warning("meeting segment unreadable status=zero_filled")
            return np.zeros((len(CHANNELS), self._segment_frames), dtype=np.int16)
        self._cache = decoded
        return decoded.data

    def read(self, channel: str, start: int, end: int) -> np.ndarray:
        """float32 samples ``[start, end)`` of one channel (memory or disk)."""
        ch = CHANNELS.index(channel)
        with self._lock:
            end = min(end, self.frames)
            if end <= start:
                return np.zeros(0, dtype=np.float32)
            out = np.zeros(end - start, dtype=np.int16)
            pos = start
            while pos < end:
                index = pos // self._segment_frames
                seg_start = index * self._segment_frames
                data = self._segment_data(index)
                take = min(end - pos, seg_start + data.shape[1] - pos)
                if take <= 0:
                    break
                out[pos - start : pos - start + take] = data[ch, pos - seg_start : pos - seg_start + take]
                pos += take
            return dequantize(out)


# --------------------------------------------------------------------------- #
# Reading finished recordings and recovery
# --------------------------------------------------------------------------- #


def scan_segments(store: Any, meeting_id: str) -> list[DecodedSegment]:
    """Decrypt every readable segment of a meeting, ordered by index."""
    meeting_dir = store.meeting_dir(meeting_id)
    if not meeting_dir.is_dir():
        return []
    found: list[DecodedSegment] = []
    for entry in sorted(meeting_dir.iterdir()):
        match = _SEGMENT_RE.fullmatch(entry.name)
        if match is None or not entry.is_file():
            continue
        decoded = _read_segment_file(store, meeting_id, entry, int(match.group(1)))
        if decoded is None:
            logger.warning("meeting segment unreadable status=skipped")
            continue
        found.append(decoded)
    return found


def rebuild_manifest(store: Any, meeting_id: str, *, segment_seconds: float = SEGMENT_SECONDS) -> Manifest:
    """Rebuild and write a complete manifest from the segments on disk."""
    previous = read_manifest(store, meeting_id)
    segments = scan_segments(store, meeting_id)
    manifest = Manifest(
        segment_frames=previous.segment_frames if previous else int(segment_seconds * SAMPLE_RATE),
        segments=[s.info for s in segments],
        frames=max((s.info.start + s.info.frames for s in segments), default=0),
        complete=True,
        recovered=True,
        mic_status=previous.mic_status if previous else "active",
        computer_status=previous.computer_status if previous else "active",
        discontinuities=previous.discontinuities if previous else [],
        echo_cancel=previous.echo_cancel if previous else None,
    )
    store.meeting_dir(meeting_id).mkdir(parents=True, exist_ok=True)
    _write_sealed(store, store.meeting_dir(meeting_id), meeting_id, MANIFEST_LABEL, MANIFEST_FILE, manifest.to_json())
    return manifest


class MeetingAudio:
    """Read a finished (or recovered) meeting recording from its segments."""

    def __init__(self, store: Any, meeting_id: str) -> None:
        manifest = read_manifest(store, meeting_id)
        if manifest is None:
            raise FileNotFoundError("meeting manifest unavailable")
        self._store = store
        self._meeting_id = meeting_id
        self.manifest = manifest
        self._cache: DecodedSegment | None = None

    @property
    def frames(self) -> int:
        return self.manifest.frames

    @property
    def duration_s(self) -> float:
        return self.manifest.frames / SAMPLE_RATE

    def _segment(self, info: SegmentInfo) -> DecodedSegment | None:
        if self._cache is not None and self._cache.info.index == info.index:
            return self._cache
        decoded = _read_segment_file(
            self._store, self._meeting_id,
            self._store.meeting_dir(self._meeting_id) / segment_file(info.index), info.index,
        )
        self._cache = decoded
        return decoded

    def iter_segments(self) -> Iterator[DecodedSegment]:
        """Yield decoded segments in order; unreadable ones are zero-filled."""
        for info in self.manifest.segments:
            decoded = self._segment(info)
            if decoded is None:
                decoded = DecodedSegment(info, np.zeros((len(CHANNELS), info.frames), dtype=np.int16))
            yield decoded

    def read(self, channel: str, start: int, end: int) -> np.ndarray:
        ch = CHANNELS.index(channel)
        end = min(end, self.frames)
        if end <= start:
            return np.zeros(0, dtype=np.float32)
        out = np.zeros(end - start, dtype=np.int16)
        for info in self.manifest.segments:
            lo, hi = max(start, info.start), min(end, info.start + info.frames)
            if lo >= hi:
                continue
            decoded = self._segment(info)
            if decoded is None:
                continue
            out[lo - start : hi - start] = decoded.data[ch, lo - info.start : hi - info.start]
        return dequantize(out)
