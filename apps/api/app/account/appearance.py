"""Appearance settings (docs/APPEARANCE.md): text size, corners, borders, theme colours, fonts and background.

Stored per user in ``users.appearance`` so the same look follows the user to every browser and the desktop app.
GET /api/me/appearance returns what is saved (``{}`` when nothing is); PUT replaces it. Everything is checked
against a fixed shape: unknown keys and bad values are dropped, never stored, so the web app can apply what it
reads back without further checks.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.deps import current_user
from app.models import User

router = APIRouter(tags=["appearance"])

SIZE_MIN, SIZE_MAX = 12, 28
RADIUS = {"none", "subtle", "default", "round"}
CONTRAST = {"subtle", "default", "strong"}
MODES = {"light", "dark", "auto"}
BG_KINDS = {"mesh", "solid", "image"}
BORDERS = ("cards", "controls", "dividers", "frame")
FONT_SLOTS = ("title", "heading", "body", "mono", "serif")
MAX_THEMES = 20
MAX_COLOURS = 40
# A background picture is kept as a data URL; the web app shrinks it before saving. Larger ones are refused.
MAX_IMAGE_CHARS = 2_000_000

_ID = re.compile(r"^[a-z0-9-]{1,48}$")
_VAR = re.compile(r"^--[a-z0-9-]{1,40}$")
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
_IMAGE = re.compile(r"^data:image/(png|jpeg|webp|gif);base64,[A-Za-z0-9+/=]+$")


def _colours(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for key, value in raw.items():
        if len(out) >= MAX_COLOURS:
            break
        if isinstance(key, str) and _VAR.match(key) and isinstance(value, str) and _HEX.match(value):
            out[key] = value.lower()
    return out


def _theme(raw: Any) -> dict | None:
    if not isinstance(raw, dict):
        return None
    tid, base = raw.get("id"), raw.get("base")
    if not (isinstance(tid, str) and tid.startswith("custom-") and _ID.match(tid)):
        return None
    name = raw.get("name")
    name = name.strip()[:40] if isinstance(name, str) and name.strip() else "Custom theme"
    return {
        "id": tid,
        "name": name,
        "base": base if isinstance(base, str) and _ID.match(base) else "classic",
        "light": _colours(raw.get("light")),
        "dark": _colours(raw.get("dark")),
    }


def clean_appearance(raw: Any) -> dict:
    """Keep only well-formed settings. Missing or bad values are left out, so the app falls back to its defaults."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    size = raw.get("size")
    if isinstance(size, (int, float)) and not isinstance(size, bool):
        out["size"] = int(min(SIZE_MAX, max(SIZE_MIN, round(size))))
    if raw.get("radius") in RADIUS:
        out["radius"] = raw["radius"]
    if raw.get("contrast") in CONTRAST:
        out["contrast"] = raw["contrast"]
    if raw.get("mode") in MODES:
        out["mode"] = raw["mode"]
    borders = raw.get("borders")
    if isinstance(borders, dict):
        out["borders"] = {k: borders[k] for k in BORDERS if isinstance(borders.get(k), bool)}
    theme = raw.get("theme")
    if isinstance(theme, str) and _ID.match(theme):
        out["theme"] = theme
    fonts = raw.get("fonts")
    if isinstance(fonts, dict):
        out["fonts"] = {k: fonts[k] for k in FONT_SLOTS if isinstance(fonts.get(k), str) and _ID.match(fonts[k])}
    themes = raw.get("custom_themes")
    if isinstance(themes, list):
        kept, seen = [], set()
        for item in themes:
            t = _theme(item)
            if t and t["id"] not in seen:
                seen.add(t["id"])
                kept.append(t)
            if len(kept) >= MAX_THEMES:
                break
        out["custom_themes"] = kept
    bg = raw.get("background")
    if isinstance(bg, dict) and bg.get("kind") in BG_KINDS:
        clean_bg: dict[str, str] = {"kind": bg["kind"]}
        image = bg.get("image")
        if isinstance(image, str) and image:
            if len(image) > MAX_IMAGE_CHARS:
                raise HTTPException(413, "That picture is too large. Choose one under about 1.5 MB.")
            if _IMAGE.match(image):
                clean_bg["image"] = image
        if clean_bg["kind"] == "image" and "image" not in clean_bg:
            clean_bg["kind"] = "mesh"
        out["background"] = clean_bg
    return out


class AppearanceIn(BaseModel):
    settings: dict


async def _saved(db: AsyncSession, user: User) -> dict:
    value = (await db.execute(select(User.appearance).where(User.id == user.id))).scalar_one_or_none()
    return value if isinstance(value, dict) else {}


def _reply(user: User, saved: dict) -> dict:
    settings = {k: v for k, v in saved.items() if k != "updated_at"}
    # user_id lets the app tell whose settings it has cached, so one user's look never carries over to the next.
    return {"user_id": str(user.id), "settings": settings, "updated_at": saved.get("updated_at")}


@router.get("/me/appearance")
async def get_appearance(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    return _reply(user, await _saved(db, user))


@router.put("/me/appearance")
async def put_appearance(body: AppearanceIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    saved = clean_appearance(body.settings)
    saved["updated_at"] = datetime.now(timezone.utc).isoformat()
    await db.execute(update(User).where(User.id == user.id).values(appearance=saved))
    await db.commit()
    return _reply(user, saved)
