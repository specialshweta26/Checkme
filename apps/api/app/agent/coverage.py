"""Scope checks for analytic reads. Ranking hints never authorize execution."""

from __future__ import annotations

import re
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


def problem(data):
    """Facts the response states about itself. What a figure, label or filter means is the model's call, not ours."""
    if not isinstance(data, dict):
        return ""
    if data.get("args_ignored"):
        return "source ignored requested filters"
    if incomplete(data):
        return "source returned only part of the requested data"
    if any(data.get(k) is True for k in ("is_sample", "sampled", "isSample", "is_preview")):
        return "source returned a sample"
    return ""


def relabelled(sent, data):
    """Arguments the source reports back under another value ("sale" sent, "sold" back). Often the same thing in its own
    words, so the model is shown both and decides. Dates are compared on their own (analytical_routes.check_dates)."""
    echo = arg_repair.echoes(data)
    return [
        {"argument": k, "sent": v, "source_says": echo[k][:120]}
        for k, v in list(sent.items())[:20]
        if isinstance(v, str) and v.strip() and k in echo and not arg_repair.family(k)
        and echo[k].strip().casefold() != v.strip().casefold()
    ][:6]


LABEL_NOTE = (
    "The source reports these under its own wording. Judge by meaning: a synonym or its own name for the same thing is "
    "the same request, so use the data and the source's label. Only when it means something different, call again."
)


def check(ctx, action, tool, args, data, rid, requested_metric=None, evidence_role=None):
    """Note gaps the source itself reports for a data question. The model names the measure and the role of each read;
    without either (mail, a calendar, a page) a further page is ordinary and nothing is noted."""
    from app.agent import multiplan

    analysis = ctx.routing.get("analysis")
    measure = " ".join(requested_metric.casefold().split())[:100] if isinstance(requested_metric, str) else ""
    if not (analysis or measure) or not multiplan.read_name(action):
        return ""
    if isinstance(data, dict):
        if data.get("saved_to_computer_dir"):
            return ""  # the preview is partial on purpose; every row is in the file
        failed = any(data.get(k) for k in ("error", "errors", "isError", "blocked"))
        if failed or data.get("success") is False or data.get("ok") is False:
            return ""
    measure = measure or "request"
    sent = arg_repair.inner(tool, args)[1]
    reason = problem(data)
    if not reason and evidence_role != "context" and analysis:
        from app.agent.analytical_routes import check_dates

        reason = check_dates(analysis, sent, data)
    if evidence_role == "context":
        if reason:
            ctx.routing.setdefault("context_issues", {}).setdefault(measure, set()).add(reason)
        return reason
    if not reason and (
        data in (None, [], {}, "")
        or (
            isinstance(data, dict)
            and any(data.get(k) == [] for k in ("rows", "records", "items", "data"))
            and not any(k in data for k in ("total", "summary", "totals"))
        )
    ):
        reason = "empty response without an explicit total"
    plan = multiplan.trace(ctx)
    if requested_metric:
        plan["semantic_reads"] = plan.get("semantic_reads", 0) + 1
    state = ctx.routing.setdefault("coverage", {})
    item = state.setdefault(measure, {"issues": set(), "evidence": set()})
    if reason:
        item["issues"].add(reason)
    else:
        item["evidence"].add(rid)
    plan["coverage_checks"] = plan.get("coverage_checks", 0) + 1
    plan["coverage_issues"] = sorted({r for i in state.values() for r in i["issues"]})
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


PLAIN = {
    "source returned only part of the requested data": "the source returned only part of the data",
    "source ignored requested filters": "the source did not apply every filter",
    "date bounds differ from the current request": "one source answered for different dates",
    "monthly source cannot isolate the requested days": "one source only has monthly figures",
    "empty response without an explicit total": "one source returned no rows",
    "source returned a sample": "the source returned a sample",
}


def caveat(text, reasons):
    """The written answer always stands. A gap the checks found is added as one short line, never put in its place."""
    if not reasons:
        return text
    if not (text or "").strip():
        return warning(reasons)
    notes = list(dict.fromkeys(PLAIN.get(r, r) for r in reasons))[:2]
    return text.rstrip() + "\n\n_Worth checking: " + "; ".join(notes) + "._"


def warning(reasons):
    return "Cannot verify the requested total. " + ". ".join(s.capitalize() for s in reasons) + "."


def guidance():
    from app.agent.read_context import ANSWER

    return (
        "\n" + ANSWER + "\nFor each requested measure choose a read covering its full scope and period, with explicit entity "
        "and date filters. If a result notes a gap (missing pages, an ignored filter, other dates), fix the call or try "
        "another read before reporting. If sources disagree for the same scope show both and say so. Never add up "
        "overlapping rows. Use this turn's evidence for current numbers. Do not repeat a successful read just to verify it."
    )
