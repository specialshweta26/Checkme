"""Compress tool output by content type before the model reads it (docs/OPENHUMAN_PARITY.md, group 2a; docs/LLD.md).

Every tool result passes through ``compress``:

1. Small results (under MIN_BYTES) pass through untouched.
2. ``detect`` names the kind: json, diff, html, search, code, log or text.
3. That kind's compressor runs. A result that doesn't come out at least MIN_GAIN smaller passes through, so output is
   never made bigger.
4. A lossy result keeps its original in the turn's result store: the model gets a footer naming a result_id, and
   ``inspect_result(result_id, path="lines", offset=…)`` reads the original back.
5. Tokens and estimated cost saved are added to the turn (``ctx.compression``) and to the user's daily usage
   (``usage_daily`` rows named ``compress:<model>``).

Some tools' results must reach the model exactly (stored-result readers, connector data the agent sums up, the live
browser page): those only get lossless changes (JSON tables, whitespace). Off switch: TOOL_COMPRESSION=false.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from app.agent.compress import compressors as c
from app.agent.compress.detect import CODE, DIFF, HTML, JSON, LOG, SEARCH, TEXT, detect

log = logging.getLogger(__name__)

MIN_BYTES = 2048
MIN_GAIN = 0.10  # at least this share smaller, or the original is kept
JSON_LIMIT = 16000  # JSON longer than this, after the lossless pass, may drop middle rows of long tables
LONG_STRING = 4000  # inside JSON, a string longer than this is compressed by its own kind
MAX_STORED_CHARS = 2_000_000
CHARS_PER_TOKEN = 4

# Results that must stay exact: readers of stored results, answers that are already cut to size, and tool lists.
EXACT_TOOLS = {
    "inspect_result", "aggregate_result", "table_to_computer", "load_tools", "use_tools", "write_todos", "ask_user",
    "read_todos", "recall_memory", "goals_list", "todo_list",
}  # fmt: skip


def _lossless_only_tools() -> set[str]:
    try:
        from app.agent.context_trim import KEEP_WHOLE, PAGE_TOOLS

        return set(KEEP_WHOLE) | set(PAGE_TOOLS)
    except Exception:  # noqa: BLE001
        return {"call_tool"}


@dataclass
class Compressed:
    text: str
    kind: str
    lossy: bool
    before: int
    after: int

    @property
    def tokens_saved(self) -> int:
        return max(0, (self.before - self.after) // CHARS_PER_TOKEN)


def _strings_by_kind(value: Any, budget: list[int]) -> Any:
    """Long strings inside JSON (a page's text, a command's output) compressed by what they are."""
    if isinstance(value, dict):
        return {k: _strings_by_kind(v, budget) for k, v in value.items()}
    if isinstance(value, list):
        return [_strings_by_kind(v, budget) for v in value]
    if isinstance(value, str) and len(value) > LONG_STRING and budget[0] > 0:
        budget[0] -= 1
        kind = detect(value)
        if kind == JSON:
            return value
        got = _run(kind, value, "", allow_lossy=True)
        if got is not None and len(got[0]) < len(value) * (1 - MIN_GAIN):
            return got[0]
    return value


def _run(kind: str, text: str, query: str, allow_lossy: bool) -> tuple[str, bool] | None:
    if kind == JSON:
        got = c.compress_json(text, JSON_LIMIT, allow_lossy=allow_lossy)
        if got is None or not allow_lossy:
            return got
        out, lossy = got
        if len(out) > JSON_LIMIT:
            try:
                data = json.loads(out)
                inner = _strings_by_kind(data, [20])
                out2 = json.dumps(inner, ensure_ascii=False, separators=(",", ":"), default=str)
                if len(out2) < len(out):
                    return out2, True
            except ValueError:
                pass
        return out, lossy
    if not allow_lossy:
        return None
    if kind == HTML:
        return c.compress_html(text)
    if kind == LOG:
        return c.compress_log(text)
    if kind == SEARCH:
        return c.compress_search(text, query)
    if kind == DIFF:
        return c.compress_diff(text)
    if kind == CODE:
        return c.compress_code(text) or c.compress_text(text)
    return c.compress_text(text)


def compress(text: str, tool_name: str = "", query: str = "", hint: str | None = None) -> Compressed | None:
    """The compressed text, or None when the original should be passed through as it is."""
    if not isinstance(text, str) or len(text.encode("utf-8", "ignore")) < MIN_BYTES:
        return None
    if tool_name in EXACT_TOOLS:
        return None
    allow_lossy = tool_name not in _lossless_only_tools()
    kind = detect(text, tool_name, hint)
    try:
        got = _run(kind, text, query, allow_lossy)
    except Exception:  # noqa: BLE001 - a compressor bug must never break a turn
        log.warning("tool output compressor %s failed", kind, exc_info=True)
        return None
    if got is None:
        return None
    out, lossy = got
    if len(out) > len(text) * (1 - MIN_GAIN):
        return None
    return Compressed(text=out, kind=kind, lossy=lossy, before=len(text), after=len(out))


def footer(result: Compressed, result_id: str | None) -> str:
    if not result.lossy or not result_id:
        return ""
    if result.kind == JSON:
        how = (f"inspect_result(result_id=\"{result_id}\", path=…) reads any part of it (a path such as items or "
               f"items.40, then offset to page)")
    else:
        how = (f"inspect_result(result_id=\"{result_id}\", path=\"lines\", offset=0) reads it 80 lines at a time; "
               f"raise offset for more")
    return (f"\n\n[Compacted {result.kind} output, a partial view ({result.before:,} -> {result.after:,} characters). "
            f"The full original is stored: {how}.]")


def store_original(ctx: Any, tool_name: str, original: str) -> str | None:
    """Keep the original in the turn's result store; returns its result_id. JSON is kept parsed, so inspect_result's
    paths and search work on it; any other text is kept as lines."""
    results = getattr(ctx, "results", None)
    if results is None:
        return None
    rid = f"r{len(results) + 1}"
    data: Any
    try:
        data = json.loads(original) if original.lstrip()[:1] in ("{", "[") else None
    except ValueError:
        data = None
    if data is None:
        text = original[:MAX_STORED_CHARS]
        data = {"chars": len(original), "lines": text.splitlines()}
    results.append({"result_id": rid, "tool_name": tool_name, "source_tool": f"{tool_name} (full output)",
                    "compressed": True, "data": data})  # fmt: skip
    return rid


def note_savings(ctx: Any, tool_name: str, result: Compressed, model: str = "") -> None:
    """Add this compression to the turn's tally and the user's daily usage."""
    tally = getattr(ctx, "compression", None)
    if isinstance(tally, dict):
        tally["events"] = tally.get("events", 0) + 1
        tally["chars_before"] = tally.get("chars_before", 0) + result.before
        tally["chars_after"] = tally.get("chars_after", 0) + result.after
        tally["tokens_saved"] = tally.get("tokens_saved", 0) + result.tokens_saved
        by = tally.setdefault("by_kind", {})
        by[result.kind] = by.get(result.kind, 0) + result.tokens_saved
        if model:
            try:
                from app.agent.meter import cost_of

                usd = cost_of(model, result.tokens_saved, 0, 0)
            except Exception:  # noqa: BLE001
                usd = None
            if usd is not None:
                tally["usd_saved"] = round(tally.get("usd_saved", 0.0) + usd, 6)
    try:
        from app.agent import meter

        user = getattr(ctx, "user", None)
        meter.count(f"compress:{model or 'unknown'}", float(result.tokens_saved), user_id=getattr(user, "id", None))
    except Exception:  # noqa: BLE001
        log.debug("compression savings not counted", exc_info=True)
    log.info("tool output compressed: tool=%s kind=%s %d->%d chars lossy=%s", tool_name, result.kind, result.before,
             result.after, result.lossy)  # fmt: skip


def apply(ctx: Any, tool_name: str, content: Any, model: str = "") -> Any:
    """``content`` as the model should see it (unchanged when compression doesn't help)."""
    if not isinstance(content, str):
        return content
    query = getattr(ctx, "route_query", "") or getattr(ctx, "query", "") or ""
    result = compress(content, tool_name, query.split("\n\n", 1)[0][:400])
    if result is None:
        return content
    rid = store_original(ctx, tool_name, content) if result.lossy else None
    if result.lossy and rid is None:
        return content  # nowhere to keep the original: don't drop anything
    note_savings(ctx, tool_name, result, model)
    return result.text + footer(result, rid)


def middleware(ctx: Any):
    """The AgentMiddleware that compresses each tool result, or None when middleware or the switch is off."""
    try:
        from app.config import get_settings

        if not getattr(get_settings(), "tool_compression", True):
            return None
        from langchain.agents.middleware import AgentMiddleware
        from langchain_core.messages import ToolMessage
    except Exception:  # noqa: BLE001
        return None
    model = ""
    try:
        from app import llm_gateway

        model = str(getattr(llm_gateway.resolve(ctx, "agent"), "model", "") or "")
    except Exception:  # noqa: BLE001
        pass

    def _shrink(request, msg):  # noqa: ANN001
        if not isinstance(msg, ToolMessage) or not isinstance(msg.content, str):
            return msg
        name = str(getattr(msg, "name", "") or (getattr(request, "tool_call", None) or {}).get("name") or "")
        new = apply(ctx, name, msg.content, model)
        return msg if new is msg.content else msg.model_copy(update={"content": new})

    class CompressToolOutput(AgentMiddleware):
        def wrap_tool_call(self, request, handler):  # noqa: ANN001
            return _shrink(request, handler(request))

        async def awrap_tool_call(self, request, handler):  # noqa: ANN001
            return _shrink(request, await handler(request))

    return CompressToolOutput()


__all__ = ["compress", "apply", "middleware", "Compressed", "detect", "JSON", "DIFF", "HTML", "SEARCH", "CODE", "LOG", "TEXT"]
