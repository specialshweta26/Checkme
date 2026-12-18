"""What kind of text a tool returned (docs/OPENHUMAN_PARITY.md, group 2a).

Order: the tool's name, when it says what it returns (a diff tool returns a diff), then cheap structural checks on the
text itself. No regex runs over a whole large blob more than once.
"""

from __future__ import annotations

import json
import re

JSON, DIFF, HTML, SEARCH, CODE, LOG, TEXT = "json", "diff", "html", "search", "code", "log", "text"
KINDS = (JSON, DIFF, HTML, SEARCH, CODE, LOG, TEXT)

# A tool name containing one of these says what it returns, before the text is looked at.
TOOL_PRIORS = (
    (("diff",), DIFF),
    (("grep", "search_code", "code_search", "ripgrep", "find_in_files"), SEARCH),
    (("run_checks", "run_tests", "shell", "terminal", "command", "build_log", "logs"), LOG),
)

_SEARCH_LINE = re.compile(r"^[^\s:]{1,300}:\d+:")  # path:line: (a path has no spaces; a timestamp has one)
_LOG_LINE = re.compile(
    r"(^\s*\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2})|(^\s*\[?\d{2}:\d{2}:\d{2})|\b(ERROR|WARN(ING)?|INFO|DEBUG|TRACE|FATAL)\b|"
    r"^\s*(at |Traceback|File \")|\x1b\["
)
_CODE_LINE = re.compile(
    r"^\s*(def |class |async def |import |from \S+ import |function |const |let |var |export |public |private |"
    r"func |fn |package |#include|interface |type \w+ =|@\w+)"
)
# Indented, or ending like a statement or block: most lines of source code, few lines of prose.
_CODEISH = re.compile(r"(^[ \t]+\S)|([{}:;(),\]]\s*$)")
_TAG = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)\b[^>]*>")


def _sample_lines(text: str, n: int = 200) -> list[str]:
    lines = text.splitlines()
    if len(lines) <= n:
        return lines
    half = n // 2
    return lines[:half] + lines[-half:]


def looks_json(text: str) -> bool:
    s = text.lstrip()
    if not s or s[0] not in "[{":
        return False
    try:
        json.loads(s)
        return True
    except ValueError:
        return False


def looks_diff(lines: list[str]) -> bool:
    heads = sum(1 for ln in lines if ln.startswith(("diff --git", "@@ ", "--- a/", "+++ b/", "index ")))
    return heads >= 2


def looks_html(text: str) -> bool:
    head = text[:4000].lower()
    if "<html" in head or "<!doctype html" in head or "<body" in head:
        return True
    tags = len(_TAG.findall(text[:20000]))
    return tags >= 20 and tags * 25 > min(len(text), 20000)


def _share(lines: list[str], pattern: re.Pattern) -> float:
    real = [ln for ln in lines if ln.strip()]
    if not real:
        return 0.0
    return sum(1 for ln in real if pattern.search(ln)) / len(real)


def detect(text: str, tool_name: str = "", hint: str | None = None) -> str:
    """One of KINDS."""
    if hint in KINDS:
        return hint
    name = (tool_name or "").lower()
    if looks_json(text):
        return JSON  # whatever the tool, parsed data is handled as data
    lines = _sample_lines(text)
    for needles, kind in TOOL_PRIORS:
        if any(n in name for n in needles):
            if kind == DIFF and not looks_diff(lines):
                continue
            return kind
    if looks_diff(lines):
        return DIFF
    if looks_html(text):
        return HTML
    if _share(lines, _SEARCH_LINE) >= 0.6:
        return SEARCH
    if _share(lines, _LOG_LINE) >= 0.3:
        return LOG
    keywords = _share(lines, _CODE_LINE)
    if keywords >= 0.12 or (keywords >= 0.01 and _share(lines, _CODEISH) >= 0.7):
        return CODE
    return TEXT
