"""Live (streamed) speaker labels: feeding, fallbacks and the engine contract."""
from __future__ import annotations

import dataclasses
import threading
import time

import numpy as np

from whisperstream.meetings.diarization import DiarizerStream, SpeakerTurn
from whisperstream.meetings.diarizer_registry import DiarizerEngine
from whisperstream.meetings.live_diarization import LiveDiarization, LiveSpeakerLabels, streaming_engine

SR = 16_000


class FakeStream:
    """Labels every fed second as speaker (second // 2) % 2; records what it saw."""

    def __init__(self, fail_on_feed: int | None = None, fail_finish: bool = False) -> None:
        self.samples: list[np.ndarray] = []
        self.fail_on_feed = fail_on_feed
        self.fail_finish = fail_finish
        self.closed = 0
        self._emitted = 0.0

    @property
    def total(self) -> int:
        return sum(s.size for s in self.samples)

    def feed(self, samples) -> None:
        if self.fail_on_feed is not None and len(self.samples) == self.fail_on_feed:
            raise RuntimeError("stream broke")
        self.samples.append(np.asarray(samples))

    def _turns_until(self, end: float) -> list[SpeakerTurn]:
        turns = []
        while self._emitted + 2.0 <= end:
            turns.append(SpeakerTurn(self._emitted, self._emitted + 2.0, int(self._emitted // 2) % 2))
            self._emitted += 2.0
        return turns

    def poll(self) -> list[SpeakerTurn]:
        return self._turns_until(self.total / SR)

    def finish(self) -> list[SpeakerTurn]:
        if self.fail_finish:
            raise RuntimeError("flush broke")
        end = self.total / SR
        turns = self._turns_until(end)
        if self._emitted < end:
            turns.append(SpeakerTurn(self._emitted, end, int(self._emitted // 2) % 2))
            self._emitted = end
        return turns

    def close(self) -> None:
        self.closed += 1


def engine(streams: list[FakeStream], *, ensure_error: Exception | None = None, **stream_kwargs) -> DiarizerEngine:
    def ensure(progress_callback=None, cancel_event=None):
        if ensure_error is not None:
            raise ensure_error
        return "options"

    def open_stream(options):
        assert options == "options"
        stream = FakeStream(**stream_kwargs)
        streams.append(stream)
        return stream

    return DiarizerEngine(id="nemotron3", available=lambda: True,
                          ensure=ensure, make=lambda: None, stream=open_stream)


def windows(total_s: int, window_s: int = 20, hop_s: int = 18):
    """Committed windows like the capture session's: overlapping, then a tail."""
    start = 0
    total = total_s * SR
    while start + window_s * SR <= total:
        yield start, np.full(window_s * SR, 7, dtype=np.int16)
        start += hop_s * SR
    if start + (window_s - hop_s) * SR < total:
        yield start, np.full(total - start, 7, dtype=np.int16)


def test_fake_stream_meets_the_protocol():
    assert isinstance(FakeStream(), DiarizerStream)


def test_overlapping_windows_are_fed_once_and_turns_come_back_absolute():
    streams: list[FakeStream] = []
    live = LiveDiarization(engine(streams))
    for start, audio in windows(47):
        live.add_window("mic", start, audio)
        live.add_window("computer", start, np.zeros_like(audio))
    result = live.finish({"mic": 47 * SR, "computer": 47 * SR})
    assert result is not None and set(result) == {"mic", "computer"}
    assert all(s.total == 47 * SR for s in streams)  # contiguous, no overlap twice
    mic = result["mic"]
    assert mic[0] == SpeakerTurn(0.0, 2.0, 0) and mic[-1].end == 47.0
    assert all(a.end <= b.start for a, b in zip(mic, mic[1:]))
    assert all(s.closed for s in streams)


def test_a_missing_window_falls_back():
    streams: list[FakeStream] = []
    live = LiveDiarization(engine(streams))
    chunks = list(windows(60))
    for start, audio in chunks[:1] + chunks[2:]:
        live.add_window("mic", start, audio)
    assert live.finish({"mic": 60 * SR}) is None


def test_a_channel_that_did_not_receive_everything_falls_back():
    live = LiveDiarization(engine([]))
    for start, audio in list(windows(60))[:2]:
        live.add_window("mic", start, audio)
    assert live.finish({"mic": 60 * SR}) is None


def test_stream_errors_and_missing_models_fall_back():
    for kwargs in ({"fail_on_feed": 1}, {"fail_finish": True}):
        live = LiveDiarization(engine([], **kwargs))
        for start, audio in windows(40):
            live.add_window("mic", start, audio)
        assert live.finish({"mic": 40 * SR}) is None
    live = LiveDiarization(engine([], ensure_error=OSError("offline")))
    for start, audio in windows(40):
        live.add_window("mic", start, audio)
    assert live.finish({"mic": 40 * SR}) is None


def test_falling_too_far_behind_gives_up_and_releases_streams():
    gate_streams: list[FakeStream] = []
    live = LiveDiarization(engine(gate_streams), max_backlog_s=10.0)
    for start, audio in windows(60):
        live.add_window("mic", start, audio)
    assert live.failed
    assert live.finish({"mic": 60 * SR}) is None
    assert all(s.closed for s in gate_streams)


def test_close_is_safe_twice():
    live = LiveDiarization(engine([]))
    live.close()
    live.close()


def test_only_the_preferred_engine_streams():
    streaming = engine([])
    after_only = DiarizerEngine(id="after-only", available=lambda: True,
                                ensure=lambda **_: None, make=lambda: None)
    assert streaming_engine([streaming, after_only]) is streaming
    assert streaming_engine([after_only, streaming]) is None
    assert streaming_engine([]) is None


def test_turns_reach_the_live_view_as_they_arrive():
    arrived: list[tuple[str, list[SpeakerTurn]]] = []
    failed: list[bool] = []
    live = LiveDiarization(engine([]), on_turns=lambda ch, turns: arrived.append((ch, turns)),
                           on_failed=lambda: failed.append(True))
    for start, audio in windows(47):
        live.add_window("mic", start, audio)
    result = live.finish({"mic": 47 * SR})
    assert result is not None and not failed
    streamed = [turn for channel, turns in arrived for turn in turns]
    assert {channel for channel, _turns in arrived} == {"mic"}
    # Everything polled during the meeting arrived once, in order; finish adds the rest.
    assert streamed == result["mic"][: len(streamed)] and len(streamed) < len(result["mic"])


def test_the_first_failure_is_reported_once():
    failed: list[bool] = []
    live = LiveDiarization(engine([]), on_failed=lambda: failed.append(True))
    chunks = list(windows(80))
    for start, audio in chunks[:1] + chunks[2:]:  # a lost window, then more
        live.add_window("mic", start, audio)
    assert live.finish({"mic": 80 * SR}) is None
    assert failed == [True]


def test_a_broken_callback_never_stops_the_stream():
    def boom(*_args):
        raise RuntimeError("view gone")

    live = LiveDiarization(engine([]), on_turns=boom)
    for start, audio in windows(40):
        live.add_window("mic", start, audio)
    assert live.finish({"mic": 40 * SR}) is not None


def test_live_labels_keep_ids_in_arrival_order():
    labels = LiveSpeakerLabels()
    assert labels.snapshot() == {"streaming": False, "version": 0, "spans": [], "speaker_model": "ready"}
    labels.start()
    labels.add("mic", [SpeakerTurn(4.0, 6.0, 1), SpeakerTurn(0.0, 2.0, 0)])
    # A computer turn that starts earlier never renumbers what was shown.
    snap = labels.add("computer", [SpeakerTurn(0.5, 1.0, 0)])
    assert snap["streaming"] is True and snap["version"] == 3
    assert [(s["speaker_id"], s["channel"], s["start"]) for s in snap["spans"]] == [
        ("s1", "mic", 0.0), ("s2", "mic", 4.0), ("s3", "computer", 0.5),
    ]
    labels.add("mic", [SpeakerTurn(7.0, 8.0, 0)])
    assert labels.spans()["mic"][-1].speaker_id == "s1"
    assert labels.speaker_ids() == {"s1", "s2", "s3"}
    stopped = labels.stop()
    assert stopped is not None and stopped["streaming"] is False and len(stopped["spans"]) == 4
    assert labels.stop() is None


def test_live_labels_carry_the_speaker_model_state():
    labels = LiveSpeakerLabels()
    labels.start()
    snap = labels.set_speaker_model("downloading")
    assert snap["speaker_model"] == "downloading" and snap["version"] == 2
    assert labels.set_speaker_model("downloading") is None  # unchanged, nothing to send
    stopped = labels.set_speaker_model("unavailable")
    assert stopped is not None and stopped["speaker_model"] == "unavailable"
    assert labels.stop()["speaker_model"] == "unavailable"


def test_the_live_view_hears_the_model_is_downloading_then_ready():
    from whisperstream.meetings.speaker_model import SpeakerModelDownloads

    present = {"value": False}
    release = threading.Event()
    states: list[str] = []
    base = engine([])

    def ensure(progress_callback=None, cancel_event=None):
        release.wait(5)
        present["value"] = True
        return "options"

    slow = dataclasses.replace(base, ensure=ensure, models_present=lambda: present["value"])
    live = LiveDiarization(slow, downloads=SpeakerModelDownloads(), on_model_state=states.append)
    for start, audio in windows(40):
        live.add_window("mic", start, audio)
    deadline = time.monotonic() + 5
    while not states and time.monotonic() < deadline:
        time.sleep(0.01)
    assert states == ["downloading"]
    release.set()
    assert live.finish({"mic": 40 * SR}) is not None
    assert states == ["downloading", "ready"]


def test_a_present_model_reports_nothing_and_a_failed_download_says_unavailable():
    from whisperstream.meetings.speaker_model import SpeakerModelDownloads

    states: list[str] = []
    ready = dataclasses.replace(engine([]), models_present=lambda: True)
    live = LiveDiarization(ready, downloads=SpeakerModelDownloads(), on_model_state=states.append)
    for start, audio in windows(40):
        live.add_window("mic", start, audio)
    assert live.finish({"mic": 40 * SR}) is not None
    assert states == []

    failed: list[bool] = []
    broken = dataclasses.replace(engine([], ensure_error=OSError("offline")), models_present=lambda: False)
    live = LiveDiarization(broken, downloads=SpeakerModelDownloads(),
                           on_model_state=states.append, on_failed=lambda: failed.append(True))
    assert live.finish({"mic": 0}) is None
    assert states == ["downloading", "unavailable"] and failed == [True]
