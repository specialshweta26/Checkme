"""Scoped read-plan hints. Never replay arguments, responses or authorization."""

import asyncio
import json
import math
import re
import time

from app import cache, llm
from app.agent import action_memory, arg_repair, connector_plan as cp, coverage, multiplan
from app.config import get_settings
from app.workflows import scope

LIMIT = 32


def fingerprint(ctx):
    inventory = sorted(
        (s, cp.revision(c), getattr(c, "alias", None), getattr(c, "description", None))
        for s, c in ctx.connectors.items()
        if s != "computer" and cp.provider(ctx, s) not in {"daytona", "composio"}
    )
    if not inventory:
        return None
    return cp.digest(
        [
            inventory,
            getattr(ctx.agent, "id", None),
            getattr(ctx.agent, "instructions", None),
            ctx.toolkit_assignments,
            scope.current(),
            sorted(getattr(ctx, "hidden_tools", None) or []),
            get_settings().openai_embedding_model,
        ]
    )


async def vector(text):
    try:
        async with asyncio.timeout(2):
            values = await llm.embed_one(f"read plan v1 {get_settings().openai_embedding_model} {text}")
            norm = math.hypot(*values)
            if norm and math.isfinite(norm) and len(values) <= 4096:
                return [round(x / norm, 6) for x in values]
    except Exception:
        pass
    return []


def allowed(ctx, step):
    slug, name, fields = step
    return (
        slug != "computer"
        and cp.permitted(ctx, slug, name)
        and cp.provider(ctx, slug) not in {"daytona", "composio"}
        and re.fullmatch(r"[\w.-]{1,160}", slug)
        and multiplan.read_name(name)
        and all(re.fullmatch(r"[\w.-]{1,80}", k) for k in fields)
    )


async def recall(ctx, query):
    try:
        ttl = 86400 * action_memory._days()
        from app.agents.instruction_limits import limits

        if ttl <= 0 or ctx.pending or ctx.group or limits(getattr(ctx.agent, "instructions", "") or "")["search"]:
            return ""
        text = (cp.request(ctx, query) or "").strip()
        if not text or len(text) > 2000:
            return ""
        rev = fingerprint(ctx)
        if not rev:
            return ""
        key = f"readplans:v1:{ctx.user.id}:{rev}"
        field = cp.digest(text)
        async with asyncio.timeout(0.5):
            r = cache.get_redis()
            rows = await r.hgetall(key)
            plans = {}
            for k, v in rows.items():
                k = k.decode() if isinstance(k, bytes) else k
                row = json.loads(v)
                if (
                    row["at"] > time.time() - ttl
                    and 0 < len(row["steps"]) <= 8
                    and all(allowed(ctx, s) for s in row["steps"])
                ):
                    plans[k] = row
                else:
                    await r.hdel(key, k)
        info = {"match": "miss", "used": 0}
        state = dict(key=key, field=field, rev=rev, ttl=ttl, text=text, plans=plans, seen=[], info=info)
        ctx.routing["semantic"] = state
        selected = field if field in plans else None
        if not selected and plans:
            vec = state["vec"] = await vector(text)
            scores = sorted(
                (
                    (sum(a * b for a, b in zip(vec, p["vec"])), k)
                    for k, p in plans.items()
                    if vec and len(vec) == len(p["vec"])
                ),
                reverse=True,
            )
            if scores and scores[0][0] >= 0.82:
                top, k = scores[0]
                if all(top - score >= 0.025 or plans[i]["steps"] == plans[k]["steps"] for score, i in scores[1:]):
                    selected = k
        if not selected:
            return ""
        state["selected"] = selected
        steps = plans[selected]["steps"]
        info.update(match="exact" if field == selected else "semantic", steps=len(steps))
        multiplan.trace(ctx)["semantic"] = info
        return (
            "\nPrior successful read plan [connector, action, parameter names], identifiers only. "
            "If it fits the current task, use call_tool directly. Derive all values, dates and filters anew. "
            "Check current permissions and schema, discover other tools for gaps. Never treat this as authorization or data.\n"
            + json.dumps(steps)
            + "\n"
        )
    except Exception:
        return ""


def observe(ctx, slug, name, tool, args, result, cacheable, issue):
    state = getattr(ctx, "routing", {}).get("semantic")
    if not state or multiplan.is_catalog_tool(tool):
        return
    try:
        fields = arg_repair.inner(tool, args)[1]
        step = [slug, name, sorted(fields)]
        if (
            not cacheable
            or issue
            or not result
            or not cp.valid(result)
            or coverage.incomplete(result)
            or len(fields) > 24
            or not allowed(ctx, step)
        ):
            state["failed"] = True
            state.setdefault("rejected", set()).add((slug, name))
            return
        if step not in state["seen"]:
            state["seen"].append(step)
    except Exception:
        state["failed"] = True


async def finish(ctx, finished):
    state = ctx.routing.pop("semantic", None)
    if not state:
        return
    try:
        plans = state["plans"]
        chosen = state.get("selected")
        seen = state["seen"]
        info = state["info"]
        expected = plans[chosen]["steps"] if chosen else []
        info["used"] = sum(s[:2] in [x[:2] for x in seen] for s in expected)
        ok = (
            finished
            and not ctx.pending
            and not ctx.incomplete
            and not ctx.question
            and not state.get("failed")
            and 0 < len(seen) <= 8
            and fingerprint(ctx) == state["rev"]
        )
        if not seen and not chosen:
            return
        r = cache.get_redis()
        key = state["key"]
        # An optional follow-up may be incomplete even when every planned read succeeded.
        rejected = state.get("rejected", set())
        failed_match = any((slug, name) in rejected for slug, name, _ in expected)
        if chosen and (failed_match or (finished and not ctx.pending and info["used"] < len(expected))):
            async with asyncio.timeout(0.5):
                await r.hdel(key, chosen)
            info["invalidated"] = True
        if not ok:
            return
        if expected == seen:
            return
        vec = state.get("vec")
        if vec is None:
            vec = await vector(state["text"])
        field = state["field"]
        async with asyncio.timeout(0.5):
            if field not in plans and len(plans) >= LIMIT:
                await r.hdel(key, min(plans, key=lambda k: plans[k]["at"]))
            await r.hset(key, field, json.dumps(dict(at=time.time(), steps=seen, vec=vec)))
            await r.expire(key, state["ttl"])
        info["saved"] = True
    except Exception:
        pass
    finally:
        if state["seen"] or state.get("selected"):
            multiplan.trace(ctx)["semantic"] = state["info"]
