"""The speaker model's download, shared by setup-time prefetch and meetings.

The diarizer's model (Nemotron 3, about 200 MB) is not bundled. Downloading it
only when a meeting starts left the first meeting without live speakers for a
minute or more, so it is fetched ahead of time for people who use meetings:
once first-time meeting setup is done (the server syncs this at startup and
after config saves). Most users never record a meeting, so nobody else pays for
the download.

Every caller goes through one owner, so the prefetch, a meeting's live stream
and the after-meeting pass never download the same files at once: a meeting
that starts mid-download waits for it. Downloads use the engine's own
``ensure`` (the app's pinned downloader), so Lockdown and the platform adapters
behave exactly as they do for a meeting-time download.

A failed prefetch is not retried by later syncs in this process; a meeting's
own ``ensure`` still tries again, as it always has.

DO NOT LOG paths, sizes or anything about a meeting. Engine id, outcome and
exception class only.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any, Literal

from .diarizer_registry import DiarizerEngine

ModelState = Literal["ready", "downloading", "missing"]

_logger = logging.getLogger(__name__)


class SpeakerModelDownloads:
    """Single-flight speaker-model downloads per engine; thread-safe."""

    def __init__(self, *, logger: logging.Logger | None = None) -> None:
        self._logger = logger or _logger
        self._lock = threading.Lock()
        self._attempts: dict[str, threading.Lock] = {}
        self._active: dict[str, int] = {}
        self._prefetches: dict[str, threading.Thread] = {}
        self._prefetch_failed: set[str] = set()
        self._cancel = threading.Event()
        self._closed = False

    # -- queries ----------------------------------------------------------- #

    def state(self, engine: DiarizerEngine) -> ModelState:
        """``ready`` when the model is present (or the engine cannot tell)."""
        if self._present(engine) is not False:
            return "ready"
        with self._lock:
            return "downloading" if self._active.get(engine.id, 0) else "missing"

    def _present(self, engine: DiarizerEngine) -> bool | None:
        probe = engine.models_present
        if probe is None:
            return None
        try:
            return bool(probe())
        except Exception as exc:  # noqa: BLE001 - a failing probe reads as missing
            self._logger.warning("speaker model probe failed engine=%s error_type=%s",
                                 engine.id, type(exc).__name__)
            return False

    # -- downloads --------------------------------------------------------- #

    def ensure(self, engine: DiarizerEngine,
               progress_callback: Callable[[int, int], None] | None = None,
               cancel_event: threading.Event | None = None) -> Any:
        """The engine's options, downloading first if needed; waits on a running download."""
        with self._lock:
            attempt = self._attempts.setdefault(engine.id, threading.Lock())
            self._active[engine.id] = self._active.get(engine.id, 0) + 1
        try:
            with attempt:
                return engine.ensure(progress_callback=progress_callback, cancel_event=cancel_event)
        finally:
            with self._lock:
                self._active[engine.id] -= 1

    def prefetch(self, engine: DiarizerEngine) -> bool:
        """Start a background download when the model is missing; True when one started."""
        if self._present(engine) is not False:
            return False
        with self._lock:
            if (self._closed or engine.id in self._prefetch_failed
                    or (thread := self._prefetches.get(engine.id)) is not None and thread.is_alive()):
                return False
            thread = threading.Thread(target=self._run_prefetch, args=(engine,),
                                      name="meeting-speaker-model", daemon=True)
            self._prefetches[engine.id] = thread
        thread.start()
        return True

    def _run_prefetch(self, engine: DiarizerEngine) -> None:
        started = time.monotonic()
        self._logger.info("speaker model prefetch start engine=%s", engine.id)
        try:
            self.ensure(engine, cancel_event=self._cancel)
        except Exception as exc:  # noqa: BLE001 - a meeting's own ensure retries
            with self._lock:
                self._prefetch_failed.add(engine.id)
            self._logger.warning("speaker model prefetch failed engine=%s error_type=%s",
                                 engine.id, type(exc).__name__)
            return
        self._logger.info("speaker model prefetch done engine=%s duration_s=%.1f",
                          engine.id, time.monotonic() - started)

    def wait(self, engine: DiarizerEngine, timeout: float | None = None) -> bool:
        """Test helper: wait for this engine's prefetch; True once it is not running."""
        with self._lock:
            thread = self._prefetches.get(engine.id)
        if thread is not None:
            thread.join(timeout)
            return not thread.is_alive()
        return True

    def close(self) -> None:
        """Cancel a running prefetch and refuse new ones; meetings' own ensures are untouched."""
        with self._lock:
            self._closed = True
        self._cancel.set()


__all__ = ["ModelState", "SpeakerModelDownloads"]
