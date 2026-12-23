from datetime import date
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import pytest
from app.agent import analysis_plan as ap, coverage, deep

today = date(2026, 12, 23)


def fixture():
    ctx = deep.RunContext(db=None, user=NS(id="id"), connectors={})
    ctx.routing["analysis"] = ap.Intent(operation="group", start=date(2026, 12, 1), end=today)
    ctx.results = [
        dict(
            result_id="facts",
            analytics_read=True,
            data={
                "rows": [
                    dict(id=1, cost="2.10", day="2026-12-02"),
                    dict(id=2, cost="1.20", day="2026-12-20"),
                    dict(id=3, cost="7", day="2026-11-30"),
                ]
            },
        ),
        dict(result_id="labels", analytics_read=True, data=[dict(k=1, region="east"), dict(k=2, region="east")]),
    ]
    spec = ap.Group(
        result_id="facts",
        lookup_id="labels",
        key="id",
        lookup_key="k",
        dimensions=["lookup.region"],
        measures=["cost"],
        date_field="day",
    )
    return ctx, spec


@pytest.mark.asyncio
async def test_grouping_by_meaning(monkeypatch):
    from app import llm

    plan = ap.Intent(operation="group", entity="Sunbeam", variants=["Sun Beam", "Other"], dimensions=["region"])
    mock = AsyncMock(return_value=NS(choices=[NS(message=NS(content=plan.model_dump_json()))]))
    monkeypatch.setattr(llm, "chat_complete", mock)
    monkeypatch.setattr(llm, "small_model", lambda: "mock")
    parsed = await ap.infer(None, "Sunbeam shipments last 23 days region wose", today)
    assert parsed.variants == ["Sun Beam"] and parsed.operation == "group"
    assert parsed.start == date(2026, 12, 1) and parsed.end == today
    assert ap.dates("last 23 complete days", today, plan) == (date(2026, 11, 30), date(2026, 12, 22))
    assert ap.dates("last 2 weeks", today, plan) == (date(2026, 12, 7), date(2026, 12, 20))
    assert not await ap.infer(None, "send shipments last 23 days", today)
    mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_unique_join_filtered_sum():
    ctx, g = fixture()
    out = await ap.tool(ctx).ainvoke(g.model_dump())
    assert out["totals"] == {"cost": "3.30"} and out["matched"] == 2
    assert out["groups"][0]["values"] == ("east",)
    assert ctx.derived and ctx.routing["grouped"]


@pytest.mark.parametrize(
    "issue",
    ["duplicate", "missing", "ignored", "paged", "empty", "sample", "conflict", "nonadditive", "cap", "untrusted"],
)
def test_fail_closed(issue):
    c, g = fixture()
    data = c.results[0]["data"]
    if issue == "duplicate":
        c.results[1]["data"].append(dict(k=1, region="west"))
    if issue == "missing":
        del data["rows"][0]["cost"]
    if issue == "ignored":
        data["args_ignored"] = True
    if issue == "paged":
        data["has_more"] = True
    if issue == "empty":
        data["rows"] = []
    if issue == "sample":
        data["is_sample"] = True
    if issue == "conflict":
        g.date_field = None
        data["rows"].pop()
        data["start_date"] = "2026-10-01"
    if issue == "nonadditive":
        c.results[0]["profile"] = {"columns": {"cost": {"summation": "non-additive"}}}
    if issue == "cap":
        c.results[0]["args"] = {"limit": 3}
    if issue == "untrusted":
        c.injections.append("stop")
    with pytest.raises(ValueError):
        ap.compute(c, g)


def test_grain_guidance_does_not_clear_pagination():
    args = ("regional demand", "get_top_items", {})
    assert coverage.problem(*args, {}, today)
    assert not coverage.problem(*args, {}, today, grouped=True)
    assert coverage.problem(*args, {"has_more": True}, today, grouped=True)


def test_semantic_breakdown_handles_subset_role():
    ctx, _ = fixture()
    ctx.query = "regional demand"
    args = (ctx, "get_top_items", "get_top_items", {}, {"rows": [{"demand": 4}]}, "facts", "demand", "subset")
    assert not coverage.check(*args)
    ctx.routing.pop("analysis")
    assert coverage.check(*args)
