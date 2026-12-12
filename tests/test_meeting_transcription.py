"""Tests for the meeting transcription worker and live transcript.

A fake engine stands in for dictation's STT manager. ``SharedMeetingEngine``
tests cover the dictation-first wait, manager lookup across swaps and that a
meeting never shuts the shared manager down.
"""
from __future__ import annotations

import logging
import threading
import time

import numpy as np
import pytest

from whisperstream.meetings.model import MeetingPayload, TimedWord
from whisperstream.meetings.transcription import (
    MEETING_TRANSCRIPT_EVENT,
    MeetingTranscriber,
    MeetingWindowConsumer,
    SharedMeetingEngine,
    longest_repeat_run,
)
from whisperstream.stt_contracts import DetailedTranscriptionResult

SR = 16_000


def _audio(seconds: float) -> np.ndarray:
    # Silence: decoded words come from the fake engine, and a silent stretch
    # without words never triggers a recovery decode.
    return np.zeros(int(seconds * SR), dtype=np.float32)


def _speech(seconds: float, *spans: tuple[float, float]) -> np.ndarray:
    """Silence with speech-level noise over each (start, end) span."""
    audio = _audio(seconds)
    rng = np.random.default_rng(7)
    for start, end in spans:
        a, b = int(start * SR), int(end * SR)
        audio[a:b] = rng.uniform(-0.2, 0.2, b - a).astype(np.float32)
    return audio


def _result(*words: tuple[str, float, float]) -> DetailedTranscriptionResult:
    """Build an aligned result from (word, window-relative start, duration)."""
    tokens = tuple("▁" + w for w, _, _ in words)
    return DetailedTranscriptionResult(
        text=" ".join(w for w, _, _ in words),
        tokens=tokens,
        timestamps=tuple(s for _, s, _ in words),
        durations=tuple(d for _, _, d in words),
    )


class FakeEngine:
    def __init__(self, results=None, errors=None) -> None:
        self.results = list(results or [])
        self.errors = list(errors or [])
        self.calls: list[tuple[int, int]] = []
        self.shutdown_calls = 0

    def transcribe_chunk_detailed(self, audio, *, sample_rate=16_000):
        self.calls.append((audio.size, sample_rate))
        if self.errors:
            err = self.errors.pop(0)
            if err is not None:
                raise err
        return self.results.pop(0) if self.results else DetailedTranscriptionResult(text="")

    def shutdown(self) -> None:
        self.shutdown_calls += 1


class FakeStore:
    def __init__(self, fail: bool = False) -> None:
        self.batches: list[tuple[str, list]] = []
        self.fail = fail

    def append_meeting_turns(self, meeting_id, turns):
        if self.fail:
            raise RuntimeError("store locked")
        self.batches.append((meeting_id, turns))
        return len(self.batches) - 1


def _transcriber(engine, store=None, events=None, **kw):
    events = [] if events is None else events
    return MeetingTranscriber(
        engine=engine,
        store=store if store is not None else FakeStore(),
        meeting_id="a" * 32,
        broadcast=events.append,
        logger=logging.getLogger("test.meeting"),
        **kw,
    )


def _stored_words(store: FakeStore) -> list[tuple[str, float]]:
    return [
        (w["text"], round(w["start"], 3))
        for _, turns in store.batches
        for t in turns
        for w in t["words"]
    ]


# --------------------------------------------------------------------------- #
# Live words, storage and events
# --------------------------------------------------------------------------- #


def test_transcriber_satisfies_window_consumer_protocol():
    assert isinstance(_transcriber(FakeEngine()), MeetingWindowConsumer)


def test_words_carry_absolute_timestamps_and_channel_speaker():
    engine = FakeEngine([_result(("hello", 0.5, 0.4), ("there", 1.0, 0.5))])
    store, events = FakeStore(), []
    t = _transcriber(engine, store, events)
    turns = t.transcribe_window(_audio(20), channel="mic", start=40.0)

    assert engine.calls == [(20 * SR, SR)]
    assert [(w.text, w.start, w.end) for w in t.words()] == [
        ("hello", 40.5, 40.9),
        ("there", 41.0, 41.5),
    ]
    assert [turn.speaker_id for turn in turns] == ["mic"]
    assert store.batches[0][0] == "a" * 32
    stored = store.batches[0][1]
    assert stored[0]["speaker_id"] == "mic"
    assert stored[0]["words"][0] == {"text": "hello", "start": 40.5, "end": 40.9, "channel": "mic"}
    # Stored dicts round-trip through the meeting payload model.
    assert MeetingPayload.from_dict({"turns": stored}).turns == turns

    assert events == [
        {"type": MEETING_TRANSCRIPT_EVENT, "meeting_id": "a" * 32, "turns": stored}
    ]


def test_overlap_tail_is_held_until_next_window_and_seam_deduplicated():
    # Window A covers 0-20 s, B covers 19-39 s. Both hear "seam" around
    # absolute 19.6, which is 9.6 s from A's centre and 9.4 s from B's, so
    # B's copy is kept. Words in each window's final overlap second wait for
    # the next window (or flush) before they are committed.
    a = _result(("alpha", 1.0, 0.5), ("seam", 19.5, 0.3))
    b = _result(("seam", 0.4, 0.4), ("beta", 5.0, 0.5), ("tail", 19.2, 0.4))
    store, events = FakeStore(), []
    t = _transcriber(FakeEngine([a, b]), store, events)

    t.transcribe_window(_audio(20), channel="mic", start=0.0)
    assert _stored_words(store) == [("alpha", 1.0)]

    t.transcribe_window(_audio(20), channel="mic", start=19.0)
    assert _stored_words(store) == [("alpha", 1.0), ("seam", 19.4), ("beta", 24.0)]

    t.flush()
    assert _stored_words(store) == [
        ("alpha", 1.0), ("seam", 19.4), ("beta", 24.0), ("tail", 38.2)
    ]
    assert [w.text for w in t.words()] == ["alpha", "seam", "beta", "tail"]
    assert len(events) == 3
    # A second flush has nothing left to commit.
    t.flush()
    assert len(events) == 3


def test_seam_word_timed_differently_by_each_window_is_kept_once():
    # Real Parakeet output: the two windows place the same word 0.24 s apart,
    # straddling the nearest-centre cut, so time alone keeps both copies.
    a = _result(("a", 19.04, 0.16), ("serious", 19.2, 0.4))
    b = _result(("Serious", 0.48, 0.32), ("problem.", 0.96, 0.64))
    store = FakeStore()
    t = _transcriber(FakeEngine([a, b]), store)
    t.transcribe_window(_audio(20), channel="mic", start=0.0)
    t.transcribe_window(_audio(20), channel="mic", start=19.0)
    t.flush()
    assert [w.text for w in t.words()] == ["a", "serious", "problem."]


def test_speech_the_decoder_skipped_is_recovered_by_decoding_the_gap_alone():
    # Real Parakeet output on a 20 s window can skip a whole sentence. The
    # window has speech at 0-2 s, 5-9 s and 14-16 s but the decode has no
    # words for 5-9 s; that stretch is decoded again on its own.
    audio = _speech(20, (0.5, 2.0), (5.0, 9.0), (14.0, 16.0))
    full = _result(("before", 0.5, 1.4), ("after", 14.0, 1.8))
    gap = _result(("then", 0.6, 0.5), ("ship", 1.5, 0.6), ("Thursday.", 3.0, 0.8))
    engine = FakeEngine([full, gap])
    t = _transcriber(engine)
    t.transcribe_window(audio, channel="computer", start=19.0)
    t.flush()
    assert [w.text for w in t.words()] == ["before", "then", "ship", "Thursday.", "after"]
    # The gap decode spans the wordless stretch plus padding, not the window.
    assert len(engine.calls) == 2 and engine.calls[1][0] < 14 * SR
    gap_words = [w for w in t.words() if w.text in {"then", "ship", "Thursday."}]
    assert all(19.0 + 1.9 < w.start and w.end < 19.0 + 14.0 for w in gap_words)


def test_silent_gaps_are_not_decoded_again():
    audio = _speech(20, (0.5, 2.0), (14.0, 16.0))
    engine = FakeEngine([_result(("before", 0.5, 1.4), ("after", 14.0, 1.8))])
    t = _transcriber(engine)
    t.transcribe_window(audio, channel="mic", start=0.0)
    assert len(engine.calls) == 1


def test_gap_recovery_failure_keeps_the_window_words():
    audio = _speech(20, (0.5, 2.0), (5.0, 9.0), (14.0, 16.0))
    engine = FakeEngine(
        [_result(("before", 0.5, 1.4), ("after", 14.0, 1.8))], errors=[None, RuntimeError("worker")]
    )
    t = _transcriber(engine)
    t.transcribe_window(audio, channel="mic", start=0.0)
    t.flush()
    assert [w.text for w in t.words()] == ["before", "after"]
    assert t.failed_windows == 0


def test_seam_word_timed_just_apart_by_each_window_is_kept_once():
    # Real Parakeet output on synthetic-3spk.wav: A ends "serious" at 19.44 s
    # and B starts "Serious" at 19.48 s, so the copies touch but do not overlap.
    a = _result(("finds", 18.48, 0.32), ("serious", 19.2, 0.24), ("problems.", 19.52, 0.32))
    b = _result(("Serious", 0.48, 0.32), ("problem.", 0.96, 0.48))
    t = _transcriber(FakeEngine([a, b]))
    t.transcribe_window(_audio(20), channel="mic", start=0.0)
    t.transcribe_window(_audio(20), channel="mic", start=19.0)
    t.flush()
    assert [w.text for w in t.words()] == ["finds", "serious", "problem."]


def test_channels_are_independent():
    engine = FakeEngine([_result(("mine", 1.0, 0.5)), _result(("theirs", 2.0, 0.5))])
    store = FakeStore()
    t = _transcriber(engine, store)
    t.transcribe_window(_audio(20), channel="mic", start=0.0)
    t.transcribe_window(_audio(20), channel="computer", start=0.0)
    speakers = [turn["speaker_id"] for _, turns in store.batches for turn in turns]
    assert speakers == ["mic", "computer"]
    assert [(w.text, w.channel) for w in t.words()] == [("mine", "mic"), ("theirs", "computer")]


def test_empty_decode_appends_and_broadcasts_nothing():
    store, events = FakeStore(), []
    t = _transcriber(FakeEngine([DetailedTranscriptionResult(text="")]), store, events)
    assert t.transcribe_window(_audio(20), channel="mic", start=0.0) == ()
    t.flush()
    assert store.batches == [] and events == []


def test_misaligned_decode_falls_back_to_even_spacing():
    store = FakeStore()
    t = _transcriber(FakeEngine([DetailedTranscriptionResult(text="one two")]), store)
    t.transcribe_window(_audio(4), channel="computer", start=10.0)
    t.flush()
    assert [(w.text, w.start, w.end) for w in t.words()] == [
        ("one", 10.0, 12.0),
        ("two", 12.0, 14.0),
    ]


def _words(*texts: str) -> list[TimedWord]:
    return [TimedWord(text, 0.1 * i, 0.1 * i + 0.05, "mic") for i, text in enumerate(texts)]


def test_longest_repeat_run_counts_consecutive_copies_of_short_patterns():
    assert longest_repeat_run([]) == 0
    assert longest_repeat_run(_words("one")) == 1
    assert longest_repeat_run(_words("no,", "No", "no.", "maybe")) == 3
    assert longest_repeat_run(_words("ok", *["let", "me,"] * 7, "so")) == 7
    # An interior run counts even when other words follow it.
    assert longest_repeat_run(_words("hi", *["Section."] * 50, "and", "then")) == 50
    # Copies that are not consecutive do not add up.
    assert longest_repeat_run(_words("a", "b", "a", "c", "a", "d")) == 1


def test_repeated_window_logs_channel_and_count_only_and_keeps_words(caplog):
    loop = [("Section.", 1.0 + 0.2 * i, 0.15) for i in range(50)]
    normal = [("yes", 0.5, 0.2), ("yes", 0.8, 0.2), ("yes", 1.1, 0.2), ("done", 1.5, 0.3)]
    t = _transcriber(FakeEngine([_result(*normal), _result(*loop)]))
    with caplog.at_level(logging.DEBUG, logger="test.meeting"):
        t.transcribe_window(_audio(20), channel="computer", start=0.0)
        t.transcribe_window(_audio(20), channel="mic", start=0.0)
        t.flush()

    repeat_logs = [r.getMessage() for r in caplog.records if "repeated words" in r.getMessage()]
    assert repeat_logs == ["meeting window repeated words channel=mic repeats=50"]
    assert t.repeat_windows == 1
    assert "Section" not in caplog.text and "yes" not in caplog.text
    mic = [w.text for w in t.words() if w.channel == "mic"]
    assert mic == ["Section."] * 50


def test_rejects_bad_input():
    t = _transcriber(FakeEngine())
    with pytest.raises(ValueError):
        t.transcribe_window(_audio(1), channel="speaker", start=0.0)
    with pytest.raises(ValueError):
        t.transcribe_window(_audio(1), channel="mic", start=-1.0)
    with pytest.raises(ValueError):
        t.transcribe_window(np.zeros((2, 10), dtype=np.float32), channel="mic", start=0.0)
    t.transcribe_window(_audio(1), channel="mic", start=5.0)
    with pytest.raises(ValueError):
        t.transcribe_window(_audio(1), channel="mic", start=4.0)


# --------------------------------------------------------------------------- #
# Failures stay content-free and never stop the meeting
# --------------------------------------------------------------------------- #


def test_decode_error_retries_once_then_skips_window(caplog):
    engine = FakeEngine(
        [_result(("later", 1.0, 0.5))],
        errors=[RuntimeError("boom"), RuntimeError("boom"), None],
    )
    store = FakeStore()
    t = _transcriber(engine, store)
    with caplog.at_level(logging.DEBUG):
        assert t.transcribe_window(_audio(20), channel="mic", start=0.0) == ()
        t.transcribe_window(_audio(20), channel="mic", start=19.0)
    t.flush()
    assert len(engine.calls) == 3
    assert t.failed_windows == 1
    assert _stored_words(store) == [("later", 20.0)]


def test_store_and_broadcast_failures_do_not_raise_or_log_content(caplog):
    events: list = []

    def bad_broadcast(event):
        raise RuntimeError("socket gone")

    t = MeetingTranscriber(
        engine=FakeEngine([_result(("zanzibar", 1.0, 0.5))]),
        store=FakeStore(fail=True),
        meeting_id="b" * 32,
        broadcast=bad_broadcast,
        logger=logging.getLogger("test.meeting"),
    )
    with caplog.at_level(logging.DEBUG):
        turns = t.transcribe_window(_audio(20), channel="mic", start=0.0)
    assert [turn.text for turn in turns] == ["zanzibar"]
    assert t.store_failures == 1
    assert "zanzibar" not in caplog.text
    assert [w.text for w in t.words()] == ["zanzibar"]


def test_close_flushes_and_shuts_engine_down_once():
    engine = FakeEngine([_result(("tail", 19.5, 0.3))])
    store = FakeStore()
    t = _transcriber(engine, store)
    t.transcribe_window(_audio(20), channel="mic", start=0.0)
    assert store.batches == []
    t.close()
    t.close()
    assert _stored_words(store) == [("tail", 19.5)]
    assert engine.shutdown_calls == 1
    with pytest.raises(RuntimeError):
        t.transcribe_window(_audio(1), channel="mic", start=30.0)


def test_real_store_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("WHISPERSTREAM_DATA_DIR", str(tmp_path))
    from whisperstream.transcript_store import TranscriptStore

    store = TranscriptStore()
    try:
        mid = store.create_meeting(title="Live")
        t = MeetingTranscriber(
            engine=FakeEngine([_result(("hi", 1.0, 0.5)), _result(("yo", 2.0, 0.5))]),
            store=store,
            meeting_id=mid,
            broadcast=lambda event: None,
            logger=logging.getLogger("test.meeting"),
        )
        t.transcribe_window(_audio(20), channel="mic", start=0.0)
        t.transcribe_window(_audio(20), channel="computer", start=0.0)
        t.flush()
        turns = store.get_meeting(mid)["turns"]
        assert [(x["speaker_id"], x["words"][0]["text"]) for x in turns] == [
            ("mic", "hi"),
            ("computer", "yo"),
        ]
    finally:
        store.close()


def test_meeting_transcript_is_a_content_event():
    from whisperstream.server.websocket import _is_content_ws_event

    assert _is_content_ws_event({"type": MEETING_TRANSCRIPT_EVENT})


# --------------------------------------------------------------------------- #
# Dictation is never blocked by a meeting decode
# --------------------------------------------------------------------------- #


class _Busy:
    """A settable dictation-busy flag."""

    def __init__(self, busy: bool = False) -> None:
        self.busy = busy
        self.checks = 0

    def __call__(self) -> bool:
        self.checks += 1
        return self.busy


def _shared(manager, busy=None, **kw):
    current = {"engine": manager}
    kw.setdefault("poll_s", 0.01)
    kw.setdefault("unavailable_timeout_s", 1.0)
    engine = SharedMeetingEngine(
        manager=lambda: current["engine"],
        dictation_busy=busy or _Busy(),
        logger=logging.getLogger("test.shared"),
        **kw,
    )
    return engine, current


def test_shared_engine_decodes_on_dictations_manager():
    manager = FakeEngine(results=[_result(("hi", 0.1, 0.2))])
    engine, _ = _shared(manager)
    assert engine.transcribe_chunk_detailed(_audio(1)).text == "hi"
    assert manager.calls == [(SR, SR)]


def test_shared_engine_waits_while_dictation_is_busy():
    manager = FakeEngine()
    busy = _Busy(True)
    engine, _ = _shared(manager, busy)
    done = threading.Event()
    worker = threading.Thread(
        target=lambda: (engine.transcribe_chunk_detailed(_audio(1)), done.set())
    )
    worker.start()
    try:
        time.sleep(0.15)
        assert not done.is_set(), "meeting decoded while dictation was busy"
        assert manager.calls == []
        busy.busy = False
        assert done.wait(2)
        assert len(manager.calls) == 1
    finally:
        busy.busy = False
        worker.join(2)


def test_shared_engine_follows_a_swapped_manager():
    first, second = FakeEngine(), FakeEngine()
    engine, current = _shared(first)
    engine.transcribe_chunk_detailed(_audio(1))
    current["engine"] = second
    engine.transcribe_chunk_detailed(_audio(1))
    assert len(first.calls) == 1 and len(second.calls) == 1


def test_shared_engine_waits_briefly_for_a_missing_manager():
    manager = FakeEngine()
    engine, current = _shared(None)
    threading.Timer(0.1, lambda: current.__setitem__("engine", manager)).start()
    engine.transcribe_chunk_detailed(_audio(1))
    assert len(manager.calls) == 1


def test_shared_engine_raises_when_no_manager_arrives():
    engine, _ = _shared(None, unavailable_timeout_s=0.1)
    with pytest.raises(RuntimeError):
        engine.transcribe_chunk_detailed(_audio(1))


def test_missing_manager_fails_fast_after_one_timeout_until_it_returns():
    engine, current = _shared(None, unavailable_timeout_s=0.2)
    with pytest.raises(RuntimeError):
        engine.transcribe_chunk_detailed(_audio(1))
    started = time.monotonic()
    with pytest.raises(RuntimeError):
        engine.transcribe_chunk_detailed(_audio(1))
    assert time.monotonic() - started < 0.1
    manager = FakeEngine()
    current["engine"] = manager
    engine.transcribe_chunk_detailed(_audio(1))
    current["engine"] = None
    started = time.monotonic()
    with pytest.raises(RuntimeError):
        engine.transcribe_chunk_detailed(_audio(1))
    assert time.monotonic() - started >= 0.15, "a returned manager restores the wait"


def test_shared_engine_shutdown_never_closes_dictations_manager():
    manager = FakeEngine()
    engine, _ = _shared(manager)
    t = _transcriber(engine)
    t.close()
    assert manager.shutdown_calls == 0


def test_shutdown_releases_a_decode_waiting_for_dictation():
    manager = FakeEngine()
    busy = _Busy(True)
    engine, _ = _shared(manager, busy)
    errors: list[BaseException] = []

    def run():
        try:
            engine.transcribe_chunk_detailed(_audio(1))
        except BaseException as exc:  # noqa: BLE001 - recorded for the assert
            errors.append(exc)

    worker = threading.Thread(target=run)
    worker.start()
    time.sleep(0.05)
    engine.shutdown()
    worker.join(2)
    assert not worker.is_alive()
    assert errors and isinstance(errors[0], RuntimeError)
    assert manager.calls == []


def test_a_window_lost_to_a_swap_is_retried_on_the_new_manager():
    old = FakeEngine(errors=[RuntimeError("STT engine has been shut down")])
    new = FakeEngine(results=[_result(("after", 0.1, 0.2))])
    engine, current = _shared(old)

    def swap_then_fail(audio, *, sample_rate=16_000):
        current["engine"] = new
        return FakeEngine.transcribe_chunk_detailed(old, audio, sample_rate=sample_rate)

    old.transcribe_chunk_detailed = swap_then_fail  # type: ignore[method-assign]
    t = _transcriber(engine)
    t.transcribe_window(_audio(2), channel="mic", start=0.0)
    t.close()
    assert [w.text for w in t.words()] == ["after"]
    assert t.failed_windows == 0


def test_app_wires_meetings_to_dictations_manager(monkeypatch):
    from types import SimpleNamespace

    from whisperstream.main import WhisperstreamApp

    manager = FakeEngine(results=[_result(("shared", 0.1, 0.2))])
    app = SimpleNamespace(
        stt_engine=manager,
        _stt_startup_load_done=threading.Event(),
        logger=logging.getLogger("test.app"),
        stt_activation_busy=lambda: False,
    )
    app._meeting_stt_manager = lambda: WhisperstreamApp._meeting_stt_manager(app)
    assert WhisperstreamApp._meeting_stt_manager(app) is manager

    captured: dict = {}

    class Controller:
        def __init__(self, **kw):
            captured.update(kw)

    import whisperstream.meetings.controller as controller_mod

    monkeypatch.setattr(controller_mod, "MeetingController", Controller)
    app.transcript_store = None
    app.config = object()
    app._broadcast = lambda event: None
    WhisperstreamApp._make_meeting_controller(app)
    engine = captured["engine_factory"]()
    assert isinstance(engine, SharedMeetingEngine)
    assert engine.transcribe_chunk_detailed(_audio(1)).text == "shared"
    engine.shutdown()
    assert manager.shutdown_calls == 0
