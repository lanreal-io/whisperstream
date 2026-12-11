"""Cohere Transcribe 2 word timings: aligner, timed tokens, worker, parent, meetings."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

from tests._final_stt_support import _FakeSupervisor
from whisperstream import cohere2_alignment as ca
from whisperstream.cohere2_manager import Cohere2Manager
from whisperstream.language_routing import COHERE2_ARTIFACTS
from whisperstream.meetings.alignment import timed_words_from_result
from whisperstream.stt_contracts import DetailedTranscriptionResult

NANO = sorted(COHERE2_ARTIFACTS)[0]

# A tiny byte-fallback BPE in the alignment tokenizer's JSON shape. Ids leave a
# gap below the last entry, as the real vocabulary does.
_VOCAB = {"<unk>": 0, **{f"<0x{b:02X}>": 1 + b for b in range(256)}}
_VOCAB.update({"▁": 257, "▁h": 258, "i": 259, "▁hi": 260, "o": 261, "h": 262, "x": 300})
BLANK = 257


@pytest.fixture
def labeler(tmp_path):
    path = tmp_path / "alignment_tokenizer.json"
    path.write_text(json.dumps({"model": {
        "type": "BPE", "byte_fallback": True, "unk_token": "<unk>",
        "vocab": _VOCAB, "merges": [["▁", "h"], ["▁h", "i"]],
    }}), encoding="utf-8")
    return ca.CtcLabeler(path)


# ------------------------------------------------------------- labelling


def test_labels_casefold_strip_punctuation_merge_and_drop_the_blank(labeler):
    assert labeler.blank == BLANK
    assert labeler.num_classes == 301  # highest id + 1, not the entry count
    assert labeler.labels("Hi!") == (260,)
    assert labeler.labels("ho") == (258, 261)


def test_labels_byte_fallback_and_punctuation_only_words(labeler):
    assert labeler.labels("é") == (1 + 0xC3, 1 + 0xA9)
    assert labeler.labels("!!") == ()
    assert labeler.labels("—") == ()


def test_labels_keep_a_decimal_point_only_between_digits(labeler):
    digits = (1 + ord("3"), 1 + ord("."), 1 + ord("5"))
    assert labeler.labels("3.5") == digits
    assert labeler.labels("3.") == digits[:1]


# ------------------------------------------------------------- alignment


def _peaks(frames: int, classes: int, peaks: dict[int, int]) -> np.ndarray:
    log_probs = np.full((frames, classes), -10.0, dtype=np.float32)
    log_probs[:, BLANK if classes > BLANK else 0] = 0.0
    for frame, label in peaks.items():
        log_probs[frame, label] = 1.0
    return log_probs


def test_forced_align_places_labels_on_their_peaks_and_splits_repeats():
    frames = ca.forced_align(_peaks(6, 3, {1: 1, 4: 2}), [1, 2], 0)
    assert frames.tolist() == [0, 1, 0, 0, 2, 0]
    assert ca.label_spans(frames, 0) == [(1, 2), (4, 5)]
    repeated = ca.forced_align(_peaks(5, 3, {1: 1, 3: 1}), [1, 1], 0)
    assert ca.label_spans(repeated, 0) == [(1, 2), (3, 4)]


def test_align_words_times_words_and_leaves_label_free_words_untimed(labeler):
    log_probs = _peaks(10, labeler.num_classes, {2: 260, 5: 258, 6: 261})
    no_refinement = np.zeros((80, 1), dtype=np.float32)
    times = ca.align_words("Hi ho !", log_probs, no_refinement, 80, labeler, "en")
    assert times is not None and not times.refined
    assert times.words == ("Hi", "ho", "!")
    (hi_start, hi_end), (ho_start, ho_end), untimed = times.times
    assert (hi_start, hi_end) == pytest.approx((0.16, 0.24))
    assert (ho_start, ho_end) == pytest.approx((0.40, 0.56))
    assert untimed is None


def test_align_words_refines_inside_the_window(labeler):
    log_probs = _peaks(10, labeler.num_classes, {2: 260, 5: 258, 6: 261})
    flat = np.full((80, 2), math.log(0.5), dtype=np.float32)
    times = ca.align_words("Hi ho", log_probs, flat, 80, labeler, "en")
    assert times is not None and times.refined
    spans = [span for span in times.times if span is not None]
    assert all(0 <= start <= end <= 0.80 for start, end in spans)
    assert spans[0][0] <= spans[1][0]


@pytest.mark.parametrize("language", ["ja", "zh"])
def test_no_space_languages_are_not_aligned(labeler, language):
    log_probs = _peaks(10, labeler.num_classes, {2: 260})
    assert ca.align_words("Hi", log_probs, np.zeros((80, 2)), 80, labeler, language) is None


@pytest.mark.parametrize("text", ["\u4f60\u597d", "\u3053\u3093\u306b\u3061\u306f"])
def test_detected_chinese_or_japanese_script_is_not_aligned(labeler, text):
    log_probs = _peaks(10, labeler.num_classes, {2: 260})
    assert ca.align_words(text, log_probs, np.zeros((80, 2)), 80, labeler, None) is None


def test_script_rule_counts_letters_only():
    assert ca._is_chinese_or_japanese_script("\u4f60\u597d\u4e16\u754c, ok")
    assert not ca._is_chinese_or_japanese_script("hello \u4f60")
    assert not ca._is_chinese_or_japanese_script("123 !")


def test_mismatched_head_or_too_many_labels_returns_none(labeler):
    wrong_classes = _peaks(10, labeler.num_classes - 1, {2: 260})
    assert ca.align_words("Hi", wrong_classes, np.zeros((80, 2)), 80, labeler, "en") is None
    one_frame = _peaks(1, labeler.num_classes, {})
    assert ca.align_words("Hi ho ho", one_frame, np.zeros((8, 2)), 8, labeler, "en") is None


# ---------------------------------------------------------- timed tokens


def _parent_accepts(tokens, starts, durations, text, duration) -> bool:
    """The supervised manager's validation of final-decode metadata."""
    return (
        all(math.isfinite(t) and 0 <= t < duration for t in starts)
        and all(a <= b for a, b in zip(starts, starts[1:]))
        and all(d >= 0 and t + d <= duration for t, d in zip(starts, durations))
        and " ".join("".join(tokens).replace("▁", " ").split()) == " ".join(text.split())
    )


def test_timed_tokens_use_parakeets_shape_and_pass_parent_validation():
    words = ca.WordTimes(
        words=(",", "a", "b", "-", "c"),
        times=(None, (0.1, 0.3), (0.05, 0.5), None, (0.6, 2.5)),
        refined=True,
    )
    tokens, starts, durations = ca.timed_tokens(words, 2.0)
    assert tokens == ["▁,", "▁a", "▁b", "▁-", "▁c"]
    assert starts == pytest.approx([0.0, 0.1, 0.1, 0.5, 0.6])  # never decreasing
    assert durations == pytest.approx([0.0, 0.2, 0.4, 0.0, 1.4])  # ends inside the window
    assert _parent_accepts(tokens, starts, durations, ", a b - c", 2.0)


def test_timed_tokens_clamp_a_start_at_the_window_end():
    words = ca.WordTimes(words=("a", "b"), times=((0.2, 0.4), (3.0, 3.5)), refined=False)
    tokens, starts, durations = ca.timed_tokens(words, 1.0)
    assert starts[-1] < 1.0 and starts[-1] + durations[-1] <= 1.0
    assert _parent_accepts(tokens, starts, durations, "a b", 1.0)


# ---------------------------------------------------------------- worker


class _FakeRecognizer:
    def __init__(self, text, word_times):
        self.result = (text, word_times)
        self.align_calls: list[bool] = []

    def transcribe_timed(self, waveform, *, language, mode, align):
        self.align_calls.append(align)
        return self.result if align else (self.result[0], None)


def _runtime(recognizer):
    from whisperstream.stt_worker_cohere2 import Cohere2WorkerRuntime

    runtime = Cohere2WorkerRuntime()
    runtime._recognizer = recognizer
    runtime.loaded = True
    return runtime


def test_worker_final_body_carries_timings_and_preview_stays_text_only():
    words = ca.WordTimes(words=("hello", "world"), times=((0.1, 0.4), (0.5, 0.9)), refined=True)
    recognizer = _FakeRecognizer("hello world", words)
    runtime = _runtime(recognizer)
    audio = np.zeros(16_000, dtype=np.float32)
    body = runtime._final_body(audio, sample_rate=16_000, language="en", align=True)
    assert body["text"] == "hello world"
    assert body["tokens"] == ["▁hello", "▁world"]
    assert body["timestamps"] == pytest.approx([0.1, 0.5])
    assert body["durations"] == pytest.approx([0.3, 0.4])
    text, timing = runtime._decode(audio, sample_rate=16_000, language="en", align=False)
    assert text == "hello world" and timing is None
    assert recognizer.align_calls == [True, False]


def test_worker_without_alignment_returns_text_only():
    runtime = _runtime(_FakeRecognizer("hello world", None))
    body = runtime._final_body(
        np.zeros(16_000, dtype=np.float32), sample_rate=16_000, language="en", align=True
    )
    assert body == {"text": "hello world"}


@pytest.mark.parametrize("operation,aligns", [("transcribe_chunk", True), ("transcribe", False)])
def test_worker_aligns_only_chunk_decodes(operation, aligns):
    from whisperstream.stt_worker_cohere2 import Cohere2WorkerRuntime

    words = ca.WordTimes(words=("hi",), times=((0.1, 0.4),), refined=True)
    recognizer = _FakeRecognizer("hi", words)
    runtime = _runtime(recognizer)
    request = MagicMock(operation=operation, body={}, backend=runtime.engine_id)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            "whisperstream.stt_worker_cohere2.decode_audio_request",
            lambda request, payload: (np.zeros(16_000, dtype=np.float32), 16_000),
        )
        runtime._language = "en"
        body, _ = Cohere2WorkerRuntime.dispatch(runtime, request, b"")
    assert recognizer.align_calls == [aligns]
    assert ("tokens" in body) is aligns


# ---------------------------------------------------------------- parent


def _manager(tmp_path, audio_result):
    supervisor = _FakeSupervisor()
    supervisor.audio_result = audio_result
    root = tmp_path / NANO
    root.mkdir()
    manager = Cohere2Manager(model_name=NANO, model_dir=root, language="en",
                             logger=MagicMock(), timeout=0, _supervisor=supervisor)
    manager._speech_gate = MagicMock(has_speech=MagicMock(return_value=True))
    return manager


def test_parent_declares_final_alignment_and_keeps_valid_timings(tmp_path):
    assert Cohere2Manager.capabilities.final_alignment
    manager = _manager(tmp_path, {
        "text": "hello world", "tokens": ["▁hello", "▁world"],
        "timestamps": [0.1, 0.5], "durations": [0.3, 0.4],
    })
    try:
        result = manager.transcribe_chunk_detailed(np.ones(16_000, dtype=np.float32) * 0.1)
        assert result.tokens == ("▁hello", "▁world") or list(result.tokens) == ["▁hello", "▁world"]
        assert list(result.timestamps) == pytest.approx([0.1, 0.5])
    finally:
        manager.shutdown()


def test_parent_asks_for_text_only_finals_without_word_times(tmp_path):
    manager = _manager(tmp_path, {"text": "hello world"})
    try:
        assert manager.transcribe_chunk(np.ones(16_000, dtype=np.float32) * 0.1) == "hello world"
        manager.transcribe_chunk_detailed(np.ones(16_000, dtype=np.float32) * 0.1)
        operations = [call[0] for call in manager._supervisor.audio_calls]
        assert operations == ["transcribe", "transcribe_chunk"]
    finally:
        manager.shutdown()


def test_single_window_audio_skips_the_timed_path():
    from whisperstream.chunking import transcribe_waveform

    manager = MagicMock(capabilities=Cohere2Manager.capabilities)
    manager.transcribe_chunk.return_value = "hello"
    assert transcribe_waveform(manager, np.zeros(16_000 * 5, dtype=np.float32), 16_000) == "hello"
    manager.transcribe_chunk_detailed.assert_not_called()
    manager.transcribe_chunk.reset_mock()
    manager.transcribe_chunk_detailed.return_value = DetailedTranscriptionResult(text="")
    transcribe_waveform(manager, np.zeros(16_000 * 30, dtype=np.float32), 16_000)
    assert manager.transcribe_chunk_detailed.call_count == 2
    manager.transcribe_chunk.assert_not_called()


def test_parent_drops_timings_that_end_past_the_window(tmp_path):
    manager = _manager(tmp_path, {
        "text": "hello world", "tokens": ["▁hello", "▁world"],
        "timestamps": [0.1, 0.5], "durations": [0.3, 0.9],
    })
    try:
        result = manager.transcribe_chunk_detailed(np.ones(16_000, dtype=np.float32) * 0.1)
        assert result.text == "hello world" and result.tokens is None
    finally:
        manager.shutdown()


# -------------------------------------------------------------- meetings


def test_meetings_use_cohere_word_times_instead_of_even_spacing():
    result = DetailedTranscriptionResult(
        text="hello there world",
        tokens=("▁hello", "▁there", "▁world"),
        timestamps=(1.0, 1.5, 15.0),
        durations=(0.4, 0.3, 0.5),
    )
    words = timed_words_from_result(result, window_start=40.0, window_duration=20.0, channel="computer")
    assert [(w.text, w.start, w.end) for w in words] == [
        ("hello", 41.0, pytest.approx(41.4)),
        ("there", 41.5, pytest.approx(41.8)),
        ("world", 55.0, pytest.approx(55.5)),
    ]


# ------------------------------------------------- real export (opt-in)

_REAL_DIR = os.environ.get("WHISPERSTREAM_COHERE2_NANO_DIR")


@pytest.mark.skipif(not _REAL_DIR, reason="set WHISPERSTREAM_COHERE2_NANO_DIR to an exported Nano folder")
def test_real_export_returns_valid_word_timings():
    from tests._speech_fixture import speech_audio
    from whisperstream.cohere2_onnx import Cohere2Recognizer

    recognizer = Cohere2Recognizer(Path(_REAL_DIR), threads=2)
    if not recognizer.supports_word_times:
        pytest.skip("this export has no alignment heads")
    audio, _ = speech_audio()
    text, words = recognizer.transcribe_timed(audio, language="en", mode="clean", align=True)
    assert text and words is not None
    timed = ca.timed_tokens(words, audio.size / 16_000)
    assert timed is not None
    assert _parent_accepts(*timed, text, audio.size / 16_000)
    assert sum(span is not None for span in words.times) >= len(words.words) * 0.9


def test_last_word_ending_on_the_final_frame_stays_inside_the_window():
    duration = 19_200 / 16_000
    words = ca.WordTimes(words=("a", "b"), times=((0.0, 0.1), (0.12, duration)), refined=True)
    tokens, starts, durations = ca.timed_tokens(words, duration)
    assert _parent_accepts(tokens, starts, durations, "a b", duration)
    rejected = 0
    for frames in range(10, 2001):
        duration = frames * 160 / 16_000
        for start_frame in range(frames):
            start = start_frame * 0.01
            words = ca.WordTimes(words=("w",), times=((start, frames * 0.01),), refined=True)
            timed = ca.timed_tokens(words, duration)
            if timed is None or not _parent_accepts(*timed, "w", duration):
                rejected += 1
    assert rejected == 0


@pytest.mark.parametrize("text,language,expected", [
    ("hello", "en", True), ("hello", None, True), ("\u4f60\u597d\u4e16\u754c", None, False),
    ("hello", "ja", False), ("hello", "zh", False),
])
def test_can_align(text, language, expected):
    assert ca.can_align(text, language) is expected
