"""Lumio's meeting bot (docs/MEETINGS.md "Bot"). This file is uploaded into the bot's own sandbox and run there; the API
never imports Playwright. It joins a Google Meet, Zoom, Microsoft Teams or Webex call as a guest from a real
(headed) Chromium, keeps its microphone and camera off, turns on the call's own captions, and posts each finished
caption line to Lumio, which adds it to the meeting's transcript.

Environment: JOIN_URL, PLATFORM (meet | zoom | teams | webex), BOT_NAME, INGEST_URL, TOKEN, MAX_SECONDS, ADMIT_WAIT_S,
and GOOGLE_STATE: a saved sign-in of the bot's own Google account (Playwright storage state), because meetings made by
personal Google accounts admit only signed-in users.

Two more modes set up that sign-in: ``meetbot.py signin`` opens a plain Chromium (not driven by Playwright, so Google
lets you sign in) on a profile for the user to sign in to on the live screen, and ``meetbot.py export OUT`` writes that
profile's Google cookies to OUT.

Selectors change when the platforms ship new UIs, so each platform's steps are data in ``FLOWS`` and every step is
"try these in order". The bot reports what it is doing (joining, waiting to be let in, in the call, ended, failed with
a reason) so the meeting page can say so.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass, field

SETTLE_S = 2.5  # a caption line that hasn't changed for this long is final
POLL_S = 1.0
HEARTBEAT_S = 30.0
ALONE_S = 120.0  # everyone else has left for this long: leave
NOBODY_S = 900.0  # nobody else came at all
OVER_QUIET_S = 300.0  # past the calendar end and nobody has spoken for this long
QUIET_S = 1500.0  # nobody has spoken for this long, though people did before
STUCK_S = 90.0  # told to stop (or out of time) and still here: close the program
ALONE = r"you're the only one here|no one else is (here|in the meeting)|waiting for others to join|when others join|only you are in"
ENDED_CHECKS = 15  # about 15 s of no call controls at all before deciding the call is over


# --- caption tracking (pure; tested in tests/test_meeting_bot.py) ---------------------------------------------------


def _norm(text: str) -> str:
    return " ".join(str(text or "").split())


@dataclass
class _Line:
    text: str
    changed: float
    started: float


@dataclass
class CaptionTracker:
    """Turns the captions on screen (which grow word by word, get corrected, and scroll away) into finished lines.

    ``seen`` gets the blocks visible now, each {"speaker", "text"}. A speaker's line is final when it stops changing for
    ``settle`` seconds, when the same speaker starts a different line, or when it leaves the screen."""

    settle: float = SETTLE_S
    lines: dict = field(default_factory=dict)  # speaker -> _Line
    t0: float = field(default_factory=time.monotonic)

    def seen(self, blocks: list[dict], now: float | None = None) -> list[dict]:
        now = time.monotonic() if now is None else now
        out: list[dict] = []
        visible: dict[str, str] = {}
        for b in blocks or []:
            speaker = _norm(b.get("speaker")) or "Someone"
            text = _norm(b.get("text"))
            if text:
                visible[speaker] = text  # the newest block of a speaker wins
        for speaker, text in visible.items():
            cur = self.lines.get(speaker)
            if cur is None:
                self.lines[speaker] = _Line(text, now, now)
            elif text != cur.text:
                merged = merge(cur.text, text)
                if merged is not None:
                    if merged != cur.text:
                        cur.text, cur.changed = merged, now
                else:
                    out.append(self._final(speaker, cur))
                    self.lines[speaker] = _Line(text, now, now)
        for speaker in list(self.lines):
            cur = self.lines[speaker]
            if speaker not in visible or now - cur.changed >= self.settle:
                out.append(self._final(speaker, cur))
                del self.lines[speaker]
        return [o for o in out if o["text"]]

    def flush(self) -> list[dict]:
        out = [self._final(s, line) for s, line in self.lines.items()]
        self.lines.clear()
        return [o for o in out if o["text"]]

    def _final(self, speaker: str, line: _Line) -> dict:
        return {"speaker": speaker, "text": line.text, "at": round(max(0.0, line.started - self.t0), 1)}


@dataclass
class CallOver:
    """Decides that a call is over although its window is still open: everyone left, or its time is up and it is quiet."""

    joined: float
    end_at: float = 0.0  # when the calendar says it ends (epoch seconds), 0 if unknown
    company: bool = False  # someone else has been in the call
    heard: float = 0.0
    alone_since: float = 0.0

    def why(self, now: float, wall: float, spoke: bool, alone: bool) -> str:
        if spoke:
            self.heard, self.company = now, True
        if not alone:
            self.alone_since = 0.0
            self.company = True
        else:
            self.alone_since = self.alone_since or now
            if now - self.alone_since >= (ALONE_S if self.company else NOBODY_S):
                return "everyone else had left" if self.company else "nobody else joined"
        quiet = now - (self.heard or self.joined)
        if self.end_at and wall >= self.end_at and quiet >= OVER_QUIET_S:
            return "the meeting's time was over and nobody was speaking"
        if self.heard and quiet >= QUIET_S:
            return "nobody had spoken for a while"
        return ""


def merge(old: str, new: str) -> str | None:
    """The line so far when ``new`` continues ``old``; None when ``new`` is a different line.

    Captions grow word by word and rewrite their last words (``new`` starts like ``old``), and long lines scroll, so
    the start moves off screen (``new`` starts with the end of ``old``)."""
    a, b = old.lower(), new.lower()
    keep = max(min(len(a), 12), int(len(a) * 0.6))
    if b.startswith(a[:keep]):
        return new
    if b in a:
        return old
    ow, nw = old.split(), new.split()
    for k in range(min(len(ow), len(nw)), 2, -1):
        if [w.lower() for w in ow[-k:]] == [w.lower() for w in nw[:k]]:
            return " ".join(ow + nw[k:])
    return None


# --- platform steps (data) -------------------------------------------------------------------------------------------

# Each step lists alternatives: role/name pairs or CSS selectors. Texts are matched case-insensitively.
FLOWS: dict[str, dict] = {
    "meet": {
        "pre": [("button", r"continue without (microphone|mic) and camera"), ("button", r"^got it$")],
        "name": ['input[aria-label="Your name"]', 'input[placeholder*="name" i]', 'input[type="text"]'],
        "join": [("button", r"^ask to join$"), ("button", r"^join now$"), ("button", r"^join$")],
        "in_call": ['button[aria-label*="Leave call" i]', '[aria-label*="leave call" i]'],
        "captions_on": [("button", r"turn on captions"), "key:c"],  # "c" toggles: only pressed when captions are off
        "captions_off": [("button", r"turn off captions")],
        "captions": ['div[role="region"][aria-label*="aption" i]', '[jsname="dsyhDe"]'],
        "lobby": r"asking to be let in|someone will let you in|you'll join the call when someone lets you in|waiting for the host",
        "refused": r"you can't join this video call|check your meeting code|your request to join was denied|"
                   r"no one responded to your request|meeting has ended|invalid video call name",
        "ended": r"you've been removed|you left the meeting|the call has ended|you have been removed|return to home screen",
    },
    "teams": {
        "pre": [("button", r"continue on this browser"), ("link", r"continue on this browser"), ("button", r"join on the web instead"),
                ("button", r"continue without audio or video")],
        "name": ['input[placeholder*="name" i]', 'input[data-tid="prejoin-display-name-input"]', 'input[type="text"]'],
        "join": [("button", r"^join now$"), ("button", r"^join$")],
        "in_call": ['#hangup-button', 'button[aria-label*="Leave" i]', '[data-tid="hangup-main-btn"]'],
        "captions_on": [("button", r"turn on live captions")],
        "captions_menu": [[("button", r"^more$")], [("menuitem", r"language and speech")],
                          [("menuitem", r"turn on live captions"), ("menuitem", r"show live captions")]],
        "captions_off": [("menuitem", r"turn off live captions"), ("button", r"turn off live captions")],
        "captions": ['[data-tid="closed-caption-renderer-wrapper"]', '[data-tid="closed-captions-renderer"]',
                     '[aria-label*="aption" i][role="log"]'],
        "lobby": r"someone in the meeting should let you in soon|waiting to be admitted|we've let people in the meeting know",
        "refused": r"sorry, but you were denied access|you can't join|this meeting has ended|meeting not found|"
                   r"we couldn't find the meeting",
        "ended": r"you've been removed|the meeting has ended|you left the meeting|thanks for joining",
    },
    "zoom": {
        "pre": [("button", r"^accept cookies$"), ("button", r"^i agree$"), ("button", r"continue without audio or video")],
        "name": ['#input-for-name', 'input[placeholder*="name" i]'],
        "join": [("button", r"^join$")],
        "in_call": ['button[aria-label*="Leave" i]', '.footer__leave-btn'],
        "captions_on": [("button", r"show captions"), ("button", r"^captions$"), ("button", r"^cc$")],
        "captions": ['#live-transcription-subtitle', '.live-transcription-subtitle__box', '[class*="subtitle" i]'],
        "lobby": r"please wait, the meeting host will let you in soon|waiting for the host to start",
        "refused": r"this meeting id is not valid|meeting has been ended|invalid meeting id|meeting passcode wrong|"
                   r"you have been denied",
        "ended": r"this meeting has been ended by host|you have been removed|the meeting has ended",
    },
    "webex": {
        "pre": [("button", r"join from (this|your) browser"), ("link", r"join from (this|your) browser"), ("button", r"^accept$")],
        "name": ['input[placeholder*="name" i]', 'input[aria-label*="name" i]'],
        "email": ['input[placeholder*="email" i]', 'input[type="email"]'],
        "join": [("button", r"^next$"), ("button", r"^join as a guest$"), ("button", r"^join meeting$"), ("button", r"^join$")],
        "in_call": ['button[aria-label*="Leave" i]', 'button[data-test="leave-meeting"]'],
        "captions_on": [("button", r"show captions"), ("button", r"closed captions"), ("button", r"^captions$")],
        "captions": ['[class*="caption" i]', '[aria-label*="aption" i]'],
        "lobby": r"the host will let you in soon|you're in the lobby|waiting for the host",
        "refused": r"meeting doesn't exist|meeting has ended|you can't join|invalid meeting",
        "ended": r"the meeting has ended|you've been removed|you have been removed",
    },
}

# Reads the caption blocks visible now. Generic: each caption row's speaker is its first short line when it has more
# than one line, otherwise unknown.
READ_JS = r"""
(sels) => {
  for (const sel of sels) {
    const box = document.querySelector(sel);
    if (!box) continue;
    const rows = Array.from(box.children).filter(e => (e.innerText || '').trim());
    const items = (rows.length ? rows : [box]).map(e => {
      const parts = (e.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
      if (parts.length > 1 && parts[0].length <= 60) return {speaker: parts[0], text: parts.slice(1).join(' ')};
      return {speaker: '', text: parts.join(' ')};
    });
    return items.slice(-6);
  }
  return [];
}
"""


def zoom_web_url(url: str) -> str:
    """Zoom's app link (zoom.us/j/123?pwd=…) as its in-browser client, so no app download page appears."""
    m = re.search(r"/(?:j|w|s|wc/join)/(\d{9,12})", url)
    if not m:
        return url
    pwd = re.search(r"[?&]pwd=([^&#]+)", url)
    return f"https://app.zoom.us/wc/join/{m.group(1)}" + (f"?pwd={pwd.group(1)}" if pwd else "")


# --- runtime (needs Playwright and a display) -------------------------------------------------------------------------


class Bot:
    def __init__(self, env: dict):
        self.url = env["JOIN_URL"]
        self.platform = env.get("PLATFORM", "meet")
        self.name = env.get("BOT_NAME", "Lumio notetaker")
        self.ingest = env["INGEST_URL"]
        self.token = env["TOKEN"]
        self.max_s = float(env.get("MAX_SECONDS", "7200"))
        self.admit_s = float(env.get("ADMIT_WAIT_S", "600"))
        self.end_at = float(env.get("END_AT") or 0)
        self.flow = FLOWS[self.platform]
        state = env.get("GOOGLE_STATE", "")
        self.google_state = state if state and os.path.exists(state) and self.platform == "meet" else ""
        self.tracker = CaptionTracker()
        self.stop = False
        self.state = ""

    def post(self, status: str = "", note: str = "", lines: list | None = None, google_state: dict | None = None) -> None:
        msg: dict = {"status": status, "note": note[:300], "lines": lines or []}
        if google_state:
            msg["google_state"] = google_state  # refreshed sign-in cookies, back to Lumio (stored encrypted, never logged)
        body = json.dumps(msg).encode()
        req = urllib.request.Request(self.ingest, data=body, method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.token}"})
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    reply = json.loads(resp.read() or b"{}")
                self.stop = self.stop or bool(reply.get("stop"))
                return
            except Exception as exc:  # noqa: BLE001
                if getattr(exc, "code", 0) in (401, 403, 404):
                    self.stop = True  # the meeting was deleted or the token expired
                    return
                time.sleep(2 * (attempt + 1))

    def _pulse(self, started: float) -> None:
        """Tells Lumio the bot is alive, whatever the page is doing, and closes the program when the page has hung
        after it was told to stop. Runs on its own thread."""
        late = 0.0
        while True:
            time.sleep(HEARTBEAT_S)
            self.post()
            if self.stop or time.monotonic() - started > self.max_s + self.admit_s + 120:
                late = late or time.monotonic()
                if time.monotonic() - late >= STUCK_S:
                    self.post("ended", "left the call")
                    os._exit(1)

    def report(self, status: str, note: str = "") -> None:
        if status != self.state or note:
            self.state = status
            print(f"[meetbot] {status} {note}", flush=True)
            self.post(status, note)

    # Page helpers --------------------------------------------------------------------------------------------------

    def _click_any(self, page, options, timeout=1500) -> bool:
        for opt in options:
            try:
                if isinstance(opt, str) and opt.startswith("key:"):
                    page.keyboard.press(opt[4:])
                    return True
                if isinstance(opt, (tuple, list)):
                    loc = page.get_by_role(opt[0], name=re.compile(opt[1], re.I)).first
                else:
                    loc = page.locator(opt).first
                if loc.is_visible(timeout=timeout):
                    loc.click(timeout=timeout)
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def _fill_any(self, page, selectors, value) -> bool:
        for sel in selectors:
            try:
                loc = page.locator(sel).first
                if loc.is_visible(timeout=1500):
                    loc.fill(value, timeout=3000)
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def _visible(self, page, selectors) -> bool:
        for sel in selectors:
            try:
                if page.locator(sel).first.is_visible(timeout=300):
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def _present(self, page, selectors) -> bool:
        """In the page at all, shown or not (Meet hides its toolbar while the mouse is still)."""
        for sel in selectors:
            try:
                if page.locator(sel).count() > 0:
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def _turn_on_captions(self, page) -> bool:
        """Turn captions on, never off: keys that toggle are pressed only when captions are known to be off."""
        try:
            page.mouse.move(640, 760)  # bring back a hidden toolbar
        except Exception:  # noqa: BLE001
            pass
        off = self.flow.get("captions_off") or []
        if off and self._present(page, [f"role={r}[name=/{n}/i]" for r, n in off]):
            return True
        if self._click_any(page, [o for o in self.flow["captions_on"] if not str(o).startswith("key:")], 1500):
            return True
        menu = self.flow.get("captions_menu") or []
        if menu and all(self._click_any(page, step, 2000) for step in menu):
            return True
        keys = [o for o in self.flow["captions_on"] if str(o).startswith("key:")]
        if keys and off and not self._present(page, [f"role={r}[name=/{n}/i]" for r, n in off]):
            return self._click_any(page, keys[:1])
        return False

    def _says(self, page, pattern: str) -> str:
        try:
            text = page.inner_text("body", timeout=2000)
        except Exception:  # noqa: BLE001
            return ""
        m = re.search(pattern, text, re.I)
        return m.group(0) if m else ""

    # Flow -------------------------------------------------------------------------------------------------------------

    def run(self) -> None:
        from playwright.sync_api import sync_playwright

        started = time.monotonic()
        self.report("joining")
        threading.Thread(target=self._pulse, args=(started,), daemon=True).start()
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=False, args=[
                "--no-first-run", "--no-default-browser-check", "--disable-notifications", "--start-maximized",
                "--autoplay-policy=no-user-gesture-required", "--deny-permission-prompts",
            ])  # fmt: skip
            ctx = browser.new_context(viewport={"width": 1280, "height": 860}, permissions=[], locale="en-US",
                                      storage_state=self.google_state or None)  # signed in to the bot's Google account
            page = ctx.new_page()
            if self.google_state and not self._google_ok(page):
                self.report("needs_signin", "Google signed the bot out: sign it in again on the Meetings page")
                browser.close()
                return
            url = zoom_web_url(self.url) if self.platform == "zoom" else self.url
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            try:
                self._join(page, started)
                if self.state == "in_call":
                    self._listen(page, started)
            except Exception as exc:  # noqa: BLE001
                self.report("failed", f"{type(exc).__name__}: {str(exc)[:200]}")
            finally:
                lines = self.tracker.flush()
                if lines:
                    self.post("", "", lines)
                if self.google_state and self.state != "needs_signin":
                    self._send_fresh_cookies(ctx)
                if self.state not in ("failed", "ended"):
                    self.report("ended", "left the call")
                try:
                    browser.close()
                except Exception:  # noqa: BLE001
                    pass

    def _google_ok(self, page) -> bool:
        """Before joining: is the saved sign-in still good? Google lists the signed-in accounts at ListAccounts."""
        try:
            page.goto(LIST_ACCOUNTS, wait_until="domcontentloaded", timeout=30000)
            return bool(account_of(page.inner_text("body", timeout=5000)))
        except Exception:  # noqa: BLE001 - can't tell: try to join anyway, the join flow reports a sign-in page
            return True

    def _send_fresh_cookies(self, ctx) -> None:
        """Google rotates sign-in cookies as they are used; sending the fresh ones back keeps the saved sign-in alive."""
        try:
            state = google_cookies(ctx.storage_state())
        except Exception:  # noqa: BLE001
            return
        if signed_in(state):
            self.post("", "", None, state)

    def _join(self, page, started: float) -> None:
        deadline = time.monotonic() + 90
        named = bool(self.google_state)  # signed in: Meet shows the account's own name, with no name box
        joined = False
        while time.monotonic() < deadline and not self.stop:
            refused = self._says(page, self.flow["refused"])
            if refused:
                self.report("failed", self._refusal(refused))
                return
            self._click_any(page, self.flow["pre"], 800)
            if not named and self._fill_any(page, self.flow["name"], self.name):
                named = True
                if self.flow.get("email"):
                    self._fill_any(page, self.flow["email"], "notetaker@lumio.invalid")
            if named and self._click_any(page, self.flow["join"], 1500):
                joined = True
                break
            time.sleep(1.5)
        if not joined:
            if "accounts.google.com" in (page.url or ""):
                self.report("needs_signin", "Google wants the bot to sign in again: do it on the Meetings page")
            elif self.platform == "meet" and not self.google_state:
                self.report("failed", "Meet wants a signed-in guest: sign in the bot's Google account on the Meetings page")
            else:
                self.report("failed", "couldn't find the join button (the page may need a sign-in or has changed)" + self._shown(page))
            return
        self.report("waiting_admission")
        admit_by = time.monotonic() + self.admit_s
        while time.monotonic() < admit_by and not self.stop:
            if self._present(page, self.flow["in_call"]):
                self.report("in_call")
                time.sleep(3)
                if not self._turn_on_captions(page):
                    self.post("", "couldn't turn captions on by itself; turn on captions for the meeting")
                return
            refused = self._says(page, self.flow["refused"])
            if refused:
                self.report("failed", self._refusal(refused))
                return
            self._click_any(page, self.flow["pre"], 300)  # the audio/video question can come back
            self._click_any(page, self.flow["join"], 500)  # some lobbies ask again
            time.sleep(2)
        if not self.stop:
            self.report("failed", f"left: nobody let the bot in within {int(self.admit_s // 60)} minutes")

    def _shown(self, page) -> str:
        """The buttons on the page, so a changed join page can be recognised from the note."""
        try:
            names = page.get_by_role("button").all_inner_texts()
        except Exception:  # noqa: BLE001
            return ""
        names = [" ".join(n.split())[:40] for n in names if n.strip()][:5]
        return f". It showed: {', '.join(names)}" if names else ""

    def _refusal(self, text: str) -> str:
        if self.platform == "meet" and not self.google_state and re.search(r"can't join", text, re.I):
            return f"{text}: Meet admits only signed-in guests here. Sign in the bot's Google account on the Meetings page"
        return text

    def _listen(self, page, started: float) -> None:
        captions_seen = False
        over = CallOver(time.monotonic(), self.end_at)
        last_blocks: list = []
        retry_captions = time.monotonic() + 30
        gone = 0  # checks in a row with no call controls in the page at all
        while not self.stop and time.monotonic() - started < self.max_s:
            ended = self._says(page, self.flow["ended"])
            gone = 0 if self._present(page, self.flow["in_call"]) else gone + 1
            if ended or gone >= ENDED_CHECKS:
                self.report("ended", f"left: {ended}" if ended else "left: the call ended")
                return
            try:
                blocks = page.evaluate(READ_JS, self.flow["captions"])
            except Exception:  # noqa: BLE001
                blocks = []
            captions_seen = captions_seen or bool(blocks)
            done = self.tracker.seen(blocks)
            if done:
                self.post("", "", done)
            why = over.why(time.monotonic(), time.time(), bool(blocks) and blocks != last_blocks, bool(self._says(page, ALONE)))
            last_blocks = blocks
            if why:
                self._click_any(page, self.flow["in_call"], 1500)  # leave first: Lumio closes this computer on "ended"
                time.sleep(2)
                self.report("ended", f"left: {why}")
                return
            if not captions_seen and time.monotonic() > retry_captions:
                self._turn_on_captions(page)
                retry_captions = time.monotonic() + 60
            time.sleep(POLL_S)
        if time.monotonic() - started >= self.max_s:
            self.report("ended", "left: reached the time limit")
        self._click_any(page, self.flow["in_call"], 1000)  # leave politely


# --- the bot's Google sign-in ------------------------------------------------------------------------------------------

PROFILE = "/home/user/meetbot/google-profile"
SIGNIN_URL = "https://accounts.google.com/ServiceLogin?continue=https%3A%2F%2Fmeet.google.com%2F"
LIST_ACCOUNTS = "https://accounts.google.com/ListAccounts?gpsia=1&source=ogb&json=standard"
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def account_of(list_accounts: str) -> str:
    """The first signed-in account in Google's ListAccounts reply, or "" when nobody is signed in."""
    m = _EMAIL.search(list_accounts or "")
    return m.group(0) if m else ""


def google_cookies(state: dict) -> dict:
    """Only the Google sign-in cookies of a storage state."""
    keep = [c for c in state.get("cookies") or [] if re.search(r"(^|\.)google\.com$", str(c.get("domain") or "").lstrip("."))]
    return {"cookies": keep, "origins": []}


def signed_in(state: dict) -> bool:
    return any(c.get("name") in ("SID", "__Secure-1PSID", "__Secure-3PSID") for c in state.get("cookies") or [])


def _chromium() -> str:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        return pw.chromium.executable_path


def signin() -> None:  # pragma: no cover - runs in the sandbox
    """A plain Chromium window at Google's sign-in, on the bot's own profile. Google refuses sign-in from browsers
    driven by automation, so Playwright only reads the profile afterwards (``export``)."""
    os.makedirs(PROFILE, exist_ok=True)
    subprocess.Popen([_chromium(), f"--user-data-dir={PROFILE}", "--password-store=basic", "--no-first-run",
                      "--no-default-browser-check", "--disable-notifications", "--start-maximized", SIGNIN_URL],
                     env=dict(os.environ), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip


def has_signin(profile: str = PROFILE) -> bool:
    """Whether the sign-in browser holds a Google sign-in yet, read from its cookie names without stopping it.
    Chromium writes cookies to disk every few seconds; the values stay encrypted and unread."""
    import glob
    import shutil
    import sqlite3
    import tempfile

    for path in glob.glob(f"{profile}/Default/Cookies") + glob.glob(f"{profile}/Default/Network/Cookies"):
        tmp = tempfile.mktemp()
        try:
            shutil.copy(path, tmp)
            con = sqlite3.connect(tmp)
            rows = con.execute("SELECT host_key, name FROM cookies").fetchall()
            con.close()
        except Exception:  # noqa: BLE001
            continue
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        if signed_in({"cookies": [{"name": n, "domain": h} for h, n in rows if re.search(r"(^|\.)google\.com$", h.lstrip("."))]}):
            return True
    return False


def export(out: str) -> None:  # pragma: no cover - runs in the sandbox
    from playwright.sync_api import sync_playwright

    subprocess.run(["pkill", "-f", f"--user-data-dir={PROFILE}"], check=False)
    time.sleep(2)  # let Chromium write its cookies to disk
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(PROFILE, headless=False, args=["--password-store=basic", "--no-first-run"])
        state = ctx.storage_state()
        account = ""
        try:
            page = ctx.new_page()
            page.goto(LIST_ACCOUNTS, wait_until="domcontentloaded", timeout=30000)
            account = account_of(page.inner_text("body", timeout=5000))
        except Exception:  # noqa: BLE001
            pass
        ctx.close()
    with open(out, "w") as fh:
        json.dump({**google_cookies(state), "account": account}, fh)


if __name__ == "__main__":  # pragma: no cover - runs in the sandbox
    os.environ.setdefault("DISPLAY", ":0")
    if len(sys.argv) > 1 and sys.argv[1] == "signin":
        signin()
        sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] == "check":
        print("signed-in" if has_signin() else "not-yet")
        sys.exit(0)
    if len(sys.argv) > 2 and sys.argv[1] == "export":
        export(sys.argv[2])
        sys.exit(0)
    bot = Bot(dict(os.environ))
    try:
        bot.run()
    except Exception as exc:  # noqa: BLE001
        bot.report("failed", f"{type(exc).__name__}: {str(exc)[:200]}")
        sys.exit(1)
