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
    # Words don't decide: the model reads every message and says which ones are no data question.
    mock.return_value = NS(choices=[NS(message=NS(content='{"operation": "other"}'))])
    assert not await ap.infer(None, "send shipments last 23 days", today)
    assert mock.await_count == 2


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
    assert not coverage.problem({"rows": [{"demand": 4}]})  # what a breakdown can answer is the model's call
    assert coverage.problem({"rows": [{"demand": 4}], "has_more": True})


def test_semantic_breakdown_handles_subset_role():
    ctx, _ = fixture()
    ctx.query = "regional demand"
    args = (ctx, "get_top_items", "get_top_items", {}, {"rows": [{"demand": 4}]}, "facts", "demand", "subset")
    assert not coverage.check(*args)
    ctx.routing.pop("analysis")
    assert not coverage.check(*args)


def paired():
    from copy import deepcopy

    ctx, g = fixture()
    ctx.results[0]["data"].update(currency="USD", definition="net")
    ctx.results.append(dict(deepcopy(ctx.results[0]), result_id="second"))
    return ctx, g, g.model_copy(update={"result_id": "second"})


def test_compare_full_before_preview():
    ctx, a, b = paired()
    assert ap.reconcile(ctx, a, b)["status"] == "observed agreement"
    ctx.results[-1]["data"]["rows"][0]["cost"] = "3.50"
    result = ap.reconcile(ctx, a, b)
    assert result["status"] == "discrepancy"
    assert result["observed_differences"][0]["right_minus_left"] == ["1.40"]
    ctx.results[-1]["data"]["currency"] = "EUR"
    assert ap.reconcile(ctx, a, b)["status"] == "scope needs review"
    ctx.results[-1]["data"]["has_more"] = True
    with pytest.raises(ValueError):
        ap.reconcile(ctx, a, b)


def test_missing_groups_are_unknown():
    ctx, a, b = paired()
    a.dimensions = b.dimensions = ["id"]
    ctx.results[-1]["data"]["rows"].pop(0)
    assert ap.reconcile(ctx, a, b)["observed_differences"] == [{"group": (1,), "only_in": "facts"}]
    with pytest.raises(ValueError):
        ap.reconcile(ctx, a, a)


@pytest.mark.asyncio
async def test_compare_tool(monkeypatch):
    ctx, a, b = paired()
    monkeypatch.setattr(ap.cp, "refresh", AsyncMock())
    result = await ap.reconciliation_tool(ctx).ainvoke({"left": a.model_dump(), "right": b.model_dump()})
    assert result["status"] == "observed agreement"


def test_an_analysis_question_sees_as_many_rows_as_any_other():
    from app.agent import multiplan

    ctx, _ = fixture()
    data = {"rows": [{"id": i, "units": i} for i in range(30)]}  # a 30-row answer used to be cut to 6 rows here
    shown = multiplan.analytics(ctx, data, "facts")
    assert not shown.get("partial") and len(shown["rows"]["rows"]) == 30
    assert len(data["rows"]) == 30


def test_compare_beyond_display_limit():
    ctx, a, b = paired()
    for i in (0, 2):
        ctx.results[i]["data"]["rows"] = [dict(id=n, cost=n + 1, day="2026-12-12") for n in range(130)]
    a.dimensions = b.dimensions = ["id"]
    ctx.results[2]["data"]["rows"][0]["cost"] = 2
    assert ap.reconcile(ctx, a, b)["difference_count"] == 1
    a.dimensions = b.dimensions = []
    assert ap.reconcile(ctx, a, b)["observed_differences"][0]["right_minus_left"] == ["1"]


def test_discovery_warning_requires_primary_facts():
    ctx, _ = fixture()
    ctx.query = "regional demand"
    ctx.routing["analysis"] = ap.Intent(operation="total")
    assert coverage.check(ctx, "get_top_items", "get_top_items", {}, {"rows":[{"code":"a"}],"hasMore":True}, "ids", "demand", "context")
    assert coverage.unresolved(ctx)
    coverage.check(ctx, "get_demand", "get_demand", {}, {"demand": 8}, "primary", "demand", "overall")
    assert not coverage.unresolved(ctx)
    coverage.check(ctx, "get_top_items", "get_top_items", {}, {"rows":[{"code":"b"}],"hasMore":True}, "facts", "regional", "subset")
    assert coverage.unresolved(ctx)


@pytest.mark.asyncio
async def test_planner_timeout_keeps_date_filter_without_forcing_series(monkeypatch):
    from app import llm
    monkeypatch.setattr(llm,"chat_complete",AsyncMock(side_effect=TimeoutError))
    monkeypatch.setattr(llm,"small_model",lambda:"mock")
    plan=await ap.infer(None,"regional sales last 16 days",today)
    assert plan.operation=="other" and plan.start==date(2026,12,8)
