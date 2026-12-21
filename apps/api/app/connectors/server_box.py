"""Your own always-on server as the computer for scheduled and event jobs (docs/SERVER_RUNNER.md).

The server runs apps/runner: one Docker container per user with a persistent home at /home/daytona. To
daytona_box.py it looks like a Daytona sandbox (``process.exec`` and ``fs``), so every computer tool, including
the headless browser daemon, works unchanged.

A job uses it when it runs unattended (scheduled or event), the runner is configured, and the job was not started
from the desktop app. The job moves to E2B for the rest of its run, with its files copied across, when:
- a step needs a real desktop (computer_act / computer_control / handing control to the user);
- a site blocks the headless browser;
- the server is down, full or stops answering.
"""

from __future__ import annotations

import asyncio
import base64
import contextvars
import hashlib
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)

HOME = "/home/daytona"
UNATTENDED = ("scheduled", "event")
# Steps that need a visible desktop: E2B only.
DESKTOP_ONLY = frozenset({"computer_act", "computer_control", "browser_handoff", "computer_handoff"})
BROWSE_TOOLS = frozenset({"browse_open", "browser_navigate"})
CARRY_LIMIT = 50 * 1024 * 1024
HEALTH_TTL = 30.0


class ServerUnavailable(Exception):
    """The runner is not configured, down, full, or did not answer."""


@dataclass
class JobPlace:
    """Where the current job's computer is. Shared by every tool call of the job (the object, not a copy)."""

    on_server: bool = True
    moved: str = ""
    steps: dict[str, int] = field(default_factory=lambda: {"server": 0, "cloud": 0})


JOB: contextvars.ContextVar[JobPlace | None] = contextvars.ContextVar("server_job", default=None)


def enabled() -> bool:
    s = get_settings()
    return bool(s.server_runner_url and s.server_runner_token and s.server_runner_jobs)


def begin_job(kind: str, client: str = "") -> contextvars.Token | None:
    """Put an unattended job on the server. Returns the token to reset, or None when the job stays where it was."""
    if kind not in UNATTENDED or client == "desktop" or not enabled():
        return None
    return JOB.set(JobPlace())


def end_job(token: contextvars.Token | None) -> None:
    if token is not None:
        JOB.reset(token)


def active() -> bool:
    place = JOB.get()
    return place is not None and place.on_server


def place() -> JobPlace | None:
    return JOB.get()


def count_step(on_server: bool) -> None:
    p = JOB.get()
    if p is not None:
        p.steps["server" if on_server else "cloud"] += 1


def summary(p: JobPlace | None) -> dict:
    if p is None:
        return {}
    return {"server_steps": p.steps["server"], "cloud_steps": p.steps["cloud"], "moved": p.moved}


def describe(p: JobPlace | None) -> str:
    """One line for the job's history: where its computer steps ran."""
    if p is None or not (p.steps["server"] or p.steps["cloud"] or p.moved):
        return ""
    if not p.moved:
        return f"Ran on your server ({p.steps['server']} computer steps)."
    return (
        f"Started on your server ({p.steps['server']} steps), then moved to the cloud computer "
        f"({p.steps['cloud']} steps): {p.moved}."
    )


def move_to_cloud(reason: str) -> None:
    p = JOB.get()
    if p is not None and p.on_server:
        p.on_server = False
        p.moved = reason
        log.info("server runner: job moved to the cloud computer: %s", reason)


def needs_desktop(tool: str) -> bool:
    return tool in DESKTOP_ONLY


def blocked(tool: str, result: Any) -> bool:
    """The headless browser was blocked by the site (bot wall or CAPTCHA)."""
    if tool not in BROWSE_TOOLS or not isinstance(result, dict):
        return False
    return bool(result.get("live_site_blocked") or result.get("bot_wall") or result.get("blocked_source"))


def box_key(user_id: Any) -> str:
    return hashlib.sha256(f"lumio-box:{user_id}".encode()).hexdigest()[:32]


# --- runner client ---------------------------------------------------------------------------------------------

_health: dict[str, float | bool] = {"at": 0.0, "ok": False}


class UncertainExecution(RuntimeError):
    """The runner may already have executed the command. Do not replay on E2B."""


async def _post(path: str, body: dict, timeout: float = 90) -> dict:
    s = get_settings()
    url = s.server_runner_url.rstrip("/") + path
    headers = {"Authorization": f"Bearer {s.server_runner_token}"}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            res = await client.post(url, json=body, headers=headers)
    except (httpx.HTTPError, OSError) as exc:
        _health.update(at=time.monotonic(), ok=False)
        if path == "/v1/exec" and not isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
            raise UncertainExecution("Command outcome unknown. Check its effects before retrying.") from exc
        raise ServerUnavailable(f"the server did not answer ({type(exc).__name__})") from exc
    try:
        data = res.json()
    except ValueError:
        data = {"error": res.text[:300]}
    if res.status_code in (401, 403, 502, 503, 504):
        _health.update(at=time.monotonic(), ok=False)  # wrong token, proxy down or full: skip it for a while
    if path == "/v1/exec" and res.status_code >= 500 and res.status_code != 503:
        raise UncertainExecution("Command outcome unknown. Check its effects before retrying.")
    if res.status_code in (401, 403) or res.status_code >= 500:
        raise ServerUnavailable(str(data.get("error") or f"server error {res.status_code}"))
    if res.status_code >= 400:
        raise FileNotFoundError(str(data.get("error") or f"error {res.status_code}"))
    return data


async def healthy() -> bool:
    if not enabled():
        return False
    now = time.monotonic()
    if now - float(_health["at"]) < HEALTH_TTL:
        return bool(_health["ok"])
    s = get_settings()
    ok = False
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            res = await client.get(
                s.server_runner_url.rstrip("/") + "/health", headers={"Authorization": f"Bearer {s.server_runner_token}"}
            )
        data = res.json() if res.status_code == 200 else {}
        ok = bool(data.get("ok")) and int(data.get("running") or 0) <= int(data.get("max") or 0)
    except (httpx.HTTPError, OSError, ValueError):
        ok = False
    _health.update(at=now, ok=ok)
    return ok


@dataclass
class ExecResult:
    exit_code: int
    result: str

    @property
    def stdout(self) -> str:
        return self.result


@dataclass
class _Entry:
    name: str
    is_dir: bool = False


_NOHUP = re.compile(r"(?<![\w-])(?<!setsid )nohup\s")


class ServerProcess:
    """``sandbox.process`` with Daytona's ``exec`` signature."""

    daemon_env = ""  # headless Chromium
    browser_deps = False  # Playwright and Chromium are in the box image

    def __init__(self, key: str):
        self._key = key
        self.sandbox_id = "server-" + key  # the browser-ready cache tells this machine apart from the cloud one

    async def exec(self, command: str, cwd: str | None = None, env: dict | None = None, timeout: int | None = 60):
        secs = int(timeout or 60)
        data = await _post(
            "/v1/exec",
            {"box": self._key, "command": _NOHUP.sub("setsid nohup ", command or ""), "cwd": cwd or HOME, "env": env or {}, "timeout": secs},
            timeout=secs + 45,
        )
        return ExecResult(int(data.get("exit_code") or 0), str(data.get("result") or ""))


class ServerFiles:
    """``sandbox.fs`` with Daytona's method names."""

    def __init__(self, key: str):
        self._key = key

    async def download_file(self, path: str) -> bytes:
        data = await _post("/v1/read", {"box": self._key, "path": path}, timeout=180)
        return base64.b64decode(str(data.get("data") or ""))

    async def upload_file(self, src: Any, dest: str) -> None:
        if isinstance(src, (bytes, bytearray)):
            raw = bytes(src)
        else:
            from pathlib import Path

            raw = await asyncio.to_thread(Path(str(src)).read_bytes)
        await _post("/v1/write", {"box": self._key, "path": dest, "data": base64.b64encode(raw).decode()}, timeout=180)

    async def list_files(self, path: str) -> list[_Entry]:
        data = await _post("/v1/list", {"box": self._key, "path": path}, timeout=60)
        return [_Entry(name=str(e.get("name")), is_dir=bool(e.get("is_dir"))) for e in data.get("entries") or []]


class ServerComputer:
    """Looks like a Daytona sandbox to daytona_box.py."""

    provider = "server"
    user_cwd = HOME
    state = "running"

    def __init__(self, user_id: Any):
        self.id = "server-" + box_key(user_id)[:12]
        key = box_key(user_id)
        self.process = ServerProcess(key)
        self.fs = ServerFiles(key)


async def ensure_sandbox(row) -> ServerComputer:
    if not await healthy():
        raise ServerUnavailable("the server is down or full")
    computer = ServerComputer(getattr(row, "user_id", ""))
    await _post("/v1/ensure", {"box": box_key(getattr(row, "user_id", ""))}, timeout=150)
    return computer


def existing_sandbox(row) -> ServerComputer:
    return ServerComputer(getattr(row, "user_id", ""))


async def delete_user_box(user_id: Any) -> None:
    """Remove the user's server computer and its files (account deletion). Quiet when no server is set."""
    if not enabled():
        return
    try:
        await _post("/v1/delete", {"box": box_key(user_id)}, timeout=60)
    except (ServerUnavailable, FileNotFoundError):
        log.warning("server runner: could not delete a user's box")


CARRY_PACK = (
    "cd /home/daytona && tar czf /tmp/lumio-carry.tgz --exclude=./.checkme --exclude=./.cache --exclude=./.npm "
    "--exclude=./.npm-global --exclude=./.local --exclude=./node_modules --exclude='*/node_modules' . 2>/dev/null; "
    "stat -c %s /tmp/lumio-carry.tgz"
)


async def carry_files(src, dst) -> str:
    """Copy the job's files from the server computer to the cloud one. Returns a note for the agent."""
    try:
        packed = await src.process.exec(CARRY_PACK, timeout=180)
        size = int((packed.result or "0").strip().splitlines()[-1] or 0)
        if size > CARRY_LIMIT:
            return f"Files on the server ({size // 1_048_576} MB) were too large to copy; recreate what you need."
        data = await src.fs.download_file("/tmp/lumio-carry.tgz")
        await dst.fs.upload_file(data, "/tmp/lumio-carry.tgz")
        done = await dst.process.exec("mkdir -p /home/daytona && tar xzf /tmp/lumio-carry.tgz -C /home/daytona && rm -f /tmp/lumio-carry.tgz", timeout=180)
        if int(getattr(done, "exit_code", 1) or 0) != 0:
            return "Could not unpack the files from the server; recreate what you need."
        return "Your files from the server were copied to the same paths."
    except Exception as exc:  # noqa: BLE001 - the move must still happen
        log.warning("server runner: file carry failed: %s", exc)
        return "Your files from the server could not be copied; recreate what you need."
