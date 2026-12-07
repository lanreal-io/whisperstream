"""Pure cut decisions for always-on dictation."""

from __future__ import annotations

import pytest

from whisperstream.always_on_segmenter import (
    FRAME_SAMPLES,
    PREROLL_S,
    SAMPLE_RATE,
    AlwaysOnSegmenter,
)

FPS = SAMPLE_RATE / FRAME_SAMPLES  # 31.25 frames per second


def frames(seconds: float) -> int:
    return round(seconds * FPS)


def speech(seconds: float):
    return [0.9] * frames(seconds)


def silence(seconds: float):
    return [0.02] * frames(seconds)


def feed(seg: AlwaysOnSegmenter, probs, rms=None):
    rms = rms if rms is not None else [0.1] * len(probs)
    return seg.feed(probs, rms)


def test_no_cut_while_talking_without_streaming():
    seg = AlwaysOnSegmenter(pause_s=1.5, streaming=False, chunk_s=10)
    assert feed(seg, speech(60)) == []


def test_pause_cut_after_speech():
    seg = AlwaysOnSegmenter(pause_s=1.5, streaming=False, chunk_s=10)
    assert feed(seg, speech(2) + silence(1.4)) == []
    cuts = feed(seg, silence(0.2))
    assert len(cuts) == 1
    cut = cuts[0]
    assert cut.reason == "pause" and cut.had_speech
    expected = frames(2) + frames(1.5)
    assert abs(cut.split_sample - expected * FRAME_SAMPLES) <= FRAME_SAMPLES


def test_only_one_pause_cut_per_silence():
    seg = AlwaysOnSegmenter(pause_s=1.0, streaming=False, chunk_s=10)
    cuts = feed(seg, speech(1) + silence(3))
    assert [c.reason for c in cuts] == ["pause"]


def test_short_click_is_not_speech():
    seg = AlwaysOnSegmenter(pause_s=1.0, streaming=False, chunk_s=10)
    cuts = feed(seg, silence(1) + [0.9, 0.9] + silence(2))
    assert all(not c.had_speech for c in cuts)
    assert not any(c.reason == "pause" for c in cuts)


def test_long_silence_flushes_without_speech_and_keeps_preroll():
    seg = AlwaysOnSegmenter(pause_s=1.5, streaming=False, chunk_s=10)
    cuts = feed(seg, silence(12))
    assert cuts, "silence must be flushed so the buffer stays bounded"
    assert all(c.reason == "silence" and not c.had_speech for c in cuts)
    last = cuts[-1]
    total = frames(12) * FRAME_SAMPLES
    assert total - last.split_sample >= PREROLL_S * SAMPLE_RATE - FRAME_SAMPLES


def test_streaming_cuts_at_word_gap_after_chunk_duration():
    seg = AlwaysOnSegmenter(pause_s=1.5, streaming=True, chunk_s=5)
    probs = speech(4) + silence(0.3) + speech(1.5) + silence(0.3) + speech(2)
    cuts = feed(seg, probs)
    assert [c.reason for c in cuts] == ["word_gap"]
    gap_start = frames(4) + frames(0.3) + frames(1.5)
    gap_end = gap_start + frames(0.3)
    assert gap_start * FRAME_SAMPLES <= cuts[0].split_sample <= gap_end * FRAME_SAMPLES


def test_streaming_gap_before_chunk_duration_is_ignored():
    seg = AlwaysOnSegmenter(pause_s=1.5, streaming=True, chunk_s=5)
    assert feed(seg, speech(2) + silence(0.3) + speech(2)) == []


def test_streaming_fallback_cuts_at_quietest_point():
    seg = AlwaysOnSegmenter(pause_s=1.5, streaming=True, chunk_s=5)
    probs = speech(6) + [0.6, 0.55, 0.3, 0.55, 0.6] + speech(3)
    cuts = feed(seg, probs)
    assert [c.reason for c in cuts] == ["forced"]
    quiet = frames(6) + 2
    assert cuts[0].split_sample == quiet * FRAME_SAMPLES


def test_fallback_breaks_ties_with_rms():
    seg = AlwaysOnSegmenter(pause_s=1.5, streaming=True, chunk_s=5)
    n = frames(9)
    probs = [0.9] * n
    rms = [0.5] * n
    rms[frames(6)] = 0.01
    cuts = seg.feed(probs, rms)
    assert cuts[0].reason == "forced"
    assert cuts[0].split_sample == frames(6) * FRAME_SAMPLES


def test_speech_after_fallback_split_carries_into_next_segment():
    seg = AlwaysOnSegmenter(pause_s=1.0, streaming=True, chunk_s=5)
    probs = speech(6) + [0.3] + speech(3) + silence(1.2)
    cuts = feed(seg, probs)
    assert [c.reason for c in cuts] == ["forced", "pause"]
    assert all(c.had_speech for c in cuts)


def test_streaming_off_mid_session_stops_streaming_cuts():
    seg = AlwaysOnSegmenter(pause_s=1.5, streaming=True, chunk_s=5)
    feed(seg, speech(3))
    seg.update_settings(pause_s=1.5, streaming=False, chunk_s=5)
    assert feed(seg, speech(10) + silence(0.3) + speech(1)) == []


def test_pause_change_mid_session_applies():
    seg = AlwaysOnSegmenter(pause_s=3.0, streaming=False, chunk_s=10)
    feed(seg, speech(1) + silence(0.5))
    seg.update_settings(pause_s=0.8, streaming=False, chunk_s=10)
    cuts = feed(seg, silence(0.4))
    assert [c.reason for c in cuts] == ["pause"]


def test_start_sample_offsets_splits():
    seg = AlwaysOnSegmenter(pause_s=1.0, streaming=False, chunk_s=10, start_sample=48_000)
    cuts = feed(seg, speech(1) + silence(1.1))
    assert cuts[0].split_sample > 48_000


def test_mismatched_lengths_rejected():
    seg = AlwaysOnSegmenter(pause_s=1.0, streaming=False, chunk_s=10)
    with pytest.raises(ValueError):
        seg.feed([0.1, 0.2], [0.1])
