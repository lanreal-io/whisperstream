"""Meeting controller: record one meeting at a time, then run the speaker pass.

Phases (``GET /api/meetings/state``): ``idle`` -> ``recording`` ->
``processing`` -> ``idle``. Stored meeting states follow the store:
``recording`` while capturing, ``processing`` during the speaker pass, then
``ready`` or ``failed`` with a typed ``failure_reason``.

``start`` opens the capture session at once and loads the meeting's own STT
engine in the background; committed windows wait for it. ``end`` hands the
meeting to one processing worker, which stops capture, flushes and closes the
transcriber, makes sure the diarization models are installed, drops microphone
words that repeat computer audio (speaker bleed), diarizes each channel's
temporary WAV separately, aligns words to speakers, carries live names over,
applies the "You" rule and saves. ``draft_notes_hook`` is the Phase 3 notes-drafting
entry point, called only for ready meetings when automatic drafting is on.

Meetings interrupted by a crash (stored ``recording``/``recovering``/
``processing``) are re-transcribed from their audio and processed the same way
by ``resume_pending``, called at startup and after every history unlock.

Dictation is never touched: the meeting owns its own capture streams, STT
engine and diarization child.

DO NOT LOG titles, names, notes, transcript text or paths. Diagnostics carry
phases, steps, counts of operations and exception classes only.
"""
from __future__ import annotations

import logging
import os
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Any

import numpy as np

from ..chunking import CHUNK_DURATION_SECONDS, CHUNK_OVERLAP_SECONDS
from ..temp_lifecycle import close_then_unlink, create_owned_temp_file
from ..transcript_store import (
    MeetingNotFoundError,
    MeetingStoreUnavailableError,
    run_retention_sweep,
)
from .alignment import (
    _speaker_for_word, drop_bleed_words, group_turns_across_channels, provisional_turns_by_channel,
)
from .capture_session import (
    AudioSource,
    CaptureStatus,
    CommittedWindow,
    MeetingCaptureCapability,
    MeetingCaptureSession,
    MicrophoneSwitchError,
    MicrophoneUnavailableError,
    SourceEvent,
    SourceEventKind,
    meeting_capture_capability,
    recover_interrupted_meetings,
)
from .diarization import SpeakerTurn
from .diarizer_registry import DiarizerEngine, resolve_engines
from .echo_cancel import EchoMask, replay_mask
from .live_diarization import LiveDiarization, LiveSpeakerLabels, streaming_engine
from .speaker_model import SpeakerModelDownloads
from .model import MIC, MeetingPayload, Speaker, SpeakerSpan, TimedWord, speakers_for_turns
from .records import (
    is_merge_record,
    is_retired_record,
    live_payload,
    merge_record,
    payload_from_record,
    retired_record,
    speaker_from_retired,
    split_stored_speakers,
    stored_speakers,
    undo_from_record,
    write_channel_wav,
)
from .segment_writer import CHANNELS, SAMPLE_RATE, MeetingAudio
from .speakers import (
    apply_you_label,
    assign_words,
    carry_over_names,
    edit_turn_text,
    merge_speakers,
    next_speaker_id,
    replace_words,
    words_at,
    reassign_turn,
    rename_speaker,
    suggest_names,
    undo_merge,
)
from .transcription import MeetingSttEngine, MeetingTranscriber

MEETING_STATE_EVENT = "meeting.state"
MEETINGS_CHANGED_EVENT = "meetings.changed"
# Speakers streamed during recording (``LiveSpeakerLabels.snapshot``). Carries
# speech timings: a content event, gated like ``meeting.transcript``.
MEETING_SPEAKERS_EVENT = "meeting.speakers"

ENGINE_LOAD_TIMEOUT_S = 180.0
WINDOW_DRAIN_TIMEOUT_S = 3600.0
PROGRESS_INTERVAL_S = 0.25
_MAX_TITLE_CHARS = 500


class MeetingPhase(str, Enum):
    IDLE = "idle"
    RECORDING = "recording"
    PROCESSING = "processing"


class ProcessingStep(str, Enum):
    FINISHING = "finishing"                  # stopping capture, last windows
    TRANSCRIBING = "transcribing"            # recovered meeting: audio to words
    DOWNLOADING_MODELS = "downloading_models"
    DIARIZING = "diarizing"
    SAVING = "saving"


class FailureReason(str, Enum):
    NO_AUDIO = "no_audio"
    TRANSCRIPTION_FAILED = "transcription_failed"
    DIARIZATION_MODELS_UNAVAILABLE = "diarization_models_unavailable"
    DIARIZATION_FAILED = "diarization_failed"


class MeetingControllerError(RuntimeError):
    """A typed, content-free refusal. ``code`` is the API error code."""

    def __init__(self, code: str, status: int = 409) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


class _ProcessingFailure(Exception):
    def __init__(self, reason: FailureReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


class _DisabledSource:
    """Microphone placeholder when the user turned microphone capture off."""

    def start(self, *, origin_ns: int, on_audio: Any, on_event: Any) -> None:
        on_event(SourceEvent(SourceEventKind.FAILED))

    def stop(self) -> None:
        return None


class _DiscardTurns:
    """Turn sink for re-transcription; the controller saves the result once."""

    def append_meeting_turns(self, meeting_id: str, turns: list[Any]) -> int:
        return 0


@dataclass
class _ActiveMeeting:
    store: Any
    mic_requested: bool
    computer_requested: bool
    started_at: float
    meeting_id: str = ""
    session: Any = None
    transcriber: MeetingTranscriber | None = None
    engine_ready: threading.Event = field(default_factory=threading.Event)
    status: CaptureStatus | None = None
    echo_mask: EchoMask | None = None
    # Speaker labels streamed during the meeting (preferred engine only).
    live: LiveDiarization | None = None
    live_turns: dict[str, list[SpeakerTurn]] | None = None
    # The streamed speakers as the live view shows them (stable ids).
    labels: LiveSpeakerLabels = field(default_factory=LiveSpeakerLabels)


@dataclass
class _Job:
    meeting_id: str
    active: _ActiveMeeting | None = None  # None: recovered, transcribe from audio


# Dev flag: WHISPERSTREAM_MEETING_AEC=0 records meetings without echo
# cancellation (for before/after comparisons). Not a user setting.
MEETING_AEC_ENV = "WHISPERSTREAM_MEETING_AEC"


def meeting_echo_cancellation_enabled() -> bool:
    return os.environ.get(MEETING_AEC_ENV, "").strip().lower() not in ("0", "off", "false", "no")


SourcesFactory = Callable[[Any, bool, bool], "tuple[AudioSource, AudioSource | None]"]


def _computer_audio_permission() -> str:
    if sys.platform != "darwin":
        return "not-required"
    from ..macos_system_audio import system_audio_permission_state

    return system_audio_permission_state().value


def _mic_selection(device: str | None) -> Any:
    """The app's microphone setting (``audio_input_device``) as a capture selection.

    Mac stores an opaque UID-derived id; older configs may hold a name.
    Windows stores the device name. Empty is the system default.
    """
    from ..capture_contract import CaptureSelection

    device = device or None
    if sys.platform == "darwin" and device and device.startswith("macos-input-"):
        return CaptureSelection(preferred_id=device)
    return CaptureSelection(legacy_name=device)


def default_capture_sources(config: Any, mic: bool, computer: bool) -> tuple[AudioSource, AudioSource | None]:
    """Platform sources using the dictation microphone selection."""
    selection = _mic_selection(getattr(config, "audio_input_device", "") or None)
    if sys.platform == "darwin":
        from .mac_sources import mac_capture_sources

        mic_source, computer_source = mac_capture_sources(selection, computer_audio=computer)
    else:
        from .capture_session import windows_capture_sources

        mic_source, computer_source = windows_capture_sources(selection, computer_audio=computer)
    return (mic_source if mic else _DisabledSource()), computer_source


def default_meeting_mic(device: str | None) -> AudioSource:
    """A replacement microphone for a recording meeting (no fallback to the
    default when a chosen device fails)."""
    selection = _mic_selection(device)
    if sys.platform == "darwin":
        from .mac_sources import mac_meeting_mic

        return mac_meeting_mic(selection)
    from .capture_session import windows_meeting_mic

    return windows_meeting_mic(selection)


class MeetingController:
    """Owns the active meeting, the processing queue and speaker edits."""

    def __init__(
        self,
        *,
        store: Callable[[], Any],
        config: Callable[[], Any],
        broadcast: Callable[[dict[str, Any]], None],
        engine_factory: Callable[[], MeetingSttEngine],
        logger: logging.Logger | None = None,
        capability: Callable[[], MeetingCaptureCapability] = meeting_capture_capability,
        capture_sources: SourcesFactory = default_capture_sources,
        mic_source: Callable[[str | None], AudioSource] = default_meeting_mic,
        session_factory: Callable[..., Any] = MeetingCaptureSession,
        draft_notes_hook: Callable[[str], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        computer_audio_permission: Callable[[], str] | None = None,
        diarizer_engines: Callable[[], list[DiarizerEngine]] | None = None,
    ) -> None:
        self._store = store
        self._config = config
        self._broadcast_fn = broadcast
        self._engine_factory = engine_factory
        # Engines to try in order; defaults to the configured selection of the
        # registered engines. None available means no speaker labels.
        self._diarizer_engines = diarizer_engines or self._configured_engines
        self._logger = logger or logging.getLogger(__name__)
        # One download of the speaker model at a time: setup-time prefetch,
        # the live stream and the after-meeting pass all go through it.
        self._speaker_models = SpeakerModelDownloads(logger=self._logger)
        self._capability_fn = capability
        self._capability: MeetingCaptureCapability | None = None
        self._capture_sources = capture_sources
        self._mic_source_fn = mic_source
        self._session_factory = session_factory
        # The server attaches MeetingNotesService.auto_draft here.
        self.draft_notes_hook = draft_notes_hook
        self._clock = clock
        self._computer_audio_permission_fn = computer_audio_permission or _computer_audio_permission

        self._lock = threading.RLock()
        # Serializes read-modify-write of a meeting's stored speakers/turns/meta.
        self._edit_lock = threading.RLock()
        self._active: _ActiveMeeting | None = None
        self._queue: deque[_Job] = deque()
        self._current: _Job | None = None
        self._step: ProcessingStep | None = None
        self._progress: tuple[int, int] | None = None
        self._last_progress_emit = 0.0
        self._worker: threading.Thread | None = None
        self._closed = False

    # ------------------------------------------------------------- state

    def capability(self) -> MeetingCaptureCapability:
        if self._capability is None:
            try:
                self._capability = self._capability_fn()
            except Exception as exc:  # noqa: BLE001 - a failed probe means unavailable
                self._logger.warning("meeting capability probe failed error_type=%s", type(exc).__name__)
                self._capability = MeetingCaptureCapability(False, False, "probe_failed")
        return self._capability

    def state(self) -> dict[str, Any]:
        """Content-free snapshot for ``GET /state`` and ``meeting.state``."""
        capability = self.capability()
        with self._lock:
            active = self._active
            processing = None
            job = self._current or (self._queue[0] if self._queue else None)
            if job is not None:
                processing = {
                    "meeting_id": job.meeting_id,
                    "step": self._step.value if self._current is not None and self._step else None,
                    "progress": (
                        {"done": self._progress[0], "total": self._progress[1]}
                        if self._current is not None and self._progress else None
                    ),
                    "queued": len(self._queue),
                }
            if active is not None:
                status = active.status
                phase = MeetingPhase.RECORDING
                meeting_id: str | None = active.meeting_id
                elapsed = round(max(0.0, self._clock() - active.started_at), 1)
                mic = "disabled" if not active.mic_requested else (status.mic.value if status else "active")
                computer = status.computer.value if status else (
                    "active" if active.computer_requested else "disabled"
                )
                silent_suspect = bool(status.computer_silent_suspect) if status else False
            else:
                phase = MeetingPhase.PROCESSING if processing else MeetingPhase.IDLE
                meeting_id = processing["meeting_id"] if processing else None
                elapsed = None
                mic = None
                computer = None
                silent_suspect = False
        return {
            "available": capability.available,
            "unavailable_reason": capability.reason if not capability.available else None,
            "computer_audio_available": capability.computer_audio,
            "computer_audio_permission": self._computer_audio_permission(capability),
            "phase": phase.value,
            "meeting_id": meeting_id,
            "elapsed_s": elapsed,
            "mic": mic,
            "computer": computer,
            # Mac: computer audio is digital silence while something plays and
            # the permission is unconfirmed. A hint only; capture continues.
            "computer_audio_silent_suspect": silent_suspect,
            "processing": processing,
        }

    def _computer_audio_permission(self, capability: MeetingCaptureCapability) -> str:
        """Passive OS permission for computer audio (macOS System Audio Recording).

        ``not-required`` on Windows; ``unsupported`` when the platform has no
        computer-audio capture. Never prompts.
        """
        if not capability.computer_audio:
            return "unsupported"
        try:
            return str(self._computer_audio_permission_fn())
        except Exception as exc:  # noqa: BLE001 - status is best effort
            self._logger.debug("meeting computer audio permission read failed error_type=%s", type(exc).__name__)
            return "unknown"

    def _busy_ids_locked(self) -> set[str]:
        ids = {job.meeting_id for job in self._queue}
        if self._current is not None:
            ids.add(self._current.meeting_id)
        if self._active is not None and self._active.meeting_id:
            ids.add(self._active.meeting_id)
        return ids

    def is_recording(self) -> bool:
        with self._lock:
            return self._active is not None

    def is_busy(self, meeting_id: str) -> bool:
        with self._lock:
            return meeting_id in self._busy_ids_locked()

    def _emit(self, event: dict[str, Any]) -> None:
        try:
            self._broadcast_fn(event)
        except Exception as exc:  # noqa: BLE001 - delivery is best effort
            self._logger.debug("meeting broadcast failed error_type=%s", type(exc).__name__)

    def _emit_state(self) -> None:
        self._emit({"type": MEETING_STATE_EVENT, **self.state()})

    def publish_state(self) -> None:
        """Broadcast the current state (after a permission action changed it)."""
        self._emit_state()

    def _emit_changed(self, meeting_id: str | None) -> None:
        self._emit({"type": MEETINGS_CHANGED_EVENT, "meeting_id": meeting_id})

    # ------------------------------------------------------------- start

    def start(self, *, title: str = "") -> dict[str, Any]:
        """Start recording. Raises ``MeetingControllerError`` with a typed code."""
        # MEETING DATA - DO NOT LOG (title).
        capability = self.capability()
        if not capability.available:
            raise MeetingControllerError(capability.reason or "unsupported_platform")
        title = (title or "").strip()[:_MAX_TITLE_CHARS]
        with self._lock:
            if self._closed:
                raise MeetingControllerError("shutting_down", 503)
            if self._active is not None:
                raise MeetingControllerError("already_recording")
            config = self._config()
            mic_on = bool(getattr(config, "meeting_capture_mic", True))
            computer_on = bool(getattr(config, "meeting_capture_computer", True))
            if not mic_on and not computer_on:
                raise MeetingControllerError("no_capture_source", 400)
            store = self._store()
            if store is None:
                raise MeetingControllerError("history_unavailable", 503)
            mic_source, computer_source = self._capture_sources(config, mic_on, computer_on)
            active = _ActiveMeeting(
                store=store, mic_requested=mic_on, computer_requested=computer_on,
                started_at=self._clock(),
            )
            session = self._session_factory(
                store,
                mic_source=mic_source,
                computer_source=computer_source,
                window_sink=lambda window: self._on_window(active, window),
                status_sink=lambda status: self._on_capture_status(active, status),
                echo_cancellation=meeting_echo_cancellation_enabled(),
            )
            active.session = session
            # Before capture starts, so the stream sees every window from sample 0.
            active.live = self._start_live_diarization(active)
            try:
                active.meeting_id = session.start(title=title)
            except MeetingStoreUnavailableError as exc:
                self._close_live(active)
                raise MeetingControllerError("history_unavailable", 503) from exc
            except MicrophoneUnavailableError as exc:
                self._close_live(active)
                raise MeetingControllerError("microphone_unavailable", 503) from exc
            active.status = session.status
            self._active = active
        # A stream that failed before the meeting had an id reports it now.
        self._emit_speakers(active, active.labels.snapshot())
        threading.Thread(
            target=self._load_engine, args=(active,), name="meeting-stt-load", daemon=True
        ).start()
        self._logger.info(
            "meeting started mic=%s computer=%s",
            active.status.mic.value if active.mic_requested else "disabled",
            active.status.computer.value,
        )
        self._emit_state()
        self._emit_changed(active.meeting_id)
        return self.state()

    def _start_live_diarization(self, active: _ActiveMeeting) -> LiveDiarization | None:
        """Stream speaker labels when the preferred engine supports it."""
        try:
            engine = streaming_engine(list(self._diarizer_engines()))
            if engine is None:
                return None
            active.labels.start()
            return LiveDiarization(
                engine, logger=self._logger,
                on_turns=lambda channel, turns: self._emit_speakers(active, active.labels.add(channel, turns)),
                on_failed=lambda: self._emit_speakers(active, active.labels.stop()),
                downloads=self._speaker_models,
                on_model_state=lambda state: self._emit_speakers(active, active.labels.set_speaker_model(state)),
            )
        except Exception as exc:  # noqa: BLE001 - the after-meeting pass still runs
            active.labels.stop()
            self._logger.warning("meeting live diarization unavailable error_type=%s", type(exc).__name__)
            return None

    def _emit_speakers(self, active: _ActiveMeeting, snapshot: dict[str, Any] | None) -> None:
        """Broadcast the live view's streamed speakers (diarization thread)."""
        # MEETING DATA - DO NOT LOG (timings, labels, counts).
        if snapshot is None or not active.meeting_id:
            return  # before the id exists, the page reads the snapshot on fetch
        self._emit({"type": MEETING_SPEAKERS_EVENT, "meeting_id": active.meeting_id, **snapshot})

    def live_speakers(self, meeting_id: str) -> dict[str, Any] | None:
        """The recording meeting's streamed speakers, or None for any other meeting."""
        # MEETING DATA - DO NOT LOG.
        with self._lock:
            active = self._active
        if active is None or active.meeting_id != meeting_id:
            return None
        return active.labels.snapshot()

    def _close_live(self, active: _ActiveMeeting) -> None:
        live, active.live = active.live, None
        if live is not None:
            live.close()

    def _load_engine(self, active: _ActiveMeeting) -> None:
        started = time.perf_counter()
        try:
            engine = self._engine_factory()
            active.transcriber = MeetingTranscriber(
                engine=engine, store=active.store, meeting_id=active.meeting_id,
                broadcast=self._broadcast_fn, logger=self._logger,
            )
            self._logger.info(
                "meeting stt ready duration_ms=%d", int((time.perf_counter() - started) * 1000)
            )
        except Exception as exc:  # noqa: BLE001 - processing re-transcribes from audio
            self._logger.warning("meeting stt load failed error_type=%s", type(exc).__name__)
        finally:
            active.engine_ready.set()

    def _on_window(self, active: _ActiveMeeting, window: CommittedWindow) -> None:
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        live = active.live
        if live is not None:
            # Every window, silent ones too: the stream needs the whole timeline.
            live.add_window(window.channel, window.start_sample, window.audio)
        if window.silent:
            return
        if not active.engine_ready.wait(ENGINE_LOAD_TIMEOUT_S):
            return
        transcriber = active.transcriber
        if transcriber is None:
            return
        transcriber.transcribe_window(window.audio, channel=window.channel, start=window.start)

    def _on_capture_status(self, active: _ActiveMeeting, status: CaptureStatus) -> None:
        active.status = status
        with self._lock:
            current = self._active is active
        if current:
            self._emit_state()

    # ------------------------------------------------------------- microphone

    def switch_microphone(self, device: str | None) -> dict[str, Any]:
        """Move the recording meeting's microphone to ``device`` (the app's
        ``audio_input_device`` form; empty is the system default).

        The meeting keeps recording throughout. Typed errors: ``not_recording``,
        ``microphone_not_recorded`` (the meeting records computer audio only)
        and ``microphone_switch_failed`` (the old microphone keeps recording).
        The caller saves the same choice as the app's microphone setting.
        """
        # Device names are not logged.
        with self._lock:
            active = self._active
            if active is None or active.session is None:
                raise MeetingControllerError("not_recording")
            if not active.mic_requested:
                raise MeetingControllerError("microphone_not_recorded")
        try:
            source = self._mic_source_fn(device or None)
            active.session.switch_mic(source)
        except MicrophoneSwitchError as exc:
            raise MeetingControllerError("microphone_switch_failed", 503) from exc
        except RuntimeError as exc:
            raise MeetingControllerError("not_recording") from exc
        with self._lock:
            active.status = active.session.status
        self._emit_state()
        return self.state()

    # ------------------------------------------------------------- end

    def end(self) -> dict[str, Any]:
        """Stop recording and queue the speaker pass. Returns at once."""
        with self._lock:
            active = self._active
            if active is None:
                raise MeetingControllerError("not_recording")
            self._active = None
            self._queue.append(_Job(active.meeting_id, active))
            self._ensure_worker_locked()
        self._logger.info("meeting end requested")
        self._emit_state()
        return self.state()

    def _ensure_worker_locked(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._worker = threading.Thread(target=self._work, name="meeting-processing", daemon=True)
        self._worker.start()

    def _work(self) -> None:
        while True:
            with self._lock:
                if self._closed or not self._queue:
                    self._current = None
                    self._step = None
                    self._progress = None
                    self._worker = None
                    break
                job = self._queue.popleft()
                self._current = job
                self._step = ProcessingStep.FINISHING if job.active else ProcessingStep.TRANSCRIBING
                self._progress = None
            self._emit_state()
            try:
                self._run_job(job)
            except Exception as exc:  # noqa: BLE001 - one meeting never stops the queue
                self._logger.error("meeting processing failed error_type=%s", type(exc).__name__)
            finally:
                with self._lock:
                    self._current = None
        self._emit_state()

    def _set_step(self, step: ProcessingStep, progress: tuple[int, int] | None = None) -> None:
        with self._lock:
            self._step = step
            self._progress = progress
        self._logger.info("meeting processing step=%s", step.value)
        self._emit_state()

    def _set_progress(self, done: int, total: int) -> None:
        now = self._clock()
        with self._lock:
            self._progress = (int(done), int(total))
            due = now - self._last_progress_emit >= PROGRESS_INTERVAL_S or done >= total
            if due:
                self._last_progress_emit = now
        if due:
            self._emit_state()

    def _run_job(self, job: _Job) -> None:
        words: list[TimedWord] | None = None
        store: Any = None
        if job.active is not None:
            active = job.active
            store = active.store
            words = self._finish_capture(active)
        if store is None:
            store = self._store()
        if store is None:
            self._logger.warning("meeting processing deferred reason=history_unavailable")
            return
        try:
            echo_mask = job.active.echo_mask if job.active is not None else None
            live_turns = job.active.live_turns if job.active is not None else None
            live_spans = job.active.labels.spans() if job.active is not None else None
            self._process(store, job.meeting_id, words, echo_mask, live_turns, live_spans)
        except MeetingStoreUnavailableError:
            # Locked mid-pass: the stored state stays active and resume_pending
            # re-runs the pass from the audio after unlock.
            self._logger.warning("meeting processing deferred reason=history_locked")
        except MeetingNotFoundError:
            self._logger.info("meeting processing skipped reason=deleted")

    def _finish_capture(self, active: _ActiveMeeting) -> list[TimedWord] | None:
        """Stop capture, drain windows, flush and close the live transcriber."""
        # TRANSCRIPT DATA - DO NOT LOG.
        session = active.session
        result = None
        try:
            result = session.stop()
        except Exception as exc:  # noqa: BLE001 - recovery covers an unfinished stop
            self._logger.warning("meeting capture stop failed error_type=%s", type(exc).__name__)
        wait = getattr(session, "wait_for_windows", None)
        drained = not callable(wait) or wait(WINDOW_DRAIN_TIMEOUT_S)
        if not drained:
            self._logger.warning("meeting window drain timed out")
        active.echo_mask = getattr(session, "echo_mask", None)
        live, active.live = active.live, None
        if live is not None:
            frames = getattr(result, "frames", None)
            if drained and isinstance(frames, int):
                active.live_turns = live.finish({channel: frames for channel in CHANNELS})
            else:
                live.close()
            active.labels.stop()
        active.engine_ready.wait(ENGINE_LOAD_TIMEOUT_S)
        transcriber = active.transcriber
        if transcriber is None:
            return None
        transcriber.close()
        if transcriber.failed_windows:
            self._logger.warning(
                "meeting live transcription incomplete failed_windows=%d", transcriber.failed_windows
            )
            return None  # re-transcribe from the audio for a complete record
        return transcriber.words()

    # ------------------------------------------------------------- speaker pass

    def _process(
        self, store: Any, meeting_id: str, words: list[TimedWord] | None,
        echo_mask: EchoMask | None = None,
        live_turns: dict[str, list[SpeakerTurn]] | None = None,
        live_spans: dict[str, list[SpeakerSpan]] | None = None,
    ) -> None:
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        store.update_meeting(meeting_id, state="processing", failure_reason=None)
        self._emit_changed(meeting_id)
        if echo_mask is None:
            # Recovered meeting (or a stop that lost the live mask): replay
            # the recorded echo cancellation over the stored raw channels.
            echo_mask = self._replay_echo_mask(store, meeting_id)
        if words is None:
            self._set_step(ProcessingStep.TRANSCRIBING)
            try:
                words = self._transcribe_from_audio(store, meeting_id, echo_mask)
            except _ProcessingFailure as failure:
                store.update_meeting(meeting_id, state="failed", failure_reason=failure.reason.value)
                self._logger.warning("meeting processing finished state=failed reason=%s", failure.reason.value)
                self._emit_changed(meeting_id)
                return
            store.update_meeting(
                meeting_id,
                turns=MeetingPayload(turns=provisional_turns_by_channel(words)).to_dict()["turns"],
            )

        # Loudspeaker bleed: the mic repeats computer words a moment later.
        words = drop_bleed_words(words)
        reason: FailureReason | None = None
        spans: dict[str, list[SpeakerSpan]] = {}
        if words:
            streamed = self._streamed_spans(words, live_turns)
            if streamed is not None:
                spans = streamed
            else:
                spans, reason = self._speaker_pass(store, meeting_id, words, echo_mask)

        self._set_step(ProcessingStep.SAVING)
        with self._edit_lock:
            record = store.get_meeting(meeting_id)
            if record is None:
                raise MeetingNotFoundError("meeting not found")
            # Names given during recording sit on the speakers the live view
            # showed (streamed ones, or channels); they move by overlap.
            live = live_payload(record, words, live_spans)
            turns = (
                renumbered(aligned_turns(words, spans)) if reason is None
                else provisional_turns_by_channel(words)
            )
            final = MeetingPayload(speakers=speakers_for_turns(turns, provisional=False), turns=turns)
            final = carry_over_names(live, final)
            if reason is None:
                # Without a speaker pass the microphone channel may hold several
                # people, so it is not labelled You (no wrong labels).
                final = apply_you_label(final)
            data = final.to_dict()
            store.update_meeting(
                meeting_id,
                speakers=data["speakers"],
                turns=data["turns"],
                state="failed" if reason else "ready",
                failure_reason=reason.value if reason else None,
            )
        config = self._config()
        if reason is None and not bool(getattr(config, "meeting_keep_audio", True)):
            store.delete_meeting_audio(meeting_id)
        # Apply the meeting-audio window now too, so people who only record
        # meetings (no dictation saves) stay within it. Swallows its own errors.
        run_retention_sweep(config, store)
        self._logger.info(
            "meeting processing finished state=%s reason=%s",
            "failed" if reason else "ready", reason.value if reason else "none",
        )
        self._emit_changed(meeting_id)
        if reason is None and bool(getattr(config, "meeting_auto_draft_notes", False)):
            self._draft_notes(meeting_id)

    def _draft_notes(self, meeting_id: str) -> None:
        hook = self.draft_notes_hook
        if hook is None:
            return
        try:
            hook(meeting_id)
        except Exception as exc:  # noqa: BLE001 - drafting never fails the meeting
            self._logger.warning("meeting notes hook failed error_type=%s", type(exc).__name__)

    def _replay_echo_mask(self, store: Any, meeting_id: str) -> EchoMask | None:
        """The echo mask for stored audio, replayed where cancellation ran live."""
        try:
            audio = MeetingAudio(store, meeting_id)
        except FileNotFoundError:
            return None
        echo = audio.manifest.echo_cancel or {}
        spans = echo.get("spans") or []
        if not spans:
            return None
        started = time.perf_counter()
        try:
            mask = replay_mask(audio.read, audio.frames, spans)
        except Exception as exc:  # noqa: BLE001 - fall back to the raw microphone
            self._logger.warning("meeting echo replay failed error_type=%s", type(exc).__name__)
            return None
        self._logger.info(
            "meeting echo replay finished state=%s spans=%d duration_ms=%d",
            "ran" if mask is not None else "unavailable", len(spans),
            int((time.perf_counter() - started) * 1000),
        )
        return mask

    def _transcribe_from_audio(
        self, store: Any, meeting_id: str, echo_mask: EchoMask | None = None
    ) -> list[TimedWord]:
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        try:
            audio = MeetingAudio(store, meeting_id)
        except FileNotFoundError as exc:
            raise _ProcessingFailure(FailureReason.NO_AUDIO) from exc
        if audio.frames <= 0:
            raise _ProcessingFailure(FailureReason.NO_AUDIO)
        try:
            engine = self._engine_factory()
        except Exception as exc:  # noqa: BLE001 - typed failure
            self._logger.warning("meeting stt load failed error_type=%s", type(exc).__name__)
            raise _ProcessingFailure(FailureReason.TRANSCRIPTION_FAILED) from exc
        transcriber = MeetingTranscriber(
            engine=engine, store=_DiscardTurns(), meeting_id=meeting_id,
            broadcast=None, logger=self._logger,
        )
        window = int(CHUNK_DURATION_SECONDS * SAMPLE_RATE)
        hop = window - int(CHUNK_OVERLAP_SECONDS * SAMPLE_RATE)
        starts = list(range(0, max(1, audio.frames - (window - hop)), hop)) or [0]
        total = len(starts) * len(CHANNELS)
        done = 0
        try:
            for channel in CHANNELS:
                for start in starts:
                    end = min(start + window, audio.frames)
                    samples = audio.read(channel, start, end)
                    if channel == MIC and echo_mask is not None:
                        samples = echo_mask.apply(samples, start)
                    if samples.size and np.any(samples):
                        transcriber.transcribe_window(samples, channel=channel, start=start / SAMPLE_RATE)
                    done += 1
                    self._set_progress(done, total)
        finally:
            transcriber.close()
        if transcriber.failed_windows and not transcriber.words():
            raise _ProcessingFailure(FailureReason.TRANSCRIPTION_FAILED)
        return transcriber.words()

    def _streamed_spans(
        self, words: list[TimedWord], live_turns: dict[str, list[SpeakerTurn]] | None,
    ) -> dict[str, list[SpeakerSpan]] | None:
        """Spans from the live streams, when every channel with words has them."""
        # MEETING AUDIO - DO NOT LOG (speaker counts, timings).
        if live_turns is None:
            return None
        channels = {word.channel for word in words}
        if not channels <= set(live_turns):
            return None
        self._logger.info("meeting diarization engine=streamed fallback=False")
        return spans_by_channel({channel: live_turns[channel] for channel in channels})

    def prefetch_speaker_model(self) -> bool:
        """Download the speaker model in the background for people who use meetings.

        Runs only once first-time meeting setup is done, so people who never
        record a meeting never download it. Idempotent: the server calls it at
        startup and after every config save. True when a download started.
        """
        if self._closed or getattr(self._config(), "meeting_setup_done", False) is not True:
            return False
        try:
            engines = list(self._diarizer_engines())
        except Exception as exc:  # noqa: BLE001 - the meeting-time download remains
            self._logger.warning("meeting diarizer selection failed error_type=%s", type(exc).__name__)
            return False
        return bool(engines) and self._speaker_models.prefetch(engines[0])

    def _configured_engines(self) -> list[DiarizerEngine]:
        selection = getattr(self._config(), "meeting_diarizer", "auto")
        return resolve_engines(selection)

    def _speaker_pass(
        self, store: Any, meeting_id: str, words: list[TimedWord], echo_mask: EchoMask | None,
    ) -> tuple[dict[str, list[SpeakerSpan]], FailureReason | None]:
        """Try each engine in order; the last failure decides the reason.

        There is no fallback engine: with no engine available, or when every
        engine fails, the meeting finishes without speaker labels, with
        ``diarization_models_unavailable`` or ``diarization_failed``.
        """
        # MEETING AUDIO - DO NOT LOG (speaker counts, timings).
        try:
            engines = list(self._diarizer_engines())
        except Exception as exc:  # noqa: BLE001 - selection must not lose the meeting
            self._logger.warning("meeting diarizer selection failed error_type=%s", type(exc).__name__)
            engines = []
        if not engines:
            self._logger.info("meeting diarization engine=none")
            return {}, FailureReason.DIARIZATION_MODELS_UNAVAILABLE
        reason: FailureReason | None = FailureReason.DIARIZATION_FAILED
        for index, engine in enumerate(engines):
            try:
                self._set_step(ProcessingStep.DOWNLOADING_MODELS)
                options = self._speaker_models.ensure(engine, progress_callback=self._set_progress)
            except Exception as exc:  # noqa: BLE001 - typed failure, transcript kept
                self._logger.warning("meeting diarization models unavailable engine=%s error_type=%s",
                                     engine.id, type(exc).__name__)
                reason = FailureReason.DIARIZATION_MODELS_UNAVAILABLE
                continue
            self._set_step(ProcessingStep.DIARIZING)
            try:
                turns = self._diarize_turns(store, meeting_id, engine, options, words, echo_mask)
            except MeetingStoreUnavailableError:
                raise
            except Exception as exc:  # noqa: BLE001 - typed failure, transcript kept
                self._logger.warning("meeting diarization failed engine=%s error_type=%s",
                                     engine.id, type(exc).__name__)
                reason = FailureReason.DIARIZATION_FAILED
                continue
            self._logger.info("meeting diarization engine=%s fallback=%s", engine.id, index > 0)
            return spans_by_channel(turns), None
        return {}, reason

    def _diarize_turns(
        self, store: Any, meeting_id: str, engine: DiarizerEngine, options: Any,
        words: list[TimedWord], echo_mask: EchoMask | None = None,
    ) -> dict[str, list[SpeakerTurn]]:
        """Diarize each channel that has words, from a temporary WAV per channel.

        Channels are diarized separately: the people on the microphone and the
        people in the computer audio are different, and loudspeaker bleed in a
        mix makes the same voice look like extra speakers.
        """
        # MEETING AUDIO - DO NOT LOG (path, timings, speaker counts).
        audio = MeetingAudio(store, meeting_id)
        turns: dict[str, list[SpeakerTurn]] = {}
        for channel in CHANNELS:
            if not any(word.channel == channel for word in words):
                continue
            handle, path = create_owned_temp_file(purpose="meeting-diarize", suffix=".wav")
            try:
                write_channel_wav(audio, handle, channel, echo_mask if channel == MIC else None)
                handle.flush()
                handle.close()
                turns[channel] = engine.make().diarize(Path(path), options)
            finally:
                close_then_unlink(path, (handle,))
        return turns

    # ------------------------------------------------------------- recovery

    def resume_pending(self) -> int:
        """Finalize crash-interrupted meetings and queue their speaker pass.

        Safe to call repeatedly (startup, every unlock). Returns how many
        meetings were queued; 0 while history is locked or unavailable.
        """
        store = self._store()
        if store is None:
            return 0
        with self._lock:
            if self._closed:
                return 0
            exclude = frozenset(self._busy_ids_locked())
        try:
            recovered = recover_interrupted_meetings(store, exclude=exclude)
            for item in recovered:
                if item.state == "failed":
                    store.update_meeting(item.meeting_id, failure_reason=FailureReason.NO_AUDIO.value)
            pending = store.meeting_ids_in_states(("recovering", "processing"))
        except MeetingStoreUnavailableError:
            return 0
        except Exception as exc:  # noqa: BLE001 - recovery retries next time
            self._logger.warning("meeting recovery failed error_type=%s", type(exc).__name__)
            return 0
        queued = 0
        with self._lock:
            busy = self._busy_ids_locked()
            for meeting_id in pending:
                if meeting_id not in busy:
                    self._queue.append(_Job(meeting_id))
                    queued += 1
            if queued:
                self._ensure_worker_locked()
        if recovered or queued:
            self._logger.info("meeting recovery queued=%d finalized=%d", queued, len(recovered))
            self._emit_changed(None)
            self._emit_state()
        return queued

    # ------------------------------------------------------------- edits

    def _require_store(self) -> Any:
        store = self._store()
        if store is None:
            raise MeetingControllerError("history_unavailable", 503)
        return store

    def _require_record(self, store: Any, meeting_id: str) -> dict[str, Any]:
        try:
            record = store.get_meeting(meeting_id)
        except ValueError as exc:
            raise MeetingControllerError("not_found", 404) from exc
        if record is None:
            raise MeetingControllerError("not_found", 404)
        return record

    def _require_editable_turns(self, record: dict[str, Any]) -> None:
        if self.is_busy(record["id"]) or record["state"] not in {"ready", "failed"}:
            raise MeetingControllerError("meeting_busy")

    def _save_payload(self, store: Any, meeting_id: str, payload: MeetingPayload,
                      merged: list[dict[str, Any]], *, turns: bool) -> None:
        # MEETING DATA - DO NOT LOG.
        if turns:
            # A speaker left without turns (every turn reassigned away) no
            # longer counts anywhere, but is kept as a retired record so that
            # reassigning a turn back (Undo) restores it with its name. Merge
            # undo records in ``merged`` are kept as they are.
            spoken = {turn.speaker_id for turn in payload.turns}
            retired = [
                retired_record(s, index) for index, s in enumerate(payload.speakers)
                if s.id not in spoken
            ]
            payload = MeetingPayload(
                speakers=tuple(s for s in payload.speakers if s.id in spoken), turns=payload.turns
            )
            replaced = {r["id"] for r in retired} | spoken
            merged = [
                m for m in merged if not (is_retired_record(m) and m["id"] in replaced)
            ] + retired
        data = payload.to_dict()
        if turns:
            store.update_meeting(meeting_id, speakers=stored_speakers(payload, merged), turns=data["turns"])
        else:
            store.update_meeting(meeting_id, speakers=stored_speakers(payload, merged))
        self._emit_changed(meeting_id)

    def rename_speaker(self, meeting_id: str, speaker_id: str, name: str | None) -> None:
        # MEETING DATA - DO NOT LOG (name).
        store = self._require_store()
        with self._edit_lock:
            record = self._require_record(store, meeting_id)
            payload = payload_from_record(record, provisional=record["state"] != "ready")
            _active, merged = split_stored_speakers(record.get("speakers") or [])
            if (
                not payload.has_speaker(speaker_id)
                and (speaker_id in CHANNELS or speaker_id in self._live_speaker_ids(meeting_id))
                and record["state"] not in {"ready", "failed"}
            ):
                # A live channel speaker can be named before it has spoken, and
                # a streamed speaker exists only in the live view until Stop.
                payload = MeetingPayload(
                    speakers=(*payload.speakers, Speaker(speaker_id, None, True)),
                    turns=payload.turns,
                )
            if not payload.has_speaker(speaker_id):
                raise MeetingControllerError("unknown_speaker", 404)
            self._save_payload(store, meeting_id, rename_speaker(payload, speaker_id, name), merged, turns=False)

    def _live_speaker_ids(self, meeting_id: str) -> set[str]:
        with self._lock:
            active = self._active
        if active is None or active.meeting_id != meeting_id:
            return set()
        return active.labels.speaker_ids()

    def merge_speakers(self, meeting_id: str, source_id: str, target_id: str) -> None:
        store = self._require_store()
        with self._edit_lock:
            record = self._require_record(store, meeting_id)
            self._require_editable_turns(record)
            payload = payload_from_record(record, provisional=False)
            _active, merged = split_stored_speakers(record.get("speakers") or [])
            if not (payload.has_speaker(source_id) and payload.has_speaker(target_id)):
                raise MeetingControllerError("unknown_speaker", 404)
            try:
                result, undo = merge_speakers(payload, source_id=source_id, target_id=target_id)
            except ValueError as exc:
                raise MeetingControllerError("invalid_merge", 400) from exc
            merged = [m for m in merged if m["id"] != source_id] + [merge_record(undo)]
            self._save_payload(store, meeting_id, result, merged, turns=True)

    def undo_merge(self, meeting_id: str, source_id: str | None) -> None:
        store = self._require_store()
        with self._edit_lock:
            record = self._require_record(store, meeting_id)
            self._require_editable_turns(record)
            payload = payload_from_record(record, provisional=False)
            _active, merged = split_stored_speakers(record.get("speakers") or [])
            candidates = [
                m for m in merged
                if is_merge_record(m) and (source_id is None or m["id"] == source_id)
            ]
            if not candidates:
                raise MeetingControllerError("no_merge", 404)
            item = candidates[-1]
            try:
                result = undo_merge(payload, undo_from_record(item))
            except (ValueError, KeyError) as exc:
                raise MeetingControllerError("undo_unavailable") from exc
            merged = [m for m in merged if m is not item]
            self._save_payload(store, meeting_id, result, merged, turns=True)

    @staticmethod
    def _with_speaker(
        payload: MeetingPayload, merged: list[dict[str, Any]], speaker_id: str | None
    ) -> tuple[MeetingPayload, str]:
        """Make ``speaker_id`` available for a move; ``None`` adds a new speaker.

        A speaker an earlier move emptied (retired) comes back with its name
        and position, which is how Undo of such a move restores it.
        """
        if speaker_id is None:
            speaker_id = next_speaker_id([s.id for s in payload.speakers] + [m["id"] for m in merged])
            return MeetingPayload(
                speakers=(*payload.speakers, Speaker(speaker_id, None, False)), turns=payload.turns
            ), speaker_id
        if not payload.has_speaker(speaker_id):
            retired = next((m for m in merged if is_retired_record(m) and m["id"] == speaker_id), None)
            if retired is not None:
                speaker, index = speaker_from_retired(retired)
                speakers = list(payload.speakers)
                speakers.insert(min(index, len(speakers)), speaker)
                payload = MeetingPayload(speakers=tuple(speakers), turns=payload.turns)
        return payload, speaker_id

    def assign_words(
        self, meeting_id: str, turn_index: int, first_word: int, last_word: int,
        speaker_id: str | None,
    ) -> dict[str, Any]:
        """Move a range of one turn's words to a speaker; ``None`` makes a new one.

        Returns where the moved words now sit and who had them, so the caller
        can undo by sending that range back to the previous speaker.
        """
        # MEETING DATA - DO NOT LOG.
        store = self._require_store()
        with self._edit_lock:
            record = self._require_record(store, meeting_id)
            self._require_editable_turns(record)
            payload = payload_from_record(record, provisional=False)
            _active, merged = split_stored_speakers(record.get("speakers") or [])
            if not 0 <= turn_index < len(payload.turns):
                raise MeetingControllerError("unknown_turn", 404)
            previous = payload.turns[turn_index].speaker_id
            payload, speaker_id = self._with_speaker(payload, merged, speaker_id)
            try:
                result, where = assign_words(payload, turn_index, first_word, last_word, speaker_id)
            except IndexError as exc:
                raise MeetingControllerError("unknown_word", 404) from exc
            except KeyError as exc:
                raise MeetingControllerError("unknown_speaker", 404) from exc
            self._save_payload(store, meeting_id, result, merged, turns=True)
            return {
                "speaker_id": speaker_id,
                "previous_speaker_id": previous,
                "turn_index": where.turn_index,
                "first_word": where.first_word,
                "last_word": where.last_word,
            }

    def edit_turn(
        self, meeting_id: str, turn_index: int, text: str,
        split: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Set one turn's text and optionally split part of it off.

        ``split`` gives character offsets into ``text`` (``start``/``end``;
        equal for a cursor) and the speaker to give those words to (``None``
        makes a new one). Edit and split land together and are undone
        together: the result is what ``undo_turn_edit`` takes.
        """
        # MEETING DATA - DO NOT LOG.
        store = self._require_store()
        with self._edit_lock:
            record = self._require_record(store, meeting_id)
            self._require_editable_turns(record)
            payload = payload_from_record(record, provisional=False)
            _active, merged = split_stored_speakers(record.get("speakers") or [])
            if not 0 <= turn_index < len(payload.turns):
                raise MeetingControllerError("unknown_turn", 404)
            try:
                payload, old = edit_turn_text(payload, turn_index, text)
            except ValueError as exc:
                raise MeetingControllerError("empty_turn", 400) from exc
            result: dict[str, Any] = {
                "turn_index": turn_index,
                "previous_words": [
                    {"text": w.text, "start": w.start, "end": w.end, "channel": w.channel} for w in old
                ],
                "split": None,
            }
            if split is not None:
                try:
                    first, last = words_at(text, int(split["start"]), int(split["end"]))
                except (KeyError, TypeError, ValueError) as exc:
                    raise MeetingControllerError("nothing_to_split", 400) from exc
                previous = payload.turns[turn_index].speaker_id
                payload, speaker_id = self._with_speaker(payload, merged, split.get("speaker_id"))
                try:
                    payload, where = assign_words(payload, turn_index, first, last, speaker_id)
                except KeyError as exc:
                    raise MeetingControllerError("unknown_speaker", 404) from exc
                result["split"] = {
                    "speaker_id": speaker_id,
                    "previous_speaker_id": previous,
                    "turn_index": where.turn_index,
                    "first_word": where.first_word,
                    "last_word": where.last_word,
                    "count": last - first + 1,
                }
            self._save_payload(store, meeting_id, payload, merged, turns=True)
            return result

    def undo_turn_edit(
        self, meeting_id: str, turn_index: int, previous_words: list[dict[str, Any]],
        split: dict[str, Any] | None = None,
    ) -> None:
        """Reverse ``edit_turn``: give split words back, then restore the words."""
        # MEETING DATA - DO NOT LOG.
        store = self._require_store()
        with self._edit_lock:
            record = self._require_record(store, meeting_id)
            self._require_editable_turns(record)
            payload = payload_from_record(record, provisional=False)
            _active, merged = split_stored_speakers(record.get("speakers") or [])
            try:
                exact = [
                    TimedWord(str(w["text"]), float(w["start"]), float(w["end"]), str(w["channel"]))
                    for w in previous_words
                ]
            except (KeyError, TypeError, ValueError) as exc:
                raise MeetingControllerError("invalid_words", 400) from exc
            if not exact:
                raise MeetingControllerError("invalid_words", 400)
            try:
                if split is not None:
                    payload, speaker_id = self._with_speaker(
                        payload, merged, str(split["previous_speaker_id"])
                    )
                    payload, where = assign_words(
                        payload, int(split["turn_index"]), int(split["first_word"]),
                        int(split["last_word"]), speaker_id,
                    )
                    turn_index = where.turn_index
                if not 0 <= turn_index < len(payload.turns):
                    raise IndexError(turn_index)
                last = len(payload.turns[turn_index].words) - 1
                payload, _where, _old = replace_words(payload, turn_index, 0, last, words=exact)
            except (KeyError, TypeError, ValueError) as exc:
                raise MeetingControllerError("invalid_split", 400) from exc
            except IndexError as exc:
                raise MeetingControllerError("unknown_turn", 404) from exc
            self._save_payload(store, meeting_id, payload, merged, turns=True)

    def reassign_turn(self, meeting_id: str, turn_index: int, speaker_id: str) -> None:
        store = self._require_store()
        with self._edit_lock:
            record = self._require_record(store, meeting_id)
            self._require_editable_turns(record)
            payload = payload_from_record(record, provisional=False)
            _active, merged = split_stored_speakers(record.get("speakers") or [])
            if not payload.has_speaker(speaker_id):
                # Reassigning back to a speaker an earlier reassignment
                # emptied (Undo) restores it, name and position included.
                retired = next(
                    (m for m in merged if is_retired_record(m) and m["id"] == speaker_id), None
                )
                if retired is not None:
                    speaker, index = speaker_from_retired(retired)
                    speakers = list(payload.speakers)
                    speakers.insert(min(index, len(speakers)), speaker)
                    payload = MeetingPayload(speakers=tuple(speakers), turns=payload.turns)
            try:
                result = reassign_turn(payload, turn_index, speaker_id)
            except IndexError as exc:
                raise MeetingControllerError("unknown_turn", 404) from exc
            except KeyError as exc:
                raise MeetingControllerError("unknown_speaker", 404) from exc
            self._save_payload(store, meeting_id, result, merged, turns=True)

    def update_details(self, meeting_id: str, changes: dict[str, Any]) -> None:
        """Update title, notes and/or drafted sections (already validated)."""
        # MEETING DATA - DO NOT LOG.
        store = self._require_store()
        with self._edit_lock:
            self._require_record(store, meeting_id)
            if changes:
                store.update_meeting(meeting_id, **changes)
        self._emit_changed(meeting_id)

    def apply_drafted_sections(self, meeting_id: str, sections: list[dict[str, Any]],
                               profile_id: str, *, overwrite_edited: bool,
                               drafted_with: dict[str, str] | None = None) -> None:
        """Save drafted sections; user notes are never touched.

        Without ``overwrite_edited`` a stored section the user edited (also one
        edited while the draft ran) is kept and only the others are replaced.
        ``drafted_with`` records the route's provider and model, so the page
        can offer Redraft once the notes model changes.
        """
        # MEETING DATA - DO NOT LOG.
        store = self._require_store()
        with self._edit_lock:
            record = self._require_record(store, meeting_id)
            if not overwrite_edited:
                kept = {
                    section.get("id"): section for section in record.get("sections") or []
                    if isinstance(section, dict) and section.get("edited") is True
                }
                sections = [kept.get(section["id"], section) for section in sections]
            changes: dict[str, Any] = {"sections": sections, "profile_id": profile_id}
            if drafted_with is not None:
                changes["drafted_with"] = dict(drafted_with)
                # A new draft earns a fresh look at the notes warning.
                changes["notes_warning_dismissed"] = None
            store.update_meeting(meeting_id, **changes)
        self._emit_changed(meeting_id)

    def delete(self, meeting_id: str) -> bool:
        store = self._require_store()
        if self.is_busy(meeting_id):
            raise MeetingControllerError("meeting_busy")
        with self._edit_lock:
            try:
                deleted = store.delete_meeting(meeting_id)
            except ValueError as exc:
                raise MeetingControllerError("not_found", 404) from exc
        if deleted:
            self._emit_changed(meeting_id)
        return deleted

    def delete_audio(self, meeting_id: str) -> bool:
        """Delete one meeting's audio; its transcript, speakers and notes stay."""
        store = self._require_store()
        if self.is_busy(meeting_id):
            raise MeetingControllerError("meeting_busy")
        with self._edit_lock:
            try:
                if store.get_meeting(meeting_id) is None:
                    raise MeetingControllerError("not_found", 404)
                store.delete_meeting_audio(meeting_id)
            except ValueError as exc:
                raise MeetingControllerError("not_found", 404) from exc
        self._emit_changed(meeting_id)
        return True

    def delete_all_audio(self) -> int:
        """Delete the audio of every finished, non-failed meeting. Returns count."""
        store = self._require_store()
        with self._edit_lock:
            count = store.delete_all_meeting_audio()
        if count:
            self._emit_changed(None)
        return count

    def audio_usage(self) -> dict[str, int]:
        return self._require_store().meeting_audio_usage()

    def speaker_suggestions(self, meeting_id: str, query: str, *, limit: int = 5,
                            max_meetings: int = 200) -> list[str]:
        # MEETING DATA - DO NOT LOG (names).
        store = self._require_store()
        record = self._require_record(store, meeting_id)
        current = [
            s.display_name for s in payload_from_record(record, provisional=False).speakers
            if s.display_name
        ]
        names: list[str] = []
        before: int | None = None
        seen = 0
        while seen < max_meetings:
            page = store.list_meetings(before=before, limit=50)
            for item in page["items"]:
                if item["id"] == meeting_id:
                    continue
                active, _merged = split_stored_speakers(item.get("speakers") or [])
                names.extend(s.display_name for s in active if s.display_name)
            seen += len(page["items"])
            before = page["next_cursor"]
            if before is None:
                break
        return suggest_names(query or "", names, exclude=current, limit=limit)

    # ------------------------------------------------------------- shutdown

    def shutdown(self) -> None:
        """Stop an active recording and the queue; stored states resume next launch."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            active, self._active = self._active, None
            self._queue.clear()
        self._speaker_models.close()
        if active is None:
            return
        self._close_live(active)
        try:
            active.session.stop()
        except Exception as exc:  # noqa: BLE001 - recovery finalizes next launch
            self._logger.warning("meeting capture stop failed error_type=%s", type(exc).__name__)
        active.engine_ready.wait(5.0)
        if active.transcriber is not None:
            active.transcriber.close()


def spans_by_channel(turns: dict[str, list[SpeakerTurn]]) -> dict[str, list[SpeakerSpan]]:
    """Per-channel diarizer turns to spans with meeting-wide speaker ids.

    Speakers are numbered ``s1``, ``s2``... by first appearance across all
    channels; one channel's speaker never shares an id with another's.
    """
    labelled = sorted(
        ((turn.start, turn.end, channel, turn.speaker) for channel, items in turns.items() for turn in items)
    )
    ids: dict[tuple[str, int], str] = {}
    spans: dict[str, list[SpeakerSpan]] = {channel: [] for channel in turns}
    for start, end, channel, speaker in labelled:
        key = (channel, speaker)
        if key not in ids:
            ids[key] = f"s{len(ids) + 1}"
        spans[channel].append(SpeakerSpan(ids[key], start, end))
    return spans


def renumbered(turns: tuple) -> tuple:
    """Rename diarized ids to ``s1``, ``s2``... in order of first spoken turn."""
    ids: dict[str, str] = {}
    for turn in turns:
        ids.setdefault(turn.speaker_id, f"s{len(ids) + 1}")
    return tuple(replace(turn, speaker_id=ids[turn.speaker_id]) for turn in turns)


def aligned_turns(words: list[TimedWord], spans: dict[str, list[SpeakerSpan]]) -> tuple:
    """Give each word its channel's speaker, then group turns in conversation order.

    A channel without speaker spans keeps the channel as the speaker. Turn
    grouping across channels is ``alignment.group_turns_across_channels``.
    """
    # ============================================================================
    # TRANSCRIPT DATA - DO NOT LOG
    # MAKE SURE you do not log transcript data anywhere. If you add a new function
    # that receives, returns, or passes transcript text, COPY this banner to it.
    # ============================================================================
    by_channel = {
        channel: sorted(items, key=lambda span: (span.start, span.end))
        for channel, items in spans.items() if items
    }

    def speaker(word: TimedWord) -> str:
        channel_spans = by_channel.get(word.channel)
        return _speaker_for_word(word, channel_spans) if channel_spans else word.channel

    return group_turns_across_channels(words, speaker)


__all__ = [
    "FailureReason", "MEETINGS_CHANGED_EVENT", "MEETING_STATE_EVENT", "MeetingController",
    "MeetingControllerError", "MeetingPhase", "ProcessingStep", "aligned_turns",
    "default_capture_sources", "spans_by_channel",
]
