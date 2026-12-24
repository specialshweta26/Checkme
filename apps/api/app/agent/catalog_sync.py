"""Bounded MCP metadata maintenance. Only search and describe gateway tools."""

import asyncio
import logging
import time

from sqlalchemy import select

from app import cache
from app.agent import action_memory, coverage, multiplan
from app.agent import catalog_index as index
from app.agent import connector_plan as cp
from app.agents import service
from app.agents.instruction_limits import limits
from app.config import get_settings
from app.models import AgentConnector, Connector, User, WorkspaceAgent

log = logging.getLogger(__name__)
SEED = "analytics metrics summary date range"
PAGE = 32


def prefix(conn):
    return "gateway-sync:v2:" + cp.digest([conn.user_id, conn.slug, cp.revision(conn)])


def capability(text):
    # Accept only the same capability vocabulary as the interactive planner.
    words = text.lower().removesuffix(" summary date range").removesuffix(" grouped detail exact date range").split()
    return bool(
        words
        and len(words) <= 8
        and all(multiplan.ANALYTICS.fullmatch(w) or multiplan.MAIL.fullmatch(w) for w in words)
    )


async def observe(conn, text):
    if not capability(text) or not getattr(conn, "user_id", None):
        return
    try:
        async with asyncio.timeout(0.2):
            key = prefix(conn) + ":demand"
            pipe = cache.get_redis().pipeline()
            pipe.zadd(key, {text: time.time()})
            pipe.zremrangebyrank(key, 0, -9)
            pipe.expire(key, 86400)
            await pipe.execute()
    except Exception:  # noqa: BLE001 - optional telemetry must not block a live read
        log.debug("Catalog demand hint unavailable")


def interests(slug, names):
    # Read field names only. No previous queries, values or customer data.
    terms = []
    for field in names:
        name = field.decode() if isinstance(field, bytes) else field
        source, _, action = name.partition(action_memory._SEP)
        if source == slug and multiplan.read_name(action):
            terms.extend(multiplan.ANALYTICS.findall(action.lower().replace("_", " ")))
    return [word + " summary date range" for word in sorted(set(terms), key=lambda t: (-terms.count(t), t))]


async def populate(ctx, conn, query):
    from app.agent import deep, injection

    rows = await deep._expand_gateway_catalog(ctx, conn, query)
    rows = [r for r in rows if index.candidate(ctx, r)]
    if not rows or injection.scan(rows):
        return []
    recent = ctx.routing.get("known_catalog_actions", set())

    def priority(row):
        name = row["tool_name"]
        relevance = cp.score(row, query, cp.terms(query)) + coverage.rank(query, name, row.get("description"))
        return relevance + (8 if name in recent and cp.terms(query) & cp.terms(name) else 0)

    rows.sort(key=priority, reverse=True)

    async def describe(row):
        if not (row.get("schema") or {}).get("properties"):
            meta = await deep.get_user_tool_schema(ctx, conn.slug, row["tool_name"])
            if (
                isinstance(meta, dict)
                and meta.get("tool_name") == row["tool_name"]
                and not meta.get("error")
                and not meta.get("destructive")
                and (meta.get("parameters") or {}).get("properties")
            ):
                row["schema"] = meta["parameters"]

    selected = rows[:3]
    for row in rows[3:]:
        if row["tool_name"] in recent and len(selected) < 5:
            selected.append(row)
    for i in range(0, len(selected), 3):
        await asyncio.gather(*(describe(row) for row in selected[i : i + 3]), return_exceptions=True)
    log.info(
        "background catalog checked schemas=%d available=%d",
        len(selected),
        sum(bool(r.get("schema")) for r in selected),
    )
    return rows


async def refresh_one(factory, cid, ttl):
    from app.agent import deep
    from app.connectors.mcp_client import turn_sessions

    redis = cache.get_redis()
    async with factory() as db:
        conn = await db.get(Connector, cid)
        if (
            not conn
            or conn.provider != "mcp"
            or not conn.enabled
            or conn.health != "ok"
            or conn.kind != "mcp"
            or not conn.server_url
        ):
            return
        user = await db.get(User, conn.user_id)
        if not user or user.suspended_at:
            return
        version = cp.revision(conn)
        base = prefix(conn)
        agents = list(
            (
                await db.scalars(
                    select(WorkspaceAgent)
                    .where(WorkspaceAgent.user_id == user.id, WorkspaceAgent.archived.is_(False))
                    .order_by(WorkspaceAgent.kind.desc())
                )
            ).all()
        )
        assigned = set(
            (await db.scalars(select(AgentConnector.agent_id).where(AgentConnector.connector_id == cid))).all()
        )
        allowed = [a for a in agents if (not assigned or a.id in assigned) and not limits(a.instructions)["search"]]
        if not allowed and (agents or assigned):
            return
        targets = allowed or [None]
        ctx = deep.RunContext(
            db=db,
            user=user,
            connectors={conn.slug: conn},
            agent=targets[0],
            toolkit_assignments=await service.toolkit_assignment_map(db, user),
        )
        ctx.routing.update(fresh_read=True, background_sync=True)
        surface = await deep._load_gateway_surface(ctx, conn)
        if not surface.get("search") or not surface.get("execute"):
            await redis.set(base + ":due", "native", ex=ttl)
            return
        await db.commit()
        demand = [q.decode() if isinstance(q, bytes) else q for q in await redis.zrevrange(base + ":demand", 0, 7)]
        queries = [q for q in demand if capability(q)]
        if action_memory._days() > 0:
            names = await redis.hkeys(action_memory._key(user.id))
            queries.extend(interests(conn.slug, names))
            fields = [n.decode() if isinstance(n, bytes) else n for n in names]
            ctx.routing["known_catalog_actions"] = {
                n.partition(action_memory._SEP)[2] for n in fields if n.startswith(conn.slug + action_memory._SEP)
            }
        queries = list(dict.fromkeys(queries))[:3] or [SEED]
        log.info("background catalog checking capabilities=%d", len(queries))
        successes = 0
        async with turn_sessions():
            for q in queries:
                rows = await populate(ctx, conn, q)
                if not rows:
                    continue
                await db.refresh(conn)
                if cp.revision(conn) != version:
                    return
                await db.commit()
                for agent in targets:
                    ctx.agent = agent
                    key = index.identity(ctx, conn, q)
                    if not key:
                        continue
                    ctx.routing["catalog_sync"] = {key: (conn, q, rows, time.time() + ttl)}
                    await index.finish(ctx)
                    if await redis.exists(key):
                        successes += 1
                if q == SEED:
                    # Newly connected gateways have no demand history yet.
                    names = [conn.slug + action_memory._SEP + r["tool_name"] for r in rows]
                    queries.extend(interests(conn.slug, names)[:2])
        if not successes:
            log.info("background catalog no eligible metadata")
        if successes:
            await redis.set(base + ":due", "ready", ex=max(1, int(0.65 * ttl)))
            log.info("background catalog ready entries=%d", successes)


async def sweep(factory, cursor=None):
    ttl = min(900, int(get_settings().catalog_cache_s or 0))
    if ttl < 60:
        return None
    redis = cache.get_redis()
    async with factory() as db:
        stmt = select(Connector).where(
            Connector.enabled.is_(True), Connector.health == "ok", Connector.kind == "mcp", Connector.provider == "mcp"
        )
        if cursor:
            stmt = stmt.where(Connector.id > cursor)
        rows = (await db.scalars(stmt.order_by(Connector.id).limit(PAGE))).all()
        keys = [(c.id, prefix(c)) for c in rows]
    if not keys:
        return None
    due = await redis.mget([base + ":due" for _, base in keys])
    for (cid, base), busy in zip(keys, due):
        if busy or not await redis.set(base + ":due", "lease", ex=100, nx=True):
            continue
        try:
            async with asyncio.timeout(90):
                await refresh_one(factory, cid, ttl)
        except Exception as exc:  # noqa: BLE001 - isolate failures in optional background work
            log.warning("Metadata refresh deferred: %s", type(exc).__name__)
        return cid
    return keys[-1][0] if len(keys) == PAGE else None


async def worker():
    from app.db import SessionLocal

    cursor = None
    while True:
        await asyncio.sleep(3 if cursor else 15)
        try:
            cursor = await sweep(SessionLocal, cursor)
        except Exception as exc:  # noqa: BLE001 - isolate failures in optional background work
            log.warning("Metadata sweep deferred: %s", type(exc).__name__)
            cursor = None
