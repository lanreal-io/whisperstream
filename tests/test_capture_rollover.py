"""Always-on capture rollover on both capture adapters."""

from __future__ import annotations

import numpy as np
import pytest

from whisperstream.audio_capture import AudioCapture
from whisperstream.capture_contract import CaptureCompletionStatus, CaptureRequest
from whisperstream.capture_segments import split_frames

from tests.test_windows_capture_adapter import native_devices, streams  # noqa: F401
from tests.test_macos_capture_adapter import capture_stack  # noqa: F401


def _blocks(n_blocks: int, size: int = 100, start: int = 0) -> list[np.ndarray]:
    return [np.arange(start + i * size, start + (i + 1) * size, dtype=np.float32)
            for i in range(n_blocks)]


def test_split_frames_is_sample_exact():
    frames = _blocks(3)
    segment, rest = split_frames(frames, 150)
    np.testing.assert_array_equal(segment, np.arange(150, dtype=np.float32))
    np.testing.assert_array_equal(np.concatenate(rest), np.arange(150, 300, dtype=np.float32))


@pytest.mark.parametrize("offset,expected", [(-5, 0), (0, 0), (300, 300), (999, 300)])
def test_split_frames_clamps(offset, expected):
    segment, rest = split_frames(_blocks(3), offset)
    assert segment.size == expected
    assert sum(r.size for r in rest) == 300 - expected


def _feed_windows(stream, blocks):
    for block in blocks:
        stream.callback(block.reshape(-1, 1), block.size, None, None)


def test_windows_rollover_splits_without_loss_and_taps_positions(streams):  # noqa: F811
    taps: list[tuple[int, int]] = []
    chunks: list[np.ndarray] = []
    adapter = AudioCapture(chunk_duration=100 / 16_000, chunk_overlap=0.0)
    adapter.set_live_chunks(False)
    adapter.set_frame_tap(lambda mono, start: taps.append((start, mono.size)))
    session = adapter.start_capture(CaptureRequest("always-on", 3), on_chunk=chunks.append).session
    assert session is not None

    _feed_windows(streams[0], _blocks(5))  # samples 0..499
    first = adapter.rollover(230)
    np.testing.assert_array_equal(first, np.arange(230, dtype=np.float32))
    _feed_windows(streams[0], _blocks(2, start=500))  # 500..699
    second = adapter.rollover(610)
    np.testing.assert_array_equal(second, np.arange(230, 610, dtype=np.float32))
    stale = adapter.rollover(100)  # behind the segment start: nothing to take
    assert stale.size == 0

    completion = adapter.stop_capture(session)
    assert completion.status is CaptureCompletionStatus.STOPPED
    np.testing.assert_array_equal(completion.audio, np.arange(610, 700, dtype=np.float32))
    assert taps == [(i * 100, 100) for i in range(7)]
    assert chunks == []  # live chunking disabled for always-on sessions


def test_windows_live_chunks_restored_for_next_session(streams):  # noqa: F811
    chunks: list[np.ndarray] = []
    adapter = AudioCapture(chunk_duration=100 / 16_000, chunk_overlap=0.0)
    adapter.set_live_chunks(False)
    adapter.set_live_chunks(True)
    session = adapter.start_capture(CaptureRequest("ptt", 4), on_chunk=chunks.append).session
    _feed_windows(streams[0], _blocks(2))
    adapter.stop_capture(session)
    assert chunks


def test_windows_rollover_without_stream_is_empty():
    adapter = AudioCapture()
    assert adapter.rollover(10).size == 0


def test_windows_reset_preview_clears_ring(streams):  # noqa: F811
    adapter = AudioCapture()
    adapter.set_preview_callback(lambda: None, max_duration=1.0)
    session = adapter.start_capture(CaptureRequest("p", 5)).session
    _feed_windows(streams[0], _blocks(2))
    assert adapter.preview_snapshot().total_samples == 200
    adapter.reset_preview()
    assert adapter.preview_snapshot().total_samples == 0
    _feed_windows(streams[0], _blocks(1))
    assert adapter.preview_snapshot().total_samples == 100
    adapter.stop_capture(session)


def test_macos_rollover_matches_windows_contract(capture_stack):  # noqa: F811
    taps: list[tuple[int, int]] = []
    chunks: list[np.ndarray] = []
    adapter = capture_stack.adapter(chunk_duration=100 / 16_000, chunk_overlap=0.0)
    adapter.set_live_chunks(False)
    adapter.set_frame_tap(lambda mono, start: taps.append((start, mono.size)))
    adapter.set_preview_callback(lambda: None, max_duration=1.0)
    outcome = adapter.start_capture(CaptureRequest("always-on", 6),
                                    on_chunk=chunks.append)
    session = outcome.session
    assert session is not None
    stream = capture_stack.created[-1]
    for block in _blocks(4):
        stream.callback(block.reshape(-1, 1), block.size, None, None)
    first = adapter.rollover(250)
    np.testing.assert_array_equal(first, np.arange(250, dtype=np.float32))
    adapter.reset_preview()
    assert adapter.preview_snapshot().total_samples == 0
    for block in _blocks(1, start=400):
        stream.callback(block.reshape(-1, 1), block.size, None, None)
    completion = adapter.stop_capture(session)
    np.testing.assert_array_equal(completion.audio, np.arange(250, 500, dtype=np.float32))
    assert taps == [(i * 100, 100) for i in range(5)]
    assert chunks == []
