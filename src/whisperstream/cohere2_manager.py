"""Native-free parent for Cohere Transcribe 2 and Transcribe 2 Nano.

Inference runs in the supervised ``cohere2`` worker over the Lanreal ONNX
export. The lifecycle and language-hint contract match Transcribe 1; the load
body adds the exact artifact and the transcript mode. Final decodes carry word
timings when the export includes the alignment heads (``final_alignment``);
results without them stay text-only and consumers space words evenly.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from .cohere_manager import CohereManager, validated_cohere_language
from .language_routing import COHERE2_ARTIFACTS, DETECT_LANGUAGE

TRANSCRIPT_MODES = ("clean", "verbatim")


def validated_transcript_mode(mode: str | None) -> str:
    normalized = (mode or "").strip().lower()
    return normalized if normalized in TRANSCRIPT_MODES else "clean"


def validated_cohere2_language(language: str | None) -> str:
    """A Cohere language, or ``DETECT_LANGUAGE`` to let Transcribe 2 detect it."""
    normalized = (language or "").strip().lower()
    return DETECT_LANGUAGE if normalized == DETECT_LANGUAGE else validated_cohere_language(normalized)


class Cohere2Manager(CohereManager):
    _log_tag = "cohere2"
    engine_id = "cohere2"
    capabilities = replace(CohereManager.capabilities, final_alignment=True)
    # Text-only finals skip the worker's alignment head.
    _text_final_operation = "transcribe"
    _validated_language = staticmethod(validated_cohere2_language)

    def __init__(self, *, model_name: str, transcript_mode: str = "clean", **kwargs: Any) -> None:
        if model_name not in COHERE2_ARTIFACTS:
            raise ValueError("Unknown Cohere Transcribe 2 model")
        # Set before super().__init__, which performs the initial load.
        self._transcript_mode = validated_transcript_mode(transcript_mode)
        super().__init__(model_name=model_name, **kwargs)

    def _load_body(self) -> dict[str, Any]:
        body = super()._load_body()
        body["transcript_mode"] = self._transcript_mode
        return body

    def set_transcript_mode(self, mode: str | None) -> None:
        """Apply a clean/verbatim change on the next load. Never raises."""
        normalized = validated_transcript_mode(mode)
        with self._lock:
            if normalized == self._transcript_mode or self._shutdown:
                return
            self._transcript_mode = normalized
            if self._loaded:
                try:
                    self._supervisor.stop_worker()
                except Exception as exc:  # noqa: BLE001 - config updates never raise
                    self._logger.warning(
                        "cohere2 transcript mode reload failed reason=%s", type(exc).__name__
                    )
                finally:
                    self._loaded = False
        self._logger.info("cohere2 transcript mode updated mode=%s action=lazy_reload", normalized)

    def _log_loading(self, *, reason: str) -> None:
        self._logger.info(
            "cohere2 model loading model=%s threads=%s mode=%s reason=%s",
            self._model_name, self._threads, self._transcript_mode, reason,
        )


__all__ = ["Cohere2Manager", "TRANSCRIPT_MODES", "validated_cohere2_language", "validated_transcript_mode"]
