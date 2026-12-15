"""Cohere Transcribe 2 inference over the Lanreal ONNX export.

Imported only by the supervised STT worker child (``stt_worker_cohere2``).
The graph contract is owned by ``scripts/export_cohere_transcribe_onnx.py``:

* ``preprocessor.onnx``: ``waveform (1, L)`` -> ``features``, ``feature_length``
* ``encoder.int8.onnx``: features -> stacked cross-attention ``cross_k``,
  ``cross_v`` and the padding ``cross_bias``
* ``decoder.int8.onnx``: one step with a stacked self-attention KV cache,
  returning last-position logits
* ``tokens.txt``: ``<piece> <id>`` per line (byte-fallback BPE)
* optional ``alignment_head.onnx`` and ``alignment_tokenizer.json``, with an
  encoder that also returns ``ctc_states`` and ``boundary_states``: word times
  (see ``cohere2_alignment``)

Decoding is greedy, as in the reference, with a duration-scaled token cap. Nano
loops on some fast repeated words (a spoken card number) in the FP32 reference
too. A repetition guard ported from transcribe.cpp stops a decode as soon as a
block repeats enough times at the tail and keeps one copy, whether or not the
model would have ended it later; a decode that reaches the cap has its
repeating tail trimmed to one copy at a lower bar (see ``loop_cut``).
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from .cohere2_alignment import NO_SPACE_LANGUAGES

if TYPE_CHECKING:
    from .cohere2_alignment import WordTimes

SAMPLE_RATE = 16_000
TRANSCRIPT_MODES = ("clean", "verbatim")
# Hard ceiling per decode. Production audio arrives in 20 s windows.
MAX_NEW_TOKENS = 448
# Generous speech-rate allowance: normal dictation is about 5 tokens/second.
_TOKENS_PER_SECOND = 12
_TOKEN_FLOOR = 32
# Repetition guard, ported from transcribe.cpp (MIT, handy-computer/transcribe.cpp
# src/transcribe-repetition-guard.h, release 0.6.0). Greedy decoding cannot
# leave a phrase whose likeliest continuation is itself. A block of tokens
# repeating at the tail is a loop once it has enough copies: a block needs
# ``copies`` copies spanning at least ``min_tokens`` tokens, but once that span
# passes ``max_tokens`` it only has to cover ``max_tokens`` in at least
# ``min_copies`` copies. Short blocks need many copies (a one-token block
# needs 64), so emphatic and dictated repeats survive.
# Fields: (max_block, copies, min_tokens, max_tokens, min_copies).
# Checked after every token: stopping early drops whatever the audio said after
# the loop, so it needs strong evidence.
_STOP_BAR = (128, 8, 64, 192, 4)
# Applied once when a decode exhausts its budget without the end token: the
# decode has failed anyway, so dropping a repeating tail needs less evidence.
_BUDGET_TRIM_BAR = (256, 3, 32, 256 * 3, 3)

REQUIRED_FILES = (
    "preprocessor.onnx",
    "encoder.int8.onnx",
    "decoder.int8.onnx",
    "tokens.txt",
)
# Optional: word times need these and an encoder with the head states.
ALIGNMENT_FILES = ("alignment_head.onnx", "alignment_tokenizer.json")


def token_budget(samples: int, sample_rate: int = SAMPLE_RATE) -> int:
    """Return the decode cap for one utterance of ``samples`` audio samples."""
    seconds = max(0.0, samples / float(sample_rate))
    return min(MAX_NEW_TOKENS, _TOKEN_FLOOR + math.ceil(seconds * _TOKENS_PER_SECOND))


def _copies_needed(bar: tuple[int, int, int, int, int], block: int) -> int:
    _, copies, min_tokens, max_tokens, min_copies = bar
    span = min(max(copies * block, min_tokens), max_tokens)
    return max(min_copies, -(-span // block))


def repeating_tail_block(tokens: list[int], n: int, bar: tuple[int, int, int, int, int] = _STOP_BAR) -> int:
    """Length of the block repeating at the end of ``tokens[:n]`` under ``bar``, or 0."""
    for block in range(1, bar[0] + 1):
        span = block * _copies_needed(bar, block)
        if span > n:
            continue
        if all(tokens[i] == tokens[i - block] for i in range(n - 1, n - span + block - 1, -1)):
            return block
    return 0


def trim_repeating_tail(tokens: list[int], n: int, block: int) -> int:
    """Length of ``tokens[:n]`` keeping exactly one copy of the repeating tail block.

    The run is measured back one token at a time, so when the budget cut the
    last copy partway the fragment goes too. Upstream steps back in whole
    blocks and keeps that fragment; at a stop-bar cut (a whole number of
    copies) both give the same length.
    """
    start = n - block
    while start > 0 and tokens[start - 1] == tokens[start - 1 + block]:
        start -= 1
    return start + block


def repetition_stop(tokens: list[int]) -> int | None:
    """After a token is appended: the length to keep if the decode is looping, else ``None``."""
    block = repeating_tail_block(tokens, len(tokens))
    return trim_repeating_tail(tokens, len(tokens), block) if block else None


def budget_trim(tokens: list[int]) -> int | None:
    """At a budget stop: the length to keep if the tail repeats, else ``None``."""
    block = repeating_tail_block(tokens, len(tokens), _BUDGET_TRIM_BAR)
    return trim_repeating_tail(tokens, len(tokens), block) if block else None


def loop_cut(tokens: list[int], capped: bool) -> int | None:
    """Where the guard cuts a finished token sequence, or ``None`` to keep it all.

    Replays the guard over a decode that has already run: the first prefix at
    which the stop rule fires, else the budget trim when ``capped``. Equals
    what ``_decode_tokens`` keeps for the same greedy output; the Mac bridge
    applies the same function to FluidAudio's tokens.
    """
    for n in range(1, len(tokens) + 1):
        block = repeating_tail_block(tokens, n)
        if block:
            return trim_repeating_tail(tokens, n, block)
    return budget_trim(tokens) if capped else None


class Vocabulary:
    """Byte-fallback BPE detokenizer and special-token lookup."""

    def __init__(self, path: Path) -> None:
        pieces: dict[int, str] = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            piece, sep, idx = line.rpartition(" ")
            if not sep:
                continue
            pieces[int(idx)] = piece
        if not pieces:
            raise ValueError("tokens.txt is empty")
        self._pieces = pieces
        self._ids = {piece: idx for idx, piece in pieces.items()}

    def id(self, piece: str) -> int:
        try:
            return self._ids[piece]
        except KeyError as exc:
            raise ValueError(f"tokens.txt has no {piece!r} token") from exc

    def prompt(self, mode: str, language: str | None) -> list[int]:
        """The decoder prompt; ``language=None`` lets the model detect it (``<|unklang|>``)."""
        if mode not in TRANSCRIPT_MODES:
            raise ValueError("transcript mode must be 'clean' or 'verbatim'")
        return [
            self.id(piece)
            for piece in (
                "▁",
                "<|startofcontext|>",
                "<|startoftranscript|>",
                "<|pnc|>",
                f"<|{mode}|>",
                "<|unklang|>" if language is None else f"<|{language}|>",
            )
        ]

    def decode(self, tokens: list[int]) -> str:
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        data = bytearray()
        for token in tokens:
            piece = self._pieces.get(token, "")
            if len(piece) == 6 and piece.startswith("<0x") and piece.endswith(">"):
                data.append(int(piece[3:5], 16))
            elif piece and not (piece.startswith("<|") or piece in ("<unk>", "<pad>", "<s>", "</s>")):
                data += piece.replace("▁", " ").encode("utf-8")
        return data.decode("utf-8", errors="replace").strip()


class Cohere2Recognizer:
    """Owns the three ONNX sessions for one loaded Transcribe 2 artifact."""

    def __init__(self, model_dir: Path, *, threads: int) -> None:
        import onnxruntime as ort

        missing = [name for name in REQUIRED_FILES if not (model_dir / name).is_file()]
        if missing:
            from .stt_errors import ModelNotPreparedError

            raise ModelNotPreparedError(f"Cohere Transcribe 2 model file not found: {model_dir / missing[0]}")

        def session(name: str) -> Any:
            options = ort.SessionOptions()
            options.intra_op_num_threads = threads
            options.inter_op_num_threads = 1
            options.log_severity_level = 3
            # Transcribe 2's INT8 weights overflow ORT's 16-bit kernel on x64 CPUs
            # without VNNI, which collapses transcripts to a word or two. This
            # option makes ORT use its exact (slower) kernel there. Up to ORT 1.24
            # it is a no-op on VNNI CPUs; from 1.25 it slows them too, so
            # pyproject.toml caps onnxruntime.
            options.add_session_config_entry("session.x64quantprecision", "1")
            return ort.InferenceSession(
                str(model_dir / name), options, providers=["CPUExecutionProvider"]
            )

        self._pre = session("preprocessor.onnx")
        self._enc = session("encoder.int8.onnx")
        self._dec = session("decoder.int8.onnx")
        self.vocab = Vocabulary(model_dir / "tokens.txt")
        self._eot = self.vocab.id("<|endoftext|>")
        past = self._dec.get_inputs()[1].shape  # (layers, 1, kv_heads, past, head_dim)
        self._empty_kv = np.zeros((past[0], 1, past[2], 0, past[4]), dtype=np.float32)
        # Word alignment needs the alignment-capable export: an encoder that
        # also returns the heads' block states, the FP32 head graph and the CTC
        # vocabulary. Older exports transcribe without word times.
        self._align = None
        self._labeler = None
        encoder_outputs = {output.name for output in self._enc.get_outputs()}
        if (
            {"ctc_states", "boundary_states"} <= encoder_outputs
            and all((model_dir / name).is_file() for name in ALIGNMENT_FILES)
        ):
            from .cohere2_alignment import CtcLabeler

            self._align = session("alignment_head.onnx")
            self._labeler = CtcLabeler(model_dir / "alignment_tokenizer.json")

    @property
    def supports_word_times(self) -> bool:
        return self._align is not None

    def transcribe(self, waveform: np.ndarray, *, language: str | None, mode: str) -> str:
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        return self.transcribe_timed(waveform, language=language, mode=mode, align=False)[0]

    def transcribe_timed(
        self, waveform: np.ndarray, *, language: str | None, mode: str, align: bool
    ) -> tuple[str, WordTimes | None]:
        """Text, plus word times when ``align`` and the export supports them."""
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        audio = np.ascontiguousarray(waveform, dtype=np.float32).reshape(-1)
        prompt = self.vocab.prompt(mode, language)
        # The preprocessor normalizes per utterance and needs at least two frames.
        if audio.size < 2 * 160:
            return "", None
        features, length = self._pre.run(None, {"waveform": audio[None]})
        # Explicit ja/zh are never aligned, so skip their encoder states too.
        aligning = align and self._align is not None and language not in NO_SPACE_LANGUAGES
        names = ["cross_k", "cross_v", "cross_bias"]
        if aligning:
            names += ["ctc_states", "boundary_states"]
        encoded = dict(zip(names, self._enc.run(names, {"features": features, "feature_length": length})))
        text = self.vocab.decode(self._decode_tokens(encoded, prompt, audio.size))
        if not aligning or not text:
            return text, None
        return text, self._word_times(text, encoded, features, length, language)

    def _decode_tokens(self, encoded: dict[str, np.ndarray], prompt: list[int], samples: int) -> list[int]:
        """Greedy decode of the transcript's token ids, without the end token."""
        past_k = past_v = self._empty_kv
        step = prompt
        out: list[int] = []
        for _ in range(token_budget(samples)):
            logits, past_k, past_v = self._dec.run(
                None,
                {
                    "input_ids": np.asarray([step], dtype=np.int64),
                    "past_k": past_k,
                    "past_v": past_v,
                    "cross_k": encoded["cross_k"],
                    "cross_v": encoded["cross_v"],
                    "cross_bias": encoded["cross_bias"],
                },
            )
            token = int(logits[0].argmax())
            if token == self._eot:
                break
            out.append(token)
            cut = repetition_stop(out)
            if cut is not None:
                del out[cut:]
                break
            step = [token]
        else:
            cut = budget_trim(out)
            if cut is not None:
                del out[cut:]
        return out

    def _word_times(
        self,
        text: str,
        encoded: dict[str, np.ndarray],
        features: np.ndarray,
        length: np.ndarray,
        language: str | None,
    ) -> WordTimes | None:
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        from .cohere2_alignment import align_words, can_align

        assert self._align is not None and self._labeler is not None
        if not can_align(text, language):
            return None
        ctc_log_probs, boundary_scores = self._align.run(
            None,
            {
                "ctc_states": encoded["ctc_states"],
                "boundary_states": encoded["boundary_states"],
                "features": features,
                "feature_length": length,
            },
        )
        return align_words(
            text, ctc_log_probs[0], boundary_scores[0], int(length[0]), self._labeler, language
        )


__all__ = [
    "ALIGNMENT_FILES",
    "Cohere2Recognizer",
    "MAX_NEW_TOKENS",
    "REQUIRED_FILES",
    "TRANSCRIPT_MODES",
    "Vocabulary",
    "loop_cut",
    "token_budget",
]
