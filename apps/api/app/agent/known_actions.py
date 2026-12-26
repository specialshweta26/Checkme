"""What each source's catalog says about its own actions, kept a day per person and connection.

A gateway lists its actions only through a search, and one question used to search it ten times or more: for each
wording, and again for each action's parameters. Under load every search took 5 to 10 seconds. Only what the source
itself published is kept (names, descriptions, parameters it lists), never something learned from a call."""

from __future__ import annotations

import json
import logging
import time

from app import cache

log = logging.getLogger(__name__)
KEEP_S = 86400
MAX_ENTRY = 9000
RUNS = "\x1fresolve"  # this gateway's resolve answers a request instead of describing the action


def _key(ctx, conn) -> str | None:
    from app.agent.connector_plan import digest, provider, revision

    user = getattr(ctx.user, "id", None)
    if not user or not getattr(conn, "id", None) or ctx.call_impl is not None or ctx.connectors.get(conn.slug) is not conn:
        return None
    if provider(ctx, conn.slug) != "mcp" or getattr(conn, "user_id", user) != user:
        return None
    return "gateway-actions:v1:" + digest([user, conn.id, revision(conn)])


async def load(ctx, conn) -> dict[str, dict]:
    """{action: its catalog entry}, read once per turn; empty when nothing is known."""
    key = _key(ctx, conn)
    if key is None or ctx.routing.get("catalog_failed"):
        return {}
    held = ctx.routing.setdefault("known_actions", {})
    if key not in held:
        held[key] = {}
        try:
            for name, raw in (await cache.get_redis().hgetall(key)).items():
                name, entry = name.decode() if isinstance(name, bytes) else name, json.loads(raw)
                if entry.get("until", 0) > time.time():
                    held[key][name] = entry
        except Exception:  # noqa: BLE001 - a shortcut only: without it the catalog is searched
            log.debug("Known actions unavailable")
    return held[key]


async def save(ctx, conn, items: list[dict]) -> None:
    """Keep what a catalog search just returned (``shape.slim_search`` candidates)."""
    key = _key(ctx, conn)
    if key is None:
        return
    fresh = {}
    for item in items:
        name = str(item.get("public_name") or "")
        entry = {"description": str(item.get("description") or "")[:800], "arguments": list(item.get("arguments") or []),
                 "required": list(item.get("required") or []), "schema": item.get("schema") or {},
                 "read_only": bool(item.get("read_only")), "until": time.time() + KEEP_S}  # fmt: skip
        if name and len(json.dumps(entry, default=str)) <= MAX_ENTRY:
            fresh[name] = entry
    await _write(ctx, conn, key, fresh)


async def _write(ctx, conn, key: str, fresh: dict) -> None:
    if not fresh:
        return
    (await load(ctx, conn)).update(fresh)
    try:
        redis = cache.get_redis()
        await redis.hset(key, mapping={n: json.dumps(e, default=str) for n, e in fresh.items()})
        await redis.expire(key, KEEP_S)
    except Exception:  # noqa: BLE001
        log.debug("Known actions not saved")


async def resolve_runs(ctx, conn) -> bool:
    return RUNS in await load(ctx, conn)


async def note_resolve_runs(ctx, conn) -> None:
    key = _key(ctx, conn)
    if key:
        await _write(ctx, conn, key, {RUNS: {"until": time.time() + KEEP_S}})


async def candidates(ctx, conn) -> list[dict]:
    """Every known action in the shape a catalog search returns."""
    return [{"public_name": n, **{k: v for k, v in e.items() if k != "until"}, "score": None}
            for n, e in (await load(ctx, conn)).items() if n != RUNS]


async def describe(ctx, conn, name: str) -> dict | None:
    """The catalog's entry for one action, put where this turn's searches keep theirs. An action marked read-only by its
    source is looked up live: a kept mark never grants permission."""
    entry = (await load(ctx, conn)).get(name)
    if entry is None or name == RUNS or entry.get("read_only"):
        return None
    if entry.get("description"):
        ctx.gateway_args.setdefault(("__desc__", conn.slug, name), entry["description"])
    ctx.gateway_args.setdefault(("__seen__", conn.slug), set()).add(name)
    fields = entry.get("arguments")
    ctx.gateway_args.setdefault((conn.slug, name), {"fields": fields, "required": entry.get("required") or [], "read_only": False,
                                                   "schema": entry.get("schema") or {}} if fields else None)  # fmt: skip
    return entry
