"""Stopping a running chat turn or background job (the Stop button, "/stop" on WhatsApp, interrupt-and-redirect).

Two mechanisms, used together:

- A cooperative flag. ``check()`` is called between tool calls (``call_user_tool``, ``run_computer``, and a LangChain
  callback on every model/tool start) and raises ``TurnCancelled`` once the run was stopped, so the agent loop ends
  at the next step boundary even if the task-level cancel was swallowed somewhere.
- ``asyncio.Task.cancel()`` on the registered task, which interrupts whatever await is in flight (a model call, an
  HTTP request, a computer command). A cancelled cloud shell command is also killed on the computer (see
  ``computer_harness.cloud_exec``); the sandbox itself is never shut down.

Runs are registered per process. For a turn running in another API process, ``request_remote`` leaves a short-lived
Redis flag that the run's ``watch`` task polls; jobs are also stopped across processes by the worker's status watch.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

REMOTE_TTL_S = 600
WATCH_EVERY_S = 2.0
# A turn with nothing happening is stuck: no status line, no model output, no tool starting or finishing.
IDLE_LIMIT_S = 180
# A tool can legitimately run quietly for a while (a build, a long page load), so allow longer while one is running.
TOOL_IDLE_LIMIT_S = 600
NO_PROGRESS = "no progress"


class TurnCancelled(Exception):
    """Raised at a step boundary after the user stopped the run."""


@dataclass
class Run:
    key: str
    user_id: str
    kind: str = "turn"  # turn | job
    session_id: str = ""
    agent_id: str = ""
    request_id: str = ""
    progress_id: str = ""
    job_id: str = ""
    task: asyncio.Task | None = None
    started: float = field(default_factory=time.time)
    cancelled: bool = False
    reason: str = ""
    extra: dict = field(default_factory=dict)  # e.g. the request text and, once stopped, its partial reply/steps
    last_active: float = field(default_factory=time.monotonic)
    tools_running: set = field(default_factory=set)
    timing: Any = None  # the turn's timing so far (a callable set by the agent), saved if it is stopped or fails

    def touch(self) -> None:
        self.last_active = time.monotonic()

    def stalled(self, now: float | None = None) -> bool:
        """Nothing has happened for too long, allowing more time while a tool is running."""
        quiet = (now if now is not None else time.monotonic()) - self.last_active
        return quiet > (TOOL_IDLE_LIMIT_S if self.tools_running else IDLE_LIMIT_S)

    def cancel(self, reason: str = "stopped") -> bool:
        first = not self.cancelled
        self.cancelled = True
        self.reason = self.reason or reason
        task = self.task
        if task is not None and not task.done() and task is not _current_task():
            task.cancel()
        return first


_RUNS: dict[str, Run] = {}
current: contextvars.ContextVar[Run | None] = contextvars.ContextVar("checkme_run", default=None)


def _current_task() -> asyncio.Task | None:
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


def _s(value: Any) -> str:
    return str(value) if value else ""


def register(key: str, *, user_id: Any, kind: str = "turn", task: asyncio.Task | None = None, **info: Any) -> Run:
    run = Run(key=key, user_id=_s(user_id), kind=kind, task=task, **{k: _s(v) for k, v in info.items()})
    _RUNS[key] = run
    return run


def unregister(key: str, run: Run | None = None) -> None:
    if run is None or _RUNS.get(key) is run:
        _RUNS.pop(key, None)


def get(key: str) -> Run | None:
    return _RUNS.get(key)


def job_key(job_id: Any) -> str:
    return f"job:{job_id}"


def find(user_id: Any, *, session_id: Any = None, agent_id: Any = None, request_id: Any = None, progress_id: Any = None, kind: str | None = None) -> list[Run]:
    uid = _s(user_id)
    out = []
    for run in list(_RUNS.values()):
        if run.user_id != uid or (kind and run.kind != kind):
            continue
        if request_id and run.request_id != _s(request_id):
            continue
        if progress_id and run.progress_id != _s(progress_id):
            continue
        if session_id and run.session_id != _s(session_id):
            continue
        if agent_id and run.agent_id and run.agent_id != _s(agent_id):
            continue
        out.append(run)
    return out


def cancel_runs(runs: list[Run], reason: str = "stopped") -> list[Run]:
    for run in runs:
        run.cancel(reason)
    return runs


def cancel_job(job_id: Any, reason: str = "stopped") -> bool:
    run = _RUNS.get(job_key(job_id))
    if run is None:
        return False
    run.cancel(reason)
    return True


def is_cancelled(run: Run | None = None) -> bool:
    run = run or current.get()
    return bool(run is not None and run.cancelled)


def touch() -> None:
    """Note that the current run is making progress."""
    run = current.get()
    if run is not None:
        run.touch()


def check() -> None:
    """Raise ``TurnCancelled`` if the current run was stopped. Call between steps."""
    run = current.get()
    if run is not None and run.cancelled:
        raise TurnCancelled(run.reason or "stopped")


# ---------------------------------------------------------------- cross-process flag (best effort)


def _remote_key(user_id: Any, ref: Any) -> str:
    return f"cancel:{user_id}:{ref}"


async def request_remote(user_id: Any, refs: list[Any], redis_client: Any = None, reason: str = "") -> bool:
    """Ask another process to stop a turn. The flag holds the time Stop was pressed, so a turn that starts later in the
    same chat never mistakes it for its own (a stop with no running turn used to stop every message for 10 minutes)."""
    try:
        if redis_client is None:
            from app.cache import get_redis

            redis_client = get_redis()
        stamp = f"{time.time():.6f} {reason}".strip().encode()
        for ref in refs:
            if ref:
                await redis_client.set(_remote_key(user_id, ref), stamp, ex=REMOTE_TTL_S)
        return True
    except Exception as exc:  # noqa: BLE001
        log.debug("remote cancel flag failed: %s", type(exc).__name__)
        return False


async def remote_requested(run: Run, redis_client: Any = None) -> bool:
    try:
        if redis_client is None:
            from app.cache import get_redis

            redis_client = get_redis()
        for ref in (run.request_id, run.progress_id, run.session_id):
            if not ref:
                continue
            raw = await redis_client.get(_remote_key(run.user_id, ref))
            if raw and stop_applies(raw, run, by_session=ref == run.session_id):
                said = (raw.decode() if isinstance(raw, (bytes, bytearray)) else str(raw)).split()
                if len(said) > 1:
                    run.reason = run.reason or said[1]  # why, when it isn't the user pressing Stop
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


def stop_applies(raw: Any, run: Run, *, by_session: bool) -> bool:
    """A remote stop flag stops this run only if it was set after the run started. A flag on the turn's own request or
    progress id always applies; an old-style flag ("1", no time) on the chat itself is treated as stale."""
    text = raw.decode() if isinstance(raw, (bytes, bytearray)) else str(raw)
    try:
        stamp = float(text.split()[0])
    except (ValueError, IndexError):
        return not by_session
    if stamp < 1e9:  # the old "1"
        return not by_session
    return stamp >= run.started


async def clear_session_stop(user_id: Any, session_id: Any, redis_client: Any = None) -> None:
    """A new turn in a chat supersedes any chat-wide stop pressed before it (best effort)."""
    if not session_id:
        return
    try:
        if redis_client is None:
            from app.cache import get_redis

            redis_client = get_redis()
        await redis_client.delete(_remote_key(user_id, str(session_id)))
    except Exception:  # noqa: BLE001
        pass


async def clear_remote(run: Run, redis_client: Any = None) -> None:
    try:
        if redis_client is None:
            from app.cache import get_redis

            redis_client = get_redis()
        for ref in (run.request_id, run.progress_id, run.session_id):
            if ref:
                await redis_client.delete(_remote_key(run.user_id, ref))
    except Exception:  # noqa: BLE001
        pass


async def watch(run: Run, every_s: float = WATCH_EVERY_S, redis_client: Any = None) -> None:
    """Poll the Redis flag for a run started in this process but stopped from another one, and stop a turn that has
    made no progress for too long. A broken Redis only ends the first check, never the second."""
    failures = 0
    while not run.cancelled:
        await asyncio.sleep(every_s)
        if run.kind == "turn" and run.stalled():
            log.warning("stopping turn %s: no progress for %.0fs (tools running: %d)", run.key, time.monotonic() - run.last_active, len(run.tools_running))
            run.cancel(NO_PROGRESS)
            return
        if failures >= 3:
            continue
        try:
            if await remote_requested(run, redis_client):
                run.cancel("stopped")
                return
            failures = 0
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            failures += 1


# ---------------------------------------------------------------- LangChain hook


def callback():
    """A callback that raises ``TurnCancelled`` at the next model or tool start once the run is stopped."""
    from langchain_core.callbacks import AsyncCallbackHandler

    class CancelCallback(AsyncCallbackHandler):
        raise_error = True

        def __init__(self, run: Run | None):
            self.run = run

        def _check(self) -> None:
            if self.run is not None:
                self.run.touch()
                if self.run.cancelled:
                    raise TurnCancelled(self.run.reason or "stopped")

        def _touch(self) -> None:
            if self.run is not None:
                self.run.touch()

        async def on_chat_model_start(self, serialized, messages, **kwargs) -> None:  # noqa: ANN001
            self._check()

        async def on_llm_start(self, serialized, prompts, **kwargs) -> None:  # noqa: ANN001
            self._check()

        async def on_llm_new_token(self, token, **kwargs) -> None:  # noqa: ANN001
            self._touch()

        async def on_llm_end(self, response, **kwargs) -> None:  # noqa: ANN001
            self._touch()

        async def on_tool_start(self, serialized, input_str, **kwargs) -> None:  # noqa: ANN001
            self._check()
            if self.run is not None:
                self.run.tools_running.add(kwargs.get("run_id"))

        async def on_tool_end(self, output, **kwargs) -> None:  # noqa: ANN001
            self._finish_tool(kwargs.get("run_id"))

        async def on_tool_error(self, error, **kwargs) -> None:  # noqa: ANN001
            self._finish_tool(kwargs.get("run_id"))

        def _finish_tool(self, run_id: Any) -> None:
            if self.run is not None:
                self.run.tools_running.discard(run_id)
                self.run.touch()

    return CancelCallback(current.get())


def stopped_text(partial: str = "", steps: list[str] | None = None, reason: str = "") -> str:
    body = (partial or "").strip()
    done = [s for s in (steps or []) if s][-6:]
    lines = []
    if body:
        lines.append(body)
    elif done:
        lines.append("Progress before stopping:\n" + "\n".join(f"- {s}" for s in done))
    if reason == NO_PROGRESS:
        lines.append("⏹ I stopped this because nothing happened for several minutes. Tap Continue to try again from "
                     "where it stopped, or send a new message.")
    else:
        lines.append("⏹ Stopped. Send a new message, or tap Continue to pick up where I left off.")
    return "\n\n".join(lines)


def resume_prompt(original: str, partial: str = "", steps: list[str] | None = None, *, interrupted_by: str = "") -> str:
    """Context for a fresh turn that continues (or is redirected from) a stopped one."""
    done = [s for s in (steps or []) if s][-12:]
    parts = []
    if interrupted_by:
        parts.append(
            "The user interrupted your previous turn with this new message. Answer the new message. Continue the "
            "previous request only if the new message asks for that (for example 'continue', or a change to it); a "
            "greeting or an unrelated question is not a request to continue it."
        )
    else:
        parts.append("The user stopped your previous turn and now wants you to continue it from where it stopped.")
    parts.append(f"Previous request: {original[:1500]}")
    if done:
        parts.append("Steps already done (do not redo finished work; check state first if unsure):\n" + "\n".join(f"- {s}" for s in done))
    if partial.strip():
        parts.append(f"Partial reply so far:\n{partial.strip()[:2000]}")
    return "\n\n".join(parts)
