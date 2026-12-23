from datetime import date, timedelta
from types import SimpleNamespace as NS
import pytest
from app.agent import periods as p

start = date(2025, 12, 29)
data = [{"day": str(start + timedelta(days=i)), "amount": i // 7 + 1, "qty": 0} for i in range(84)]
spec = p.Series(result_id="r1", date_field="day", metrics=["amount", "qty"], label="daily")
plan = p.Trend(start=start, end=start + timedelta(days=83), interval="week", sources=[spec])


def test_full_period():
    out = p.analyze({"items": data[::-1]}, spec, plan)
    assert len(out["rows"]) == 12 and out["days"] == 84
    assert out["rows"][1][2:] == [14, 0, 100, None]
    assert out["stats"][0]["total"] == 546
    assert out["stats"][0]["peak"] == "2026-03-16"
    assert "2025-12-29 through 2026-03-22" in p.hint("demand trend last 12 weeks", date(2026, 3, 25))
    assert "2025-11-01 through 2026-01-31" in p.hint("last 3 months", date(2026, 2, 13))


@pytest.mark.parametrize(
    "bad",
    [
        data[1:],
        data + [data[0]],
        dict(rows=data, has_more=True),
        dict(a=data, b=data),
        [dict(data[0], amount="NaN")] + data[1:],
    ],
)
def test_reject(bad):
    with pytest.raises(ValueError):
        p.analyze(bad, spec, plan)


@pytest.mark.asyncio
async def test_tool_and_report(monkeypatch):
    from app.agent import deep
    from app.connectors.analytics_report import render_report

    c = NS(
        routing={},
        used_tools=[],
        derived=[],
        connectors={"computer": NS(provider="daytona")},
        results=[dict(data=data, result_id="r1", source_tool="service.read", analytics_read=True)],
    )

    async def report(ctx, slug, name, args):
        assert name == "write_analytics_report"
        assert b"2026-03-16" in render_report(args).data
        return {"filename": "chart.html"}

    monkeypatch.setattr(deep, "call_user_tool", report)
    out = await p.tool(c).ainvoke({**plan.model_dump(mode="json"), "report_title": "Demand"})
    assert out["report"]["filename"] == "chart.html"
    assert c.derived[0]["data"]["series"][0]["days"] == 84
    c.results[0]["coverage_issue"] = "subset"
    assert "error" in await p.tool(c).ainvoke(plan.model_dump(mode="json"))


def test_nested_partial_or_ignored_filter():
    nested = spec.model_copy(update={"path": ["nested", "rows"]})
    for node in ({"hasMore": True}, {"args_ignored": True}):
        with pytest.raises(ValueError):
            p.analyze({"nested": {"rows": data, **node}}, nested, plan)
    assert p.hint("schedule weekly check", start) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["", "partial", "changed", "mismatch", "wrong_bounds"])
async def test_summary_reconciliation(monkeypatch, failure):
    from app.agent import deep

    conn = NS(provider="mcp", server_url="https://example.test")
    record = dict(
        result_id="r1",
        args=dict(begin=str(start), finish=str(plan.end), region="East"),
        source_tool="source.get_summary",
        data=dict(totals=dict(amount=546)),
        analytics_read=True,
        connector_slug="source",
        tool_name="get_summary",
        period_revision=p.cp.revision(conn),
    )
    c = NS(
        db=None,
        connectors={"source": conn},
        results=[record],
        used_tools=[],
        derived=[],
        pending=[],
        injections=[],
        routing={},
    )

    active = peak = 0

    async def fetch(ctx, slug, name, args):
        import asyncio

        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        active -= 1
        assert p.EXPECTED_READ.get() == (slug, name, record["period_revision"])
        assert args["region"] == "East"
        assert date.fromisoformat(args["finish"]) - date.fromisoformat(args["begin"]) == timedelta(days=6)
        amount = sum(row["amount"] for row in data if args["begin"] <= row["day"] <= args["finish"])
        result = {**record, "args": args, "data": {"totals": {"amount": amount + int(failure == "mismatch")}}}
        if failure == "partial":
            result["data"]["partial"] = True
        if failure == "changed":
            result["period_revision"] = "different"
        ctx.results.append(result)

    monkeypatch.setattr(deep, "call_user_tool", fetch)
    params = dict(
        result_id="r1",
        start=str(start),
        end=str(plan.end),
        interval="week",
        start_key="begin" if failure != "wrong_bounds" else "wrong",
        end_key="finish",
        metrics=["totals.amount"],
        label="Revenue",
    )
    out = await p.summary_tool(c).ainvoke(params)
    assert p.EXPECTED_READ.get() is None and active == 0
    if not failure:
        assert peak == 4
    if failure:
        assert out.get("error") and not c.derived
    else:
        assert out["series"][0]["reconciled"] and len(c.results) == 13
        assert out["series"][0]["stats"][0]["total"] == 546
        repeated = await p.summary_tool(c).ainvoke(params)
        assert repeated["series"][0]["reconciled"] and len(c.results) == 13


def test_decimal_noise_and_range_metadata():
    assert p.number(0.1 + 0.2) == p.Decimal("0.30000000000000004")
    assert p.period_fields(
        "get_summary",
        {"begin": "2026-04-01", "finish": "2026-04-30", "region": "East"},
        {"computed": {"value": 5}, "raw": "dont include"},
    ) == {"date_arguments": ["begin", "finish"], "numeric_paths": ["computed.value"]}


def test_render_verified_table():
    series = p.analyze({"items": data}, spec, plan)
    c = NS(
        derived=[dict(source_tool="analyze_periods", data={"series": [series]})], pending=[], injections=[], routing={}
    )
    text = p.render_table(c, "Summary\n[[period_table]]")
    assert text.count("\n| 202") == 12 and "2026-03-22 | 84 |" in text
    c.pending.append("approval")
    assert not p.render_table(c, "[[period_table]]")
