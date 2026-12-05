"""llama-server request gate: one request at a time, dictation first, cancel-safe."""
from __future__ import annotations

import asyncio
import threading
import time

from whisperstream.llama_request_gate import BACKGROUND, DICTATION, RequestGate


def test_dictation_waiter_goes_before_waiting_background_work():
    gate = RequestGate()
    order: list[str] = []
    assert gate.acquire(BACKGROUND)  # a notes step is running

    def waiter(name: str, priority: int) -> None:
        assert gate.acquire(priority, timeout=5)
        order.append(name)
        time.sleep(0.02)
        gate.release()

    background = threading.Thread(target=waiter, args=("notes-2", BACKGROUND))
    background.start()
    time.sleep(0.05)
    dictation = threading.Thread(target=waiter, args=("dictation", DICTATION))
    dictation.start()
    time.sleep(0.05)
    gate.release()
    background.join(5)
    dictation.join(5)
    assert order == ["dictation", "notes-2"]


def test_only_one_request_runs_at_a_time_across_event_loops():
    gate = RequestGate()
    active = 0
    peak = 0
    lock = threading.Lock()

    async def request(priority: int) -> None:
        nonlocal active, peak
        async with gate.slot(priority):
            with lock:
                active += 1
                peak = max(peak, active)
            await asyncio.sleep(0.01)
            with lock:
                active -= 1

    def loop_runner(priority: int) -> None:
        async def many() -> None:
            await asyncio.gather(*(request(priority) for _ in range(5)))
        asyncio.run(many())

    threads = [threading.Thread(target=loop_runner, args=(p,)) for p in (DICTATION, BACKGROUND)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert peak == 1 and not gate.busy


def test_cancelled_waiter_does_not_keep_the_gate():
    gate = RequestGate()
    assert gate.acquire(BACKGROUND)

    async def scenario() -> None:
        task = asyncio.create_task(_hold(gate))
        await asyncio.sleep(0.05)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        gate.release()          # the running request finishes
        await asyncio.sleep(0.2)  # the cancelled waiter's thread is granted, then releases

    asyncio.run(scenario())
    assert gate.acquire(DICTATION, timeout=2)
    gate.release()


async def _hold(gate: RequestGate) -> None:
    async with gate.slot(DICTATION):
        await asyncio.sleep(10)
