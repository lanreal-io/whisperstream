"""Meeting controller, REST routes and events.

A real ``TranscriptStore`` and ``MeetingCaptureSession`` (in a temporary
``WHISPERSTREAM_DATA_DIR``) run with fake capture sources, a fake STT engine
and a fake diarizer, so the whole start -> record -> end -> speaker pass ->
ready flow is exercised without audio devices or models.
"""
from __future__ import annotations

import threading
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from whisperstream.history_security_contract import SecurityAvailability
from whisperstream.meetings.capture_session import (
    MeetingCaptureCapability,
    MicrophoneUnavailableError,
    recover_interrupted_meetings,
)
from whisperstream.meetings.controller import (
    MEETING_STATE_EVENT,
    MEETINGS_CHANGED_EVENT,
    MeetingController,
    spans_by_channel,
)
from whisperstream.meetings.diarization import (
    DiarizationFailed,
    SpeakerTurn,
    wav_duration_seconds,
)
from whisperstream.meetings.diarizer_registry import DiarizerEngine
from whisperstream.meetings.records import iter_wav_bytes, wav_header, wav_size
from whisperstream.meetings.segment_writer import MeetingAudio
from whisperstream.server.routes.meetings import register_meeting_routes
from whisperstream.stt_contracts import DetailedTranscriptionResult

SR = 16_000


# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #


class FakeSource:
    def __init__(self, *, fail: Exception | None = None) -> None:
        self.fail = fail
        self.on_audio = None
        self.stopped = False

    def start(self, *, origin_ns, on_audio, on_event):
        if self.fail is not None:
            raise self.fail
        self.on_audio = on_audio

    def push(self, seconds: float, *, amp: float = 0.3, at: int | None = 0) -> None:
        n = int(seconds * SR)
        rng = np.random.default_rng(int(seconds * 1000))
        block = (amp * rng.uniform(-1, 1, n)).astype(np.float32) if amp else np.zeros(n, np.float32)
        self.on_audio(block, at)

    def stop(self) -> None:
        self.stopped = True


def _result(*words: tuple[str, float, float]) -> DetailedTranscriptionResult:
    return DetailedTranscriptionResult(
        text=" ".join(w for w, _, _ in words),
        tokens=tuple("▁" + w for w, _, _ in words),
        timestamps=tuple(s for _, s, _ in words),
        durations=tuple(d for _, _, d in words),
    )


WORDS = (("alpha", 0.5, 0.3), ("bravo", 1.0, 0.3), ("charlie", 2.0, 0.3), ("delta", 3.0, 0.3))


class FakeEngine:
    def __init__(self) -> None:
        self.calls = 0
        self.shutdowns = 0

    def transcribe_chunk_detailed(self, audio, *, sample_rate=16_000):
        self.calls += 1
        if audio.size < 3 * SR:
            # A short gap-recovery decode of the noise after the last word.
            return DetailedTranscriptionResult(text="")
        return _result(*WORDS)

    def shutdown(self) -> None:
        self.shutdowns += 1


class FakeDiarizer:
    def __init__(self, turns=None, error: Exception | None = None) -> None:
        self.turns = turns if turns is not None else [SpeakerTurn(0.0, 1.8, 3), SpeakerTurn(1.8, 4.0, 7)]
        self.error = error
        self.paths: list[Path] = []
        self.durations: list[float] = []

    def diarize(self, wav_path, options):
        self.paths.append(Path(wav_path))
        self.durations.append(wav_duration_seconds(Path(wav_path)))
        if self.error is not None:
            raise self.error
        return list(self.turns)


OPTIONS = SimpleNamespace(model=Path("model.gguf"))


class Harness:
    def __init__(self, store, *, available=True, mic_fail=None, diarizer=None,
                 models_error=None, config=None, engine_error=None, diarizer_engines=None) -> None:
        self.store = store
        self.events: list[dict] = []
        self.mic = FakeSource(fail=mic_fail)
        self.computer = FakeSource()
        self.engines: list[FakeEngine] = []
        self.diarizer = diarizer or FakeDiarizer()
        self.models_error = models_error
        self.engine_error = engine_error
        self.progress_calls = 0
        self.notes: list[str] = []
        self.config = config or SimpleNamespace(
            meeting_capture_mic=True, meeting_capture_computer=True,
            meeting_keep_audio=True, meeting_auto_draft_notes=True,
            meeting_notes_profile_id="meeting", audio_input_device="",
        )
        self.controller = MeetingController(
            store=lambda: self.store,
            config=lambda: self.config,
            broadcast=self.events.append,
            engine_factory=self._engine,
            capability=lambda: (
                MeetingCaptureCapability(True, True) if available
                else MeetingCaptureCapability(False, False, "unsupported_platform")
            ),
            capture_sources=lambda config, mic, computer: (self.mic, self.computer if computer else None),
            draft_notes_hook=self.notes.append,
            # Platform engines never load in tests (conftest); register one explicitly.
            diarizer_engines=diarizer_engines or (lambda: [self.default_engine()]),
        )

    def default_engine(self) -> DiarizerEngine:
        return DiarizerEngine(id="nemotron3", available=lambda: True,
                              ensure=self._ensure_models, make=lambda: self.diarizer)

    def _engine(self):
        if self.engine_error is not None:
            raise self.engine_error
        engine = FakeEngine()
        self.engines.append(engine)
        return engine

    def _ensure_models(self, progress_callback=None, cancel_event=None):
        if self.models_error is not None:
            raise self.models_error
        if progress_callback is not None:
            progress_callback(50, 100)
            progress_callback(100, 100)
        self.progress_calls += 1
        return OPTIONS

    def wait_idle(self, timeout: float = 15.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.controller.state()["phase"] == "idle":
                return
            time.sleep(0.02)
        raise AssertionError("meeting processing did not finish")

    def record(self, seconds: float = 5.0, *, title: str = "Weekly sync") -> str:
        state = self.controller.start(title=title)
        assert state["phase"] == "recording"
        self.mic.push(seconds)
        self.computer.push(seconds, amp=0.0)
        return state["meeting_id"]


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("WHISPERSTREAM_DATA_DIR", str(tmp_path))
    from whisperstream.transcript_store import TranscriptStore

    s = TranscriptStore()
    yield s
    s.close()


@pytest.fixture()
def harness(store):
    h = Harness(store)
    yield h
    h.controller.shutdown()


# --------------------------------------------------------------------------- #
# Controller flow
# --------------------------------------------------------------------------- #


def test_full_flow_produces_a_ready_meeting_with_speakers(harness, store):
    meeting_id = harness.record()
    assert store.get_meeting(meeting_id)["state"] == "recording"
    state = harness.controller.end()
    assert state["phase"] == "processing" and state["meeting_id"] == meeting_id
    harness.wait_idle()

    record = store.get_meeting(meeting_id)
    assert record["state"] == "ready" and record["failure_reason"] is None
    assert record["title"] == "Weekly sync"
    assert [s["id"] for s in record["speakers"]] == ["s1", "s2"]
    assert all(s["provisional"] is False for s in record["speakers"])
    assert [(t["speaker_id"], [w["text"] for w in t["words"]]) for t in record["turns"]] == [
        ("s1", ["alpha", "bravo"]), ("s2", ["charlie", "delta"]),
    ]
    assert record["duration_ms"] == 5000 and record["has_audio"]
    # Live engine closed; only the non-silent mic window was decoded.
    # One window, plus one gap-recovery decode of the wordless noise after "delta".
    assert harness.engines[0].shutdowns == 1 and harness.engines[0].calls == 2
    # The mixed temp WAV was the full recording and was deleted afterwards.
    assert harness.diarizer.durations == [5.0]
    assert not harness.diarizer.paths[0].exists()
    assert harness.notes == [meeting_id]


def test_events_report_phases_steps_and_changes(harness):
    meeting_id = harness.record()
    harness.controller.end()
    harness.wait_idle()
    states = [e for e in harness.events if e["type"] == MEETING_STATE_EVENT]
    phases = [e["phase"] for e in states]
    assert phases[0] == "recording" and "processing" in phases and phases[-1] == "idle"
    steps = [e["processing"]["step"] for e in states if e["processing"] and e["processing"]["step"]]
    for step in ("finishing", "downloading_models", "diarizing", "saving"):
        assert step in steps
    assert any(
        e["processing"] and e["processing"]["progress"] == {"done": 100, "total": 100} for e in states
    )
    changed = [e for e in harness.events if e["type"] == MEETINGS_CHANGED_EVENT]
    assert changed and all(e["meeting_id"] == meeting_id for e in changed)
    transcript = [e for e in harness.events if e["type"] == "meeting.transcript"]
    assert transcript and transcript[0]["meeting_id"] == meeting_id
    # Content-free events carry no text.
    assert "alpha" not in repr(states + changed)


def test_live_names_carry_over_and_you_rule(store):
    h = Harness(store, diarizer=FakeDiarizer([SpeakerTurn(0.0, 4.0, 0)]))
    try:
        meeting_id = h.record()
        time.sleep(0.05)
        h.controller.end()
        h.wait_idle()
        record = store.get_meeting(meeting_id)
        assert record["speakers"] == [{"id": "s1", "display_name": "You", "provisional": False}]
    finally:
        h.controller.shutdown()

    h = Harness(store, diarizer=FakeDiarizer([SpeakerTurn(0.0, 4.0, 0)]))
    try:
        meeting_id = h.record()
        h.controller.rename_speaker(meeting_id, "mic", "Dana")  # renamed while provisional
        h.controller.end()
        h.wait_idle()
        assert store.get_meeting(meeting_id)["speakers"][0]["display_name"] == "Dana"
    finally:
        h.controller.shutdown()


def test_diarization_failure_keeps_channel_transcript_with_typed_reason(store):
    h = Harness(store, diarizer=FakeDiarizer(error=DiarizationFailed("x")))
    try:
        meeting_id = h.record()
        h.controller.end()
        h.wait_idle()
        record = store.get_meeting(meeting_id)
        assert record["state"] == "failed" and record["failure_reason"] == "diarization_failed"
        assert [t["speaker_id"] for t in record["turns"]] == ["mic"]
        # No speaker pass, so no person label (not even You) on the channel.
        assert record["speakers"][0]["display_name"] is None
        assert h.notes == []
    finally:
        h.controller.shutdown()


def test_no_available_engine_finishes_without_speaker_labels(store):
    h = Harness(store, diarizer_engines=lambda: [])
    try:
        meeting_id = h.record()
        h.controller.end()
        h.wait_idle()
        record = store.get_meeting(meeting_id)
        assert record["state"] == "failed"
        assert record["failure_reason"] == "diarization_models_unavailable"
        assert [t["speaker_id"] for t in record["turns"]] == ["mic"]
        assert record["speakers"][0]["display_name"] is None
        assert h.diarizer.paths == [] and h.progress_calls == 0
    finally:
        h.controller.shutdown()


def test_failing_engine_selection_finishes_without_speaker_labels(store):
    def broken():
        raise RuntimeError("selection")

    h = Harness(store, diarizer_engines=broken)
    try:
        meeting_id = h.record()
        h.controller.end()
        h.wait_idle()
        assert store.get_meeting(meeting_id)["failure_reason"] == "diarization_models_unavailable"
    finally:
        h.controller.shutdown()


def test_missing_models_fail_with_typed_reason(store):
    h = Harness(store, models_error=OSError("offline"))
    try:
        meeting_id = h.record()
        h.controller.end()
        h.wait_idle()
        record = store.get_meeting(meeting_id)
        assert record["failure_reason"] == "diarization_models_unavailable"
        assert h.diarizer.paths == []
    finally:
        h.controller.shutdown()


def test_keep_audio_off_deletes_audio_after_processing(store):
    h = Harness(store)
    h.config.meeting_keep_audio = False
    try:
        meeting_id = h.record()
        h.controller.end()
        h.wait_idle()
        record = store.get_meeting(meeting_id)
        assert record["state"] == "ready" and not record["has_audio"]
        assert not store.meeting_dir(meeting_id).exists()
    finally:
        h.controller.shutdown()


def test_processing_applies_meeting_audio_window(store):
    import time as _time

    now = int(_time.time() * 1000)
    old = store.create_meeting(created_at=now - 40 * 86_400_000)
    store.update_meeting(old, state="ready", ended_at=now - 40 * 86_400_000)
    old_dir = store.meeting_dir(old)
    old_dir.mkdir(parents=True, exist_ok=True)
    (old_dir / "seg-000000.bin").write_bytes(b"x")
    store.update_meeting(old, audio_path=f"meetings/{old}")
    h = Harness(store)
    h.config.meeting_audio_retention_days = 30
    h.config.transcript_retention_days = 7
    try:
        meeting_id = h.record()
        h.controller.end()
        h.wait_idle()
        assert store.get_meeting(meeting_id)["has_audio"] is True
        old_record = store.get_meeting(old)
        assert old_record is not None and old_record["has_audio"] is False
    finally:
        h.controller.shutdown()


def test_start_errors_are_typed(store):
    from whisperstream.meetings.controller import MeetingControllerError

    h = Harness(store, available=False)
    with pytest.raises(MeetingControllerError) as exc:
        h.controller.start()
    assert exc.value.code == "unsupported_platform"
    assert h.controller.state()["available"] is False
    assert h.controller.state()["unavailable_reason"] == "unsupported_platform"

    h = Harness(store, mic_fail=RuntimeError("no device"))
    with pytest.raises(MeetingControllerError) as exc:
        h.controller.start()
    assert exc.value.code == "microphone_unavailable" and exc.value.status == 503
    assert store.list_meetings()["items"] == []

    h = Harness(store)
    h.config.meeting_capture_mic = False
    h.config.meeting_capture_computer = False
    with pytest.raises(MeetingControllerError) as exc:
        h.controller.start()
    assert exc.value.code == "no_capture_source"

    h = Harness(store)
    h.record()
    with pytest.raises(MeetingControllerError) as exc:
        h.controller.start()
    assert exc.value.code == "already_recording"
    h.controller.shutdown()
    with pytest.raises(MeetingControllerError) as exc:
        Harness(store).controller.end()
    assert exc.value.code == "not_recording"


def test_computer_audio_unavailable_keeps_recording_the_mic(store):
    h = Harness(store)
    h.computer.fail = RuntimeError("loopback")
    try:
        h.controller.start()
        state = h.controller.state()
        assert state["phase"] == "recording"
        assert state["mic"] == "active" and state["computer"] == "unavailable"
        h.mic.push(3.0)
        h.controller.end()
        h.wait_idle()
    finally:
        h.controller.shutdown()


def test_recovered_meeting_is_retranscribed_and_processed(store):
    # Simulate a crash: record, then abandon the session without ending.
    h = Harness(store)
    meeting_id = h.record(6.0)
    time.sleep(0.6)  # let the pump checkpoint the open segment
    h.controller._active.session.stop()  # finalize segments like a clean stop
    store.update_meeting(meeting_id, state="recording")
    h.controller._active = None

    fresh = Harness(store)
    try:
        assert fresh.controller.resume_pending() == 1
        fresh.wait_idle()
        record = store.get_meeting(meeting_id)
        assert record["state"] == "ready"
        assert {s["id"] for s in record["speakers"]} == {"s1", "s2"}
        assert fresh.engines and fresh.engines[0].shutdowns == 1
        # Nothing left to resume.
        assert fresh.controller.resume_pending() == 0
    finally:
        fresh.controller.shutdown()


def test_recovered_meeting_without_audio_fails_no_audio(store):
    meeting_id = store.create_meeting(title="t")
    h = Harness(store)
    try:
        assert h.controller.resume_pending() == 0
        record = store.get_meeting(meeting_id)
        assert record["state"] == "failed" and record["failure_reason"] == "no_audio"
    finally:
        h.controller.shutdown()


def test_resume_while_locked_does_nothing(store):
    from whisperstream.transcript_store import MeetingStoreUnavailableError

    store.create_meeting(title="t")
    store.clear_data_key()
    with pytest.raises(MeetingStoreUnavailableError):
        recover_interrupted_meetings(store)
    h = Harness(store)
    assert h.controller.resume_pending() == 0


def test_spans_number_speakers_across_channels_by_first_appearance():
    spans = spans_by_channel({
        "computer": [SpeakerTurn(5, 6, 0), SpeakerTurn(0, 1, 4)],
        "mic": [SpeakerTurn(2, 3, 0)],
    })
    assert [(s.speaker_id, s.start) for s in spans["computer"]] == [("s1", 0), ("s3", 5)]
    assert [(s.speaker_id, s.start) for s in spans["mic"]] == [("s2", 2)]


def test_each_channel_is_diarized_and_bleed_is_dropped(store):
    """Computer speech plus its delayed loudspeaker copy on the mic."""
    h = Harness(store, diarizer=FakeDiarizer([SpeakerTurn(0.0, 1.8, 0), SpeakerTurn(1.8, 4.0, 1)]))
    try:
        meeting_id = h.controller.start()["meeting_id"]
        h.mic.push(5.0)
        h.computer.push(5.0, amp=0.2)
        h.controller.end()
        h.wait_idle()
        record = store.get_meeting(meeting_id)
        # Both channels decoded the same words; the mic copies were bleed.
        words = [(w["text"], w["channel"]) for t in record["turns"] for w in t["words"]]
        assert words == [(w, "computer") for w, _, _ in WORDS]
        # Only the computer channel still had words, so only it was diarized.
        assert len(h.diarizer.paths) == 1
        assert [s["id"] for s in record["speakers"]] == ["s1", "s2"]
        assert all(s["display_name"] is None for s in record["speakers"])  # no You without mic speech
    finally:
        h.controller.shutdown()


def test_mixed_wav_bytes_match_header_and_ranges(harness, store):
    meeting_id = harness.record(2.0)
    harness.controller.end()
    harness.wait_idle()
    audio = MeetingAudio(store, meeting_id)
    full = b"".join(iter_wav_bytes(audio, 0, wav_size(audio) - 1, chunk_frames=5000))
    assert len(full) == wav_size(audio) and full[:44] == wav_header(audio.frames)
    part = b"".join(iter_wav_bytes(audio, 30, 10_029, chunk_frames=777))
    assert part == full[30:10_030]


# --------------------------------------------------------------------------- #
# Speaker operations
# --------------------------------------------------------------------------- #


@pytest.fixture()
def ready_meeting(harness, store):
    meeting_id = harness.record()
    harness.controller.end()
    harness.wait_idle()
    return meeting_id


def test_rename_merge_undo_reassign(harness, store, ready_meeting):
    c = harness.controller
    c.rename_speaker(ready_meeting, "s1", "  Ana  ")
    assert store.get_meeting(ready_meeting)["speakers"][0]["display_name"] == "Ana"

    c.merge_speakers(ready_meeting, "s2", "s1")
    record = store.get_meeting(ready_meeting)
    assert {t["speaker_id"] for t in record["turns"]} == {"s1"}

    c.undo_merge(ready_meeting, None)
    record = store.get_meeting(ready_meeting)
    assert [t["speaker_id"] for t in record["turns"]] == ["s1", "s2"]
    assert [s["id"] for s in record["speakers"]] == ["s1", "s2"]

    c.reassign_turn(ready_meeting, 1, "s1")
    assert [t["speaker_id"] for t in store.get_meeting(ready_meeting)["turns"]] == ["s1", "s1"]


def test_note_placeholders_follow_rename_merge_and_undo(harness, store, ready_meeting):
    from whisperstream.meetings.records import export_markdown

    c = harness.controller
    sections = [
        {"id": "summary", "items": [{"text": "{s2} proposed a pilot."}], "edited": False},
        {"id": "action_items", "items": [{"text": "{s1} sends the table to {s2}.",
                                          "owner_speaker_id": "s2"}], "edited": False},
    ]
    c.update_details(ready_meeting, {"sections": sections})

    def export() -> str:
        return export_markdown(store.get_meeting(ready_meeting))

    def found(q: str) -> bool:
        return any(i["id"] == ready_meeting for i in store.list_meetings(q=q)["items"])

    body = export()
    assert "- Speaker 2 proposed a pilot." in body
    assert "- Speaker 1 sends the table to Speaker 2. (Speaker 2)" in body
    assert "{s" not in body

    c.rename_speaker(ready_meeting, "s1", "Ana")
    c.rename_speaker(ready_meeting, "s2", "Bo")
    assert "- Ana sends the table to Bo. (Bo)" in export()
    assert found("bo proposed") and not found("speaker 2 proposed")

    # A merged-away speaker renders as the speaker it was merged into.
    c.merge_speakers(ready_meeting, "s2", "s1")
    body = export()
    assert "- Ana proposed a pilot." in body and "- Ana sends the table to Ana. (Ana)" in body
    assert found("ana proposed")

    c.undo_merge(ready_meeting, None)
    assert "- Bo proposed a pilot." in export()
    assert found("bo proposed")
    # Storage keeps the placeholders.
    assert store.get_meeting(ready_meeting)["sections"][0]["items"][0]["text"] == "{s2} proposed a pilot."


def test_speaker_left_without_turns_is_pruned(harness, store, ready_meeting):
    from whisperstream.meetings.records import public_meeting

    c = harness.controller
    c.rename_speaker(ready_meeting, "s2", "Bo")
    c.merge_speakers(ready_meeting, "s2", "s1")  # s1 adopts "Bo"; s2 kept as undo data
    c.undo_merge(ready_meeting, None)
    c.reassign_turn(ready_meeting, 1, "s1")  # s2's only turn moves away
    record = store.get_meeting(ready_meeting)
    active = [s for s in record["speakers"] if "retired" not in s]
    assert [s["id"] for s in active] == ["s1"]
    for include_turns in (False, True):
        public = public_meeting(record, include_turns=include_turns)
        assert [s["id"] for s in public["speakers"]] == ["s1"]
        assert public["merges"] == []


def test_undo_of_reassign_restores_emptied_speaker_with_name(harness, store, ready_meeting):
    from whisperstream.meetings.controller import MeetingControllerError
    from whisperstream.meetings.records import public_meeting

    c = harness.controller
    c.rename_speaker(ready_meeting, "s2", "Bo")
    c.reassign_turn(ready_meeting, 1, "s1")  # empties s2, which is retired
    record = store.get_meeting(ready_meeting)
    retired = [s for s in record["speakers"] if "retired" in s]
    assert [(s["id"], s["display_name"]) for s in retired] == [("s2", "Bo")]
    assert [s["id"] for s in public_meeting(record, include_turns=True)["speakers"]] == ["s1"]
    # Renaming or merging a retired speaker is still unknown.
    with pytest.raises(MeetingControllerError) as exc:
        c.rename_speaker(ready_meeting, "s2", "X")
    assert exc.value.code == "unknown_speaker"

    c.reassign_turn(ready_meeting, 1, "s2")  # Undo
    record = store.get_meeting(ready_meeting)
    assert [t["speaker_id"] for t in record["turns"]] == ["s1", "s2"]
    assert record["speakers"] == [
        {"id": "s1", "display_name": None, "provisional": False},
        {"id": "s2", "display_name": "Bo", "provisional": False},
    ]
    public = public_meeting(record, include_turns=True)
    assert [(s["id"], s["display_name"]) for s in public["speakers"]] == [("s1", None), ("s2", "Bo")]

    # A speaker never in the meeting is still refused.
    with pytest.raises(MeetingControllerError) as exc:
        c.reassign_turn(ready_meeting, 1, "s9")
    assert exc.value.code == "unknown_speaker"


def test_assign_words_to_a_new_speaker_and_undo(harness, store, ready_meeting):
    from whisperstream.meetings.controller import MeetingControllerError

    c = harness.controller
    before = store.get_meeting(ready_meeting)
    first = before["turns"][0]
    assert len(first["words"]) >= 2
    last = len(first["words"]) - 1

    result = c.assign_words(ready_meeting, 0, 1, last, None)
    assert result == {
        "speaker_id": "s3", "previous_speaker_id": first["speaker_id"],
        "turn_index": 1, "first_word": 0, "last_word": last - 1,
    }
    record = store.get_meeting(ready_meeting)
    assert [t["speaker_id"] for t in record["turns"]][:2] == [first["speaker_id"], "s3"]
    assert {"id": "s3", "display_name": None, "provisional": False} in record["speakers"]

    # Undo: send the moved range back. The new speaker is emptied and retired.
    c.assign_words(ready_meeting, 1, 0, last - 1, first["speaker_id"])
    record = store.get_meeting(ready_meeting)
    assert record["turns"] == before["turns"]
    assert [s["id"] for s in record["speakers"] if "retired" not in s] == ["s1", "s2"]
    # The next new speaker does not reuse the retired id.
    assert c.assign_words(ready_meeting, 0, 0, 0, None)["speaker_id"] == "s4"

    with pytest.raises(MeetingControllerError) as exc:
        c.assign_words(ready_meeting, 0, 5, 1, "s1")
    assert exc.value.code == "unknown_word"
    with pytest.raises(MeetingControllerError) as exc:
        c.assign_words(ready_meeting, 99, 0, 0, "s1")
    assert exc.value.code == "unknown_turn"


def test_edit_turn_corrects_text_and_undo_restores(harness, store, ready_meeting):
    from whisperstream.meetings.controller import MeetingControllerError

    c = harness.controller
    before = store.get_meeting(ready_meeting)
    words = before["turns"][0]["words"]
    text = " ".join(["Hello", "there", *[w["text"] for w in words[1:]]])

    result = c.edit_turn(ready_meeting, 0, text)

    assert result["turn_index"] == 0 and result["split"] is None
    assert result["previous_words"] == words
    after = store.get_meeting(ready_meeting)["turns"][0]
    assert [w["text"] for w in after["words"]] == text.split()
    # Unchanged words keep their times; the turn keeps its bounds.
    assert after["words"][2:] == words[1:]
    assert (after["start"], after["end"]) == (before["turns"][0]["start"], before["turns"][0]["end"])

    c.undo_turn_edit(ready_meeting, 0, result["previous_words"])
    assert store.get_meeting(ready_meeting)["turns"] == before["turns"]

    with pytest.raises(MeetingControllerError) as exc:
        c.edit_turn(ready_meeting, 0, "   ")
    assert exc.value.code == "empty_turn"
    with pytest.raises(MeetingControllerError) as exc:
        c.edit_turn(ready_meeting, 99, "x")
    assert exc.value.code == "unknown_turn"
    with pytest.raises(MeetingControllerError) as exc:
        c.undo_turn_edit(ready_meeting, 0, [{"text": "x"}])
    assert exc.value.code == "invalid_words"


def test_new_speaker_can_be_named_right_after_it_is_created(harness, store, ready_meeting):
    # New speaker in the menu assigns, then renames the id it got back.
    c = harness.controller
    new_id = c.assign_words(ready_meeting, 0, 0, 0, None)["speaker_id"]
    c.rename_speaker(ready_meeting, new_id, "Maya")
    record = store.get_meeting(ready_meeting)
    assert {"id": new_id, "display_name": "Maya", "provisional": False} in record["speakers"]


def test_edit_turn_splits_edited_text_to_a_new_speaker_and_undo_restores(harness, store, ready_meeting):
    from whisperstream.meetings.controller import MeetingControllerError

    c = harness.controller
    before = store.get_meeting(ready_meeting)
    first = before["turns"][0]
    words = [w["text"] for w in first["words"]]
    assert len(words) >= 2
    text = " ".join(["Fixed", *words[1:]])
    cursor = len("Fixed ")

    result = c.edit_turn(ready_meeting, 0, text, {"start": cursor, "end": cursor, "speaker_id": None})

    split = result["split"]
    assert split["speaker_id"] == "s3" and split["previous_speaker_id"] == first["speaker_id"]
    assert (split["turn_index"], split["first_word"], split["count"]) == (1, 0, len(words) - 1)
    record = store.get_meeting(ready_meeting)
    assert [w["text"] for w in record["turns"][0]["words"]] == ["Fixed"]
    assert [w["text"] for w in record["turns"][1]["words"]] == words[1:]
    # Split words keep their exact times.
    assert record["turns"][1]["words"] == first["words"][1:]

    c.undo_turn_edit(ready_meeting, 0, result["previous_words"], split)
    record = store.get_meeting(ready_meeting)
    assert record["turns"] == before["turns"]
    assert [s["id"] for s in record["speakers"] if "retired" not in s] == ["s1", "s2"]

    # A cursor after the last word has nothing to split, and nothing is saved.
    with pytest.raises(MeetingControllerError) as exc:
        c.edit_turn(ready_meeting, 0, "Other text", {"start": 10, "end": 10, "speaker_id": "s2"})
    assert exc.value.code == "nothing_to_split"
    assert store.get_meeting(ready_meeting)["turns"] == before["turns"]


def test_retired_record_does_not_shadow_merge_undo(harness, store, ready_meeting):
    from whisperstream.meetings.controller import MeetingControllerError

    c = harness.controller
    c.reassign_turn(ready_meeting, 1, "s1")  # retire s2
    with pytest.raises(MeetingControllerError) as exc:
        c.undo_merge(ready_meeting, None)
    assert exc.value.code == "no_merge"


def test_merge_keeps_undo_record_while_pruning(harness, store, ready_meeting):
    c = harness.controller
    c.merge_speakers(ready_meeting, "s2", "s1")
    record = store.get_meeting(ready_meeting)
    active = [s for s in record["speakers"] if "merged_into" not in s]
    merged = [s for s in record["speakers"] if "merged_into" in s]
    assert [s["id"] for s in active] == ["s1"]
    assert [s["id"] for s in merged] == ["s2"] and merged[0]["merge"]["turn_indices"] == [1]
    c.undo_merge(ready_meeting, None)
    assert [s["id"] for s in store.get_meeting(ready_meeting)["speakers"]] == ["s1", "s2"]


def test_speaker_suggestions_come_from_other_meetings(harness, store, ready_meeting):
    other = store.create_meeting(title="older", created_at=1)
    store.update_meeting(other, state="ready", speakers=[
        {"id": "s1", "display_name": "Bartholomew", "provisional": False},
        {"id": "s2", "display_name": "Bea", "provisional": False},
    ])
    harness.controller.rename_speaker(ready_meeting, "s1", "Bea")
    assert harness.controller.speaker_suggestions(ready_meeting, "b") == ["Bartholomew"]


# --------------------------------------------------------------------------- #
# REST routes
# --------------------------------------------------------------------------- #


class Gates:
    def __init__(self) -> None:
        self.accepted = True
        self.locked = False
        self.availability = SecurityAvailability.READY
        self.access: list[tuple[str, str | None]] = []
        self.activity = 0


@pytest.fixture()
def api(harness, store, monkeypatch):
    gates = Gates()
    from whisperstream.server.routes import meetings as routes

    monkeypatch.setattr(routes, "log_access", lambda action, rid, enabled: gates.access.append((action, rid)))
    app = FastAPI()

    def unavailable(availability):
        if availability in {SecurityAvailability.READY, SecurityAvailability.EMPTY}:
            return None
        return JSONResponse(status_code=409, content={"error": "history_unavailable",
                                                      "availability": availability.value})

    gates.shortcut_start = register_meeting_routes(
        app,
        controller=lambda: harness.controller,
        current_store=lambda: store,
        request_grant=lambda request: object(),
        acceptance_is_current=lambda grant: gates.accepted,
        blocked_response=lambda path: JSONResponse(status_code=403, content={"error": "eula"}),
        locked_response=lambda: JSONResponse(status_code=423, content={"locked": True}) if gates.locked else None,
        history_availability=lambda: gates.availability,
        diagnostics_locked=lambda: True,
        note_activity=lambda: setattr(gates, "activity", gates.activity + 1),
        unavailable_response=unavailable,
    )
    return TestClient(app), gates


def test_api_start_end_get_list(api, harness, store):
    client, gates = api
    assert client.get("/api/meetings/state").json()["phase"] == "idle"
    started = client.post("/api/meetings/start", json={"title": "Planning"})
    assert started.status_code == 200
    meeting_id = started.json()["meeting_id"]
    state = client.get("/api/meetings/state").json()
    assert state["phase"] == "recording" and state["mic"] == "active" and state["elapsed_s"] >= 0
    harness.mic.push(5.0)
    harness.computer.push(5.0, amp=0.0)
    assert client.post("/api/meetings/end").json()["phase"] == "processing"
    harness.wait_idle()

    detail = client.get(f"/api/meetings/{meeting_id}").json()
    assert detail["state"] == "ready" and detail["title"] == "Planning"
    assert [s["id"] for s in detail["speakers"]] == ["s1", "s2"] and len(detail["turns"]) == 2
    assert "audio_path" not in detail

    listed = client.get("/api/meetings").json()
    assert [i["id"] for i in listed["items"]] == [meeting_id] and "turns" not in listed["items"][0]
    assert client.get("/api/meetings", params={"q": "plan"}).json()["items"][0]["id"] == meeting_id
    assert client.get("/api/meetings", params={"q": "nothing"}).json()["items"] == []
    assert ("get", meeting_id) in gates.access and ("list", None) in gates.access
    assert gates.activity > 0


def test_shortcut_start_uses_the_start_route_gates(api, harness):
    _client, gates = api
    start = gates.shortcut_start
    gates.locked = True
    assert start(object()) == "http_423"
    gates.locked = False
    gates.accepted = False
    assert start(object()) == "http_403"
    gates.accepted = True
    gates.availability = SecurityAvailability.NOT_DECRYPTABLE
    assert start(object()) == "http_409"
    gates.availability = SecurityAvailability.READY
    assert harness.controller.state()["phase"] == "idle"
    assert start(object()) is None
    state = harness.controller.state()
    assert state["phase"] == "recording"
    assert ("save", state["meeting_id"]) in gates.access
    assert start(object()) == "already_recording"
    harness.controller.end()
    harness.wait_idle()


def test_meeting_shortcut_toggles_through_the_controller(harness):
    import logging

    from whisperstream.main import WhisperstreamApp

    app = WhisperstreamApp.__new__(WhisperstreamApp)
    app.logger = logging.getLogger("test-meeting-shortcut")
    calls = []

    def gated_start():
        calls.append("start")
        harness.controller.start()
        return None

    app._meeting_shortcut_start = gated_start
    app._toggle_meeting_from_shortcut(harness.controller)
    assert calls == ["start"] and harness.controller.state()["phase"] == "recording"
    harness.mic.push(2.0)
    app._toggle_meeting_from_shortcut(harness.controller)
    assert calls == ["start"] and harness.controller.state()["phase"] != "recording"
    harness.wait_idle()

    # Without the server's gate the shortcut never starts a meeting.
    app._meeting_shortcut_start = None
    app._toggle_meeting_from_shortcut(harness.controller)
    assert harness.controller.state()["phase"] == "idle"


def test_api_edit_routes(api, ready_meeting):
    client, _ = api
    base = f"/api/meetings/{ready_meeting}"
    sections = [{"id": "summary", "title": "Summary", "content": "Short.", "edited": True}]
    assert client.patch(base, json={"title": "Renamed", "notes": "my notes", "sections": sections}).status_code == 200
    detail = client.get(base).json()
    assert detail["title"] == "Renamed" and detail["notes"] == "my notes" and detail["sections"] == sections
    assert client.patch(base, json={"sections": [{"id": "x"}]}).status_code == 400

    assert detail["notes_warning_dismissed"] is False
    assert client.patch(base, json={"notes_warning_dismissed": True}).status_code == 200
    assert client.get(base).json()["notes_warning_dismissed"] is True
    assert client.patch(base, json={"notes_warning_dismissed": False}).status_code == 200
    assert client.get(base).json()["notes_warning_dismissed"] is False

    assert client.post(f"{base}/speakers/rename", json={"speaker_id": "s1", "name": "Ana"}).status_code == 200
    assert client.post(f"{base}/speakers/rename", json={"speaker_id": "zz", "name": "A"}).status_code == 404
    assert client.post(f"{base}/speakers/merge", json={"source_id": "s2", "target_id": "s1"}).status_code == 200
    detail = client.get(base).json()
    assert [s["id"] for s in detail["speakers"]] == ["s1"]
    assert detail["merges"] == [{"source_id": "s2", "target_id": "s1"}]
    assert client.post(f"{base}/speakers/undo-merge", json={"source_id": "s2"}).status_code == 200
    assert client.post(f"{base}/speakers/undo-merge").status_code == 404
    assert client.post(f"{base}/speakers/reassign", json={"turn_index": 0, "speaker_id": "s2"}).status_code == 200
    assert client.post(f"{base}/speakers/reassign", json={"turn_index": 9, "speaker_id": "s2"}).status_code == 404
    assert client.get(f"{base}/speaker-suggestions", params={"q": "a"}).json() == {"names": []}

    exported = client.get(f"{base}/export.md")
    assert exported.status_code == 200 and exported.headers["content-type"].startswith("text/markdown")
    body = exported.text
    assert body.startswith("# Renamed") and "## Transcript" in body and "**Speaker 2** [0:00]" in body
    assert "—" not in body

    # Assign words (after the export, which checks the original speakers).
    assigned = client.post(
        f"{base}/speakers/assign-words", json={"turn_index": 0, "first_word": 0, "last_word": 0}
    )
    assert assigned.status_code == 200 and assigned.json()["speaker_id"].startswith("s")
    assert client.post(
        f"{base}/speakers/assign-words",
        json={"turn_index": 0, "first_word": 3, "last_word": 1, "speaker_id": "s1"},
    ).status_code == 404
    edited = client.post(
        f"{base}/turns/edit", json={"turn_index": 0, "text": "Hi there", "split": {"start": 3, "end": 3}}
    )
    assert edited.status_code == 200
    body = edited.json()
    assert body["previous_words"] and body["split"]["count"] == 1
    undone = client.post(
        f"{base}/turns/undo-edit",
        json={"turn_index": 0, "previous_words": body["previous_words"], "split": body["split"]},
    )
    assert undone.status_code == 200
    assert client.post(f"{base}/turns/edit", json={"turn_index": 9, "text": "x"}).status_code == 404
    assert client.post(f"{base}/turns/edit", json={"turn_index": 0, "text": " "}).status_code == 400

    # Without a notes service (no server composition) drafting is unavailable.
    assert client.post(f"{base}/draft-notes").status_code == 503
    assert client.delete(base).json() == {"deleted": True}
    assert client.get(base).status_code == 404


def test_api_audio_streams_wav_with_ranges(api, ready_meeting):
    client, gates = api
    full = client.get(f"/api/meetings/{ready_meeting}/audio")
    assert full.status_code == 200 and full.headers["content-type"] == "audio/wav"
    assert full.content[:4] == b"RIFF" and len(full.content) == 44 + 5 * SR * 2
    part = client.get(f"/api/meetings/{ready_meeting}/audio", headers={"Range": "bytes=100-199"})
    assert part.status_code == 206 and part.content == full.content[100:200]
    assert part.headers["content-range"] == f"bytes 100-199/{len(full.content)}"
    download = client.get(f"/api/meetings/{ready_meeting}/audio", params={"download": 1})
    assert "attachment" in download.headers["content-disposition"]
    assert ("get_audio", ready_meeting) in gates.access
    with wave.open(__import__("io").BytesIO(full.content)) as reader:
        assert (reader.getnchannels(), reader.getframerate()) == (1, SR)


def test_api_lock_acceptance_and_availability_gates(api, ready_meeting):
    client, gates = api
    content_routes = [
        ("get", "/api/meetings"), ("get", f"/api/meetings/{ready_meeting}"),
        ("get", f"/api/meetings/{ready_meeting}/audio"), ("get", f"/api/meetings/{ready_meeting}/export.md"),
        ("post", "/api/meetings/start"), ("delete", f"/api/meetings/{ready_meeting}"),
    ]
    gates.locked = True
    for method, path in content_routes:
        assert getattr(client, method)(path).status_code == 423, path
    # State and end stay reachable while locked; end refuses only with a type.
    assert client.get("/api/meetings/state").status_code == 200
    assert client.post("/api/meetings/end").json() == {"error": "not_recording"}
    gates.locked = False

    gates.accepted = False
    for method, path in content_routes + [("get", "/api/meetings/state"), ("post", "/api/meetings/end")]:
        assert getattr(client, method)(path).status_code == 403, path
    gates.accepted = True

    gates.availability = SecurityAvailability.KEY_ERROR
    assert client.get(f"/api/meetings/{ready_meeting}").status_code == 409
    assert client.get("/api/meetings").json()["availability"] == "key-error"
    gates.availability = SecurityAvailability.READY
    assert client.get(f"/api/meetings/{'0' * 32}").status_code == 404
    assert client.get("/api/meetings/not-an-id").status_code == 404


def test_api_unsupported_platform_reports_and_refuses(store, monkeypatch):
    h = Harness(store, available=False)
    app = FastAPI()
    register_meeting_routes(
        app, controller=lambda: h.controller, current_store=lambda: store,
        request_grant=lambda r: None, acceptance_is_current=lambda g: True,
        blocked_response=lambda p: None, locked_response=lambda: None,
        history_availability=lambda: SecurityAvailability.READY,
        diagnostics_locked=lambda: False, note_activity=lambda: None,
        unavailable_response=lambda a: None,
    )
    client = TestClient(app)
    state = client.get("/api/meetings/state").json()
    assert state["available"] is False and state["unavailable_reason"] == "unsupported_platform"
    response = client.post("/api/meetings/start", json={})
    assert response.status_code == 409 and response.json() == {"error": "unsupported_platform"}


def test_busy_meeting_refuses_turn_edits_and_delete(harness, api):
    client, _ = api
    meeting_id = harness.record()
    assert client.post(f"/api/meetings/{meeting_id}/speakers/merge",
                       json={"source_id": "mic", "target_id": "computer"}).json() == {"error": "meeting_busy"}
    assert client.delete(f"/api/meetings/{meeting_id}").json() == {"error": "meeting_busy"}
    assert client.delete(f"/api/meetings/{meeting_id}/audio").json() == {"error": "meeting_busy"}
    harness.controller.end()
    harness.wait_idle()


def test_microphone_failure_is_a_typed_503(store):
    h = Harness(store, mic_fail=MicrophoneUnavailableError("x"))
    app = FastAPI()
    register_meeting_routes(
        app, controller=lambda: h.controller, current_store=lambda: store,
        request_grant=lambda r: None, acceptance_is_current=lambda g: True,
        blocked_response=lambda p: None, locked_response=lambda: None,
        history_availability=lambda: SecurityAvailability.READY,
        diagnostics_locked=lambda: False, note_activity=lambda: None,
        unavailable_response=lambda a: None,
    )
    response = TestClient(app).post("/api/meetings/start")
    assert response.status_code == 503 and response.json() == {"error": "microphone_unavailable"}


class FakeLiveStream:
    """A streaming session: speaker 3 then 7, like FakeDiarizer, from fed audio."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.samples = 0
        self.closed = False

    def feed(self, samples) -> None:
        if self.fail:
            raise DiarizationFailed("stream broke")
        self.samples += int(np.asarray(samples).size)

    def poll(self):
        return []

    def finish(self):
        end = self.samples / SR
        return [SpeakerTurn(0.0, min(1.8, end), 3), SpeakerTurn(min(1.8, end), end, 7)]

    def close(self) -> None:
        self.closed = True


def _streaming_spec(after_pass: FakeDiarizer, streams: list, *, fail: bool = False):
    def ensure(progress_callback=None, cancel_event=None):
        return OPTIONS

    def open_stream(options):
        stream = FakeLiveStream(fail=fail)
        streams.append(stream)
        return stream

    return DiarizerEngine(id="nemotron3", available=lambda: True,
                          ensure=ensure, make=lambda: after_pass, stream=open_stream)


def test_streamed_speakers_skip_the_after_meeting_pass(store):
    after_pass = FakeDiarizer()
    streams: list[FakeLiveStream] = []
    h = Harness(store)
    h.controller._diarizer_engines = lambda: [_streaming_spec(after_pass, streams)]
    try:
        meeting_id = h.record()
        h.controller.end()
        h.wait_idle()
        record = store.get_meeting(meeting_id)
        assert record["state"] == "ready" and record["failure_reason"] is None
        # Both channels streamed the whole meeting; no WAV pass ran.
        assert {s.samples for s in streams} == {5 * SR} and len(streams) == 2
        assert after_pass.paths == [] and h.diarizer.paths == []
        assert len({t["speaker_id"] for t in record["turns"]}) == 2
        assert all(s.closed for s in streams)
    finally:
        h.controller.shutdown()


def test_a_failed_stream_falls_back_to_the_after_meeting_pass(store):
    after_pass = FakeDiarizer()
    streams: list[FakeLiveStream] = []
    h = Harness(store)
    h.controller._diarizer_engines = lambda: [_streaming_spec(after_pass, streams, fail=True)]
    try:
        meeting_id = h.record()
        h.controller.end()
        h.wait_idle()
        assert store.get_meeting(meeting_id)["state"] == "ready"
        assert after_pass.paths  # the same engine, after the meeting
    finally:
        h.controller.shutdown()


class PollingLiveStream(FakeLiveStream):
    """Reports speaker 3's first turn while the meeting records, the rest at Stop."""

    def __init__(self, fail_after_poll: bool = False) -> None:
        super().__init__()
        self.reported = False
        self.fail_after_poll = fail_after_poll

    def feed(self, samples) -> None:
        if self.fail_after_poll and self.reported:
            raise DiarizationFailed("stream broke")
        super().feed(samples)

    def poll(self):
        if not self.reported and self.samples >= 2 * SR:
            self.reported = True
            return [SpeakerTurn(0.0, 1.8, 3)]
        return []

    def finish(self):
        end = self.samples / SR
        return ([] if self.reported else [SpeakerTurn(0.0, 1.8, 3)]) + [SpeakerTurn(1.8, end, 7)]


def _polling_spec(after_pass: FakeDiarizer, streams: list, **kwargs):
    def open_stream(options):
        stream = PollingLiveStream(**kwargs)
        streams.append(stream)
        return stream

    return DiarizerEngine(id="nemotron3", available=lambda: True,
                          ensure=lambda progress_callback=None, cancel_event=None: OPTIONS,
                          make=lambda: after_pass, stream=open_stream)


def _wait_for(predicate, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition not met")


def _speaker_events(h: Harness) -> list[dict]:
    return [e for e in h.events if e["type"] == "meeting.speakers"]


def test_streamed_speakers_reach_the_live_view_and_their_names_carry_over(store):
    after_pass = FakeDiarizer()
    streams: list[PollingLiveStream] = []
    h = Harness(store)
    h.controller._diarizer_engines = lambda: [_polling_spec(after_pass, streams)]
    try:
        meeting_id = h.controller.start(title="Sync")["meeting_id"]
        h.mic.push(25.0)  # one committed 20 s window while recording
        h.computer.push(25.0, amp=0.0)
        _wait_for(lambda: any(
            span["channel"] == "mic" for e in _speaker_events(h) for span in e["spans"]
        ))
        event = _speaker_events(h)[-1]
        assert event["meeting_id"] == meeting_id and event["streaming"] is True
        snapshot = h.controller.live_speakers(meeting_id)
        assert snapshot is not None and snapshot["version"] >= event["version"]
        assert h.controller.live_speakers("someone-else") is None
        streamed = next(s for s in snapshot["spans"] if s["channel"] == "mic")
        assert (streamed["start"], streamed["end"]) == (0.0, 1.8)

        # A streamed speaker exists only in the live view, and can be named there.
        h.controller.rename_speaker(meeting_id, streamed["speaker_id"], "Dana")
        h.controller.end()
        h.wait_idle()
        record = store.get_meeting(meeting_id)
        assert record["state"] == "ready" and after_pass.paths == []
        dana = [s["id"] for s in record["speakers"] if s["display_name"] == "Dana"]
        assert len(dana) == 1
        # Dana moved onto the final speaker of "alpha bravo" (speaker 3's turn).
        assert [[w["text"] for w in t["words"]] for t in record["turns"] if t["speaker_id"] == dana[0]][0][:2] == [
            "alpha", "bravo",
        ]
        assert h.controller.live_speakers(meeting_id) is None
        # Speaker events carry timings and ids only, never text or names.
        assert "alpha" not in repr(_speaker_events(h)) and "Dana" not in repr(_speaker_events(h))
    finally:
        h.controller.shutdown()


def test_streamed_live_labels_leave_the_final_result_unchanged(store):
    results = []
    for streaming in (True, False):
        streams: list = []
        h = Harness(store, diarizer=FakeDiarizer([SpeakerTurn(0.0, 1.8, 3), SpeakerTurn(1.8, 25.0, 7)]))
        if streaming:
            h.controller._diarizer_engines = lambda: [_polling_spec(h.diarizer, streams)]
        try:
            meeting_id = h.controller.start(title="Sync")["meeting_id"]
            h.mic.push(25.0)
            h.computer.push(25.0, amp=0.0)
            h.controller.end()
            h.wait_idle()
            record = store.get_meeting(meeting_id)
            results.append((record["speakers"], record["turns"]))
            assert bool(h.diarizer.paths) is not streaming  # streamed: no after-meeting pass
        finally:
            h.controller.shutdown()
    assert results[0] == results[1]


def test_a_stream_that_breaks_mid_meeting_tells_the_live_view_and_falls_back(store):
    after_pass = FakeDiarizer()
    streams: list[PollingLiveStream] = []
    h = Harness(store)
    h.controller._diarizer_engines = lambda: [_polling_spec(after_pass, streams, fail_after_poll=True)]
    try:
        meeting_id = h.controller.start(title="Sync")["meeting_id"]
        h.mic.push(25.0)
        h.computer.push(25.0, amp=0.0)
        h.mic.push(20.0, at=25 * SR)  # the next window's feed breaks the stream
        h.computer.push(20.0, amp=0.0, at=25 * SR)
        _wait_for(lambda: any(e["streaming"] is False for e in _speaker_events(h)))
        snapshot = h.controller.live_speakers(meeting_id)
        # Turns already reported stay; nothing more arrives.
        assert snapshot["streaming"] is False and snapshot["spans"]
        h.controller.end()
        h.wait_idle()
        assert store.get_meeting(meeting_id)["state"] == "ready"
        assert after_pass.paths  # the after-meeting pass ran
    finally:
        h.controller.shutdown()


def test_api_get_includes_live_speakers_only_while_recording(api, harness):
    client, _gates = api
    meeting_id = client.post("/api/meetings/start", json={"title": "Planning"}).json()["meeting_id"]
    live = client.get(f"/api/meetings/{meeting_id}").json()["live_speakers"]
    # The default test engine has no stream: the live view keeps channel labels.
    assert live == {"streaming": False, "version": 0, "spans": [], "speaker_model": "ready"}
    harness.mic.push(5.0)
    harness.computer.push(5.0, amp=0.0)
    client.post("/api/meetings/end")
    harness.wait_idle()
    assert "live_speakers" not in client.get(f"/api/meetings/{meeting_id}").json()


def test_api_switches_the_meeting_microphone(api, harness, store):
    client, _gates = api
    chosen: list[str | None] = []
    replacement = FakeSource()

    def make(device):
        chosen.append(device)
        return replacement

    harness.controller._mic_source_fn = make
    assert client.post("/api/meetings/microphone", json={"device": "USB Mic"}).json() == {"error": "not_recording"}
    client.post("/api/meetings/start", json={"title": "Planning"})
    state = client.post("/api/meetings/microphone", json={"device": "USB Mic"}).json()
    assert state["phase"] == "recording" and state["mic"] == "active"
    assert chosen == ["USB Mic"] and harness.mic.stopped and replacement.on_audio is not None
    # The system default is an empty device.
    client.post("/api/meetings/microphone", json={"device": ""})
    assert chosen[-1] is None
    client.post("/api/meetings/end")
    harness.wait_idle()


def test_api_failed_microphone_switch_keeps_recording(api, harness):
    client, _gates = api
    harness.controller._mic_source_fn = lambda device: FakeSource(fail=OSError("busy"))
    client.post("/api/meetings/start", json={})
    response = client.post("/api/meetings/microphone", json={"device": "USB Mic"})
    assert response.status_code == 503 and response.json() == {"error": "microphone_switch_failed"}
    assert not harness.mic.stopped
    assert client.get("/api/meetings/state").json()["phase"] == "recording"
    client.post("/api/meetings/end")
    harness.wait_idle()


def test_api_microphone_switch_needs_acceptance_and_a_recorded_mic(api, harness):
    client, gates = api
    gates.accepted = False
    assert client.post("/api/meetings/microphone", json={"device": ""}).status_code == 403
    gates.accepted = True
    harness.config.meeting_capture_mic = False
    client.post("/api/meetings/start", json={})
    assert client.post("/api/meetings/microphone", json={"device": ""}).json() == {"error": "microphone_not_recorded"}
    client.post("/api/meetings/end")
    harness.wait_idle()


def test_api_start_can_decline_the_automatic_cloud_draft(harness, store, monkeypatch):
    from whisperstream.server.routes import meetings as routes

    monkeypatch.setattr(routes, "log_access", lambda *a, **k: None)
    declined: list[str] = []
    notes = SimpleNamespace(decline_auto_cloud=declined.append, notes_status=lambda record: "none")
    app = FastAPI()
    register_meeting_routes(
        app, controller=lambda: harness.controller, current_store=lambda: store,
        request_grant=lambda request: object(), acceptance_is_current=lambda grant: True,
        blocked_response=lambda path: JSONResponse(status_code=403, content={"error": "eula"}),
        locked_response=lambda: None, history_availability=lambda: SecurityAvailability.READY,
        diagnostics_locked=lambda: True, note_activity=lambda: None, unavailable_response=lambda a: None,
        notes=lambda: notes,
    )
    client = TestClient(app)
    # Declining the meeting-notes notice still starts the meeting.
    started = client.post("/api/meetings/start", json={"auto_cloud_notes": False})
    assert started.status_code == 200 and started.json()["phase"] == "recording"
    assert declined == [started.json()["meeting_id"]]
    client.post("/api/meetings/end")
    harness.wait_idle()
    # Accepting, or saying nothing, marks nothing.
    for body in ({"auto_cloud_notes": True}, {}):
        client.post("/api/meetings/start", json=body)
        client.post("/api/meetings/end")
        harness.wait_idle()
    assert len(declined) == 1


def _stored_audio(store, *, state="ready"):
    mid = store.create_meeting()
    store.update_meeting(mid, state=state)
    d = store.meeting_dir(mid)
    d.mkdir(parents=True, exist_ok=True)
    (d / "seg-000000.bin").write_bytes(b"abcd")
    store.update_meeting(mid, audio_path=f"meetings/{mid}")
    return mid


def test_api_audio_storage_usage_and_delete_all(api, store):
    client, gates = api
    a = _stored_audio(store)
    b = _stored_audio(store)
    assert client.get("/api/meetings/audio-storage").json() == {"bytes": 8, "meetings": 2}
    response = client.delete("/api/meetings/audio-storage")
    assert response.status_code == 200 and response.json() == {"deleted": 2}
    for mid in (a, b):
        record = store.get_meeting(mid)
        assert record is not None and record["has_audio"] is False
    assert client.get("/api/meetings/audio-storage").json() == {"bytes": 0, "meetings": 0}


def test_api_delete_one_meeting_audio_keeps_transcript(api, store):
    client, gates = api
    mid = _stored_audio(store)
    response = client.delete(f"/api/meetings/{mid}/audio")
    assert response.status_code == 200 and response.json() == {"deleted": True}
    record = store.get_meeting(mid)
    assert record is not None and record["has_audio"] is False
    assert not store.meeting_dir(mid).exists()
    missing = client.delete(f"/api/meetings/{'b' * 32}/audio")
    assert missing.status_code == 404


def test_api_audio_routes_respect_gates(api, store):
    client, gates = api
    mid = _stored_audio(store)
    gates.locked = True
    assert client.delete(f"/api/meetings/{mid}/audio").status_code == 423
    assert client.delete("/api/meetings/audio-storage").status_code == 423
    assert client.get("/api/meetings/audio-storage").status_code == 423
    gates.locked = False
    gates.accepted = False
    assert client.delete(f"/api/meetings/{mid}/audio").status_code == 403
    assert store.get_meeting(mid)["has_audio"] is True


def test_detection_routes_report_and_act(store):
    from fastapi.responses import JSONResponse

    calls: list[str] = []

    class Detector:
        def state(self):
            return {"state": "detected", "app": "Zoom", "icon": None}

        def dismiss(self):
            calls.append("dismiss")
            return {"state": "idle", "app": None, "icon": None}

        def keep(self):
            calls.append("keep")
            return {"state": "idle", "app": None, "icon": None}

    accepted = {"value": True}
    app = FastAPI()
    register_meeting_routes(
        app, controller=lambda: None, current_store=lambda: store,
        request_grant=lambda r: None, acceptance_is_current=lambda g: accepted["value"],
        blocked_response=lambda p: JSONResponse(status_code=403, content={"error": "blocked"}),
        locked_response=lambda: None,
        history_availability=lambda: SecurityAvailability.READY,
        diagnostics_locked=lambda: False, note_activity=lambda: None,
        unavailable_response=lambda a: None, detector=lambda: Detector(),
    )
    client = TestClient(app)
    assert client.get("/api/meetings/detection").json()["state"] == "detected"
    assert client.post("/api/meetings/detection/dismiss").json()["state"] == "idle"
    assert client.post("/api/meetings/detection/keep").json()["state"] == "idle"
    assert calls == ["dismiss", "keep"]
    accepted["value"] = False
    assert client.get("/api/meetings/detection").status_code == 403


def _model_spec(present: dict, *, ensure_error: Exception | None = None,
                release: threading.Event | None = None, calls: list | None = None):
    """A streaming engine whose model starts missing and downloads on ensure."""
    def ensure(progress_callback=None, cancel_event=None):
        if calls is not None:
            calls.append(cancel_event)
        if release is not None:
            release.wait(10)
        if ensure_error is not None:
            raise ensure_error
        present["value"] = True
        return OPTIONS

    return DiarizerEngine(id="nemotron3", available=lambda: True, ensure=ensure,
                          make=lambda: FakeDiarizer(), stream=lambda options: PollingLiveStream(),
                          models_present=lambda: present["value"])


def test_the_speaker_model_downloads_only_after_meeting_setup(store):
    present = {"value": False}
    calls: list = []
    h = Harness(store, diarizer_engines=lambda: [_model_spec(present, calls=calls)])
    try:
        h.config.meeting_setup_done = False
        assert h.controller.prefetch_speaker_model() is False
        assert calls == []
        h.config.meeting_setup_done = True
        assert h.controller.prefetch_speaker_model() is True
        _wait_for(lambda: present["value"])
        assert len(calls) == 1
        assert h.controller.prefetch_speaker_model() is False  # present now
    finally:
        h.controller.shutdown()
    assert h.controller.prefetch_speaker_model() is False  # closed


def test_the_live_view_says_the_speaker_model_is_downloading(store):
    present = {"value": False}
    release = threading.Event()
    h = Harness(store, diarizer_engines=lambda: [_model_spec(present, release=release)])
    try:
        meeting_id = h.controller.start(title="Sync")["meeting_id"]
        _wait_for(lambda: h.controller.live_speakers(meeting_id)["speaker_model"] == "downloading")
        release.set()
        _wait_for(lambda: h.controller.live_speakers(meeting_id)["speaker_model"] == "ready")
        states = [e["speaker_model"] for e in _speaker_events(h)]
        assert "downloading" in states and states[-1] == "ready"
    finally:
        release.set()
        h.controller.shutdown()


def test_the_live_view_says_the_speaker_model_could_not_download(store):
    present = {"value": False}
    h = Harness(store, diarizer_engines=lambda: [_model_spec(present, ensure_error=OSError("offline"))])
    try:
        meeting_id = h.controller.start(title="Sync")["meeting_id"]
        _wait_for(lambda: h.controller.live_speakers(meeting_id)["speaker_model"] == "unavailable")
        snapshot = h.controller.live_speakers(meeting_id)
        assert snapshot["streaming"] is False and snapshot["spans"] == []
    finally:
        h.controller.shutdown()
