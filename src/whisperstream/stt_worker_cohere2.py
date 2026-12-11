"""Cohere Transcribe 2 runtime, imported only by the supervised STT worker.

Pure onnxruntime: it never imports sherpa-onnx, so the Lanreal ONNX export runs
without the sherpa native closure. Previews are text-only, the language hint is
dynamic and there are no hotwords. ``transcribe_chunk`` decodes from an
alignment-capable export also carry Parakeet's word-timing fields (``tokens``,
``timestamps``, ``durations``), one ``▁word`` token per word; ``transcribe`` is
a text-only final decode (the parent sends it for audio with no seam).
"""

from __future__ import annotations

import gc
import os
from pathlib import Path
from typing import Any

import numpy as np

from .cohere2_alignment import timed_tokens
from .cohere2_onnx import TRANSCRIPT_MODES, Cohere2Recognizer
from .cohere2_manager import validated_cohere2_language
from .cohere_manager import COHERE_DEFAULT_THREADS
from .language_routing import COHERE2_ARTIFACTS, DETECT_LANGUAGE
from .stt_worker_protocol import (
    PROTOCOL_VERSION,
    SttWorkerProtocolMismatch,
    SttWorkerValidationError,
    ValidatedRequest,
    decode_audio_request,
)

_WARMUP_SAMPLES = 16_000
_SAMPLE_RATE = 16_000


class Cohere2WorkerRuntime:
    """Own one loaded Transcribe 2 artifact and every inference call."""

    engine_id = "cohere2"
    capabilities = {
        "preview": {"metadata": "text", "nonblocking_admission": True},
        "language_hint": {"dynamic_updates": True},
    }

    def __init__(self) -> None:
        self.loaded = False
        self.shutdown_requested = False
        self._recognizer: Cohere2Recognizer | None = None
        self._model_dir: Path | None = None
        self._threads: int | None = None
        self._language = "en"
        self._mode = "clean"

    def dispatch(self, request: ValidatedRequest, payload: bytes) -> tuple[dict[str, Any], bool]:
        if request.backend != self.engine_id:
            raise SttWorkerValidationError("worker backend is unavailable")
        operation = request.operation
        if operation == "hello":
            versions = request.body.get("supported_versions")
            if not isinstance(versions, list) or PROTOCOL_VERSION not in versions:
                raise SttWorkerProtocolMismatch("no mutually supported protocol version")
            return {
                "selected_version": PROTOCOL_VERSION,
                "worker_pid": os.getpid(),
                "engine_id": self.engine_id,
                "capabilities": self.capabilities,
                "limits": {"audio_dtype": "float32-le", "audio_rank": 1},
            }, False
        if operation == "load":
            self._apply_load_body(request.body)
            assert self._model_dir is not None
            self._recognizer = Cohere2Recognizer(
                self._model_dir, threads=self._threads or COHERE_DEFAULT_THREADS
            )
            self._warm()
            self.loaded = True
            return {"state": "ready", "loaded": True}, False
        if operation == "unload":
            self._recognizer = None
            self.loaded = False
            gc.collect()
            return {"state": "idle", "loaded": False}, False
        if operation == "health":
            return {
                "state": "ready" if self.loaded else "idle",
                "loaded": self.loaded,
                "engine_id": self.engine_id,
            }, False
        if operation in {"transcribe", "transcribe_chunk", "preview"}:
            waveform, sample_rate = decode_audio_request(request, payload)
            override = request.body.get("language_override")
            language = self._language if override is None else validated_cohere2_language(override)
            if operation == "preview":
                text, _ = self._decode(waveform, sample_rate=sample_rate, language=language, align=False)
                return {"text": text, "busy": False, "metadata": "text"}, False
            # "transcribe_chunk" asks for word times; "transcribe" is text only.
            return self._final_body(
                waveform,
                sample_rate=sample_rate,
                language=language,
                align=operation == "transcribe_chunk",
            ), False
        if operation == "set_language_hint":
            self._language = validated_cohere2_language(request.body.get("language"))
            return {"updated": True, "loaded": self.loaded}, False
        if operation == "shutdown":
            self._recognizer = None
            self.loaded = False
            self.shutdown_requested = True
            gc.collect()
            return {"state": "shutdown", "loaded": False}, True
        raise SttWorkerValidationError("unsupported worker operation")

    def _apply_load_body(self, body: dict[str, Any]) -> None:
        if body.get("model_name") not in COHERE2_ARTIFACTS:
            raise SttWorkerValidationError("Unknown Cohere Transcribe 2 model")
        model_dir = body.get("model_dir")
        if not isinstance(model_dir, str) or not model_dir:
            raise SttWorkerValidationError("model_dir must be a non-empty string")
        threads = body.get("threads")
        if threads is not None and (isinstance(threads, bool) or not isinstance(threads, int) or threads <= 0):
            raise SttWorkerValidationError("threads must be a positive integer or null")
        mode = body.get("transcript_mode")
        if mode not in TRANSCRIPT_MODES:
            raise SttWorkerValidationError("transcript_mode must be 'clean' or 'verbatim'")
        self._model_dir = Path(model_dir)
        self._threads = threads
        self._language = validated_cohere2_language(body.get("forced_language"))
        self._mode = mode

    def _warm(self) -> None:
        """One silent decode so the first dictation is not a cold pass. Best effort."""
        try:
            self._decode(
                np.zeros(_WARMUP_SAMPLES, dtype=np.float32),
                sample_rate=_SAMPLE_RATE,
                language=self._language,
                align=False,
            )
        except Exception:  # noqa: BLE001 - a real decode reports real failures
            pass

    def _final_body(
        self, waveform: np.ndarray, *, sample_rate: int, language: str, align: bool
    ) -> dict[str, Any]:
        """Text, plus word timings when the export can align this language."""
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        text, word_times = self._decode(waveform, sample_rate=sample_rate, language=language, align=align)
        body: dict[str, Any] = {"text": text}
        if word_times is not None:
            timed = timed_tokens(word_times, waveform.size / sample_rate)
            if timed is not None:
                body["tokens"], body["timestamps"], body["durations"] = timed
        return body

    def _decode(
        self, waveform: np.ndarray, *, sample_rate: int, language: str, align: bool
    ) -> tuple[str, Any]:
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        if self._recognizer is None:
            raise RuntimeError("Cohere Transcribe 2 runtime is not loaded")
        if sample_rate != _SAMPLE_RATE and waveform.size:
            # Capture and import already deliver 16 kHz; this keeps the
            # contract for other rates, which sherpa workers resample too.
            count = max(1, round(waveform.size * _SAMPLE_RATE / sample_rate))
            positions = np.linspace(0, waveform.size - 1, count)
            waveform = np.interp(positions, np.arange(waveform.size), waveform).astype(np.float32)
        # Word times are in seconds, so they hold at the caller's rate too.
        # Detection decodes with <|unklang|> in place of the language token.
        detected = None if language == DETECT_LANGUAGE else language
        return self._recognizer.transcribe_timed(waveform, language=detected, mode=self._mode, align=align)


__all__ = ["Cohere2WorkerRuntime"]
