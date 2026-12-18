"""One compressor per kind of tool output. Each returns ``(text, lossy)``, or None when it has nothing to gain.

Lossless compressors (JSON tables, whitespace) keep every value. Lossy ones drop text the model rarely needs (markup,
repeated log lines, unchanged diff context, long function bodies); the caller keeps the original so it can be read back.
"""

from __future__ import annotations

import html as html_lib
import json
import re
from collections import OrderedDict
from typing import Any

# JSON
TABLE_MIN_ROWS = 5  # a list of at least this many objects becomes a table
TABLE_KEY_SHARE = 0.6  # ... when their keys mostly agree
JSON_HEAD_ROWS = 30
JSON_TAIL_ROWS = 10
JSON_LOSSY_ROWS = 60  # a table longer than this keeps its head, tail and rows that look like errors
# Logs
LOG_HEAD = 25
LOG_TAIL = 40
LOG_KEEP_CONTEXT = 2
LOG_MAX_LINES = 120
# Search
SEARCH_PER_FILE = 5
SEARCH_FILES = 40
# Code
CODE_MIN_LINES = 150
# Text
TEXT_LIMIT = 12000
TEXT_TAIL = 2500

_ERRORISH = re.compile(r"\b(error|errors|fail|failed|failure|fatal|exception|traceback|panic|denied|refused|timeout|"
                       r"timed out|warn|warning|critical|assert)", re.I)  # fmt: skip
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


# ---------------------------------------------------------------- JSON


def _tabulate(value: Any) -> Any:
    """Lists of similar objects become {"columns": [...], "rows": [[...]]}: the same values without repeating each key
    on every row. Nothing is dropped."""
    if isinstance(value, dict):
        return {k: _tabulate(v) for k, v in value.items()}
    if not isinstance(value, list):
        return value
    items = [_tabulate(v) for v in value]
    dicts = [v for v in items if isinstance(v, dict)]
    if len(items) < TABLE_MIN_ROWS or len(dicts) != len(items):
        return items
    columns: "OrderedDict[str, int]" = OrderedDict()
    for d in dicts:
        for k in d:
            columns[k] = columns.get(k, 0) + 1
    common = sum(1 for n in columns.values() if n >= TABLE_KEY_SHARE * len(dicts))
    if not columns or common < TABLE_KEY_SHARE * len(columns):
        return items
    cols = list(columns)
    missing = object()
    rows = []
    for d in dicts:
        row = [d.get(c, missing) for c in cols]
        rows.append([None if v is missing else v for v in row])
    return {"_table": True, "columns": cols, "rows": rows}


def _errorish_row(row: Any) -> bool:
    return bool(_ERRORISH.search(json.dumps(row, default=str)[:2000]))


def _trim_tables(value: Any, cut: list[int]) -> Any:
    if isinstance(value, dict):
        if value.get("_table") and isinstance(value.get("rows"), list) and len(value["rows"]) > JSON_LOSSY_ROWS:
            rows = value["rows"]
            head, tail = rows[:JSON_HEAD_ROWS], rows[-JSON_TAIL_ROWS:]
            middle = rows[JSON_HEAD_ROWS:-JSON_TAIL_ROWS]
            flagged = [r for r in middle if _errorish_row(r)][:20]
            cut[0] += len(middle) - len(flagged)
            return {**value, "rows": head + flagged + tail, "rows_total": len(rows),
                    "rows_omitted": len(middle) - len(flagged)}  # fmt: skip
        return {k: _trim_tables(v, cut) for k, v in value.items()}
    if isinstance(value, list):
        return [_trim_tables(v, cut) for v in value]
    return value


def compress_json(text: str, limit: int, allow_lossy: bool = True) -> tuple[str, bool] | None:
    try:
        data = json.loads(text)
    except ValueError:
        return None
    table = _tabulate(data)
    out = json.dumps(table, ensure_ascii=False, separators=(",", ":"), default=str)
    lossy = False
    if allow_lossy and len(out) > limit:
        cut = [0]
        trimmed = _trim_tables(table, cut)
        if cut[0]:
            out = json.dumps(trimmed, ensure_ascii=False, separators=(",", ":"), default=str)
            lossy = True
    return out, lossy


# ---------------------------------------------------------------- HTML

_DROP_BLOCKS = re.compile(r"<(script|style|noscript|svg|head|template|iframe)\b.*?</\1\s*>", re.I | re.S)
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_BLOCK = re.compile(r"</?(p|div|br|li|ul|ol|tr|table|section|article|header|footer|h[1-6]|pre|blockquote|nav|main|"
                    r"aside|form|dd|dt|hr)\b[^>]*>", re.I)  # fmt: skip
_CELL = re.compile(r"</?(td|th)\b[^>]*>", re.I)
_ANCHOR = re.compile(r"<a\b[^>]*\bhref=[\"']([^\"'#][^\"']*)[\"'][^>]*>(.*?)</a>", re.I | re.S)
_ANY_TAG = re.compile(r"<[^>]+>")


def compress_html(text: str) -> tuple[str, bool] | None:
    s = _COMMENT.sub(" ", _DROP_BLOCKS.sub(" ", text))
    links: list[str] = []

    def link(m: re.Match) -> str:
        label = _ANY_TAG.sub("", m.group(2)).strip()
        href = m.group(1).strip()
        if label and href.startswith(("http", "/")) and len(links) < 40:
            links.append(f"{label[:80]} -> {href[:200]}")
        return " " + label + " "

    s = _ANCHOR.sub(link, s)
    s = _CELL.sub(" | ", s)
    s = _BLOCK.sub("\n", s)
    s = html_lib.unescape(_ANY_TAG.sub(" ", s))
    lines = [re.sub(r"[ \t ]+", " ", ln).strip(" |") for ln in s.splitlines()]
    body = "\n".join(ln for ln in lines if ln)
    body = re.sub(r"\n{3,}", "\n\n", body)
    if links:
        body += "\n\nLinks:\n" + "\n".join(links)
    return body, True


# ---------------------------------------------------------------- logs


def _dedupe(lines: list[str]) -> list[str]:
    out: list[str] = []
    prev, n = None, 0
    for ln in lines:
        if ln == prev:
            n += 1
            continue
        if n:
            out.append(f"  [previous line repeated {n} more times]")
        out.append(ln)
        prev, n = ln, 0
    if n:
        out.append(f"  [previous line repeated {n} more times]")
    return out


def compress_log(text: str) -> tuple[str, bool] | None:
    raw = _ANSI.sub("", text).replace("\r\n", "\n")
    # Progress bars redraw with \r: only the last state of each line matters.
    lines = [ln.rsplit("\r", 1)[-1].rstrip() for ln in raw.split("\n")]
    lines = _dedupe(lines)
    lossy = len(lines) != len(text.split("\n")) or "\r" in text
    if len(lines) <= LOG_MAX_LINES:
        return "\n".join(lines), lossy
    keep = set(range(LOG_HEAD)) | set(range(len(lines) - LOG_TAIL, len(lines)))
    for i, ln in enumerate(lines):
        if _ERRORISH.search(ln):
            keep.update(range(max(0, i - LOG_KEEP_CONTEXT), min(len(lines), i + LOG_KEEP_CONTEXT + 1)))
    out, gap = [], 0
    for i, ln in enumerate(lines):
        if i in keep:
            if gap:
                out.append(f"  [... {gap} lines ...]")
                gap = 0
            out.append(ln)
        else:
            gap += 1
    if gap:
        out.append(f"  [... {gap} lines ...]")
    return "\n".join(out), True


# ---------------------------------------------------------------- search hits

_HIT = re.compile(r"^([^\s:][^:\n]{0,300}):(\d+):(.*)$")


def compress_search(text: str, query: str = "") -> tuple[str, bool] | None:
    files: "OrderedDict[str, list[tuple[int, str]]]" = OrderedDict()
    other: list[str] = []
    for ln in text.splitlines():
        m = _HIT.match(ln)
        if m:
            files.setdefault(m.group(1), []).append((int(m.group(2)), m.group(3).strip()))
        elif ln.strip():
            other.append(ln)
    if not files:
        return None
    terms = [t for t in re.findall(r"\w{3,}", (query or "").lower())][:8]

    def score(hit: tuple[int, str]) -> int:
        body = hit[1].lower()
        return sum(body.count(t) for t in terms)

    out: list[str] = []
    total = sum(len(v) for v in files.values())
    for i, (path, hits) in enumerate(files.items()):
        if i >= SEARCH_FILES:
            rest = list(files.values())[SEARCH_FILES:]
            out.append(f"[+{len(rest)} more files, {sum(len(h) for h in rest)} hits]")
            break
        ranked = sorted(hits, key=score, reverse=True)[:SEARCH_PER_FILE] if terms else hits[:SEARCH_PER_FILE]
        out.append(f"{path} ({len(hits)} hits)")
        for line_no, body in sorted(ranked):
            out.append(f"  {line_no}: {body[:240]}")
        if len(hits) > SEARCH_PER_FILE:
            out.append(f"  [+{len(hits) - SEARCH_PER_FILE} more]")
    head = f"{total} hits in {len(files)} files"
    return "\n".join([head, *other[:10], *out]), True


# ---------------------------------------------------------------- diffs

_LOCKFILES = ("package-lock.json", "pnpm-lock.yaml", "yarn.lock", "poetry.lock", "Cargo.lock", "uv.lock", "Gemfile.lock",
              "composer.lock", "go.sum")  # fmt: skip


def compress_diff(text: str) -> tuple[str, bool] | None:
    out: list[str] = []
    lines = text.splitlines()
    i = 0
    lock = None
    added = removed = 0
    context_run: list[str] = []

    def flush_context() -> None:
        if len(context_run) > 4:
            out.extend(context_run[:1])
            out.append(f"  [... {len(context_run) - 2} unchanged lines ...]")
            out.extend(context_run[-1:])
        else:
            out.extend(context_run)
        context_run.clear()

    def end_lock() -> None:
        nonlocal lock, added, removed
        if lock:
            out.append(f"  [lockfile {lock}: +{added}/-{removed} lines]")
        lock, added, removed = None, 0, 0

    while i < len(lines):
        ln = lines[i]
        if ln.startswith("diff --git"):
            flush_context()
            end_lock()
            out.append(ln)
            if any(ln.endswith("/" + name) or ln.endswith(" b/" + name) for name in _LOCKFILES):
                lock = ln.rsplit("/", 1)[-1]
        elif lock:
            if ln.startswith("+") and not ln.startswith("+++"):
                added += 1
            elif ln.startswith("-") and not ln.startswith("---"):
                removed += 1
        elif ln.startswith(("@@", "+", "-", "index ", "new file", "deleted file", "rename ", "similarity ")):
            flush_context()
            out.append(ln)
        else:
            context_run.append(ln)
        i += 1
    flush_context()
    end_lock()
    return "\n".join(out), True


# ---------------------------------------------------------------- code

_KEEP_CODE = re.compile(r"^\s*(def |class |async def |import |from \S+ import |function |export |public |private |"
                        r"protected |func |fn |pub |impl |struct |enum |interface |type |package |#include|@\w+|"
                        r"const \w+\s*=\s*(async\s*)?\(|module\.exports)")  # fmt: skip
_MARKER = re.compile(r"\b(TODO|FIXME|XXX|HACK|error|panic|unsafe|raise|throw)\b")


def compress_code(text: str) -> tuple[str, bool] | None:
    lines = text.splitlines()
    if len(lines) < CODE_MIN_LINES:
        return None

    def indent(ln: str) -> int:
        return len(ln) - len(ln.lstrip(" \t"))

    out: list[str] = []
    hidden = 0
    body_indent: int | None = None
    for ln in lines:
        if not ln.strip():
            continue
        if _KEEP_CODE.match(ln):
            if hidden:
                out.append(" " * (body_indent or 4) + f"... {hidden} lines ...")
                hidden = 0
            out.append(ln)
            body_indent = indent(ln) + 4
            continue
        deep = body_indent is not None and indent(ln) >= body_indent
        if deep and not _MARKER.search(ln):
            hidden += 1
            continue
        if hidden:
            out.append(" " * (body_indent or 4) + f"... {hidden} lines ...")
            hidden = 0
        out.append(ln)
    if hidden:
        out.append(" " * (body_indent or 4) + f"... {hidden} lines ...")
    return "\n".join(out), True


# ---------------------------------------------------------------- plain text


def compress_text(text: str) -> tuple[str, bool] | None:
    s = re.sub(r"[ \t]+\n", "\n", text)
    s = re.sub(r"\n{3,}", "\n\n", s)
    if len(s) <= TEXT_LIMIT:
        return s, False
    head = s[: TEXT_LIMIT - TEXT_TAIL]
    tail = s[-TEXT_TAIL:]
    return f"{head}\n\n[... {len(s) - len(head) - len(tail)} characters ...]\n\n{tail}", True
