"""One capability planner for saved automation instructions, chat and concrete tool calls.

Only complete, read-only plans run without an agent. A plan is computed per invocation,
never cached across users. A suggested capability never grants access to a tool.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

from app.workflows import collection

SCHEDULE = "This is a scheduled run. Complete the work now. Do not schedule another task.\n"
MANUAL = "This is a scheduled run. Complete the work now using the user's connected tools. Do not create another scheduled task.\n\n"
PATH = r"[a-zA-Z][\w-]*(?:\.[\w-]+){0,12}"
OPERATIONS = r"count|sum|average|mean|min|max|minimum|maximum|total"
URL = r"https://[^\s<>\"'`]+"
READ = re.compile(
    rf"(?:get|read|fetch|retrieve|load)\s+(?:public )?(?:json\s+(?:from )?)?(?P<url>{URL})(?:\s*(?:,|;|and|then)\s*(?:then )?(?:return |calculate |compute |show )?(?P<op>{OPERATIONS})\s+(?:of )?(?:the )?(?P<field>{PATH}))?",
    re.I,
)
REDUCE = re.compile(
    rf"(?:calculate |compute |return |show )?(?P<op>{OPERATIONS})\s+(?:of )?(?:the )?(?P<field>{PATH})\s+(?:from|in)\s+(?:the )?(?:json (?:from )?)?(?P<url>{URL}|previous step|previous result)",
    re.I,
)
PYTHON = re.compile(r"(?:run|execute)\s+(?:this )?python(?: script)?\s*:\s*(.+)", re.I | re.S)


@dataclass(frozen=True)
class Plan:
    stages: tuple[str, ...]
    sources: tuple[str, ...] = ()
    operation: str = ""
    field: str = ""
    code: str = ""
    answer: str = ""

    @property
    def direct(self):
        return self.stages[0] in {"calculate", "public_json", "aggregate", "isolated_python"}

    @property
    def provider(self):
        return "api" if self.stages == ("public_json",) else "builtin"

    @property
    def label(self):
        return " → ".join(self.stages)


AGENT = Plan(("agent",))
COMPUTER = Plan(("configured_computer",))


def script(code, allowed, sources=(), *, desktop=False):
    """Lower a concrete model tool call. No dynamic network destinations in the child."""
    from app.jobs.script_router import prepare

    if desktop:
        return Plan(("desktop",))
    prepared = prepare(code, allowed)
    if not prepared:
        return COMPUTER
    lowered, embedded = prepared
    if sources and (embedded or len(sources) > 8 or any(u not in allowed for u in sources)):
        return Plan(("blocked",))
    urls = tuple(sources or embedded)
    return Plan(("public_json", "isolated_python") if urls else ("isolated_python",), urls, code=lowered)


def plan(instruction, *, step=None, previous=None, desktop=False, continuation=False):
    if desktop:
        return Plan(("desktop",))
    if continuation:
        return AGENT
    text = (instruction or "").strip()
    if step:
        kind = step.get("type") or "agent"
        if kind != "agent":
            return Plan(("explicit", kind))
        if any(step.get(k) for k in ("agent_id", "for_each", "handoff", "model", "plugins", "skills")):
            return AGENT
        sources = collection.plan(step)
        if sources:
            return Plan(("collect",) if step.get("output_schema") else ("explicit", "api"), tuple(sources))
        if collection.normalize_step(step, previous):
            return Plan(("join",))
        if any(step.get(k) for k in ("scope", "output_schema")):
            return AGENT
    if not text or len(text) > 12000:
        return AGENT
    from app.optimization import arithmetic

    answer = arithmetic(text)
    if answer is not None:
        return Plan(("calculate",), answer=answer)
    match = PYTHON.fullmatch(text)
    if match:
        code = match[1]
        fenced = re.fullmatch(r"```(?:python)?\s*\n(.*)\n```", code, re.S)
        return script(fenced[1] if fenced else code, collection.urls(text))
    request = text.removesuffix(".")
    if re.match(r"^(?:get|fetch) ", request, re.I):
        request = re.sub(r" and return (?:the )?(?:raw )?JSON$", "", request, flags=re.I)
    m = READ.fullmatch(request) or REDUCE.fullmatch(request)
    if m:
        target = m["url"]
        op = (m["op"] or "").lower()
        field = m["field"] or ""
        if target.lower() in ("previous step", "previous result"):
            if previous is None or previous.get("data") is None:
                return AGENT
            return Plan(("aggregate",), operation=op, field=field)
        if not op and "json" not in text.lower():
            return AGENT
        if any(c in target for c in "{}$") or len(collection.urls(text)) != 1:
            return AGENT
        try:
            collection.public(target)
        except ValueError:
            return AGENT
        return Plan(("public_json", "aggregate") if op else ("public_json",), (target,), op, field)
    # Advisory choices for mixed tasks. The existing scoped agent authorizes each call.
    if re.search(r"\b(send|publish|write|update|delete|patch|upload|email|notify|post to)\b", text, re.I):
        return Plan(("connector", "approval", "agent"))
    if re.search(r"\b(browser|desktop|screenshot|click|gui)\b", text, re.I):
        return COMPUTER
    if collection.urls(text) and re.search(r"\b(api|json|endpoints?)\b", text, re.I):
        return Plan(("worker_json", "agent"))
    if re.search(r"\b(python|calculate|aggregate|deduplicate|sum|average|totals?|join)\b", text, re.I):
        return Plan(("worker_data", "agent"))
    return AGENT


def guidance(p):
    return {
        "worker_json": "Prefer worker_json on the supplied public URLs. Keep JSON in the worker and return just the requested data.",
        "worker_data": "Use worker_data or isolated run_code for the computation before requesting a computer.",
        "connector": "Use a scoped connector, retaining all confirmation rules. Never retry an uncertain write.",
        "configured_computer": "Use the configured computer for operations requiring desktop, files or installed packages.",
    }.get(p.stages[0], "")


def event_action(row, meta):
    """Use only a saved action, never a prompt assembled from the incoming event."""
    if not row or meta.get("planner_action") != row.action or meta.get("planner_condition") != (row.condition or ""):
        return None
    cond = (row.condition or "").strip()
    verdict = meta.get("field_verdict") or {}
    if cond and (verdict.get("condition") != cond or verdict.get("match") is not True):
        return None
    return row.action


def reduce_json(data, op, path):
    parts = path.split(".")

    def walk(node, keys):
        if not keys:
            return node
        if isinstance(node, list):
            return [walk(item, keys) for item in node]
        if not isinstance(node, dict) or keys[0] not in node:
            raise ValueError("Missing field " + path)
        return walk(node[keys[0]], keys[1:])

    rows = walk(data, parts)
    if not isinstance(rows, list):
        raise ValueError("Expected an array for " + path)
    if op == "count":
        return len(rows)
    if not rows:
        raise ValueError("Cannot aggregate an empty array")
    if not all(type(v) in (int, float) for v in rows):
        raise ValueError("Expected numeric values for " + path)
    nums = [Decimal(str(v)) for v in rows]
    if not all(v.is_finite() for v in nums):
        raise ValueError("Non-finite value")
    if op in ("mean", "average"):
        value = sum(nums) / len(nums)
    elif op in ("sum", "total"):
        value = sum(nums)
    elif op in ("min", "minimum"):
        value = min(nums)
    elif op in ("max", "maximum"):
        value = max(nums)
    else:
        raise ValueError("Unknown calculation")
    if abs(value) > Decimal("1e100"):
        raise ValueError("Value too large")
    return int(value) if value == value.to_integral_value() else float(value)


async def execute(p, *, previous=None, record=None):
    """Run only a complete plan. Propagate errors rather than replaying a request elsewhere."""
    if not p.direct:
        raise ValueError("Requires the original executor")
    tools = []
    dataset_profile = None
    if p.code:
        from app.jobs.script_router import execute_plan

        ctx = SimpleNamespace(used_tools=[], job=None, untrusted_seen=False)
        result = await execute_plan(ctx, p)
        if not result or not result.get("ok"):
            raise ValueError((result or {}).get("error", "Worker isolation unavailable"))
        text = result["stdout"].strip()
        if not text:
            raise ValueError("Python produced no output")
        tools = ["worker_http"] if p.sources else []
        tools.append("worker_python")
        data = None
    elif p.answer:
        data = int(p.answer)
        text = p.answer
        tools = ["worker_calculate"]
    else:
        if p.sources:
            report = await collection.collect(list(p.sources))
            if record is not None:
                record["http_log"] = [
                    dict(status=r["status"], attempts=r["attempts"]) for r in report["responses"] + report["errors"]
                ]
            if why := collection.failure(report):
                raise ValueError(why)
            data = json.loads(report["responses"][0]["raw_body"])
            tools.append("worker_http")
        else:
            data = previous["data"]
        from app.agent.profiling import profile
        dataset_profile = profile(data)
        if dataset_profile and record is not None:
            record["data_profile"] = dataset_profile
        if p.operation:
            from app.agent.coverage import incomplete
            if incomplete(data):
                raise ValueError("Source data is incomplete. Fetch all pages before aggregating.")
            data = reduce_json(data, p.operation, p.field)
            tools.append("worker_aggregate")
        text = json.dumps(data, ensure_ascii=False, allow_nan=False)
    if record is None and len(text) > 32000:
        raise ValueError("Result is too large for a message. Request specific fields or an aggregate.")
    return dict(
        text=text,
        data=data,
        used_tools=tools,
        execution_plan=p.label,
        **({"data_profile":dataset_profile} if dataset_profile else {}),
        pending_confirms=[],
        attachments=[],
        jobs_started=[],
    )


def job_plan(job):
    meta = getattr(job, "meta", None) or {}
    if not getattr(job, "kind", None):
        return AGENT
    if meta.get("client") == "desktop":
        return Plan(("desktop",))
    if any(meta.get(k) for k in ("history", "next_query", "confirmations", "pending", "question")):
        return AGENT
    if job.kind == "scheduled":
        return plan((job.prompt or "").removeprefix(SCHEDULE))
    if job.kind == "event" and meta.get("trusted_plan"):
        return plan(meta.get("planner_action"))
    if job.kind == "chat" and meta.get("planner_chat"):
        return plan(job.prompt)
    return AGENT


async def run_turn(p, job=None):
    from app import costs

    if not p.direct:
        return None
    costs.mark(path=p.label)
    try:
        result = await execute(p)
    except (ValueError, KeyError, TypeError, RecursionError, InvalidOperation, TimeoutError) as exc:
        costs.mark(failed=True)
        error = str(exc)[:400] or "Execution failed"
        result = dict(
            text="Could not complete the requested operation. " + error,
            used_tools=[],
            execution_plan=p.label,
            incomplete=dict(
                root_cause=error, tried=[p.label], next_step="Check the data source and requested calculation."
            ),
        )
    if job is not None and p.provider == "builtin":
        job._builtin_used = True
    return result
