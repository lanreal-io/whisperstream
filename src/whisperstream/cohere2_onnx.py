"""Cohere Transcribe 2 inference over the Lanreal ONNX export.

Imported only by the supervised STT worker child (``stt_worker_cohere2``).
The graph contract is owned by ``scripts/export_cohere_transcribe_onnx.py``:

* ``preprocessor.onnx``: ``waveform (1, L)`` -> ``features``, ``feature_length``
* ``encoder.int8.onnx``: features -> stacked cross-attention ``cross_k``,
  ``cross_v`` and the padding ``cross_bias``
* ``decoder.int8.onnx``: one step with a stacked self-attention KV cache,
  returning last-position logits
* ``tokens.txt``: ``<piece> <id>`` per line (byte-fallback BPE)

Decoding is greedy with a duration-scaled token cap and a repetition guard,
so a degenerate loop on noise cannot run to the cap.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np

SAMPLE_RATE = 16_000
TRANSCRIPT_MODES = ("clean", "verbatim")
# Hard ceiling per decode. Production audio arrives in 20 s windows.
MAX_NEW_TOKENS = 448
# Generous speech-rate allowance: normal dictation is about 5 tokens/second.
_TOKENS_PER_SECOND = 12
_TOKEN_FLOOR = 32
# A tail pattern of up to this many tokens repeated this many times ends decoding.
_REPEAT_MAX_PATTERN = 12
_REPEAT_COUNT = 4

REQUIRED_FILES = (
    "preprocessor.onnx",
    "encoder.int8.onnx",
    "decoder.int8.onnx",
    "tokens.txt",
)


def token_budget(samples: int, sample_rate: int = SAMPLE_RATE) -> int:
    """Return the decode cap for one utterance of ``samples`` audio samples."""
    seconds = max(0.0, samples / float(sample_rate))
    return min(MAX_NEW_TOKENS, _TOKEN_FLOOR + math.ceil(seconds * _TOKENS_PER_SECOND))


def repetition_cut(tokens: list[int]) -> int | None:
    """Return the length to keep when ``tokens`` ends in a degenerate loop.

    A loop is a pattern of 1 to 12 tokens repeated at least four times in a
    row at the end. The first occurrence is kept; ``None`` means no loop.
    """
    n = len(tokens)
    for size in range(1, _REPEAT_MAX_PATTERN + 1):
        span = size * _REPEAT_COUNT
        if n < span:
            break
        pattern = tokens[n - size:]
        if all(tokens[n - size * (k + 1): n - size * k] == pattern for k in range(1, _REPEAT_COUNT)):
            return n - size * (_REPEAT_COUNT - 1)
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

    def prompt(self, mode: str, language: str) -> list[int]:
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
                f"<|{language}|>",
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

    def transcribe(self, waveform: np.ndarray, *, language: str, mode: str) -> str:
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        audio = np.ascontiguousarray(waveform, dtype=np.float32).reshape(-1)
        prompt = self.vocab.prompt(mode, language)
        # The preprocessor normalizes per utterance and needs at least two frames.
        if audio.size < 2 * 160:
            return ""
        features, length = self._pre.run(None, {"waveform": audio[None]})
        cross_k, cross_v, cross_bias = self._enc.run(
            None, {"features": features, "feature_length": length}
        )
        past_k = past_v = self._empty_kv
        step = prompt
        out: list[int] = []
        for _ in range(token_budget(audio.size)):
            logits, past_k, past_v = self._dec.run(
                None,
                {
                    "input_ids": np.asarray([step], dtype=np.int64),
                    "past_k": past_k,
                    "past_v": past_v,
                    "cross_k": cross_k,
                    "cross_v": cross_v,
                    "cross_bias": cross_bias,
                },
            )
            token = int(logits[0].argmax())
            if token == self._eot:
                break
            out.append(token)
            cut = repetition_cut(out)
            if cut is not None:
                del out[cut:]
                break
            step = [token]
        return self.vocab.decode(out)


__all__ = [
    "Cohere2Recognizer",
    "MAX_NEW_TOKENS",
    "REQUIRED_FILES",
    "TRANSCRIPT_MODES",
    "Vocabulary",
    "repetition_cut",
    "token_budget",
]
