"""Always-on session wiring in the app: segments, gating and teardown."""

from __future__ import annotations

import dataclasses
import threading
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from whisperstream.always_on_segmenter import Cut
from whisperstream.text_injector import DeliveryOutcome

from tests.test_recording_pipeline import _make_app  # noqa: F401

pytestmark = pytest.mark.usefixtures("accepted_eula")


class FakeDetector:
    def __init__(self, *args, **kwargs):
        self.closed = threading.Event()

    def stream_reset(self):
        pass

    def stream_probabilities(self, audio):
        return [0.0] * (audio.size // 512)

    def close(self):
        self.closed.set()


@pytest.fixture
def app(_make_app):  # noqa: F811
    app = _make_app(history_enabled=False, always_on_shortcut="ctrl+alt+h")
    app.stt_engine.transcribe.return_value = "segment text"
    app.text_injector.process.side_effect = lambda text, *a, **k: text
    app.text_injector.inject.return_value = DeliveryOutcome.focused()
    app.review_state = MagicMock()
    app.audio_capture.rollover.side_effect = lambda split: np.ones(16_000, dtype=np.float32)
    app.audio_capture.stop.return_value = np.ones(8_000, dtype=np.float32)
    events: list[dict] = []
    app.set_event_broadcaster(events.append)
    app.events = events
    with (
        patch("whisperstream.main.SpeechGateClient", FakeDetector),
        patch("whisperstream.main.has_input_device", return_value=True),
        patch("whisperstream.main.screen_reader_active", return_value=False),
    ):
        yield app
    with app._lock:
        if app._always_on_listener is not None:
            app._stop_always_on_locked(reason="test_cleanup")
    for timer in (app._stop_timer, app._idle_timer):
        if timer is not None:
            timer.cancel()


def _drain(app):
    app._executor.submit(lambda: None).result(timeout=5)


def _states(app):
    return [(e["recording_id"], e["phase"]) for e in app.events if e.get("type") == "dictation.state"]


def test_shortcut_starts_session_without_live_chunks_or_safety_timer(app):
    app._on_always_on_press()
    assert app._recording and app._recording_origin == "always_on"
    assert app._always_on_listener is not None
    assert app._stop_timer is None
    app.audio_capture.set_live_chunks.assert_any_call(False)
    tap = app.audio_capture.set_frame_tap.call_args.args[0]
    assert tap == app._always_on_listener.tap
    app.keyboard.reset_toggle_state.assert_called()
    state = app.dictation_state_snapshot()
    assert state["origin"] == "always_on" and state["phase"] == "recording"


def test_cuts_finalize_each_segment_in_order_and_stop_delivers_tail(app):
    app._on_always_on_press()
    listener = app._always_on_listener
    first_id = app.dictation_state_snapshot()["recording_id"]
    app._on_always_on_cut(listener, Cut(16_000, True, "pause"))
    second_id = app.dictation_state_snapshot()["recording_id"]
    app._on_always_on_cut(listener, Cut(32_000, True, "word_gap"))
    third_id = app.dictation_state_snapshot()["recording_id"]
    assert first_id < second_id < third_id
    assert app._recording and app.dictation_state_snapshot()["phase"] == "recording"

    listener._segmenter._speech_seen = True  # open segment has speech
    app._on_always_on_press()  # stop
    _drain(app)

    assert app._always_on_listener is None
    assert not app._recording
    assert app.text_injector.inject.call_count == 3
    assert app.stt_engine.transcribe.call_count == 3
    assert (third_id, "idle") in _states(app)
    app.audio_capture.set_live_chunks.assert_called_with(True)
    app.audio_capture.set_frame_tap.assert_called_with(None)
    app.audio_feedback.play_stop.assert_called_once()
    app.audio_feedback.play_start_blocking.assert_called_once()


def test_speechless_cut_rolls_over_without_finalizing(app):
    app._on_always_on_press()
    listener = app._always_on_listener
    rid = app.dictation_state_snapshot()["recording_id"]
    app._on_always_on_cut(listener, Cut(80_000, False, "silence"))
    _drain(app)
    app.audio_capture.rollover.assert_called_once_with(80_000)
    assert app.dictation_state_snapshot()["recording_id"] == rid
    app.stt_engine.transcribe.assert_not_called()


def test_stale_listener_cut_is_ignored(app):
    app._on_always_on_press()
    app._on_always_on_cut(object(), Cut(16_000, True, "pause"))
    app.audio_capture.rollover.assert_not_called()


def test_stop_without_speech_discards_open_segment(app):
    app._on_always_on_press()
    app._on_always_on_press()
    _drain(app)
    assert not app._recording
    app.stt_engine.transcribe.assert_not_called()
    assert app.dictation_state_snapshot()["phase"] == "idle"


def test_ptt_toggle_and_escape_wait_while_active(app):
    app._on_always_on_press()
    app.keyboard.reset_toggle_state.reset_mock()
    app._on_hotkey_press()
    app._on_hotkey_release()
    app._on_toggle_start()
    app._on_toggle_stop()
    assert app._recording and app._recording_origin == "always_on"
    assert app._always_on_listener is not None
    assert app.keyboard.reset_toggle_state.called
    assert app._should_consume_escape() is False


def test_detector_failure_ends_session_with_notice(app):
    app._on_always_on_press()
    listener = app._always_on_listener
    app._on_always_on_failure(listener)
    for _ in range(100):
        if any(e.get("type") == "error.dialog" for e in app.events):
            break
        threading.Event().wait(0.02)
    assert app._always_on_listener is None and not app._recording
    dialogs = [e for e in app.events if e.get("type") == "error.dialog"]
    assert dialogs and dialogs[-1]["code"] == "always_on_failed"


def test_device_loss_cancel_tears_down_listener(app):
    app._on_always_on_press()
    with app._lock:
        app._cancel_recording(trigger="device_lost")
    assert app._always_on_listener is None
    app.audio_capture.set_live_chunks.assert_called_with(True)


def test_ptt_answers_painted_agent_then_resumes_quietly(app):
    router = MagicMock()
    router.has_painted_ptt_reply.return_value = True
    router.start_routed_reply.return_value = True
    router.stop_routed_reply.return_value = True
    app._agent_reply_router = router
    app._on_always_on_press()
    app._always_on_listener._segmenter._speech_seen = True
    starts = app.audio_feedback.play_start_blocking.call_count

    app._on_hotkey_press()
    assert app._always_on_listener is None
    router.start_routed_reply.assert_called_once_with("push_to_talk")
    _drain(app)
    assert app.text_injector.inject.call_count == 1  # open segment delivered first

    app._on_hotkey_release()
    assert app._always_on_listener is not None
    assert app._recording_origin == "always_on"
    assert app.audio_feedback.play_start_blocking.call_count == starts
    app.audio_feedback.play_stop.assert_not_called()


def test_ptt_resumes_when_reply_route_falls_through(app):
    router = MagicMock()
    router.has_painted_ptt_reply.return_value = True
    router.start_routed_reply.return_value = False
    app._agent_reply_router = router
    app._on_always_on_press()
    app._on_hotkey_press()
    assert app._always_on_listener is not None
    assert app._recording_origin == "always_on"


def test_live_settings_reach_running_listener(app):
    app._on_always_on_press()
    listener = app._always_on_listener
    with patch.object(listener, "update_settings") as update:
        new = dataclasses.replace(app.config, always_on_pause_s=0.7)
        app.reload_config(new)
    update.assert_called_once_with(pause_s=0.7, streaming=False, chunk_s=10.0)


def _delivered(app):
    return [c.args[0] for c in app.text_injector.inject.call_args_list]


def test_segments_are_joined_with_one_space_and_counted_once(app):
    texts = iter(["First thought.", "Second thought.\n", "Third."])
    app.stt_engine.transcribe.side_effect = lambda *a, **k: next(texts)
    app._on_always_on_press()
    listener = app._always_on_listener
    app._on_always_on_cut(listener, Cut(16_000, True, "pause"))
    app._on_always_on_cut(listener, Cut(32_000, True, "pause"))
    listener._segmenter._speech_seen = True
    app._on_always_on_press()
    _drain(app)
    assert _delivered(app) == ["First thought.", " Second thought.\n", "Third."]
    app.review_state.record_session.assert_called_once()


def test_new_session_does_not_join_to_previous_session(app):
    app.stt_engine.transcribe.return_value = "Hello."
    for _ in range(2):
        app._on_always_on_press()
        app._always_on_listener._segmenter._speech_seen = True
        app._on_always_on_press()
        _drain(app)
    assert _delivered(app) == ["Hello.", "Hello."]
    assert app.review_state.record_session.call_count == 2


def test_ordinary_dictation_is_not_joined(app):
    app.stt_engine.transcribe.return_value = "Plain."
    app._on_always_on_press()
    app._always_on_listener._segmenter._speech_seen = True
    app._on_always_on_press()
    _drain(app)
    with app._lock:
        app._start_recording_for_origin("toggle")
    app._on_toggle_stop()
    _drain(app)
    assert _delivered(app) == ["Plain.", "Plain."]


def test_agent_speech_waits_only_while_an_always_on_utterance_is_open(app):
    assert app._speech_blocked_by_dictation() is False
    app._on_always_on_press()
    listener = app._always_on_listener
    assert app._speech_blocked_by_dictation() is False  # between utterances
    listener._segmenter._speech_seen = True
    assert app._speech_blocked_by_dictation() is True  # user is mid-sentence
    listener._segmenter._speech_seen = False
    app._on_always_on_press()
    with app._lock:
        app._start_recording_for_origin("toggle")
    assert app._speech_blocked_by_dictation() is True  # ordinary dictation
    app._on_toggle_stop()
    _drain(app)


def _terminal_event(app, failure):
    from whisperstream.capture_contract import CaptureTerminalEvent
    app._active_capture_session_key = (17, "capture-7", 7)
    return CaptureTerminalEvent(
        request_id="capture-7", generation=7, failure=failure, owner_epoch=17,
    )


@pytest.mark.parametrize("failure_name,title", [
    ("DEVICE_LOST", "Microphone disconnected"),
    ("STREAM_FAILED", "Microphone stopped working"),
])
def test_mid_session_capture_loss_says_always_on_turned_off(app, failure_name, title):
    from whisperstream.capture_contract import CaptureFailure
    app.audio_capture.capture_available = True
    app._on_always_on_press()
    app._settle_capture_terminal_event(
        _terminal_event(app, getattr(CaptureFailure, failure_name)))
    assert app._always_on_listener is None and not app._recording
    dialogs = [e for e in app.events if e.get("type") == "error.dialog"]
    assert len(dialogs) == 1
    assert dialogs[0]["code"] == "always_on_mic_lost"
    assert dialogs[0]["title"] == title
    assert "Always-on turned off" in dialogs[0]["message"]
    assert "retry_action" not in dialogs[0]


def test_mid_session_loss_while_reply_pauses_always_on_does_not_resume(app):
    from whisperstream.capture_contract import CaptureFailure
    app.audio_capture.capture_available = True
    app._on_always_on_press()
    with app._lock:
        app._stop_always_on_locked(reason="agent_reply", quiet=True)
    app._always_on_resume = True
    app._recording_origin = "push_to_talk"
    app._recording_start_time = 1.0
    app._start_recording()
    app._settle_capture_terminal_event(_terminal_event(app, CaptureFailure.DEVICE_LOST))
    assert app._always_on_resume is False
    dialogs = [e for e in app.events if e.get("type") == "error.dialog"]
    assert dialogs[-1]["code"] == "always_on_mic_lost"


def test_ordinary_recording_loss_keeps_capture_failure_dialog(app):
    app._always_on_listener = None
    from whisperstream.capture_contract import CaptureFailure
    app.audio_capture.capture_available = True
    app._recording_origin = "toggle"
    app._start_recording()
    app._settle_capture_terminal_event(_terminal_event(app, CaptureFailure.DEVICE_LOST))
    dialogs = [e for e in app.events if e.get("type") == "error.dialog"]
    assert [d["code"] for d in dialogs] == ["audio_capture_failed"]


def _fallback_session(resolution_name):
    from whisperstream.capture_contract import CaptureSelectionResolution, CaptureSession
    return CaptureSession(
        request_id="capture-1", generation=1, device_id="default",
        selection_resolution=getattr(CaptureSelectionResolution, resolution_name),
    )


def test_always_on_fallback_input_is_announced_at_session_start_once(app):
    app.audio_capture.active_session = _fallback_session("FALLBACK_MISSING")
    app._on_always_on_press()
    dialogs = [e for e in app.events if e.get("type") == "error.dialog"]
    assert [d["code"] for d in dialogs] == ["input_fallback"]
    assert "Always-on is listening" in dialogs[0]["message"]
    with app._lock:
        app._stop_always_on_locked(reason="shortcut")
    app._on_always_on_press()
    assert len([e for e in app.events if e.get("type") == "error.dialog"]) == 1


def test_fallback_notice_waits_for_idle_and_rearms_after_selected_mic_works(app):
    app._always_on_listener = None
    app.audio_capture.active_session = _fallback_session("FALLBACK_OPEN_FAILED")
    app._recording_origin = "toggle"
    app._start_recording()
    assert not [e for e in app.events if e.get("type") == "error.dialog"]
    with app._lock:
        app._cancel_recording(trigger="hud")
    dialogs = [e for e in app.events if e.get("type") == "error.dialog"]
    assert [d["code"] for d in dialogs] == ["input_fallback"]
    assert "recorded with your system default" in dialogs[0]["message"]

    app.audio_capture.active_session = _fallback_session("SELECTED")
    app._recording_origin = "toggle"
    app._start_recording()
    with app._lock:
        app._cancel_recording(trigger="hud")
    app.audio_capture.active_session = _fallback_session("FALLBACK_MISSING")
    app._recording_origin = "toggle"
    app._start_recording()
    with app._lock:
        app._cancel_recording(trigger="hud")
    assert len([e for e in app.events if e.get("type") == "error.dialog"]) == 2


def test_fallback_notice_yields_to_device_loss_dialog(app):
    app._always_on_listener = None
    from whisperstream.capture_contract import CaptureFailure
    app.audio_capture.capture_available = True
    app.audio_capture.active_session = _fallback_session("FALLBACK_MISSING")
    app._recording_origin = "toggle"
    app._start_recording()
    app._settle_capture_terminal_event(_terminal_event(app, CaptureFailure.DEVICE_LOST))
    dialogs = [e for e in app.events if e.get("type") == "error.dialog"]
    assert [d["code"] for d in dialogs] == ["audio_capture_failed"]
