"""Daytona cloud sandbox — the agent's own computer."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shlex
import time
from contextvars import ContextVar
from typing import Any
from urllib.parse import urlparse

from connector_core import ToolError, ToolSpec
from app.config import get_settings
from app.security import decrypt_json, encrypt

log = logging.getLogger(__name__)
_LIVE_PNG: dict[str, bytes] = {}
_LIVE_AT: dict[str, float] = {}
_LIVE_AGENT: dict[str, str] = {}
_LIVE_PAGE: dict[str, dict[str, str]] = {}
_COMPUTER_BUSY: dict[str, str] = {}
_COMPUTER_AGENT: ContextVar[tuple[str, str]] = ContextVar("computer_agent", default=("", ""))
_SCREEN_USER: ContextVar[str] = ContextVar("computer_screen_user", default="")
_COMPUTER_USE = {
    "exec",
    "boot",
    "browse_open",
    "browser_navigate",
    "web_fetch",
    "browser_search",
    "browser_snapshot",
    "browser_page_log",
    "browser_act",
    "browser_collect",
    "browser_tabs",
    "browser_new_tab",
    "browser_switch_tab",
    "browser_close_tab",
    "computer_observe",
    "computer_act",
    "computer_control",
    "browse_act",
    "browser_replay",
    "browser_download",
}


def set_computer_agent(agent_id: str, agent_name: str = "") -> None:
    _COMPUTER_AGENT.set((agent_id or "", agent_name or ""))


def remember_screen(raw: bytes, user_id: str | None = None) -> None:
    """Keep the latest Chromium PNG so the chat rail does not wait on Daytona."""
    if isinstance(raw, (bytes, bytearray)) and len(raw) >= 32 and raw.startswith(b"\x89PNG"):
        user_key = str(user_id or _SCREEN_USER.get() or "default")
        _LIVE_PNG[user_key] = bytes(raw)
        _LIVE_AT[user_key] = time.monotonic()


def live_screen_png(user_id: str | None = None) -> bytes:
    return _LIVE_PNG.get(str(user_id or _SCREEN_USER.get() or "default"), b"")


def live_screen_age(user_id: str | None = None) -> float:
    """Seconds since the last frame. A missing frame is old."""
    key = str(user_id or _SCREEN_USER.get() or "default")
    if key not in _LIVE_AT:
        return 1e9
    return max(0.0, time.monotonic() - _LIVE_AT[key])


def remember_page(user_id: str | None, url: str = "", title: str = "") -> None:
    """The page the desktop computer is actually on, so teaching can save it."""
    page = (url or "").strip()
    if not page.startswith(("http://", "https://")):
        return
    key = str(user_id or _SCREEN_USER.get() or "default")
    _LIVE_PAGE[key] = {"url": page[:400], "title": (title or "").strip()[:200]}


def live_page(user_id: str | None = None) -> dict[str, str]:
    return dict(_LIVE_PAGE.get(str(user_id or _SCREEN_USER.get() or "default"), {}))


def forget_screen(user_id: str | None = None) -> None:
    """Drop a stale browser picture so a teaching session does not inherit it."""
    user_key = str(user_id or _SCREEN_USER.get() or "default")
    _LIVE_PNG.pop(user_key, None)
    _LIVE_AT.pop(user_key, None)


def live_screen_agent(user_id: str | None = None) -> str:
    return _LIVE_AGENT.get(str(user_id or _SCREEN_USER.get() or "default"), "")

DAYTONA_TOOLS = [
    ToolSpec(
        name="exec",
        description="Run a shell command in this user's Daytona cloud sandbox (their computer).",
        input_schema={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell command to run."},
                "cwd": {"type": "string", "description": "Working directory inside the sandbox."},
                "timeout": {"type": "integer", "description": "Seconds to wait. Default 60."},
            },
            "required": ["command"],
        },
        group="computer",
        read_only=False,
        tags=("computer", "shell"),
    ),
    ToolSpec(
        name="run_code",
        description=(
            "Run a Python snippet in this user's Daytona sandbox. Use for deep-dive analysis of a downloaded CSV/Excel/JSON "
            "(pandas groupby, joins, correlations). Open the saved path; print real figures; write charts under /tmp then publish_file."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "Python source to execute."},
                "timeout": {"type": "integer", "description": "Seconds to wait. Default 120."},
            },
            "required": ["code"],
        },
        group="computer",
        read_only=False,
        tags=("computer", "python"),
    ),
    ToolSpec(
        name="read_file",
        description="Read a UTF-8 file from the sandbox filesystem.",
        input_schema={
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Absolute or workspace-relative path."}},
            "required": ["path"],
        },
        group="computer",
        tags=("computer", "files"),
    ),
    ToolSpec(
        name="write_file",
        description="Write a UTF-8 file in the sandbox filesystem, creating parent directories.",
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["path", "content"],
        },
        group="computer",
        read_only=False,
        tags=("computer", "files"),
    ),
    ToolSpec(
        name="list_dir",
        description="List files and folders in a sandbox directory.",
        input_schema={
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Directory path. Default workspace."}},
        },
        group="computer",
        tags=("computer", "files"),
    ),
    ToolSpec(
        name="sandbox_info",
        description="Return this user's sandbox id, state, and working directory.",
        input_schema={"type": "object", "properties": {}},
        group="computer",
        tags=("computer",),
    ),
    ToolSpec(
        name="browser_navigate",
        description=(
            "Open an http(s) URL in the live Chromium tab on this user's computer. "
            "Same visible browser the chat screen shows. Prefer the destination site over a Google Search URL "
            "when the user needs a live product page (bookings, inventory, forms). "
            "Waits out passive bot checks like a normal visitor. If the site still blocks, it tries other ways to read "
            "the same page and shows a read-only copy (read_only=true), or reports blocked_source: tell the user that "
            "site blocked automated access and use equivalent sources. A CAPTCHA only a person can solve "
            "(handoff=true) goes to the user on the live screen — do not invent results. "
            "If a site fails, try another source — do not stop after one error."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "http or https URL to open."},
                "wait_ms": {"type": "integer", "description": "Extra wait after load. Default 1200."},
                "tab": {"type": "string", "description": "Optional tab id (t1, t2 from browser_tabs). Works on that tab without switching the screen; default is the active tab."},
            },
            "required": ["url"],
        },
        group="computer",
        read_only=False,
        tags=("computer", "browser"),
    ),
    ToolSpec(
        name="browser_snapshot",
        description=(
            "Read the live computer browser: URL, title, page text, and up to 150 visible interactive refs (e0, e1), "
            "in-view elements first. Refs stay valid until the page changes. browser_navigate and browser_act already "
            "return a fresh snapshot, so call this only when you need to re-read. When the list ends with '… N more "
            "elements', pass find with the words you are looking for (a menu item, report or button name) to list "
            "matching elements first. If it returns fallback computer_act, observe the screen instead."
        ),
        input_schema={"type": "object", "properties": {
            "tab": {"type": "string", "description": "Optional tab id (t1, t2 from browser_tabs). Works on that tab without switching the screen; default is the active tab."},
            "find": {"type": "string", "description": "Optional words to look for; matching elements are listed first."},
        }},
        group="computer",
        tags=("computer", "browser"),
    ),
    ToolSpec(
        name="browser_act",
        description=(
            "Act on the live computer browser using snapshot refs (e0, e1) or a CSS/label selector. "
            "actions is a list of {kind, ref, text, path, to}. kind: click, dblclick, rightclick, fill, type, select, pick, check, uncheck, hover, drag, press, scroll, wait, wait_for, upload, download, reload, back, forward. "
            "fill/type/select/pick need text. upload needs path (a computer file). download clicks the control and saves the file. "
            "Ordinary fields: fill then submit. Comboboxes and type-ahead lists: "
            "type or select/pick with the field ref and the value (it types, waits, and clicks the matching option). "
            "Do not batch several type-ahead fields in one call — pick each suggestion before the next field. "
            "Read the returned snapshot (verified, alerts, tables, downloads) before the next step. "
            "If fallback is computer_act, use computer_observe then computer_act (click the suggestion, or ArrowDown then Enter). "
            "Do not request_takeover for a dropdown. Do not click Submit/Pay/Book/Delete unless the user asked to finish."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "actions": {
                    "type": "array",
                    "description": "Ordered steps, e.g. [{kind: click, ref: e3}].",
                },
                "tab": {"type": "string", "description": "Optional tab id (t1, t2 from browser_tabs). Works on that tab without switching the screen; default is the active tab."},
            },
            "required": ["actions"],
        },
        group="computer",
        read_only=False,
        tags=("computer", "browser"),
    ),
    ToolSpec(
        name="browser_collect",
        description=(
            "Read a long listing on the current page: scroll until the cards stop, and return each card's title, "
            "url, selling price, MRP, and rating. Pass min_price and max_price when the user gave a range (inclusive). "
            "words are the user's product words that must appear in the title. with_reviews opens each match and reads "
            "the rating plus the reviews shown on that page (not a full export). If next_offset is set, call again "
            "with that offset until every match is in hand. Use this instead of answering from a clipped snapshot."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "min_price": {"type": "number", "description": "Lowest selling price to keep, inclusive. Omit if the user set no minimum."},
                "max_price": {"type": "number", "description": "Highest selling price to keep, inclusive. Omit if the user set no maximum."},
                "words": {"type": "string", "description": "Words from the user that must appear in the title. Empty keeps every title."},
                "with_reviews": {"type": "boolean", "description": "Open each match and read the reviews shown on the product page."},
                "offset": {"type": "integer", "description": "Review batch to continue. 0 starts a new collect. Pass next_offset from the previous result."},
                "tab": {"type": "string", "description": "Optional tab id (t1, t2 from browser_tabs)."},
            },
        },
        group="computer",
        read_only=False,
        tags=("computer", "browser"),
    ),
    ToolSpec(
        name="browser_tabs",
        description="List the computer browser's open tabs: tab id (t1, t2), URL, title, and which one is active (shown on the live screen).",
        input_schema={"type": "object", "properties": {}},
        group="computer",
        tags=("computer", "browser"),
    ),
    ToolSpec(
        name="browser_new_tab",
        description=(
            "Open a new browser tab, optionally at a URL, and return its tab id and snapshot. Use tabs to keep several "
            "pages open at once (e.g. the same search on different sites) and come back to each with its state intact. "
            "background=true opens it without switching the live screen. Links that open a new window also become tabs."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Optional http(s) URL."},
                "background": {"type": "boolean", "description": "Open without making it the active tab."},
            },
        },
        group="computer",
        read_only=False,
        tags=("computer", "browser"),
    ),
    ToolSpec(
        name="browser_switch_tab",
        description="Make a tab active (shown on the live screen) and return its snapshot.",
        input_schema={"type": "object", "properties": {"tab": {"type": "string", "description": "Tab id from browser_tabs."}}, "required": ["tab"]},
        group="computer",
        read_only=False,
        tags=("computer", "browser"),
    ),
    ToolSpec(
        name="browser_close_tab",
        description="Close a tab (default: the active one). The last tab is cleared instead of closed.",
        input_schema={"type": "object", "properties": {"tab": {"type": "string", "description": "Tab id from browser_tabs."}}},
        group="computer",
        read_only=False,
        tags=("computer", "browser"),
    ),
    ToolSpec(
        name="computer_observe",
        description=(
            "Screenshot the live computer screen (the same Chromium tab). "
            "Use when page tools fail or you need coordinates for computer_act."
        ),
        input_schema={"type": "object", "properties": {}},
        group="computer",
        tags=("computer", "desktop"),
    ),
    ToolSpec(
        name="computer_act",
        description=(
            "Desktop actions on the live computer screen: click/move at x,y, type, key, scroll, wait. "
            "Fallback when browser_act cannot use refs. actions is a list of {kind, x, y, text, key, direction, amount, ms}."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "actions": {"type": "array", "description": "Ordered desktop actions."},
            },
            "required": ["actions"],
        },
        group="computer",
        read_only=False,
        tags=("computer", "desktop"),
    ),
    ToolSpec(
        name="browse_open",
        description=(
            "Open an http(s) URL in this user's Daytona computer browser. "
            "Alias for browser_navigate. Returns page title, visible text, and a screenshot."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "http or https URL to open."},
                "wait_ms": {"type": "integer", "description": "Extra wait after load. Default 1500."},
            },
            "required": ["url"],
        },
        group="computer",
        read_only=False,
        tags=("computer", "browser"),
    ),
    ToolSpec(
        name="browse_act",
        description=(
            "Act on the open Daytona browser tab: click, dblclick, fill, type, select, pick, upload, download, check, press, scroll, reload, or back. "
            "Prefer CSS selectors or visible labels. select/pick on a type-ahead field types the value and clicks the matching option. upload needs path; download saves the file."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "description": "click, fill, type, select, check, uncheck, hover, press, scroll, reload, back, wait.",
                },
                "selector": {"type": "string", "description": "CSS selector or visible text."},
                "text": {"type": "string", "description": "Text to type, or key name for press (Enter, Tab)."},
                "dx": {"type": "integer", "description": "Horizontal scroll delta for scroll."},
                "dy": {"type": "integer", "description": "Vertical scroll delta for scroll. Default 800."},
                "wait_ms": {"type": "integer"},
            },
            "required": ["action"],
        },
        group="computer",
        read_only=False,
        tags=("computer", "browser"),
    ),
    ToolSpec(
        name="browser_handoff",
        description=(
            "Pause and give the user control of the live computer screen. "
            "Use only for login, 2FA, captcha, payment, or OS file pickers. "
            "Do not use for dropdowns or autocomplete — type/select/pick the value yourself. "
            "Pass a short instruction describing what they should do. After they finish, snapshot and continue."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "reason": {"type": "string", "description": "Why the user must take over."},
                "instruction": {"type": "string", "description": "What the user should do on the screen."},
            },
            "required": ["reason"],
        },
        group="computer",
        read_only=False,
        tags=("computer", "browser", "handoff"),
    ),
    ToolSpec(
        name="browser_search",
        description=(
            "Search the web inside the computer's real browser (Bing, DuckDuckGo, then Google) and return result "
            "links read from the page. Use when web_search comes back empty or blocked."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to search for."},
                "count": {"type": "integer", "description": "Max results (1-12).", "default": 8},
            },
            "required": ["query"],
        },
        group="computer",
        tags=("computer", "browser", "search"),
    ),
    ToolSpec(
        name="web_fetch",
        description=(
            "Fetch a public http(s) page over the network and show it on the computer screen. "
            "Use for news and when browser_navigate returns chrome-error or connection reset. Blocked sites go through "
            "the same fallback ladder as browser_navigate (read-only copy or a plain blocked_source report)."
        ),
        input_schema={
            "type": "object",
            "properties": {"url": {"type": "string", "description": "http or https URL to fetch."}},
            "required": ["url"],
        },
        group="computer",
        tags=("computer", "browser"),
    ),
    ToolSpec(
        name="browser_page_log",
        description="Errors the current page has logged and its failed web requests, addresses without query strings. For working out why a page isn't behaving.",
        input_schema={"type": "object", "properties": {"tab": {"type": "string"}}},
        group="computer",
        read_only=True,
        tags=("computer", "browser"),
    ),
    ToolSpec(
        name="browse_screenshot",
        description="Screenshot the current Daytona browser tab and return a downloadable Checkme image.",
        input_schema={"type": "object", "properties": {}},
        group="computer",
        tags=("computer", "browser"),
    ),
    ToolSpec(
        name="write_analytics_report",
        description=(
            "Build a downloadable analytics HTML report with suitable charts (line/bar/pie) "
            "and tables that sort and filter. Pass title, period, summary, tables, and optional charts "
            "from fetched data. Returns download_url after the file is stored — do not write HTML yourself."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "period": {"type": "string"},
                "summary": {"type": "string"},
                "source": {"type": "string"},
                "findings": {"type": "array", "items": {"type": "string"}},
                "actions": {"type": "array", "items": {"type": "string"}},
                "tables": {
                    "type": "array",
                    "description": "[{title, columns: [str], rows: [[value]]}]",
                },
                "charts": {
                    "type": "array",
                    "description": "[{title, type: line|bar|pie, labels: [str], series: [{name, values: [number]}]}]. "
                    "line = time series, bar = comparison, pie = mix/share. Optional if tables can be charted.",
                },
            },
            "required": ["title", "tables"],
        },
        group="computer",
        tags=("computer", "report"),
    ),
    ToolSpec(
        name="publish_file",
        description=(
            "Copy a sandbox file into a Checkme download link for the user. "
            "Use after run_code writes a chart PNG, HTML report, CSV, or PDF. "
            "Returns download_url and preview_url — never give the user a sandbox or /tmp path."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute path inside the sandbox, e.g. /tmp/report.html"},
                "filename": {"type": "string", "description": "Download name shown to the user."},
            },
            "required": ["path"],
        },
        group="computer",
        tags=("computer", "files"),
    ),
]


def _config():
    from daytona import DaytonaConfig

    s = get_settings()
    if not s.daytona_api_key:
        raise ToolError("DAYTONA_API_KEY is not configured.")
    return DaytonaConfig(
        api_key=s.daytona_api_key,
        api_url=s.daytona_api_url or "https://app.daytona.io/api",
        target=s.daytona_target or "us",
        use_deprecated_polling=True,
    )


async def _file_bytes(fs, proc, path: str) -> bytes:
    if fs is not None:
        downloader = getattr(fs, "download_file", None) or getattr(fs, "download", None)
        if callable(downloader):
            data = await downloader(path)
            if isinstance(data, bytes):
                return data
            if isinstance(data, str):
                return data.encode("utf-8")
            read = getattr(data, "read", None)
            if callable(read):
                raw = read()
                return raw if isinstance(raw, bytes) else str(raw).encode("utf-8")
    response = await proc.exec(f"base64 {path}", timeout=30)
    blob = getattr(response, "result", None) or getattr(response, "stdout", "") or ""
    if isinstance(blob, bytes):
        blob = blob.decode("ascii", "ignore")
    import base64

    return base64.b64decode("".join(str(blob).split()))


async def _cache_shot(proc, fs) -> None:
    try:
        remember_screen(await asyncio.wait_for(_file_bytes(fs, proc, browser_shot(proc)), timeout=20))
    except Exception:  # noqa: BLE001
        pass


SCRIPT_STDOUT_CHARS = 200_000


def _clip(text: str, limit: int = 24000) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n… truncated {len(text) - limit} chars"


def safe_http_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        raise ToolError("Only http(s) URLs are allowed for the computer browser.")
    lowered = raw.lower()
    if lowered.startswith(("javascript:", "data:", "file:", "vbscript:", "about:")):
        raise ToolError("Only http(s) URLs are allowed for the computer browser.")
    if raw.startswith("//"):
        raw = "https:" + raw
    elif "://" not in raw:
        raw = "https://" + raw
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not host:
        raise ToolError("Only http(s) URLs are allowed for the computer browser.")
    return raw


async def _exec(proc, command: str, timeout: int = 60):
    return await proc.exec(command, timeout=timeout)


def _out(response) -> str:
    return str(getattr(response, "result", None) or getattr(response, "stdout", "") or "")


BROWSER_HOME = "/home/daytona/.checkme/browser"
DAEMON_FILE = "checkme_browser_daemon.py"


def browser_home(proc) -> str:
    """The browser's folder: its own system user's where the computer has one (box_users)."""
    return str(getattr(proc, "browser_home", "") or BROWSER_HOME)


def browser_shot(proc) -> str:
    return f"{browser_home(proc)}/checkme-browser.png"


def browser_side(sandbox) -> tuple[Any, Any]:
    """(process, files) that belong to the browser: its own system user's, else the computer's only ones."""
    return getattr(sandbox, "browser_process", None) or sandbox.process, getattr(sandbox, "browser_fs", None) or getattr(sandbox, "fs", None)


def _curl_key(proc) -> str:
    """The header that lets a command reach the browser daemon, read from a file so it is on no command line."""
    return f"-H @{browser_home(proc)}/key"


_MODULE_FAIL = re.compile(r"ModuleNotFoundError|No module named|ImportError", re.I)

PLAYWRIGHT_INSTALL = (
    "python3 -m pip install -q playwright && python3 -m playwright install chromium"
    " && python3 -c 'from playwright.sync_api import sync_playwright'"
)
# E2B Desktop lacks Chromium's system libraries; they are installed as root (PLAYWRIGHT_LIBS), the rest as the browser's user.
PLAYWRIGHT_INSTALL_DESKTOP = (
    "(python3 -m pip install -q --user playwright || python3 -m pip install -q --user --break-system-packages playwright)"
    " && python3 -m playwright install chromium"
    " && python3 -c 'from playwright.sync_api import sync_playwright'"
)


# Run as root with the browser user's own Playwright, which knows the list for this system. $1 is that user's home.
PLAYWRIGHT_LIBS = "PYTHONUSERBASE={base}/.local python3 -m playwright install-deps chromium"


# Optional (BROWSER_CHANNEL=chrome): Google Chrome stable instead of the bundled Chromium, for a browser whose
# brand and version match what most visitors use. Best effort: the daemon falls back to Chromium.
CHROME_INSTALL = (
    "test -x /usr/bin/google-chrome || (D=$(mktemp -d) && chmod 755 $D && (command -v wget >/dev/null || apt-get install -y -q wget)"
    " && wget -q -O $D/chrome.deb https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb"
    " && apt-get install -y -q $D/chrome.deb; rm -rf $D); test -x /usr/bin/google-chrome"
)


async def _playwright_import_ok(proc) -> bool:
    probe = await _exec(
        proc,
        "python3 -c 'from playwright.sync_api import sync_playwright' && echo OK || echo FAIL",
        20,
    )
    return "OK" in _out(probe)


async def _ensure_playwright(proc, force: bool = False) -> None:
    if not force and await _playwright_import_ok(proc):
        return
    desktop = bool(getattr(proc, "browser_deps", False))
    root = getattr(proc, "root", None)
    install = await _exec(proc, PLAYWRIGHT_INSTALL_DESKTOP if desktop else PLAYWRIGHT_INSTALL, 480 if desktop else 240)
    if desktop:
        if root is not None:
            from pathlib import PurePosixPath

            libs = await _exec(root, PLAYWRIGHT_LIBS.format(base=PurePosixPath(browser_home(proc)).parent), 480)
        else:
            libs = await _exec(proc, "python3 -m playwright install-deps chromium", 480)
        if getattr(libs, "exit_code", 0) not in {0, None}:
            log.warning("computer: browser libraries not installed: %s", _clip(_out(libs), 300))
    if getattr(install, "exit_code", 1) not in {0, None} or not await _playwright_import_ok(proc):
        raise ToolError("Could not install a browser in the computer sandbox. " + _clip(_out(install), 400))
    if str(getattr(get_settings(), "browser_channel", "") or "").strip().lower() == "chrome" and root is not None:
        ready = await _exec(proc, "test -f /tmp/checkme-chrome-tried && echo tried || echo no", 10)
        if "tried" not in _out(ready):
            got = await _exec(root, CHROME_INSTALL, 300)
            await _exec(proc, "touch /tmp/checkme-chrome-tried", 10)
            if getattr(got, "exit_code", 1) not in {0, None}:
                log.info("computer: Google Chrome install failed; using bundled Chromium")


async def _put_sandbox_file(proc, fs, dest: str, data: bytes) -> None:
    import base64
    import tempfile
    from pathlib import Path as FilePath

    if fs is not None and hasattr(fs, "upload_file"):
        local = ""
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=".bin") as tmp:
                tmp.write(data)
                local = tmp.name
            try:
                await asyncio.wait_for(fs.upload_file(local, dest), timeout=30)
            except TypeError:
                await asyncio.wait_for(fs.upload_file(data, dest), timeout=30)
            return
        except Exception:  # noqa: BLE001
            pass
        finally:
            if local:
                FilePath(local).unlink(missing_ok=True)
    await _exec(proc, f"rm -f {dest}", 8)
    raw = base64.b64encode(data).decode("ascii")
    for i in range(0, len(raw), 1800):
        chunk = raw[i : i + 1800]
        await _exec(
            proc,
            "python3 -c \"import base64; open("
            + json.dumps(dest)
            + ",'ab').write(base64.b64decode("
            + json.dumps(chunk)
            + "))\"",
            15,
        )


async def _install_daemon(proc, fs=None, config: dict | None = None) -> None:
    from pathlib import Path as FilePath

    from app.connectors import block_detect, computer_daemon, listing_collect

    import secrets

    home = browser_home(proc)
    await _exec(proc, f"mkdir -p {home} && chmod 700 {home}", 8)
    await _put_sandbox_file(proc, fs, f"{home}/checkme_block_detect.py", FilePath(block_detect.__file__).read_bytes())
    await _put_sandbox_file(proc, fs, f"{home}/checkme_listing_collect.py", FilePath(listing_collect.__file__).read_bytes())
    await _put_sandbox_file(proc, fs, f"{home}/{DAEMON_FILE}", FilePath(computer_daemon.__file__).read_bytes())
    await _put_sandbox_file(proc, fs, f"{home}/key", f"X-Lumio-Key: {secrets.token_urlsafe(32)}\n".encode())
    if config is not None:
        # Read once by the daemon at start, then deleted (it may hold proxy credentials).
        await _put_sandbox_file(proc, fs, f"{home}/checkme_browser_config.json", json.dumps(config).encode("utf-8"))


_USER_TZ: dict[str, str] = {}


async def _daemon_config() -> dict:
    from app.connectors.browsing import daemon_config, user_timezone

    user = _SCREEN_USER.get() or ""
    if user and user not in _USER_TZ:
        _USER_TZ[user] = await user_timezone(user)
    return daemon_config(_USER_TZ.get(user, ""))


async def _daemon_up(proc, config_hash: str = "") -> bool:
    ping = await _exec(proc, "curl -sf http://127.0.0.1:18765/health && echo OK || echo DOWN", 8)
    out = _out(ping)
    return daemon_current(out, config_hash)


def daemon_current(health_output: str, config_hash: str = "") -> bool:
    """True when the running daemon is healthy, is this release and runs with the current browser settings
    (a stale one is restarted)."""
    from app.connectors.computer_daemon import VERSION

    if "OK" not in health_output or f'"version": "{VERSION}"' not in health_output:
        return False
    return not config_hash or f'"config": "{config_hash}"' in health_output


_DAEMON_LOCKS: dict[str, asyncio.Lock] = {}
# Fast browser: a daemon proven healthy (this release, this config) on this sandbox is trusted for
# BROWSER_READY_TTL_S without the Playwright import probe and health curl (two sandbox round trips per command).
# Any delivery failure or error drops the entry, and the next command runs the full check again.
_READY: dict[tuple, float] = {}


def fast_rpc() -> bool:
    return bool(getattr(get_settings(), "browser_fast_rpc", True))


def _ready_ttl() -> float:
    return float(getattr(get_settings(), "browser_ready_ttl_s", 600.0) or 0)


def ready_key(proc, config_hash: str = "") -> tuple:
    """Who + which sandbox + which daemon release and settings: a new sandbox or a new deploy never hits."""
    from app.connectors.computer_daemon import VERSION

    sbx = getattr(proc, "_sbx", None)
    sid = str(getattr(sbx, "sandbox_id", "") or getattr(proc, "sandbox_id", "") or "") or f"obj{id(sbx if sbx is not None else proc)}"
    return (_SCREEN_USER.get() or "default", sid, VERSION, config_hash)


def daemon_known_ready(key: tuple) -> bool:
    ts = _READY.get(key)
    return bool(ts) and (time.monotonic() - ts) < _ready_ttl()


def mark_daemon_ready(key: tuple) -> None:
    _READY[key] = time.monotonic()


def forget_daemon_ready(user: str | None = None) -> None:
    who = user if user is not None else (_SCREEN_USER.get() or "default")
    for key in [k for k in _READY if k[0] == who]:
        _READY.pop(key, None)


async def _ensure_daemon(proc, fs=None) -> None:
    # One install/start at a time per user: the E2B boot warms the browser in the background while the
    # agent's first browser tool may ask for it too.
    lock = _DAEMON_LOCKS.setdefault(_SCREEN_USER.get() or "default", asyncio.Lock())
    async with lock:
        await _ensure_daemon_locked(proc, fs)


def _daemon_boot_cmd(proc) -> str:
    env = str(getattr(proc, "daemon_env", "") or "")
    home = browser_home(proc)
    inner = (
        f"mkdir -p {home}; "
        f"export CHECKME_BROWSER_HOME={home} PYTHONPATH={home}:${{PYTHONPATH:-}}; "
        f"{env}"
        f"setsid nohup python3 {home}/{DAEMON_FILE} >{home}/daemon.log 2>&1 & disown; "
        "for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do "
        "curl -sf http://127.0.0.1:18765/health && exit 0; sleep 2; done; "
        f"tail -n 80 {home}/daemon.log; exit 1"
    )
    return "bash -c " + shlex.quote(inner)


async def _boot_daemon(proc, fs=None) -> Any:
    await _exec(proc, "pkill -f checkme_browser_daemon.py >/dev/null 2>&1 || true", 8)
    await _install_daemon(proc, fs, await _daemon_config())
    present = await _exec(proc, f"test -s {browser_home(proc)}/{DAEMON_FILE} && echo HAS || echo MISSING", 8)
    if "HAS" not in _out(present):
        raise ToolError("Computer browser did not start. Daemon file missing in sandbox.")
    return await _exec(proc, _daemon_boot_cmd(proc), 80)


async def _ensure_daemon_locked(proc, fs=None) -> None:
    config = await _daemon_config()
    key = ready_key(proc, config.get("hash", ""))
    if fast_rpc() and daemon_known_ready(key):
        return
    await _ensure_playwright(proc)
    if await _daemon_up(proc, config.get("hash", "")):
        mark_daemon_ready(key)
        return
    boot = await _boot_daemon(proc, fs)
    if getattr(boot, "exit_code", 1) not in {0, None} and not await _daemon_up(proc):
        boot_log = _out(boot)
        if _MODULE_FAIL.search(boot_log):
            log.warning("computer: browser missing a module; reinstalling Playwright and retrying")
            await _ensure_playwright(proc, force=True)
            boot = await _boot_daemon(proc, fs)
        if getattr(boot, "exit_code", 1) not in {0, None} and not await _daemon_up(proc):
            raise ToolError(
                "The page browser had to restart. The live desktop still has the user's work — "
                "call browser_snapshot or computer_observe and continue; do not treat this as the task failing. "
                + _clip(_out(boot), 400)
            )
    await _restore_profile(proc, fs)
    mark_daemon_ready(key)


async def _restore_profile(proc, fs=None) -> None:
    """A new daemon on an empty profile gets this user's saved cookies back (browser_profile)."""
    from app.connectors import browser_profile

    user = _SCREEN_USER.get() or ""
    if not browser_profile.enabled(user):
        return
    cookies = await browser_profile.load(user)
    if not cookies:
        return
    try:
        # Called under the daemon lock, so straight to the daemon (not _browser_rpc, which takes that lock).
        out = await asyncio.wait_for(_browser_rpc_once(proc, {"command": "import_state", "cookies": cookies}, 60, fs), 70)
        log.info("computer: restored %s browser cookies", (out or {}).get("imported"))
    except Exception as exc:  # noqa: BLE001 - never block browsing on this
        log.info("computer: cookie restore skipped: %s", type(exc).__name__)


async def _save_profile(proc, fs=None) -> None:
    """Save the cookies of the browser this run uses: the shared one, or the agent's own (docs/AGENT_BROWSERS.md)."""
    from app.agent_browsers.service import current as browser_space
    from app.connectors import browser_profile

    user = _SCREEN_USER.get() or ""
    space, agent_id = browser_space()
    if not browser_profile.due(user, space=space):
        return
    try:
        data = await _browser_rpc(proc, {"command": "export_state"}, 30, fs)
        if isinstance(data, dict) and data.get("ok") and data.get("cookies"):
            if space:
                await browser_profile.save_agent(agent_id, user, space, data["cookies"])
            else:
                await browser_profile.save(user, data["cookies"])
    except Exception as exc:  # noqa: BLE001
        log.info("computer: cookie save skipped: %s", type(exc).__name__)


# Commands about the whole computer (screen, recording, search, remote fetch): they never carry an agent's browser.
_NOT_PER_AGENT = frozenset({"desktop_act", "control", "status", "wake", "rec_start", "rec_drain", "rec_stop", "serp", "remote_fetch"})


def with_space(payload: dict) -> dict:
    """Add this run's agent browser to a browser command (docs/AGENT_BROWSERS.md)."""
    from app.agent_browsers.service import current as browser_space

    space = browser_space()[0]
    if not space or "space" in payload or payload.get("command") in _NOT_PER_AGENT:
        return payload
    return {**payload, "space": space}


async def _restore_agent_browser(proc, fs, space: str) -> None:
    """An agent's browser started on an empty profile: put its saved cookies back."""
    from app.agent_browsers.service import current as browser_space
    from app.connectors import browser_profile

    agent_id = browser_space()[1]
    cookies = await browser_profile.load_agent(agent_id, space) if agent_id else []
    if not cookies:
        return
    out = await _browser_rpc(proc, {"command": "import_state", "cookies": cookies, "space": space}, 60, fs)
    log.info("computer: restored %s cookies for an agent browser", (out or {}).get("imported"))


_SAVE_TASKS: set = set()


def _save_after_sign_in(proc, fs, data: Any) -> None:
    """A step typed into a password/OTP field and worked: save the session cookies soon (in the background), so
    the warm browser stays signed in even if the computer is recycled."""
    from app.connectors import browser_profile

    if not isinstance(data, dict) or data.get("ok") is False:
        return
    if not any(isinstance(t, dict) and t.get("secret") for t in data.get("trace") or []):
        return
    from app.agent_browsers.service import current as browser_space

    user = _SCREEN_USER.get() or ""
    if not browser_profile.enabled(user):
        return

    async def run() -> None:
        await asyncio.sleep(4.0)  # let the post-login redirect set its cookies
        browser_profile.save_soon(user, browser_space()[0])
        await _save_profile(proc, fs)

    try:
        task = asyncio.get_running_loop().create_task(run())
    except RuntimeError:
        return
    _SAVE_TASKS.add(task)
    task.add_done_callback(_SAVE_TASKS.discard)


_RPC_LOCKS: dict[str, asyncio.Lock] = {}


def _rpc_error(url: str, message: str) -> dict:
    return {
        "ok": False,
        "error": _clip(message, 500),
        "fallback": "computer_act",
        "url": url,
        "title": "",
        "text": "",
        "screenshot_name": "page.png",
    }


async def _browser_rpc(proc, payload: dict, timeout: int = 90, fs=None) -> dict:
    """One command to the browser daemon. Never hangs past ``timeout`` (plus queueing) and never raises:
    failures come back as ``ok: false`` with the reason so the agent can retry or switch approach."""
    payload = with_space(payload)
    url = str(payload.get("url") or "")
    started = time.monotonic()
    try:
        await _ensure_daemon(proc, fs)
    except Exception as exc:  # noqa: BLE001
        forget_daemon_ready()
        return _rpc_error(url, str(exc) or type(exc).__name__)
    ensured = time.monotonic()
    try:
        out = await _browser_rpc_locked(proc, payload, timeout, fs)
    finally:
        _log_rpc_timing(payload, started, ensured)
    if not isinstance(out, dict) or (out.get("ok") is False and out.get("fallback") == "computer_act" and not out.get("title")):
        # Transport-level failure (not a page-level "step failed"): re-check the daemon next time.
        forget_daemon_ready()
    if isinstance(out, dict) and out.pop("space_fresh", False) and payload.get("space"):
        try:
            await _restore_agent_browser(proc, fs, str(payload["space"]))
        except Exception as exc:  # noqa: BLE001 - never block browsing on this
            log.info("computer: agent browser restore skipped: %s", type(exc).__name__)
    return out


def _log_rpc_timing(payload: dict, started: float, ensured: float) -> None:
    """One line per browser command: what ran and how long. Never the typed text or URLs' query strings."""
    if not getattr(get_settings(), "browser_timing_logs", True):
        return
    steps = payload.get("actions") or payload.get("steps") or []
    kinds = ",".join(str((s or {}).get("kind") or "?") for s in steps[:12]) if isinstance(steps, list) else ""
    done = time.monotonic()
    log.info(
        "browser.timing command=%s steps=%s ensure_ms=%d rpc_ms=%d total_ms=%d fast=%s",
        payload.get("command"), kinds or "-", int((ensured - started) * 1000), int((done - ensured) * 1000),
        int((done - started) * 1000), fast_rpc(),
    )  # fmt: skip


async def _browser_rpc_locked(proc, payload: dict, timeout: int, fs=None) -> dict:
    url = str(payload.get("url") or "")
    # Browser commands for one user's computer run one at a time (the daemon drives a single tab), and
    # each one ships its payload in its own file so parallel tool calls can never swap commands.
    lock = _RPC_LOCKS.setdefault(_SCREEN_USER.get() or "default", asyncio.Lock())
    try:
        async with lock:
            try:
                return await asyncio.wait_for(_browser_rpc_once(proc, payload, timeout, fs), timeout=timeout + 30)
            except _NotDelivered as first:
                # The command never reached the browser (upload hiccup, daemon restarting): safe to retry once,
                # even for clicks. Anything that may have run is not retried, so actions never double up.
                log.info("e2b: browser %s not delivered (%s); retrying once", payload.get("command"), first)
                forget_daemon_ready()
                await asyncio.sleep(1.0)
                await _ensure_daemon(proc, fs)
                return await asyncio.wait_for(_browser_rpc_once(proc, payload, timeout, fs), timeout=timeout + 30)
    except (asyncio.TimeoutError, TimeoutError):
        log.warning("e2b: browser %s timed out after %ss", payload.get("command"), timeout)
        return _rpc_error(
            url,
            f"The computer browser did not answer '{payload.get('command')}' within {timeout}s. "
            "Take a browser_snapshot or computer_observe to see the page, then continue or try another way.",
        )
    except Exception as exc:  # noqa: BLE001
        return _rpc_error(url, str(exc) or type(exc).__name__)


class _NotDelivered(Exception):
    """A browser command that provably did not reach the daemon."""


# curl exit codes meaning the request never got to the daemon: 7 = connection refused, 26 = cannot read the
# payload file.
_CURL_NOT_SENT = {7, 26}


# A command line is one argv string for bash (Linux caps one at 128 KiB): larger payloads go through a file.
INLINE_MAX_B64 = 96_000


def inline_rpc_command(payload: dict, timeout: int, key: str = "") -> str | None:
    """One sandbox exec that pipes the JSON payload straight into curl (no upload round trip), or None if too big."""
    import base64

    blob = base64.b64encode(json.dumps(payload).encode()).decode("ascii")
    if len(blob) > INLINE_MAX_B64:
        return None
    return (
        f"printf %s {blob} | base64 -d | curl -sS -m {max(15, timeout - 5)} {key}"
        " -H 'Content-Type: application/json' --data-binary @- http://127.0.0.1:18765/"
    )


async def _browser_rpc_once(proc, payload: dict, timeout: int, fs=None) -> dict:
    import secrets as _secrets

    command = inline_rpc_command(payload, timeout, _curl_key(proc)) if fast_rpc() else None
    if command is None:
        cmd_path = f"{browser_home(proc)}/cmd_{_secrets.token_hex(6)}.json"
        try:
            await _put_sandbox_file(proc, fs, cmd_path, json.dumps(payload).encode())
        except Exception as exc:  # noqa: BLE001
            raise _NotDelivered(f"upload failed: {type(exc).__name__}") from exc
        command = (
            "curl -sS -m "
            + str(max(15, timeout - 5))
            + f" {_curl_key(proc)} -H 'Content-Type: application/json' --data-binary @{cmd_path} http://127.0.0.1:18765/"
            + f"; rc=$?; rm -f {cmd_path}; exit $rc"
        )
    response = await proc.exec(command, timeout=timeout)
    raw = _out(response).strip()
    code = getattr(response, "exit_code", 0)
    if code in _CURL_NOT_SENT:
        raise _NotDelivered(f"curl exit {code}")
    if code not in {0, None}:
        raise ToolError("Computer browser action failed. " + _clip(raw, 600))
    lines = raw.splitlines()
    if not lines:
        raise ToolError("Computer browser returned no page data.")
    data = json.loads(lines[-1])
    if not isinstance(data, dict):
        raise ToolError("Computer browser returned no page data.")
    data.setdefault("screenshot_name", "page.png")
    if fast_rpc():
        # The live frame for the chat rail is fetched off the hot path (the noVNC stream shows the tab anyway).
        _spawn_shot(proc, fs)
    else:
        await _cache_shot(proc, fs)
    return data


_SHOT_TASKS: dict[str, asyncio.Task] = {}


def _spawn_shot(proc, fs) -> None:
    user = _SCREEN_USER.get() or "default"
    running = _SHOT_TASKS.get(user)
    if running is not None and not running.done():
        return  # one in flight is enough; the next command refreshes it
    try:
        _SHOT_TASKS[user] = asyncio.get_running_loop().create_task(_cache_shot(proc, fs))
    except RuntimeError:
        pass


def decode_screen_b64(raw: str) -> bytes:
    import base64

    blob = "".join(str(raw or "").split())
    if not blob:
        raise ToolError("No live computer screen yet. Wake the computer first.")
    try:
        data = base64.b64decode(blob)
    except Exception as exc:  # noqa: BLE001
        raise ToolError("No live computer screen yet. Wake the computer first.") from exc
    if len(data) < 32 or not data.startswith(b"\x89PNG"):
        raise ToolError("No live computer screen yet. Wake the computer first.")
    return data


async def _pull_screen(proc, fs=None) -> bytes:
    # Ask the browser daemon to capture a new frame over its dedicated screen
    # endpoint first. This avoids relying on Daytona file downloads for live video.
    try:
        response = await _exec(
            proc,
            f"bash -o pipefail -c 'curl -fsS {_curl_key(proc)} --max-time 12 http://127.0.0.1:18765/screen | base64 -w0'",
            20,
        )
        raw = decode_screen_b64(_out(response))
        remember_screen(raw)
        return raw
    except Exception as capture_exc:  # noqa: BLE001
        log.warning("Live screen endpoint capture failed: %s", _clip(str(capture_exc), 300))

    # Keep the sandbox file as a fallback if the daemon's screenshot endpoint is
    # briefly unavailable, then fall back to this user's last good frame.
    try:
        raw = await _file_bytes(fs, proc, browser_shot(proc))
    except Exception as file_exc:  # noqa: BLE001
        cached = live_screen_png()
        if cached:
            return cached
        raise ToolError("Could not capture the live computer screen.") from file_exc
    if not isinstance(raw, (bytes, bytearray)) or len(raw) < 32 or not raw.startswith(b"\x89PNG"):
        cached = live_screen_png()
        if cached:
            return cached
        raise ToolError("The computer returned an invalid screen image.")
    remember_screen(raw)
    return bytes(raw)


_WARMING: set = set()


def _warm_browser_later(proc, fs=None) -> None:
    async def run() -> None:
        try:
            await _boot_computer(proc, fs)
            log.info("e2b: browser ready on the desktop")
        except Exception as exc:  # noqa: BLE001 - the agent's next browser tool retries and reports
            log.warning("e2b: background browser start failed: %s: %s", type(exc).__name__, str(exc)[:300])

    task = asyncio.get_running_loop().create_task(run())
    _WARMING.add(task)
    task.add_done_callback(_WARMING.discard)


async def _boot_computer(proc, fs=None) -> dict:
    await _ensure_daemon(proc, fs)
    data = await _browser_rpc(proc, {"command": "wake"}, 40, fs)
    data["state"] = "running" if data.get("ok") is not False else "error"
    data["screenAvailable"] = True
    return data


async def _computer_status(proc) -> dict:
    ping = await _exec(proc, f"curl -sf {_curl_key(proc)} http://127.0.0.1:18765/health || echo DOWN", 8)
    raw = _out(ping).strip()
    if "DOWN" in raw or '"version"' not in raw:
        return {"state": "suspended", "screenAvailable": False, "url": "", "title": "", "screen_agent": live_screen_agent()}
    try:
        health = json.loads(raw.splitlines()[-1])
    except Exception:  # noqa: BLE001
        health = {}
    return {
        "state": "running" if health.get("ok") else "suspended",
        "screenAvailable": True,
        "url": health.get("url") or "",
        "title": health.get("title") or "",
        "version": health.get("version") or "",
        "screen_agent": live_screen_agent(),
    }


BROWSER_SEARCH_ENGINES = ("bing", "duckduckgo", "google")


def unwrap_result_url(url: str) -> str:
    """Resolve search-engine redirect links (Bing /ck/a, DuckDuckGo /l/?uddg=, Google /url?q=) to the target."""
    import base64
    from urllib.parse import parse_qs, unquote, urlparse

    try:
        parsed = urlparse(url)
    except ValueError:
        return url
    host = (parsed.hostname or "").lower()
    qs = parse_qs(parsed.query)
    if host.endswith("bing.com") and parsed.path.startswith("/ck/"):
        raw = (qs.get("u") or [""])[0]
        if raw.startswith("a1"):
            raw = raw[2:]
            try:
                return base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                return url
    if "duckduckgo.com" in host and parsed.path.startswith("/l/"):
        return unquote((qs.get("uddg") or [url])[0])
    if host.endswith("google.com") and parsed.path == "/url":
        return (qs.get("q") or qs.get("url") or [url])[0]
    return url


_STOP = frozenset("the and for with from that this what when where which near best how are you your www com".split())


def _query_terms(query: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]{3,}", (query or "").lower()) if t not in _STOP}


def _clean_serp(rows: list, count: int, query: str = "") -> list[dict]:
    """Real result links only. Drops engine-internal links and rows that share no word with the query
    (search engines sometimes serve unrelated filler results to automated browsers)."""
    from urllib.parse import urlparse

    terms = _query_terms(query)
    out: list[dict] = []
    seen: set[str] = set()
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        url = unwrap_result_url(str(row.get("url") or ""))
        host = (urlparse(url).hostname or "").lower()
        if not url.startswith(("http://", "https://")) or not host:
            continue
        if any(host.endswith(d) for d in ("bing.com", "duckduckgo.com", "google.com")) and "/maps" not in url:
            continue
        if url in seen:
            continue
        blob = f"{row.get('title') or ''} {row.get('snippet') or ''} {url}".lower()
        if terms and not any(t in blob for t in terms):
            continue
        seen.add(url)
        out.append({"title": str(row.get("title") or "")[:200], "url": url, "snippet": str(row.get("snippet") or "")[:400]})
        if len(out) >= count:
            break
    return out


async def browser_search(proc, fs, query: str, count: int = 8, engines=None) -> dict:
    """Search in the cloud browser. A CAPTCHA/verification page is reported, never solved; then the next engine."""
    query = (query or "").strip()
    if not query:
        raise ToolError("browser_search requires query")
    count = max(1, min(int(count or 8), 12))
    order = [e for e in (engines or BROWSER_SEARCH_ENGINES) if e in BROWSER_SEARCH_ENGINES] or list(BROWSER_SEARCH_ENGINES)
    tried: list[str] = []
    for engine in order:
        try:
            data = await _browser_rpc(proc, {"command": "serp", "engine": engine, "query": query, "count": count}, 35, fs)
        except Exception as exc:  # noqa: BLE001 - one engine failing must not end the search
            tried.append(f"browser:{engine}: {type(exc).__name__}: {str(exc)[:120]}")
            continue
        if not isinstance(data, dict):
            tried.append(f"browser:{engine}: no response")
            continue
        if data.get("blocked"):
            tried.append(f"browser:{engine}: blocked ({data.get('blocked')} page; not bypassed)")
            continue
        results = _clean_serp(data.get("results") or [], count, query)
        if results:
            return {"ok": True, "query": query, "results": results, "source": f"browser:{engine}", "tried": tried}
        raw = len(data.get("results") or [])
        detail = f" ({raw} unrelated links dropped)" if raw else ""
        tried.append(f"browser:{engine}: no results{detail}" + (f" (error: {data.get('error')})" if data.get("error") else ""))
    return {"ok": False, "query": query, "results": [], "tried": tried, "error": "Browser search found nothing. " + "; ".join(tried)}


async def _open_in_browser(proc, fs, url: str, wait_ms: int = 1200, tab: str = "") -> dict:
    """Open ``url`` in the computer's real browser; when the site blocks it or it fails to load, walk the
    read-only ladder (docs/BROWSING.md) and paint the copy that worked, or report the blocked site plainly."""
    from app.connectors.browsing import LADDER_AFTER_BROWSER, fetch_with_ladder, remote_provider
    from app.connectors.computer_daemon import annotate_page
    from app.connectors.web_fetch import browser_failed

    data = await _browser_cmd(proc, {"action": "goto", "url": url, "wait_ms": wait_ms, "tab": tab}, 180, fs)
    annotate_page(data)
    wall = data.get("block") if data.get("bot_wall") else None
    if not data.get("bot_wall") and not browser_failed(data, url):
        await _save_profile(proc, fs)
        return data
    if data.get("bot_wall") and not wall:
        wall = {"kind": data.get("bot_wall_kind") or "captcha", "interactive": bool(data.get("handoff")), "reason": data.get("reason") or ""}

    hints: dict[str, Any] = {}
    if remote_provider() == "browserbase":
        hints["remote_cdp"] = lambda target, limit: _remote_cdp_fetch(proc, fs, target, limit)
    steps = LADDER_AFTER_BROWSER if wall else ("server", *LADDER_AFTER_BROWSER)
    total = 35.0 if (wall or {}).get("interactive") else None
    page = await fetch_with_ladder(url, steps, hints=hints, total_s=total)
    if not page.get("ok"):
        data["attempts"] = page.get("attempts") or []
        data["blocked_source"] = page.get("blocked_source")
        if wall:
            data["hint"] = page["hint"] + (
                " The live screen shows the CAPTCHA if the user wants to solve it (take control)." if wall.get("interactive") else ""
            )
            return data
        data["error"] = (str(data.get("error") or "") or page.get("error") or "")[:500]
        data["hint"] = "Try another source URL, or request_takeover if a CAPTCHA is showing. Do not invent results."
        return data
    shown = await _browser_rpc(
        proc, {"command": "load_html", "html": page.get("html") or "", "url": page.get("url") or url, "tab": tab}, 60, fs
    )
    shown["ok"] = True
    shown["url"] = page.get("url") or url
    shown["title"] = page.get("title") or shown.get("title") or ""
    shown["text"] = page.get("text") or shown.get("text") or ""
    via = str(page.get("fetched_via") or "network")
    shown["fetched_via"] = "network" if via == "server" else via
    shown["attempts"] = page.get("attempts") or []
    shown["read_only"] = True
    note = str(page.get("note") or "")
    if wall:
        shown["live_site_blocked"] = wall.get("reason") or "The site blocked the live browser."
        note = (
            f"{wall.get('reason') or 'The live site blocked the browser.'} Showing a read-only copy ({shown['fetched_via']}). "
            + note
            + " To log in, add to cart or fill forms on the real site, ask the user to take control."
        ).strip()
    if note:
        shown["note"] = note
    for key in ("error", "fallback", "bot_wall", "bot_wall_kind", "handoff", "reason", "block"):
        shown.pop(key, None)
    return shown


async def _remote_cdp_fetch(proc, fs, url: str, limit: float) -> dict | None:
    """Browserbase: the API opens a session; the computer's Playwright reads the page over CDP."""
    from app.connectors.browsing import _page, browserbase_session

    cdp = await browserbase_session()
    data = await _browser_rpc(proc, {"command": "remote_fetch", "cdp_url": cdp, "url": url}, int(max(20, limit)), fs)
    if not isinstance(data, dict) or not (data.get("text") or data.get("html")):
        raise RuntimeError(str((data or {}).get("error") or "hosted browser returned nothing")[:160])
    page = _page(str(data.get("url") or url), str(data.get("title") or ""), str(data.get("text") or ""), str(data.get("html") or ""), 200, "remote:browserbase")
    if data.get("block"):
        page.update(ok=False, block=data["block"])
    return page


async def _browser_cmd(proc, payload: dict, timeout: int = 90, fs=None) -> dict:
    action = str(payload.get("action") or "goto")
    if action == "goto":
        return await _browser_rpc(
            proc,
            {"command": "navigate", "url": payload.get("url"), "wait_ms": payload.get("wait_ms"), "tab": payload.get("tab") or ""},
            timeout,
            fs,
        )
    if action == "screenshot":
        return await _browser_rpc(proc, {"command": "observe", "tab": payload.get("tab") or ""}, timeout, fs)
    kind = action
    step: dict[str, Any] = {"kind": kind}
    if payload.get("selector"):
        step["ref"] = str(payload.get("selector"))
        step["text"] = payload.get("text") or ""
        return await _browser_rpc(proc, {"command": "act", "actions": [step]}, timeout, fs)
    if kind in {"type", "press", "fill", "select", "pick", "upload", "download", "wait_for"}:
        step["text"] = payload.get("text") or ""
        if payload.get("path"):
            step["path"] = payload.get("path")
    if kind == "scroll":
        step["dx"] = payload.get("dx") or 0
        step["dy"] = payload.get("dy") or 800
    return await _browser_rpc(proc, {"command": "act", "actions": [step]}, timeout, fs)



async def _client():
    from daytona import AsyncDaytona

    return AsyncDaytona(_config())


def computer_warm(row) -> bool | None:
    """Whether the user's computer is already running in this process (no cold boot needed). None if unknown."""
    if row is None:
        return None
    if _use_e2b():
        from app.connectors import e2b_box

        return e2b_box._user_key(row) in e2b_box._LIVE
    return None


def _use_e2b() -> bool:
    from app.connectors import server_box

    if server_box.active():
        return False  # an unattended job on the user's own server (docs/SERVER_RUNNER.md)
    return get_settings().computer_backend == "e2b"


async def _ensure_sandbox(row) -> tuple[Any, Any]:
    from app.connectors import server_box

    if server_box.active():
        return None, await server_box.ensure_sandbox(row)
    if _use_e2b():
        from app.connectors import e2b_box

        return None, await e2b_box.ensure_sandbox(row)
    from daytona import CreateSandboxFromSnapshotParams

    client = await _client()
    creds = decrypt_json(row.credentials_enc)
    sandbox_id = creds.get("sandbox_id")
    sandbox = None
    if sandbox_id:
        try:
            sandbox = await client.get(sandbox_id)
        except Exception:  # noqa: BLE001
            log.warning("stored daytona sandbox %s missing; creating a new one", sandbox_id)
            sandbox = None
    if sandbox is None:
        try:
            sandbox = await client.create(
                CreateSandboxFromSnapshotParams(labels={"checkme_user": str(row.user_id), "app": "checkme"})
            )
        except TypeError:
            sandbox = await client.create()
        except Exception:
            sandbox = await client.create()
        creds["sandbox_id"] = getattr(sandbox, "id", None)
        row.credentials_enc = encrypt(creds)
    state = str(getattr(sandbox, "state", "") or getattr(sandbox, "status", "")).lower()
    if state and state not in {"started", "running", "ready"}:
        start = getattr(sandbox, "start", None)
        if callable(start):
            await start()
    return client, sandbox


async def _existing_sandbox(row):
    from app.connectors import server_box

    if server_box.active():
        return None, server_box.existing_sandbox(row)
    if _use_e2b():
        from app.connectors import e2b_box

        return None, await e2b_box.existing_sandbox(row)
    creds = decrypt_json(row.credentials_enc)
    sandbox_id = creds.get("sandbox_id")
    if not sandbox_id:
        return None, None
    client = await _client()
    try:
        return client, await client.get(sandbox_id)
    except Exception:  # noqa: BLE001
        return None, None


async def _e2b_screen_or_status(row, name: str) -> Any:
    """E2B: the screen is the real desktop; status never resumes a paused sandbox."""
    from app.connectors import e2b_box

    if name == "status":
        data = await e2b_box.status(row)
        data.setdefault("url", "")
        data.setdefault("title", "")
        if data.get("state") == "running":
            sandbox = await e2b_box.existing_sandbox(row)
            if sandbox is not None:
                try:
                    page = await _computer_status(browser_side(sandbox)[0])
                    data["url"] = page.get("url") or ""
                    data["title"] = page.get("title") or ""
                except Exception:  # noqa: BLE001
                    pass
        data["screen_agent"] = live_screen_agent()
        return data
    sandbox = await e2b_box.existing_sandbox(row)
    if sandbox is None:
        raise ToolError("No live computer screen yet. Wake the computer first.")
    try:
        raw = await sandbox.screenshot()
    except Exception as exc:  # noqa: BLE001
        cached = live_screen_png()
        if cached:
            return cached
        raise ToolError("No live computer screen yet. Wake the computer first.") from exc
    if not raw.startswith(b"\x89PNG"):
        raise ToolError("No live computer screen yet. Wake the computer first.")
    remember_screen(raw)
    return raw


# Upper bound for one computer tool call, so a stuck sandbox call can never freeze a chat turn. Browser
# tools also bound each daemon command; this is the outer backstop, sized to allow a first-run browser
# install (several minutes) on a fresh computer.
_BROWSER_CAP_S = 600.0
_NO_CAP = {"screen_png", "status", "touch", "write_analytics_report", "browser_handoff", "computer_handoff", "browser_warm"}


def tool_time_cap(name: str, args: dict[str, Any] | None) -> float | None:
    if name in _NO_CAP or name == "boot":
        return None
    if name in {"exec", "run_code"}:
        try:
            own = int((args or {}).get("timeout") or (120 if name == "run_code" else 60))
        except (TypeError, ValueError):
            own = 60
        return float(max(30, own) + 90)
    if name in {"read_bytes", "publish_file", "read_file", "write_file", "list_dir", "sandbox_info"}:
        return 300.0
    return _BROWSER_CAP_S


async def call_daytona(row, name: str, args: dict[str, Any]) -> Any:
    """Run a computer tool. Unattended jobs use the user's own server when one is set and move to the cloud
    computer for desktop-only steps, sites that block the headless browser, or when the server is unavailable."""
    from app.connectors import server_box

    if not server_box.active():
        result = await _call_computer(row, name, args)
        server_box.count_step(False)
        return result
    if server_box.needs_desktop(name):
        note = await _move_job_to_cloud(row, f"{name} needs a desktop")
        return _with_note(await _call_computer(row, name, args), note)
    if name in _COMMANDS and await _has_sign_ins(row):
        note = await _move_job_to_cloud(row, "commands run apart from the user's saved sign-ins there")
        return _with_note(await _call_computer(row, name, args), note)
    try:
        result = await _call_computer(row, name, args)
    except server_box.ServerUnavailable as exc:
        note = await _move_job_to_cloud(row, str(exc), carry=False)
        return _with_note(await _call_computer(row, name, args), note)
    if server_box.blocked(name, result):
        note = await _move_job_to_cloud(row, "the site blocked the server's headless browser")
        return _with_note(await _call_computer(row, name, args), note)
    server_box.count_step(True)
    return result


async def _move_job_to_cloud(row, reason: str, carry: bool = True) -> str:
    """Move the rest of this job to the cloud computer, copying its files when the server still answers."""
    from app.connectors import server_box

    src = server_box.existing_sandbox(row) if carry else None
    server_box.move_to_cloud(reason)
    if src is None:
        return f"This job moved from your server to the cloud computer ({reason}). Files made on the server are not available here."
    _client_obj, dst = await _ensure_sandbox(row)
    try:
        note = await server_box.carry_files(src, dst)
    finally:
        close = getattr(_client_obj, "close", None)
        if callable(close):
            await close()
    return f"This job moved from your server to the cloud computer ({reason}). {note}"


def _with_note(result: Any, note: str) -> Any:
    if isinstance(result, dict):
        return {**result, "computer_note": note}
    return result


async def _call_computer(row, name: str, args: dict[str, Any]) -> Any:
    from app.connectors import server_box

    agent_id, agent_name = _COMPUTER_AGENT.get()
    user_key = str(getattr(row, "user_id", "") or "")
    # A job on the user's server and a chat on the cloud computer are different machines: separate busy marks.
    busy_key = ("server:" + user_key) if (user_key and server_box.active()) else user_key
    acquired = False
    if name in _COMPUTER_USE:
        from app.skills.service import record_computer_step

        record_computer_step(getattr(row, "user_id", None), name, args)
        if agent_id:
            _LIVE_AGENT[user_key or "default"] = agent_name or agent_id
        if user_key and name != "boot":
            # The UI's boot (no agent) must not lock the agent out of its own computer.
            holder = _COMPUTER_BUSY.get(busy_key)
            if holder and holder != (agent_id or "shared"):
                raise ToolError("The shared computer is already in use. One computer-use task at a time.")
            if not holder:
                _COMPUTER_BUSY[busy_key] = agent_id or "shared"
                acquired = True
    screen_user_token = _SCREEN_USER.set(user_key or "default")
    cap = tool_time_cap(name, args)
    try:
        if cap is None:
            return await _invoke_daytona(row, name, args)
        try:
            return await asyncio.wait_for(_invoke_daytona(row, name, args), timeout=cap)
        except (asyncio.TimeoutError, TimeoutError) as exc:
            log.warning("e2b: computer tool %s timed out after %ss", name, cap)
            raise ToolError(
                f"The computer did not finish {name} within {int(cap)}s, so it was stopped. "
                "Check the screen with browser_snapshot or computer_observe, then continue or try another way."
            ) from exc
    finally:
        _SCREEN_USER.reset(screen_user_token)
        if acquired and user_key:
            _COMPUTER_BUSY.pop(busy_key, None)


_COMMANDS = frozenset({"exec", "run_code"})
_FILES = frozenset({"read_file", "read_bytes", "list_dir", "publish_file", "write_file"})


async def _has_sign_ins(row) -> bool:
    from app.browser_runs import logins

    try:
        return bool(await logins.list_logins(getattr(row, "user_id", None)))
    except Exception as exc:  # noqa: BLE001 - can't tell: hold commands back rather than risk the sign-ins
        log.warning("computer: saved sign-ins could not be checked: %s", type(exc).__name__)
        return True


async def _keep_from_sign_ins(row, sandbox, name: str, args: dict[str, Any]) -> None:
    """A computer that can't give the browser its own system user: agents' commands could read the cookies there, so
    they don't run while the user has saved sign-ins, and the browser's folder can't be read as files."""
    if getattr(sandbox, "separated", False) or name not in _COMMANDS | _FILES:
        return
    if name in _FILES:
        import posixpath

        path = posixpath.normpath(posixpath.join("/home/daytona", str(args.get("path") or ".")))
        if (path == BROWSER_HOME or path.startswith(BROWSER_HOME + "/")) and path != browser_shot(sandbox.process):
            raise ToolError("That folder holds the browser's sign-ins, so it can't be opened.")
        return
    if await _has_sign_ins(row):
        raise ToolError(
            "This computer couldn't keep the user's saved sign-ins apart from commands, so commands and scripts don't run on it. "
            "Restarting the computer may fix it. The browser and files still work."
        )


async def _invoke_daytona(row, name: str, args: dict[str, Any]) -> Any:
    if name == "write_analytics_report":
        from app.connectors.analytics_report import render_report

        return render_report(args)
    if name == "touch":
        if _use_e2b():
            from app.connectors import e2b_box

            return await e2b_box.touch(row)
        _client_obj, sandbox = await _ensure_sandbox(row)
        try:
            return {"ok": True, "state": "running", "screenAvailable": True, "provider": "daytona"}
        finally:
            close = getattr(_client_obj, "close", None)
            if callable(close):
                await close()
    if name in {"screen_png", "status"} and _use_e2b():
        return await _e2b_screen_or_status(row, name)
    if name in {"screen_png", "status"}:
        _client_obj, sandbox = await _existing_sandbox(row)
        if sandbox is None:
            if name == "status":
                return {"state": "stopped", "screenAvailable": False, "url": "", "title": "", "screen_agent": live_screen_agent()}
            raise ToolError("No live computer screen yet. Wake the computer first.")
        try:
            if name == "status":
                data = await _computer_status(browser_side(sandbox)[0])
                data["screen_agent"] = live_screen_agent()
                return data
            return await _pull_screen(*browser_side(sandbox))
        except Exception as vis_exc:  # noqa: BLE001
            if name == "status":
                return {"state": "suspended", "screenAvailable": False, "url": "", "title": "", "screen_agent": live_screen_agent()}
            log.warning("Screen capture failed for user %s: %s", getattr(row, "user_id", "unknown"), vis_exc, exc_info=True)
            raise ToolError(f"Live computer screen capture failed ({type(vis_exc).__name__}). Try reconnecting the computer.") from vis_exc
        finally:
            close = getattr(_client_obj, "close", None)
            if callable(close):
                await close()
    if name == "browser_warm" and args.get("only_if_running"):
        # Prewarm without booting: only when this user's computer is already up.
        if _use_e2b():
            from app.connectors import e2b_box

            if await e2b_box.existing_sandbox(row) is None:
                return {"ok": False, "skipped": "computer is not running"}
        else:
            _c, existing = await _existing_sandbox(row)
            close = getattr(_c, "close", None)
            if callable(close):
                await close()
            if existing is None:
                return {"ok": False, "skipped": "computer is not running"}
    client, sandbox = await _ensure_sandbox(row)
    try:
        proc, fs = sandbox.process, getattr(sandbox, "fs", None)
        web, web_fs = browser_side(sandbox)  # the browser and its files, out of agents' reach
        await _keep_from_sign_ins(row, sandbox, name, args)
        if name == "browser_warm":
            # Internal (not in DAYTONA_TOOLS): start or check the browser daemon (and restore saved cookies) so
            # the turn's first browser command does not pay for it.
            await _ensure_daemon(web, web_fs)
            return {"ok": True, "warm": True}
        if name == "boot" and getattr(sandbox, "provider", "") == "e2b":
            # The desktop and its stream are up: answer now so the UI can show the screen, and start the
            # browser (first run installs Playwright, which can take minutes) in the background.
            _warm_browser_later(web, web_fs)
            data = {"ok": True, "state": "running", "screenAvailable": True, "url": "", "title": "Computer"}
            data["sandbox_id"] = getattr(sandbox, "id", None)
            data["provider"] = "e2b"
            data.update(sandbox.stream_urls())
            return data
        if name == "boot":
            data = await _boot_computer(web, web_fs)
            data["sandbox_id"] = getattr(sandbox, "id", None)
            data["provider"] = getattr(sandbox, "provider", "daytona")
            urls = getattr(sandbox, "stream_urls", None)
            if callable(urls):
                data.update(urls())
            return data
        if name == "sandbox_info":
            return {
                "provider": getattr(sandbox, "provider", "daytona"),
                "sandbox_id": getattr(sandbox, "id", None),
                "state": str(getattr(sandbox, "state", None) or getattr(sandbox, "status", "")),
                "cwd": getattr(sandbox, "user_cwd", None) or "/home/daytona",
            }
        if name == "exec":
            env = args.get("env")
            env = {str(k): str(v) for k, v in env.items()} if isinstance(env, dict) and env else None
            response = await proc.exec(
                args["command"],
                cwd=args.get("cwd") or None,
                env=env,
                timeout=int(args.get("timeout") or 60),
            )
            return {
                "exit_code": getattr(response, "exit_code", None),
                "stdout": _clip(getattr(response, "result", None) or getattr(response, "stdout", "") or ""),
            }
        tab = str(args.get("tab") or "").strip()
        if name in {"browse_open", "browser_navigate"}:
            return await _open_in_browser(web, web_fs, safe_http_url(args.get("url") or ""), int(args.get("wait_ms") or 1200), tab)
        if name == "browser_tabs":
            return await _browser_rpc(web, {"command": "tabs"}, 20, web_fs)
        if name == "browser_new_tab":
            url = str(args.get("url") or "").strip()
            payload = {"command": "new_tab", "url": safe_http_url(url) if url else "", "background": bool(args.get("background"))}
            return await _browser_rpc(web, payload, 180, web_fs)
        if name == "browser_switch_tab":
            if not tab:
                raise ToolError("browser_switch_tab requires tab (see browser_tabs)")
            return await _browser_rpc(web, {"command": "switch_tab", "tab": tab}, 60, web_fs)
        if name == "browser_close_tab":
            return await _browser_rpc(web, {"command": "close_tab", "tab": tab}, 30, web_fs)
        if name == "web_fetch":
            from app.connectors.browsing import cache_get
            from app.connectors.web_fetch import fetch_public_page, needs_real_browser

            url = safe_http_url(args.get("url") or "")
            cached = cache_get(url)
            if cached:
                # Tavily already returned this page's text with the search results: no page load needed.
                cached.pop("html", None)
                return cached
            try:
                page = await fetch_public_page(url)
            except Exception as fetch_exc:  # noqa: BLE001 - e.g. httpx.ReadTimeout; never crash the turn
                # The server could not reach it; the cloud browser often can (different network path).
                shown = await _open_in_browser(web, web_fs, url, tab=tab)
                shown.setdefault("fetched_via", "browser")
                if not shown.get("ok", True) and not shown.get("bot_wall"):
                    shown["error"] = (
                        f"Could not fetch the page ({type(fetch_exc).__name__}) and the browser could not load it. "
                        "Try another source; do not invent its content."
                    )
                return shown
            if needs_real_browser(page):
                # JS apps (Google Maps, Search, listing sites) and blocked fetches: painting the server's static
                # HTML shows an empty shell, so load the page for real and wait for it to render.
                shown = await _open_in_browser(web, web_fs, url, tab=tab)
                shown.setdefault("fetched_via", "browser")
                return shown
            shown = await _browser_rpc(
                web, {"command": "load_html", "html": page.get("html") or "", "url": page.get("url") or url}, 60, web_fs
            )
            shown["ok"] = page.get("ok", True)
            shown["url"] = page.get("url") or url
            shown["title"] = page.get("title") or shown.get("title") or ""
            shown["text"] = page.get("text") or shown.get("text") or ""
            shown["fetched_via"] = "network"
            return shown
        if name == "browser_search":
            return await browser_search(web, web_fs, str(args.get("query") or ""), int(args.get("count") or 8), args.get("engines"))
        if name == "browser_snapshot":
            return await _browser_rpc(web, {"command": "snapshot", "tab": tab, "find": str(args.get("find") or "")[:120]}, 60, web_fs)
        if name == "browser_act":
            actions = args.get("actions")
            if isinstance(actions, str):
                actions = json.loads(actions)
            if not isinstance(actions, list) or not actions:
                raise ToolError("browser_act requires actions")
            out = await _browser_rpc(web, {"command": "act", "actions": actions, "tab": tab}, 90, web_fs)
            _save_after_sign_in(web, web_fs, out)
            return out
        if name == "browser_collect":
            try:
                offset = int(args.get("offset") or 0)
            except (TypeError, ValueError):
                offset = 0
            payload = {
                "command": "collect",
                "tab": tab,
                "min_price": args.get("min_price"),
                "max_price": args.get("max_price"),
                "words": str(args.get("words") or ""),
                "with_reviews": bool(args.get("with_reviews")),
                "offset": offset,
            }
            return await _browser_rpc(web, payload, 300, web_fs)
        if name == "browser_replay":
            # Internal: verified selector replay of a saved trace (app/agent/fast_browser.py).
            steps = args.get("steps")
            if not isinstance(steps, list) or not steps:
                raise ToolError("browser_replay requires steps")
            out = await _browser_rpc(web, {"command": "replay", "steps": steps, "tab": tab}, 120, web_fs)
            _save_after_sign_in(web, web_fs, out)
            return out
        if name == "browser_download":
            # Internal: fetch a file URL with the browser session's cookies (no click-through).
            url = safe_http_url(str(args.get("url") or ""))
            payload = {"command": "fetch_download", "url": url, "filename": str(args.get("filename") or "")[:180]}
            return await _browser_rpc(web, payload, 120, web_fs)
        if name == "browser_rec":
            # Internal: teach mode's DOM recorder (start / drain / stop).
            op = str(args.get("op") or "drain")
            if op not in {"start", "drain", "stop"}:
                raise ToolError("browser_rec op must be start, drain or stop")
            if args.get("only_if_running") and not await _daemon_up(web):
                # Teach mode never starts a browser the user did not open.
                return {"ok": False, "skipped": "browser is not running"}
            return await _browser_rpc(web, {"command": f"rec_{op}"}, 30, web_fs)
        if name == "computer_observe":
            return await _browser_rpc(web, {"command": "observe", "tab": tab}, 60, web_fs)
        if name in {"computer_act", "computer_control"}:
            actions = args.get("actions")
            if isinstance(actions, str):
                actions = json.loads(actions)
            if not isinstance(actions, list) or not actions:
                raise ToolError("computer_act requires actions")
            return await _browser_rpc(web, {"command": "desktop_act", "actions": actions}, 90, web_fs)
        if name == "browser_status":
            return await _browser_rpc(web, {"command": "status"}, 20, web_fs)
        if name in {"browser_handoff", "computer_handoff"}:
            return {
                "ok": True,
                "handoff": True,
                "reason": args.get("reason") or "",
                "instruction": args.get("instruction") or args.get("reason") or "",
            }
        if name == "browse_act":
            action = str(args.get("action") or "").strip().lower()
            if action not in {
                "click",
                "dblclick",
                "rightclick",
                "fill",
                "type",
                "select",
                "pick",
                "check",
                "uncheck",
                "hover",
                "drag",
                "press",
                "scroll",
                "reload",
                "back",
                "forward",
                "wait",
                "wait_for",
                "upload",
                "download",
            }:
                raise ToolError("action must be click, fill, type, select, pick, upload, download, check, press, scroll, reload, back, or wait")
            payload = {
                "action": action,
                "selector": args.get("selector") or "",
                "text": args.get("text") or "",
                "dx": int(args.get("dx") or 0),
                "dy": int(args.get("dy") or 800),
                "wait_ms": int(args.get("wait_ms") or 1500),
            }
            return await _browser_cmd(web, payload, 90, web_fs)
        if name == "browser_page_log":
            return await _browser_rpc(web, {"command": "page_log", "tab": str(args.get("tab") or "")}, 30, web_fs)
        if name == "browse_screenshot":
            return await _browser_cmd(web, {"action": "screenshot", "tab": str(args.get("tab") or "")}, 60, web_fs)
        if name == "run_code":
            code = args["code"]
            runner = getattr(proc, "code_run", None)
            if callable(runner):
                response = await runner(code, timeout=int(args.get("timeout") or 120))
            else:
                response = await proc.exec(f"python3 - <<'PY'\n{code}\nPY", timeout=int(args.get("timeout") or 120))
            return {
                "exit_code": getattr(response, "exit_code", None),
                # As long as the desktop app's limit: the agent fits a long output for the model itself, first and last
                # lines (computer_harness.fit_output); a cut here lost the end, where a script prints its totals.
                "stdout": _clip(getattr(response, "result", None) or getattr(response, "stdout", "") or "", SCRIPT_STDOUT_CHARS),
            }
        path = args.get("path") or "."
        if name == "read_bytes":
            # Internal (not in DAYTONA_TOOLS): unclipped base64 of one sandbox file, e.g. a git push bundle.
            limit = int(args.get("max_bytes") or 64 * 1024 * 1024)
            if fs is not None and hasattr(fs, "download_file"):
                data = await fs.download_file(path)
                raw = data if isinstance(data, bytes) else str(data).encode()
            else:
                import base64 as _b64

                response = await proc.exec(f"base64 -w0 {shlex.quote(path)}", timeout=120)
                raw = _b64.b64decode(getattr(response, "result", "") or "")
            if len(raw) > limit:
                raise ToolError(f"{path} is larger than {limit} bytes")
            import base64 as _b64

            return {"path": path, "size": len(raw), "base64": _b64.b64encode(raw).decode()}
        if name == "read_file":
            if fs is not None and hasattr(fs, "download_file"):
                data = await fs.download_file(path)
                if isinstance(data, bytes):
                    return _readable(path, data)
                return {"path": path, "content": _clip(str(data))}
            response = await proc.exec(f"cat {shlex.quote(path)}", timeout=30)
            return {"path": path, "content": _clip(getattr(response, "result", "") or "")}
        if name == "write_file":
            import base64 as _b64
            from pathlib import Path as FilePath

            encoded = args.get("content_base64")
            if encoded:
                raw = _b64.b64decode(str(encoded))
            else:
                raw = (args.get("content") or "").encode("utf-8")
            parent = str(FilePath(path).parent)
            if parent not in {"", ".", "/"}:
                await proc.exec(f"mkdir -p {shlex.quote(parent)}", timeout=15)
            if fs is not None and hasattr(fs, "upload_file"):
                await fs.upload_file(raw, path)
                return {"ok": True, "path": path, "bytes": len(raw)}
            script = (
                "import base64, pathlib\n"
                f"p = pathlib.Path({path!r})\n"
                "p.parent.mkdir(parents=True, exist_ok=True)\n"
                f"p.write_bytes(base64.b64decode({_b64.b64encode(raw).decode()!r}))\n"
            )
            response = await proc.exec(f"python3 - <<'PY'\n{script}\nPY", timeout=60)
            return {"ok": getattr(response, "exit_code", 1) == 0, "path": path, "bytes": len(raw)}
        if name == "list_dir":
            if fs is not None and hasattr(fs, "list_files"):
                entries = await fs.list_files(path)
                names = []
                for item in entries or []:
                    names.append(getattr(item, "name", None) or str(item))
                return {"path": path, "entries": names}
            response = await proc.exec(f"ls -la {shlex.quote(path)}", timeout=30)
            return {"path": path, "listing": _clip(getattr(response, "result", "") or "")}
        if name == "publish_file":
            from pathlib import Path as FilePath

            from connector_core import BinaryResult
            from app.storage import guess_media_type

            if not path or path in {".", "/"}:
                raise ToolError("path is required")
            shot = path == browser_shot(web)
            data = await _file_bytes(web_fs, web, path) if shot else await _file_bytes(fs, proc, path)
            if not data:
                raise ToolError(f"sandbox file is empty: {path}")
            filename = str(args.get("filename") or FilePath(path).name or "file")
            return BinaryResult(filename=filename, content_type=guess_media_type(filename), data=data)
        raise ToolError(f"Unknown computer tool '{name}'")
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            await close()

_DOCUMENTS = (".pdf", ".docx", ".pptx", ".xlsx", ".xlsm")


def _readable(path: str, data: bytes) -> dict:
    """A file's text for the agent. Documents are converted, and other binary files are refused rather than returned
    as garbled text, which only buries the real problem."""
    from app.storage import extract_text

    if path.lower().endswith(_DOCUMENTS):
        text = extract_text(path.rsplit("/", 1)[-1], "", data, limit=80000)
        if text:
            return {"path": path, "bytes": len(data), "content": _clip(text)}
        return {"ok": False, "path": path, "error": f"{path} has no text to read, so its content may be images."}
    if b"\x00" in data[:8192]:
        return {"ok": False, "path": path, "error": f"{path} is a binary file, so its text can't be read here."}
    return {"path": path, "content": _clip(data.decode("utf-8", "replace"))}
