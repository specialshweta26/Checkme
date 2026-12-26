"""Scoped catalog ranking and bounded, validated connector reads.

Predictions are observational. Only a successful real read can teach the ranking cache.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections import Counter
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta

import httpx
from redis.exceptions import RedisError

from app import costs, decisions
from app.agent import approval
from app.agents.service import agent_may_use_toolkit
from app.cache import get_redis
from app.routing.retrieve import is_catalog_tool, is_execute_tool

STEP = ContextVar("connector_instruction", default=None)
CATALOG = re.compile(
    r"(?:find|show|identify|recommend) (?:the )?(?:best )?read-only tool for ([\w -]{3,120})(?:\. return only the tool name)?[.?]?",
    re.IGNORECASE,
)
MAIL = re.compile(
    r"count up to ([1-9]|1\d|20) (?:recent )?(gmail and outlook|outlook and gmail|gmail|outlook) (?:inbox )?(?:messages|emails)(?:\. return only the number)?\.?",
    re.IGNORECASE,
)
WRITE = re.compile(
    r"\b(send|compose|email to|reply|forward|create|edit|modify|delete|remove|cancel|update|post|publish|invite|schedule|upload|write|book|move|archive|draft|add|connect|share)\b",
    re.IGNORECASE,
)


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


def key(uid, date):
    return f"connector:v1:{uid}:{date:%Y%m%d}"


async def record(ctx, provider="catalog", **values):
    uid = getattr(ctx.user, "id", None)
    await metric(uid, provider, **values)


async def charge(uid, usage):
    # Use the same token rates as the execution ledger, including cache reads/writes.
    if not isinstance(usage, dict) or type(usage.get("input_tokens")) != int:
        await metric(uid, "catalog", unpriced=1)
        return
    await metric(uid, "catalog", input_tokens=usage["input_tokens"], nano_usd=round(costs.decision_price(usage) * 1e9))


async def metric(uid, provider, **values):
    if not uid:
        return
    try:
        async with asyncio.timeout(0.25):
            p = get_redis().pipeline()
            k = key(uid, datetime.now(UTC))
            for field, value in values.items():
                p.hincrby(k, provider + "|" + field, int(value))
            p.expire(k, 91 * 86400)
            await p.execute()
    except (RedisError, TimeoutError, OSError, ValueError, RuntimeError):
        logging.getLogger(__name__).debug("Connector metrics or cache unavailable")


async def report(uid, days):
    try:
        async with asyncio.timeout(1):
            p = get_redis().pipeline()
            now = datetime.now(UTC)
            for i in range(days):
                p.hgetall(key(uid, now - timedelta(days=i)))
            rows = {}
            for day in await p.execute():
                for k, v in day.items():
                    name, field = k.decode().rsplit("|", 1)
                    rows.setdefault(name, Counter())[field] += int(v)
            return rows
    except (RedisError, TimeoutError, OSError, ValueError, RuntimeError):
        return None


def provider(ctx, slug):
    name = getattr(ctx.connectors.get(slug), "provider", None)
    return name if name in {"gmail", "outlook", "composio", "daytona", "github"} else "mcp"


def permitted(ctx, slug, name):
    if slug not in ctx.connectors:
        return False
    if provider(ctx, slug) == "composio":
        # Toolkits can have overlapping names. Never drop a restriction on the longer name.
        for tk in ctx.toolkit_assignments or {}:
            if (name.lower() + "_").startswith(tk.lower() + "_") and not agent_may_use_toolkit(
                getattr(ctx.agent, "id", None), tk, ctx.toolkit_assignments
            ):
                return False
    return True


def safe(row):
    name = row["tool_name"]
    return (
        row.get("read_only") is True
        and not row.get("destructive")
        and not is_catalog_tool(name)
        and not is_execute_tool(name)
        and approval.is_read_action(name)
    )


def terms(s):
    return {
        w.rstrip("s")
        for w in re.findall("[a-z0-9]+", s.lower())
        if len(w) > 2 and w not in {"the", "for", "from", "and", "with", "that", "please"}
    }


def score(row, q, tokens):
    name = row["tool_name"].lower()
    words = terms(name)
    description = terms(str(row.get("description", ""))[:500])
    value = (
        4 * len(tokens & words)
        + len(tokens & description)
        + 3 * len(tokens & terms(str(row.get("connector_name", ""))))
    )
    if name in q.split():
        value += 20
    if tokens & {"calendar", "event"} and "event" in words and "list" in words and "search" not in tokens:
        value += 4
    if tokens & {"finding", "find", "search"} and "search" in words:
        value += 4
    if tokens & {"recent", "list", "latest"} and "list" in words:
        value += 4
    if is_catalog_tool(name) or is_execute_tool(name):
        value -= 5
    if not WRITE.search(q):
        value += 4 if safe(row) else -4
    return value


def diverse(order, pool, scores, tokens, query):
    """Retain the best hit, then cover additional capabilities and relevant sources."""
    if not order:
        return []
    multi = bool(re.search(r"\b(and|both|compare|across|combine|versus|vs|each|all sources)\b|[,;]", query))
    budget = 12 if multi else 5
    chosen = [order[0]]
    names = {k: terms(k[1]) | terms(k[0]) | terms(str(pool[k].get("connector_name", ""))) for k in order}
    covered = names[order[0]].copy()
    from app.agent.multiplan import family
    sources = {(order[0][0],family(order[0][1]))}
    for k in order[1:]:
        if len(chosen) >= budget:
            break
        relevant = names[k] & tokens
        if not relevant or (not multi and scores[k] < scores[order[0]] - 6):
            continue
        if (k[0],family(k[1])) not in sources or relevant - covered:
            chosen.append(k)
            sources.add((k[0],family(k[1])))
            covered.update(names[k])
    for k in order:
        if len(chosen) >= budget:
            break
        if k not in chosen and (len(chosen) < 5 or scores[k] >= scores[order[0]] - 6):
            chosen.append(k)
    return chosen


ALSO_NOTE = (
    "Every other known read, in no order. The ones above are only a guess from matching words: choose by what a tool "
    "gives, which may be named differently from the user's words. get_tool_schema gives a tool's inputs."
)


async def also_available(ctx, pool, shown, limit=100):
    """Names of the reads a word-match ranking left out, so the model chooses the tool and not the ranking: the rest of
    this search, this turn's earlier searches, and actions that answered this user before."""
    from app.agent import action_memory, known_actions

    known = {k: str(v.get("description") or "") for k, v in pool.items() if approval.is_read_action(k[1]) and not v.get("destructive")}
    catalog = getattr(ctx, "gateway_args", None) or {}
    for k, info in catalog.items():
        if isinstance(k, tuple) and len(k) == 2 and isinstance(info, dict) and not str(k[0]).startswith("__"):
            known.setdefault(k, str(catalog.get(("__desc__", *k)) or ""))
    for k in await action_memory.known(ctx):
        known.setdefault(k, "")
    for conn in list(ctx.connectors.values()):
        for item in await known_actions.candidates(ctx, conn):
            known[(conn.slug, item["public_name"])] = known.get((conn.slug, item["public_name"])) or item["description"]
    out = []
    for (slug, name), text in known.items():
        if (slug, name) in shown or not permitted(ctx, slug, name) or not approval.is_read_action(name):
            continue
        if is_catalog_tool(name) or is_execute_tool(name):
            continue
        text = " ".join(text.split())[:90]
        out.append(f"{slug}: {name}" + (f" - {text}" if text else ""))
    return out[:limit]


async def shortlist(ctx, query, rows, *, broad=False, readonly=False, offset=0):
    from app.agent.deep import dumps_full

    costs.mark(catalog_searched=True)
    guides = []
    pool = {}
    for row in rows:
        slug = row.get("connector_slug", "")
        name = row.get("tool_name", "")
        if not permitted(ctx, slug, name):
            continue
        if not name:
            if not readonly and (row.get("still_searching") or not (provider(ctx, slug) == "composio" and ctx.toolkit_assignments)):
                guides.append(row)
            continue
        if readonly and not safe(row):
            continue
        pool.setdefault((slug, name), row)
    q = query.casefold().strip()
    goal = q if readonly else getattr(ctx,"query","") or q
    tokens = terms(q)
    scores = {k: score(v, q, tokens) for k,v in pool.items()}
    intent=getattr(ctx,"routing",{}).get("analysis")
    if getattr(intent,"operation",None)=="group":
        concept=terms(" ".join([intent.discovery,*intent.dimensions]))
        for k,v in pool.items():
            scores[k]=score(v,q,tokens)+3*len(concept & terms(k[1]))+len(concept & terms(str(v.get("description",""))))
    if intent:
        from app.agent import analytical_routes
        analytical_routes.rank(ctx,pool,scores,intent)
    from app.connectors.mcp_policy import aggregate_options
    controls = {k: aggregate_options(row.get("parameters") or
                ((getattr(ctx,"gateway_args",{}).get(k) or {}).get("schema"))) for k,row in pool.items()}
    if re.search(r"\b(total|aggregate|average|summary|breakdown|trend|compare|count|grouped)\b",goal,re.I):
        for k, available in controls.items():
            if available and scores[k] > 0 and safe(pool[k]):
                scores[k] += 2
    order = sorted(pool, key=scores.get, reverse=True)
    uid = getattr(ctx.user, "id", None)
    agent = getattr(ctx.agent, "id", None)
    scope = [(s, revision(c)) for s, c in sorted(ctx.connectors.items())]
    cache_key = "connector:rank:" + digest([uid, agent, scope, ctx.toolkit_assignments, q, sorted(pool), readonly])
    hit = False
    if uid and order and not broad and not WRITE.search(q) and not ctx.routing.get("fresh_read"):
        try:
            async with asyncio.timeout(0.2):
                cached = await get_redis().get(cache_key)
            if cached:
                choice = next((k for k in order if digest(k) == cached.decode() and safe(pool[k])), None)
                if choice and (not intent or scores[choice]>=scores[order[0]]):
                    order.remove(choice)
                    order.insert(0, choice)
                    hit = True
        except (RedisError, TimeoutError, OSError, ValueError, RuntimeError):
            logging.getLogger(__name__).debug("Connector metrics or cache unavailable")
    selected = order[offset : offset + 25] if broad else diverse(order, pool, scores, tokens, q)
    output = guides.copy()
    for i, k in enumerate(selected):
        item = dict(pool[k])
        if not broad:
            if i >= 2:
                item.pop("parameters", None)
            item["description"] = str(item.get("description", ""))[:220]
        if ctx.routing.get("capabilities",{}).get(k,{}).get("date_mismatch"):
            item["scope_note"]="Monthly granularity cannot isolate these dates. Prefer an exact range."
        if controls[k]:
            item["source_aggregation"] = controls[k]
        output.append(item)
    next_index = offset + len(selected) if broad else len(selected)
    if selected and len(order) > next_index:
        output[-1]["more_tools"] = len(order) - next_index
        output[-1]["expand_with"] = {"broad": True, "offset": next_index if broad else 0}
    if selected and not readonly:
        more = await also_available(ctx, pool, set(selected))
        if more:
            output[-1].update(also_available=more, also_available_note=ALSO_NOTE)
    from app.agent import multiplan
    candidates = [k for k in selected if safe(pool[k])]

    async def compared(pick):
        if readonly and selected:
            await record(ctx, catalog_compared=1, catalog_agreed=pick == selected[0])
        last = ctx.routing.get("last")
        if last and last[0] == cache_key:
            ctx.routing["last"] = (*last[:2], pick, last[3])

    multiplan.compare_later(ctx,q,pool,order,scores,broad=broad,hit=hit,readonly=readonly,done=compared)
    if broad:
        ctx.routing.pop("last", None)
    if not readonly and not broad:
        ctx.routing["last"] = (cache_key, set(candidates), None, selected[:1])
    await record(
        ctx,
        searches=1,
        expanded=broad,
        hits=hit,
        baseline_chars=len(dumps_full(rows)),
        shown_chars=len(dumps_full(output)),
        candidates=len(order),
        shown=len(selected),
    )
    return output


def valid(result):
    return isinstance(result, (dict, list)) and (
        isinstance(result, list)
        or (
            bool(result)
            and not any(
                result.get(k)
                for k in (
                    "error",
                    "errors",
                    "isError",
                    "is_error",
                    "partial",
                    "too_large",
                    "pending",
                    "needs_approval",
                    "confirmation",
                    "blocked",
                    "truncated",
                    "big_table",
                )
            )
            and result.get("success") is not False
            and result.get("ok") is not False
            and str(result.get("status", "")).lower()
            not in {"failed", "error", "blocked", "incomplete", "pending", "denied"}
            and not str(result.get("status", "")).startswith(("4", "5"))
        )
    )


async def completed(ctx, slug, name, result):
    current = costs.CURRENT.get()
    if current and "user_id" in current:
        current["usage"].setdefault("connector_providers", {})[provider(ctx, slug)] = True
    ok = valid(result)
    if ok:
        from app.agent import multiplan
        multiplan.observe(ctx,slug,name)
    await record(ctx, provider(ctx, slug), calls=1, invalid=not ok)
    last = ctx.routing.get("last")
    pair = (slug, name)
    if not ok or not last or pair not in last[1] or ctx.pending:
        return
    cache_key, _, predicted, first = ctx.routing.pop("last")
    await record(ctx, matched=1, first=pair in first, compared=predicted is not None, agreed=predicted == pair)
    if getattr(ctx.user, "id", None):
        try:
            async with asyncio.timeout(0.2):
                await get_redis().set(cache_key, digest(pair), ex=600)
        except (RedisError, TimeoutError, OSError, ValueError, RuntimeError):
            logging.getLogger(__name__).debug("Connector metrics or cache unavailable")


async def invoke_read(ctx, conn, name, args, invoke):
    """One retry for transport failures on known built-in reads only."""
    try:
        return await invoke()
    except (httpx.ConnectError, httpx.ReadTimeout, httpx.ConnectTimeout):
        if (
            getattr(conn, "kind", "") != "builtin"
            or conn.provider not in {"gmail", "outlook"}
            or name not in {"list_messages", "search_messages", "list_events", "search_events"}
        ):
            raise
        await record(ctx, conn.provider, retries=1)
        await asyncio.sleep(0.15)
        return await invoke()


def request(ctx, query):
    from app.execution import MANUAL, SCHEDULE

    if ctx.job:
        meta = getattr(ctx.job, "meta", None) or {}
        if not getattr(ctx.job, "kind", None) or meta.get("client") == "desktop":
            return ""
        if any(meta.get(k) for k in ("history", "next_query", "confirmations", "pending", "question")):
            return ""
        if ctx.job.kind == "scheduled":
            return (ctx.job.prompt or "").removeprefix(SCHEDULE)
        if ctx.job.kind == "event" and meta.get("verified_connector_action"):
            return meta.get("planner_action") or ""
        return ""
    instruction = STEP.get()
    if instruction is not None:
        return instruction
    return "" if ctx.untrusted_seen else query.removeprefix(MANUAL)


async def direct(ctx, query):
    from app.agent import deep
    from app.agents.instruction_limits import limits
    from app.desktop.client import prefer_local

    if prefer_local() or ctx.confirmations or ctx.group or ctx.teammate_depth or ctx.pending:
        return None
    text = request(ctx, query).strip()
    catalog = CATALOG.fullmatch(text)
    mail = MAIL.fullmatch(text)
    explicit = text.startswith("Aggregate connector reads: ")
    if not (catalog or mail or explicit) or limits(str(getattr(ctx.agent, "instructions", "") or ""))["search"]:
        return None
    await refresh(ctx, discover=True)
    if explicit:
        request_data = json.loads(text.split(": ", 1)[1])
        if not isinstance(request_data, dict) or set(request_data) != {"reads", "operation"}:
            raise ValueError("Specify reads and operation")
        answer = str((await aggregate(ctx, request_data["reads"], request_data["operation"]))["value"])
        used = ctx.used_tools
        path = "connector aggregate"
    elif catalog:
        q = catalog[1].strip()
        rows = await shortlist(ctx, q, await deep.search_user_tools(ctx, q), readonly=True)
        if not rows or not (terms(q) & (terms(rows[0]["tool_name"]) | terms(str(rows[0].get("description", ""))))):
            return None
        answer = rows[0]["tool_name"]
        if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,150}", answer):
            return None
        used = ["search_tools"]
        path = "connector catalog"
    else:
        limit = int(mail[1])
        chosen = []
        for p in mail[2].lower().split(" and "):
            matches = [
                s
                for s, c in ctx.connectors.items()
                if c.provider == p and c.kind == "builtin" and getattr(c, "health", "") != "auth_expired"
            ]
            if len(matches) != 1:
                return None
            chosen.append(matches[0])

        async def count(slug):
            data = await deep.call_user_tool(ctx, slug, "list_messages", {"limit": limit, "folder": "inbox"})
            if valid(data):
                data = next(
                    (
                        item["data"]
                        for item in reversed(ctx.results)
                        if item["connector_slug"] == slug and item["tool_name"] == "list_messages"
                    ),
                    data,
                )
            if (
                not valid(data)
                or not isinstance(data, dict)
                or not isinstance(data.get("messages"), list)
                or ctx.pending
            ):
                raise ValueError("Incomplete connector result")
            return min(limit, len(data["messages"]))

        counts = await asyncio.gather(*(count(s) for s in chosen), return_exceptions=True)
        if any(isinstance(n, BaseException) for n in counts):
            costs.mark(failed=True)
            raise ValueError("Could not verify every connector response. No combined count was produced.")
        answer = str(sum(counts))
        used = ctx.used_tools
        path = "connector aggregate"
    from app.agent import multiplan
    multiplan.trace(ctx,"deterministic read")
    costs.mark(path=path)
    await record(ctx, direct=1)
    return {
        "text": answer,
        "used_tools": used,
        "execution_plan": path,
        "pending_confirms": [],
        "attachments": [],
        "jobs_started": [],
    }


async def aggregate(ctx, reads, operation):
    """Preflight the complete batch and combine verified returned rows."""
    from app.agent import deep
    from app.execution import reduce_json

    if (
        not isinstance(reads, list)
        or not 1 <= len(reads) <= 4
        or operation not in ("count", "sum", "average", "min", "max")
    ):
        raise ValueError("Choose one to four reads and a supported operation")
    await refresh(ctx)
    batch = {}
    for r in reads:
        if not isinstance(r, dict) or set(r) - {"connector_slug", "tool_name", "args", "field"}:
            raise ValueError("Unexpected read fields")
        slug, name, field = (r.get(k) for k in ("connector_slug", "tool_name", "field"))
        args = r.get("args", {})
        if (
            not all(isinstance(v, str) and v for v in (slug, name, field))
            or not isinstance(args, dict)
            or not re.fullmatch(r"[\w-]+(?:\.[\w-]+){0,10}", field)
            or (slug, name) in batch
            or not permitted(ctx, slug, name)
            or not approval.is_read_action(name)
            or is_execute_tool(name)
            or is_catalog_tool(name)
            or deep._wrapped_args(args)
        ):
            raise ValueError("Choose a distinct authorized read tool for each source")
        conn = ctx.connectors[slug]
        if (
            conn.kind == "builtin"
            and conn.provider in ("gmail", "outlook")
            and name in ("list_messages", "search_messages", "list_events", "search_events")
        ):
            spec = deep._builtin_mail_spec(conn, name)
            schema = spec["parameters"]
        elif conn.kind == "mcp" and conn.provider == "mcp" and ctx.db is not None:
            hits = await deep.load_named(ctx.db, [conn], {(slug, name)})
            if (
                len(hits) != 1
                or not hits[0].read_only
                or hits[0].destructive
                or hits[0].slug != slug
                or hits[0].tool_name != name
            ):
                raise ValueError("The connector has not verified this read")
            schema = hits[0].schema
        else:
            raise ValueError("Unsupported connector read")
        if (
            not isinstance(schema, dict)
            or not set(args) <= set(schema.get("properties") or {})
            or not set(schema.get("required") or []) <= set(args)
        ):
            raise ValueError("Check read arguments with get_tool_schema")
        for key, value in args.items():
            rules = schema["properties"][key]
            if not isinstance(rules, dict):
                raise TypeError("Unsupported parameter schema")
            types = {
                "integer": (int,),
                "number": (float, int),
                "boolean": (bool,),
                "string": (str,),
                "array": (list,),
                "object": (dict,),
            }
            if rules.get("type") and type(value) not in types.get(str(rules["type"]), ()):
                raise ValueError("Wrong parameter type")
            if "enum" in rules and value not in rules["enum"]:
                raise ValueError("Invalid parameter value")
            if type(value) in (int, float) and not rules.get("minimum", value) <= value <= rules.get("maximum", value):
                raise ValueError("Out of range")
        fixed, wrong = deep.check_schema_args(schema, name, args)
        if wrong or fixed != args:
            raise ValueError("Check read parameters")
        batch[(slug, name)] = (args, field)

    from app.agent.coverage import incomplete

    async def one(slug, name, args, field):
        start = len(ctx.results)
        payload = await deep.call_user_tool(ctx, slug, name, args)
        if not valid(payload) or ctx.pending:
            raise ValueError
        raw = next(
            item["data"] for item in ctx.results[start:] if item["connector_slug"] == slug and item["tool_name"] == name
        )
        if (
            not valid(raw)
            or incomplete(raw)
            or not isinstance(raw, dict)
            or any(raw.get(k) for k in ("next_page_token", "has_more", "next_cursor", "next", "truncated"))
        ):
            raise ValueError
        keys = field.split(".")
        values = raw
        for k in keys:
            values = [item[k] for item in values] if isinstance(values, list) else values[k]
        if not isinstance(values, list) or len(values) > 25000:
            raise ValueError
        return values

    parts = await asyncio.gather(*(one(s, name, *v) for (s, name), v in batch.items()), return_exceptions=True)
    if any(not isinstance(p, list) for p in parts):
        raise ValueError("Incomplete or paginated results. No aggregate was calculated.")
    values = [n for p in parts for n in p]
    return {
        "value": reduce_json({"rows": values}, operation, "rows"),
        "rows": len(values),
        "sources": len({s for s, _ in batch}),
    }


def revision(conn):
    return digest(
        [
            getattr(conn, field, None)
            for field in ("id", "provider", "account_id", "server_key", "server_url", "credentials_enc", "auth_type", "last_synced_at", "health", "enabled")
        ]
    )


async def refresh(ctx, *, discover=False):
    """Reconcile the authorized inventory. A pending call cannot silently switch accounts."""
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.agents.service import (
        filter_connectors,
        is_shared_computer,
        toolkit_assignment_map,
    )
    from app.models import AgentConnector, Connector
    from app.workflows import scope

    if not isinstance(getattr(ctx.db, "wrapped", ctx.db), AsyncSession):
        return
    async with ctx.routing.setdefault("inventory_lock", asyncio.Lock()):
        before = {slug: revision(conn) for slug, conn in ctx.connectors.items()}
        query = (
            select(Connector, AgentConnector.agent_id)
            .outerjoin(AgentConnector, AgentConnector.connector_id == Connector.id)
            .where(
                Connector.user_id == ctx.user.id, Connector.enabled.is_(True), Connector.health.in_(("ok", "pending"))
            )
            .execution_options(populate_existing=True)
        )
        assignments = {}
        inventory = {}
        for conn, aid in (await ctx.db.execute(query)).all():
            inventory[conn.slug] = conn
            if aid:
                assignments.setdefault(str(conn.id), []).append(str(aid))
        allowed = filter_connectors(list(inventory.values()), getattr(ctx.agent, "id", None), [], assignments)
        current = {c.slug: c for c in scope.filter_connectors(allowed) if not is_shared_computer(c)}
        current.update({s: c for s, c in ctx.connectors.items() if is_shared_computer(c)})
        after = {s: revision(c) for s, c in current.items()}
        changed = {s for s in set(before) | set(after) if before.get(s) != after.get(s)}
        retired = ctx.routing.setdefault("retired", set())
        retired.update(changed & set(before))
        if discover:
            retired.difference_update(current)
        if any(c.provider == "composio" for c in current.values()):
            tools = await toolkit_assignment_map(ctx.db, ctx.user)
            if tools != ctx.toolkit_assignments:
                changed.update(s for s, c in current.items() if c.provider == "composio")
                ctx.toolkit_assignments = tools
        if changed:
            ctx.routing["epoch"]=ctx.routing.get("epoch",0)+1
            ctx.gateway_args.clear()
            ctx.gateway_surface.clear()
            ctx.routing.pop("last", None)
        ctx.connectors = {s: c for s, c in current.items() if s not in retired and (discover or s in before)}
