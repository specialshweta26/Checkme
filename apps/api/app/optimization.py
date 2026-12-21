"""Shortcuts for explicit instructions. Never run customer code in this process."""

import asyncio
import operator
import re

import httpx

from app import costs, decisions
from app.cache import get_redis
from app.config import get_settings


async def enabled(uid):
    if not get_settings().decisions_enabled:
        return False
    try:
        async with asyncio.timeout(0.5):
            value = await get_redis().get(decisions.keys(uid)[0])
            if value:
                costs.mode(value.decode())
            return value == b"optimize"
    except Exception:
        return False


def arithmetic(text):
    match = re.fullmatch(
        r"(?:calculate|compute|what is)\s+(-?\d{1,15})\s*([+*×-])\s*(-?\d{1,15})(?:\s*[,.;]?\s*(?:return|reply with) only (?:the )?(?:result|number|answer))?[.?!]?",
        text.strip(),
        re.I,
    )
    if not match:
        return None
    a, op, b = match.groups()
    return str({"+": operator.add, "-": operator.sub, "*": operator.mul, "×": operator.mul}[op](int(a), int(b)))


async def schedule(uid, prompt):
    """Evaluate only a user-specified read-only gate. Missing evidence falls through."""
    text = prompt.removeprefix(
        "This is a scheduled run. Complete the work now. Do not schedule another task.\n"
    ).strip()
    if not await enabled(uid):
        return None
    costs.mode("optimize")
    answer = arithmetic(text)
    if answer is not None:
        costs.mark(path="built-in calculation")
        return answer
    gate = re.fullmatch(
        r"Only if JSON (https://[^\s?#]+) field ([a-zA-Z0-9_.]{1,100}) equals ([a-zA-Z0-9_.-]{1,100}), (.+)", text, re.S
    )
    if not gate:
        return None
    from app.automations.sources import fetch, field

    url, key, expected, _ = gate.groups()
    try:
        async with asyncio.timeout(7), httpx.AsyncClient(timeout=5, trust_env=False) as client:
            data = await fetch(client, url, {}, pinned=True)
        value = field(data, key)
        if isinstance(value, (str, int, float, bool)) and str(value) != expected:
            costs.mark(path="condition not met")
            return "Skipped: the scheduled JSON condition was not met."
    except (ValueError, LookupError, TypeError, TimeoutError, httpx.HTTPError, RecursionError):
        pass
    return None


async def event(uid, agent_id, row, prompt, context):
    watch = row is not None and row.trigger_type in ("source", "page", "inbox")
    if (not row or not (row.condition or "").strip()) and await enabled(uid):
        costs.mode("optimize")
        return {}, False
    evidence = context + "\n" + (prompt or "")
    result = await decisions.evaluate(
        uid,
        "watch" if watch else "event",
        evidence,
        [
            decisions.predicate(
                "relevant", "Does this event match the automation condition and merit action? When unsure answer yes."
            ),
            decisions.URGENCY,
            decisions.CAPABILITY,
            decisions.DOCUMENT,
        ],
        agent_id=agent_id,
        watch_id=row.id if watch else None,
    )
    a = result.get("answers", {}).get("relevant", {})
    skip = bool(
        result.get("mode") == "optimize"
        and row
        and row.trigger_type in ("source", "webhook")
        and (row.condition or "").strip()
        and len(evidence) <= 6000
        and not decisions.REDACT.search(evidence)
        and "truncated" not in evidence.lower()
        and a.get("value") is False
        and a.get("confidence", 0) >= 0.99
    )
    if skip:
        costs.mark(path="event filtered")
    return result, skip


async def mail(uid, payload, full_replace_allowed):
    evidence = {"subject": payload.get("subject"), "message": payload.get("latest")}
    result = await decisions.evaluate(uid, "inbox", evidence, [decisions.MAIL, decisions.URGENCY, decisions.DOCUMENT])
    a = result.get("answers", {}).get("classification", {})
    if (
        not full_replace_allowed
        or not evidence["message"]
        or len(str(evidence)) > 5500
        or result.get("mode") != "optimize"
        or a.get("confidence", 0) < 0.98
    ):
        return result, None
    # Informational cards remain visible. A model classification never deletes mail.
    if a["value"] == "discard" and result["answers"]["urgency"]["value"] > 0.25:
        return result, None
    costs.mark(path="inbox shortcut")
    return result, a["value"]
