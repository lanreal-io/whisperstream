"""Thin shim over the pinned Hugging Face downloader, with no company fallback."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

from .model_downloader import DOWNLOAD_REGISTRY, ModelId, download


def download_cohere_model(
    dest_dir: Path,
    *,
    progress_callback: Callable[[int, int | None], None] | None = None,
    cancel_event: threading.Event | None = None,
    model: ModelId = ModelId.COHERE_TRANSCRIBE_INT8,
) -> None:
    """Download one registered Cohere artifact from its pinned Hugging Face source."""
    if DOWNLOAD_REGISTRY[model].backend != "cohere":
        raise ValueError("not a Cohere speech model")
    download(
        model,
        dest_dir,
        progress_callback=progress_callback,
        cancel_event=cancel_event,
    )
