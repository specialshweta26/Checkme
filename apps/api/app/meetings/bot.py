"""The meeting bot (docs/MEETINGS.md "Bot", phase 5): Lumio joins a Meet, Zoom, Teams or Webex call for the user and
its captions become the meeting's transcript, so the questions, notes and action items work as for a recorded meeting.

- ``BotProvider`` is the contract: ``start(spec)`` returns a handle, ``stop(handle)`` ends the bot. The provider the user
  chose is self-hosted: ``E2BBotRunner`` starts one short-lived E2B Desktop sandbox per bot (never the user's own
  computer), installs Chromium, uploads ``meetbot.py`` and runs it. Another service (Recall.ai, MeetingBaaS) would be
  another class here; the routes, transcript and notes don't change.
- The bot posts what it hears to ``POST /api/meetings/bot/ingest`` with a token signed for that one meeting.
- State lives in ``meetings.bot`` (JSONB): {state, platform, join_url, handle, at, note, started_at, ended_at, minutes}.
  States: scheduled → starting → joining → waiting_admission → in_call → ended | failed | stopped.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

from app.config import get_settings

log = logging.getLogger(__name__)

TOKEN_KIND = "meetbot"
LIVE = ("starting", "joining", "waiting_admission", "in_call")
FINAL = ("ended", "failed", "stopped", "needs_signin")  # needs_signin: Google signed the bot out
BOT_STATES = ("scheduled", *LIVE, *FINAL)
SCRIPT = Path(__file__).with_name("meetbot.py")
REMOTE_DIR = "/home/user/meetbot"
_HOSTS = {
    "meet": re.compile(r"^meet\.google\.com$"),
    "zoom": re.compile(r"(^|\.)zoom\.(us|com)$|(^|\.)zoomgov\.com$"),
    "teams": re.compile(r"^teams\.(microsoft|live)\.com$|^teams\.cloud\.microsoft$"),
    "webex": re.compile(r"(^|\.)webex\.com$"),
}
PLATFORM_NAMES = {"meet": "Google Meet", "zoom": "Zoom", "teams": "Microsoft Teams", "webex": "Webex"}


class BotError(ValueError):
    """Refused, with a message safe to show."""


def platform_of(url: str) -> str:
    """meet | zoom | teams | webex, or "" for a link the bot can't join."""
    try:
        parsed = urlparse(str(url or "").strip())
    except ValueError:
        return ""
    if parsed.scheme != "https":
        return ""
    host = (parsed.hostname or "").lower()
    return next((name for name, pattern in _HOSTS.items() if pattern.search(host)), "")


def clean_join_url(url: str) -> tuple[str, str]:
    text = str(url or "").strip()
    if len(text) > 1000:
        raise BotError("That link is too long.")
    platform = platform_of(text)
    if not platform:
        raise BotError("The bot can join Google Meet, Zoom, Microsoft Teams and Webex links (https only).")
    if platform == "meet" and not re.search(r"meet\.google\.com/[a-z]{3,4}-[a-z]{4}-[a-z]{3,4}|meet\.google\.com/lookup/", text, re.I):
        raise BotError("That isn't a Google Meet meeting link (like https://meet.google.com/abc-defg-hij).")
    return text, platform


def bot_name(user: Any) -> str:
    name = getattr(user, "display_name", "") or getattr(user, "name", "") or ""
    first = str(name).strip().split(" ")[0][:30]
    return f"Lumio notetaker ({first})" if first else "Lumio notetaker"


def ingest_token(meeting_id: Any, minutes: int) -> str:
    from app.agent.confirm import sign_confirm

    return sign_confirm(TOKEN_KIND, {"meeting": str(meeting_id)}, ttl=int(minutes) * 60 + 3 * 3600)


def read_token(token: str) -> str:
    """The meeting id a bot token was signed for, or ""."""
    from app.agent.confirm import read_confirm

    try:
        data = read_confirm(str(token or ""))
    except Exception:  # noqa: BLE001 - malformed
        return ""
    if not data or data.get("kind") != TOKEN_KIND:
        return ""
    return str((data.get("payload") or {}).get("meeting") or "")


def ingest_url() -> str:
    return f"{get_settings().public_web_url.rstrip('/')}/api/meetings/bot/ingest"


def max_minutes() -> int:
    return max(5, min(int(get_settings().meeting_bot_max_minutes or 120), 240))


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def public(bot: dict | None) -> dict | None:
    """What the page sees: no handle."""
    if not bot or not bot.get("state"):
        return None
    out = {k: bot.get(k) for k in ("state", "platform", "join_url", "at", "note", "started_at", "ended_at", "minutes", "auto")}
    out["platform_name"] = PLATFORM_NAMES.get(str(bot.get("platform") or ""), "")
    return out


def advance(bot: dict, status: str, note: str = "") -> dict:
    """The bot's state after it reported ``status``. A finished bot stays finished; a stopped one too."""
    bot = dict(bot or {})
    current = bot.get("state")
    if current in FINAL:
        return bot
    if status in BOT_STATES and status not in ("scheduled", "starting"):
        bot["state"] = status
    if note:
        bot["note"] = str(note)[:300]
    if status == "in_call" and not bot.get("in_call_at"):
        bot["in_call_at"] = now_iso()
    if bot.get("state") in FINAL:
        bot["ended_at"] = now_iso()
    return bot


SILENT_S = 300  # a bot says something every 30 seconds; after five silent minutes it is gone
START_S = 900  # before its first word: its computer starts and installs a browser


def _time(value: Any) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def lost(bot: dict, now: datetime | None = None) -> bool:
    """A bot that says it is on its way or in a call, but that nobody has heard from (its computer died or timed out)."""
    if bot.get("state") not in LIVE:
        return False
    now = now or datetime.now(timezone.utc)
    start, seen = _time(bot.get("started_at")), _time(bot.get("seen_at"))
    if start is None or (now - start).total_seconds() > max_minutes() * 60 + 15 * 60:
        return True
    return (now - seen).total_seconds() > SILENT_S if seen else (now - start).total_seconds() > START_S


def closed_out(bot: dict) -> dict:
    """The final state of a lost bot: it ended when it was last heard from."""
    was_in = bool(bot.get("in_call_at"))
    note = "the call ended or the bot lost its connection" if was_in else "the bot stopped before it got into the call"
    ended = bot.get("seen_at") or (bot.get("started_at") if not was_in else None) or now_iso()
    return {**bot, "state": "ended" if was_in else "failed", "note": note, "ended_at": ended}


def bot_minutes(bot: dict) -> float:
    try:
        start = datetime.fromisoformat(str(bot.get("started_at")))
        end = datetime.fromisoformat(str(bot.get("ended_at") or now_iso()))
    except (TypeError, ValueError):
        return 0.0
    # A bot's computer never outlives its time limit, however late its end was noticed.
    return round(min(max(0.0, (end - start).total_seconds() / 60), max_minutes() + 15), 1)


def add_lines(transcript: list, lines: list) -> tuple[list, list[dict]]:
    """Append caption lines as transcript segments ("Speaker: text"); returns (transcript, the new segments)."""
    from app.meetings import service

    out = list(transcript or [])
    added: list[dict] = []
    seq = max([int(s.get("seq") or 0) for s in out] or [-1]) + 1
    for line in (lines or [])[:50]:
        if not isinstance(line, dict):
            continue
        said = " ".join(str(line.get("text") or "").split())[:2000]
        if not said:
            continue
        speaker = " ".join(str(line.get("speaker") or "").split())[:60]
        text = f"{speaker}: {said}" if speaker and speaker != "Someone" else said
        try:
            at = max(0.0, min(float(line.get("at") or 0), 6 * 3600.0))
        except (TypeError, ValueError):
            at = 0.0
        out = service.add_segment(out, seq, at, text)
        added.append({"seq": seq, "at": round(at, 1), "text": text, "said": said})
        seq += 1
    return out, added


# --- providers --------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class BotSpec:
    meeting_id: str
    join_url: str
    platform: str
    name: str
    ingest_url: str
    token: str
    max_minutes: int
    end_at: str = ""  # when the calendar says the meeting ends (ISO)
    google_state: str = ""  # the bot's own Google sign-in (JSON storage state), for Meet


class BotProvider(Protocol):
    name: str

    async def start(self, spec: BotSpec) -> str: ...

    async def stop(self, handle: str) -> None: ...

    async def keepalive(self, handle: str, seconds: int) -> None: ...


def sandbox_seconds(minutes: int) -> int:
    """How long a bot's sandbox lives when created or kept alive: the bot's limit plus 15 minutes, but never more than
    E2B allows (1 hour on Hobby, 24 on Pro; ``E2B_SANDBOX_TIMEOUT``). Heartbeats keep it alive for longer calls."""
    cap = max(300, int(get_settings().e2b_sandbox_timeout or 3600))
    return min(int(minutes) * 60 + 15 * 60, cap)


KEEPALIVE_EVERY_S = 600


def keepalive_due(bot: dict, now: datetime | None = None) -> int:
    """Seconds to extend the sandbox by now, or 0: every 10 minutes while the bot is live, up to its time limit."""
    if bot.get("state") not in LIVE or not bot.get("handle"):
        return 0
    now = now or datetime.now(timezone.utc)
    try:
        last = datetime.fromisoformat(str(bot.get("kept_alive_at") or bot.get("started_at")))
        start = datetime.fromisoformat(str(bot.get("started_at")))
    except (TypeError, ValueError):
        return 0
    if (now - last).total_seconds() < KEEPALIVE_EVERY_S:
        return 0
    left = max_minutes() * 60 + 15 * 60 - (now - start).total_seconds()
    return int(min(left, sandbox_seconds(max_minutes()))) if left > 60 else 0


SIGNIN_SECONDS = 1800
TYPE_FILE = "/tmp/.lumio-type"  # the sign-in sandbox dies after half an hour even if nobody finishes


def google_state(user: Any) -> str:
    """The bot's saved Google sign-in for this user (decrypted JSON), or ""."""
    from app.security import decrypt

    enc = (getattr(user, "meeting_prefs", None) or {}).get("bot_google")
    return (decrypt(enc) or "") if enc else ""


INSTALL = (
    "(python3 -c 'import playwright' 2>/dev/null || python3 -m pip install -q --user playwright "
    "|| python3 -m pip install -q --user --break-system-packages playwright) "
    "&& (python3 -m playwright install --with-deps chromium >/tmp/pw-install.log 2>&1 "
    "|| python3 -m playwright install chromium >>/tmp/pw-install.log 2>&1)"
)


class E2BBotRunner:
    """Self-hosted: one E2B Desktop sandbox per bot, killed when the bot ends (or when its timeout passes)."""

    name = "e2b"

    def _create(self, spec: BotSpec) -> Any:
        from app.connectors import e2b_box

        sdk = e2b_box._sdk()
        s = get_settings()
        kwargs: dict[str, Any] = {
            "resolution": e2b_box.RESOLUTION,
            "timeout": sandbox_seconds(spec.max_minutes),  # a backstop: the sandbox dies even if nobody stops it
            "metadata": {"app": "checkme", "checkme_bot": spec.meeting_id},
            "api_key": e2b_box._api_key(),
        }
        if (s.e2b_template or "").strip():
            kwargs["template"] = s.e2b_template.strip()
        return sdk.Sandbox.create(**kwargs)

    def _launch(self, spec: BotSpec) -> str:
        from app.connectors import e2b_box

        sbx = self._create(spec)
        try:
            e2b_box._ensure_desktop(sbx)
            res = sbx.commands.run(INSTALL, timeout=600)
            if int(getattr(res, "exit_code", 0) or 0) != 0:
                raise BotError("The bot's browser didn't install.")
            sbx.files.write(f"{REMOTE_DIR}/meetbot.py", SCRIPT.read_text())
            extra = {}
            if spec.google_state:
                sbx.files.write(f"{REMOTE_DIR}/google-state.json", spec.google_state)
                extra["GOOGLE_STATE"] = f"{REMOTE_DIR}/google-state.json"
            env = {**extra, 
                "DISPLAY": e2b_box.DISPLAY, "JOIN_URL": spec.join_url, "PLATFORM": spec.platform, "BOT_NAME": spec.name,
                "INGEST_URL": spec.ingest_url, "TOKEN": spec.token, "MAX_SECONDS": str(spec.max_minutes * 60),
                "END_AT": str(at.timestamp()) if (at := _time(spec.end_at)) else "",
                "ADMIT_WAIT_S": str(get_settings().meeting_bot_admit_wait_s),
            }  # fmt: skip
            sbx.commands.run(f"python3 {REMOTE_DIR}/meetbot.py > /tmp/meetbot.log 2>&1", background=True, envs=env, timeout=0)
            return str(sbx.sandbox_id)
        except Exception:
            try:
                sbx.kill()
            except Exception:  # noqa: BLE001
                pass
            raise

    async def start(self, spec: BotSpec) -> str:
        return await asyncio.to_thread(self._launch, spec)

    def _kill(self, handle: str) -> None:
        from app.connectors import e2b_box

        sdk = e2b_box._sdk()
        try:
            sdk.Sandbox.kill(handle, api_key=e2b_box._api_key())
        except Exception as exc:  # noqa: BLE001 - already gone
            log.info("bot sandbox kill: %s", type(exc).__name__)

    async def stop(self, handle: str) -> None:
        if handle:
            await asyncio.to_thread(self._kill, handle)

    def _extend(self, handle: str, seconds: int) -> None:
        from app.connectors import e2b_box

        e2b_box._sdk().Sandbox.set_timeout(handle, int(seconds), api_key=e2b_box._api_key())

    async def keepalive(self, handle: str, seconds: int) -> None:
        if handle and seconds > 0:
            await asyncio.to_thread(self._extend, handle, seconds)

    # The bot's Google sign-in: a short-lived sandbox with a plain Chromium at Google's sign-in, shown to the user on
    # its live screen; afterwards its Google cookies are read out and the sandbox is killed.

    def _signin_start(self, stream_key: str) -> dict:
        from app.connectors import e2b_box

        sdk = e2b_box._sdk()
        s = get_settings()
        kwargs: dict[str, Any] = {
            "resolution": e2b_box.RESOLUTION, "timeout": SIGNIN_SECONDS, "api_key": e2b_box._api_key(),
            "metadata": {"app": "checkme", "checkme_bot_signin": "1"},
            "network": {"allow_public_traffic": True},  # the user's browser shows its screen directly
        }  # fmt: skip
        if (s.e2b_template or "").strip():
            kwargs["template"] = s.e2b_template.strip()
        sbx = sdk.Sandbox.create(**kwargs)
        try:
            e2b_box._ensure_desktop(sbx)
            res = sbx.commands.run(INSTALL, timeout=600)
            if int(getattr(res, "exit_code", 0) or 0) != 0:
                raise BotError("The sign-in browser didn't install.")
            sbx.files.write(f"{REMOTE_DIR}/meetbot.py", SCRIPT.read_text())
            sbx.commands.run(f"python3 {REMOTE_DIR}/meetbot.py signin", envs={"DISPLAY": e2b_box.DISPLAY}, timeout=120)
            key = e2b_box._ensure_stream(sbx, stream_key)
            return {"handle": str(sbx.sandbox_id), **e2b_box.stream_urls(sbx, key)}
        except Exception:
            try:
                sbx.kill()
            except Exception:  # noqa: BLE001
                pass
            raise

    async def signin_start(self, stream_key: str) -> dict:
        return await asyncio.to_thread(self._signin_start, stream_key)

    def _signin_read(self, handle: str) -> str:
        from app.connectors import e2b_box

        sbx = e2b_box._sdk().Sandbox.connect(handle, api_key=e2b_box._api_key())
        sbx.commands.run(f"python3 {REMOTE_DIR}/meetbot.py export /tmp/google-state.json",
                         envs={"DISPLAY": e2b_box.DISPLAY}, timeout=120)  # fmt: skip
        return str(sbx.files.read("/tmp/google-state.json"))

    async def signin_read(self, handle: str) -> str:
        return await asyncio.to_thread(self._signin_read, handle)

    def _signin_check(self, handle: str) -> bool:
        from app.connectors import e2b_box

        sbx = e2b_box._sdk().Sandbox.connect(handle, api_key=e2b_box._api_key())
        res = sbx.commands.run(f"python3 {REMOTE_DIR}/meetbot.py check", timeout=60)
        return "signed-in" in str(getattr(res, "stdout", "") or "")

    async def signin_check(self, handle: str) -> bool:
        """Whether the user has finished signing in, without disturbing the sign-in browser."""
        return await asyncio.to_thread(self._signin_check, handle)

    def _signin_type(self, handle: str, text: str, enter: bool) -> None:
        from app.connectors import e2b_box

        sbx = e2b_box._sdk().Sandbox.connect(handle, api_key=e2b_box._api_key())
        env = {"DISPLAY": e2b_box.DISPLAY}
        if text:
            # Through a file, so the text (often a password) never appears in a command line or log.
            sbx.files.write(TYPE_FILE, text)
            sbx.commands.run(f"xdotool type --clearmodifiers --delay 40 --file {TYPE_FILE}; rm -f {TYPE_FILE}", envs=env, timeout=60)
        if enter:
            sbx.commands.run("xdotool key --clearmodifiers Return", envs=env, timeout=30)

    async def signin_type(self, handle: str, text: str, enter: bool = False) -> None:
        """Type text into the sign-in browser where its cursor is. The live screen can drop capitals and symbols."""
        await asyncio.to_thread(self._signin_type, handle, text, enter)


_override: BotProvider | None = None


def provider() -> BotProvider | None:
    """The bot runner, or None when the server can't run bots (no E2B key)."""
    if _override is not None:
        return _override
    if not (get_settings().e2b_api_key or "").strip():
        return None
    return E2BBotRunner()


def use_provider(p: BotProvider | None) -> None:
    """Tests swap in a fake runner."""
    global _override
    _override = p


# --- lifecycle --------------------------------------------------------------------------------------------------------

_tasks: set[asyncio.Task] = set()


async def launch(meeting_id: Any) -> None:
    """Start the bot for a meeting whose bot is "starting". Runs as a background task: installing the browser takes
    a minute or two."""
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models import Meeting, User

    p = provider()
    async with SessionLocal() as db:
        m = (await db.execute(select(Meeting).where(Meeting.id == meeting_id))).scalar_one_or_none()
        if m is None or (m.bot or {}).get("state") != "starting":
            return
        user = (await db.execute(select(User).where(User.id == m.user_id))).scalar_one_or_none()
        bot = dict(m.bot)
        spec = BotSpec(meeting_id=str(m.id), join_url=bot["join_url"], platform=bot["platform"], name=bot_name(user),
                       ingest_url=ingest_url(), token=ingest_token(m.id, max_minutes()), max_minutes=max_minutes(),
                       end_at=str(bot.get("end_at") or ""),
                       google_state=google_state(user) if bot["platform"] == "meet" else "")  # fmt: skip
    handle, note, state = "", "", "joining"
    if p is None:
        state, note = "failed", "Meeting bots aren't set up on this server."
    else:
        try:
            handle = await p.start(spec)
        except Exception as exc:  # noqa: BLE001
            log.warning("meeting bot start failed: %s", type(exc).__name__, exc_info=True)
            state, note = "failed", start_error(exc)
    async with SessionLocal() as db:
        m = (await db.execute(select(Meeting).where(Meeting.id == meeting_id).with_for_update())).scalar_one_or_none()
        if m is None:
            if handle and p is not None:
                await p.stop(handle)
            return
        bot = dict(m.bot or {})
        stopped = bot.get("state") in FINAL
        bot["handle"] = handle
        if not stopped:
            if bot.get("state") == "starting":
                bot["state"] = state
            if note:
                bot["note"] = note
            if state == "failed":
                bot["ended_at"] = now_iso()
                if not m.transcript:
                    m.status = "done"
                    m.ended_at = datetime.now(timezone.utc)
        m.bot = bot
        await db.commit()
    if stopped and handle and p is not None:
        await p.stop(handle)  # the user stopped it while it was starting


def start_error(exc: BaseException) -> str:
    """Why the bot couldn't start, safe to show (never a key)."""
    if isinstance(exc, BotError):
        return str(exc)[:300]
    try:
        from app.connectors import e2b_box

        return e2b_box.describe_error(exc).replace("could not start the computer", "the bot couldn't start")[:300]
    except Exception:  # noqa: BLE001
        return "The bot couldn't start. Try again."


async def keep_alive(bot: dict) -> dict:
    """Extend a live bot's sandbox when due (from the bot's own heartbeats); returns the bot with the time noted."""
    seconds = keepalive_due(bot)
    p = provider()
    if not seconds or p is None or not hasattr(p, "keepalive"):
        return bot
    try:
        await p.keepalive(str(bot["handle"]), seconds)
    except Exception as exc:  # noqa: BLE001 - the sandbox's own timeout still ends it
        log.info("meeting bot keepalive: %s", type(exc).__name__)
    return {**bot, "kept_alive_at": now_iso()}


def launch_later(meeting_id: Any) -> None:
    task = asyncio.create_task(launch(meeting_id), name=f"meeting-bot-{meeting_id}")
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def stop_handle(bot: dict) -> None:
    p = provider()
    if p is not None and bot.get("handle"):
        try:
            await p.stop(str(bot["handle"]))
        except Exception as exc:  # noqa: BLE001
            log.info("meeting bot stop: %s", type(exc).__name__)


def meter_minutes(user_id: Any, bot: dict) -> float:
    from app.agent import meter

    minutes = bot_minutes(bot)
    if minutes > 0:
        meter.count("meetbot:minutes", minutes, user_id=user_id, feature="other")
    return minutes


async def due(db: Any, now: datetime | None = None) -> list:
    """Scheduled bots whose meeting starts within the next two minutes."""
    from sqlalchemy import select

    from app.models import Meeting, working

    now = now or datetime.now(timezone.utc)
    rows = (await db.execute(select(Meeting).where(Meeting.bot["state"].astext == "scheduled", working(Meeting.user_id)))).scalars().all()
    out = []
    for m in rows:
        try:
            at = datetime.fromisoformat(str((m.bot or {}).get("at")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        if (at - now).total_seconds() <= 120:
            out.append(m)
    return out


async def scheduler_tick() -> int:
    """Start every due scheduled bot. Safe in several workers: the row is locked and its state checked again."""
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models import Meeting

    started = 0
    async with SessionLocal() as db:
        ids = [m.id for m in await due(db)]
    for mid in ids:
        async with SessionLocal() as db:
            m = (await db.execute(select(Meeting).where(Meeting.id == mid).with_for_update(skip_locked=True))).scalar_one_or_none()
            if m is None or (m.bot or {}).get("state") != "scheduled":
                continue
            m.bot = {**m.bot, "state": "starting", "started_at": now_iso()}
            m.status = "recording"
            m.started_at = m.started_at or datetime.now(timezone.utc)
            await db.commit()
        launch_later(mid)
        started += 1
    return started


RECORDING_IDLE_S = 2 * 3600  # a recording in a browser tab or on the microphone that has had no sound sent for this long


async def close_finished() -> int:
    """Close meetings that are over but still look live: a bot nobody hears from, a bot that left while the server was
    restarting, and a recording whose tab was closed. Safe in several workers: each row is locked and checked again."""
    from sqlalchemy import and_, or_, select

    from app.db import SessionLocal
    from app.meetings.routes import finish_later
    from app.models import Meeting

    now = datetime.now(timezone.utc)
    idle = now - timedelta(seconds=RECORDING_IDLE_S)
    state = Meeting.bot["state"].astext
    async with SessionLocal() as db:
        ids = (
            await db.execute(
                select(Meeting.id).where(or_(state.in_(LIVE), and_(Meeting.status == "recording", Meeting.updated_at < now - timedelta(minutes=15))))
            )
        ).scalars().all()
    closed = 0
    for mid in ids:
        async with SessionLocal() as db:
            m = (await db.execute(select(Meeting).where(Meeting.id == mid).with_for_update(skip_locked=True))).scalar_one_or_none()
            if m is None:
                continue
            b = dict(m.bot or {})
            if lost(b, now):
                m.bot = b = closed_out(b)
                m.ended_at = m.ended_at or _time(b["ended_at"])
            elif b.get("state") in FINAL and m.status == "recording" and m.updated_at < now - timedelta(minutes=15):
                m.ended_at = m.ended_at or _time(b.get("ended_at")) or m.updated_at
            elif not b and m.status == "recording" and m.updated_at < idle:
                m.ended_at = m.ended_at or m.updated_at
            else:
                continue
            m.updated_at = now  # another worker leaves it alone while its notes are written
            await db.commit()
        finish_later(mid)
        closed += 1
    return closed


async def scheduler_loop(every: float = 30.0) -> None:
    from app.meetings import autojoin

    last_auto = 0.0
    while True:
        try:
            now = asyncio.get_running_loop().time()
            if now - last_auto >= autojoin.EVERY_S:
                last_auto = now
                await autojoin.tick()  # bots for the calendars of users who turned auto-join on
            await scheduler_tick()
            await close_finished()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.warning("meeting bot scheduler tick failed", exc_info=True)
        await asyncio.sleep(every)


async def start_bot_scheduler() -> asyncio.Task:
    return asyncio.create_task(scheduler_loop(), name="meeting-bots")
