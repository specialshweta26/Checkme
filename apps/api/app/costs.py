"""Per-execution metering, independent of daily billing and agent budget counters."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.config import get_settings
from app.models import ProcessingCost

CURRENT: ContextVar[dict | None] = ContextVar("processing_cost", default=None)
FEATURES = ("chat", "scheduled", "event", "inbox", "workflow")
RATES = {
    "gpt-4.1-mini": [0.4,1.6,0.1],
    "text-embedding-3-small": [0.02, 0, 0.02],
    "gpt-6-luna": [0.10, 0.50, 0.01],
    "gpt-5.4-nano": [0.20, 1.25, 0.02],
}


def begin(uid, feature, group):
    record = CURRENT.get()
    if record is not None and uid and feature in FEATURES:
        record.update(user_id=uid, feature=feature, cohort=hashlib.sha256(str(group).encode()).hexdigest())


def mark(**fields):
    record = CURRENT.get()
    if record is not None and "user_id" in record:
        record["usage"].update(fields)


def mode(value):
    record = CURRENT.get()
    if record is not None and "user_id" in record and value in ("shadow", "workflow", "optimize"):
        record["mode"] = value


def llm(model, inp, out, cached):
    r = CURRENT.get()
    if not r or "user_id" not in r:
        return
    m = r["usage"]["models"].setdefault(str(model or "unknown")[:80], [0, 0, 0, 0])
    for i, v in enumerate((inp, out, cached, 1)):
        m[i] += int(v or 0)


def decision(info):
    r = CURRENT.get()
    if not r or "user_id" not in r:
        return
    u = r["usage"]
    u["requests"] += 1
    if not isinstance(info, dict) or not isinstance(info.get("input_tokens"), int):
        u["missing"] = True
        return
    u["tokens"] += info["input_tokens"]
    u["decisions"] += decision_price(info)


def decision_price(info):
    details = info.get("input_tokens_details") or {}
    n = info["input_tokens"]
    read = min(n, int(details.get("cached_tokens") or 0))
    write = min(n - read, int(details.get("cache_write_tokens") or 0))
    return ((n - read - write) * 0.10 + read * 0.01 + write * 0.125) / 1e6


@contextmanager
def routing_cost():
    """Capture the routing subset of this attempt without double charging it."""
    r = CURRENT.get()
    if not r or "user_id" not in r:
        yield
        return
    u = r["usage"]
    before = {k: list(v) for k, v in u["models"].items()}
    start = u["decisions"]
    try:
        yield
    finally:
        u["route_decisions"] = u["decisions"] - start
        u["route_models"] = {k: [a - b for a, b in zip(v, before.get(k, [0] * 4))] for k, v in u["models"].items()}


def sandbox():
    r = CURRENT.get()
    if r and "user_id" in r:
        r.setdefault("started", time.monotonic())


def price(u, table):
    from app.agent.meter import cost_of

    u["llm"] = 0
    for model, (inp, out, cached, _) in u["models"].items():
        amount = cost_of(model, inp, cached, out, table)
        if amount is None:
            u["missing"] = True
        else:
            u["llm"] += amount


@asynccontextmanager
async def track(factory=None):
    u = dict(version=2, models={}, requests=0, tokens=0, decisions=0.0, seconds=0.0, e2b=0.0, missing=False)
    r = dict(usage=u, mode="off")
    token = CURRENT.set(r)
    try:
        yield u
    except BaseException:
        u["failed"] = True
        raise
    finally:
        CURRENT.reset(token)
        if "user_id" in r:
            try:
                from app.agent.usage import prices
                from app.db import SessionLocal

                if "started" in r:
                    u["seconds"] = max(0, time.monotonic() - r.pop("started"))
                    s = get_settings()
                    rate = s.e2b_usd_per_second or (0.000148 if not s.e2b_template else 0.0)
                    if not rate:
                        u["missing"] = True
                    u["e2b"] = rate * u["seconds"]
                rates = {**RATES, **prices()}
                price(u, rates)
                if "route_models" in u:
                    part = {"models": u.pop("route_models")}
                    price(part, rates)
                    u["route_llm"] = None if part.get("missing") else part["llm"]
                async with asyncio.timeout(4), (factory or SessionLocal)() as db:
                    db.add(ProcessingCost(**r))
                    await db.commit()
            except Exception as exc:
                logging.getLogger(__name__).warning("cost recording failed %s", type(exc).__name__)


def summarize(records):
    rows = {
        f: dict(
            feature=f,
            runs=0,
            llm=0.0,
            decisions=0.0,
            e2b=0.0,
            seconds=0.0,
            tokens=0,
            requests=0,
            model_tokens=0,
            calls=0,
            missing=0,
            optimized=0,
            matched=0,
            baseline=0.0,
            compared=0.0,
            paths={},
        )
        for f in FEATURES
    }
    history = {}
    connector_spend = {}
    recent = []
    for r in records:
        u = r.usage
        # The first release didn't price text-embedding-3-small. Resolve only that known gap
        # on read and leave recorded generation prices unchanged.
        if (
            u["missing"]
            and not u.get("version")
            and not u["seconds"]
            and not (u["requests"] and not u["tokens"])
            and "text-embedding-3-small" in u["models"]
        ):
            u = {**u, "missing": False}
            price(u, RATES)
        providers = list(u.get("connector_providers") or {})
        if providers or u.get("catalog_searched"):
            name = (providers[0] if len(providers)==1 else "mixed") if providers else "catalog"
            spend = connector_spend.setdefault(name,dict(runs=0,llm=0.0,decisions=0.0,e2b=0.0,missing=0))
            spend["runs"] += 1
            for component in ("llm","decisions","e2b","missing"):
                spend[component] += u[component]
        row = rows[r.feature]
        row["runs"] += 1
        for k in ("llm", "decisions", "e2b", "seconds", "tokens", "requests", "missing"):
            row[k] += u[k]
        for inp, out, _, calls in u["models"].values():
            row["model_tokens"] += inp + out
            row["calls"] += calls
        path = u.get("path", "standard")
        row["paths"][path] = row["paths"].get(path, 0) + 1
        active = r.mode in ("optimize", "workflow") and (r.mode == "optimize" or r.feature == "workflow")
        row["optimized"] += int(active)
        if not u.get("failed") and not u["missing"] and not u.get("partial"):
            key = (r.feature, r.cohort)
            base = u["llm"] + u["e2b"]
            if not active:
                total, n = history.get(key, (0.0, 0))
                history[key] = (total + base, n + 1)
            elif key in history:
                total, n = history[key]
                row["baseline"] += total / n
                row["compared"] += base + u["decisions"]
                row["matched"] += 1
        recent.append(
            dict(
                id=str(r.id),
                at=r.created_at.isoformat(),
                feature=r.feature,
                mode=r.mode,
                path=path,
                request_id=u.get("request_id"),
                tool_plan=u.get("tool_plan"),
                route_llm=u.get("route_llm"),
                route_decisions=u.get("route_decisions"),
                compact_draft=u.get("compact_draft", False),
                models=u["models"],
                llm=u["llm"],
                decisions=u["decisions"],
                e2b=u["e2b"],
                seconds=u["seconds"],
                tokens=u["tokens"],
                missing=u["missing"],
                failed=u.get("failed", False),
            )
        )
    return {"rows": list(rows.values()), "recent": recent[-20:][::-1], "connector_spend": connector_spend}


async def report(db, uid, days):
    start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    query = (
        select(ProcessingCost)
        .where(ProcessingCost.user_id == uid, ProcessingCost.created_at >= start)
        .order_by(ProcessingCost.created_at.desc())
        .limit(5001)
    )
    records = list(await db.scalars(query))
    return {**summarize(reversed(records[:5000])), "capped": len(records) > 5000}
