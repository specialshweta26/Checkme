"""What an agent step can plug in, for one user (docs/AGENT_BUILDER.md "Agent plug-ins").

``catalog`` lists the user's own agents, apps, databases, APIs, knowledge bases, channels and model keys: the canvas
draws its pickers from it, and the prompt-to-workflow drafter and the chat tools use it to turn names into ids. Every
query is by the signed-in user, so a step can never name something of another user's; service.check_agents and the run
itself check again.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User, Workflow, WorkspaceAgent

# Connectors shown under Databases on the canvas. A name match only: they run like any other connector.
_DATABASE = re.compile(
    r"postgres|mysql|mariadb|supabase|mongo|redis|snowflake|bigquery|redshift|databricks|sql|clickhouse|dynamo|firestore|"
    r"firebase|neon|planetscale|airtable|baserow|nocodb|elastic|pinecone|weaviate|qdrant|neo4j|cassandra|cockroach|database",
    re.I,
)


def is_database(name: str, slug: str = "") -> bool:
    return bool(_DATABASE.search(f"{name} {slug}"))


async def catalog(db: AsyncSession, user: User) -> dict[str, Any]:
    from app.api_connections.service import list_for as list_apis
    from app.channels import service as channels
    from app.routing.select import user_connectors
    from app.org_knowledge import service as knowledge

    agents = (await db.execute(
        select(WorkspaceAgent).where(WorkspaceAgent.user_id == user.id).order_by(WorkspaceAgent.created_at)
    )).scalars().all()  # fmt: skip
    conns = [c for c in await user_connectors(db, user.id) if c.slug != "computer"]
    linked = (await channels.overview(db, user))["channels"]
    workflows = (await db.execute(select(Workflow).where(Workflow.user_id == user.id).order_by(Workflow.created_at.desc()))).scalars().all()
    return {
        "agents": [{"id": str(a.id), "name": a.name, "title": a.title or "", "default": a.kind == "default"} for a in agents if not a.archived],
        "tools": [{"id": str(c.id), "slug": c.slug, "name": c.name, "database": is_database(c.name, c.slug)} for c in conns],
        "apis": [{"id": a.slug, "name": a.name, "database": is_database(a.name, a.slug)} for a in await list_apis(db, user)],
        "knowledge": [{"id": str(r.id), "name": r.name, "description": (r.description or "")[:200]}
                      for r, _ in await knowledge.visible(db, user) if r.enabled],
        "channels": [{"id": c["id"], "name": c["label"], "available": bool(c.get("enabled")), "linked": bool(c.get("links"))} for c in linked],
        "workflows": [{"id": str(w.id), "name": w.name} for w in workflows],
    }  # fmt: skip


def _norm(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def find(rows: list[dict], ref: Any) -> dict | None:
    """The row a name, slug or id means: exact first, then one that starts with or contains it if only one does."""
    want = _norm(ref)
    if not want:
        return None
    for r in rows:
        if want in {_norm(r.get("id")), _norm(r.get("slug")), _norm(r.get("name"))}:
            return r
    loose = [r for r in rows if want in _norm(r.get("name")) or (len(_norm(r.get("name"))) > 3 and _norm(r.get("name")) in want)]
    return loose[0] if len(loose) == 1 else None


class AppMissing(RuntimeError):
    """The app a step works in isn't connected."""


async def _marketplaces(db: AsyncSession, user: User) -> list[str]:
    """The user's connectors that reach many apps through one action (Composio, an MCP gateway)."""
    from app.models import ToolIndex
    from app.routing.retrieve import EXECUTE_TOOLS
    from app.routing.select import user_connectors

    conns = [c for c in await user_connectors(db, user.id) if c.server_key]
    keys = set((await db.execute(select(ToolIndex.server_key).where(
        ToolIndex.server_key.in_({c.server_key for c in conns}), ToolIndex.tool_name.in_(EXECUTE_TOOLS)
    ))).scalars())  # fmt: skip
    return [str(c.id) for c in conns if c.server_key in keys]


async def app_scope(db: AsyncSession, user: User, app: str, scope: dict | None = None) -> dict:
    """What a step that works in one app may use: that app's own connection, else the user's marketplaces, which may
    have it. Raises AppMissing when the user has neither."""
    scope = dict(scope or {})
    if scope.get("connectors") or scope.get("apis"):
        return scope  # chosen in the editor
    cat = await catalog(db, user)
    tool, api = find(cat["tools"], app), find(cat["apis"], app)
    if tool:
        return {**scope, "connectors": [tool["id"]], "apis": []}
    if api:
        return {**scope, "connectors": [], "apis": [api["id"]]}
    if markets := await _marketplaces(db, user):
        return {**scope, "connectors": markets, "apis": []}
    raise AppMissing(f"{app} isn't connected. Connect it under Connectors, or add it under API connections, then run this again.")


def _names(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [v for v in value.split(",")]
    return [str(v).strip() for v in value if str(v or "").strip()][:20] if isinstance(value, list) else []


def apply_names(step: dict, raw: dict, cat: dict) -> tuple[dict, list[str]]:
    """Put ``tools``, ``knowledge``, ``hand_over`` and ``model`` given by name onto a step. Returns it and what the user
    named but doesn't have, so the caller can say what to connect."""
    missing: list[str] = []
    out = dict(step)
    scope = dict(out.get("scope") or {})
    if "tools" in raw:
        conns, apis = [], []
        for name in _names(raw["tools"]):
            tool, api = find(cat["tools"], name), find(cat["apis"], name)
            if tool:
                conns.append(tool["id"])
            elif api:
                apis.append(api["id"])
            else:
                missing.append(name)
        # Narrow only when something matched: an empty list would leave the step with no tools at all.
        if conns or apis:
            scope["connectors"], scope["apis"] = conns, apis
    if "knowledge" in raw:
        found = []
        for name in _names(raw["knowledge"]):
            row = find(cat["knowledge"], name)
            if row:
                found.append(row["id"])
            else:
                missing.append(name)
        if found:
            scope["knowledge"] = found
    if scope:
        out["scope"] = scope
    if "hand_over" in raw:
        ids = []
        for name in _names(raw["hand_over"]):
            row = find(cat["agents"], name)
            if row:
                ids.append(row["id"])
            else:
                missing.append(f"an agent called {name}")
        if ids:
            out["handoff"] = ids
    if str(raw.get("model") or "").strip().lower() == "fast":
        out["model"] = {"use": "fast"}
    elif isinstance(raw.get("model"), dict):
        out["model"] = raw["model"]
    else:
        out.pop("model", None)
    return out, missing
