"""Bounded analytical views shared by all agents. Source records stay untouched."""

import json
import re
import time
from decimal import Decimal

from app.agent import coverage, injection, periods, usage
from app.agent.jsonsize import fits


def oriented(data):
    """Only normalize explicitly labelled, rectangular tables. Never guess square matrix axes."""
    if not isinstance(data, dict):
        return None
    if any(isinstance(data.get(k), list) and data[k] for k in ("data", "records", "items")):
        return None
    columns = data.get("columns")
    if isinstance(columns, dict) and columns and not any(k in data for k in ("rows", "data", "records")):
        vectors = list(columns.values())
        if not all(isinstance(v, list) for v in vectors):
            return None
        size = len(vectors[0])
        if not 0 < size <= 10000 or size * len(columns) > 60000 or any(len(v) != size for v in vectors):
            return None
        return "column vectors", [dict(zip(columns, row)) for row in zip(*vectors)]
    rows = data.get("rows")
    if not isinstance(columns, list) or not columns or not all(isinstance(k, str) and k for k in columns):
        return None
    if len(set(columns)) != len(columns) or not isinstance(rows, list) or not rows or len(rows) > 10000:
        return None
    if len(rows) * len(columns) > 60000 or not all(isinstance(r, list) and len(r) == len(columns) for r in rows):
        return None
    return "labelled rows", [dict(zip(columns, row)) for row in rows]


def column_key(data):
    """Identify a second labelled axis from a header array, independent of the tool or domain."""
    if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
        return None
    headers = [
        key
        for key, value in data.items()
        if isinstance(value, list) and isinstance(key, str) and key.casefold() in {"cols", "columns", "headers"}
    ]
    return headers[0] if len(headers) == 1 else None


def row_gap(data):
    if not column_key(data):
        return False
    count = data.get("total")
    return type(count) is int and count > len(data["rows"])


def matching_count(data):
    """An explicit count equal to the length of the primary axis, with no continuation."""
    if not column_key(data) or not data["rows"] or coverage.incomplete(data):
        return False
    if data.get("sampled") or data.get("args_ignored") or data.get("is_sample"):
        return False
    count = data.get("total")
    return type(count) is int and count == len(data["rows"])


def axes(data):
    """Expose each independently labelled axis, without guessing which one the user meant."""
    header = column_key(data)
    if not header:
        return {}
    out = {}
    for name in ("rows", header):
        axis = data[name]
        if not axis or len(axis) > 10000 or not all(isinstance(r, dict) for r in axis):
            return {}
        fields = {
            k: str(v)[:50]
            for k, v in list(axis[0].items())[:24]
            if type(v) in (int, float, str)
            and not re.search("password|credential|secret|token|private.key", str(k), re.I)
        }
        if not fields or injection.scan([list(fields), fields]):
            return {}
        out[name] = dict(path=[name], count=len(axis), example=fields)
    return out


def remaining():
    return max(0, 20000 - sum(r["input"] + r["output"] for r in (usage.TURN.get() or {}).values()))


def describe(ctx, record):
    from app.agent import analysis_plan as ap, fast_analysis, analytical_routes, arg_repair

    if not fast_analysis.standalone(ctx) or not ctx.routing.get("fast_context") or ctx.job:
        return None
    plan = ctx.routing["analysis"]
    if plan.operation != "group" or coverage.unresolved(ctx) or ctx.derived:
        return None
    data = record["data"]
    if not isinstance(data, dict) or not fits(data, 1500000) or data.get("saved_to_computer_dir"):
        return None
    if any(data.get(k) for k in ("warning", "warnings", "error", "errors", "sampled", "args_ignored", "offset")):
        return None
    rid = record["result_id"]
    args = arg_repair.inner(record["tool_name"], record["args"])[1]
    if analytical_routes.check_dates(plan, args, data):
        return None
    matrix = axes(data)
    if matrix and not record.get("coverage_issue") and not coverage.incomplete(data):
        info = dict(
            result_id=rid,
            axes=matrix,
            column_coverage=analytical_routes.scope_notes(data),
            sent_bounds={k: v for k, v in args.items() if k in (*arg_repair.START, *arg_repair.END)},
            reported_total=data.get("total"),
            row_coverage="All reported rows returned. Column visibility is separate."
            if matching_count(data)
            else "Only returned rows established",
            row_gap=row_gap(data),
            filters={k: v for k, v in arg_repair.echoes(data).items() if k in (*arg_repair.START, *arg_repair.END)},
            measures={k: v for k, v in args.items() if k in ("metric", "measure")},
            next="Choose the axis by field meaning. For a simple breakdown use group_records(finish=true) with its path, meaningful identifiers or labels and additive row measure. An axis with fewer displayed columns limits column breakdowns, not independent row totals. Never sum displayed cells to reconstruct missing columns. No daily breakdown is needed when dates only filter the range. Do not invent counts or assume date echoes.",
        )
        if not row_gap(data) and fits(info, 3800) and not injection.scan(info):
            ctx.routing["matrix_view"] = True
            ctx.routing["matched_axis"] = matching_count(data)
            ctx.routing["view_ready"] = rid
            return json.dumps(info, ensure_ascii=False)
        return None
    try:
        _, rows = ap.source(ctx, rid, [])
    except (ValueError, KeyError, TypeError):
        return None
    if not rows or not isinstance(rows[0], dict) or len(rows[0]) * len(rows) > 60000:
        return None
    keys = list(rows[0])
    if not keys or len(keys) > 100 or any(not isinstance(r, dict) or r.keys() != rows[0].keys() for r in rows):
        return None
    columns = (record.get("profile") or {}).get("columns", {})
    groups, numeric = {}, {}
    for key in keys:
        if (
            not isinstance(key, str)
            or re.search("password|credential|secret|token|private.key", key, re.I)
            or not re.fullmatch(r"[\w .-]{1,80}", key)
        ):
            continue
        vals = [r[key] for r in rows]
        if all(isinstance(v, str) and 0 < len(v) <= 100 for v in vals):
            groups[key] = [len(set(vals)), *list(dict.fromkeys(vals))[:2]]
        elif all(type(v) in (int, float) for v in vals):
            meta = columns.get(key, {})
            if meta.get("summation") == "non-additive" or meta.get("possible_key"):
                continue
            if all(Decimal(str(v)).is_finite() for v in vals):
                numeric[key] = meta.get("summation", "check meaning")
    if not groups or not numeric or injection.scan([keys, groups, numeric]):
        return None
    # The model binds semantics; pre-compute candidates on the full stored rows.
    candidates = []
    for dim in list(groups)[:4]:
        if groups[dim][0] > 80:
            continue
        measures = list(numeric)[:4]
        g = ap.Group(result_id=rid, dimensions=[dim], measures=measures)
        try:
            out = ap.compute(ctx, g, group_limit=2)
        except (KeyError, TypeError, ValueError, ArithmeticError):
            continue
        candidates.append(dict(dimension=dim, groups=out["group_count"], examples=out["groups"]))
    if not candidates:
        return None
    info = dict(
        result_id=rid,
        orientation=(oriented(data) or ("records",))[0],
        row_count=len(rows),
        labels=groups,
        numeric_fields=numeric,
        precomputed_examples=candidates[:2],
        source_metadata={
            k: v
            for k, v in data.items()
            if k not in ("rows", "data", "columns", "records", "items")
            and type(v) in (str, int, float, bool)
            and not re.search("password|credential|secret|token|private.key", str(k), re.I)
        },
        column_coverage=analytical_routes.scope_notes(data),
        next="Choose original fields by meaning. Labels list distinct count then examples. Verify scope, dates, metric and additive grain. Use group_records(finish=true) on the stored result for a complete simple breakdown. Do not total examples or add detail to totals. Expand if unsure.",
    )
    if not fits(info, min(5200, max(2000, remaining() // 2))):
        info.pop("precomputed_examples")
    if not fits(info, min(5200, max(2000, remaining() // 2))) or injection.scan(info):
        return None
    ctx.routing["view_ready"] = rid
    return json.dumps(info, ensure_ascii=False, separators=(",", ":"))


_CUT = ("partial", "too_large", "left_out_items", "big_table", "saved_to_computer", "error", "errors")


def whole(shown, data):
    """Every row of the source's answer is in front of the model: Lumio cut nothing for size, and the source says no
    more pages, sample or outline."""
    if not isinstance(shown, (dict, list)) or coverage.incomplete(data):
        return False
    if isinstance(data, dict) and any(data.get(k) for k in ("sampled", "is_sample", *_CUT)):
        return False
    return not (isinstance(shown, dict) and any(shown.get(k) for k in _CUT))


def compact(ctx, messages):
    start = time.monotonic()
    try:
        if not messages or not ctx.results or ctx.routing.get("period_expanded"):
            return messages
        last = messages[-1]
        if (
            getattr(last, "name", None) != "call_tool"
            or not isinstance(last.content, str)
            or getattr(last, "status", "success") != "success"
        ):
            return messages
        payload = json.loads(last.content)
        if (
            not isinstance(payload, dict)
            or "source_data" not in payload
            or any(
                payload.get(k)
                for k in ("scope_warning", "error", "recovery", "args_ignored", "blocked", "partial", "needs_approval")
            )
        ):
            return messages
        record = ctx.results[-1]
        if payload.get("result_id") != record.get("result_id") or not record.get("analytics_read"):
            return messages
        if whole(payload["source_data"], record.get("data")):
            return messages  # every row is already in view: the model reads them and answers
        view = describe(ctx, record)
        if view:
            return [*messages[:-1], last.model_copy(update={"content": view})]
    except (ValueError, TypeError, KeyError, ArithmeticError, RecursionError, IndexError):
        pass
    finally:
        ctx.routing["view_ms"] = ctx.routing.get("view_ms", 0) + round((time.monotonic() - start) * 1000)
    return messages


def exact_read(ctx):
    """Bind only current date and entity slots on one proven, identical scoped request."""
    from app.agent import arg_repair, connector_plan as cp, deep, fast_analysis, read_context, semantic_plans
    from app.agent.analysis_plan import normalize

    if (
        not ctx.routing.get("fast_context")
        or not fast_analysis.standalone(ctx)
        or ctx.job
        or not read_context.eligible(ctx)
        or ctx.routing.get("fresh_read")
    ):
        return None
    state = ctx.routing["semantic"]
    plan = ctx.routing["analysis"]
    if (
        state["field"] != state["selected"]
        or cp.digest(state["text"]) != state["field"]
        or state["text"] != ctx.query
        or not plan.entity
        or not plan.start
        or not plan.end
    ):
        return None
    stored = state["plans"][state["selected"]]
    if not stored.get("group_shape") or len(stored["steps"]) != 1:
        return None
    slug, name, fields = stored["steps"][0]
    if cp.provider(ctx, slug) != "mcp" or not semantic_plans.allowed(ctx, stored["steps"][0]):
        return None
    for revision, candidate in ctx.routing.get("recovery_reads", []):
        if (
            revision != cp.revision(ctx.connectors[slug])
            or candidate["connector_slug"] != slug
            or candidate["tool_name"] != name
        ):
            continue
        args = candidate["args"]
        if len(args) != 3 or sorted(args) != fields or not deep._plain_read(name, args, None):
            continue
        if (
            any(args.get(k) == str(plan.start) for k in arg_repair.START)
            and any(args.get(k) == str(plan.end) for k in arg_repair.END)
            and any(
                k in {"q", "search", "query", "keyword", "search_term", "searchText"}
                and normalize(v) == normalize(plan.entity)
                for k, v in args.items()
                if isinstance(v, str)
            )
        ):
            return slug, name, dict(args)
    return None
