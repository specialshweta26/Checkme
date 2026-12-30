"""Work through whatever is due, several items at once, until nothing is left or the time is up.

The background loops (reminders, inbox) claim small batches: ``claim(n)`` takes up to n items under a lease, skipping
rows another process holds, so every extra process adds capacity instead of picking the same users."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Any, Awaitable, Callable


async def drain(claim: Callable[[int], Awaitable[list]], work: Callable[[Any], Awaitable[Any]], *, parallel: int,
                for_s: float) -> tuple[list, bool]:  # fmt: skip
    """The results, and whether time ran out with work possibly left. ``work`` must handle its own errors. Everything
    claimed is worked on, even when the time is up, so no lease is left hanging."""
    parallel = max(1, parallel)
    waiting: deque = deque()
    lock = asyncio.Lock()
    until = time.monotonic() + for_s
    results: list = []
    state = {"empty": False, "late": False}

    async def worker() -> None:
        while True:
            async with lock:
                if not waiting:
                    if state["empty"] or state["late"]:
                        return
                    if time.monotonic() >= until:
                        state["late"] = True
                        return
                    try:
                        waiting.extend(await claim(parallel))
                    except BaseException:
                        state["empty"] = True  # the others finish what they have
                        raise
                    if not waiting:
                        state["empty"] = True
                        return
                item = waiting.popleft()
            results.append(await work(item))

    done = await asyncio.gather(*(worker() for _ in range(parallel)), return_exceptions=True)
    for d in done:
        if isinstance(d, BaseException):
            raise d
    return results, state["late"]
