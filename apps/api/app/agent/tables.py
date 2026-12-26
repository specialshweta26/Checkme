"""Whole tables from a connector (docs/LLD.md "Paged tables").

Some tools answer a big table a page at a time (``totalRows``, ``offset``, ``limit``, ``hasMore``) with rows as plain
arrays. Another MCP client read every page and added the rows up with code; Lumio read only the first page. Here:

- ``all_pages`` fetches the remaining pages of a paged answer and merges the rows;
- ``aggregate`` filters, groups and sums a stored table (rows as arrays or objects), so totals come from every row and
  never from the model adding up a sample. It is fixed arithmetic, not code the model writes.
"""

from __future__ import annotations

import asyncio
import json
import re
import logging
from collections import defaultdict
from typing import Any, Awaitable, Callable

log = logging.getLogger(__name__)

# Defaults; TABLE_MAX_PAGES, TABLE_MAX_ROWS, TABLE_PAGE_ROWS and TABLE_PAGE_CONCURRENCY override them.
MAX_PAGES = 400
MAX_ROWS = 100_000
PAGE_ROWS = 5000  # asked for on later pages; a tool that caps lower simply returns fewer
PAGE_CONCURRENCY = 6
PAGE_FALLBACK = 500  # tried when a tool refuses the bigger page, before its first page's own size
_MORE = ("hasMore", "has_more", "more")
_TOTAL = ("totalRows", "total_rows", "total", "totalCount", "total_count", "count")
_LIST_KEYS = ("data", "rows", "items", "results", "records")


def _rows_key(page: dict) -> str | None:
    for key in _LIST_KEYS:
        if isinstance(page.get(key), list):
            return key
    lists = [k for k, v in page.items() if isinstance(v, list)]
    return lists[0] if len(lists) == 1 else None


def _num(page: dict, keys: tuple) -> int | None:
    for key in keys:
        value = page.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


_CURSORS = {"nextCursor":"cursor","next_cursor":"cursor","nextPageToken":"pageToken","next_page_token":"page_token"}


def _flat(page):
    if not isinstance(page,dict) or not isinstance(page.get("pagination"),dict):
        return page
    meta=page["pagination"]
    return {**{k:meta[k] for k in (*_MORE,*_CURSORS,*_TOTAL,"limit","offset") if k in meta},**{k:v for k,v in page.items() if k!="pagination"}}


def valid_page(first, page, key, at=None):
    if not isinstance(page, dict) or not isinstance(page.get(key),list):
        return False
    if page.get("ok") is False or page.get("success") is False or any(
        page.get(k) for k in ("error","errors","isError","args_ignored","sampled","is_sample","truncated","partial")
    ):
        return False
    if at is not None and page.get("offset",at) != at:
        return False
    if page.get("returnedRows",len(page[key])) != len(page[key]):
        return False
    return all(page.get(k)==first[k] for k in ("columns","key","filters","window","search","from","to","snapshot_id") if k in first)


def cut_text(page: Any) -> bool:
    """An answer that is the beginning of a JSON table, broken off: the source ends its answers at a fixed length."""
    return isinstance(page, dict) and isinstance(page.get("text"), str) and page["text"].lstrip().startswith(("{", "["))


def salvage(page: Any) -> dict | None:
    """The complete rows at the start of a table the source broke off, with the fields before them; None when there are
    none. Used when the source has no way to ask for less."""
    if not cut_text(page):
        return None
    text, read = page["text"], json.JSONDecoder().raw_decode
    space = re.compile(r"[\s,]*")
    out: dict = {}
    at = space.match(text).end()
    named = text[at] == "{"
    at += 1
    try:
        while True:
            key = "rows"
            if named:
                key, at = read(text, space.match(text, at).end())
                at = re.compile(r"\s*:\s*").match(text, at).end()
            if named and text[at] != "[":
                out[key], at = read(text, at)
                continue
            rows: list = []
            at += 1 if named else 0
            try:
                while text[(at := space.match(text, at).end())] != "]":
                    row, at = read(text, at)
                    rows.append(row)
            except (ValueError, IndexError):
                if not rows or not isinstance(rows[0], (dict, list)):
                    return None
                return {**out, key: rows, "truncated": True, "complete_rows": len(rows),
                        "note": f"The source ended its answer at its size limit, inside {key}: its first {len(rows)} rows are complete "
                                f"and in the source's own order; later rows are missing. Lists before {key} are whole. For the "
                                "rest, or a total, ask again with a filter or a shorter period."}  # fmt: skip
            out[key] = rows
            at += 1
            if not named:
                return None
    except (ValueError, IndexError, AttributeError, TypeError):
        return None


def smaller(first: Any, key: str | None, page: Any, asked: int) -> int | None:
    """The page size to ask for after a page came back cut off mid-text (``mcp_client.result_payload`` then has only its
    text): some sources end every answer at a fixed length, so a big page is never whole. Sized from the first page's
    rows to 85% of what did arrive; None when the page failed for another reason or can't be smaller."""
    if not cut_text(page) or not key or asked <= 1:
        return None  # a message or an error is not a table that was cut
    got = len(page["text"]) + (page["truncated"] if type(page.get("truncated")) is int else 0)
    rows = first.get(key) or []
    if not rows:
        return None
    row = len(json.dumps(rows, default=str, ensure_ascii=False, indent=1)) / len(rows)
    return max(1, min(int(got * 0.85 / row), asked // 2))


async def cursor_pages(first,args,call,spool,token):
    max_pages,max_rows,_,_=_limits()
    key=_rows_key(first)
    rows=spool if spool is not None else []
    rows.extend(first[key])
    seen=set()
    pages=1
    page=first
    param=_CURSORS[token]
    while page.get(token) and pages<max_pages and len(rows)<max_rows:
        value=page[token]
        if not isinstance(value,(str,int)) or value in seen:
            break
        seen.add(value)
        try:
            nxt=_flat(await call({**args,param:value}))
        except Exception:
            break
        if not valid_page(first,nxt,key) or nxt.get(token)==value:
            break
        page=nxt
        rows.extend(page[key])
        pages+=1
    total=_num(first,("totalRows","total_rows","totalCount","total_count"))
    cut=bool(args.get(param) or page.get(token) or any(page.get(k) for k in _MORE)
             or len(rows)>max_rows or total is not None and total!=len(rows))
    out={**first,key:rows[:max_rows],"pages_fetched":pages,"returnedRows":min(len(rows),max_rows)}
    if cut:
        out["truncated"]=True
    else:
        out.pop(token,None)
        for k in _MORE:
            if k in out:
                out[k]=False
    return out


def is_paged(page: Any) -> bool:
    if not isinstance(page, dict) or _rows_key(page) is None:
        return False
    meta=page.get("pagination")
    if isinstance(meta,dict) and ("offset" in meta or any(k in meta for k in _CURSORS)):
        return is_paged(_flat(page))
    if any(page.get(k) for k in _CURSORS) or any(page.get(k) is True for k in _MORE):
        return True
    total, offset = _num(page, _TOTAL), _num(page, ("offset",))
    rows = page.get(_rows_key(page)) or []
    return total is not None and offset is not None and offset + len(rows) < total


def _limits() -> tuple[int, int, int, int]:
    """(max pages, max rows, rows asked per page, pages fetched at once), from the settings."""
    try:
        from app.config import get_settings

        st = get_settings()
        return (int(getattr(st, "table_max_pages", MAX_PAGES) or MAX_PAGES), int(getattr(st, "table_max_rows", MAX_ROWS) or MAX_ROWS),
                int(getattr(st, "table_page_rows", PAGE_ROWS) or PAGE_ROWS),
                max(1, int(getattr(st, "table_page_concurrency", PAGE_CONCURRENCY) or 1)))  # fmt: skip
    except Exception:  # noqa: BLE001
        return MAX_PAGES, MAX_ROWS, PAGE_ROWS, PAGE_CONCURRENCY


def windowed(page: Any) -> bool:
    """A tool that filters inside fixed windows: ``offset`` / ``limit`` step through the whole table and only the rows
    of each window that match come back, so a page can be short or empty while ``hasMore`` is still true, and its
    ``totalRows`` counts that window's matches, not the table. Told apart by the page itself: it asked for ``limit``
    rows, got fewer, and says more follow."""
    if not isinstance(page, dict) or not any(page.get(k) is True for k in _MORE):
        return False
    key, limit = _rows_key(page), _num(page, ("limit",))
    if not key or not limit or limit<1:
        return False
    n=len(page[key])
    # Some providers count matches inside each window, even when the first is full.
    return n < limit or (n == limit and _num(page,_TOTAL)==n)


async def _windowed_pages(first: dict, args: dict, call, max_pages: int, max_rows: int, page_rows: int, concurrency: int,
                          spool: "SpoolRows | None" = None) -> dict:
    """Every window of a window-filtered table (see ``windowed``): the offset steps by the window, empty windows are
    passed over, and reading stops at the first window that says nothing follows. Windows are read several at a time
    and merged in order, so the rows are the same as reading one by one."""
    key = _rows_key(first) or "data"
    rows: Any = spool if spool is not None else []
    rows.extend(first.get(key) or [])
    start = _num(first, ("offset",)) or 0
    window = max(_num(first, ("limit",)) or 1, page_rows)
    at = start + (_num(first, ("limit",)) or 0)
    pages, more = 1, True

    async def fetch(offset: int) -> tuple[list | None, bool, int]:
        size = window
        for _ in range(4):
            try:
                page = _flat(await call({**args, "offset": offset, "limit": size}))
            except Exception:  # noqa: BLE001
                log.info("window at offset %s failed", offset, exc_info=True)
                return None, False, 0
            less = smaller(first, key, page, size)
            if less is None:
                break
            size = less
        if not valid_page(first,page,key,offset) or not any(type(page.get(k)) is bool for k in _MORE):
            return None, False, 0
        if _num(page,("limit",)) is not None and page["limit"]<=0:
            return None,False,0
        got = list(page.get(key) or [])
        return got, any(page.get(k) is True for k in _MORE), _num(page, ("limit",)) or size

    while more and pages < max_pages and len(rows) < max_rows:
        n = max(1, min(concurrency, max_pages - pages))
        starts = [at + i * window for i in range(n)]
        batch = await asyncio.gather(*(fetch(o) for o in starts))
        for offset, (got, page_more, size) in zip(starts, batch):
            if got is None:
                got,page_more,size=await fetch(offset)
                if got is None:
                    break
            rows.extend(got)
            pages += 1
            if not page_more:
                more=False
                break
            if size != window:  # the tool caps windows lower: continue from here with its size
                window, at = size, offset + size
                break
            at = offset + window
        if got is None:
            break
    cut = more or len(rows)>max_rows
    merged = {**first, key: list(rows[:max_rows]), "returnedRows": min(len(rows), max_rows), "offset": start, "pages_fetched": pages,
              "windowed": True}  # fmt: skip
    for k in _TOTAL:
        if k in merged:
            merged[k] = min(len(rows), max_rows)  # the window counts meant nothing as a total
    for flag in _MORE:
        if flag in merged:
            merged[flag] = bool(cut)
    if cut:
        merged["truncated"] = True
        merged["cut_at_limit"] = pages >= max_pages or len(rows)>=max_rows
    return merged


class SpoolRows:
    """Rows of a table being read, kept in memory while small; past ``keep`` rows every page goes to ``write(part, rows)``
    (a file on the computer) and is dropped, so a 100,000-row table never sits in the server's memory. Behaves like the
    list ``all_pages`` builds: ``extend``, ``len`` and slicing (which then sees the sample rows)."""

    SAMPLE = 8

    def __init__(self, write: Callable[[int, list], Awaitable[Any]], keep: int):
        self.write, self.keep = write, keep
        self.buffer: list = []
        self.sample: list = []
        self.count = 0
        self.parts = 0
        self.tasks: list = []
        self.spilled = False

    def _spill(self, rows: list) -> None:
        self.parts += 1
        self.tasks.append(asyncio.ensure_future(self.write(self.parts, rows)))

    def extend(self, rows: Any) -> None:
        rows = list(rows or [])
        if not rows:
            return
        if len(self.sample) < self.SAMPLE:
            self.sample.extend(rows[: self.SAMPLE - len(self.sample)])
        self.count += len(rows)
        if self.spilled:
            self._spill(rows)
            return
        self.buffer.extend(rows)
        if len(self.buffer) > self.keep:
            self.spilled = True
            held, self.buffer = self.buffer, []
            self._spill(held)

    def __len__(self) -> int:
        return self.count

    def __getitem__(self, index: Any) -> Any:
        return (self.buffer if not self.spilled else self.sample)[index]

    def __iter__(self):
        return iter(self.buffer if not self.spilled else self.sample)

    async def flush(self) -> bool:
        """Wait for every page to be written; False if any write failed."""
        done = await asyncio.gather(*self.tasks, return_exceptions=True)
        return not any(isinstance(r, BaseException) or (isinstance(r, dict) and (r.get("error") or r.get("ok") is False)) for r in done)


async def all_pages(first: Any, args: dict, call: Callable[[dict], Awaitable[Any]], spool: "SpoolRows | None" = None) -> Any:
    """``first`` with every remaining page's rows added. ``args`` are the arguments of the first call (the paging
    parameters are set on them for each later page); ``call(args)`` runs the tool. Stops at the page and row limits.

    The second page is read on its own: it shows how many rows the tool really returns per page. After that pages are
    read ``TABLE_PAGE_CONCURRENCY`` at a time and merged in order, with or without a total: a table that only says
    ``hasMore`` is read ahead, and reading stops at its first empty, short or last page (at most a few calls past
    the end are wasted). A short page in the middle moves the next batch to the right offset, and a page that fails
    is read again in order, so the merged table is the same as reading page by page."""
    if not is_paged(first):
        return first
    meta=first.get("pagination")
    if isinstance(meta,dict) and ("offset" in meta or any(k in meta for k in _CURSORS)):
        fields=(*_MORE,*_CURSORS,*_TOTAL,"limit","offset")
        flat=_flat(first)
        merged=await all_pages(flat,args,call,spool)
        return {**merged,"pagination":{k:v for k,v in meta.items() if k not in fields}}
    if not valid_page(first,first,_rows_key(first)):
        return {**first,"truncated":True}
    max_pages, max_rows, page_rows, concurrency = _limits()
    for token in _CURSORS:
        if first.get(token):
            return await cursor_pages(first,args,call,spool,token)
    if windowed(first):
        return await _windowed_pages(first, args, call, max_pages, max_rows, page_rows, concurrency, spool)
    key = _rows_key(first)
    rows: Any = spool if spool is not None else []
    rows.extend(first.get(key) or [])
    total = _num(first, _TOTAL)
    first_limit = _num(first, ("limit",))
    start = _num(first, ("offset",)) or 0
    limit = max(first_limit or len(rows) or 1, page_rows)
    offset = start + len(rows)
    pages = 1

    async def fetch(at: int, size: int) -> tuple[list | None, bool]:
        """(rows or None when the call failed, whether the page says more follow)."""
        nonlocal limit
        sizes = [size, *([PAGE_FALLBACK] if (first_limit or size) < PAGE_FALLBACK < size else []), first_limit]
        cuts = 0
        while sizes:
            attempt = sizes.pop(0)
            if not attempt:
                continue
            try:
                page = _flat(await call({**args, "offset": at, "limit": attempt}))
            except Exception:  # noqa: BLE001 - a tool that refuses the bigger page gets its own size
                if sizes and sizes[0] and sizes[0] != attempt:
                    limit = sizes[0]
                    continue
                log.info("page at offset %s failed", at, exc_info=True)
                return None, False
            less = smaller(first, key, page, attempt) if cuts < 4 else None
            if less:  # the source ends its answers at a fixed length: ask for as many rows as fit
                cuts += 1
                limit = min(limit, less)
                sizes = [less]
                continue
            if not valid_page(first,page,key,at):
                log.info("page at offset %s (%s rows asked) was not a page of this table: %s", at, attempt,
                         sorted(page)[:12] if isinstance(page, dict) else type(page).__name__)  # fmt: skip
                return None,False
            got=page[key]
            if total is not None and _num(page,_TOTAL) not in (None,total):
                return None,False
            if total is None and not any(type(page.get(k)) is bool for k in _MORE):
                return None,False
            if "offset" not in page and got and got==first[key]:
                return None,False
            return got, is_paged(page) or (total is not None and at+len(got)<total)
        return None, False

    def room() -> bool:
        return pages < max_pages and len(rows) < max_rows and (total is None or offset < total)

    more = True
    step = 0
    if room():  # the second page, on its own
        got, more = await fetch(offset, limit)
        if got is None:
            got,more=await fetch(offset,limit)
        if got:
            rows.extend(got)
            offset += len(got)
            pages += 1
            step = len(got)
        else:
            more = got is None or more
    failed = not step and more
    while more and step and room():
        step = min(step, limit)  # a page that had to be asked for in fewer rows sets the pace of the next ones
        n = min(concurrency, max_pages - pages)
        if total is not None:
            n = min(n, -(-(min(total, start + max_rows) - offset) // step))
        starts = [offset + i * step for i in range(max(1, n))]
        sem = asyncio.Semaphore(concurrency)

        async def one(at: int):
            async with sem:
                return await fetch(at, min(limit, step))

        batch = await asyncio.gather(*(one(at) for at in starts))
        for at, (got, page_more) in zip(starts, batch):
            if at != offset:
                break  # a short page before this one: the next batch starts at the right offset
            if got is None:
                got, page_more = await fetch(offset, min(limit, step))  # read again, in order
                if got is None:
                    failed=True
                    more = False
                    break
            if not got:
                failed=page_more
                more = False
                break
            rows.extend(got)
            offset += len(got)
            pages += 1
            if not page_more:
                more = False
                break
            if not room():
                break
    # Stopped by the page or row limit while the table went on: say so, so the answer isn't taken as the whole table.
    cut = failed or more or len(rows)>max_rows or (total is not None and len(rows)!=total)
    count = min(len(rows), max_rows)
    rows = rows[:max_rows]
    merged = {**first, key: rows, "returnedRows": count, "offset": start, "pages_fetched": pages}
    for flag in _MORE:
        if flag in merged:
            merged[flag] = bool(cut)
    if cut:
        merged["truncated"] = True
        merged["note"] = (f"Only the first {len(rows)} rows were read (the limit is TABLE_MAX_ROWS={max_rows} rows, "
                          f"TABLE_MAX_PAGES={max_pages} pages); the table has more. Narrow the request (dates, filters, a "
                          "grouped or summary tool) for complete totals, or say the figures cover only these rows.")  # fmt: skip
    return merged


# --- adding up a stored table ---------------------------------------------------------------------------------------


HEADERS = {"cols", "columns", "headers"}


def find_rows(data: Any) -> list:
    """The biggest list of rows in a result."""
    best: list = []

    def walk(v: Any, depth: int = 0) -> None:
        nonlocal best
        if depth > 6:
            return
        if isinstance(v, list):
            if len(v) > len(best) and v and isinstance(v[0], (list, dict)):
                best = v
            for x in v[:5]:
                walk(x, depth + 1)
        elif isinstance(v, dict):
            # A table with its own column headers beside it: a wide, short one has more headers than rows.
            labelled = isinstance(v.get("rows"), list) and v["rows"] and isinstance(v["rows"][0], (list, dict))
            for k, x in v.items():
                if not (labelled and str(k).casefold() in HEADERS):
                    walk(x, depth + 1)

    walk(data)
    return best


def _cell(row: Any, col: Any) -> Any:
    if isinstance(row, list):
        try:
            return row[int(col)]
        except (ValueError, TypeError, IndexError):
            return None
    if isinstance(row, dict):
        return row.get(str(col))
    return None


def _matches(value: Any, want: Any) -> bool:
    if isinstance(want, list):
        return any(_matches(value, w) for w in want)
    if isinstance(want, dict):
        if value is None:
            return False
        for op, bound in want.items():
            try:
                x, y = float(value), float(bound)
            except (TypeError, ValueError):
                x, y = str(value), str(bound)
            if (op == "gte" and not x >= y) or (op == "lte" and not x <= y) or (op == "gt" and not x > y) or (op == "lt" and not x < y):
                return False
        return True
    return str(value).strip().lower() == str(want).strip().lower()


def aggregate(data: Any, where: dict | None = None, group_by: list | None = None, sums: list | None = None, top: int = 50, rows: Any = None) -> dict:
    """Totals over every row: rows kept by ``where`` ({column: value, [values] or {"gte", "lte"}}), grouped by
    ``group_by`` columns, with ``sums`` columns added up and a row count. Columns are indexes for array rows, keys for
    object rows. ``rows`` gives every row of a table that ``data`` only samples (table_store.PagedRows)."""
    rows = rows if rows is not None else find_rows(data)
    if not len(rows):
        return {"error": "No table of rows in this result."}
    sums = list(sums or [])
    groups: dict = defaultdict(lambda: [0, [0.0] * len(sums)])
    matched = 0
    for r in rows:  # one at a time: a big table is unpacked page by page, never held whole
        if not all(_matches(_cell(r, c), w) for c, w in (where or {}).items()):
            continue
        matched += 1
        key = tuple(_cell(r, c) for c in (group_by or []))
        g = groups[key]
        g[0] += 1
        for i, c in enumerate(sums):
            v = _cell(r, c)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                g[1][i] += v
    total = [round(sum(g[1][i] for g in groups.values()), 2) for i in range(len(sums))]
    out = [{"group": dict(zip([str(c) for c in (group_by or [])], k)), "rows": g[0],
            "sums": {str(c): round(g[1][i], 2) for i, c in enumerate(sums)}} for k, g in groups.items()]  # fmt: skip
    out.sort(key=lambda x: -(x["sums"][str(sums[0])] if sums else x["rows"]))
    return {"rows_in_table": len(rows), "rows_matched": matched, "totals": {str(c): total[i] for i, c in enumerate(sums)},
            "groups": out[: max(1, int(top or 50))], "groups_total": len(out),
            "sample_rows": rows[:3]}  # fmt: skip
