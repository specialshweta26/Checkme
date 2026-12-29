"""Connect an app from chat (docs/LLD.md "Connect an app from chat").

The ``connect_app`` tool of every agent. It works whether or not the marketplace connector is switched on, because
connecting an app is how that connector becomes useful. It finds the app in the marketplace catalog and puts a connect
card in the reply (``deep._connect_cards``). Which app the user means is the model's decision: anything but one exact
name comes back as a list to choose from. Signing in happens on the app's own page, or in the card's key field, and
only when the user presses Connect.
"""

from __future__ import annotations

import asyncio
import logging
import re

from sqlalchemy import select

from app.config import get_settings

log = logging.getLogger(__name__)

TOOL = "connect_app"
SLUG = "composio"
ACTIVE = frozenset({"ACTIVE", "SUCCESS", "ENABLED", "CONNECTED"})
MAX_CHOICES = 20


def _plain(text) -> str:
    return re.sub(r"[\W_]+", "", str(text or "").lower())


def find_apps(catalog: list[dict], wanted: str) -> tuple[dict | None, list[dict]]:
    """(the one app with exactly this name or slug, else None; the apps whose name shares a word with it)."""
    key = _plain(wanted)
    if not key:
        return None, []
    exact = [a for a in catalog if key in (_plain(a.get("slug")), _plain(a.get("name")))]
    if exact:
        return next((a for a in exact if _plain(a.get("slug")) == key), exact[0]), []
    words = {w for w in re.split(r"[\W_]+", str(wanted).lower()) if len(w) > 1}
    scored = []
    for app in catalog:
        have = set(re.split(r"[\W_]+", f"{app.get('slug') or ''} {app.get('name') or ''}".lower()))
        shared = len(words & have) + (1 if key in _plain(app.get("name")) or key in _plain(app.get("slug")) else 0)
        if shared:
            scored.append((-shared, len(str(app.get("name") or "")), str(app.get("slug") or ""), app))
    scored.sort(key=lambda row: row[:3])
    return None, [row[3] for row in scored[:MAX_CHOICES]]


async def marketplace_row(db, user):
    from app.models import Connector

    return (
        await db.execute(select(Connector).where(Connector.user_id == user.id, Connector.slug == SLUG))
    ).scalar_one_or_none()


async def switch_on(db, user) -> bool:
    """The user pressed Connect: the marketplace connector carries the app's tools, so it must be on. Committed here."""
    row = await marketplace_row(db, user)
    if row is None or row.enabled:
        return False
    row.enabled = True
    await db.commit()
    return True


async def connect_app(ctx, app: str) -> dict:
    from app.connectors import composio_box

    if getattr(ctx, "db", None) is None or getattr(ctx, "user", None) is None:
        return {"error": "Apps can only be connected from a signed-in chat."}
    page = f"{get_settings().public_web_url.rstrip('/')}/connectors"
    if getattr(ctx, "auto_confirm", False) or getattr(ctx, "job", None) is not None:
        return {"error": f"Connecting an app needs the user. Tell them which app is needed and link to {page}."}
    if not get_settings().composio_api_key:
        return {"error": f"The app marketplace isn't set up here. The user can add other connectors at {page}."}
    user_id = str(ctx.user.id)
    catalog, linked = await asyncio.gather(
        composio_box.list_toolkits("", 2000), composio_box.list_connections(user_id), return_exceptions=True
    )
    if isinstance(catalog, BaseException) or not catalog:
        log.warning("connect_app: catalog unavailable: %s", catalog if isinstance(catalog, BaseException) else "empty")
        return {"error": f"The app list can't be read right now. The user can try again, or connect it at {page}."}
    found, near = find_apps(catalog, app)
    if found is None:
        return {
            "status": "choose",
            "apps": [{"app": a.get("slug"), "name": a.get("name")} for a in near],
            "message": "No app has exactly that name. If one of these is what the user means, call connect_app with its app "
            "value. If several fit, ask which. If none does, say it isn't available, and that an MCP server URL also works.",
        }
    slug, name = str(found.get("slug") or "").lower(), found.get("name") or found.get("slug")
    active = {
        str(r.get("toolkit") or "").lower() for r in (linked if isinstance(linked, list) else [])
        if str(r.get("status") or "").upper() in ACTIVE
    }  # fmt: skip
    if slug in active:
        row = await marketplace_row(ctx.db, ctx.user)
        if row is not None and not row.enabled:
            return {"status": "switched_off", "message": f"{name} is signed in, but the Composio connector that carries it is "
                    f"switched off. The user can switch it on at {page}."}  # fmt: skip
        return {"status": "already_connected", "app": slug, "message": f"{name} is already connected. Use search_tools for its tools."}
    try:
        data = await composio_box.start_connect(user_id, slug, f"{page}?composio=connected")
    except Exception as exc:  # noqa: BLE001
        log.warning("connect_app %s failed: %s", slug, exc)
        return {"error": f"{name} can't be connected right now: {str(exc)[:200]}"}
    if data.get("connected"):  # an app without sign-in
        await switch_on(ctx.db, ctx.user)
        return {"status": "connected", "app": slug, "message": f"{name} is connected."}
    if not (data.get("redirect_url") or data.get("needs_credentials")):
        return {"error": f"{name} didn't return a sign-in page. The user can try it at {page}."}
    card = {**data, "toolkit": slug, "name": name, "description": str(data.get("description") or "")[:240]}
    ctx.results.append(
        {
            "result_id": f"r{len(ctx.results) + 1}",
            "source_tool": TOOL,
            "connector_slug": SLUG,
            "tool_name": TOOL,
            "args": {"app": slug},
            "data": card,
        }
    )
    return {
        "status": "card_shown",
        "app": slug,
        "message": f"A card to connect {name} is now under your reply. Tell the user in one short sentence to press Connect on "
        "it. Don't list menu steps, don't write a link, and don't ask for a password or key in chat.",
    }
