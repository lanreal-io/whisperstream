"""Replace an installed speech model that a later release corrected.

``SUPERSEDED_STT_FILES`` records the exact files of a faulty version. Once the pins
in ``MODEL_SOURCES`` move on, an install that still matches the record has an update.
The corrected bundle is completed and verified beside the old one, then the two
directories trade names, so an interrupted update always leaves a working model.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from . import model_downloader as downloader
from .model_downloader import DownloadCancelled, ModelId

logger = logging.getLogger(__name__)

# Windows can hold a released model file open for a moment after its worker exits.
RENAME_TIMEOUT_SECONDS = 10.0


def _stage_dir(model: ModelId) -> Path:
    live = downloader.model_dir(model)
    return live.with_name(live.name + ".update")


def _previous_dir(model: ModelId) -> Path:
    live = downloader.model_dir(model)
    return live.with_name(live.name + ".previous")


def _changed_files(model: ModelId) -> list[str]:
    old = downloader.superseded_files(model)
    return [name for name, pin in downloader.MODEL_SOURCES[model.value]["files"].items() if old.get(name) != pin]


def update_available(model: ModelId) -> bool:
    return downloader.has_superseded_files(model, downloader.model_dir(model))


def download_bytes(model: ModelId) -> int:
    files = downloader.MODEL_SOURCES[model.value]["files"]
    return sum(files[name]["size"] for name in _changed_files(model))


def required_bytes(model: ModelId) -> int:
    """Disk space one update needs while both versions exist."""
    return sum(pin["size"] for pin in downloader.MODEL_SOURCES[model.value]["files"].values())


def available_updates() -> list[dict[str, object]]:
    return [
        {"id": model.value, "download_bytes": download_bytes(model)}
        for model in map(ModelId, downloader.SUPERSEDED_STT_FILES)
        if update_available(model)
    ]


def _copy_verified(source: Path, target: Path, sha256: str, cancel_event: threading.Event) -> bool:
    digest = hashlib.sha256()
    with source.open("rb") as reader, target.open("wb") as writer:
        while chunk := reader.read(downloader.DOWNLOAD_CHUNK_SIZE):
            if cancel_event.is_set():
                raise DownloadCancelled("download cancelled")
            digest.update(chunk)
            writer.write(chunk)
    return digest.hexdigest() == sha256


def prepare_update(
    model: ModelId,
    *,
    progress_callback: Callable[[int, int | None], None] | None = None,
    cancel_event: threading.Event,
) -> Path:
    """Build the complete corrected bundle beside the installed one.

    Unchanged files are copied from the installed bundle and checked against their
    pins. Cancellation and failure remove the partial bundle.
    """
    spec = downloader.DOWNLOAD_REGISTRY[model]
    pins = downloader.MODEL_SOURCES[model.value]["files"]
    live, stage = downloader.model_dir(model), _stage_dir(model)
    shutil.rmtree(stage, ignore_errors=True)
    try:
        stage.mkdir(parents=True)
        fetch = _changed_files(model)
        for name in pins:
            if name not in fetch and not _copy_verified(live / name, stage / name, pins[name]["sha256"], cancel_event):
                (stage / name).unlink()
                fetch.append(name)
        downloader._download_from_hf(spec, stage, fetch, progress_callback, cancel_event, logger)
        if downloader._compute_pending(stage, spec.files):
            raise RuntimeError("Updated model is incomplete")
        return stage
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def _rename(source: Path, target: Path) -> None:
    deadline = time.monotonic() + RENAME_TIMEOUT_SECONDS
    while True:
        try:
            os.rename(source, target)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.2)


@contextmanager
def installed_update(model: ModelId, stage: Path) -> Iterator[None]:
    """Put the staged bundle in place for the body; put the old one back if it fails.

    The caller must have unloaded the model. After a failure the stage is intact, so
    the caller can retry without downloading again.
    """
    live, previous = downloader.model_dir(model), _previous_dir(model)
    shutil.rmtree(previous, ignore_errors=True)
    _rename(live, previous)
    try:
        _rename(stage, live)
        try:
            yield
        except BaseException:
            _rename(live, stage)
            raise
    except BaseException:
        if not live.exists():
            _rename(previous, live)
        raise
    shutil.rmtree(previous, ignore_errors=True)


def discard_stage(model: ModelId) -> None:
    shutil.rmtree(_stage_dir(model), ignore_errors=True)


def recover_interrupted_updates() -> None:
    """Finish or undo an update that a crash or power loss cut short."""
    for model in map(ModelId, downloader.SUPERSEDED_STT_FILES):
        live, previous = downloader.model_dir(model), _previous_dir(model)
        try:
            if previous.exists() and not live.exists():
                _rename(previous, live)
                logger.info("model quality update restored model=%s reason=interrupted", model.value)
        except OSError as exc:
            logger.error("model quality update restore failed model=%s error_type=%s", model.value, type(exc).__name__)
            continue
        shutil.rmtree(previous, ignore_errors=True)
        discard_stage(model)
