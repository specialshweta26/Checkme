"""Whole tables for this turn, worked on inside Lumio (docs/LLD.md "Big tables").

A table over BIG_TABLE_ROWS reaches the model as a sample. Its totals used to fail on that sample, and the only way to
the rest was files on a computer. Here every page is read once, kept compressed in memory for the turn, and then:

- ``aggregate_result`` and ``group_records`` add up every row, filtered by what the user asked;
- ``compute_table`` runs the agent's own short script over the rows in Lumio's sandbox (app/jobs/script_child.py: a
  separate process without network, files or imports), so rankings, weeks and shares need no computer to start.
"""

from __future__ import annotations

import ast
import collections
import json
import logging
import subprocess
import time
import zlib
from typing import Any

from app.agent import tables

log = logging.getLogger(__name__)

MAX_INPUT = 8_000_000  # bytes of JSON one script gets
PROVIDED = {"collections": {"Counter", "defaultdict"}, "datetime": {"date", "datetime", "timedelta"}}


class PagedRows:
    """A table's rows, one compressed block per page. ``tables.all_pages`` fills it like a list; iterating yields every
    row while only one page is unpacked at a time."""

    SAMPLE = 8

    def __init__(self) -> None:
        self.blocks: list[bytes] = []
        self.sample: list = []
        self.count = 0
        self.truncated = False

    def extend(self, rows: Any) -> None:
        rows = list(rows or [])
        if not rows:
            return
        self.sample.extend(rows[: max(0, self.SAMPLE - len(self.sample))])
        self.count += len(rows)
        self.blocks.append(zlib.compress(json.dumps(rows, default=str, separators=(",", ":")).encode(), 1))

    @property
    def size(self) -> int:
        return sum(map(len, self.blocks))

    def __len__(self) -> int:
        return self.count

    def __getitem__(self, index: Any) -> Any:
        return self.sample[index]

    def __iter__(self):
        for block in self.blocks:
            yield from json.loads(zlib.decompress(block))


# Whole tables kept a few minutes for the same person, so a follow-up question doesn't read every page again.
KEEP_S, KEEP_TABLE, KEEP_ALL = 900, 8 << 20, 32 << 20
_kept: collections.OrderedDict[str, tuple[float, PagedRows]] = collections.OrderedDict()


def _keep_key(ctx, conn, rec: dict) -> str | None:
    """One person's table on one connection, by what was asked for. None when it must be read fresh."""
    from app.agent.connector_plan import digest, revision

    user = getattr(ctx.user, "id", None)
    if not user or ctx.call_impl is not None or ctx.routing.get("fresh_read") or not getattr(conn, "id", None):
        return None
    return digest([user, conn.id, revision(conn), scope(rec["tool_name"], rec["args"]), rec["data"].get("total_rows")])


def _recall(key: str | None) -> PagedRows | None:
    for old in [k for k, (until, _) in _kept.items() if until < time.monotonic()]:
        del _kept[old]
    return _kept[key][1] if key in _kept else None


def _remember(ctx, key: str | None, rec: dict, store: PagedRows) -> None:
    from app.agent import read_cache

    seconds = min(KEEP_S, read_cache.ttl_for(rec["args"], getattr(ctx.user, "timezone", None)))
    if not key or store.truncated or seconds <= 0 or store.size > KEEP_TABLE:
        return
    _kept[key] = (time.monotonic() + seconds, store)
    while sum(s.size for _, s in _kept.values()) > KEEP_ALL:
        _kept.popitem(last=False)


def stored(ctx, rid) -> PagedRows | None:
    return (getattr(ctx, "tables", None) or {}).get(rid)


PAGING = {"limit", "offset", "page", "pagesize", "perpage", "skip", "start", "top", "cursor", "pagetoken", "maxrows", "maxresults"}


def scope(tool: str, args: dict) -> str:
    """What a read asks for, without which page of it: two pages of one table have the same scope."""
    from app.agent import arg_repair
    from app.agent.approval import nested_actions
    from app.agent.connector_plan import digest

    sent = arg_repair.inner(tool, args)[1]
    return digest([nested_actions(tool, args)[0], {k: v for k, v in sent.items() if k.replace("_", "").lower() not in PAGING}])


def seen(ctx, slug: str, tool: str, args: dict, total: int) -> tuple[str, bool] | None:
    """(result id, whether it is the same request) of a big table this turn already has: another page of it, or the
    same action with changed arguments that left every row in, so the source ignored them."""
    from app.agent.approval import nested_actions

    for rec in reversed(ctx.results):
        data = rec.get("data")
        if (rec.get("connector_slug") != slug or not isinstance(data, dict) or not data.get("big_table")
                or nested_actions(rec["tool_name"], rec["args"])[0] != nested_actions(tool, args)[0]):  # fmt: skip
            continue
        same = scope(rec["tool_name"], rec["args"]) == scope(tool, args)
        if same or data.get("total_rows") == total:
            return data.get("same_table_as") or rec["result_id"], same
    return None


async def whole(ctx, rec: dict | None) -> PagedRows | None:
    """Every row of a table that came back as a sample; None when the result already holds its rows. Later pages are the
    same read with the same arguments the user's permissions already allowed this turn."""
    from app.agent import arg_repair, deep
    from app.agent.approval import canonical_args, nested_actions
    from app.agent.connector_plan import refresh, revision
    from app.connectors import mcp_policy

    data = (rec or {}).get("data")
    if not isinstance(data, dict) or not data.get("big_table"):
        return None
    async with ctx.tables_lock:
        rid = rec["result_id"]
        if rid not in ctx.tables:  # another page of a table already read whole
            mine = (rec["connector_slug"], scope(rec["tool_name"], rec["args"]))
            twin = next((r["result_id"] for r in ctx.results if r.get("result_id") in ctx.tables
                         and (r["connector_slug"], scope(r["tool_name"], r["args"])) == mine), None)  # fmt: skip
            if twin:
                ctx.tables[rid] = ctx.tables[twin]
        if rid in ctx.tables:
            return _complete(ctx, rec, ctx.tables[rid])
        await refresh(ctx)
        conn = ctx.connectors.get(rec.get("connector_slug"))
        if conn is None or (rec.get("period_revision") and revision(conn) != rec["period_revision"]):
            raise ValueError("The connector changed since this read; read it again.")
        key = _keep_key(ctx, conn, rec)
        kept = _recall(key)
        if kept is not None:
            log.info("whole table rows=%d kept from an earlier answer", len(kept))
            ctx.tables[rid] = kept
            return _complete(ctx, rec, kept)
        tool, args = rec["tool_name"], rec["args"]
        inner_key, base, as_text = arg_repair.inner(tool, args)

        async def call(page_args: dict) -> Any:
            return await deep.invoke_named(ctx.db, ctx.user, conn, tool, arg_repair.wrap(args, inner_key, page_args, as_text), ctx.attachments)

        if ctx.progress is not None:
            await ctx.progress.emit(f"Reading all {data.get('total_rows')} rows", kind="tool", tool=tool)
        first = ctx.gateway_args.get(("__first__", rec["connector_slug"], tool, canonical_args(args)))
        first = first if first is not None else await call(base)
        if tables._num(tables._flat(first), ("offset",)):  # the sample was a later page: read from the first row
            base = {**base, "offset": 0}
            first = await call(base)
        store = PagedRows()
        began = time.monotonic()
        with mcp_policy.reading(nested_actions(tool, args)[0]):  # the same limits as any other read of this source
            merged = await tables.all_pages(first, base, call, store)
        if "read_started" in ctx.routing:  # time spent on the rows is not the model going round in circles
            ctx.routing["read_started"] += time.monotonic() - began
        log.info("whole table rows=%s of %s ms=%d", len(store), data.get("total_rows"), (time.monotonic() - began) * 1000)
        if not len(store):
            raise ValueError("The table's pages could not be read; try again.")
        store.truncated = bool(isinstance(merged, dict) and merged.get("truncated"))
        ctx.tables[rid] = store
        _remember(ctx, key, rec, store)
        return _complete(ctx, rec, store)


def _complete(ctx, rec: dict, store: PagedRows) -> PagedRows:
    """It was only a sample; now every row is here, so it is no longer noted as partial."""
    from app.agent import coverage

    if not store.truncated:
        rec.pop("coverage_issue", None)
        coverage.settle(ctx, rec["tool_name"], rec["args"])
    return store


def _strip_imports(code: str) -> str:
    """Names the sandbox already provides may be imported out of habit; every other import is refused by the check."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code  # the check gives the plain reason
    body = [n for n in tree.body if not (isinstance(n, ast.ImportFrom) and {a.name for a in n.names} <= PROVIDED.get(n.module or "", set())
                                         and not any(a.asname for a in n.names))]  # fmt: skip
    if len(body) == len(tree.body):
        return code
    tree.body = body
    return ast.unparse(tree)


def _rows(ctx, rec: dict, where: dict, columns: list) -> Any:
    source = stored(ctx, rec["result_id"])
    for row in source if source is not None else tables.find_rows(rec.get("data")):
        if all(tables._matches(tables._cell(row, c), w) for c, w in where.items()):
            yield {c: tables._cell(row, c) for c in columns} if columns and isinstance(row, dict) else row


async def compute(ctx, code: str, result_ids: list[str], where: dict | None = None, columns: list | None = None) -> dict:
    from app.agent import injection
    from app.jobs import builtin
    from app.workflows import sandbox

    code = _strip_imports(code or "")
    try:
        sandbox.check(code)
    except sandbox.CodeError as exc:
        return {"error": str(exc), "next": "Fix the script. For packages, charts or files use run_code on the computer."}
    found: dict[str, list] = {}
    size, cut = 0, []
    for rid in list(dict.fromkeys(result_ids or []))[:4]:
        rec = next((r for r in ctx.results if r.get("result_id") == rid), None)
        if rec is None:
            return {"error": f"No stored result {rid}. call_tool first."}
        try:
            store = await whole(ctx, rec)
        except ValueError as exc:
            return {"error": str(exc)}
        if store is not None and store.truncated:
            cut.append(rid)
        rows = []
        for row in _rows(ctx, rec, where or {}, columns or []):
            size += len(json.dumps(row, default=str)) + 1
            if size > MAX_INPUT:
                return {"error": f"Too many rows for one script (over {MAX_INPUT // 1_000_000} MB).",
                        "next": "Pass where to keep only the rows asked about, and columns with just the ones the script uses."}
            rows.append(row)
        if not rows:
            seen = store.sample[:3] if store is not None else tables.find_rows(rec.get("data"))[:3]
            return {"error": f"No rows of {rid} match.", "sample_rows": seen, "next": "Check the filter's column and spelling. This does not prove zero."}
        found[rid] = rows
    if not found:
        return {"error": "Name at least one result_id."}
    payload = json.dumps(dict(code=code, responses=[], tables=found, builtins=sandbox.SAFE_BUILTINS), default=str).encode()
    try:
        async with builtin.SLOT:
            out = await builtin.invoke({"operation": "isolated_python"}, payload)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        log.info("table script did not finish", exc_info=True)
        out = {"error": "The script did not finish (time or memory)."}
    if "stdout" not in out:
        return {"error": str(out.get("error") or "The script failed."),
                "next": "Fix the script (rows and tables[result_id] are plain lists of rows), or use aggregate_result. Only if it needs packages or files: table_to_computer, then run_code."}
    result = {"stdout": out["stdout"], "rows_used": {k: len(v) for k, v in found.items()}}
    if cut:
        result["scope_warning"] = f"{', '.join(cut)}: the table is larger than Lumio reads at once, so these figures cover only part of it."
    ctx.derived.append({"source_tool": "compute_table", "args": {"result_ids": list(found), "where": where}, "data": {"lines": out["stdout"].splitlines()}})
    return injection.guard(result, "table calculation", ctx)


def tool(ctx):
    from langchain_core.tools import StructuredTool

    async def compute_table(code: str, result_ids: list[str], where: dict | None = None, columns: list[str] | None = None) -> str:
        """Run a short Python script over stored results inside Lumio (no computer to start). Use it when the answer needs
        its own calculation: a ranking, a share, week by week, two tables joined, or a table the source could not filter.
        A result shown as a sample is read whole first. The script sees rows (a plain list: the first
        result's rows) and tables[result_id] (the same kind of list, not the whole answer); print the figures the answer needs. where keeps matching rows ({column: value, [values] or
        {"gte": x, "lte": y}}), columns keeps only those columns. Counter, defaultdict, date, datetime and timedelta are
        ready to use (date.fromisoformat for dates), with the usual built-ins; no imports, files or network."""
        ctx.used_tools.append("compute_table")
        return json.dumps(await compute(ctx, code, result_ids, where, columns), default=str)

    return StructuredTool.from_function(coroutine=compute_table, name="compute_table", description=compute_table.__doc__)
