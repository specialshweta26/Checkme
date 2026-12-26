"""Short-lived, scope-bound index of gateway read metadata. No data, filters or grants."""

import asyncio
import json
import logging
import re
import time

from app import cache
from app.agent import connector_plan as cp
from app.agent import multiplan
from app.config import get_settings
from app.workflows import scope

log = logging.getLogger(__name__)
MAX_BYTES = 48000


def subject(action):
    """The words of an action's name after its verb: "srv__get_shipments" is about shipments."""
    return re.findall(r"[^\W\d_]+", action.split("__")[-1].lower())[1:]


def identity(ctx, conn, query):
    uid = getattr(ctx.user, "id", None)
    if (
        not uid
        or not getattr(conn, "id", None)
        or getattr(ctx, "call_impl", None)
        or cp.provider(ctx, conn.slug) != "mcp"
    ):
        return None
    if ctx.connectors.get(conn.slug) is not conn or getattr(conn, "user_id", uid) != uid:
        return None
    return "gateway-meta:v1:" + cp.digest(
        [
            uid,
            getattr(ctx.agent, "id", None),
            getattr(ctx.agent, "instructions", None),
            ctx.toolkit_assignments,
            scope.current(),
            conn.slug,
            cp.revision(conn),
            query,
        ]
    )


def candidate(ctx, row):
    return (
        not row.get("destructive")
        and multiplan.read_name(row["tool_name"])
        and cp.permitted(ctx, row["connector_slug"], row["tool_name"])
    )


async def lookup(ctx, conn, query, fetch):
    ttl = min(900, int(get_settings().catalog_cache_s or 0))
    key = identity(ctx, conn, query) if ttl > 0 else None
    if not key or ctx.routing.get("catalog_failed"):
        return await fetch()
    from app.agent import catalog_sync

    await catalog_sync.observe(ctx, conn, query)
    try:
        async with asyncio.timeout(0.2):
            raw = await cache.get_redis().get(key)
        if raw:
            saved = json.loads(raw)
            rows = saved["rows"]
            if (
                saved["until"] > time.time()
                and key == identity(ctx, conn, query)
                and rows
                and all(r["connector_slug"] == conn.slug and candidate(ctx, r) for r in rows)
            ):
                for row in rows:
                    name = row["tool_name"]
                    # Cached descriptions are hints only. Never pre-authorize from an old catalog.
                    ctx.gateway_args.setdefault(
                        (conn.slug, name),
                        dict(
                            fields=row["arguments"],
                            required=row["required"],
                            schema=row.get("schema", {}),
                            read_only=False,
                        ),
                    )
                    ctx.gateway_args.setdefault(("__seen__", conn.slug), set()).add(name)
                    ctx.gateway_args.setdefault(("__desc__", conn.slug, name), row["description"])
                ctx.routing.setdefault("catalog_hits", {})[key] = rows
                log.info(
                    "gateway metadata index hit actions=%d background=%s", len(rows), bool(saved.get("background"))
                )
                return rows
    except Exception:
        log.debug("Metadata unavailable, searching live")
    rows = await fetch()
    if rows and key == identity(ctx, conn, query):
        ctx.routing.setdefault("catalog_sync", {})[key] = (conn, query, rows, time.time() + ttl)
    return rows


async def finish(ctx):
    """Commit after schema resolution. Never extend a hit's TTL or save tool responses."""
    if ctx.injections or ctx.pending:
        return
    for key, (conn, query, rows, until) in list(ctx.routing.get("catalog_sync", {}).items())[:8]:
        try:
            if key != identity(ctx, conn, query) or ctx.routing.get("catalog_failed"):
                continue
            saved = []
            for row in rows[:24]:
                if not candidate(ctx, row):
                    continue
                name = row["tool_name"]
                info = ctx.gateway_args.get((conn.slug, name)) or {}
                schema = info.get("schema") or row.get("schema") or {}
                fields = info.get("fields") or row.get("arguments") or list(schema.get("properties", {}))
                if not fields:
                    from app.agent import arg_repair, deep

                    for rec in ctx.results:
                        if (
                            rec.get("analytics_read")
                            and rec.get("connector_slug") == conn.slug
                            and rec.get("period_revision") == cp.revision(conn)
                            and deep._action_of(rec["tool_name"], rec["args"]) == name
                        ):
                            fields = list(arg_repair.inner(rec["tool_name"], rec["args"])[1])[:40]
                            break
                item = dict(
                    connector_slug=conn.slug,
                    connector_name=row.get("connector_name", ""),
                    tool_name=name,
                    description=row.get("description", "")[:800],
                    arguments=fields,
                    required=info.get("required") or row.get("required") or [],
                    read_only=False,
                    destructive=False,
                )
                if schema:
                    if len(json.dumps(schema)) <= 12000:
                        item["schema"] = schema
                    elif schema.get("properties"):
                        # Keep the parameter names even if a large schema must be fetched on demand.
                        item["arguments"] = list(schema["properties"])[:80]
                if len(json.dumps([*saved, item])) <= MAX_BYTES:
                    saved.append(item)
            left = int(until - time.time())
            if saved and left > 0:
                async with asyncio.timeout(0.3):
                    await cache.get_redis().set(
                        key,
                        json.dumps(dict(until=until, rows=saved, background=bool(ctx.routing.get("background_sync")))),
                        ex=left,
                    )
                log.info("gateway metadata index synced actions=%d", len(saved))
        except Exception:
            log.debug("Optional gateway metadata sync skipped")


async def invalidate(ctx):
    ctx.routing["catalog_failed"] = True
    hits = ctx.routing.pop("catalog_hits", {})
    for rows in hits.values():
        for r in rows:
            ctx.gateway_args.pop((r["connector_slug"], r["tool_name"]), None)
    if hits:
        try:
            async with asyncio.timeout(0.3):
                await cache.get_redis().delete(*hits)
        except Exception:
            log.debug("Metadata expiry deferred to TTL")
