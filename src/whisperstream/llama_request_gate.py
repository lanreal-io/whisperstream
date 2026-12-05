"""One-at-a-time access to a local llama-server, with dictation first.

The bundled llama-server shares one KV cache across its parallel slots. When a
long meeting-notes request and a dictation enhancement overlap and together
exceed the context, both fail with "Context size has been exceeded"
(verified on build b10537, November 12, 2026). Every request to a supervised
server therefore passes this gate: one request runs at a time, and a waiting
dictation request (``DICTATION``) goes before waiting background work
(``BACKGROUND``, e.g. a meeting-notes step). A running request is never
interrupted, so dictation waits at most for one background step.

The gate is thread-safe and loop-agnostic: dictation and meeting notes can run
on different event loops. Waiting happens on a worker thread; a cancelled
waiter that is granted the gate later releases it immediately.
"""
from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

DICTATION = 0
BACKGROUND = 1
_PRIORITIES = (DICTATION, BACKGROUND)


class RequestGate:
    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._busy = False
        self._waiting = [0, 0]

    def acquire(self, priority: int, timeout: float | None = None) -> bool:
        if priority not in _PRIORITIES:
            raise ValueError("unknown gate priority")
        with self._cond:
            self._waiting[priority] += 1
            try:
                granted = self._cond.wait_for(
                    lambda: not self._busy and (priority == DICTATION or self._waiting[DICTATION] == 0),
                    timeout,
                )
                if granted:
                    self._busy = True
                return granted
            finally:
                self._waiting[priority] -= 1
                self._cond.notify_all()

    def release(self) -> None:
        with self._cond:
            self._busy = False
            self._cond.notify_all()

    @property
    def busy(self) -> bool:
        with self._cond:
            return self._busy

    @asynccontextmanager
    async def slot(self, priority: int) -> AsyncIterator[None]:
        """Hold the gate for one request; safe to cancel while waiting."""
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(None, self.acquire, priority, None)
        try:
            await asyncio.shield(future)
        except asyncio.CancelledError:
            # The worker thread may still be granted the gate; give it back.
            future.add_done_callback(
                lambda f: self.release() if not f.cancelled() and f.exception() is None and f.result() else None
            )
            raise
        try:
            yield
        finally:
            self.release()


__all__ = ["BACKGROUND", "DICTATION", "RequestGate"]
