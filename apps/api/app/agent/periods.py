"""Bounded time-series analytics over authorized results already held in this turn."""

import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, Field

from app.agent import coverage, connector_plan as cp, tables

DAY = timedelta(days=1)


class Series(BaseModel):
    result_id: str = Field(max_length=64)
    path: list[str] = Field(
        default_factory=list, max_length=10, description="Object keys to the daily rows. Empty selects the sole table."
    )
    date_field: str = Field(max_length=100, description="ISO calendar date column or array index")
    metrics: list[str] = Field(
        min_length=1,
        max_length=6,
        description="Additive numeric columns or indexes only, never rates, balances or cumulative totals.",
    )
    label: str = Field(min_length=1, max_length=100, description="Source and scope including units")
    dimensions: list[str] = Field(
        default_factory=list, max_length=4, description="Columns distinguishing disjoint rows within a day, if needed."
    )


class Trend(BaseModel):
    sources: list[Series] = Field(min_length=1, max_length=4)
    start: date
    end: date
    interval: Literal["day", "week", "month"]
    report_title: str | None = Field(
        default=None,
        max_length=120,
        description="Set to generate the downloadable HTML table and chart when a report is appropriate.",
    )


def hint(text, today):
    """Explicit relative calendar windows only. Other wording is interpreted by the model."""
    match = re.search(r"\b(?:past|last|previous)\s+(\d{1,3})\s+(?:completed?\s+)?(days?|weeks?|months?)\b", text, re.I)
    if re.search(r"\b(schedule|remind|publish|notify|send|book|delete|update|email|calendar)\b", text, re.I):
        return ""
    if not match and not re.search(
        r"\b(trends?|week(?:ly| over week)|month(?:ly| over month)|time series|day by day)\b", text, re.I
    ):
        return ""
    window = ""
    if (
        match
        and 1 <= int(match[1]) <= 104
        and not re.search(r"\b(rolling|through today|including|fiscal|so far)\b", text, re.I)
    ):
        count = int(match[1])
        unit = match[2].lower().rstrip("s")
        stop = today
        if unit == "week":
            stop -= timedelta(days=today.weekday())
            first = stop - timedelta(weeks=count)
        elif unit == "month":
            stop = today.replace(day=1)
            year, month = divmod(stop.year * 12 + stop.month - 1 - count, 12)
            first = date(year, month + 1, 1)
        else:
            first = stop - count * DAY
        window = f"Default {count} complete calendar {unit} periods {first} through {stop - DAY} inclusive. State this basis. Explicit user constraints override. "
    return (
        window
        + """For time trends, search for a source returning dated DAILY rows and additive measures for the whole range. Prefer one filtered range read per source over per-period calls. Confirm entity, grain, dates, units and filters. Use analyze_periods on stored result IDs for all buckets, changes, high/low and totals in one call. Use separate sources for non-equivalent definitions. Never sum overlapping scopes, percentages or snapshots. If the source has only totals, find dated rows or expand for another approach. Keep conflicting figures separate. For report output set report_title to get the local HTML chart and table and cite download_url. Do not recreate the attachment. Use expand_read_context when other tools or earlier history are needed."""
    )


def rows_for(data, path):
    for key in path:
        if not isinstance(data, dict) or coverage.incomplete(data) or data.get("args_ignored"):
            raise ValueError("Incomplete table or ignored filters")
        data = data[key]
    if not path and isinstance(data, dict):
        candidates = []

        def visit(node, depth):
            if depth > 8:
                return
            if isinstance(node, list) and node and isinstance(node[0], (dict, list)):
                candidates.append(node)
            elif isinstance(node, dict):
                for child in node.values():
                    visit(child, depth + 1)

        visit(data, 0)
        if len(candidates) != 1:
            raise ValueError("Specify the path to exactly one daily table")
        data = candidates[0]
    if not isinstance(data, list) or not 1 <= len(data) <= 10000:
        raise ValueError("Need 1–10000 daily rows per table")
    return data


def bucket(day, interval):
    if interval == "week":
        return day - timedelta(days=day.weekday())
    if interval == "month":
        return day.replace(day=1)
    return day


def number(x):
    if isinstance(x, bool) or len(str(x)) > 48:
        raise ValueError("Missing or invalid measure")
    v = Decimal(str(x))
    if not v.is_finite() or abs(v) > 10**16 or v.as_tuple().exponent < -8:
        raise ValueError("Non-finite or unsupported precision")
    return v


def analyze(data, series, plan):
    from app.agent.jsonsize import fits

    if not cp.valid(data) or coverage.incomplete(data) or not fits(data, 4_000_000):
        raise ValueError("Incomplete or oversized source. Narrow the read or request complete pages.")
    if isinstance(data, dict) and (data.get("args_ignored") or data.get("saved_to_computer_dir")):
        raise ValueError("Source ignored filters or only a preview is available")
    fields = [series.date_field, *series.metrics, *series.dimensions]
    if len(set(fields)) != len(fields):
        raise ValueError("Expected distinct columns")
    span = (plan.end - plan.start).days + 1
    if not 1 <= span <= 1096:
        raise ValueError("Choose 1–1096 days")
    groups = {}
    seen = set()
    days = set()
    for row in rows_for(data, series.path):
        raw = tables._cell(row, series.date_field)
        if not isinstance(raw, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d", raw):
            raise ValueError("Use ISO date rows in the requested timezone")
        d = date.fromisoformat(raw)
        if not plan.start <= d <= plan.end:
            raise ValueError("Date outside the requested range. Check the source filters.")
        dimensions = tuple(tables._cell(row, k) for k in series.dimensions)
        if None in dimensions or (d, dimensions) in seen:
            raise ValueError("Duplicate or missing grain. Select disjoint dimensions or a daily summary.")
        seen.add((d, dimensions))
        days.add(d)
        key = max(plan.start, bucket(d, plan.interval))
        values = groups.setdefault(key, [Decimal(0)] * len(series.metrics))
        for i, m in enumerate(series.metrics):
            values[i] += number(tables._cell(row, m))
    if len(days) != span:
        raise ValueError(f"Missing {span - len(days)} calendar days. Do not infer zero sales or activity.")
    if len(groups) > 104:
        raise ValueError("At most 104 buckets. Use a larger interval.")
    keys = sorted(groups)
    rows = []
    previous = None
    for i, k in enumerate(keys):
        end = keys[i + 1] - DAY if i + 1 < len(keys) else plan.end
        values = groups[k]
        changes = (
            [round(float((v - p) * 100 / abs(p)), 2) if p else None for v, p in zip(values, previous)]
            if previous
            else [None] * len(values)
        )
        rows.append([str(k), str(end), *map(float, values), *changes])
        previous = values
    stats = []
    for i, metric in enumerate(series.metrics):
        stats.append(
            dict(
                metric=metric,
                total=float(sum(v[i] for v in groups.values())),
                peak=str(max(keys, key=lambda k: groups[k][i])),
                low=str(min(keys, key=lambda k: groups[k][i])),
            )
        )
    return dict(
        title=series.label,
        columns=["Start", "End", *series.metrics, *[m + " change %" for m in series.metrics]],
        rows=rows,
        stats=stats,
        days=len(days),
    )


def tool(ctx):
    from langchain_core.tools import StructuredTool

    async def analyze_periods(**kwargs):
        from app.agent import deep, computer_harness, multiplan

        plan = Trend.model_validate(kwargs)
        outputs = []
        sources = []
        try:
            for spec in plan.sources:
                record = next((r for r in ctx.results if r.get("result_id") == spec.result_id), None)
                if not record or record.get("coverage_issue") or not record.get("analytics_read"):
                    raise ValueError("Need a complete authorized read from this turn. Check result_id and coverage.")
                columns = (record.get("profile") or {}).get("columns") or {}
                if any(columns.get(metric, {}).get("summation") == "non-additive" for metric in spec.metrics):
                    raise ValueError("Cannot sum a non-additive measure. Use its additive components.")
                outputs.append(analyze(record["data"], spec, plan))
                sources.append(record["source_tool"])
        except (ValueError, KeyError, IndexError, TypeError, InvalidOperation) as exc:
            return {
                "error": str(exc)[:200],
                "next": "Inspect saved results for exact path and columns or expand for a complete source.",
            }
        out = dict(interval=plan.interval, sources=sources, series=outputs)
        ctx.derived.append(dict(source_tool="analyze_periods", args=plan.model_dump(mode="json"), data=out.copy()))
        ctx.used_tools.append("analyze_periods")
        multiplan.trace(ctx)["periods"] = sum(len(t["rows"]) for t in outputs)
        if plan.report_title and not coverage.unresolved(ctx):
            slug = computer_harness.computer_slug(ctx)
            if slug and getattr(ctx.connectors[slug], "provider", "") == "daytona":
                charts = [
                    dict(
                        type="line",
                        title=t["title"] + " — " + t["columns"][2],
                        labels=[r[0] for r in t["rows"]],
                        series=[dict(name=t["columns"][2], values=[r[2] for r in t["rows"]])],
                    )
                    for t in outputs
                ]
                report = await deep.call_user_tool(
                    ctx,
                    slug,
                    "write_analytics_report",
                    dict(
                        title=plan.report_title,
                        period=f"{plan.start} – {plan.end}",
                        source=", ".join(sources),
                        tables=outputs,
                        charts=charts,
                    ),
                )
                if isinstance(report, dict):
                    out["report"] = {k: report[k] for k in ("filename", "download_url", "error") if k in report}
        return out

    return StructuredTool.from_function(
        coroutine=analyze_periods,
        name="analyze_periods",
        args_schema=Trend,
        description="Compute day/week (Monday)/month trends, changes, totals and extremes across complete daily tables already read this turn. One row per day or disjoint dimension. Separate sources never combined. Use report_title for a worker-generated HTML chart and table.",
    )
