"""Speaker labels computed during the meeting, so the speaker pass is near-instant.

``LiveDiarization`` feeds each channel's committed audio to the preferred
engine's streaming session (``DiarizerEngine.stream``) on its own thread, so a
slow engine never delays live transcription. The controller hands it every
committed window; windows overlap, so only samples past what a channel already
received are fed, and the stream sees contiguous audio from sample 0.

Turns reach the live view as they arrive: ``on_turns`` gets each channel's
newly finished turns and ``on_failed`` the first failure, both on the
diarization thread. When the speaker model is still downloading as the meeting
starts (``SpeakerModelDownloads``), ``on_model_state`` hears ``downloading``,
then ``ready`` or ``unavailable``, so the live view can say why no speakers
are named yet. ``LiveSpeakerLabels`` turns them into the live view's
speakers.

At the end, ``finish`` returns turns per channel only when every stream ran
cleanly and received the whole channel. Anything else (models missing, a stream
error, falling more than ``max_backlog_s`` behind real time, a timeout) returns
``None`` and the controller runs the after-meeting pass as before.

DO NOT LOG audio, turn timings or speaker counts per meeting; failures are
reported by exception class only.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from typing import Any

import numpy as np

from .diarization import DiarizerStream, SpeakerTurn
from .diarizer_registry import DiarizerEngine
from .model import SpeakerSpan
from .segment_writer import SAMPLE_RATE
from .speaker_model import SpeakerModelDownloads

_logger = logging.getLogger(__name__)

_STOP = object()
DEFAULT_MAX_BACKLOG_S = 300.0
DEFAULT_FINISH_TIMEOUT_S = 120.0

TurnsCallback = Callable[[str, list[SpeakerTurn]], None]
# What the live view says about the speaker model.
SPEAKER_MODEL_STATES = ("ready", "downloading", "unavailable")


class LiveDiarization:
    """Streams one meeting's channels through one engine; thread-safe."""

    def __init__(self, engine: DiarizerEngine, *, logger: logging.Logger | None = None,
                 max_backlog_s: float = DEFAULT_MAX_BACKLOG_S,
                 on_turns: TurnsCallback | None = None,
                 on_failed: Callable[[], None] | None = None,
                 downloads: SpeakerModelDownloads | None = None,
                 on_model_state: Callable[[str], None] | None = None) -> None:
        if engine.stream is None:
            raise ValueError("engine has no streaming session")
        self.engine = engine
        self._logger = logger or _logger
        self._on_turns = on_turns
        self._on_failed = on_failed
        self._downloads = downloads
        self._on_model_state = on_model_state
        self._max_backlog = int(max_backlog_s * SAMPLE_RATE)
        self._lock = threading.Lock()
        self._queue: queue.Queue[Any] = queue.Queue()
        self._backlog = 0  # samples queued but not yet fed
        self._fed: dict[str, int] = {}  # samples accepted per channel (queued or fed)
        self._streams: dict[str, DiarizerStream] = {}
        self._turns: dict[str, list[SpeakerTurn]] = {}
        self._failed = False
        self._options: Any = None
        self._thread = threading.Thread(target=self._run, name="meeting-live-diarize", daemon=True)
        self._thread.start()

    # -- producer side (capture dispatch thread) -------------------------- #

    def add_window(self, channel: str, start_sample: int, audio: np.ndarray) -> None:
        """Queue the part of a committed window this channel has not received."""
        # MEETING AUDIO - DO NOT LOG.
        with self._lock:
            if self._failed:
                return
            fed = self._fed.get(channel, 0)
            end = start_sample + int(audio.size)
            if end <= fed and start_sample <= fed:
                return
            if start_sample > fed:
                # Windows are contiguous with overlap; a gap means a lost window.
                failed = self._fail_locked("gap")
            else:
                new = audio[fed - start_sample:]
                self._fed[channel] = end
                self._backlog += int(new.size)
                failed = self._backlog > self._max_backlog and self._fail_locked("behind")
        if failed:
            self._notify_failed()
            return
        self._queue.put((channel, np.array(new, copy=True)))

    # -- worker ------------------------------------------------------------ #

    def _run(self) -> None:
        downloads = self._downloads
        waiting = downloads is not None and downloads.state(self.engine) != "ready"
        if waiting:
            self._notify_model("downloading")
        try:
            self._options = downloads.ensure(self.engine) if downloads is not None else self.engine.ensure()
        except Exception as exc:  # noqa: BLE001 - after-meeting pass reports it
            if waiting:
                self._notify_model("unavailable")
            self._fail("ensure", exc)
        else:
            if waiting:
                self._notify_model("ready")
        while True:
            item = self._queue.get()
            if item is _STOP:
                return
            channel, samples = item
            with self._lock:
                self._backlog -= int(samples.size)
                failed = self._failed
            if failed:
                continue
            try:
                stream = self._streams.get(channel)
                if stream is None:
                    stream = self.engine.stream(self._options)
                    self._streams[channel] = stream
                stream.feed(samples)
                new = list(stream.poll())
            except Exception as exc:  # noqa: BLE001 - fall back to the after-meeting pass
                self._fail("feed", exc)
                continue
            if new:
                with self._lock:
                    self._turns.setdefault(channel, []).extend(new)
                self._notify_turns(channel, new)

    def _notify_turns(self, channel: str, turns: list[SpeakerTurn]) -> None:
        # MEETING DATA - DO NOT LOG (timings, labels).
        if self._on_turns is None:
            return
        try:
            self._on_turns(channel, turns)
        except Exception as exc:  # noqa: BLE001 - the live view is best effort
            self._logger.debug("meeting live speakers update failed error_type=%s", type(exc).__name__)

    def _notify_model(self, state: str) -> None:
        if self._on_model_state is None:
            return
        try:
            self._on_model_state(state)
        except Exception as exc:  # noqa: BLE001 - the live view is best effort
            self._logger.debug("meeting live speakers update failed error_type=%s", type(exc).__name__)

    def _notify_failed(self) -> None:
        if self._on_failed is None:
            return
        try:
            self._on_failed()
        except Exception as exc:  # noqa: BLE001 - the live view is best effort
            self._logger.debug("meeting live speakers update failed error_type=%s", type(exc).__name__)

    def _fail(self, stage: str, exc: BaseException | None = None) -> None:
        with self._lock:
            failed = self._fail_locked(stage, exc)
        if failed:
            self._notify_failed()

    def _fail_locked(self, stage: str, exc: BaseException | None = None) -> bool:
        """Mark the stream failed; True only for the first failure."""
        if self._failed:
            return False
        self._failed = True
        self._logger.warning("meeting live diarization stopped engine=%s stage=%s error_type=%s",
                             self.engine.id, stage, type(exc).__name__ if exc else "none")
        return True

    # -- end --------------------------------------------------------------- #

    def finish(self, channel_samples: dict[str, int],
               timeout_s: float = DEFAULT_FINISH_TIMEOUT_S) -> dict[str, list[SpeakerTurn]] | None:
        """Flush and return turns per channel, or ``None`` to use the after-meeting pass.

        ``channel_samples`` is each channel's full length; a channel that did
        not receive all of it (or never started) makes the result ``None``.
        """
        started = time.perf_counter()
        self._queue.put(_STOP)
        self._thread.join(timeout_s)
        try:
            if self._thread.is_alive():
                self._fail("timeout")
                return None
            with self._lock:
                if self._failed:
                    return None
                for channel, total in channel_samples.items():
                    if total > 0 and (self._fed.get(channel, 0) < total or channel not in self._streams):
                        self._fail_locked("incomplete")
                        return None
            result: dict[str, list[SpeakerTurn]] = {}
            for channel, stream in self._streams.items():
                try:
                    with self._lock:
                        polled = list(self._turns.get(channel, []))
                    turns = polled + list(stream.finish())
                except Exception as exc:  # noqa: BLE001
                    self._fail("finish", exc)
                    return None
                result[channel] = sorted(turns, key=lambda t: (t.start, t.end, t.speaker))
            self._logger.info("meeting live diarization finished engine=%s duration_ms=%d",
                              self.engine.id, int((time.perf_counter() - started) * 1000))
            return result
        finally:
            self.close()

    def close(self) -> None:
        """Release every stream; safe to call more than once."""
        if self._thread.is_alive():
            with self._lock:
                self._failed = True
            self._queue.put(_STOP)
        streams, self._streams = dict(self._streams), {}
        for stream in streams.values():
            try:
                stream.close()
            except Exception as exc:  # noqa: BLE001
                self._logger.warning("meeting live diarization close failed error_type=%s", type(exc).__name__)

    @property
    def failed(self) -> bool:
        with self._lock:
            return self._failed


class LiveSpeakerLabels:
    """Streamed turns as the live view's speakers, with ids that never change.

    Each (channel, diarizer label) gets a meeting-wide id ``s1``, ``s2``... in
    order of arrival and keeps it for the whole recording, so a label the user
    sees (and may rename) never renumbers. The speaker pass at Stop numbers its
    own speakers; live names move onto them by overlap (``carry_over_names``).
    ``version`` grows with every change so a client keeps the newest snapshot.
    Thread-safe.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._streaming = False
        self._version = 0
        self._speaker_model = "ready"
        self._ids: dict[tuple[str, int], str] = {}
        self._spans: list[tuple[str, SpeakerSpan]] = []

    def start(self) -> None:
        """A stream is running; labels will follow."""
        with self._lock:
            self._streaming = True
            self._version += 1

    def add(self, channel: str, turns: list[SpeakerTurn]) -> dict[str, Any]:
        """Record newly finished turns; returns the new snapshot."""
        # MEETING DATA - DO NOT LOG (timings, labels).
        with self._lock:
            for turn in sorted(turns, key=lambda t: (t.start, t.end, t.speaker)):
                key = (channel, turn.speaker)
                if key not in self._ids:
                    self._ids[key] = f"s{len(self._ids) + 1}"
                self._spans.append((channel, SpeakerSpan(self._ids[key], turn.start, turn.end)))
            self._version += 1
            return self._snapshot_locked()

    def set_speaker_model(self, state: str) -> dict[str, Any] | None:
        """The speaker model is downloading, ready or unavailable; the new snapshot, or None when unchanged."""
        if state not in SPEAKER_MODEL_STATES:
            raise ValueError("unknown speaker model state")
        with self._lock:
            if state == self._speaker_model:
                return None
            self._speaker_model = state
            self._version += 1
            return self._snapshot_locked()

    def stop(self) -> dict[str, Any] | None:
        """Streaming ended early: the snapshot, or None when it was not running."""
        with self._lock:
            if not self._streaming:
                return None
            self._streaming = False
            self._version += 1
            return self._snapshot_locked()

    def snapshot(self) -> dict[str, Any]:
        # MEETING DATA - DO NOT LOG.
        with self._lock:
            return self._snapshot_locked()

    def _snapshot_locked(self) -> dict[str, Any]:
        return {
            "streaming": self._streaming,
            "version": self._version,
            "spans": [
                {"speaker_id": span.speaker_id, "channel": channel, "start": span.start, "end": span.end}
                for channel, span in self._spans
            ],
            "speaker_model": self._speaker_model,
        }

    def spans(self) -> dict[str, list[SpeakerSpan]]:
        """Spans per channel, as the live view shows them."""
        # MEETING DATA - DO NOT LOG.
        with self._lock:
            out: dict[str, list[SpeakerSpan]] = {}
            for channel, span in self._spans:
                out.setdefault(channel, []).append(span)
            return out

    def speaker_ids(self) -> set[str]:
        with self._lock:
            return set(self._ids.values())


def streaming_engine(engines: list[DiarizerEngine]) -> DiarizerEngine | None:
    """The engine to stream with: the preferred (first) engine, when it streams."""
    if not engines:
        return None
    first = engines[0]
    return first if first.stream is not None else None


__all__ = ["LiveDiarization", "LiveSpeakerLabels", "streaming_engine"]
