"""How the agent uses the user's own computer (docs/SANDBOX.md).

Two settings, kept per user in ``users.computer_prefs``:

- ``sandbox``: how the desktop app isolates the terminal and Python commands the agent runs there. The server sends
  this policy with every ``exec`` and ``run_code`` job, and the desktop app enforces it
  (apps/desktop/src-tauri/src/sandbox.rs). Older desktop apps ignore it and run the command as before.
- ``use_my_computer``: a website chat works on the user's computer, not the cloud computer (E2B), while the desktop
  app is online. A turn decides once, when it starts. Background jobs keep running on the cloud computer, because a
  laptop can close before they finish.

GET /api/me/computer returns the settings with the desktop app's state; PUT replaces them. Unknown keys and bad values
are dropped, never stored.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.deps import current_user
from app.models import User

router = APIRouter(tags=["computer"])

BACKENDS = ("auto", "os", "docker", "none")
DEFAULT_ENV = ("PATH", "HOME", "TERM", "LANG", "LC_ALL", "LC_CTYPE", "USER", "SHELL", "TMPDIR")
DEFAULT_IMAGE = "python:3.12-slim"
MEMORY_MB = (64, 65536)
CPU_CORES = (1, 64)
CPU_SECONDS = (1, 3600)
MAX_ENV = 40
_ENV = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_IMAGE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,127}(:[A-Za-z0-9._-]{1,64})?(@sha256:[a-f0-9]{64})?$")
# Never forwarded, whatever the list says: they carry secrets or let a command load code into other programs.
NEVER_ENV = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|SESSION|COOKIE|^AWS_|^GH_|^GITHUB_|^LD_|^DYLD_)", re.I)

DEFAULT_SANDBOX: dict[str, Any] = {
    "enabled": True,
    "backend": "auto",
    "network": True,
    "memory_mb": None,
    "cpu_cores": None,
    "cpu_seconds": None,
    "image": DEFAULT_IMAGE,
    "env": list(DEFAULT_ENV),
}
DEFAULTS: dict[str, Any] = {"use_my_computer": True, "sandbox": DEFAULT_SANDBOX}


def _bounded(raw: Any, lo_hi: tuple[int, int]) -> int | None:
    if raw is None or raw == "" or isinstance(raw, bool):
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    lo, hi = lo_hi
    return min(hi, max(lo, value))


def clean_sandbox(raw: Any) -> dict:
    src = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULT_SANDBOX)
    if isinstance(src.get("enabled"), bool):
        out["enabled"] = src["enabled"]
    if src.get("backend") in BACKENDS:
        out["backend"] = src["backend"]
    if isinstance(src.get("network"), bool):
        out["network"] = src["network"]
    for key, bounds in (("memory_mb", MEMORY_MB), ("cpu_cores", CPU_CORES), ("cpu_seconds", CPU_SECONDS)):
        if key in src:
            out[key] = _bounded(src.get(key), bounds)
    image = src.get("image")
    if isinstance(image, str) and _IMAGE.match(image.strip()):
        out["image"] = image.strip()
    env = src.get("env")
    if isinstance(env, list):
        names: list[str] = []
        for name in env:
            if isinstance(name, str) and _ENV.match(name) and not NEVER_ENV.search(name) and name not in names:
                names.append(name)
            if len(names) >= MAX_ENV:
                break
        out["env"] = names
    if not out["enabled"]:
        out["backend"] = "none"
    elif out["backend"] == "none":
        out["enabled"] = False
    return out


def clean_prefs(raw: Any) -> dict:
    src = raw if isinstance(raw, dict) else {}
    use = src.get("use_my_computer")
    return {
        "use_my_computer": use if isinstance(use, bool) else DEFAULTS["use_my_computer"],
        "sandbox": clean_sandbox(src.get("sandbox")),
    }


async def load_prefs(db: AsyncSession, user_id) -> dict:
    value = (await db.execute(select(User.computer_prefs).where(User.id == user_id))).scalar_one_or_none()
    return clean_prefs(value)


_CACHE: dict[str, tuple[float, dict]] = {}
CACHE_S = 15.0


async def prefs_for(user_id) -> dict:
    """The user's settings for a job sent to the desktop app. Cached briefly; read with its own database session so a
    tool call never touches the turn's session."""
    key = str(user_id)
    hit = _CACHE.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_S:
        return hit[1]
    from app.db import SessionLocal

    try:
        async with SessionLocal() as db:
            prefs = await load_prefs(db, user_id)
    except Exception:  # noqa: BLE001
        prefs = clean_prefs({})
    _CACHE[key] = (time.monotonic(), prefs)
    return prefs


def forget(user_id) -> None:
    _CACHE.pop(str(user_id), None)


async def sandbox_policy(user_id) -> dict:
    return dict((await prefs_for(user_id))["sandbox"])


async def use_my_computer(db: AsyncSession, user: User) -> bool:
    """A website turn runs on the user's computer: the setting is on, the desktop app is paired, enabled, not set to
    prefer the cloud, and online now, and it can sandbox commands (unless the user turned the sandbox off)."""
    from app.desktop.agent import SANDBOX, has_feature, is_online, laptop_row, stored_prefer

    if db is None or getattr(user, "id", None) is None:
        return False
    try:
        prefs = await load_prefs(db, user.id)
    except Exception:  # noqa: BLE001 - a settings read must never break a turn or a route: fall back to the cloud
        return False
    if not prefs["use_my_computer"]:
        return False
    row = await laptop_row(db, user)
    if row is None or not row.enabled or stored_prefer(row) == "cloud":
        return False
    if not await is_online(user.id):
        return False
    if prefs["sandbox"]["enabled"] and not await has_feature(user.id, SANDBOX):
        return False
    return True


class ComputerIn(BaseModel):
    settings: dict


async def _reply(db: AsyncSession, user: User, prefs: dict) -> dict:
    from app.desktop.agent import DOCKER, SANDBOX, has_feature, status

    desktop = await status(db, user)
    online = bool(desktop.get("online"))
    return {
        "settings": prefs,
        "defaults": DEFAULTS,
        "desktop": {
            "paired": desktop.get("paired", False),
            "online": online,
            "hostname": desktop.get("hostname", ""),
            "prefer": desktop.get("prefer", ""),
            "sandbox": online and await has_feature(user.id, SANDBOX),
            "docker": online and await has_feature(user.id, DOCKER),
            "os_backend": await _os_backend(user.id) if online else "",
        },
        "website_uses_computer": await use_my_computer(db, user),
    }


async def _os_backend(user_id) -> str:
    from app.desktop.agent import has_feature

    return "seatbelt" if await has_feature(user_id, "sandbox-seatbelt") else ""


@router.get("/me/computer")
async def get_computer(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    return await _reply(db, user, await load_prefs(db, user.id))


@router.put("/me/computer")
async def put_computer(body: ComputerIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    prefs = clean_prefs(body.settings)
    stored = {**prefs, "updated_at": datetime.now(timezone.utc).isoformat()}
    await db.execute(update(User).where(User.id == user.id).values(computer_prefs=stored))
    await db.commit()
    forget(user.id)
    return await _reply(db, user, prefs)
