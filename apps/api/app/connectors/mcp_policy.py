"""Process-local MCP read limits. Only the authorized caller can mark a read safe to share."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict, deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from weakref import WeakValueDictionary

from app.agent.connector_plan import digest, metric, revision


@dataclass
class Read:
    action: str
    phase: str
    limit: float = 0
    retries: int = 0


CURRENT: ContextVar[Read | None] = ContextVar("mcp_read", default=None)


@contextmanager
def reading(action, phase="data"):
    token = CURRENT.set(Read(action, phase))
    try:
        yield
    finally:
        CURRENT.reset(token)


@dataclass
class Health:
    samples: deque = field(default_factory=lambda: deque(maxlen=16))
    failures: int = 0
    until: float = 0
    probing: bool = False

    def budget(self, ceiling, discovery):
        # Only tighten a deadline with enough successful observations. Keep headroom for cold sources.
        cap = min(ceiling, 45) if discovery else ceiling
        if len(self.samples) < 5:
            return cap
        return min(cap, max(15 if discovery else 90, 4 * max(self.samples) + 5))

    def admit(self, now):
        if self.until > now or self.probing:
            return False
        self.probing = bool(self.until)
        return True

    def fail(self, now):
        self.failures += 1
        if self.failures >= 3:
            self.until = now + 30

    def success(self, elapsed):
        self.samples.append(elapsed)
        self.failures = self.until = 0


_health = OrderedDict()
_limits = WeakValueDictionary()


def limit(key, slots=8):
    return _limits.setdefault((asyncio.get_running_loop(), key), asyncio.Semaphore(slots))


def transient(exc):
    text = str(exc).lower()
    return isinstance(exc, (TimeoutError, ConnectionError)) or any(
        term in text
        for term in (
            "timed out",
            "timeout",
            "connection closed",
            "connection reset",
            "server did not answer",
            "upstream request failed",
            "bad gateway",
            "service unavailable",
        )
    )


async def count(conn, **fields):
    await metric(getattr(conn, "user_id", None), "mcp:" + conn.slug, **fields)


async def run(conn, name, args, invoke):
    from app.connectors.mcp_client import tool_timeout_s

    policy = CURRENT.get()
    scope = digest([conn.user_id, revision(conn), conn.slug])
    key = digest([scope, name, policy.action if policy else name])
    discovery = bool(policy and policy.phase == "catalog")
    stats = {}
    start = time.monotonic()
    try:
        if policy is None:
            return await invoke()
        # Searching the catalog has its own places: behind one agent's table of many pages, another waited 10 s for a search.
        async with limit(scope + ":catalog", 4) if discovery else limit(scope):
            stats["queue_ms"] = round((time.monotonic() - start) * 1000)
            state = _health.setdefault(key, Health())
            _health.move_to_end(key)
            if len(_health) > 2048:
                _health.popitem(last=False)
            if not state.admit(time.monotonic()):
                stats["blocked"] = 1
                raise RuntimeError(
                    "This MCP action is cooling down after repeated transport failures. Retry in 30 seconds. No data was read."
                )
            policy.limit = state.budget(tool_timeout_s(), discovery)
            began = time.monotonic()
            try:
                async with asyncio.timeout(policy.limit):
                    result = await invoke()
                state.success(time.monotonic() - began)
                return result
            except Exception as exc:
                if transient(exc):
                    state.fail(time.monotonic())
                if isinstance(exc, TimeoutError):
                    raise RuntimeError(
                        f"MCP read timed out after {policy.limit:.0f}s. No complete result was received."
                    ) from exc
                raise
            finally:
                state.probing = False
                stats["reconnects"] = policy.retries
    except Exception as exc:
        stats["errors"] = 1
        stats["timeouts"] = int("timed out" in str(exc).lower() or "timeout" in str(exc).lower())
        raise
    finally:
        elapsed = round((time.monotonic() - start) * 1000)
        await count(conn, requests=1, elapsed_ms=elapsed, slow=int(elapsed >= 20000), discovery=int(discovery), **stats)


def aggregate_options(schema):
    """Advertise the actual server controls, never inject a guessed metric or grouping."""
    if not isinstance(schema, dict) or not isinstance(schema.get("properties"), dict):
        return {}
    options = {}
    for key, spec in schema["properties"].items():
        if not isinstance(spec, dict):
            continue
        normalized = key.replace("_", "").lower()
        if normalized in {
            "aggregate",
            "aggregations",
            "aggregation",
            "groupby",
            "measures",
            "metrics",
            "summary",
            "summaryonly",
            "granularity",
            "dimensions",
            "rollup",
        }:
            options[key] = {k: spec[k] for k in ("type", "enum", "default") if k in spec}
    return options


def validate_required(schema, args):
    if not isinstance(schema, dict):
        return []
    missing = []
    for key in schema.get("required") or []:
        value = args.get(key)
        props = schema.get("properties")
        spec = props.get(key) if isinstance(props, dict) else None
        spec = spec if isinstance(spec, dict) else {}
        if (
            key not in args
            or (value is None and "null" not in str(spec.get("type", "")))
            or (isinstance(value, str) and not value.strip())
        ):
            missing.append(key)
    return missing


def public_timing(meta):
    """Show the account its own elapsed time without exposing arguments, traces or internal IDs."""
    timing = (meta or {}).get("timing")
    if not isinstance(timing, dict) or not timing.get("reply_ms"):
        return {}
    calls = [c for c in timing.get("calls") or [] if isinstance(c, dict)]
    if not calls and "db_wait_ms" not in timing:
        return {}
    return {
        "performance": {
            "elapsed": timing["reply_ms"],
            **({"db_wait_ms": round(timing["db_wait_ms"]), "model_ms": timing.get("llm_ms", 0)}
               if "db_wait_ms" in timing else {}),
            "model_calls": timing.get("llm_calls", 0),
            "connector": sum(c.get("ms") or 0 for c in calls),
            "cached": sum(bool(c.get("cached")) for c in calls),
            "calls": len(calls),
        }
    }
