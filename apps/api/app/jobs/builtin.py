"""Route pure, bounded automation operations without giving the child app credentials."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from contextvars import ContextVar
from pathlib import Path
from typing import Literal

from app.agent.uploads import _owned

log = logging.getLogger(__name__)
LIMIT = 10 * 1024 * 1024
CHILD = Path(__file__).with_name("builtin_child.py").resolve()
SLOT = asyncio.Semaphore(1)
# Keep the physical limit even if a caller cancels during subprocess.run.
_LAUNCHER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="worker-data")
workflow = ContextVar("builtin_workflow", default=None)
Operation = Literal["calculate", "sum_squares", "count", "sum", "average", "min", "max", "filter", "xlsx", "pdf"]


def eligible(ctx):
    job = getattr(ctx, "job", None)
    if job is None:
        scope = workflow.get()
        return bool(scope and scope[0] == ctx.user.id)
    return (getattr(job, "kind", None) in ("scheduled", "event")
            and getattr(job, "user_id", None) is not None and job.user_id == ctx.user.id
            and (job.meta or {}).get("client") != "desktop")


def load_upload(key):
    from app.storage import iter_chunks
    buf = bytearray()
    for chunk in iter_chunks(key):
        if len(buf) + len(chunk) > LIMIT:
            raise ValueError
        buf.extend(chunk)
    return bytes(buf)


async def invoke(spec, data):
    header = json.dumps(spec, allow_nan=False).encode() + b"\n"
    if len(header) > 8192 or len(data) > LIMIT or sys.platform != "linux":
        return {"error": "Input exceeds the limit or Linux isolation is unavailable"}
    kwargs = {"user": 65534, "group": 65534, "extra_groups": []} if os.geteuid() == 0 else {}
    # uvloop rejects user/group/extra_groups on asyncio subprocesses. Keep
    # privilege dropping in Popen, with a child timeout even on cancellation.
    child = CHILD.with_name("script_child.py") if spec["operation"] == "isolated_python" else CHILD
    launch = partial(
        subprocess.run, [sys.executable, "-I", "-B", "-S" if child != CHILD else "-E", str(child), spec["operation"]],
        input=header + data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        cwd="/", env={}, close_fds=True, timeout=20, **kwargs,
    )
    proc = await asyncio.get_running_loop().run_in_executor(_LAUNCHER, launch)
    if proc.returncode or len(proc.stdout) > 1024 * 1024 + 1:
        log.warning("builtin child exit=%s", proc.returncode)
        raise ValueError
    return json.loads(proc.stdout)


async def execute(ctx, spec, data="", upload_key=""):
    if not eligible(ctx):
        return {"error": "Unavailable for this turn"}
    if upload_key and (data or not _owned(ctx, upload_key) or upload_key != upload_key.strip()):
        return {"error": "Supply only an upload belonging to the current user"}
    op = spec["operation"]
    run_id = ctx.job.id if ctx.job else workflow.get()[1]
    try:
        async with asyncio.timeout(30):
            async with SLOT:
                payload = await asyncio.to_thread(load_upload, upload_key) if upload_key else data.encode()
                result = await invoke(spec, payload)
    except (OSError, ValueError, TimeoutError, RuntimeError, subprocess.TimeoutExpired) as exc:
        log.warning("builtin unavailable job=%s op=%s reason=%s", run_id, op, type(exc).__name__)
        return {"error": "Built-in unavailable. Use the configured computer only if needed."}
    if "error" in result:
        return result
    if "file" in result:
        from app.agent.attachments import store_blob
        from connector_core import BinaryResult

        media = "application/pdf" if op == "pdf" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        card = await store_blob(ctx.user.id, BinaryResult(filename="report." + op, content_type=media,
                                                        data=base64.b64decode(result.pop("file"), validate=True)))
        ctx.attachments.append(card)
        result["download_url"] = card["download_url"]
    from app.agent.meter import count
    count("worker_data:" + op, user_id=ctx.user.id, feature="jobs")
    if ctx.job:
        ctx.job._builtin_used = True
    log.info("builtin job=%s operation=%s", run_id, op)
    if getattr(getattr(ctx, "progress", None), "record", None):
        await ctx.progress.record("step", f"Worker calculation: {op}", {"provider": "builtin", "operation": op})
    return {"ok": True, "provider": "builtin", **result}


def tools(ctx):
    if not eligible(ctx):
        return []
    from langchain_core.tools import StructuredTool
    from app.agent.injection import guard

    async def worker_data(operation: Operation, data: str = "", format: Literal["csv", "json"] = "json",
                          column: str = "", group_by: str = "", where: dict[str, str] | None = None,
                          first: int = 1, last: int = 0, upload_key: str = "") -> str:
        """Compute without a sandbox. calculate takes numeric arithmetic in data. sum_squares uses inclusive first and
        last. For count/sum/average/min/max/filter/xlsx/pdf pass data as CSV with header or a JSON array of flat
        objects, or use an owned upload_key. Optional where matches exact field values. Aggregate column by group_by.
        xlsx/pdf attach a small report. No scripts, file paths or URLs. Use run_code for unsupported computations."""
        ctx.used_tools.append("worker_data")
        result = await execute(ctx, dict(operation=operation, format=format, column=column, group_by=group_by,
                                         where=where, first=first, last=last), data, upload_key)
        if "groups" in result or ("rows" in result and operation == "filter"):
            from app.agent.deep import note_untrusted
            note_untrusted(ctx)
            result = guard(result, "filtered records", ctx)
        return json.dumps(result, ensure_ascii=False)

    return [StructuredTool.from_function(coroutine=worker_data, name="worker_data", description=worker_data.__doc__)]

async def check_isolation():
    """Verify the actual launcher on worker startup without any customer input."""
    try:
        result = await invoke({"operation": "sum_squares", "first": 1, "last": 117}, b"")
        if result != {"value": 540735}:
            raise ValueError
        log.info("builtin isolation self-check passed")
    except Exception as exc:
        log.warning("builtin isolation self-check failed: %s", type(exc).__name__)
