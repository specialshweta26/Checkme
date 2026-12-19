"""No-progress circuit breaker for agent runs (docs/OPENHUMAN_PARITY.md group 4, phase 2).

A tool call brings new information when its result hasn't been seen before in this run. After ``limit`` tool calls in
a row with nothing new (the same search, the same page, the same error), the breaker warns the model once: stop, and
finish, ask the user, or report what's blocking. If it keeps going for another half of ``limit`` calls with nothing
new, the breaker trips: further tool calls are not run, and the run ends with an ``incomplete`` report (root cause,
what was tried, next step) unless the model writes one itself.

Waiting tools (polling a job, a status check, a sleep) and bookkeeping tools are not counted: repeating them is how
they work. A run with steady new results never trips, however long it is.
"""

from __future__ import annotations

import hashlib
import logging
import re
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_LIMIT = 8
# Repeating these is expected, or they carry no information about the task.
_EXEMPT = re.compile(
    r"(wait|poll|sleep|status|progress|heartbeat|write_todos|todo|think|ask_user|report_incomplete|skill_progress|"
    r"remember|memory_save|load_tools)",
    re.I,
)

WARNING = (
    "[No new information from the last {n} tool calls: they returned results already seen in this run.] Stop repeating "
    "them. If you have what you need, finish with the answer. If only the user can unblock this, call ask_user. "
    "Otherwise call report_incomplete with the root cause, what you tried and the next step."
)
TRIPPED = (
    "[Stopped: the run made no progress, so this tool call was not run.] Do not call more tools. Write your final reply "
    "now: what you found, and what is blocking."
)


def _digest(text: str) -> str:
    return hashlib.sha256(" ".join((text or "").split()).encode()).hexdigest()[:20]


class Breaker:
    """State for one run. ``check`` before a tool runs, ``observe`` after."""

    def __init__(self, limit: int = DEFAULT_LIMIT):
        self.limit = max(2, int(limit))
        self.seen: set[str] = set()
        self.stale = 0
        self.warned = False
        self.tripped = False
        self.tools: list[str] = []

    def exempt(self, tool: str) -> bool:
        return bool(_EXEMPT.search(tool or ""))

    def blocked(self, tool: str) -> bool:
        """True when the breaker has tripped and this call must not run."""
        return self.tripped and not self.exempt(tool)

    def observe(self, tool: str, result_text: str) -> str:
        """Record a result. Returns "", "warn" (first time the limit is reached) or "trip"."""
        if self.exempt(tool):
            return ""
        if tool and tool not in self.tools:
            self.tools.append(tool)
        key = _digest(result_text)
        if key not in self.seen:
            self.seen.add(key)
            self.stale = 0
            return ""
        self.stale += 1
        if not self.warned and self.stale >= self.limit:
            self.warned = True
            return "warn"
        if self.warned and not self.tripped and self.stale >= self.limit + max(1, self.limit // 2):
            self.tripped = True
            return "trip"
        return ""

    def report(self) -> dict:
        names = ", ".join(self.tools[-5:]) or "tools"
        return {
            "root_cause": f"No progress: {self.stale} tool calls in a row returned nothing new ({names}).",
            "tried": [f"{t}" for t in self.tools[-8:]],
            "next_step": "Give me a different starting point (another source, a link, or the missing detail), or narrow the task.",
        }


def limit() -> int:
    from app.config import get_settings

    return int(getattr(get_settings(), "no_progress_limit", DEFAULT_LIMIT) or 0)


def _content_text(msg: Any) -> str:
    content = getattr(msg, "content", msg)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(c.get("text", "") if isinstance(c, dict) else c) for c in content)
    return str(content)


def middleware(ctx: Any):
    """LangChain middleware that runs the breaker on every tool call of a run, or None when it is off."""
    n = limit()
    if n <= 0 or ctx is None:
        return None
    try:
        from langchain.agents.middleware import AgentMiddleware
        from langchain_core.messages import ToolMessage
    except Exception:  # noqa: BLE001
        return None
    breaker = Breaker(n)
    ctx.breaker = breaker

    def _name(request: Any) -> str:
        call = getattr(request, "tool_call", None) or {}
        return str(call.get("name") or "")

    def _stopped(request: Any) -> Any:
        call = getattr(request, "tool_call", None) or {}
        return ToolMessage(content=TRIPPED, tool_call_id=str(call.get("id") or ""), name=_name(request))

    def _after(request: Any, msg: Any) -> Any:
        tool = _name(request)
        verdict = breaker.observe(tool, _content_text(msg))
        if verdict == "warn":
            log.info("no-progress breaker warned after %s stale calls", breaker.stale)
            return _append(msg, WARNING.format(n=breaker.stale))
        if verdict == "trip":
            log.warning("no-progress breaker tripped after %s stale calls", breaker.stale)
            if getattr(ctx, "incomplete", None) is None:
                ctx.incomplete = breaker.report()
            return _append(msg, TRIPPED)
        return msg

    def _append(msg: Any, note: str) -> Any:
        if isinstance(msg, ToolMessage) and isinstance(msg.content, str):
            return msg.model_copy(update={"content": f"{msg.content}\n\n{note}"})
        return msg

    class NoProgressBreaker(AgentMiddleware):
        def wrap_tool_call(self, request, handler):  # noqa: ANN001
            if breaker.blocked(_name(request)):
                return _stopped(request)
            return _after(request, handler(request))

        async def awrap_tool_call(self, request, handler):  # noqa: ANN001
            if breaker.blocked(_name(request)):
                return _stopped(request)
            return _after(request, await handler(request))

    return NoProgressBreaker()
