"""During a deploy the old and the new process run side by side for some minutes (docs/JOB_PROCESSING.md "Deploys").

Both would take work from the same queue, and the old one may not know what newer work asks for. So each worker says in
Redis which build it is and when it started, and one that sees a newer build alive takes no more work. It finishes what
it has. The note lasts seconds, so if the new process dies the old one carries on. Without Redis nothing changes."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time

from app.config import get_settings

log = logging.getLogger(__name__)
ALIVE_S = 20  # several queue scans (one every 3 s)
STARTED = time.time()
_said = False


def _build() -> str:
    return os.environ.get("GIT_COMMIT") or os.environ.get("RENDER_GIT_COMMIT") or ""


async def superseded(queue: str) -> bool:
    """Is a newer build working on this queue? ``queue`` is "jobs" or "workflows"."""
    global _said
    build = _build()
    if not build:
        return False
    from app.cache import get_redis

    cfg = get_settings()
    # Split installations run several kinds of worker, each its own service with its own deploys.
    key = f"worker:newest:{queue}:{cfg.process_role}:{cfg.job_pool}"
    try:
        async with asyncio.timeout(1):
            r = get_redis()
            raw = await r.get(key)
            newest = json.loads(raw) if raw else {}
            if newest.get("build") not in (None, build) and float(newest.get("started") or 0) > STARTED:
                if not _said:
                    log.info("a newer build (%s) is running: this process takes no more work", newest["build"][:12])
                    _said = True
                return True
            await r.set(key, json.dumps({"build": build, "started": STARTED}), ex=ALIVE_S)
    except Exception:  # noqa: BLE001 - never stop work because Redis is away
        log.debug("worker handover check failed", exc_info=True)
    return False
