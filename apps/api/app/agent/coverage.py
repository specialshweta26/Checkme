"""Scope checks for analytic reads. Ranking hints never authorize execution."""

from __future__ import annotations

import re
from datetime import timedelta
from app.agent import arg_repair, tables

GROUP = re.compile(
    r"\b(?:breakdown|split|segmented?|distribution|composition|grouped|per|each|by|wise|top|sample|detail(?:ed|s)?|mix|list|compare)\b",
    re.I,
)
SUBSET = {
    "split",
    "breakdown",
    "segment",
    "distribution",
    "composition",
    "sample",
    "preview",
    "top",
    "ranking",
    "forecast",
    "projection",
    "trend",
}
ROLLUP = {"summary", "overview", "total", "aggregate", "overall", "report", "snapshot", "dashboard"}
TIME = {
    "today",
    "yesterday",
    "daily",
    "weekly",
    "monthly",
    "yearly",
    "current",
    "week",
    "month",
    "year",
    "quarter",
    "day",
}


def words(text):
    from app.agent.connector_plan import terms

    return terms(re.sub(r"([a-z])([A-Z])", r"\1 \2", str(text or "")))


def intent(query):
    from app.agent.multiplan import ANALYTICS

    return bool(
        ANALYTICS.search(query)
        or words(query) & (TIME | {"total", "count", "overall", "sum", "average", "metric", "aggregate", "kpi"})
    )


def subset(query, name):
    return bool(words(name.split("__")[-1]) & SUBSET - words(query)) and not GROUP.search(query)


def metrics(query, name):
    q = words(query)
    tool = words(name.split("__")[-1])
    common = (
        (q & tool)
        - TIME
        - ROLLUP
        - SUBSET
        - {
            "get",
            "show",
            "list",
            "find",
            "all",
            "data",
            "report",
            "please",
            "what",
            "how",
            "many",
            "per",
            "detail",
            "give",
            "left",
            "latest",
        }
    )
    return common


def rank(query, name, description=""):
    if not intent(query):
        return 0
    parts = words(name.split("__")[-1])
    if subset(query, name):
        return -15
    if not metrics(query, name):
        return 0
    if GROUP.search(query):
        return 4 if parts & SUBSET else 0
    score = 4 if parts & ROLLUP else 0
    if re.search(r"\b(today|yesterday|daily)\b", query, re.I):
        if "daily" in parts:
            score += 7
        if parts & {"hourly", "monthly", "yearly", "weekly"}:
            score -= 4
    if re.search(
        r"\b(?:sample only|limited to|top \d+|partial results|breakdown only)\b", str(description)[:500], re.I
    ):
        score -= 8
    return score


def incomplete(data, depth=0):
    """Provider pagination only. A preview made for the model is not a source page."""
    if not isinstance(data, dict) or depth > 3:
        return False
    if any(
        data.get(k)
        for k in (
            "has_more",
            "hasMore",
            "truncated",
            "partial",
            "incomplete",
            "nextCursor",
            "next_cursor",
            "nextPageToken",
            "next_page_token",
            "@odata.nextLink",
            "next_page",
            "nextPage",
            "big_table",
            "more_available",
        )
    ):
        return True
    if data.get("complete") is False or data.get("isComplete") is False:
        return True
    if isinstance(data.get("offset"), int) and data["offset"] > 0:
        return True
    from app.agent.analytics_view import row_gap
    if row_gap(data):
        return True
    key = tables._rows_key(data)
    meta = data.get("pagination")
    if isinstance(meta, dict) and meta.get("next"):
        return True
    if key and data.get("next") and not data.get("saved_to_computer"):
        return True
    if data.get("hasNextPage") is True:
        return True
    if isinstance(data.get("page"), int) and isinstance(data.get("totalPages"), int) and data["totalPages"] > 1:
        return True
    if key:
        for obj in (data, meta):
            if not isinstance(obj, dict):
                continue
            expected = tables._num(
                obj, ("totalRows", "total_rows", "totalCount", "total_count", "totalRecords", "total_records")
            )
            if expected is None and ("offset" in obj or "limit" in obj or "page" in obj or obj is meta):
                expected = tables._num(obj, ("total",))
            if expected is not None and expected > len(data[key]):
                return True
    return any(
        incomplete(data.get(k), depth + 1)
        for k in ("pagination", "pageInfo", "meta", "data", "result", "response", "paging")
    )


def problem(query, name, args, data, today, *, grouped=False):
    if isinstance(data, dict) and data.get("args_ignored"):
        return "source ignored requested filters"
    if incomplete(data):
        return "source returned only part of the requested data"
    if not grouped and subset(query, name):
        explicit = isinstance(data, dict) and any(
            data.get(k) is not None for k in ("grand_total", "grandTotal", "overall_total", "overallTotal")
        )
        if not explicit:
            return "specialized breakdown cannot establish the overall figure"
    echo = arg_repair.echoes(data)
    for k, v in args.items():
        if (
            isinstance(v, str)
            and v
            and k in echo
            and k not in {"limit", "offset", "sort", "order", "group_by", "fields"}
            and v.casefold() in query.casefold()
            and echo[k].strip().casefold() != v.strip().casefold()
        ):
            return "returned filter differs from request"
    if isinstance(data, dict) and any(data.get(k) is True for k in ("is_sample", "sampled", "isSample", "is_preview")):
        return "source returned a sample"
    match = re.search(r"\b(today|yesterday)\b", query, re.I)
    if (
        match
        and not GROUP.search(query)
        and not re.search(r"\b(since|until|from|between|through|last|past)\b", query, re.I)
    ):
        day = (today - timedelta(days=int(match[1].lower() == "yesterday"))).isoformat()
        for source in (args, echo):
            for k in ("date", "from_date", "to_date", "start", "end", "start_date", "end_date", "startDate", "endDate"):
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(source.get(k, ""))) and source[k] != day:
                    return "reported date range differs from the requested day"
    return ""


def comparable_totals(data, sent, metric):
    """Only compare like-named scalar measures at the same filter and period grain."""
    if not isinstance(data, dict):
        return {}
    from app.agent.connector_plan import digest

    scope = {k: v for k, v in sent.items() if k not in ("limit", "offset", "page", "cursor", "sort", "order")}
    for key in ("currency", "unit", "period", "date", "as_of", "filters", "window"):
        if key in data:
            scope[key] = data[key]
    out = {}
    for block in (data, data.get("totals"), data.get("summary")):
        if not isinstance(block, dict):
            continue
        for field, value in list(block.items())[:60]:
            if type(value) in (int, float) and metric in words(field):
                out[digest([scope, str(field).casefold()])] = value
    return out


def binding(query, metric):
    """A model can align a read to the user's words, never invent a new scope."""
    if not isinstance(metric, str) or not metric.strip() or len(metric) > 100:
        return set()
    selected = " ".join(metric.casefold().split())
    if not re.search(r"(?<!\w)" + re.escape(selected) + r"(?!\w)", " ".join(query.casefold().split())):
        return set()
    return metrics(selected, selected) or {selected}


def check(ctx, action, tool, args, data, rid, requested_metric=None, evidence_role=None):
    from app.agent import deep, multiplan

    query = ctx.query or ""
    if isinstance(data, dict) and data.get("saved_to_computer_dir"):
        # The in-memory preview is intentionally partial. Full rows are in the spool.
        return ""
    bound = binding(query, requested_metric)
    if not (intent(query) or bound) or not multiplan.read_name(action):
        return ""
    matched = bound or metrics(query, action)
    if bound:
        plan = multiplan.trace(ctx)
        plan["semantic_reads"] = plan.get("semantic_reads", 0) + 1
    if not matched and isinstance(data, dict):
        fields = list(data)[:48]
        for section in ("data", "totals", "summary"):
            if isinstance(data.get(section), dict):
                fields.extend(list(data[section])[:30])
        matched = metrics(query, " ".join(str(k)[:80] for k in fields))
    if not matched and (
        multiplan.ANALYTICS.search(query) or words(query) & {"total", "sum", "average", "count", "aggregate"}
    ):
        # Opaque operation names still require table-level checks. Scope the result to
        # this action so a different, unrelated table cannot clear a missing page.
        rows = tables.find_rows(data)
        if rows:
            if isinstance(rows[0], dict):
                matched = metrics(query, " ".join(str(k)[:80] for k in list(rows[0])[:48]))
            if not matched:
                matched = {"table:" + action}
    if not matched:
        return ""
    if isinstance(data, dict) and (
        any(data.get(k) for k in ("error", "errors", "isError", "blocked"))
        or data.get("success") is False
        or data.get("ok") is False
    ):
        return ""
    sent = arg_repair.inner(tool, args)[1]
    grouped = getattr(ctx.routing.get("analysis"), "operation", None) == "group"
    exhaustive = (
        not grouped
        and subset(query, action)
        and evidence_role == "overall"
        and complete_breakdown(ctx.routing.get("analysis"), action, sent, data)
    )
    reason = problem(
        query, action, sent, data, deep._now(getattr(ctx.user, "timezone", "")).date(), grouped=grouped or exhaustive
    )
    if not reason and evidence_role!="context" and ctx.routing.get("analysis"):
        from app.agent.analytical_routes import check_dates
        reason=check_dates(ctx.routing["analysis"],sent,data)
    if evidence_role == "context" and ctx.routing.get("analysis"):
        # Discovery tables may resolve identifiers. They cannot supply a total
        # or create a separate requested measure for each exploratory tool.
        if reason and not grouped:
            for metric in bound or matched:
                ctx.routing.setdefault("context_issues", {}).setdefault(metric, set()).add(reason)
        return reason
    if not grouped and not reason and bound and evidence_role == "subset" and not GROUP.search(query):
        reason = "the selected read covers only a subset of the requested measure"
    state = ctx.routing.setdefault("coverage", {})
    if not reason:
        if (
            data is None
            or data == []
            or data == {}
            or data == ""
            or isinstance(data, dict)
            and any(data.get(k) == [] for k in ("rows", "records", "items", "data"))
            and not any(k in data for k in ("total", "summary", "totals"))
        ):
            reason = "empty response without an explicit total"
    plan = multiplan.trace(ctx)
    if not reason:
        totals = ctx.routing.setdefault("measures", {})
        for metric in matched:
            for key, value in comparable_totals(data, sent, metric).items():
                if totals.setdefault(key, value) != value:
                    reason = "matching filters returned conflicting figures"
                    plan["conflict"] = reason
    for metric in matched:
        item = state.setdefault(metric, {"issues": set(), "evidence": set()})
        if reason:
            item["issues"].add(reason)
        elif evidence_role != "context" and not re.search(
            r"(?:^|[_.-])(status|schema|metadata|catalog|definitions?|health)$", action, re.I
        ):
            item["evidence"].add(rid)
    plan["coverage_checks"] = plan.get("coverage_checks", 0) + 1
    plan["coverage_issues"] = sorted({s for item in state.values() for s in item["issues"]})
    plan["unresolved"] = unresolved(ctx)
    return reason


def unresolved(ctx):
    gaps = {s for item in ctx.routing.get("coverage", {}).values() if not item["evidence"] for s in item["issues"]}
    for metric, reasons in ctx.routing.get("context_issues", {}).items():
        if not ctx.routing.get("coverage", {}).get(metric, {}).get("evidence"):
            gaps.update(reasons)
    conflict = ctx.routing.get("plan", {}).get("conflict")
    if conflict:
        gaps.add(conflict)
    return sorted(gaps)


def warning(reasons):
    return "Cannot verify the requested total. " + ". ".join(s.capitalize() for s in reasons) + "."


def guidance(query):
    if not intent(query):
        return ""
    return (
        "\nFor each requested metric choose a read covering its full scope and period. For an overall daily figure "
        "prefer a daily aggregate or summary with explicit entity and date filters. A split, ranking or sample alone "
        "cannot establish the total. Check pagination, filter echoes, metric definitions and date coverage. "
        "If coverage fails, search the scoped catalog again for a different matching read before reporting. "
        "If sources disagree for the same scope show both with their scope and label the discrepancy. Never mix overlapping rows. "
        "Use only this turn's evidence for current numbers. Do not repeat a successful read just to verify it."
    )


def complete_breakdown(plan, action, sent, data):
    """Require positive evidence of entity, period and exhaustive rows for a ranked read."""
    from app.agent.analysis_plan import normalize
    from calendar import monthrange

    if not isinstance(data, dict) or not getattr(plan, "entity", None) or not plan.start or not plan.end:
        return False
    if words(action) & {"sample", "preview", "forecast", "projection"} or incomplete(data):
        return False
    key = tables._rows_key(data)
    if not key or not data[key] or any(data.get(k) for k in ("sampled", "is_sample", "args_ignored", "is_preview")):
        return False
    count = len(data[key])
    expected = tables._num(
        data, ("totalRows", "total_rows", "totalCount", "total_count", "totalRecords", "total_records")
    )
    if expected != count or not (
        data.get("complete") is True or any(data.get(k) is False for k in ("hasMore", "has_more", "hasNextPage"))
    ):
        return False
    if any(type(sent.get(k)) is int and 0 < sent[k] <= count for k in ("limit", "top", "page_size")) and not data.get(
        "pages_fetched"
    ):
        return False
    echo = arg_repair.echoes(data)
    entity = normalize(plan.entity)
    if not entity or not any(
        isinstance(v, str) and normalize(v) == entity and normalize(echo.get(k, "")) == entity for k, v in sent.items()
    ):
        return False
    first, last = plan.start, plan.end
    if (
        first.day == 1
        and last.day == monthrange(first.year, first.month)[1]
        and first.replace(day=last.day) == last
        and echo.get("month") == first.strftime("%Y-%m")
    ):
        return True
    return all(
        any(echo.get(k, "")[:10] == str(day) for k in names)
        for names, day in ((arg_repair.START, first), (arg_repair.END, last))
    )


def matched_rows(data):
    """Count evidence for a search result only. This never authorizes an overall figure."""
    if (
        not isinstance(data, dict)
        or incomplete(data)
        or any(
            data.get(k)
            for k in (
                "args_ignored",
                "is_preview",
                "isSample",
                "sampled",
                "is_sample",
                "saved_to_computer_dir",
                "error",
                "errors",
                "isError",
            )
        )
    ):
        return 0
    key = tables._rows_key(data)
    if not key or not data[key] or len(data[key]) > 10000:
        return 0
    n = len(data[key])
    counts = [
        data.get(k) for k in ("matched", "matched_count", "matchedCount", "total_matches", "totalMatches") if k in data
    ]
    return n if counts and all(type(c) is int and c == n for c in counts) and tables.find_rows(data) is data[key] else 0


def subtotal(ctx):
    """Surface computed, explicitly scoped evidence only. Keep the overall gap open."""
    from app.agent import connector_plan
    from math import isfinite
    from app.agent.analysis_plan import normalize

    if ctx.routing.get("plan", {}).get("conflict") or ctx.injections:
        return ""
    for entry in reversed(ctx.derived):
        if entry.get("source_tool") != "aggregate_result":
            continue
        args = entry.get("args") or {}
        rec = next((r for r in ctx.results if r.get("result_id") == args.get("result_id")), None)
        if (
            not rec
            or not rec.get("analytics_read")
            or rec.get("coverage_issue")
            not in {
                "specialized breakdown cannot establish the overall figure",
                "the selected read covers only a subset of the requested measure",
            }
        ):
            continue
        data = rec["data"]
        n = matched_rows(data)
        sent = arg_repair.inner(rec.get("tool_name", ""), rec.get("args", {}))[1]
        if not any(
            isinstance(v, str)
            and len(normalize(v)) >= 3
            and normalize(v) in normalize(ctx.query or "")
            and re.search(r"[a-zA-Z]", v)
            for v in sent.values()
        ):
            continue
        if not n or not connector_plan.valid(data):
            continue
        where = args.get("where") or {}
        sums = args.get("sums") or []
        if not sums or len(sums) > 6 or not all(re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_ ]{0,39}", str(k)) for k in sums):
            continue
        if any(isinstance(v, dict) and (not v or set(v) - {"gte", "lte", "gt", "lt"}) for v in where.values()):
            continue
        rows = [
            r for r in tables.find_rows(data) if all(tables._matches(tables._cell(r, k), v) for k, v in where.items())
        ]
        if not rows or any(
            type(r.get(k)) not in (int, float) or abs(r[k]) > 10**16 or not isfinite(r[k])
            for r in rows
            for k in sums
            if isinstance(r, dict)
        ):
            continue
        if not all(isinstance(r, dict) for r in rows):
            continue
        if any(
            (((rec.get("profile") or {}).get("columns") or {}).get(k) or {}).get("summation") == "non-additive"
            for k in sums
        ):
            continue
        from decimal import Decimal

        if any(
            not isfinite(float(v)) for v in (entry.get("data") or {}).get("totals", {}).values() if type(v) is float
        ):
            continue
        values = ", ".join(f"{k} {sum(Decimal(str(r[k])) for r in rows):,}" for k in sums)
        echoed = arg_repair.echoes(data)
        dates = [
            next((echoed[k] for k in keys if re.fullmatch(r"\d{4}-\d{2}-\d{2}", echoed.get(k, ""))), "")
            for keys in (arg_repair.START, arg_repair.END)
        ]
        period = f" ({dates[0]} to {dates[1]})" if all(dates) else " (dates unconfirmed)"
        return f"Search-result subtotal{period} for {len(rows)} of {n} returned matches — {values}. The search may include unrelated matches or omit other records. Overall coverage remains unverified."
    return ""
