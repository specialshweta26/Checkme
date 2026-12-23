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
