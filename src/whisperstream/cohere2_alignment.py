"""Word times for Cohere Transcribe 2 from the export's alignment heads.

Imported only by the supervised STT worker child. The export
(``scripts/export_cohere_transcribe_onnx.py``) ships ``alignment_head.onnx``,
whose outputs are the word timestamp (CTC) head's log-probabilities over the
encoder's 80 ms frames and the word boundary head's log-sigmoid start and end
scores over the 10 ms spectrogram frames, plus ``alignment_tokenizer.json``,
the CTC head's vocabulary.

The method is ``CohereAsrV2Processor.align_word_timestamps`` from Hugging Face
transformers at commit 4d3c8dcf9064055d92f5ff36b6b5e25706cb79c0 (Apache-2.0,
Copyright 2026 Cohere and the HuggingFace Inc. team), adapted to NumPy
without PyTorch, torchaudio or tokenizers: each whitespace word of the decoded
transcript gets its CTC labels, the labels are force-aligned on the 80 ms
frames (CTC Viterbi, as ``torchaudio.functional.forced_align``), and the word
boundary head then moves each start and end to the best 10 ms frame near it.
Chinese and Japanese, which upstream times token by token, are not aligned;
with the language detected (``language=None``) a transcript mostly in Chinese
characters or kana is treated the same way, as upstream does.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import numpy as np

HOP_SECONDS = 0.01  # spectrogram frame
SUBSAMPLING_FACTOR = 8  # spectrogram frames per CTC frame
# CohereAsrV2Processor defaults (processor_config.json at both pinned revisions).
BOUNDARY_WINDOW_FRAMES = 48
BOUNDARY_PENALTY = 0.05
BOUNDARY_MIN_DURATION_FRAMES = 6
NO_SPACE_LANGUAGES = frozenset({"ja", "zh"})
WORD_START = "▁"

_WHITESPACE = re.compile(r"[\s\x1c-\x1f]+")


def _is_chinese_or_japanese_char(char: str) -> bool:
    """Chinese characters or Japanese kana (upstream ``_is_chinese_or_japanese_char``)."""
    codepoint = ord(char)
    return (
        (0x4E00 <= codepoint <= 0x9FFF)
        or (0x3400 <= codepoint <= 0x4DBF)
        or (0x20000 <= codepoint <= 0x2A6DF)
        or (0x2A700 <= codepoint <= 0x2B73F)
        or (0x2B740 <= codepoint <= 0x2B81F)
        or (0x2B820 <= codepoint <= 0x2CEAF)
        or (0xF900 <= codepoint <= 0xFAFF)
        or (0x2F800 <= codepoint <= 0x2FA1F)
        or (0x3040 <= codepoint <= 0x30FF)
        or (0x31F0 <= codepoint <= 0x31FF)
        or (0xFF66 <= codepoint <= 0xFF9F)
    )


def _is_chinese_or_japanese_script(text: str) -> bool:
    """Whether most letters are Chinese characters or kana (upstream's rule when the language is detected)."""
    letters = [char for char in text if unicodedata.category(char).startswith("L")]
    return 2 * sum(_is_chinese_or_japanese_char(char) for char in letters) > len(letters)


def _is_number(char: str) -> bool:
    return unicodedata.category(char) in ("Nd", "No")


def _normalize(word: str) -> str:
    """The alignment tokenizer's normalizer, after the processor's NFKC and casefold.

    The tokenizer's sentencepiece charsmap step is omitted. After NFKC and
    casefold it changes almost nothing: against tokenizers, labels differ for
    42 of about 297,000 test strings, all polytonic Greek, rare Latin letters
    with a ring or diaeresis, and codepoints newer than Python's Unicode
    tables. A differing label changes one word's labels, not the alignment.
    """
    text = _WHITESPACE.sub(" ", word)
    chars = list(text)
    last = len(chars) - 1
    for i, char in enumerate(chars):
        # Arabic decimal separator between digits becomes a decimal point.
        if char == "٫" and 0 < i < last and _is_number(text[i - 1]) and _is_number(text[i + 1]):
            chars[i] = "."
    kept = []
    for i, char in enumerate(chars):
        if char == ".":
            # A decimal point survives only between digits.
            if 0 < i < last and _is_number(chars[i - 1]) and _is_number(chars[i + 1]):
                kept.append(char)
        elif unicodedata.category(char)[0] not in "CPS":
            kept.append(char)
    stripped = "".join(kept).strip()
    return WORD_START + stripped.replace(" ", WORD_START)


class CtcLabeler:
    """Byte-fallback BPE over the alignment tokenizer's vocabulary and merges."""

    def __init__(self, tokenizer_json: Path) -> None:
        data = json.loads(tokenizer_json.read_text(encoding="utf-8"))
        model = data["model"]
        if model.get("type") != "BPE" or not model.get("byte_fallback"):
            raise ValueError("alignment tokenizer must be a byte-fallback BPE")
        vocab: dict[str, int] = model["vocab"]
        self._vocab = vocab
        self._unk = vocab[model.get("unk_token") or "<unk>"]
        self.blank = vocab[WORD_START]
        # Ids have gaps (the vocabulary's JSON repeats some pieces), so the CTC
        # head's class count is the highest id plus one, not the entry count.
        self.num_classes = max(vocab.values()) + 1
        merges: dict[tuple[int, int], tuple[int, int]] = {}
        for rank, merge in enumerate(model["merges"]):
            left, right = merge if isinstance(merge, list) else merge.split(" ", 1)
            merged = vocab.get(left + right)
            if left in vocab and right in vocab and merged is not None:
                merges.setdefault((vocab[left], vocab[right]), (rank, merged))
        self._merges = merges
        self._bytes = [vocab.get(f"<0x{b:02X}>") for b in range(256)]
        self._cache: dict[str, tuple[int, ...]] = {}

    def labels(self, word: str) -> tuple[int, ...]:
        """The CTC labels of one word (none for punctuation only)."""
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        key = unicodedata.normalize("NFKC", word).casefold()
        cached = self._cache.get(key)
        if cached is None:
            cached = tuple(t for t in self._bpe(_normalize(key)) if t != self.blank)
            if len(self._cache) < 4096:
                self._cache[key] = cached
        return cached

    def _bpe(self, text: str) -> list[int]:
        ids: list[int] = []
        pending_unk = False
        for char in text:
            idx = self._vocab.get(char)
            if idx is not None:
                ids.append(idx)
                pending_unk = False
                continue
            fallback = [self._bytes[b] for b in char.encode("utf-8")]
            if all(b is not None for b in fallback):
                ids.extend(b for b in fallback if b is not None)
                pending_unk = False
            elif not pending_unk:  # fuse_unk
                ids.append(self._unk)
                pending_unk = True
        while len(ids) > 1:
            best = None
            for i in range(len(ids) - 1):
                merge = self._merges.get((ids[i], ids[i + 1]))
                if merge is not None and (best is None or merge[0] < best[0]):
                    best = (merge[0], i, merge[1])
            if best is None:
                break
            _, i, merged = best
            ids[i: i + 2] = [merged]
        return ids


def forced_align(log_probs: np.ndarray, labels: list[int], blank: int) -> np.ndarray:
    """CTC Viterbi alignment of ``labels`` on ``log_probs`` (frames, classes).

    Returns each frame's label (or ``blank``), with torchaudio's tie-breaking:
    staying in a state wins ties, then the previous state.
    """
    num_frames = log_probs.shape[0]
    states = np.full(2 * len(labels) + 1, blank, dtype=np.int64)
    states[1::2] = labels
    size = states.size
    can_skip = np.zeros(size, dtype=bool)
    can_skip[2:] = (states[2:] != blank) & (states[2:] != states[:-2])
    emit = log_probs[:, states]
    neg = -np.inf
    alpha = np.full(size, neg)
    alpha[0] = emit[0, 0]
    if size > 1:
        alpha[1] = emit[0, 1]
    back = np.zeros((num_frames, size), dtype=np.int8)
    for t in range(1, num_frames):
        stay = alpha
        step = np.concatenate(([neg], alpha[:-1]))
        skip = np.where(can_skip, np.concatenate(([neg, neg], alpha[:-2])), neg)
        best = stay.copy()
        choice = np.zeros(size, dtype=np.int8)
        take = step > best
        best = np.where(take, step, best)
        choice[take] = 1
        take = skip > best
        best = np.where(take, skip, best)
        choice[take] = 2
        alpha = best + emit[t]
        back[t] = choice
    state = size - 1 if size == 1 or alpha[size - 1] > alpha[size - 2] else size - 2
    path = np.empty(num_frames, dtype=np.int64)
    for t in range(num_frames - 1, -1, -1):
        path[t] = states[state]
        state -= int(back[t, state])
    return path


def label_spans(frame_labels: np.ndarray, blank: int) -> list[tuple[int, int]]:
    """``(start, end)`` frames of each run of one non-blank label, as torchaudio ``merge_tokens``."""
    spans = []
    start = 0
    for t in range(1, frame_labels.size + 1):
        if t == frame_labels.size or frame_labels[t] != frame_labels[start]:
            if frame_labels[start] != blank:
                spans.append((start, t))
            start = t
    return spans


def place_word_boundaries(
    start_scores: np.ndarray,
    end_scores: np.ndarray,
    anchors: list[tuple[float, float]],
    window: float,
    penalty: float,
    min_duration: int,
) -> list[tuple[int, int]] | None:
    """Place every word's start and end near its anchors (transformers ``_place_word_boundaries``).

    Maximizes the boundary scores minus ``penalty`` per frame away from the
    anchors, with ``start_1 < end_1 <= start_2 < ...``, each word at least
    ``min_duration`` frames long and each boundary within ``window`` frames of
    its anchor. ``None`` when no placement satisfies the constraints.
    """
    if not anchors:
        return []
    num_positions = len(start_scores)
    unreachable = -1e18
    previous_start = 0
    previous_values = previous_best = previous_best_index = None
    backpointers: list[tuple[int, np.ndarray] | None] = []
    for boundary in range(2 * len(anchors)):
        anchor = anchors[boundary // 2][boundary % 2]
        low = int(max(0, math.floor(anchor - window)))
        high = int(min(num_positions - 1, math.ceil(anchor + window)))
        if low > high:
            return None
        positions = np.arange(low, high + 1)
        scores = (start_scores if boundary % 2 == 0 else end_scores)[low: high + 1] - penalty * np.abs(
            positions - anchor
        )
        if previous_values is None:
            values = scores
            backpointers.append(None)
        else:
            gap = min_duration if boundary % 2 == 1 else 0
            latest = np.minimum(positions - gap, previous_start + len(previous_values) - 1) - previous_start
            reachable = latest >= 0
            latest = np.clip(latest, 0, None)
            best = np.where(reachable, previous_best[latest], unreachable)
            values = np.where(best > unreachable / 2, scores + best, unreachable)
            backpointers.append((previous_start, np.where(reachable, previous_best_index[latest], 0)))
        if values.max() < unreachable / 2:
            return None
        previous_start, previous_values = low, values
        previous_best = np.maximum.accumulate(values)
        indices = np.arange(len(values))
        # Among equal running maxima, the latest position.
        previous_best_index = np.maximum.accumulate(np.where(values >= previous_best, indices, 0))

    position = previous_start + int(np.argmax(previous_values))
    path = [position]
    window_start = previous_start
    for boundary in range(2 * len(anchors) - 1, 0, -1):
        entry = backpointers[boundary]
        assert entry is not None
        start, index = entry
        position = start + int(index[position - window_start])
        window_start = start
        path.append(position)
    path.reverse()
    return [(path[2 * word], path[2 * word + 1]) for word in range(len(anchors))]


@dataclass(frozen=True, slots=True)
class WordTimes:
    """Per whitespace word of the text: ``(start, end)`` seconds, or ``None`` if untimed."""

    words: tuple[str, ...]
    times: tuple[tuple[float, float] | None, ...]
    refined: bool  # False when the boundary head's placement was infeasible


def can_align(text: str, language: str | None) -> bool:
    """False for languages written without spaces (ja/zh, or detected CJK text).

    The reference times those token by token, which this port does not do.
    """
    # ============================================================================
    # TRANSCRIPT DATA - DO NOT LOG
    # ============================================================================
    if language is None:
        return not _is_chinese_or_japanese_script(text)
    return language not in NO_SPACE_LANGUAGES


def align_words(
    text: str,
    ctc_log_probs: np.ndarray,
    boundary_scores: np.ndarray,
    feature_length: int,
    labeler: CtcLabeler,
    language: str | None,
) -> WordTimes | None:
    """Time each whitespace word of ``text``; ``None`` when it cannot be aligned."""
    # ============================================================================
    # TRANSCRIPT DATA - DO NOT LOG
    # MAKE SURE you do not log transcript data anywhere. If you add a new function
    # that receives, returns, or passes transcript text, COPY this banner to it.
    # ============================================================================
    if not can_align(text, language) or feature_length <= 0:
        return None
    words = tuple(text.split())
    word_labels = [labeler.labels(word) for word in words]
    labels = [label for group in word_labels for label in group]
    if not labels:
        return None
    num_frames = min(-(-feature_length // SUBSAMPLING_FACTOR), ctc_log_probs.shape[0])
    repeats = sum(a == b for a, b in zip(labels, labels[1:]))
    split = next((parts for parts in (1, 2) if num_frames * parts >= len(labels) + repeats), None)
    if split is None:
        return None
    log_probs = np.asarray(ctc_log_probs[:num_frames], dtype=np.float32)
    if log_probs.shape[1] != labeler.num_classes:
        return None
    if split > 1:
        log_probs = np.repeat(log_probs, split, axis=0)
    spans = label_spans(forced_align(log_probs, labels, labeler.blank), labeler.blank)
    if len(spans) != len(labels):
        return None
    step = SUBSAMPLING_FACTOR // split
    spans_iter = iter(spans)
    anchors: list[tuple[int, int]] = []
    timed_index: list[int] = []
    for index, group in enumerate(word_labels):
        if not group:
            continue
        first = last = next(spans_iter)
        for _ in group[1:]:
            last = next(spans_iter)
        anchors.append((first[0] * step, min(last[1] * step, feature_length)))
        timed_index.append(index)

    scores = np.asarray(boundary_scores[:feature_length], dtype=np.float64)
    placed = None
    if scores.ndim == 2 and scores.shape[0] == feature_length and scores.shape[1] == 2:
        scores = np.concatenate([scores, scores[-1:]])
        placed = place_word_boundaries(
            scores[:, 0], scores[:, 1], [(float(a), float(b)) for a, b in anchors],
            window=BOUNDARY_WINDOW_FRAMES, penalty=BOUNDARY_PENALTY,
            min_duration=BOUNDARY_MIN_DURATION_FRAMES,
        )
    frames = placed if placed is not None else anchors
    times: list[tuple[float, float] | None] = [None] * len(words)
    for index, (start, end) in zip(timed_index, frames):
        times[index] = (start * HOP_SECONDS, end * HOP_SECONDS)
    return WordTimes(words=words, times=tuple(times), refined=placed is not None)


__all__ = [
    "CtcLabeler",
    "WordTimes",
    "align_words",
    "forced_align",
    "label_spans",
    "place_word_boundaries",
]


def timed_tokens(
    word_times: WordTimes, duration: float
) -> tuple[list[str], list[float], list[float]] | None:
    """Parakeet's timed-token shape: one ``▁word`` token per whitespace word.

    ``tokens`` rejoin to the text, ``timestamps`` are starts and ``durations``
    lengths, in seconds from the window start. Starts never decrease and every
    word ends inside the window. A word with no CTC labels (punctuation alone)
    gets zero length at the previous word's end. The Mac worker emits the same
    shape from FluidAudio's aligner.
    """
    # ============================================================================
    # TRANSCRIPT DATA - DO NOT LOG
    # MAKE SURE you do not log transcript data anywhere. If you add a new function
    # that receives, returns, or passes transcript text, COPY this banner to it.
    # ============================================================================
    if not word_times.words or not math.isfinite(duration) or duration <= 0:
        return None
    latest = max(0.0, duration - 0.001)
    tokens: list[str] = []
    starts: list[float] = []
    lengths: list[float] = []
    cursor = 0.0
    for word, span in zip(word_times.words, word_times.times, strict=True):
        if span is None:
            start = starts[-1] + lengths[-1] if starts else cursor
            start = max(cursor, min(start, latest))
            end = start
        else:
            start = max(cursor, min(span[0], latest))
            end = min(max(start, span[1]), duration)
        if not (math.isfinite(start) and math.isfinite(end)):
            return None
        length = end - start
        if start + length > duration:
            # The subtraction can round up by one ulp; the parent checks
            # start + length <= duration exactly.
            length = math.nextafter(length, 0.0)
        tokens.append(WORD_START + word)
        starts.append(start)
        lengths.append(length)
        cursor = start
    return tokens, starts, lengths
