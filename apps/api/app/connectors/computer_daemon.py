"""Persistent Chromium on the cloud computer (Lumio page-browser pattern). Headed on E2B Desktop, headless elsewhere."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import queue
import random
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

HOST = "127.0.0.1"
PORT = 18765
VERSION = "47"
_HOME = Path(os.environ.get("CHECKME_BROWSER_HOME") or "/tmp")
SHOT = str(_HOME / "checkme-browser.png")
PROFILE = str(_HOME / "profile")
LAST = str(_HOME / "last.json")
DOWNLOAD_DIR = Path(os.environ.get("CHECKME_DOWNLOADS") or "/tmp/checkme-downloads")
_UPLOAD_ROOTS = ("/tmp", "/home", "/var/data")
_UPLOAD_MAX_B = 25 * 1024 * 1024
_downloads: list[dict] = []
# Written by the API before it starts the daemon (locale, timezone, proxy, channel...). Read once, then deleted so
# proxy credentials do not sit on disk. See docs/BROWSING.md.
CONFIG_PATH = str(_HOME / "checkme_browser_config.json")
# "X-Lumio-Key: <key>", written by the API: other programs on this computer can't drive the browser without it.
KEY_PATH = _HOME / "key"
FRESH_MARK = str(_HOME / "profile" / ".checkme-created")
VIEW_W = 1280
VIEW_H = 800
READY_HTML = (
    "<!doctype html><html><head><meta charset='utf-8'><title>Computer</title>"
    "<style>"
    "html,body{margin:0;height:100%;background:#0b1220;color:#f8fafc;"
    "font:22px ui-sans-serif,system-ui}"
    "body{display:flex;flex-direction:column;min-height:100%}"
    "header{flex:1;display:grid;place-items:center;padding:24px}"
    "h1{margin:0 0 8px;font-size:42px;letter-spacing:-.03em}"
    "p{margin:0;color:#94a3b8;font-size:18px}"
    "footer{height:48px;background:#020617;border-top:1px solid #1e293b}"
    "</style></head><body><header><div><h1>Computer is on</h1>"
    "<p>This is the live desktop. Pages you open appear here.</p></div></header>"
    "<footer></footer></body></html>"
)

_lock = threading.Lock()
# Playwright's sync API is bound to the thread that started it, and ThreadingHTTPServer answers every request on a
# new thread: without this, every browser command after the first fails with "cannot switch to a different thread".
# A leftover asyncio loop on that thread makes start() raise "Sync API inside the asyncio loop" (Playwright's guard
# if get_running_loop() succeeds). All browser work runs on this one long-lived thread, with no running loop.
_browser_thread = None
_pending_pages: list = []
_pending_downloads: list = []
_saved_downloads: dict = {}


def asyncio_loop_is_running() -> bool:
    """True when this thread is inside a running asyncio loop (Playwright sync start() forbids that)."""
    import asyncio

    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def prepare_thread_for_sync_playwright() -> None:
    """Drop an idle leftover loop so sync_playwright().start() can create its own. A running loop cannot be dropped."""
    import asyncio

    if asyncio_loop_is_running():
        return
    try:
        asyncio.set_event_loop(None)
    except Exception:
        pass


class _BrowserThread:
    """One worker: serial Playwright calls, started with no asyncio loop on the thread."""

    def __init__(self):
        self._jobs: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="checkme-browser", daemon=True)
        self._thread.start()

    def _run(self):
        prepare_thread_for_sync_playwright()
        while True:
            item = self._jobs.get()
            if item is None:
                return
            fn, args, box, done = item
            try:
                box.append(("ok", fn(*args)))
            except BaseException as exc:
                box.append(("err", exc))
            done.set()

    def submit(self, fn, *args):
        if threading.current_thread() is self._thread:
            return fn(*args)
        done = threading.Event()
        box: list = []
        self._jobs.put((fn, args, box, done))
        done.wait()
        kind, value = box[0]
        if kind == "err":
            raise value
        return value


def on_browser_thread(fn, *args):
    global _browser_thread
    with _lock:
        if _browser_thread is None:
            _browser_thread = _BrowserThread()

    def wrapped():
        try:
            return fn(*args)
        finally:
            drain_browser_events()

    return _browser_thread.submit(wrapped)


def _on_new_page(page) -> None:
    """Queue only: Playwright fires this while its driver loop is running, so sync APIs here raise."""
    _pending_pages.append(page)


def _on_download(item) -> None:
    _pending_downloads.append(item)


def drain_browser_events() -> None:
    """Register popups and save downloads after the current Playwright call returns."""
    while True:
        pages = list(_pending_pages)
        _pending_pages.clear()
        downloads = list(_pending_downloads)
        _pending_downloads.clear()
        if not pages and not downloads:
            return
        for page in pages:
            try:
                _register_tab(page, activate=False)
            except Exception:
                pass
        for item in downloads:
            try:
                _save_download(item)
            except Exception:
                pass


_browser_page = None
_browser_context = None
_elements: list[dict] = []
_elements_url = ""
MAX_ELEMENTS = 150
# Tabs: id -> Page, the active tab (what the live screen shows), and each tab's last snapshot (refs are per tab).
_tabs: dict = {}
_active_tab = ""
_tab_seq = 0
_tab_refs: dict = {}
# Agent browsers (docs/AGENT_BROWSERS.md). An agent set to its own browser sends "space" with each command. Each space
# is a separate Chrome profile under _HOME/spaces/<space> with its own cookies and sign-ins; "" is the shared browser.
# A space only ever sees its own tabs. At most MAX_SPACES stay open; the least recently used one is closed (its
# profile stays on disk, so its sign-ins come back when it reopens).
_spaces: dict = {}  # space -> persistent context
_space_used: dict = {}  # space -> last use (monotonic)
_space_tab: dict = {}  # space -> the tab it used last
_tab_space: dict = {}  # tab id -> space
_space_fresh: set = set()  # spaces started on an empty profile, reported once so the API restores saved cookies
_launch_version = ""
MAX_SPACES = 3
_SPACE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

try:  # the API imports the package module; on the computer the same file sits next to this one
    from app.connectors.block_detect import detect_block
    from app.connectors.block_detect import page_is_thin as _thin
    from app.connectors.listing_collect import collect_page as _collect_page
except ImportError:  # pragma: no cover - exercised on the cloud computer
    from checkme_block_detect import detect_block  # type: ignore
    from checkme_block_detect import page_is_thin as _thin  # type: ignore
    from checkme_listing_collect import collect_page as _collect_page  # type: ignore


def _load_config() -> dict:
    try:
        raw = json.loads(Path(CONFIG_PATH).read_text() or "{}")
    except Exception:
        return {}
    try:
        os.unlink(CONFIG_PATH)
    except Exception:
        pass
    return raw if isinstance(raw, dict) else {}


CONFIG: dict = _load_config() if __name__ == "__main__" else {}


def config_hash(cfg: dict | None) -> str:
    """Short fingerprint of a browser config (the API restarts the daemon when it changes). Never the secrets."""
    blob = json.dumps(cfg or {}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def page_is_thin(text: str) -> bool:
    return _thin(text)


def bot_wall(url: str = "", title: str = "", text: str = "", html: str = "", status: int | None = None) -> dict | None:
    """The page is a bot wall (CAPTCHA, JS check, access denied, rate limit), per the shared detector."""
    block = detect_block(status, url, title, text, html)
    if not block:
        return None
    kind = block["kind"]
    return {
        "bot_wall": True,
        "bot_wall_kind": "captcha" if kind == "captcha" else ("verification" if kind == "challenge" else kind),
        "block": block,
        # Only a CAPTCHA needs a person. Denied / unclear checks go to the fallback ladder first.
        "handoff": bool(block.get("interactive")),
        "reason": block["reason"],
    }


def annotate_page(data: dict | None) -> dict:
    row = data if isinstance(data, dict) else {}
    wall = bot_wall(str(row.get("url") or ""), str(row.get("title") or ""), str(row.get("text") or ""))
    if wall:
        row.update(wall)
        row["ok"] = False
        row["content_ready"] = False
        if wall.get("handoff"):
            row["hint"] = (
                f"{wall['reason']} Do not invent results. Ask the user to solve it on the live screen "
                "(request_takeover / browser_handoff), then snapshot and continue; meanwhile use other sites "
                "that cover the same information."
            )
        else:
            row["hint"] = (
                f"{wall['reason']} Do not invent results. Use the read-only copy if one is attached, else try "
                "other sites that cover the same information, and tell the user plainly which site blocked."
            )
    elif page_is_thin(str(row.get("text") or "")):
        row["content_ready"] = False
        row["hint"] = (
            "The page has not finished loading. Do not invent facts, prices, or results from this snapshot. "
            "Wait, snapshot again, or request_takeover if a challenge is showing."
        )
    else:
        row.setdefault("content_ready", True)
    return row


# Cookie / consent interstitials -------------------------------------------------------------------------------
# A person would click "Reject all" (or "Accept all" when that is the only choice) to get to the page. We do the
# same, only on pages that are clearly a consent prompt. Never used on CAPTCHAs or verification walls.
_CONSENT_CUES = (
    "before you continue",
    "we use cookies",
    "use of cookies",
    "cookie settings",
    "cookie preferences",
    "manage cookies",
    "your privacy choices",
    "consent",
    "gdpr",
)
_CONSENT_REJECT = re.compile(r"^\s*(reject all|reject|decline all|decline|only necessary|necessary only|use necessary cookies only|refuse all)\s*$", re.I)
_CONSENT_ACCEPT = re.compile(r"^\s*(accept all|accept|i agree|agree|allow all|accept cookies|accept all cookies|got it|ok)\s*$", re.I)


def looks_like_consent(url: str, text: str) -> bool:
    low = (text or "")[:5000].lower()
    host = (url or "").lower()
    if bot_wall(url, "", text):
        return False
    return "consent." in host or any(cue in low for cue in _CONSENT_CUES)


def _dismiss_consent(page) -> str:
    """Click the consent prompt's reject (else accept) button if one is showing. Returns what was clicked."""
    try:
        frames = [page.main_frame] + [f for f in page.frames if f != page.main_frame]
    except Exception:
        return ""
    for frame in frames[:8]:
        try:
            text = frame.evaluate("() => (document.body && document.body.innerText || '').slice(0, 5000)") or ""
        except Exception:
            continue
        if not looks_like_consent(frame.url or page.url, text):
            continue
        for pattern in (_CONSENT_REJECT, _CONSENT_ACCEPT):
            for role in ("button", "link"):
                try:
                    loc = frame.get_by_role(role, name=pattern)
                    if loc.count() and loc.first.is_visible():
                        label = (loc.first.inner_text() or "").strip()[:40]
                        loc.first.click(timeout=4000)
                        try:
                            page.wait_for_load_state("domcontentloaded", timeout=8000)
                        except Exception:
                            pass
                        if smart_waits():
                            wait_ready(page, "click")
                        else:
                            page.wait_for_timeout(600)
                        return label or "consent"
                except Exception:
                    continue
    return ""


# Ready after DOM quiet: plenty of text, or a visible form field (short sign-in / OTP / search pages never grow).
_READY_JS = """() => {
  const n = (document.body && document.body.innerText || '').length;
  if (n >= 180) return true;
  for (const el of document.querySelectorAll('input:not([type=hidden]), textarea, select, [contenteditable="true"]')) {
    const r = el.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) return true;
  }
  return false;
}"""


def _has_fields(data: dict) -> bool:
    roles = {"textbox", "searchbox", "combobox", "checkbox", "radio", "file"}
    return any(isinstance(e, dict) and str(e.get("role") or "") in roles for e in data.get("elements") or [])


def _wait_content(page, max_ms: int = 8000) -> None:
    """Wait until the page's text stops growing (JS apps, maps and listings render after DOMContentLoaded)."""
    if max_ms <= 0:
        return
    if smart_waits():
        try:
            page.evaluate(_QUIET_JS, [300, min(3000, max_ms)])
            # Enough text, or a short page that is a form (sign-in, OTP, search): it is ready once the DOM is quiet.
            if page.evaluate(_READY_JS):
                return
        except Exception:
            pass
    else:
        try:
            page.wait_for_load_state("networkidle", timeout=min(4000, max_ms))
        except Exception:
            pass
    last, stable, waited = -1, 0, 0
    while waited < max_ms:
        try:
            n = int(page.evaluate("() => (document.body && document.body.innerText || '').length") or 0)
        except Exception:
            return
        if n == last and n >= 180:
            stable += 1
            if stable >= 2:
                return
        else:
            stable = 0
        last = n
        page.wait_for_timeout(500)
        waited += 500


# Search result pages in the real browser -------------------------------------------------------------------------
SERP_URLS = {
    "bing": "https://www.bing.com/search?q={q}&setlang=en",
    "duckduckgo": "https://html.duckduckgo.com/html/?q={q}",
    "google": "https://www.google.com/search?q={q}&hl=en",
}
_SERP_ERROR = ("if this persists, please email us", "if error persists, please email us", "unexpected error. please try again")
_SERP_JS = """(limit) => {
  const host = location.hostname;
  const rows = [];
  const add = (a, snipEl) => {
    if (!a) return;
    const title = (a.innerText || a.textContent || '').replace(/\\s+/g, ' ').trim();
    const href = a.href || '';
    if (!title || !/^https?:/.test(href)) return;
    rows.push({title: title.slice(0, 200), url: href, snippet: ((snipEl && snipEl.innerText) || '').replace(/\\s+/g, ' ').trim().slice(0, 400)});
  };
  if (host.includes('bing.')) {
    document.querySelectorAll('li.b_algo').forEach((li) => add(li.querySelector('h2 a'), li.querySelector('.b_caption p, p')));
  } else if (host.includes('duckduckgo.')) {
    document.querySelectorAll('.result, article[data-testid="result"]').forEach((r) => add(
      r.querySelector('a.result__a, a[data-testid="result-title-a"], h2 a'),
      r.querySelector('.result__snippet, [data-result="snippet"]')));
  } else {
    document.querySelectorAll('#search a, #rso a').forEach((a) => {
      const h = a.querySelector('h3');
      if (!h) return;
      const box = a.closest('div.g, div[data-hveid], div[data-snc]');
      const sn = box && box.querySelector('.VwiC3b, [data-sncf], [style*="-webkit-line-clamp"]');
      rows.push({title: h.innerText.trim().slice(0, 200), url: a.href, snippet: ((sn && sn.innerText) || '').trim().slice(0, 400)});
    });
  }
  return rows.slice(0, limit * 2);
}"""


def _serp(cmd: dict) -> dict:
    """Run one search in a background tab of the real browser and read the results from the DOM."""
    from urllib.parse import quote_plus

    engine = str(cmd.get("engine") or "bing").lower()
    query = str(cmd.get("query") or "").strip()
    limit = max(1, min(int(cmd.get("count") or 8), 12))
    if engine not in SERP_URLS or not query:
        raise RuntimeError("serp needs engine (bing|duckduckgo|google) and query")
    _ensure_page()
    page = _browser_context.new_page()
    try:
        url = SERP_URLS[engine].format(q=quote_plus(query))
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(800)
        consent = _dismiss_consent(page)
        _wait_content(page, 5000)
        try:
            text = page.inner_text("body")[:4000]
        except Exception:
            text = ""
        wall = bot_wall(page.url, page.title(), text)
        if wall:
            return {"ok": False, "engine": engine, "blocked": wall.get("bot_wall_kind") or "verification", "url": page.url}
        low = text.lower()
        if any(cue in low for cue in _SERP_ERROR):
            return {"ok": False, "engine": engine, "blocked": "error page", "url": page.url}
        rows = page.evaluate(_SERP_JS, limit) or []
        return {"ok": True, "engine": engine, "url": page.url, "results": rows, "consent": consent}
    finally:
        try:
            page.close()
        except Exception:
            pass
        try:
            if _browser_page is not None:
                _browser_page.bring_to_front()
        except Exception:
            pass


def _dump(page):
    page.screenshot(path=SHOT, full_page=False)
    try:
        text = page.inner_text("body")
    except Exception:
        text = ""
    full = text or ""
    omitted = len(full) > 12000
    raw = full[:6000] + "\n…\n" + full[-6000:] if omitted else full
    try:
        composer = page.evaluate(
            """() => {
              const el = document.activeElement;
              if (!el) return '';
              if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') return String(el.value || '').slice(0, 500);
              if (el.isContentEditable) return String(el.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 500);
              return '';
            }"""
        )
    except Exception:
        composer = ""
    Path(LAST).write_text(
        json.dumps({"url": page.url, "title": page.title(), "viewport": {"width": VIEW_W, "height": VIEW_H}})
    )
    return annotate_page(
        {
            "ok": True,
            "url": page.url,
            "title": page.title(),
            "text": raw,
            "text_omitted": omitted,
            "composer": composer or "",
            "viewport": {"width": VIEW_W, "height": VIEW_H},
            "screenshot_path": SHOT,
            "screenshot_name": "page.png",
        }
    )


# Snapshot collector: open overlays / listboxes first, then other controls. Walks open shadow roots.
# start is the first ref index so iframes can share one e0..eN sequence.
_SNAPSHOT_JS = """(arg) => {
  const opts = (arg && typeof arg === 'object') ? arg : {start: arg};
  const start = opts.start;
  const limit = Number(opts.limit) || 150;
  const find = String(opts.find || '').toLowerCase().split(/\\s+/).filter((w) => w.length > 1);
  // Calendar days too ([role=gridcell], dated cells, focusable labelled cells): without them a date can't be clicked by ref.
  const BASE = 'a, button, input, textarea, select, option, label, summary, [role="button"], [role="link"], [role="textbox"], [role="searchbox"], [role="checkbox"], [role="radio"], [role="combobox"], [role="option"], [role="listbox"], [role="tab"], [role="menuitem"], [role="menuitemradio"], [role="treeitem"], [role="row"], [contenteditable="true"], [role="gridcell"], [data-date], td[title], [aria-label][tabindex], [draggable="true"]';
  const SUGGEST = '[role="option"], [role="menuitem"], [role="menuitemradio"], [role="treeitem"], [role="listbox"] li, [role="listbox"] button, [role="menu"] li, [role="menu"] button, [role="dialog"] li, [role="listbox"] [tabindex]';
  const tags = {A: 'link', BUTTON: 'button', INPUT: 'textbox', TEXTAREA: 'textbox', SELECT: 'combobox', OPTION: 'option', LABEL: 'label', SUMMARY: 'button', LI: 'option', TH: 'columnheader'};
  const inputRole = {submit: 'button', button: 'button', reset: 'button', image: 'button', checkbox: 'checkbox', radio: 'radio', search: 'searchbox', range: 'slider', file: 'file'};
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    // A closed side menu is parked off the page or marked hidden: its links aren't there for a person to click.
    if (r.right <= 0 || el.closest('[aria-hidden="true"]')) return false;
    const st = window.getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none') return false;
    if (Number(st.opacity || 1) > 0.05) return true;
    // Styled dropdowns, tick boxes and file pickers keep the real control see-through on top of their artwork.
    const type = (el.getAttribute('type') || '').toLowerCase();
    return el.tagName === 'SELECT' || (el.tagName === 'INPUT' && ['checkbox', 'radio', 'file'].includes(type));
  };
  const inView = (el) => { const r = el.getBoundingClientRect(); return r.bottom > 0 && r.top < window.innerHeight; };
  const overlayRoot = (el) => {
    const role = (el.getAttribute('role') || '').toLowerCase();
    if (['listbox', 'menu', 'dialog', 'alertdialog', 'list'].includes(role)) return true;
    const st = window.getComputedStyle(el);
    const z = parseInt(st.zIndex, 10);
    return (st.position === 'fixed' || st.position === 'absolute') && Number.isFinite(z) && z >= 10 && el.getBoundingClientRect().height > 24;
  };
  const collect = (root, selector) => {
    const out = [];
    const visit = (node) => {
      if (!node || !node.querySelectorAll) return;
      for (const el of node.querySelectorAll(selector)) out.push(el);
      for (const el of node.querySelectorAll('*')) {
        if (el.shadowRoot) visit(el.shadowRoot);
      }
    };
    visit(root);
    return out;
  };
  document.querySelectorAll('[data-checkme-ref]').forEach((el) => el.removeAttribute('data-checkme-ref'));
  const suggest = [];
  const rest = [];
  const seen = new Set();
  const add = (el, bucket) => {
    if (!el || seen.has(el) || !visible(el)) return;
    seen.add(el);
    bucket.push(el);
  };
  for (const el of collect(document, SUGGEST)) add(el, suggest);
  for (const el of collect(document, '*')) {
    if (!overlayRoot(el) || !visible(el)) continue;
    for (const child of collect(el, BASE + ', li, button, [tabindex]:not([tabindex="-1"])')) add(child, suggest);
  }
  const INTERACTIVE = 'a, button, input, textarea, select, option, label, summary, [role="button"], [role="link"], [role="checkbox"], [role="radio"], [role="tab"], [role="menuitem"], [role="option"], [contenteditable="true"]';
  // Clickable things that aren't links or buttons: table headers that sort, and anything the page styles as clickable.
  const looksClickable = (root) => {
    const out = [];
    const nodes = Array.from(root.querySelectorAll('th, [onclick], [oncontextmenu], [ondblclick], [onmouseover], [onmouseenter], figure, div, span, li, td, img, svg')).slice(0, 2500);
    for (const el of nodes) {
      if (el.closest(INTERACTIVE)) continue;
      if (el.tagName === 'TH' || el.tagName === 'FIGURE' || ['onclick', 'oncontextmenu', 'ondblclick', 'onmouseover', 'onmouseenter'].some((a) => el.hasAttribute(a))) { out.push(el); continue; }
      if (el.tagName === 'IMG' && el.getBoundingClientRect().width >= 40 && !el.closest('figure')) { out.push(el); continue; }
      const st = window.getComputedStyle(el);
      if (st.cursor !== 'pointer') continue;
      const up = el.parentElement;
      if (up && window.getComputedStyle(up).cursor === 'pointer') continue;
      out.push(el);
    }
    return out.slice(0, 80);
  };
  for (const el of collect(document, BASE)) add(el, rest);
  for (const el of looksClickable(document)) add(el, rest);
  // Page order keeps refs the same after a scroll; on-screen first only matters when the list has to be cut.
  const ordered = suggest.length + rest.length <= limit ? suggest.concat(rest) : suggest.filter(inView).concat(suggest.filter((el) => !inView(el)))
    .concat(rest.filter(inView)).concat(rest.filter((el) => !inView(el)));
  const hay = (el) => [el.getAttribute('aria-label'), el.innerText, el.getAttribute('placeholder'), el.getAttribute('title'), el.getAttribute('name'), el.id]
    .filter(Boolean).join(' ').toLowerCase();
  const hits = (el) => find.reduce((n, w) => n + (hay(el).includes(w) ? 1 : 0), 0);
  const ranked = find.length ? ordered.map((el, i) => [el, hits(el), i]).sort((a, b) => (b[1] - a[1]) || (a[2] - b[2])).map((row) => row[0]) : ordered;
  try { window.__checkmeSnapTotal = ordered.length; } catch (e) {}
  // A field with no name of its own: its label through aria, or the short text of the box around it ("Select State").
  // A button that is only an icon (download, edit, delete in an Action column) has no text: name it by what its icon
  // says, from tooltips, an SVG title, a material-icon word, an icon class (fa-download), a <use> link or an image file.
  const ICON_SKIP = new Set(['fa', 'fas', 'far', 'fab', 'fal', 'fad', 'solid', 'regular', 'light', 'brands', 'fw', 'lg', 'sm', 'xs', '2x', '3x',
    'mdi', 'bi', 'icon', 'icons', 'glyphicon', 'anticon', 'ti', 'la', 'las', 'lar', 'lni', 'ri', 'feather', 'svg-inline--fa', 'inline',
    'btn', 'button', 'action', 'actions', 'small', 'large', 'pointer', 'clickable', 'ng-star-inserted', 'notranslate', 'spin', 'outline', 'outlined']);
  const iconWords = (s) => String(s || '').split(/[-_]+/).filter((w) => w && !['icon', 'ico', 'img', 'svg'].includes(w.toLowerCase())).join(' ').trim().slice(0, 40);
  const oneLine = (s) => String(s || '').split(' ').filter(Boolean).join(' ').trim().slice(0, 60);
  const iconName = (el) => {
    const nodes = [el].concat(Array.from(el.querySelectorAll('*')).slice(0, 12));
    const tips = ['aria-label', 'title', 'data-tooltip', 'data-original-title', 'data-bs-original-title', 'data-title', 'mattooltip',
      'ng-reflect-message', 'ng-reflect-mat-tooltip', 'ngbtooltip', 'ptooltip', 'tooltip', 'data-tip', 'data-icon', 'alt'];
    for (const n of nodes) {
      for (const a of tips) {
        const v = n.getAttribute && n.getAttribute(a);
        if (v && v.trim() && v.trim().length < 60) return oneLine(v) + ' icon';
      }
      if (n.tagName && n.tagName.toLowerCase() === 'title' && (n.textContent || '').trim()) return oneLine(n.textContent) + ' icon';
    }
    for (const n of nodes) {
      const cls = String((n.className && (n.className.baseVal !== undefined ? n.className.baseVal : n.className)) || '').toLowerCase();
      const tag = String(n.tagName || '').toLowerCase();
      if (tag === 'mat-icon' || /(^| )(material-icons|material-symbols)/.test(cls)) {
        const t = (n.textContent || '').trim();
        if (t && t.length < 40) return iconWords(t) + ' icon';
      }
      if (tag === 'use') {
        const href = n.getAttribute('href') || n.getAttribute('xlink:href') || '';
        const w = href.split('#').pop();
        if (w) return iconWords(w.replace(/^(icon|i|ico)-/, '')) + ' icon';
      }
      if (tag === 'img' && n.getAttribute('src')) {
        const f = String(n.getAttribute('src')).split('/').pop().split('?')[0].split('.')[0];
        if (f && f.length < 40 && !/^data:/.test(f)) return iconWords(f) + ' icon';
      }
    }
    for (const n of nodes) {
      const cls = String((n.className && (n.className.baseVal !== undefined ? n.className.baseVal : n.className)) || '').toLowerCase();
      for (const tok of cls.split(' ')) {
        const m = tok.trim().match(/^(?:fa|fas|far|mdi|bi|icon|glyphicon|anticon|ti|la|lni|ri|feather|ion|ico|pi|uil)-(.+)$/);
        if (m && !ICON_SKIP.has(m[1]) && !ICON_SKIP.has(tok.trim())) return iconWords(m[1]) + ' icon';
      }
    }
    return '';
  };
  const contextName = (el) => {
    if (!['INPUT', 'TEXTAREA'].includes(el.tagName) && el.getAttribute('role') !== 'combobox') {
      return String(el.getAttribute('alt') || el.getAttribute('title') || iconName(el) || el.id || '').slice(0, 80);
    }
    const by = (el.getAttribute('aria-labelledby') || '').split(/\\s+/).map((id) => { const n = id && el.ownerDocument.getElementById(id); return n ? n.textContent : ''; }).join(' ').trim();
    if (by) return by.slice(0, 80);
    let box = el.parentElement;
    for (let depth = 0; box && depth < 4; depth += 1, box = box.parentElement) {
      const lines = String(box.innerText || '').split('\\n').map((l) => l.trim()).filter(Boolean);
      // Text beside another control belongs to that control, not to this field.
      if (lines.length > 2 || box.querySelector('button, a[href], select, [role="button"]')) return '';
      if (lines.length) return lines.join(' ').slice(0, 80);
    }
    return '';
  };
  // Identical controls ("Add to cart" on every product) say what they belong to.
  const nearText = (el, name) => {
    if (el.tagName === 'TH' && el.closest('table')) {
      const table = el.closest('table');
      const label = table.getAttribute('aria-label') || (table.caption && table.caption.innerText) || table.id;
      return String(label || 'table ' + (Array.from(el.ownerDocument.querySelectorAll('table')).indexOf(table) + 1)).slice(0, 50);
    }
    let best = '';
    let node = el.parentElement;
    for (let depth = 0; node && depth < 6; depth += 1, node = node.parentElement) {
      const lines = String(node.innerText || '').split('\\n').map((l) => l.trim()).filter(Boolean);
      if (lines.filter((l) => l === name).length > 1) break;
      const others = lines.filter((l) => l !== name && l.length > 2);
      if (others.length) best = others[0].replace(/\\s+/g, ' ').slice(0, 50);
      if (others.length >= 2) break;
    }
    return best;
  };
  const addNear = (rows, elOf) => {
    const counts = {};
    // A label and the box it names (a checkbox and "Sports") share a name without being two of the same control, so the
    // label doesn't count, and neither gets a neighbour's text in brackets ("Sports (Reading)" read as Reading).
    const labelOfListed = (el) => !!(el && el.tagName === 'LABEL' && el.control);
    rows.forEach((n, i) => { if (n.name && !labelOfListed(elOf(i))) counts[n.name] = (counts[n.name] || 0) + 1; });
    rows.forEach((n, i) => { if (!n.name && !n.options) { n.name = contextName(elOf(i)); } });
    let budget = 60;
    rows.forEach((n, i) => {
      if (counts[n.name] > 1 && budget > 0 && !labelOfListed(elOf(i))) {
        budget -= 1;
        const near = nearText(elOf(i), n.name);
        if (near && !n.name.includes(near)) n.near = near;
      }
    });
    return rows;
  };
  // What a control is showing right now, so a step can be checked without guessing from the page's text.
  const stateOf = (el) => {
    const out = {};
    const type = (el.getAttribute('type') || '').toLowerCase();
    const aria = (name) => el.getAttribute('aria-' + name);
    if (el.tagName === 'INPUT' && (type === 'checkbox' || type === 'radio')) out.checked = !!el.checked;
    else if (aria('checked') !== null) out.checked = aria('checked') === 'true';
    if (aria('selected') !== null) out.selected = aria('selected') === 'true';
    if (aria('expanded') !== null) out.expanded = aria('expanded') === 'true';
    if (el.disabled === true || aria('disabled') === 'true') out.disabled = true;
    const secret = type === 'password' || (el.getAttribute('autocomplete') || '').toLowerCase().startsWith('cc-') || (el.getAttribute('autocomplete') || '').toLowerCase() === 'one-time-code';
    if ((el.tagName === 'TEXTAREA' || (el.tagName === 'INPUT' && !['checkbox', 'radio', 'button', 'submit', 'reset', 'file', 'image', 'hidden'].includes(type))) && !secret) {
      out.value = String(el.value || '').slice(0, 80);
    }
    return out;
  };
  // A tick box's value is usually just "on": its label, or the text beside it, says what it is.
  const boxName = (el) => {
    const labelled = el.labels && el.labels[0] ? el.labels[0].innerText : '';
    const beside = el.nextSibling && el.nextSibling.nodeType === 3 ? el.nextSibling.textContent : (el.previousSibling && el.previousSibling.nodeType === 3 ? el.previousSibling.textContent : '');
    return (el.getAttribute('aria-label') || labelled || beside || el.getAttribute('name') || '').replace(/\\s+/g, ' ').trim().slice(0, 80);
  };
  const isBox = (el) => el.tagName === 'INPUT' && ['checkbox', 'radio'].includes((el.getAttribute('type') || '').toLowerCase());
  const origin = Number(start) || 0;
  const shownEls = ranked.slice(0, limit);
  return addNear(shownEls.map((el, i) => {
    const ref = 'e' + (origin + i);
    try { el.setAttribute('data-checkme-ref', ref); } catch (e) {}
    const secretField = el.tagName === 'INPUT' && (el.getAttribute('type') || '').toLowerCase() === 'password';
    const name = (el.getAttribute('aria-label') || el.innerText || el.getAttribute('placeholder') || (secretField ? '' : el.value) || el.getAttribute('title') || el.getAttribute('name') || '').replace(/\\s+/g, ' ').trim().slice(0, 80);
    const r = el.getBoundingClientRect();
    const attr = (k) => (el.getAttribute(k) || '').slice(0, 120);
    let label = '';
    try { if (el.labels && el.labels.length) label = (el.labels[0].innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 80); } catch (e) {}
    const role = (el.getAttribute('role') || (el.tagName === 'INPUT' && inputRole[(el.getAttribute('type') || '').toLowerCase()]) || tags[el.tagName] || el.tagName.toLowerCase());
    return {
      ref, role, name,
      tag: el.tagName.toLowerCase(),
      href: el.href || '',
      input_type: el.getAttribute('type') || '',
      in_view: inView(el),
      overlay: suggest.includes(el),
      id: attr('id'),
      name_attr: attr('name'),
      placeholder: attr('placeholder'),
      aria_label: attr('aria-label'),
      testid: attr('data-testid') || attr('data-test') || attr('data-qa') || attr('data-cy'),
      label,
      autocomplete: attr('autocomplete'),
      download: el.hasAttribute('download') ? (attr('download') || '1') : '',
      ...stateOf(el),
      ...(isBox(el) ? { name: boxName(el) } : {}),
      ...(el.tagName === 'SELECT' ? {
        name: (el.getAttribute('aria-label') || label || el.getAttribute('name') || '').slice(0, 80),
        options: Array.from(el.options || []).slice(0, 25).map((o) => (o.text || '').replace(/\\s+/g, ' ').trim().slice(0, 40)),
        selected: el.selectedOptions && el.selectedOptions[0] ? (el.selectedOptions[0].text || '').trim().slice(0, 40) : '',
      } : {}),
      x: Math.round(r.x + r.width / 2),
      y: Math.round(r.y + r.height / 2),
    };
  }), (i) => shownEls[i]);
}"""

# Visible type-ahead / menu rows (open shadow roots included). Used while picking a suggestion.
_SUGGEST_JS = """() => {
  const SEL = '[role="option"], [role="menuitem"], [role="menuitemradio"], [role="treeitem"], [role="listbox"] li, [role="listbox"] button, [role="menu"] li, [role="menu"] button, [role="dialog"] li, [role="listbox"] [tabindex]';
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    const st = window.getComputedStyle(el);
    return st.visibility !== 'hidden' && st.display !== 'none' && Number(st.opacity || 1) > 0.05;
  };
  const overlayRoot = (el) => {
    const role = (el.getAttribute('role') || '').toLowerCase();
    if (['listbox', 'menu', 'dialog', 'alertdialog', 'list'].includes(role)) return true;
    const st = window.getComputedStyle(el);
    const z = parseInt(st.zIndex, 10);
    return (st.position === 'fixed' || st.position === 'absolute') && Number.isFinite(z) && z >= 10 && el.getBoundingClientRect().height > 24;
  };
  const collect = (root, selector) => {
    const out = [];
    const visit = (node) => {
      if (!node || !node.querySelectorAll) return;
      for (const el of node.querySelectorAll(selector)) out.push(el);
      for (const el of node.querySelectorAll('*')) {
        if (el.shadowRoot) visit(el.shadowRoot);
      }
    };
    visit(root);
    return out;
  };
  const seen = new Set();
  const rows = [];
  const push = (el) => {
    if (!el || seen.has(el) || !visible(el)) return;
    seen.add(el);
    const name = (el.getAttribute('aria-label') || el.innerText || el.getAttribute('title') || '').replace(/\\s+/g, ' ').trim().slice(0, 120);
    if (name.length < 1) return;
    const r = el.getBoundingClientRect();
    rows.push({
      name,
      role: (el.getAttribute('role') || el.tagName || '').toLowerCase(),
      x: Math.round(r.x + r.width / 2),
      y: Math.round(r.y + r.height / 2),
    });
  };
  for (const el of collect(document, SEL)) push(el);
  for (const el of collect(document, '*')) {
    if (!overlayRoot(el) || !visible(el)) continue;
    for (const child of collect(el, 'li, button, a, [role="option"], [role="menuitem"], [tabindex]:not([tabindex="-1"])')) push(child);
  }
  return rows.slice(0, 40);
}"""


def _frames_of(page):
    try:
        frames = list(page.frames)
    except Exception:
        frames = []
    return frames[:16] if frames else [page]


def max_elements() -> int:
    try:
        return max(40, min(400, int(CONFIG.get("max_elements") or MAX_ELEMENTS)))
    except (TypeError, ValueError):
        return MAX_ELEMENTS


def omitted_line(omitted: int) -> str:
    """The note under a cut-off element list, so the model knows the page has more than it sees."""
    if omitted <= 0:
        return ""
    return (
        f"… {omitted} more elements are not listed. Scroll to them, or call browser_snapshot with find=\"words\" "
        "(for example the menu item or report name) to list the matching ones first."
    )


def _frame_text(page, per_frame: int = 2000, total: int = 8000) -> str:
    """Text inside the page's frames, which the main page's text doesn't include. Each is labelled with where it's from."""
    parts: list[str] = []
    room = total
    for frame in _frames_of(page)[1:]:
        if room <= 0:
            break
        try:
            text = str(frame.evaluate("() => (document.body && document.body.innerText) || ''") or "").strip()
        except Exception:
            continue
        if not text:
            continue
        piece = text[: min(per_frame, room)]
        room -= len(piece)
        parts.append(f"[frame {_strip_url(getattr(frame, 'url', ''))}]\n{piece}")
    return "\n".join(parts)


def _snapshot(page, find: str = ""):
    nodes: list[dict] = []
    start = 0
    cap = max_elements()
    total = 0
    for frame in _frames_of(page):
        try:
            part = frame.evaluate(_SNAPSHOT_JS, {"start": start, "find": find, "limit": cap - start})
        except Exception:
            continue
        if not isinstance(part, list):
            continue
        try:
            total += int(frame.evaluate("() => window.__checkmeSnapTotal || 0") or 0)
        except Exception:
            total += len(part)
        nodes.extend(n for n in part if isinstance(n, dict))
        start = len(nodes)
        if start >= cap:
            nodes = nodes[:cap]
            break
    global _elements, _elements_url
    _elements = nodes
    _elements_url = page.url
    _tab_refs[id(page)] = (_elements, _elements_url)
    tree = "\n".join(tree_line(n) for n in _elements)
    omitted = max(0, total - len(_elements))
    if omitted:
        tree += "\n" + omitted_line(omitted)
    data = _dump(page)
    extra = _frame_text(page)
    if extra:
        data["text"] = f"{data.get('text') or ''}\n{extra}".strip()
    data["tree"] = tree
    if omitted:
        data["elements_omitted"] = omitted
    data["elements"] = _elements
    facts = _page_facts(page)
    if facts:
        data["verified"] = facts
        if facts.get("tables"):
            data["tables"] = facts["tables"]
        if facts.get("alerts"):
            data["alerts"] = facts["alerts"]
    if _downloads:
        data["downloads"] = list(_downloads[-8:])
    return annotate_page(data)


def _find(ref: str):
    for item in _elements:
        if item.get("ref") == ref:
            return item
    return None


def _has(loc) -> bool:
    if loc is None:
        return False
    try:
        return loc.count() > 0
    except Exception:
        return True


_REF = re.compile(r"^e\d+$")


def _locator(page, step, node):
    """Resolve a step's target. Snapshot refs map to the exact element the snapshot tagged
    (data-checkme-ref); fuzzy text matching is only for free-form selectors, and exact matches win,
    so a ref for a search box can never resolve to an unrelated link that merely contains the same word."""
    ref = str(step.get("ref") or step.get("selector") or "").strip()
    if ref and _REF.match(ref):
        for frame in _frames_of(page):  # the page itself, then its frames: a sign-in form often sits in one
            loc = frame.locator(f'[data-checkme-ref="{ref}"]').first
            if _has(loc):
                return loc
        if node and node.get("name"):
            role = str(node.get("role") or "generic")
            try:
                loc = page.get_by_role(role, name=node["name"], exact=True).first
            except Exception:
                loc = None
            if _has(loc):
                return loc
        return None
    if not ref:
        return None
    for factory in (
        lambda: page.locator(ref).first,
        lambda: page.get_by_label(ref, exact=True).first,
        lambda: page.get_by_placeholder(ref, exact=True).first,
        lambda: page.get_by_role("textbox", name=ref, exact=True).first,
        lambda: page.get_by_role("combobox", name=ref, exact=True).first,
        lambda: page.get_by_role("searchbox", name=ref, exact=True).first,
        lambda: page.get_by_role("option", name=ref, exact=False).first,
        lambda: page.get_by_role("menuitem", name=ref, exact=False).first,
        lambda: page.get_by_role("button", name=ref, exact=True).first,
        lambda: page.get_by_role("link", name=ref, exact=True).first,
        lambda: page.get_by_text(ref, exact=True).first,
        lambda: page.get_by_label(ref, exact=False).first,
        lambda: page.get_by_placeholder(ref, exact=False).first,
        lambda: page.get_by_text(ref, exact=False).first,
    ):
        try:
            loc = factory()
        except Exception:
            loc = None
        if _has(loc):
            return loc
    return None


def _settle(page, timeout: int = 8000) -> None:
    try:
        page.wait_for_load_state("domcontentloaded", timeout=timeout)
    except Exception:
        pass


_PAGE_FACTS_JS = """() => {
  const alerts = Array.from(document.querySelectorAll('[role="alert"], [aria-invalid="true"]'))
    .map((el) => (el.innerText || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim())
    .filter(Boolean).slice(0, 8);
  const fields = Array.from(document.querySelectorAll('input, textarea, select')).slice(0, 40).map((el) => {
    const type = (el.getAttribute('type') || el.tagName || '').toLowerCase();
    let value = el.value || '';
    if (type === 'password') value = value ? '••••' : '';
    return {
      name: (el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('name') || el.id || '').slice(0, 60),
      type,
      value: String(value).slice(0, 120),
      required: !!(el.required || el.getAttribute('aria-required') === 'true'),
    };
  }).filter((f) => f.name || f.value);
  const tables = Array.from(document.querySelectorAll('table')).slice(0, 3).map((t) => {
    const rows = Array.from(t.querySelectorAll('tr')).slice(0, 21).map((r) =>
      Array.from(r.querySelectorAll('th,td')).map((c) => (c.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 80))
    );
    return { headers: rows[0] || [], rows: rows.slice(1, 20) };
  });
  return { alerts, fields, tables };
}"""


def _page_facts(page) -> dict:
    try:
        row = page.evaluate(_PAGE_FACTS_JS)
    except Exception:
        return {}
    return row if isinstance(row, dict) else {}


# Fast browser (docs/BROWSING.md "Fast browser"): event-based waits, stable targets, verified replay, direct
# downloads and a DOM recorder for teach mode. Every piece falls back to the older behaviour on any error.
def smart_waits() -> bool:
    return bool(CONFIG.get("smart_waits", True))


def direct_downloads() -> bool:
    return bool(CONFIG.get("direct_downloads", True))


# Resolves once the DOM has had no mutations for ``quiet`` ms (or after ``cap`` ms): replaces fixed sleeps.
_QUIET_JS = """([quiet, cap]) => new Promise((resolve) => {
  let timer = null, done = false, obs = null;
  const finish = () => { if (done) return; done = true; try { obs && obs.disconnect(); } catch (e) {} resolve(true); };
  try {
    obs = new MutationObserver(() => { clearTimeout(timer); timer = setTimeout(finish, quiet); });
    obs.observe(document.documentElement || document, {subtree: true, childList: true, attributes: true, characterData: true});
  } catch (e) { finish(); return; }
  timer = setTimeout(finish, quiet);
  setTimeout(finish, cap);
})"""

# Steps that usually trigger navigation or async UI (menus, validation, XHR) get a longer quiet window.
_CLICKY = {"click", "dblclick", "double_click", "doubleclick", "press", "key", "select", "select_option", "pick", "check", "uncheck"}


# A visible loading indicator: spinners, progress bars, aria-busy regions. Finished progress bars don't count.
_BUSY_JS = """() => {
  const sel = '[aria-busy="true"], [role="progressbar"], .spinner, .loading, .loader, [id*="loading" i], [class*="loading" i], .spinner-border, .MuiCircularProgress-root, .ant-spin-spinning, [class*="spinner"], [data-loading="true"]';
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4 || r.bottom < 0 || r.top > window.innerHeight) continue;
    const st = window.getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity || 1) < 0.05) continue;
    // A class like "lazy-loading" can stay on a finished element: only a short loading message, or an empty spinner, counts.
    const words = String(el.innerText || '').trim();
    if (el.matches('[id*="loading" i], [class*="loading" i]') && words && !(words.length < 60 && /load|wait/i.test(words))) continue;
    const now = el.getAttribute('aria-valuenow');
    if (now !== null && Number(now) >= Number(el.getAttribute('aria-valuemax') || 100)) continue;
    return true;
  }
  return false;
}"""
BUSY_CAP_MS = 8000


def wait_not_busy(page, cap_ms: int = BUSY_CAP_MS) -> int:
    """If a loading indicator is showing, wait (up to cap_ms) for it to go away. Returns the ms waited."""
    started = time.monotonic()
    try:
        if not page.evaluate(_BUSY_JS):
            return 0
        page.wait_for_function(f"() => !({_BUSY_JS})()", timeout=cap_ms, polling=250)
    except Exception:
        pass  # still busy at the cap, or the page navigated: carry on with what is there
    return int((time.monotonic() - started) * 1000)


# What a click is expected to change: address, title, page size and text, the focused field, open menus and
# dialogs, checked / selected / pressed controls, scroll. Equal before and after = the click did nothing visible.
_PAGE_SIG_JS = """() => {
  const a = document.activeElement;
  const field = a && (a.tagName === 'INPUT' || a.tagName === 'TEXTAREA' || a.tagName === 'SELECT' || a.isContentEditable);
  const count = (sel) => document.querySelectorAll(sel).length;
  return [
    location.href, document.title, document.getElementsByTagName('*').length,
    (() => { const t = ((document.body && document.body.innerText) || '').slice(0, 50000); let h = t.length; for (let i = 0; i < t.length; i += 1) h = (h * 31 + t.charCodeAt(i)) | 0; return h; })(),
    field ? (a.tagName + '#' + (a.id || a.getAttribute('name') || '')) : '',
    count('[role="dialog"], [role="menu"], [role="listbox"], [aria-expanded="true"], [open]'),
    count('input:checked, option:checked, [aria-selected="true"], [aria-pressed="true"], [aria-checked="true"]'),
    Math.round(window.scrollY),
  ].join('|');
}"""
# Steps that should visibly change something; a no-op is worth telling the model about.
EFFECT_KINDS = {"click", "dblclick", "double_click", "doubleclick", "check", "uncheck", "hover"}


def page_signature(page) -> str | None:
    try:
        sig = page.evaluate(_PAGE_SIG_JS)
    except Exception:
        return None  # navigating, or a page that blocks scripts
    return str(sig) if sig is not None else None


def no_effect_note(index: int, kind: str, ref: str) -> str:
    what = f"{kind} {ref}".strip()
    return (
        f"step {index + 1} ({what}) may not have done anything: the page looks the same as before. Check the page; "
        "if nothing opened or changed, try another element (its label or parent), hover first, or use computer_act at its x,y."
    )


def wait_ready(page, kind: str = "", before_url: str | None = None) -> int:
    """Wait for the page to be ready after a step instead of a fixed pause. Returns the ms waited.
    DOMContentLoaded when the URL changed, then DOM quiet (no mutations for 150-250 ms, capped)."""
    started = time.monotonic()
    clicky = kind in _CLICKY
    quiet, cap = (250, 2500) if clicky else (80, 900)
    try:
        if before_url is not None and str(page.url) != before_url:
            page.wait_for_load_state("domcontentloaded", timeout=8000)
    except Exception:
        pass
    navigated = False
    try:
        page.evaluate(_QUIET_JS, [quiet, cap])
        navigated = before_url is not None and str(page.url) != before_url
    except Exception:
        navigated = True  # the step navigated while we waited (execution context destroyed)
    if navigated:
        # Wait for the new document, then for it to settle too.
        try:
            page.wait_for_load_state("domcontentloaded", timeout=8000)
            page.evaluate(_QUIET_JS, [quiet, cap])
        except Exception:
            pass
    if clicky or navigated:
        # A click that sends a request often answers with a pop-up ("Product added") and no change on the page:
        # wait for the requests it started, so the pop-up is in this step's result rather than a later one.
        wait_requests(page, started)
        # Report screens and search pages often show a spinner while results load: wait it out, then settle again.
        if wait_not_busy(page):
            try:
                page.evaluate(_QUIET_JS, [quiet, cap])
            except Exception:
                pass
    return int((time.monotonic() - started) * 1000)


REQUEST_WAIT_MS = 2500


def wait_requests(page, since: float, cap_ms: int = REQUEST_WAIT_MS) -> int:
    """Wait for the page's own requests (fetch, XHR) started at or after ``since`` to finish, up to cap_ms. Older ones,
    such as a page that polls all the time, don't hold this up beyond the cap. Returns the ms waited."""
    watch = _page_watch.get(id(page)) or {}
    inflight = watch.get("inflight")
    if inflight is None:
        return 0
    started = time.monotonic()
    while (time.monotonic() - started) * 1000 < cap_ms:
        if not any(at >= since - 0.05 for at in list(inflight.values())):
            break
        try:
            page.wait_for_timeout(100)
        except Exception:
            break
    try:
        page.wait_for_timeout(150)  # the response's own handler runs, and opens its pop-up, just after it arrives
    except Exception:
        pass
    return int((time.monotonic() - started) * 1000)


def tree_line(node: dict) -> str:
    """One snapshot line for the model: ref, role, name, plus the input type and a download hint."""
    parts = [f"- {node.get('ref')} {node.get('role')} {node.get('name') or ''}".strip()]
    if node.get("near"):
        parts.append(f"({node['near']})")
    kind = str(node.get("input_type") or "").lower()
    if kind and kind not in {"text", "submit", "button"}:
        parts.append(f"[{kind}]")
    if node.get("download") or (node.get("role") == "link" and looks_like_file_url(str(node.get("href") or ""))):
        parts.append("[file]")
    if node.get("options"):
        parts.append(f"[dropdown, now: {node.get('selected') or ''}; options: {' | '.join(str(o) for o in node['options'])}]")
    if node.get("checked") is not None:
        parts.append("[checked]" if node["checked"] else "[not checked]")
    if node.get("selected") is True:
        parts.append("[selected]")
    if node.get("expanded") is not None:
        parts.append("[expanded]" if node["expanded"] else "[collapsed]")
    if node.get("disabled"):
        parts.append("[disabled]")
    if node.get("value"):
        parts.append(f"[value: {node['value']}]")
    return " ".join(parts)


_FILE_EXT = re.compile(
    r"\.(pdf|csv|xlsx?|docx?|pptx?|zip|gz|tgz|rar|7z|json|xml|txt|ics|png|jpe?g|gif|webp|svg|mp3|mp4|mov|apk|dmg|exe|msi|ofx|qif)(?:$|[?#])",
    re.I,
)


def looks_like_file_url(url: str) -> bool:
    text = str(url or "").strip()
    if not text.lower().startswith(("http://", "https://")):
        return False
    path = text.split("://", 1)[1]
    path = path.split("/", 1)[1] if "/" in path else ""
    return bool(_FILE_EXT.search("/" + path)) or bool(re.search(r"[?&](download|export|attachment)=", text, re.I))


# Matched against secret_text(), so word edges work for snake_case and camelCase names. _REC_JS holds a copy.
_SECRET_PATTERN = (
    r"password|passwd|passcode|passphrase|passkey|pwd|cvv|cvc|secret|token|one ?time|\bpass(?:port)?\d*\b|\bpword\b|"
    r"(?:\b|sms|email|mobile|phone|login|user)otp|\btotp\b|\bmfa\b|\b2fa\b|\bcsc\b|\bssn\b|\b[mtu]?pin\d*\b|"
    r"(?:security|verification|verify|auth|authentication|access|login|sms|email) ?code|"
    r"card ?(?:number|num|no)\b|\bcc ?(?:number|num|csc)\b"
)
_SECRET_HINT = re.compile(_SECRET_PATTERN)


def secret_text(text: str) -> str:
    """Lower-case words with camelCase and punctuation split, so `passenger_name` is not read as `pass`."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(text or ""))
    return re.sub(r"[^A-Za-z0-9]+", " ", spaced).lower().strip()


def looks_secret(text: str) -> bool:
    """Whether a field name or label reads like a password, one-time code, card number or similar."""
    return bool(_SECRET_HINT.search(secret_text(text)))


def is_secret_target(target: dict | None) -> bool:
    """A field whose value must never be stored or echoed (password, OTP, card security code...)."""
    t = target or {}
    if str(t.get("input_type") or "").lower() == "password":
        return True
    blob = " ".join(str(t.get(k) or "") for k in ("name_attr", "id", "autocomplete", "label", "placeholder", "aria_label"))
    return looks_secret(blob)


_DESCRIPTOR_KEYS = ("role", "name", "tag", "id", "name_attr", "placeholder", "aria_label", "testid", "label", "input_type", "autocomplete", "href")


def descriptor(node: dict | None) -> dict:
    """Stable, ref-free description of a snapshot element, for replay on a later visit (refs change every load)."""
    out: dict = {}
    for key in _DESCRIPTOR_KEYS:
        value = (node or {}).get(key)
        if value not in (None, "", False):
            out[key] = str(value)[:200]
    return out


_GENERATED_ID = re.compile(r"(^:r|\d{4,}|[0-9a-f]{8,}|^ember\d|^react-|^mui-|^radix-|^headlessui-)", re.I)


def _css_value(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"')


def _target_candidates(page, target: dict):
    """Locator factories for a stored descriptor, most stable first."""
    t = target or {}
    tag = str(t.get("tag") or "").lower()
    role = str(t.get("role") or "")
    name = str(t.get("name") or "")
    out = []
    if t.get("testid"):
        v = _css_value(t["testid"])
        out.append(("testid", lambda: page.locator(f'[data-testid="{v}"], [data-test="{v}"], [data-qa="{v}"], [data-cy="{v}"]')))
    if t.get("id") and not _GENERATED_ID.search(str(t["id"])):
        v = _css_value(t["id"])
        out.append(("id", lambda: page.locator(f'[id="{v}"]')))
    if t.get("name_attr"):
        v = _css_value(t["name_attr"])
        sel = f'{tag}[name="{v}"]' if tag in {"input", "select", "textarea", "button"} else f'[name="{v}"]'
        out.append(("name", lambda: page.locator(sel)))
    if t.get("aria_label"):
        v = _css_value(t["aria_label"])
        out.append(("aria", lambda: page.locator(f'[aria-label="{v}"]')))
    if t.get("label"):
        out.append(("label", lambda: page.get_by_label(str(t["label"]), exact=True)))
    if t.get("placeholder"):
        out.append(("placeholder", lambda: page.get_by_placeholder(str(t["placeholder"]), exact=True)))
    if name and role and role not in {"label", "generic", "div", "span", "li"}:
        out.append(("role", lambda: page.get_by_role(role, name=name, exact=True)))
    if t.get("href") and tag == "a":
        v = _css_value(t["href"])
        out.append(("href", lambda: page.locator(f'a[href="{v}"]')))
    if name and tag in {"a", "button", "summary", "label", "li", "option"}:
        out.append(("text", lambda: page.get_by_text(name, exact=True)))
    return out


def locate_target(page, target: dict):
    """(locator, how) for a stored descriptor: the first strategy matching exactly one element wins; failing that,
    the first strategy matching any. (None, "") when nothing on the page matches."""
    loose = None
    for frame in _frames_of(page):
        for how, factory in _target_candidates(frame, target):
            try:
                loc = factory()
                n = loc.count()
            except Exception:
                continue
            if n == 1:
                return loc.first, how
            if n > 1 and loose is None:
                loose = (loc.first, how + "*")
    return loose if loose is not None else (None, "")


def _verify_step(page, loc, step: dict, target: dict) -> None:
    """Replay check after a step: a typed value must have stuck (password fields: only that it is non-empty)."""
    kind = str(step.get("kind") or "").lower()
    if kind != "fill" or loc is None:
        return
    try:
        value = loc.input_value(timeout=2000)
    except Exception:
        return  # contenteditable or custom widget: nothing to compare
    want = str(step.get("text") or "")
    if is_secret_target(target) or step.get("secret"):
        if want and not value:
            raise RuntimeError("mismatch: the secret field is still empty")
        return
    if want and value.strip() != want.strip():
        raise RuntimeError("mismatch: the field did not keep the typed value")


def _fetch_file(url: str, name_hint: str = "", space: str = "") -> dict:
    """Fetch a file with the browser's own cookies (no click, no download dialog) and save it to DOWNLOAD_DIR."""
    ctx = _space_context(space) if space else _browser_context
    if ctx is None:
        raise RuntimeError("no browser context")
    resp = ctx.request.get(url, timeout=60000, max_redirects=10)
    if not resp.ok:
        raise RuntimeError(f"HTTP {resp.status}")
    headers = {str(k).lower(): str(v) for k, v in (resp.headers or {}).items()}
    ctype = headers.get("content-type", "")
    disp = headers.get("content-disposition", "")
    if "text/html" in ctype.lower() and "attachment" not in disp.lower():
        raise RuntimeError("the link returns a web page, not a file")
    body = resp.body()
    if len(body) > 200 * 1024 * 1024:
        raise RuntimeError("file is larger than 200 MB")
    name = filename_from_headers(disp) or name_hint or url.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1] or "download"
    dest = _unique_download(name)
    dest.write_bytes(body)
    row = remember_download(str(dest), dest.name, url)
    return {**row, "bytes": len(body), "content_type": ctype[:80], "via": "direct"}


def filename_from_headers(disposition: str) -> str:
    text = str(disposition or "")
    m = re.search(r"filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)", text)
    if m:
        from urllib.parse import unquote

        return unquote(m.group(1).strip().strip('"'))[:180]
    m = re.search(r'filename\s*=\s*"([^"]+)"', text) or re.search(r"filename\s*=\s*([^;]+)", text)
    return m.group(1).strip()[:180] if m else ""


# DOM recorder for teach mode: selectors instead of screen coordinates. Secret values are never sent.
_REC_JS = r"""() => {
  if (window.__checkmeRecOn) return; window.__checkmeRecOn = 1;
  const BASE = 'a, button, input, textarea, select, option, label, summary, [role="button"], [role="link"], [role="textbox"], [role="searchbox"], [role="checkbox"], [role="radio"], [role="combobox"], [role="option"], [role="tab"], [role="menuitem"], [contenteditable="true"]';
  const tags = {A: 'link', BUTTON: 'button', INPUT: 'textbox', TEXTAREA: 'textbox', SELECT: 'combobox', OPTION: 'option', LABEL: 'label', SUMMARY: 'button'};
  const inputRole = {submit: 'button', button: 'button', reset: 'button', image: 'button', checkbox: 'checkbox', radio: 'radio', search: 'searchbox', file: 'file'};
  const secretRe = /password|passwd|passcode|passphrase|passkey|pwd|cvv|cvc|secret|token|one ?time|\bpass(?:port)?\d*\b|\bpword\b|(?:\b|sms|email|mobile|phone|login|user)otp|\btotp\b|\bmfa\b|\b2fa\b|\bcsc\b|\bssn\b|\b[mtu]?pin\d*\b|(?:security|verification|verify|auth|authentication|access|login|sms|email) ?code|card ?(?:number|num|no)\b|\bcc ?(?:number|num|csc)\b/;
  const secretText = (s) => s.replace(/([a-z0-9])([A-Z])/g, '$1 $2').replace(/[^A-Za-z0-9]+/g, ' ').toLowerCase();
  const desc = (el) => {
    const a = (k) => (el.getAttribute && el.getAttribute(k) || '').slice(0, 120);
    const type = (a('type') || '').toLowerCase();
    const secret = type === 'password';
    let label = '';
    try { if (el.labels && el.labels.length) label = (el.labels[0].innerText || '').replace(/\s+/g, ' ').trim().slice(0, 80); } catch (e) {}
    const name = (a('aria-label') || (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' ? '' : el.innerText) || a('placeholder') || a('title') || '').replace(/\s+/g, ' ').trim().slice(0, 80);
    return {
      role: a('role') || (el.tagName === 'INPUT' && inputRole[type]) || tags[el.tagName] || (el.tagName || '').toLowerCase(),
      name: secret ? '' : name, tag: (el.tagName || '').toLowerCase(), id: a('id'), name_attr: a('name'),
      placeholder: a('placeholder'), aria_label: a('aria-label'), label, input_type: type, autocomplete: a('autocomplete'),
      testid: a('data-testid') || a('data-test') || a('data-qa') || a('data-cy'), href: el.tagName === 'A' ? (el.href || '') : '',
    };
  };
  const send = (row) => { try { window.__checkmeRecord(Object.assign({url: location.href}, row)); } catch (e) {} };
  const isField = (el) => el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable);
  document.addEventListener('click', (e) => {
    const el = (e.target && e.target.closest) ? (e.target.closest(BASE) || e.target) : e.target;
    if (!el || (isField(el) && !['checkbox', 'radio', 'submit', 'button', 'image', 'file'].includes((el.getAttribute('type') || '').toLowerCase()) && el.tagName !== 'SELECT')) return;
    const type = (el.getAttribute && el.getAttribute('type') || '').toLowerCase();
    if (type === 'checkbox' || type === 'radio' || el.tagName === 'SELECT') return;
    send({kind: 'click', target: desc(el)});
  }, true);
  document.addEventListener('change', (e) => {
    const el = e.target;
    if (!isField(el)) return;
    const t = desc(el);
    const type = t.input_type;
    if (type === 'file') return;
    const secret = type === 'password' || secretRe.test(secretText([t.name_attr, t.id, t.autocomplete, t.label, t.placeholder, t.aria_label].join(' ')));
    if (el.tagName === 'SELECT') { send({kind: 'select', target: t, text: String(el.value || '').slice(0, 200)}); return; }
    if (type === 'checkbox' || type === 'radio') { send({kind: el.checked ? 'check' : 'uncheck', target: t}); return; }
    const value = el.isContentEditable ? el.innerText : el.value;
    send({kind: 'fill', target: t, secret, text: secret ? '' : String(value || '').slice(0, 500)});
  }, true);
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && isField(e.target) && e.target.tagName !== 'TEXTAREA') send({kind: 'press', text: 'Enter', target: desc(e.target)});
  }, true);
}"""

_recording = False
_rec_events: list[dict] = []
_rec_bound: set = set()


def _on_record(source, row) -> None:
    if not _recording or not isinstance(row, dict) or len(_rec_events) >= 500:
        return
    item = {k: row.get(k) for k in ("kind", "target", "text", "secret", "url") if row.get(k) not in (None, "")}
    if item.get("secret"):
        item.pop("text", None)
    item["t"] = round(time.time(), 2)
    _rec_events.append(item)


def _rec_start() -> dict:
    global _recording
    page = _ensure_page()
    ctx = _browser_context
    if ctx is not None and id(ctx) not in _rec_bound:
        ctx.expose_binding("__checkmeRecord", _on_record)
        ctx.add_init_script("(" + _REC_JS + ")()")
        _rec_bound.add(id(ctx))
    for tab in list(_tabs.values()) or [page]:
        try:
            tab.evaluate(_REC_JS)
        except Exception:
            pass
    _rec_events.clear()
    _recording = True
    return {"ok": True, "recording": True, "url": page.url}


def _rec_drain(stop: bool = False) -> dict:
    global _recording
    try:
        _ensure_page().evaluate("1")  # lets queued binding calls arrive
    except Exception:
        pass
    events = list(_rec_events)
    _rec_events.clear()
    if stop:
        _recording = False
    return {"ok": True, "events": events, "recording": _recording}


def _step_target(step: dict) -> dict:
    target = step.get("target")
    return target if isinstance(target, dict) else {}


def _open_pages(page) -> int:
    try:
        return len(page.context.pages)
    except Exception:
        return 0


def _still_same(page, before: str, seconds: float = 3.0) -> bool:
    """A slow site can take a few seconds to react, so wait for the page instead of calling it a failure. A click that
    opened a new tab worked, even though this page looks the same."""
    deadline = time.monotonic() + seconds
    pages = _open_pages(page)
    watch = _page_watch.get(id(page)) or {}
    pop_ups = len(watch.get("dialogs") or [])
    while True:
        if page_signature(page) != before or _open_pages(page) > pages or len(watch.get("dialogs") or []) > pop_ups:
            return False
        if time.monotonic() >= deadline:
            return True
        page.wait_for_timeout(250)


def _fill_note(page, step: dict, node, number: int) -> str:
    """A field that doesn't show what was typed. Secret fields are never read."""
    if is_secret_target(descriptor(node) if node else {}) or step.get("secret"):
        return ""
    want = str(step.get("text") or step.get("value") or "").strip()
    try:
        loc = _locator(page, step, node)
        shown = loc.input_value(timeout=1000) if loc is not None else None
    except Exception:
        return ""
    if want and shown is not None and shown.strip() != want:
        return f"step {number} (fill): the field doesn't show what was typed. Check it before going on."
    return ""


def _act_page(page, actions: list, verify: bool = False):
    """Run steps in order; stop at the first failure and return a fresh snapshot. ``verify`` (replay) also checks
    each step's target was found by its stored descriptor and typed values stuck."""
    completed = 0
    extras: list[dict] = []
    timings: list[dict] = []
    trace: list[dict] = []
    warnings: list[str] = []
    started = time.monotonic()
    smart = smart_waits()
    try:
        for step in actions:
            kind = str(step.get("kind") or "").lower()
            t0 = time.monotonic()
            before = str(getattr(page, "url", "") or "")
            sig_before = page_signature(page) if kind in EFFECT_KINDS else None
            pages_before = _open_pages(page)
            ref = str(step.get("ref") or step.get("selector") or "").strip()
            node = _find(ref) if ref else None
            if verify and _step_target(step) and kind not in {"press", "key", "scroll", "wait", "reload", "back", "forward"}:
                loc, how = locate_target(page, _step_target(step))
                if loc is None:
                    raise RuntimeError("mismatch: the recorded element is not on this page")
                step = {**step, "_loc": loc, "_how": how}
            extra = _act_step(page, step)
            if verify:
                _verify_step(page, step.get("_loc"), step, _step_target(step))
            if extra:
                extras.append(extra)
            completed += 1
            target = descriptor(node) if node else _step_target(step)
            trace.append({"i": completed - 1, "kind": kind, "target": target, "secret": is_secret_target(target), **({"how": step["_how"]} if step.get("_how") else {})})
            act_ms = int((time.monotonic() - t0) * 1000)
            if smart:
                wait_ms = wait_ready(page, kind, before)
            else:
                pause = 700 if kind in {"fill", "type", "select", "pick", "select_option", "upload", "download"} else 250
                page.wait_for_timeout(pause)
                wait_ms = pause
            timings.append({"kind": kind, "act_ms": act_ms, "wait_ms": wait_ms})
            if step.get("_already"):
                warnings.append(f"step {completed} ({kind}): that option was already chosen in this dropdown, so nothing needed to change. Carry on with the next step.")
            if sig_before is not None and _open_pages(page) <= pages_before and _still_same(page, sig_before):
                # Never click again by itself: a change the page doesn't show (an item added, a form sent) would happen twice.
                trace[-1]["no_effect"] = True
                warnings.append(no_effect_note(completed - 1, kind, ref))
            if kind == "fill" and not verify:
                note = _fill_note(page, step, node, completed)
                if note:
                    warnings.append(note)
    except Exception as exc:
        _settle(page)
        data = _snapshot(page)
        data["ok"] = False
        data["completed"] = completed
        message = str(exc)[:400]
        data["error"] = f"step {completed + 1} failed: {message}"
        if isinstance(exc, WrongSite):
            data["wrong_site"], data["error"] = exc.here, message
        if message.startswith("mismatch"):
            data["mismatch"] = True
        data["hint"] = (
            "The page may have changed. Use the refs in this fresh snapshot (tree) and try again. "
            "For a type-ahead list, type into the field, wait, then click the matching option "
            "(or select/pick with the field ref and the value); if refs miss, computer_observe + "
            "computer_act at x,y or press ArrowDown then Enter. Do not request_takeover for a dropdown. "
            "Check verified.alerts after a failed fill."
        )
        _merge_extras(data, extras)
        data["trace"] = trace
        if warnings:
            data["warnings"] = warnings
        data["timing"] = {"steps": timings, "total_ms": int((time.monotonic() - started) * 1000)}
        return data
    _settle(page)
    data = _snapshot(page)
    data["completed"] = completed
    _merge_extras(data, extras)
    data["trace"] = trace
    if warnings:
        data["warnings"] = warnings
    data["timing"] = {"steps": timings, "total_ms": int((time.monotonic() - started) * 1000)}
    return data


def _merge_extras(data: dict, extras: list[dict]) -> None:
    downloads = list(data.get("downloads") or [])
    uploads = []
    for extra in extras:
        if extra.get("download"):
            downloads.append(extra["download"])
        if extra.get("upload"):
            uploads.append(extra["upload"])
    if downloads:
        data["downloads"] = downloads
    if uploads:
        data["uploads"] = uploads


def score_option(query: str, name: str) -> int:
    """How well a visible suggestion matches what the agent wants to pick (0 = no match)."""
    q = (query or "").strip().lower()
    n = (name or "").strip().lower()
    if not q or not n:
        return 0
    if n == q:
        return 100
    if f"({q})" in n or n.startswith(q + " ") or n.startswith(q + ","):
        return 92
    tokens = [t for t in re.split(r"[^a-z0-9]+", q) if t]
    if tokens and all(t in n for t in tokens):
        return max(50, 85 - max(0, len(n) - len(q)) // 8)
    if q in n:
        return 70
    hits = sum(1 for t in tokens if len(t) >= 3 and t in n)
    if hits:
        return 40 + hits * 8
    return 0


def best_option(query: str, candidates: list[dict]) -> dict | None:
    best = None
    best_score = 0
    for row in candidates or []:
        if not isinstance(row, dict):
            continue
        sc = score_option(query, str(row.get("name") or ""))
        if sc > best_score:
            best_score = sc
            best = row
    return best if best_score >= 40 else None


def looks_combobox(node: dict | None, info: dict | None = None) -> bool:
    role = str((node or {}).get("role") or "").lower()
    tag = str((node or {}).get("tag") or "").lower()
    if role in {"combobox", "searchbox", "listbox"}:
        return True
    if tag == "select":
        return False
    info = info or {}
    if str(info.get("role") or "").lower() in {"combobox", "searchbox"}:
        return True
    if str(info.get("ac") or "").lower() in {"list", "both", "inline"}:
        return True
    if str(info.get("popup") or "").lower() in {"listbox", "menu", "true"}:
        return True
    if info.get("list") or info.get("ce"):
        return True
    return False


def _combobox_info(loc) -> dict:
    if loc is None:
        return {}
    try:
        return loc.evaluate(
            """el => ({
              role: (el.getAttribute('role') || '').toLowerCase(),
              ac: (el.getAttribute('aria-autocomplete') || '').toLowerCase(),
              popup: (el.getAttribute('aria-haspopup') || '').toLowerCase(),
              list: el.getAttribute('list') || '',
              tag: (el.tagName || '').toLowerCase(),
              ce: !!el.isContentEditable,
              type: (el.getAttribute('type') || '').toLowerCase(),
              editable: !!(el.isContentEditable || ((el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') && !el.readOnly && !el.disabled
                && !['button', 'submit', 'checkbox', 'radio', 'hidden', 'file', 'image', 'reset'].includes((el.getAttribute('type') || '').toLowerCase()))),
              hint: [el.getAttribute('placeholder'), el.getAttribute('name'), el.id, el.getAttribute('aria-label'),
                     el.getAttribute('data-date-format'), el.className && String(el.className)].filter(Boolean).join(' ').slice(0, 200),
            })"""
        ) or {}
    except Exception:
        return {}


def _click_target(page, loc=None, node=None, x=None, y=None, timeout: int = 12000) -> None:
    if loc is not None:
        try:
            loc.click(timeout=timeout)
            return
        except Exception:
            pass
    if x is None and node:
        x, y = node.get("x"), node.get("y")
    if x is not None and y is not None:
        page.mouse.click(int(x), int(y))
        return
    raise RuntimeError("nothing to click; take a new browser_snapshot")


def _suggestion_hits(page) -> list[dict]:
    hits: list[dict] = []
    for frame in _frames_of(page):
        try:
            rows = frame.evaluate(_SUGGEST_JS)
        except Exception:
            continue
        if isinstance(rows, list):
            hits.extend(r for r in rows if isinstance(r, dict))
    return hits


def _wait_suggestion(page, query: str, tries: int = 12) -> dict | None:
    best = None
    for _ in range(max(1, tries)):
        hit = best_option(query, _suggestion_hits(page))
        if hit is not None:
            sc = score_option(query, str(hit.get("name") or ""))
            if sc >= 60:
                return hit
            best = hit
        page.wait_for_timeout(200)
    return best


def _type_keys(page, text: str, replace: bool) -> None:
    if replace:
        page.keyboard.press("Control+A")
        page.keyboard.press("Backspace")
    page.keyboard.type(text, delay=random.randint(35, 70))


def _click_send_if_draft(page) -> None:
    """If the focused field still holds a draft, click a visible Send or Submit button."""
    try:
        draft = page.evaluate(
            """() => {
              const el = document.activeElement;
              if (!el) return '';
              if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') return String(el.value || '');
              if (el.isContentEditable) return String(el.innerText || '').trim();
              return '';
            }"""
        )
    except Exception:
        return
    if not str(draft or "").strip():
        return
    for name in ("Send", "Submit"):
        try:
            loc = page.get_by_role("button", name=name)
            if loc.count() > 0:
                loc.first.click(timeout=2000)
                return
        except Exception:
            continue


# --- date fields and values that must stick -----------------------------------------------------------------
NATIVE_DATE_TYPES = {"date", "datetime-local", "month", "time", "week"}
_DATE_HINT = re.compile(
    r"(\bdate|\bdob\b|birth|dd\s*[/.-]\s*mm|mm\s*[/.-]\s*dd|yyyy|\bcheck-?in\b|\bcheck-?out\b|datepicker|calendar)", re.I
)
_DATE_FORMATS = (
    "%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%m/%d/%Y", "%d/%m/%y", "%Y%m%d",
    "%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y", "%a %d %b %Y", "%A %d %B %Y", "%a %b %d %Y",
)  # fmt: skip
_MONTH_FORMATS = ("%Y-%m", "%Y/%m", "%m/%Y", "%m-%Y", "%b %Y", "%B %Y")
_TIME = re.compile(r"(\d{1,2}):(\d{2})(?::\d{2})?\s*([ap]\.?m\.?)?", re.I)


def _clean_date_text(text: str) -> str:
    t = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", str(text or ""), flags=re.I)
    return " ".join(t.replace(",", " ").split())


def parse_date(text: str):
    """A calendar date from the usual ways people and sites write one (ISO, 13/05/2026, 13 May 2026, May 13 2026).
    Day-first wins when both readings are valid. Returns a ``datetime.date`` or None."""
    import datetime as _dt

    t = _clean_date_text(text)
    t = _TIME.sub("", t).strip().rstrip("T").strip()
    if "T" in t and re.match(r"\d{4}-\d{2}-\d{2}T", t):
        t = t.split("T", 1)[0]
    for fmt in _DATE_FORMATS:
        try:
            return _dt.datetime.strptime(t, fmt).date()
        except ValueError:
            continue
    return None


def _parse_time(text: str) -> str:
    m = _TIME.search(str(text or ""))
    if not m:
        return ""
    hour, minute, half = int(m.group(1)), int(m.group(2)), (m.group(3) or "").lower().replace(".", "")
    if half == "pm" and hour < 12:
        hour += 12
    if half == "am" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        return ""
    return f"{hour:02d}:{minute:02d}"


def native_date_value(text: str, input_type: str) -> str | None:
    """The value a native <input type=date|datetime-local|month|time> accepts (always ISO), or None if unclear."""
    import datetime as _dt

    kind = (input_type or "").lower()
    raw = str(text or "").strip()
    if kind == "time":
        return _parse_time(raw) or None
    if kind == "month":
        t = _clean_date_text(raw)
        for fmt in _MONTH_FORMATS:
            try:
                return _dt.datetime.strptime(t, fmt).strftime("%Y-%m")
            except ValueError:
                continue
        day = parse_date(raw)
        return day.strftime("%Y-%m") if day else None
    if kind == "week":
        return raw if re.fullmatch(r"\d{4}-W\d{2}", raw) else None
    day = parse_date(raw)
    if day is None:
        return None
    if kind == "datetime-local":
        return f"{day.isoformat()}T{_parse_time(raw) or '00:00'}"
    return day.isoformat()


def date_field_kind(node: dict | None, info: dict | None = None) -> str:
    """"native" for a browser date input, "text" for a text box that holds a date (custom pickers), else ""."""
    node, info = node or {}, info or {}
    typ = str(node.get("input_type") or info.get("type") or "").lower()
    if typ in NATIVE_DATE_TYPES:
        return "native"
    if typ and typ not in {"text", "search", ""}:
        return ""
    hay = " ".join(str(node.get(k) or "") for k in ("placeholder", "name_attr", "aria_label", "label", "id", "name"))
    hay += " " + str(info.get("hint") or "")
    return "text" if _DATE_HINT.search(hay) else ""


def _norm_value(text: str) -> str:
    return re.sub(r"[^0-9a-z]", "", str(text or "").lower())


def value_kept(want: str, got: str, date_like: bool = False) -> bool:
    """Did the field keep what we typed? Tolerates input masks and a picker that rewrites the date's format."""
    w, g = _norm_value(want), _norm_value(got)
    if not w:
        return True
    if not g:
        return False
    if w == g or w in g:
        return True
    if date_like:
        a, b = parse_date(want), parse_date(got)
        return a is not None and a == b
    return len(g) >= len(w) * 0.6 and g in w


def _keep_value(page, loc, text: str, date_like: bool) -> None:
    """After fill(): a React-controlled or masked field can silently drop the value. If it did, type it like a
    person instead. A date text box then gets Tab so the picker commits the date and closes its calendar."""
    try:
        got = loc.input_value(timeout=1500)
    except Exception:
        return  # contenteditable or a custom widget: nothing to read back
    if not value_kept(text, got, date_like):
        try:
            loc.click(timeout=4000)
        except Exception:
            pass
        _type_keys(page, text, replace=True)
        page.wait_for_timeout(150)
    if date_like:
        page.keyboard.press("Tab")
        page.wait_for_timeout(150)


# --- click-to-open pickers -------------------------------------------------------------------------------------
# Many forms show a value in a box that takes no typing (a read-only input, a label, a div): clicking it opens a small
# search box with suggestions, or a calendar. Generic: no site names (docs/BROWSING.md "Pickers").
_MARK_INPUTS_JS = """() => {
  const vis = (el) => { const r = el.getBoundingClientRect(); const st = getComputedStyle(el);
    return r.width > 4 && r.height > 4 && st.visibility !== 'hidden' && st.display !== 'none'; };
  for (const el of document.querySelectorAll('input, textarea, [contenteditable="true"]')) if (vis(el)) el.setAttribute('data-checkme-seen', '1');
  return true;
}"""

# After the click: the field to type in is the focused one if it takes typing, else a text box that just appeared.
_FOCUS_NEW_INPUT_JS = """() => {
  const vis = (el) => { const r = el.getBoundingClientRect(); const st = getComputedStyle(el);
    return r.width > 4 && r.height > 4 && st.visibility !== 'hidden' && st.display !== 'none'; };
  const typable = (el) => el && (el.isContentEditable || ((el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') && !el.readOnly && !el.disabled
    && !['button', 'submit', 'checkbox', 'radio', 'hidden', 'file', 'image', 'reset'].includes((el.getAttribute('type') || '').toLowerCase())));
  let el = document.activeElement;
  if (!typable(el) || !vis(el)) {
    el = Array.from(document.querySelectorAll('input, textarea, [contenteditable="true"]'))
      .find((n) => !n.hasAttribute('data-checkme-seen') && typable(n) && vis(n)) || null;
    if (el) el.focus();
  }
  document.querySelectorAll('[data-checkme-seen]').forEach((n) => n.removeAttribute('data-checkme-seen'));
  return !!el;
}"""

# A calendar on screen: dated cells, month grids (heading + day numbers) and the month arrows.
_CALENDAR_JS = r"""() => {
  // A calendar on screen, read three ways (docs/BROWSING.md "Pickers"): cells with a full date label, month grids
  // (a "January 2027" heading and its day numbers), and the next / previous month arrows. Generic: no site names.
  const vis = (el) => { const r = el.getBoundingClientRect(); const st = getComputedStyle(el);
    return r.width > 2 && r.height > 2 && st.visibility !== 'hidden' && st.display !== 'none' && r.bottom > 0 && r.top < innerHeight; };
  const centre = (el) => { const r = el.getBoundingClientRect(); return { x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2) }; };
  const off = (el) => {
    const c = (String(el.className) + ' ' + String(el.parentElement && el.parentElement.className)).toLowerCase();
    return el.getAttribute('aria-disabled') === 'true' || el.hasAttribute('disabled') || /disabled|outside|other-?month|muted|past|blocked|unavailable/.test(c);
  };
  const cells = [];
  for (const el of document.querySelectorAll('[aria-label], [data-date], [datetime], [title], [role="gridcell"], td')) {
    if (!vis(el) || cells.length >= 400) continue;
    const text = [el.getAttribute('aria-label'), el.getAttribute('data-date'), el.getAttribute('datetime'), el.getAttribute('title')].filter(Boolean).join(' | ');
    if (!text) continue;
    cells.push({ text: text.slice(0, 120), ...centre(el), disabled: off(el) });
  }
  const MONTH = /^(jan(uary)?|feb(ruary)?|mar(ch)?|apr(il)?|may|june?|july?|aug(ust)?|sep(t(ember)?)?|oct(ober)?|nov(ember)?|dec(ember)?)\.?,?\s+'?(\d{2}|\d{4})$/i;
  const heads = [];
  for (const el of document.querySelectorAll('div, span, h1, h2, h3, h4, h5, h6, p, caption, th, strong, b, button, label')) {
    const t = (el.innerText || '').replace(/\s+/g, ' ').trim();
    if (t.length > 20 || !MONTH.test(t) || !vis(el)) continue;
    if (Array.from(el.children).some((c) => MONTH.test((c.innerText || '').replace(/\s+/g, ' ').trim()))) continue;  // the deepest one
    heads.push({ el, t });
  }
  const grids = [];
  for (const { el, t } of heads.slice(0, 4)) {
    let box = el.parentElement;
    for (let level = 0; box && level < 6; level++, box = box.parentElement) {
      const days = [];
      for (const n of box.querySelectorAll('*')) {
        if (n.children.length > 1) continue;
        const txt = (n.innerText || '').trim();
        if (!/^\d{1,2}$/.test(txt) || +txt < 1 || +txt > 31 || !vis(n)) continue;
        if (n.children.length === 1 && (n.children[0].innerText || '').trim() === txt) continue;  // keep the innermost
        days.push({ d: +txt, ...centre(n), disabled: off(n) });
      }
      if (days.length >= 28) {
        if (days.length <= 45) grids.push({ caption: t, days });
        break;
      }
    }
  }
  const arrow = (re) => {
    const el = Array.from(document.querySelectorAll('button, [role="button"], span, div, a, i, svg')).find((n) => {
      if (!vis(n) || n.getBoundingClientRect().width >= 80) return false;
      const s = [n.getAttribute('aria-label'), n.getAttribute('title'), n.getAttribute('data-testid'), n.className && String(n.className.baseVal || n.className)].join(' ').toLowerCase();
      return re.test(s);
    });
    return el ? centre(el) : null;
  };
  return {
    cells, grids,
    next: arrow(/next( month)?\b|navbutton--next|arrow-?right|chevron-?right|\bnext\b|right-?arrow/),
    prev: arrow(/prev(ious)?( month)?\b|navbutton--prev|arrow-?left|chevron-?left|\bprev\b|left-?arrow/),
  };
}"""

_MONTH_NUM = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def caption_month(text: str) -> tuple[int, int] | None:
    """(year, month) from a calendar heading such as "January 2027", "Jan '27" or "Sept 2026"."""
    m = re.match(r"^\s*([a-z]{3})[a-z]*\.?,?\s+'?(\d{2}|\d{4})\s*$", str(text or ""), re.I)
    if not m or m.group(1).lower() not in _MONTH_NUM:
        return None
    year = int(m.group(2))
    return (year + 2000 if year < 100 else year), _MONTH_NUM[m.group(1).lower()]


def calendar_cell(cells: list[dict], want) -> dict | None:
    """The visible calendar cell whose label is the wanted date (``datetime.date``), not disabled."""
    for cell in cells or []:
        if cell.get("disabled"):
            continue
        for part in str(cell.get("text") or "").split("|"):
            if part.strip() and parse_date(part.strip()) == want:
                return cell
    return None


def plan_calendar(data: dict, want) -> tuple[str, dict] | None:
    """The next move in an open calendar: ("click", cell) for the wanted day, ("next" | "prev", arrow) to reach its
    month, or None when there is no calendar or the day can't be picked."""
    cells = data.get("cells") or []
    cell = calendar_cell(cells, want)
    if cell is not None:
        return "click", cell
    shown: list[tuple[int, int]] = []
    for grid in data.get("grids") or []:
        ym = caption_month(str(grid.get("caption") or ""))
        if ym is None:
            continue
        shown.append(ym)
        if ym == (want.year, want.month):
            day = next((d for d in grid.get("days") or [] if d.get("d") == want.day and not d.get("disabled")), None)
            return ("click", day) if day else None
    if not shown:
        for c in cells:
            for part in str(c.get("text") or "").split("|"):
                day = parse_date(part.strip()) if part.strip() else None
                if day is not None:
                    shown.append((day.year, day.month))
    if not shown:
        return None  # no calendar on screen: never click some other arrow (a carousel)
    target = (want.year, want.month)
    if target > max(shown) and data.get("next"):
        return "next", data["next"]
    if target < min(shown) and data.get("prev"):
        return "prev", data["prev"]
    return None


def calendar_open(page) -> bool:
    """A calendar is on screen: dated cells or a month heading with its day numbers."""
    try:
        data = page.evaluate(_CALENDAR_JS) or {}
    except Exception:
        return False
    if any(caption_month(str(g.get("caption") or "")) for g in data.get("grids") or []):
        return True
    return any(parse_date(part.strip()) for c in data.get("cells") or [] for part in str(c.get("text") or "").split("|") if part.strip())


_CALENDAR_JUMP_JS = r"""(wy, wm) => {
  // Calendars with month and year dropdowns (common for birth dates): set those instead of clicking an arrow per month.
  // Only dropdowns inside the calendar itself, never the form's own fields.
  const M = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'];
  const shows = (el) => { const r = el.getBoundingClientRect(); return r.width > 2 && r.height > 2 && getComputedStyle(el).visibility !== 'hidden'; };
  const inCalendar = (el) => el.closest('[class*="calendar" i], [class*="datepicker" i], [class*="date-picker" i], [role="dialog"], [role="application"]');
  let moved = false;
  for (const s of document.querySelectorAll('select')) {
    if (!shows(s) || !inCalendar(s)) continue;
    const opts = Array.from(s.options);
    const texts = opts.map((o) => String(o.text || '').trim().toLowerCase());
    let pick = null;
    if (opts.length >= 10 && texts.filter((t) => /^\d{4}$/.test(t)).length >= opts.length * 0.8) pick = opts.find((o) => o.text.trim() === String(wy));
    else if (opts.length === 12 && texts.every((t, i) => t.startsWith(M[i]))) pick = opts[wm - 1];
    if (pick && s.value !== pick.value) {
      const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set;
      setter.call(s, pick.value);
      s.dispatchEvent(new Event('input', { bubbles: true }));
      s.dispatchEvent(new Event('change', { bubbles: true }));
      moved = true;
    }
  }
  return moved;
}"""


def pick_calendar_day(page, text: str, months: int = 24) -> bool:
    """In an open calendar, click the day for ``text``, moving month by month until it shows. A calendar with month and
    year dropdowns is set with those first, so a date years away (a birth date) is reached. True when picked."""
    want = parse_date(text)
    if want is None:
        return False
    jumped = False
    for _ in range(months):
        try:
            data = page.evaluate(_CALENDAR_JS) or {}
        except Exception:
            return False
        move = plan_calendar(data, want)
        if move is None:
            return False
        if move[0] != "click" and not jumped:
            jumped = True
            try:
                if page.evaluate("(a) => (" + _CALENDAR_JUMP_JS + ")(a[0], a[1])", [want.year, want.month]):
                    page.wait_for_timeout(350)
                    continue
            except Exception:
                pass
        kind, at = move
        page.mouse.click(int(at["x"]), int(at["y"]))
        page.wait_for_timeout(250 if kind == "click" else 350)
        if kind == "click":
            return True
    return False


def open_picker_and_type(page, loc, node, text: str, date_like: bool) -> str:
    """Fill a field that takes no typing: click it, then pick the day in the calendar it opens, or type into the
    search box it opens and click the best suggestion. Returns how it was done."""
    try:
        page.evaluate(_MARK_INPUTS_JS)
    except Exception:
        pass
    _click_target(page, loc, node)
    page.wait_for_timeout(400)
    if (date_like or parse_date(text) is not None) and pick_calendar_day(page, text):
        return "calendar"
    try:
        found = bool(page.evaluate(_FOCUS_NEW_INPUT_JS))
    except Exception:
        found = False
    if not found:
        raise RuntimeError("clicking this field opened nothing to type in; look at the page and pick the value from what opened")
    _type_keys(page, text, replace=True)
    hit = _wait_suggestion(page, text)
    if hit is not None and hit.get("x") is not None:
        page.mouse.click(int(hit["x"]), int(hit["y"]))
        page.wait_for_timeout(250)
        return "option"
    page.keyboard.press("ArrowDown")
    page.wait_for_timeout(120)
    page.keyboard.press("Enter")
    page.wait_for_timeout(200)
    return "keyboard"


def _type_into(page, loc, node, text: str, replace: bool) -> None:
    info = _combobox_info(loc)
    if loc is not None and info and info.get("editable") is False and not info.get("ce"):
        # A box that shows a value but takes no typing: it opens a picker when clicked.
        open_picker_and_type(page, loc, node, text, date_field_kind(node, info) != "")
        return
    dates = date_field_kind(node, info) if replace else ""
    if dates == "native" and loc is not None:
        value = native_date_value(text, str((node or {}).get("input_type") or info.get("type") or "date"))
        if value is None:
            raise RuntimeError(f"could not read {text!r} as a date for this date field; give it as YYYY-MM-DD")
        loc.fill(value, timeout=8000)
        return
    suggest = looks_combobox(node, info)
    if suggest:
        _click_target(page, loc, node)
        page.wait_for_timeout(150)
        _type_keys(page, text, replace=True)
        page.wait_for_timeout(450)
        return
    if loc is not None:
        try:
            if replace:
                loc.fill(text, timeout=8000)
                if not is_secret_target(node) and info.get("type") != "password":
                    _keep_value(page, loc, text, dates == "text")
            else:
                loc.click(timeout=8000)
                page.keyboard.type(text, delay=random.randint(30, 70))
            return
        except Exception:
            loc.click(timeout=8000)
    elif node and node.get("x") is not None:
        page.mouse.click(int(node["x"]), int(node["y"]))
    _type_keys(page, text, replace)
    if replace:
        page.wait_for_timeout(120)


def _native_option(loc, value: str) -> str:
    """The option of a native <select> matching a value or label, whole or in part; names the choices when none does."""
    try:
        options = loc.evaluate("el => Array.from(el.options).map((o) => ({value: o.value, label: (o.text || '').trim()}))")
    except Exception:
        return value
    if not isinstance(options, list) or not options:
        return value
    want = " ".join(value.split()).lower()
    for row in options:
        if str(row.get("value") or "").lower() == want or " ".join(str(row.get("label") or "").split()).lower() == want:
            return str(row.get("value"))
    for row in options:
        if want in " ".join(str(row.get("label") or "").split()).lower():
            return str(row.get("value"))
    choices = " | ".join(str(row.get("label") or "") for row in options)
    raise RuntimeError(f'this dropdown has no option "{value}". Its options are: {choices}')


def pick_suggestion(page, loc, node, text: str) -> str:
    """Choose a value on a native <select> or a custom type-ahead list. Returns how it was picked."""
    value = str(text or "").strip()
    if not value:
        raise RuntimeError("select/pick needs text")
    tag = str((node or {}).get("tag") or "")
    info = _combobox_info(loc)
    if not tag:
        tag = str(info.get("tag") or "")
    if loc is not None and tag == "select":
        chosen = _native_option(loc, value)
        try:
            if loc.input_value(timeout=1000) == chosen:
                return "already"  # nothing will change on the page, and that isn't a failure
        except Exception:
            pass
        loc.select_option(chosen, timeout=12000)
        return "native"
    if tag == "a" and str((node or {}).get("href") or "") and str((node or {}).get("role") or "") != "combobox":
        raise RuntimeError("this is a link, not a dropdown: click it to follow it, or take a snapshot and use the dropdown's own ref")
    if loc is not None and not tag:
        # Only when the element's kind is unknown: on anything else this just waits out its 2.5 s timeout.
        try:
            loc.select_option(value, timeout=2500)
            return "native"
        except Exception:
            pass
    _click_target(page, loc, node)
    page.wait_for_timeout(200)
    if tag and tag not in {"input", "textarea"} and not info.get("ce"):
        # A styled dropdown with no box to type in: choose from the list the click opened.
        hit = _wait_suggestion(page, value, tries=5)
        if hit is not None and hit.get("x") is not None and score_option(value, str(hit.get("name") or "")) >= 40:
            page.mouse.click(int(hit["x"]), int(hit["y"]))
            page.wait_for_timeout(200)
            return "option"
        names = " | ".join(str(row.get("name") or "") for row in _suggestion_hits(page)[:25])
        raise RuntimeError(f'no option "{value}" in the list that opened. It shows: {names or "nothing readable"}')
    _type_keys(page, value, replace=True)
    hit = _wait_suggestion(page, value)
    if hit is not None and hit.get("x") is not None:
        page.mouse.click(int(hit["x"]), int(hit["y"]))
        page.wait_for_timeout(200)
        return "option"
    page.keyboard.press("ArrowDown")
    page.wait_for_timeout(120)
    page.keyboard.press("Enter")
    page.wait_for_timeout(200)
    return "keyboard"


def safe_upload_path(raw: str) -> Path:
    """Only files on the computer workspace may be uploaded into the page."""
    text = str(raw or "").strip()
    if not text:
        raise RuntimeError("upload needs path")
    path = Path(text).expanduser()
    try:
        path = path.resolve()
    except Exception:
        raise RuntimeError(f"upload path is not usable: {text}") from None
    if not path.is_file():
        raise RuntimeError(f"upload file not found: {text}")
    if os.environ.get("CHECKME_BROWSER_HOME") and _HOME.resolve() in path.parents:
        raise RuntimeError("the browser's own files (cookies, sign-ins) can't be uploaded")
    allowed = False
    for root in _UPLOAD_ROOTS:
        try:
            path.relative_to(Path(root).expanduser().resolve())
            allowed = True
            break
        except Exception:
            continue
    if not allowed:
        raise RuntimeError("upload path is outside the computer workspace")
    if path.stat().st_size > _UPLOAD_MAX_B:
        raise RuntimeError("upload is larger than 25 MB")
    return path


def _unique_download(name: str) -> Path:
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", (name or "download"))[:180] or "download"
    dest = DOWNLOAD_DIR / safe
    if not dest.exists():
        return dest
    stem, suffix = dest.stem, dest.suffix
    for i in range(2, 100):
        candidate = DOWNLOAD_DIR / f"{stem}-{i}{suffix}"
        if not candidate.exists():
            return candidate
    return DOWNLOAD_DIR / f"{stem}-{os.getpid()}{suffix}"


def remember_download(path: str, filename: str, url: str = "") -> dict:
    row = {"path": path, "filename": filename, "url": url, "id": uuid.uuid4().hex}
    _downloads.append(row)
    return row


def _upload_file(page, loc, node, step: dict) -> dict:
    path = safe_upload_path(str(step.get("path") or step.get("file") or step.get("text") or ""))
    if loc is not None:
        try:
            loc.set_input_files(str(path), timeout=12000)
            return {"upload": {"path": str(path), "filename": path.name}}
        except Exception:
            pass
    chooser = getattr(page, "expect_file_chooser", None)
    if callable(chooser):
        with chooser(timeout=8000) as pending:
            _click_target(page, loc, node, step.get("x"), step.get("y"))
        pending.value.set_files(str(path))
        return {"upload": {"path": str(path), "filename": path.name}}
    raise RuntimeError("could not attach the file; snapshot a file input (role file) and retry")


def _save_download(download) -> dict:
    key = id(download)
    if key in _saved_downloads:
        return _saved_downloads[key]
    name = str(getattr(download, "suggested_filename", None) or "download")
    dest = _unique_download(name)
    download.save_as(str(dest))
    url = ""
    try:
        url = str(download.url or "")
    except Exception:
        pass
    row = remember_download(str(dest), dest.name, url)
    _saved_downloads[key] = row
    return row


def _click_download(page, loc, node, step: dict) -> dict:
    href = str(step.get("url") or (node or {}).get("href") or _step_target(step).get("href") or "")
    if direct_downloads() and href and ((node or {}).get("download") or looks_like_file_url(href) or step.get("direct")):
        try:
            return {"download": _fetch_file(href, str((node or {}).get("download") or "") if (node or {}).get("download") not in (None, "", "1") else "")}
        except Exception:
            pass  # not a plain file link (needs JS, POST, or a fresh token): click through below
    expect = getattr(page, "expect_download", None)
    if callable(expect):
        try:
            with expect(timeout=int(step.get("wait_ms") or 15000)) as pending:
                _click_target(page, loc, node, step.get("x"), step.get("y"))
            return {"download": _save_download(pending.value)}
        except Exception as exc:
            if _downloads:
                return {"download": _downloads[-1]}
            raise RuntimeError(f"download did not start: {str(exc)[:200]}") from exc
    _click_target(page, loc, node, step.get("x"), step.get("y"))
    if _downloads:
        return {"download": _downloads[-1]}
    raise RuntimeError("download did not start")


class WrongSite(RuntimeError):
    def __init__(self, site: str, here: str):
        self.here = here or "another site"
        super().__init__(
            f"wrong site: the saved sign-in is for {site}, but this page is on {self.here}, so nothing was typed. If this is the "
            f"right sign-in page, add a sign-in for {self.here} in Profile > Vault, or sign in there yourself."
        )


def _frame_host(frame) -> str:
    """The host a frame's content comes from. A blank or inline frame belongs to the page around it."""
    while frame is not None:
        parts = urlparse(str(getattr(frame, "url", "") or ""))
        if parts.scheme in {"http", "https"}:
            return (parts.hostname or "").rstrip(".")
        if parts.scheme not in {"", "about"}:
            return ""
        frame = getattr(frame, "parent_frame", None)
    return ""


def _typing_frame(page, loc=None):
    """The frame the typed text would go to: the field's own, or the one that holds the cursor."""
    if loc is not None:
        handle = loc.element_handle(timeout=8000)
        return handle.owner_frame() if handle else None
    frame = page.main_frame
    while True:
        held = frame.evaluate_handle("() => document.activeElement").as_element()
        inner = held.content_frame() if held else None
        if inner is None:
            return frame
        frame = inner


def check_site(page, step: dict, loc=None) -> None:
    """A saved sign-in is typed only on the site it was saved for, in the page and in the frame that gets the text."""
    site = str(step.get("only_on") or "").lower()
    if not site:
        return
    for host in (_frame_host(page.main_frame), _frame_host(_typing_frame(page, loc))):
        if host != site and not host.endswith("." + site):
            raise WrongSite(site, host)


def _act_step(page, step: dict) -> dict | None:
    kind = str(step.get("kind") or "").lower()
    ref = str(step.get("ref") or step.get("selector") or "").strip()
    node = _find(ref) if ref else None
    loc = step.get("_loc")
    if loc is None:
        loc = _locator(page, step, node) if ref else None
    if loc is None and _step_target(step):
        loc, _how = locate_target(page, _step_target(step))
    if loc is None and node is not None and page.url != _elements_url:
        # The page changed since the snapshot: its coordinates belong to another page.
        node = None
        if step.get("x") is None and kind not in {"press", "key", "scroll", "wait", "reload", "back", "forward"}:
            raise RuntimeError(f"ref {ref} is from an older page; take a new browser_snapshot")
    if step.get("only_on") and loc is None and node is not None and node.get("x") is not None:
        page.mouse.click(int(node["x"]), int(node["y"]))  # put the cursor in the field, so its frame can be checked
    check_site(page, step, loc)
    if kind == "click":
        _click_target(page, loc, node, step.get("x"), step.get("y"))
    elif kind in {"dblclick", "double_click", "doubleclick"}:
        if loc is not None:
            loc.dblclick(timeout=12000)
        elif node and node.get("x") is not None:
            page.mouse.dblclick(int(node["x"]), int(node["y"]))
        else:
            raise RuntimeError(f"unknown ref {ref}; take a new browser_snapshot")
    elif kind in {"rightclick", "contextclick", "context_click"}:
        if loc is not None:
            loc.click(button="right", timeout=12000)
        elif node and node.get("x") is not None:
            page.mouse.click(int(node["x"]), int(node["y"]), button="right")
        else:
            raise RuntimeError(f"unknown ref {ref}; take a new browser_snapshot")
    elif kind in {"fill", "type"}:
        _type_into(page, loc, node, str(step.get("text") or ""), kind == "fill")
        if kind == "type":
            page.keyboard.press("Enter")
            page.wait_for_timeout(400)
            _click_send_if_draft(page)
    elif kind in {"pick_date", "date"}:
        value = str(step.get("text") or step.get("value") or "")
        if parse_date(value) is None:
            raise RuntimeError(f"pick_date needs a date, e.g. 2027-01-18 (got {value!r})")
        if (loc is not None or node is not None) and not calendar_open(page):
            _click_target(page, loc, node)  # the date field: open its calendar
            page.wait_for_timeout(450)
        if not pick_calendar_day(page, value):
            raise RuntimeError(f"couldn't find {value} in the calendar: take a snapshot and click the day, or use its month arrows")
    elif kind in {"select", "select_option", "pick"}:
        if loc is None and node is None:
            raise RuntimeError(f"unknown select ref {ref}; take a new browser_snapshot")
        how = pick_suggestion(page, loc, node, str(step.get("text") or step.get("value") or ""))
        if how == "already":
            step["_already"] = True
    elif kind == "check":
        if loc is None:
            raise RuntimeError(f"unknown check ref {ref}")
        loc.check(timeout=12000)
    elif kind == "uncheck":
        if loc is None:
            raise RuntimeError(f"unknown uncheck ref {ref}")
        loc.uncheck(timeout=12000)
    elif kind == "hover":
        if loc is None:
            raise RuntimeError(f"unknown hover ref {ref}")
        loc.hover(timeout=12000)
    elif kind == "drag":
        to_ref = str(step.get("to") or step.get("to_ref") or "")
        to_node = _find(to_ref) if to_ref else None
        to_loc = _locator(page, {"ref": to_ref}, to_node) if to_ref else None
        if loc is not None and to_loc is not None:
            loc.drag_to(to_loc, timeout=12000)
        else:
            x1 = int((node or {}).get("x") or step.get("x") or 0)
            y1 = int((node or {}).get("y") or step.get("y") or 0)
            x2 = int((to_node or {}).get("x") or step.get("x2") or 0)
            y2 = int((to_node or {}).get("y") or step.get("y2") or 0)
            page.mouse.move(x1, y1)
            page.mouse.down()
            page.mouse.move(x2, y2)
            page.mouse.up()
    elif kind in {"press", "key"}:
        page.keyboard.press(str(step.get("text") or step.get("key") or "Enter"))
    elif kind == "scroll":
        page.mouse.wheel(int(step.get("dx") or 0), int(step.get("dy") or 800))
    elif kind == "wait":
        page.wait_for_timeout(int(step.get("wait_ms") or step.get("ms") or 1000))
    elif kind in {"wait_for", "waitfor"}:
        timeout = int(step.get("wait_ms") or step.get("ms") or 8000)
        needle = str(step.get("text") or ref)
        if loc is not None:
            loc.wait_for(state="visible", timeout=timeout)
        elif needle:
            page.get_by_text(needle, exact=False).first.wait_for(state="visible", timeout=timeout)
        else:
            page.wait_for_timeout(timeout)
    elif kind == "upload":
        return _upload_file(page, loc, node, step)
    elif kind == "accept_dialog":
        _accept_next.update(on=True, text=str(step.get("text") or step.get("value") or "") or None)
    elif kind == "dismiss_dialog":
        _accept_next.update(on=False, text=None)
    elif kind == "download":
        return _click_download(page, loc, node, step)
    elif kind == "reload":
        page.reload(wait_until="domcontentloaded")
    elif kind == "back":
        page.go_back(wait_until="domcontentloaded")
    elif kind == "forward":
        page.go_forward(wait_until="domcontentloaded")
    else:
        raise RuntimeError(f"unsupported action {kind}")
    return None


def _desktop(page, actions: list):
    completed = 0
    for step in actions:
        kind = str(step.get("kind") or "").lower()
        if kind in {"click", "move", "pointer"}:
            page.mouse.click(int(step.get("x") or 0), int(step.get("y") or 0))
        elif kind in {"dblclick", "double_click", "doubleclick"}:
            page.mouse.dblclick(int(step.get("x") or 0), int(step.get("y") or 0))
        elif kind in {"rightclick", "contextclick", "context_click"}:
            page.mouse.click(int(step.get("x") or 0), int(step.get("y") or 0), button="right")
        elif kind in {"type", "fill"}:
            check_site(page, step)
            page.keyboard.type(str(step.get("text") or ""))
        elif kind in {"key", "press"}:
            page.keyboard.press(str(step.get("key") or step.get("text") or "Enter"))
        elif kind == "scroll":
            if step.get("dx") is not None or step.get("dy") is not None:
                page.mouse.wheel(int(step.get("dx") or 0), int(step.get("dy") or 0))
            else:
                direction = str(step.get("direction") or "down")
                amount = int(step.get("amount") or 3) * 240
                page.mouse.wheel(0, -amount if direction == "up" else amount)
        elif kind == "wait":
            page.wait_for_timeout(int(step.get("ms") or 350))
        else:
            raise RuntimeError(f"unsupported computer action {kind}")
        completed += 1
        page.wait_for_timeout(200)
    data = _dump(page)
    data["completed"] = completed
    return data


def page_is_empty(url: str) -> bool:
    u = (url or "").strip().lower()
    return (
        not u
        or u in {"about:blank", "chrome://newtab/", "chrome://new-tab-page/"}
        or "chromewebdata" in u
        or "chrome-error" in u
    )


def should_paint_desktop(url: str, title: str, body_html: str = "") -> bool:
    """Keep fetched HTML that Playwright left on about:blank. Only paint an empty tab."""
    if (title or "").strip() == "Computer":
        return False
    if not page_is_empty(url or ""):
        return False
    html = body_html or ""
    if "Computer is on" in html:
        return False
    return len(html.strip()) < 80


def _needs_desktop(page) -> bool:
    url = ""
    title = ""
    html = ""
    try:
        url = page.url or ""
        title = page.title() or ""
        html = page.evaluate("() => ((document.body && document.body.innerHTML) || '').slice(0, 400)") or ""
    except Exception:
        return True
    return should_paint_desktop(url, title, html)


def _paint_desktop(page):
    """An empty tab stays the idle desktop. Do not open a homepage; teaching must record the user's own work."""
    try:
        page.set_content(READY_HTML, wait_until="domcontentloaded", timeout=10000)
        page.wait_for_timeout(150)
        Path(LAST).write_text(
            json.dumps({"url": "about:blank", "title": "Computer", "viewport": {"width": VIEW_W, "height": VIEW_H}})
        )
        _dump(page)
    except Exception:
        return


def browser_headed() -> bool:
    """Headed Chromium only when asked for and an X display exists (E2B Desktop sets DISPLAY=:0)."""
    return os.environ.get("CHECKME_BROWSER_HEADED") == "1" and bool(os.environ.get("DISPLAY"))


_DEFAULT_UA_PLATFORM = "X11; Linux x86_64"
_pw = None


def _proxy_option(cfg: dict) -> dict | None:
    """Playwright proxy dict from cfg["proxy"] ({server, username, password, bypass}) or None."""
    proxy = cfg.get("proxy") if isinstance(cfg.get("proxy"), dict) else None
    if not proxy or not proxy.get("server"):
        return None
    out = {"server": str(proxy["server"])}
    for key in ("username", "password", "bypass"):
        if proxy.get(key):
            out[key] = str(proxy[key])
    return out


def launch_options(headed: bool, cfg: dict | None = None, browser_version: str = "") -> dict:
    """Options for a browser that looks like a person's Chrome, not an automation harness.

    - no --enable-automation (no "controlled by automated software" bar, navigator.webdriver stays false);
    - the browser's own user agent (headed) so the UA, client hints (sec-ch-ua) and navigator.platform agree;
      headless only swaps "HeadlessChrome" for "Chrome" with the real version;
    - HTTP/2 and QUIC on, like real Chrome (forcing HTTP/1.1 is a strong bot signal for CDNs);
    - the user's locale and timezone, and optionally an egress proxy (BROWSER_PROXY_URL on the API).
    """
    cfg = cfg or {}
    locale = str(cfg.get("locale") or "en-US")
    args = [
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--disable-blink-features=AutomationControlled",
        "--no-first-run",
        "--no-default-browser-check",
        "--password-store=basic",
        f"--lang={locale}",
    ]
    if cfg.get("http2") is False:
        args += ["--disable-http2", "--disable-quic"]
    if headed:
        args += ["--window-position=0,0", f"--window-size={VIEW_W},{VIEW_H + 100}"]
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    opts: dict = {
        "headless": not headed,
        "viewport": {"width": VIEW_W, "height": VIEW_H},
        "args": args,
        "ignore_default_args": ["--enable-automation"],
        "ignore_https_errors": True,
        "locale": locale,
        "accept_downloads": True,
        "downloads_path": str(DOWNLOAD_DIR),
    }
    if cfg.get("timezone"):
        opts["timezone_id"] = str(cfg["timezone"])
    if cfg.get("channel") in {"chrome", "chrome-beta", "msedge"}:
        opts["channel"] = cfg["channel"]
    proxy = _proxy_option(cfg)
    if proxy:
        opts["proxy"] = proxy
    ua = str(cfg.get("user_agent") or "")
    if not ua and not headed and browser_version:
        major = browser_version.split(".")[0]
        ua = f"Mozilla/5.0 ({_DEFAULT_UA_PLATFORM}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
    if ua:
        opts["user_agent"] = ua
    return opts


def accept_language(locale: str) -> str:
    """'en-IN' -> 'en-IN,en;q=0.9' (what Chrome sends for a one-language profile)."""
    loc = (locale or "en-US").strip()
    base = loc.split("-")[0]
    return loc if base == loc else f"{loc},{base};q=0.9"


# Only fixes a property when it gives automation away; patching values a real Chrome already has is itself a tell.
_HARDEN_JS = """(() => {
  try { if (navigator.webdriver) Object.defineProperty(Navigator.prototype, 'webdriver', {get: () => false}); } catch (e) {}
  try { if (!window.chrome) Object.defineProperty(window, 'chrome', {value: {runtime: {}}, configurable: true}); } catch (e) {}
})();"""


def harden_context(ctx) -> None:
    try:
        ctx.add_init_script(_HARDEN_JS)
    except Exception:
        pass


def _browser_version(pw, cfg: dict) -> str:
    """The real Chromium version, for a headless UA without 'HeadlessChrome' (one short extra launch)."""
    try:
        kw = {"headless": True}
        if cfg.get("channel") in {"chrome", "chrome-beta", "msedge"}:
            kw["channel"] = cfg["channel"]
        b = pw.chromium.launch(**kw)
        version = b.version
        b.close()
        return version
    except Exception:
        return ""


_crashed: set = set()


def _page_alive(page) -> bool:
    """Open and not crashed. A crashed tab still says it's open, but every command on it fails."""
    if id(page) in _crashed:
        return False
    try:
        return not page.is_closed()
    except Exception:
        return False


def _drop_browser() -> None:
    """Forget a browser that has gone away, so the next command starts a new one. The profile on disk keeps sign-ins."""
    global _browser_page, _browser_context, _pw, _active_tab
    for space in list(_spaces):
        _close_space(space)
    for stop in (lambda: _browser_context.close(), lambda: _pw.stop()):
        try:
            stop()
        except Exception:
            pass
    _browser_page = _browser_context = _pw = None
    _tabs.clear()
    _tab_space.clear()
    _space_tab.clear()
    _active_tab = ""


def _drop_dead_tabs() -> None:
    """Tabs whose page has gone without a close event: left listed, a command could still be sent to one."""
    global _active_tab
    for tid, page in list(_tabs.items()):
        if not _page_alive(page):
            _tabs.pop(tid, None)
            _tab_space.pop(tid, None)
            _tab_refs.pop(id(page), None)
            _page_watch.pop(id(page), None)
            if id(page) in _crashed:
                _crashed.discard(id(page))
                try:
                    page.close()
                except Exception:
                    pass
    if _active_tab not in _tabs:
        _active_tab = ""


def _launch(profile: str):
    """A persistent Chrome on ``profile`` with the same options for the shared browser and every agent browser."""
    opts = launch_options(browser_headed(), CONFIG, _launch_version)
    if "channel" not in opts:
        opts["channel"] = "chrome"
    try:
        ctx = _pw.chromium.launch_persistent_context(profile, **opts)
    except Exception:
        opts.pop("channel", None)  # Google Chrome not installed: the bundled Chromium still works
        ctx = _pw.chromium.launch_persistent_context(profile, **opts)
    harden_context(ctx)
    # Queue only: these fire while Playwright's driver loop is running (goto, screenshot, first paint).
    ctx.on("page", _on_new_page)
    ctx.on("download", _on_download)
    return ctx


def space_of(cmd: dict) -> str:
    """The agent browser a command is for ("" = the shared browser). Names are checked: they become folder names."""
    raw = str((cmd or {}).get("space") or "").strip()
    if not raw:
        return ""
    if not _SPACE_RE.match(raw):
        raise RuntimeError("bad browser space name")
    return raw


def space_dir(space: str) -> Path:
    return _HOME / "spaces" / space


def _context_space(ctx) -> str:
    for name, c in _spaces.items():
        if c is ctx:
            return name
    return ""


def _forget_tab(tid: str) -> None:
    global _active_tab, _browser_page
    page = _tabs.pop(tid, None)
    space = _tab_space.pop(tid, "")
    if _space_tab.get(space) == tid:
        _space_tab.pop(space, None)
    if page is not None:
        _tab_refs.pop(id(page), None)
        _page_watch.pop(id(page), None)
    if _active_tab == tid:
        shared = [t for t in _tabs if not _tab_space.get(t)]
        _active_tab = shared[-1] if shared else (next(reversed(_tabs), "") if _tabs else "")
        _browser_page = _tabs.get(_active_tab)


def _close_space(space: str) -> None:
    """Close one agent browser. Its profile stays on disk."""
    ctx = _spaces.pop(space, None)
    _space_used.pop(space, None)
    for tid in [t for t, s in _tab_space.items() if s == space]:
        _forget_tab(tid)
    _space_tab.pop(space, None)
    if ctx is not None:
        try:
            ctx.close()
        except Exception:
            pass


def _space_context(space: str):
    """This agent's browser, started on first use with its own profile. Opening one more than MAX_SPACES closes the
    one used longest ago."""
    _ensure_page()  # Playwright and the shared browser first: the live screen always has the shared browser
    ctx = _spaces.get(space)
    if ctx is None:
        while len(_spaces) >= MAX_SPACES and _space_used:
            _close_space(min(_space_used, key=_space_used.get))
        path = space_dir(space)
        mark = path / ".checkme-created"
        fresh = not path.exists() or not any(path.iterdir()) or mark.exists()
        path.mkdir(parents=True, exist_ok=True)
        if fresh:
            try:
                mark.write_text("1")
            except Exception:
                pass
        ctx = _launch(str(path))
        _spaces[space] = ctx
        if fresh:
            _space_fresh.add(space)
        pages = [pg for pg in (getattr(ctx, "pages", None) or []) if _page_alive(pg)]
        _space_tab[space] = _register_tab(pages[0] if pages else ctx.new_page(), activate=False)
    _space_used[space] = time.monotonic()
    return ctx


def _new_page(space: str):
    """A new page in this space's browser (the shared one for ""). An agent browser that has died is restarted once."""
    if not space:
        return _browser_context.new_page()
    try:
        return _space_context(space).new_page()
    except Exception:
        _close_space(space)
        return _space_context(space).new_page()


def _current_tab(space: str) -> str:
    """The tab a command without one uses: the screen's tab when it belongs to this space, else the space's last tab."""
    if space:
        _space_context(space)
    for tid in (_active_tab, _space_tab.get(space, "")):
        if tid and tid in _tabs and _tab_space.get(tid, "") == space and _page_alive(_tabs[tid]):
            return tid
    mine = [t for t in _tabs if _tab_space.get(t, "") == space and _page_alive(_tabs[t])]
    if mine:
        return mine[-1]
    return _register_tab(_new_page(space), activate=False)


def _ensure_page():
    global _browser_page, _browser_context, _pw
    # A crashed browser or a closed tab doesn't always send a close event, and without this check every later command
    # would fail with "page has been closed" until the computer restarts.
    _drop_dead_tabs()
    if _browser_page is not None and not _page_alive(_browser_page):
        _browser_page = None
    if _browser_page is not None and not _active_tab:
        _register_tab(_browser_page, activate=True)
    if _browser_page is not None:
        if _needs_desktop(_browser_page):
            _paint_desktop(_browser_page)
        drain_browser_events()
        return _browser_page
    if _pw is not None and _browser_context is not None:
        try:
            pages = [p for p in (getattr(_browser_context, "pages", None) or []) if _page_alive(p)]
            _browser_page = pages[0] if pages else _browser_context.new_page()
        except Exception:
            _drop_browser()
            return _ensure_page()
        _register_tab(_browser_page, activate=True)
        if _needs_desktop(_browser_page):
            _paint_desktop(_browser_page)
        drain_browser_events()
        return _browser_page
    from playwright.sync_api import sync_playwright

    fresh = not Path(PROFILE).exists() or not any(Path(PROFILE).iterdir())
    Path(PROFILE).mkdir(parents=True, exist_ok=True)
    if fresh:
        try:
            Path(FRESH_MARK).write_text("1")
        except Exception:
            pass
    prepare_thread_for_sync_playwright()
    _pw = sync_playwright().start()
    global _launch_version
    _launch_version = "" if browser_headed() else _browser_version(_pw, CONFIG)
    _browser_context = _launch(PROFILE)
    _browser_page = _browser_context.pages[0] if _browser_context.pages else _browser_context.new_page()
    _register_tab(_browser_page, activate=True)
    if _needs_desktop(_browser_page):
        _paint_desktop(_browser_page)
    drain_browser_events()
    return _browser_page


# Bot checks --------------------------------------------------------------------------------------------------
def _page_state(page) -> tuple[str, str, str, str]:
    try:
        url = page.url or ""
        title = page.title() or ""
        text = page.inner_text("body")[:6000]
    except Exception:
        return "", "", "", ""
    try:
        html = page.evaluate("() => document.documentElement ? document.documentElement.outerHTML.slice(0, 60000) : ''") or ""
    except Exception:
        html = ""
    return url, title, text, html


def _human_pause(page, ms: int) -> None:
    """Idle like a person reading: a couple of small mouse moves and a short wait."""
    try:
        for _ in range(2):
            page.mouse.move(random.randint(200, VIEW_W - 200), random.randint(150, VIEW_H - 150), steps=random.randint(4, 9))
            page.wait_for_timeout(random.randint(120, 260))
        page.wait_for_timeout(max(0, ms))
    except Exception:
        pass


def wait_out_challenge(page, max_s: float | None = None) -> dict | None:
    """Give a passive JS bot check (Cloudflare 'Just a moment', Akamai, AWS WAF...) time to clear, as a person's
    browser would. Returns the block that remains, or None once the real page shows. CAPTCHAs are never
    clicked or solved here: they are returned at once so the user can solve them on the live screen."""
    budget = float(CONFIG.get("challenge_wait_s", 15) if max_s is None else max_s)
    url, title, text, html = _page_state(page)
    block = detect_block(None, url, title, text, html)
    waited = 0.0
    while block and block.get("kind") == "challenge" and waited < budget:
        _human_pause(page, 1000)
        waited += 1.5
        try:
            page.wait_for_load_state("domcontentloaded", timeout=3000)
        except Exception:
            pass
        url, title, text, html = _page_state(page)
        block = detect_block(None, url, title, text, html)
    return block


def _export_state(cmd: dict | None = None) -> dict:
    """Cookies of this browser profile (or of one agent's browser), so a new computer can start as a returning visitor."""
    _ensure_page()
    space = space_of(cmd or {})
    ctx = _space_context(space) if space else _browser_context
    try:
        cookies = ctx.cookies()
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}
    fresh = (space_dir(space) / ".checkme-created").exists() if space else Path(FRESH_MARK).exists()
    return {"ok": True, "cookies": cookies, "count": len(cookies), "fresh_profile": fresh, "space": space}


def _import_state(cmd: dict) -> dict:
    _ensure_page()
    space = space_of(cmd)
    ctx = _space_context(space) if space else _browser_context
    cookies = [c for c in (cmd.get("cookies") or []) if isinstance(c, dict) and c.get("name") and c.get("domain")]
    added = 0
    for i in range(0, len(cookies), 50):
        try:
            ctx.add_cookies(cookies[i : i + 50])
            added += len(cookies[i : i + 50])
        except Exception:
            for c in cookies[i : i + 50]:
                try:
                    ctx.add_cookies([c])
                    added += 1
                except Exception:
                    continue
    _space_fresh.discard(space)
    try:
        (space_dir(space) / ".checkme-created").unlink() if space else Path(FRESH_MARK).unlink()
    except Exception:
        pass
    return {"ok": True, "imported": added, "space": space}


def _remote_fetch(cmd: dict) -> dict:
    """Read one page in a hosted browser (Browserbase/Steel) over CDP. The API creates the session and passes a
    short-lived connect URL; the hosted browser has its own network and fingerprint. Read-only: text + HTML."""
    cdp = str(cmd.get("cdp_url") or "")
    url = str(cmd.get("url") or "")
    if not cdp or not url:
        raise RuntimeError("remote_fetch needs cdp_url and url")
    _ensure_page()
    browser = _pw.chromium.connect_over_cdp(cdp, timeout=30000)
    try:
        ctx = browser.contexts[0] if browser.contexts else browser.new_context()
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        _wait_content(page, int(cmd.get("settle_ms") or 6000))
        block = wait_out_challenge(page, 12)
        purl, title, text, html = _page_state(page)
        try:
            text = page.inner_text("body")[:12000]
            html = page.content()[:400000]
        except Exception:
            pass
        return {"ok": not block, "url": purl or url, "title": title, "text": text, "html": html, "block": block}
    finally:
        try:
            browser.close()
        except Exception:
            pass


_page_watch: dict = {}
_accept_next: dict = {"on": False, "text": None}


def _strip_url(url: str) -> str:
    return re.split(r"[?#]", str(url or ""), maxsplit=1)[0][:200]


def _watch_page(page) -> None:
    """Note pop-ups, errors and failed requests for the agent. A pop-up left unanswered would freeze the page; declining
    is the safe answer unless the agent was told to accept it."""
    watch = {"dialogs": [], "errors": [], "failed": [], "inflight": {}}
    _page_watch[id(page)] = watch

    def keep(key: str, item, cap: int) -> None:
        watch[key].append(item)
        del watch[key][:-cap]

    def on_dialog(dialog) -> None:
        yes = _accept_next["on"] and dialog.type != "beforeunload"
        answer = _accept_next["text"]
        _accept_next.update(on=False, text=None)
        # An alert only informs: closing it isn't declining anything.
        answer_word = "closed" if dialog.type == "alert" else ("accepted" if yes else "declined")
        keep("dialogs", {"type": dialog.type, "message": str(dialog.message or "")[:300], "answer": answer_word}, 10)
        try:
            if yes:
                dialog.accept(answer or dialog.default_value or "")
            else:
                dialog.dismiss()
        except Exception:
            pass

    def on_console(message) -> None:
        if message.type == "error":
            keep("errors", str(message.text or "")[:300], 30)

    def on_request(request) -> None:
        if request.resource_type in {"xhr", "fetch"}:
            watch["inflight"][id(request)] = time.monotonic()
            if len(watch["inflight"]) > 200:  # a page that never finishes its requests: keep only the recent ones
                for key in list(watch["inflight"])[:100]:
                    watch["inflight"].pop(key, None)

    def on_done(request) -> None:
        watch["inflight"].pop(id(request), None)

    def on_response(response) -> None:
        if response.status >= 400:
            keep("failed", {"url": _strip_url(response.url), "status": response.status}, 30)

    def on_failed(request) -> None:
        on_done(request)
        keep("failed", {"url": _strip_url(request.url), "error": str(request.failure or "")[:100]}, 30)

    def on_error(error) -> None:
        keep("errors", str(error)[:300], 30)

    try:
        page.on("dialog", on_dialog)
        page.on("console", on_console)
        page.on("pageerror", on_error)
        page.on("request", on_request)
        page.on("requestfinished", on_done)
        page.on("response", on_response)
        page.on("requestfailed", on_failed)
    except Exception:
        pass


def _take_dialogs(data, page) -> None:
    watch = _page_watch.get(id(page))
    if isinstance(data, dict) and watch and watch["dialogs"]:
        data["dialogs"] = list(watch["dialogs"])
        watch["dialogs"].clear()


def _register_tab(page, activate: bool) -> str:
    global _tab_seq, _active_tab
    for tid, pg in _tabs.items():
        if pg is page:
            if activate or not _active_tab:
                _active_tab = tid
            return tid
    _tab_seq += 1
    tid = f"t{_tab_seq}"
    _tabs[tid] = page
    try:
        space = _context_space(page.context)
    except Exception:
        space = ""
    if space:
        _tab_space[tid] = space
    _watch_page(page)

    def _closed(*_):
        _forget_tab(tid)

    try:
        page.on("close", _closed)
        page.on("crash", lambda *_: _crashed.add(id(page)))
    except Exception:
        pass
    if activate or (not _active_tab and not space):
        _active_tab = tid
    return tid


def _activate(tid: str):
    global _active_tab, _browser_page
    page = _tabs[tid]
    _active_tab = tid
    _browser_page = page
    try:
        page.bring_to_front()
    except Exception:
        pass
    return page


def _tab_list(space: str = "") -> list:
    """The tabs of one browser: the shared one, or one agent's."""
    rows = []
    for tid, pg in list(_tabs.items()):
        if _tab_space.get(tid, "") != space:
            continue
        try:
            title = pg.title()
        except Exception:
            title = ""
        rows.append({"tab": tid, "url": getattr(pg, "url", ""), "title": title[:120], "active": tid == _active_tab})
    return rows


def _page_for(cmd: dict):
    """The tab a command targets: cmd["tab"] when given (without switching the screen), else the active tab."""
    global _elements, _elements_url
    _ensure_page()
    space = space_of(cmd)
    tid = str(cmd.get("tab") or "").strip() or _current_tab(space)
    if tid not in _tabs or _tab_space.get(tid, "") != space:
        # Another browser's tab is reported as missing, the same as a closed one: the API then picks one of its own.
        mine = ", ".join(row["tab"] for row in _tab_list(space)) or "none"
        raise RuntimeError(f"no tab {tid}; open tabs: {mine} (use browser_tabs)")
    page = _tabs[tid]
    _space_tab[space] = tid
    if space:
        _space_used[space] = time.monotonic()
    _elements, _elements_url = _tab_refs.get(id(page), ([], ""))
    return tid, page


def _with_tab(data: dict, tid: str) -> dict:
    data["tab"] = tid
    space = _tab_space.get(tid, "")
    data["tabs"] = sum(1 for t in _tabs if _tab_space.get(t, "") == space)
    return data


def _tab_command(command: str, cmd: dict) -> dict:
    _ensure_page()
    space = space_of(cmd)
    if space:
        _space_context(space)

    def listing(**extra) -> dict:
        active = _active_tab if _tab_space.get(_active_tab, "") == space else ""
        return {"ok": True, **extra, "active": active, "tabs": _tab_list(space)}

    def own(tid: str) -> bool:
        return tid in _tabs and _tab_space.get(tid, "") == space

    if command == "tabs":
        return listing()
    if command == "new_tab":
        if len(_tabs) >= MAX_TABS:
            raise RuntimeError(f"at most {MAX_TABS} tabs; close one with browser_close_tab first")
        page = _new_page(space)
        tid = _register_tab(page, activate=False)
        _space_tab[space] = tid
        if not cmd.get("background"):
            _activate(tid)
        url = str(cmd.get("url") or "").strip()
        if url:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            if smart_waits():
                _wait_content(page, int(cmd.get("wait_ms") or 3000))
            else:
                page.wait_for_timeout(int(cmd.get("wait_ms") or 1200))
            return _with_tab(_snapshot(page), tid)
        return listing(tab=tid)
    if command == "switch_tab":
        tid = str(cmd.get("tab") or "").strip()
        if not own(tid):
            raise RuntimeError(f"no tab {tid}; open tabs: {', '.join(r['tab'] for r in _tab_list(space)) or 'none'}")
        page = _activate(tid)
        _space_tab[space] = tid
        return _with_tab(_snapshot(page), tid)
    if command == "close_tab":
        tid = str(cmd.get("tab") or "").strip() or _current_tab(space)
        if not own(tid):
            raise RuntimeError(f"no tab {tid}; open tabs: {', '.join(r['tab'] for r in _tab_list(space)) or 'none'}")
        if sum(1 for t in _tabs if _tab_space.get(t, "") == space) == 1:
            # Keep one tab so the screen and the browser stay alive.
            _tabs[tid].goto("about:blank")
            return listing(closed=tid, note="last tab cleared instead of closed")
        page = _tabs[tid]
        page.close()
        _forget_tab(tid)
        if _active_tab not in _tabs:
            _activate(next(reversed(_tabs)))
        return listing(closed=tid)
    raise RuntimeError(f"unknown tab command {command}")


MAX_TABS = 12
TAB_COMMANDS = {"tabs", "new_tab", "switch_tab", "close_tab"}


def handle(cmd: dict) -> dict:
    out = _handle(cmd)
    space = str((cmd or {}).get("space") or "")
    if space and space in _space_fresh and isinstance(out, dict):
        # This agent's browser started on an empty profile: the API restores its saved cookies (once).
        _space_fresh.discard(space)
        out["space_fresh"] = True
    return out


def _handle(cmd: dict) -> dict:
    try:
        command = str(cmd.get("command") or "").strip()
        if command == "serp":
            return _serp(cmd)
        if command == "export_state":
            return _export_state(cmd)
        if command == "import_state":
            return _import_state(cmd)
        if command == "remote_fetch":
            return _remote_fetch(cmd)
        if command in TAB_COMMANDS:
            return _tab_command(command, cmd)
        if command == "fetch_download":
            url = str(cmd.get("url") or "").strip()
            if not url.lower().startswith(("http://", "https://")):
                raise RuntimeError("fetch_download needs an http(s) url")
            row = _fetch_file(url, str(cmd.get("filename") or ""), space_of(cmd))
            return {"ok": True, "download": row, "downloads": [row]}
        if command == "rec_start":
            return _rec_start()
        if command in {"rec_drain", "rec_stop"}:
            return _rec_drain(stop=command == "rec_stop")
        if command in {"navigate", "goto", "snapshot", "act", "replay", "observe", "screenshot", "load_html", "collect"}:
            tid, page = _page_for(cmd)
            data = _handle_page(command, cmd, page)
            _take_dialogs(data, page)
            return _with_tab(data, tid) if isinstance(data, dict) else data
        if command == "page_log":
            _tid, page = _page_for(cmd)
            watch = _page_watch.get(id(page)) or {}
            return {"ok": True, "errors": list(watch.get("errors") or []), "failed": list(watch.get("failed") or [])}
        return _handle_page(command, cmd, _ensure_page())
    finally:
        drain_browser_events()


def _settle_collect(page) -> None:
    try:
        if smart_waits():
            wait_ready(page, "scroll")
        else:
            page.wait_for_timeout(450)
    except Exception:
        try:
            page.wait_for_timeout(450)
        except Exception:
            pass


def _collect_listing(page, cmd: dict) -> dict:
    try:
        offset = int(cmd.get("offset") or 0)
    except (TypeError, ValueError):
        offset = 0
    return _collect_page(
        page,
        min_price=cmd.get("min_price"),
        max_price=cmd.get("max_price"),
        words=str(cmd.get("words") or ""),
        with_reviews=bool(cmd.get("with_reviews")),
        offset=offset,
        settle=_settle_collect,
    )


def _handle_page(command: str, cmd: dict, page) -> dict:
    wait = int(cmd.get("wait_ms") or 1200)
    if command in {"navigate", "goto"}:
        status = None
        try:
            resp = page.goto(cmd["url"], wait_until="domcontentloaded", timeout=int(cmd.get("timeout_ms") or 60000))
            status = resp.status if resp is not None else None
            if smart_waits():
                wait_ready(page, "click")
            else:
                page.wait_for_timeout(min(wait, 1500))
            challenge = wait_out_challenge(page)
            consent = _dismiss_consent(page)
            _wait_content(page, int(cmd.get("settle_ms") if cmd.get("settle_ms") is not None else 8000))
        except Exception as vis_exc:
            if "download is starting" in str(vis_exc).lower():
                # The URL is a file: the context's download handler saves it (drained below).
                drain_browser_events()
                data = _dump(page)
                data["downloads"] = list(_downloads[-8:])
                data["ok"] = bool(_downloads)
                if not _downloads:
                    data["error"] = "the URL started a download that did not finish"
                return annotate_page(data)
            data = _dump(page)
            data["ok"] = False
            data["error"] = str(vis_exc)[:500]
            data["fallback"] = "computer_act"
            return annotate_page(data)
        data = _snapshot(page)
        for _ in range(2):
            if data.get("bot_wall") or not page_is_thin(str(data.get("text") or "")):
                break
            if smart_waits() and _has_fields(data):
                break  # a short form page (sign-in, OTP): scrolling will not load more
            try:
                page.mouse.wheel(0, 900)
                if smart_waits():
                    _wait_content(page, 3000)
                else:
                    page.wait_for_timeout(3000)
            except Exception:
                break
            data = _snapshot(page)
        if consent:
            data["consent_dismissed"] = consent
        if challenge and not data.get("bot_wall"):
            data["challenge_cleared"] = True
        if status:
            data["status"] = status
            if status in {401, 403, 429, 451, 503} and not data.get("bot_wall"):
                wall = bot_wall(str(data.get("url") or ""), str(data.get("title") or ""), str(data.get("text") or ""), status=status)
                if wall:
                    data.update(wall)
                    data["ok"] = False
                    data["hint"] = f"{wall['reason']} Use the read-only copy if one is attached, else other sites."
        return data
    if command == "snapshot":
        return _snapshot(page, str(cmd.get("find") or "")[:120])
    if command == "collect":
        return _collect_listing(page, cmd)
    if command == "act":
        return _act_page(page, cmd.get("actions") or [])
    if command == "replay":
        return _act_page(page, cmd.get("steps") or cmd.get("actions") or [], verify=True)
    if command in {"observe", "screenshot"}:
        return _dump(page)
    if command == "load_html":
        html = str(cmd.get("html") or "")
        target = str(cmd.get("url") or "about:blank")
        page.set_content(html, wait_until="domcontentloaded", timeout=20000)
        if smart_waits():
            wait_ready(page)
        else:
            page.wait_for_timeout(400)
        data = _snapshot(page)
        data["url"] = target
        data["ok"] = True
        Path(LAST).write_text(
            json.dumps({"url": target, "title": data.get("title") or page.title(), "viewport": {"width": VIEW_W, "height": VIEW_H}})
        )
        return data
    if command in {"desktop_act", "control"}:
        return _desktop(page, cmd.get("actions") or [])
    if command == "wake":
        if _needs_desktop(page):
            _paint_desktop(page)
        return _dump(page)
    if command == "status":
        last = {}
        if Path(LAST).exists():
            try:
                last = json.loads(Path(LAST).read_text() or "{}")
            except Exception:
                last = {}
        return {
            "ok": True,
            "url": page.url,
            "title": page.title(),
            "viewport": {"width": VIEW_W, "height": VIEW_H},
            **last,
        }
    raise RuntimeError(f"unknown command {command}")


def _screen_shot():
    try:
        page = _ensure_page()
        if _needs_desktop(page):
            _paint_desktop(page)
        page.screenshot(path=SHOT, full_page=False)
    finally:
        drain_browser_events()


def _read_key() -> str:
    try:
        return KEY_PATH.read_text().partition(":")[2].strip()
    except OSError:
        return ""


_KEY = _read_key()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _send(self, code: int, payload: dict):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send_bytes(self, code: int, body: bytes, content_type: str):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _trusted(self) -> bool:
        if not _KEY:
            return True
        return hmac.compare_digest((self.headers.get("X-Lumio-Key") or "").encode(), _KEY.encode())

    def do_GET(self):
        if self.path.startswith("/health"):
            last = {}
            if self._trusted() and Path(LAST).exists():
                try:
                    last = json.loads(Path(LAST).read_text() or "{}")
                except Exception:
                    last = {}
            self._send(200, {"ok": True, "version": VERSION, "config": str(CONFIG.get("hash") or ""), **last})
            return
        if not self._trusted():
            self._send(403, {"ok": False, "error": "not allowed"})
            return
        if self.path.startswith("/screen"):
            try:
                on_browser_thread(_screen_shot)
            except Exception:
                pass
            if Path(SHOT).exists():
                self._send_bytes(200, Path(SHOT).read_bytes(), "image/png")
                return
            self._send(404, {"ok": False, "error": "no screen yet"})
            return
        self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        if not self._trusted():
            self._send(403, {"ok": False, "error": "not allowed"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b"{}"
        try:
            cmd = json.loads(body.decode("utf-8"))
        except Exception:
            self._send(400, {"ok": False, "error": "invalid json", "fallback": "computer_act"})
            return
        try:
            result = on_browser_thread(handle, cmd)
            self._send(200, result)
        except Exception as exc:
            self._send(
                200,
                {
                    "ok": False,
                    **({"wrong_site": exc.here} if isinstance(exc, WrongSite) else {}),
                    "error": str(exc)[:500],
                    "fallback": "computer_act",
                    "screenshot_path": SHOT if Path(SHOT).exists() else "",
                    "screenshot_name": "page.png",
                },
            )


def main():
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
