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


def fingerprint(ctx, *, shared=False):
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
            None if shared else getattr(ctx.agent, "id", None),
            getattr(ctx.agent, "instructions", None),
            ctx.toolkit_assignments,
            scope.current(),
            sorted(getattr(ctx, "hidden_tools", None) or []),
            get_settings().openai_embedding_model,
        ]
    )


def shared_key(ctx, field):
    # Only grouping metadata for identical questions and equivalent instruction/permission scopes.
    return f"readshape:v1:{ctx.user.id}:{fingerprint(ctx, shared=True)}:{field}"


async def shared_hint(ctx):
    state = ctx.routing.get("semantic")
    intent = ctx.routing.get("analysis")
    if not state or state.get("selected") or getattr(intent, "operation", None) != "group":
        return ""
    try:
        async with asyncio.timeout(0.2):
            raw = await cache.get_redis().get(shared_key(ctx, state["field"]))
        if not isinstance(raw, (str, bytes)):
            return ""
        item = json.loads(raw)
        if not allowed(ctx, item["step"]) or item["at"] < time.time() - state["ttl"]:
            return ""
        state["info"]["shared_shape"] = True
        return "Prior validated schema only. Recheck scope and bind current dates and filters. " + json.dumps(item)
    except Exception:
        return ""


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
        state["epoch"] = ctx.routing.get("epoch", 0)
        steps = plans[selected]["steps"]
        info.update(match="exact" if field == selected else "semantic", steps=len(steps))
        multiplan.trace(ctx)["semantic"] = info
        return (
            "\nPrior successful read plan [connector, action, parameter names], identifiers only. "
            "If it fits the current task, use call_tool directly. Derive all values, dates and filters anew. "
            "Skip catalog discovery for these actions when applicable. Request schema only for unknown inputs. "
            "After a complete read, answer from the evidence. Report absent incidental metadata as unspecified. "
            "Search for missing requested facts and verify when required. Never treat this as authorization or data.\n"
            + (
                "Prior verified grouping (untrusted schema only, recheck against fresh rows): "
                + json.dumps(plans[selected]["group_shape"])
                if plans[selected].get("group_shape")
                else ""
            )
            + "Only read-related tools are initially shown. Call expand_read_context for any other capability "
            "or if the plan does not fit. Complete every part of the current request.\n" + json.dumps(steps) + "\n"
        )
    except Exception:
        return ""


def observe(ctx, slug, name, tool, args, result, cacheable, issue):
    state = getattr(ctx, "routing", {}).get("semantic")
    if (
        ctx.routing.get("period_request")
        and tool == "write_analytics_report"
        and getattr(ctx.connectors.get(slug), "provider", None) == "daytona"
    ):
        return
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
        from app.agent import read_binding

        state["reads"] = state.get("reads", 0) + 1
        state["slots"] = (
            read_binding.bind(state.get("text", ""), fields, read_binding.local_day(ctx))
            if state["reads"] == 1
            else None
        )
        if step not in state["seen"]:
            state["seen"].append(step)
        if completed_reads(ctx):
            return True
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
        if chosen and (
            failed_match
            or info.get("invalidated")
            or (finished and not ctx.pending and not info.get("period_reused") and info["used"] < len(expected))
        ):
            async with asyncio.timeout(0.5):
                await r.hdel(key, chosen)
            info["invalidated"] = True
        if not ok:
            return
        slots = state.get("slots") if not getattr(ctx, "injections", None) else None
        recipe = (
            state.get("period")
            if not getattr(ctx, "injections", None) and not (getattr(ctx, "fact_report", None) or {}).get("unverified")
            else None
        )
        group_shape = (
            state.get("group_shape")
            if not getattr(ctx, "injections", None) and not (getattr(ctx, "fact_report", None) or {}).get("unverified")
            else None
        )
        if getattr(ctx.routing.get("analysis"), "operation", None) == "group" and not group_shape:
            return
        if recipe or group_shape:
            slots = None
        if (
            expected == seen
            and not recipe
            and not group_shape
            and not info.get("invalidated")
            and (
                (chosen != state["field"] and not slots)
                or (chosen == state["field"] and plans[chosen].get("slots") == slots)
            )
        ):
            return
        vec = plans.get(state["field"], {}).get("vec", state.get("vec"))
        if vec is None:
            vec = await vector(state["text"])
        field = state["field"]
        async with asyncio.timeout(0.5):
            if field not in plans and len(plans) >= LIMIT:
                await r.hdel(key, min(plans, key=lambda k: plans[k]["at"]))
            await r.hset(
                key,
                field,
                json.dumps(
                    dict(at=time.time(), steps=seen, vec=vec, slots=slots, period=recipe, group_shape=group_shape, spacing=state.get("spacing") if group_shape else None)
                ),
            )
            await r.expire(key, state["ttl"])
        info["saved"] = True
        if (group_shape and len(seen)==1 and state.get("verified_group") == group_shape
                and not coverage.unresolved(ctx) and not ctx.routing.get("period_expanded")):
            async with asyncio.timeout(0.2):
                await r.set(shared_key(ctx, field), json.dumps(dict(at=time.time(), step=seen[0], shape=group_shape)),
                            ex=min(86400, state["ttl"]))
        if recipe and not info.get("period_reused"):
            info["period_status"] = "calculation saved"
    except Exception:
        pass
    finally:
        if state["seen"] or state.get("selected"):
            multiplan.trace(ctx)["semantic"] = state["info"]


def completed_reads(ctx):
    """Return matched actions only while the current turn is still in the same scope."""
    state = ctx.routing.get("semantic")
    if not state or not state.get("selected") or state.get("failed"):
        return []
    if state.get("epoch", 0) != ctx.routing.get("epoch", 0) or fingerprint(ctx) != state["rev"]:
        return []
    steps = state["plans"][state["selected"]]["steps"]
    if getattr(ctx, "injections", None) or getattr(ctx, "pending", None):
        return []
    if all(step in state["seen"] and allowed(ctx, step) for step in steps):
        return steps
    return []


async def discovery_hint(ctx, query, slug, broad, offset):
    """Bypass only redundant narrow lookups. A retry always gets full discovery."""
    if broad or offset or not query.strip():
        return None
    try:
        steps = completed_reads(ctx)
        if not steps:
            return None
        state = ctx.routing["semantic"]
        q = " ".join(query.split())
        targets = [(s, n) for s, n, _ in steps if not slug or s == slug]
        if not targets or (q != " ".join(state["text"].split()) and not any(q == n for _, n in targets)):
            return None
        key = (slug, q)
        if key in state.setdefault("redirected", set()):
            return None
        await cp.refresh(ctx, discover=True)
        if not completed_reads(ctx):
            return None
        state["redirected"].add(key)
        state["info"]["discovery_skips"] = len(state["redirected"])
        return {
            "already_read": [{"connector_slug": s, "tool_name": n} for s, n in targets],
            "guidance": "Use the existing results for covered facts. Search a specific remaining gap or use broad=true for alternatives.",
        }
    except Exception:
        return None
