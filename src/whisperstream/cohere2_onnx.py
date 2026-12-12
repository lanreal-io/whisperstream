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
too; when a decode runs out of budget without the end token, its repeated tail
is collapsed to one copy. Decodes that end normally are never changed.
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
# A decode that exhausts its budget without the end token has looped. Its tail
# run of one short pattern repeated at least this many times is collapsed to
# one copy, as Qwen3-ASR's detect_and_fix_repetitions does (threshold 20).
# Decodes that end normally are never touched.
_REPEAT_MAX_PATTERN = 12
_LOOP_MIN_REPEATS = 20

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


def collapse_loop(tokens: list[int]) -> int | None:
    """Return the length to keep when ``tokens`` ends in a repeated run.

    Looks for a 1 to 12 token pattern repeated at least 20 times in a row at
    the end and keeps one copy of it; ``None`` means no such run. Only applied
    to decodes that hit the token budget without the end token. The budget can
    stop the last copy partway, so the run is measured back from the end one
    token at a time and the kept copy starts where the run starts.
    """
    n = len(tokens)
    for size in range(1, _REPEAT_MAX_PATTERN + 1):
        if n < size * _LOOP_MIN_REPEATS:
            break
        start = n - size
        while start > 0 and tokens[start - 1] == tokens[start - 1 + size]:
            start -= 1
        if (n - start) // size >= _LOOP_MIN_REPEATS:
            return start + size
    return None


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
            step = [token]
        else:
            cut = collapse_loop(out)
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
    "collapse_loop",
    "token_budget",
]
