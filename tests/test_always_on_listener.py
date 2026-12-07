"""The always-on listener worker: batching, cuts and failure."""

from __future__ import annotations

import logging
import threading

import numpy as np

from whisperstream.always_on import AlwaysOnListener
from whisperstream.always_on_segmenter import FRAME_SAMPLES, AlwaysOnSegmenter


class ScriptedDetector:
    """Speech for samples whose value is 1.0, silence otherwise."""

    def __init__(self, fail_after: int | None = None):
        self.calls = 0
        self.fail_after = fail_after
        self.closed = threading.Event()

    def stream_reset(self):
        pass

    def stream_probabilities(self, audio):
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            raise RuntimeError("detector died")
        assert audio.size % FRAME_SAMPLES == 0
        frames = audio.reshape(-1, FRAME_SAMPLES)
        return [0.9 if frame[0] == 1.0 else 0.01 for frame in frames]

    def close(self):
        self.closed.set()


def _run(listener, blocks):
    listener.start()
    position = 0
    for block in blocks:
        listener.tap(block, position)
        position += block.size


def test_uneven_blocks_become_pause_cut():
    cuts, done = [], threading.Event()
    detector = ScriptedDetector()
    listener = AlwaysOnListener(
        detector=detector,
        segmenter=AlwaysOnSegmenter(pause_s=0.5, streaming=False, chunk_s=10),
        on_cut=lambda cut: (cuts.append(cut), done.set()),
        on_failure=lambda reason: None,
        logger=logging.getLogger("t"),
    )
    speech = np.ones(16_000, dtype=np.float32)
    silence = np.zeros(16_000, dtype=np.float32)
    audio = np.concatenate([speech, silence])
    blocks = np.array_split(audio, 37)  # odd block sizes, not frame aligned
    _run(listener, blocks)
    assert done.wait(5)
    listener.stop()
    assert listener.join(5)
    assert cuts[0].reason == "pause" and cuts[0].had_speech
    assert 16_000 <= cuts[0].split_sample <= 16_000 + 9_000
    assert detector.closed.is_set()


def test_detector_failure_reports_once_and_closes():
    failures, failed = [], threading.Event()
    detector = ScriptedDetector(fail_after=0)
    listener = AlwaysOnListener(
        detector=detector,
        segmenter=AlwaysOnSegmenter(pause_s=0.5, streaming=False, chunk_s=10),
        on_cut=lambda cut: None,
        on_failure=lambda reason: (failures.append(reason), failed.set()),
        logger=logging.getLogger("t"),
    )
    _run(listener, [np.ones(8_000, dtype=np.float32)])
    assert failed.wait(5)
    assert listener.join(5)
    assert failures == ["RuntimeError"]
    assert detector.closed.is_set()


def test_stop_is_silent_and_never_reports_failure():
    failures = []
    detector = ScriptedDetector()
    listener = AlwaysOnListener(
        detector=detector,
        segmenter=AlwaysOnSegmenter(pause_s=0.5, streaming=False, chunk_s=10),
        on_cut=lambda cut: None,
        on_failure=failures.append,
        logger=logging.getLogger("t"),
    )
    listener.start()
    listener.stop()
    assert listener.join(5)
    listener.tap(np.ones(512, dtype=np.float32), 0)  # after stop: ignored
    assert failures == []


def test_agent_speech_is_ignored_then_listening_resets():
    """Audio captured while agent speech plays is never heard as speech."""
    cuts, reset = [], threading.Event()
    playing = {"on": False}
    clock = {"t": 0.0}
    detector = ScriptedDetector()

    def on_cut(cut):
        cuts.append(cut)
        if cut.reason == "silence" and cut.split_sample == 32_000:
            reset.set()

    listener = AlwaysOnListener(
        detector=detector,
        segmenter=AlwaysOnSegmenter(pause_s=0.5, streaming=False, chunk_s=10),
        on_cut=on_cut,
        on_failure=lambda reason: None,
        logger=logging.getLogger("t"),
        mute_provider=lambda: playing["on"],
        clock=lambda: clock["t"],
    )
    listener.start()
    playing["on"] = True
    # Agent voice (looks like speech to the detector) for 1 s while playing.
    listener.tap(np.ones(16_000, dtype=np.float32), 0)
    playing["on"] = False
    clock["t"] = 0.2  # still inside the echo tail
    listener.tap(np.ones(16_000, dtype=np.float32), 16_000)
    clock["t"] = 1.0  # tail over
    listener.tap(np.zeros(16_000, dtype=np.float32), 32_000)
    assert reset.wait(5)
    listener.stop()
    assert listener.join(5)
    assert all(not c.had_speech for c in cuts)
    assert cuts[-1].split_sample == 32_000


def test_segmenter_restart_moves_origin():
    from whisperstream.always_on_segmenter import AlwaysOnSegmenter as Seg

    seg = Seg(pause_s=0.5, streaming=False, chunk_s=10)
    seg.feed([0.9] * 10, [0.1] * 10)
    assert seg.segment_has_speech
    seg.restart(start_sample=100_000)
    assert not seg.segment_has_speech
    cuts = seg.feed([0.9] * 10 + [0.01] * 20, [0.1] * 30)
    assert cuts and cuts[0].split_sample > 100_000
