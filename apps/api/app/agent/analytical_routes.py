"""Advisory capability ranking, date evidence and reusable analytical read shapes."""

import re
from functools import lru_cache
from datetime import timedelta

from app.agent import arg_repair, coverage, tables
from app.agent import connector_plan as cp


@lru_cache(maxsize=1024)
def capabilities(name, description, fields):
    text = (name + " " + description).lower().replace("_", " ")
    terms = cp.terms(text + " " + " ".join(fields))
    coarse = bool(
        re.search(
            r"\b(?:monthly only|whole months?|month[- ](?:level|grain|only)|calendar months? only|full months?|monthly aggregates? only)\b",
            text,
        )
    )
    dates = (bool(set(fields) & set(arg_repair.START)) and bool(set(fields) & set(arg_repair.END))) or bool(
        re.search(r"\b(?:daily|date range|exact dates?|day[- ]level|by day)\b", text)
    )
    return frozenset(terms), coarse, dates


def needs_days(plan):
    return bool(
        plan.start
        and plan.end
        and (
            plan.start.day != 1 or plan.end.day < 28 or (plan.end.day != 31 and (plan.end + timedelta(days=1)).day != 1)
        )
    )


def rank(ctx, pool, scores, plan):
    concepts = cp.terms(" ".join([plan.discovery, *plan.metrics, *plan.dimensions]))
    dims = cp.terms(" ".join(plan.dimensions))
    index = ctx.routing.setdefault("capabilities", {})
    for key, row in pool.items():
        schema = row.get("parameters") or ((getattr(ctx, "gateway_args", {}).get(key) or {}).get("schema")) or {}
        fields = schema.get("properties", schema) if isinstance(schema, dict) else {}
        fields = tuple(sorted(str(k)[:80] for k in fields)[:64]) if isinstance(fields, dict) else ()
        terms, coarse, dates = capabilities(key[1], str(row.get("description") or "")[:900], fields)
        mismatch = coarse and needs_days(plan)
        affinity = len(terms & concepts) + 3 * len(terms & dims)
        score = affinity + (6 if dates and needs_days(plan) else 0) - (60 if mismatch else 0)
        if key in ctx.routing.get("bad_reads", set()):
            score -= 35
        scores[key] += score
        index[key] = dict(date_mismatch=mismatch, date_range=dates, score=score)
    ctx.routing["alternatives"] = [
        k
        for k in sorted(pool, key=scores.get, reverse=True)
        if cp.safe(pool[k]) and not index[k]["date_mismatch"] and k not in ctx.routing.get("bad_reads", set())
    ][:6]


def inside(plan, value):
    return str(plan.start) <= value <= str(plan.end)


def check_dates(plan, args, data):
    if (
        not plan
        or not plan.start
        or not plan.end
        or plan.operation not in ("group", "total")
        or not isinstance(data, dict)
    ):
        return ""
    if needs_days(plan) and any(data.get(k) is True for k in ("monthGrain", "month_grain", "monthly_only")):
        return "monthly source cannot isolate the requested days"
    echo = arg_repair.echoes(data)
    for keys, expected in ((arg_repair.START, plan.start), (arg_repair.END, plan.end)):
        for k in keys:
            if k not in args and not any(n in args for n in keys):
                continue
            for value in (args.get(k), echo.get(k)):
                if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d", value) or value == str(expected):
                    continue
                if value == echo.get(k) and args.get(k) in (None, str(expected)) and inside(plan, value):
                    continue  # asked for the right dates; its data simply starts later or stops earlier
                return "date bounds differ from the current request"
    return ""


def remember(ctx, row, dimensions, measures, where):
    """No response values or literal entity names are persisted."""
    from app.agent.analysis_plan import normalize

    state = ctx.routing.get("semantic")
    plan = ctx.routing.get("analysis")
    if (
        not state
        or not plan
        or plan.operation != "group"
        or not dimensions
        or not measures
        or where
        or row.get("coverage_issue")
        or not row.get("analytics_read")
    ):
        return
    if ctx.injections or ctx.pending or coverage.unresolved(ctx) or coverage.incomplete(row["data"]):
        return
    if not all(isinstance(x, str) and re.fullmatch(r"[A-Za-z_][\w .-]{0,79}", x) for x in [*dimensions, *measures]):
        return
    from app.agent.analytics_view import column_key, matching_count
    recs = row["data"]["rows"] if column_key(row["data"]) else tables.find_rows(row["data"])
    if (
        not recs
        or len(recs) > 10000
        or any(
            not isinstance(r, dict)
            or any(r.get(k) is None for k in dimensions)
            or any(type(r.get(k)) not in (int, float) for k in measures)
            for r in recs
        )
    ):
        return
    args = arg_repair.inner(row["tool_name"], row["args"])[1]
    if check_dates(plan, args, row["data"]):
        return
    echo = arg_repair.echoes(row["data"])
    if not plan.start or not plan.end:
        return
    dates = ((arg_repair.START, plan.start), (arg_repair.END, plan.end))
    confirmed = all(any(echo.get(k, "")[:10] == str(day) for k in keys) for keys,day in dates)
    if not confirmed:
        # The reusable hint contains column names only. Do not treat an argument as a date echo.
        if not matching_count(row["data"]) or not all(any(args.get(k)==str(day) for k in keys) for keys,day in dates):
            return
        if not plan.entity or not any(isinstance(v,str) and normalize(v)==normalize(plan.entity) for v in args.values()):
            return
    shape = dict(dimensions=dimensions, measures=measures)
    state["group_shape"] = shape
    state["verified_group"] = shape
    for v in args.values():
        if (
            isinstance(v, str)
            and v.replace(" ", "").isalpha()
            and normalize(v) == normalize(plan.entity)
            and len(v.split()) > 1
        ):
            state["spacing"] = [cp.digest(normalize(v)), [len(s) for s in v.split()]]
            break


def restore(ctx, plan):
    from app.agent.analysis_plan import normalize

    state = ctx.routing.get("semantic") or {}
    name = normalize(plan.entity)
    if not name or not name.isalpha():
        return
    for item in sorted(state.get("plans", {}).values(), key=lambda r: r.get("at", 0), reverse=True):
        spacing = item.get("spacing")
        if not spacing or spacing[0] != cp.digest(name):
            continue
        lengths = spacing[1]
        if not lengths or not all(type(n) is int and n > 0 for n in lengths) or sum(lengths) != len(name):
            continue
        v = " ".join(name[sum(lengths[:i]) : sum(lengths[: i + 1])] for i in range(len(lengths)))
        plan.variants = [v, *[x for x in plan.variants if x.casefold() != v]][:4]
        return


def recover(ctx, rec):
    from app.agent.deep import _action_of

    key = (rec["connector_slug"], _action_of(rec["tool_name"], rec["args"]))
    bad = ctx.routing.setdefault("bad_reads", set())
    bad.add(key)
    return [k for k in ctx.routing.get("alternatives", []) if k not in bad and cp.permitted(ctx, *k)][:3]


def scope_notes(data):
    """Keep column coverage separate from row pagination, including in compact replies."""
    if not isinstance(data, dict):
        return []
    from app.agent.analytics_view import column_key
    header = column_key(data)
    notes = []
    for obj in (data, data.get("meta"), data.get("pagination")):
        if not isinstance(obj, dict):
            continue
        columns = tables._num(obj, ("totalColumns", "total_columns", "columnCount", "column_count"))
        if columns is None and header:
            # Match counts tied to the actual header name, never unrelated totals.
            names = {header+"All",header+"_all",header+"Total",header+"_total","total_"+header}
            columns = tables._num(obj, tuple(sorted(names)))
        shown = tables._num(obj, ("returnedColumns", "returned_columns", "columnsShown", "columns_shown"))
        if header and columns is not None:
            shown = len(data[header])
        if shown is None and isinstance(obj.get("columns"), list):
            shown = len(obj["columns"])
        if columns and shown is not None and columns > shown:
            notes.append(f"Only {shown} of {columns} columns returned. This limits a breakdown by column only. Rows and their own totals are not affected.")
    return notes


def partial(ctx):
    """Retain supported worker totals when an independent requested measure failed."""
    plan = ctx.routing.get("analysis")
    if not plan or ctx.injections or ctx.routing.get("plan", {}).get("conflict"):
        return ""
    for item in reversed(ctx.derived):
        if item.get("source_tool") != "group_records":
            continue
        data = item["data"]
        if data.get("date_evidence") != "source bounds match" or not data.get("matched"):
            continue
        row = next((r for r in ctx.results if r.get("result_id") == item["args"].get("result_id")), None)
        if not row or row.get("coverage_issue") or not row.get("analytics_read") or coverage.incomplete(row["data"]):
            continue
        if not any(row["result_id"] in i["evidence"] for i in ctx.routing.get("coverage", {}).values()):
            continue
        amounts = data.get("totals") or {}
        if not amounts or not all(re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_ ]{0,60}", k) for k in amounts):
            continue
        values = ", ".join(f"{k} {value}" for k, value in amounts.items())
        return f"Partial result for {plan.start} through {plan.end} across {data['matched']} matched rows: {values}. Other requested figures or coverage remain unverified."
    return ""
