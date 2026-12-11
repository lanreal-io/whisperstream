"""Native-free parent Parakeet manager using the shared STT supervisor."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

from .stt_contracts import (
    SttCapabilities,
    SttPreviewMetadata,
    SttPreviewSupport,
)
from .stt_errors import ModelNotPreparedError
from .stt_supervisor import SttWorkerSupervisor
from .supervised_stt_manager import SupervisedSttManager


class ParakeetManager(SupervisedSttManager):
    """Parakeet TDT contract with native ownership in one supervised child."""

    _log_tag = "parakeet"
    engine_id = "parakeet"
    capabilities = SttCapabilities(
        final_alignment=True,
        preview=SttPreviewSupport(
            metadata=SttPreviewMetadata.TIMED_TOKENS,
            nonblocking_admission=True,
        ),
    )

    def __init__(
        self,
        *,
        model_name: str,
        quantization: Optional[str],
        threads: Optional[int],
        logger: logging.Logger,
        model_dir: Path,
        timeout: float = 300.0,
        _supervisor: SttWorkerSupervisor | None = None,
    ) -> None:
        self._quantization = quantization or "int8"
        super().__init__(
            model_name=model_name,
            threads=threads,
            logger=logger,
            model_dir=model_dir,
            timeout=timeout,
            _supervisor=_supervisor,
        )

    def _supervisor_model_identifier(self) -> str:
        return f"{self._model_name}:{self._quantization}"

    def _load_body(self) -> dict[str, Any]:
        return {
            "model_name": self._model_name,
            "model_dir": str(self._model_dir),
            "quantization": self._quantization,
            "threads": self._threads,
        }

    def _log_loading(self, *, reason: str) -> None:
        self._logger.info(
            "parakeet model loading model=%s quantization=%s threads=%s "
            "decoding=greedy_search reason=%s",
            self._model_name,
            self._quantization,
            self._threads or "auto",
            reason,
        )

    def _log_loaded(self, *, elapsed: float) -> None:
        variant = "int8" if self._quantization == "int8" else "fp16"
        self._logger.info(
            "parakeet model loaded variant=%s latency=%.2fs worker_pid=%s",
            variant,
            elapsed,
            self.worker_pid,
        )


__all__ = ["ModelNotPreparedError", "ParakeetManager"]
