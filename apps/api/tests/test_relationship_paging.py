import json
from types import SimpleNamespace as NS
import pytest
from app.agent import tables, profiling, deep, coverage, analysis_plan as ap


def test_different_keys_and_types():
    old = [dict(result_id="lookup", analytics_read=True, data=[{"sku": v} for v in ("aa", "bb")])]
    rows = [{"item": v, "qty": i} for i, v in enumerate(("aa", "bb", "bb"))]
    assert profiling.relationships(rows, old) == [
        dict(column="item", other_result="lookup", other_column="sku", overlap=2, unique_in_sample="other")
    ]
    old[0]["data"] = [{"sku": "1"}, {"sku": "2"}]
    assert not profiling.relationships(rows, old)
    old[0]["data"] = rows
    assert not profiling.relationships([{"item": r["item"]} for r in rows], old)


@pytest.mark.asyncio
async def test_gateway_cursor_and_grouping(monkeypatch):
    async def invoke(db, user, conn, tool, args, attachments):
        assert json.loads(args["arguments"]) == {"region": "x", "cursor": "next", "limit": 2}
        return {"rows": [{"a": 3}], "hasMore": False}

    monkeypatch.setattr(deep, "invoke_named", invoke)
    ctx = deep.RunContext(db=None, user=NS(id="id"), connectors={})
    args = {"arguments": json.dumps({"region": "x", "limit": 2})}
    data = await deep._read_all_pages(
        ctx, NS(), "gateway__execute", args, {"rows": [{"a": 1}, {"a": 2}], "nextCursor": "next", "hasMore": True}
    )
    assert not coverage.incomplete(data)
    ctx.results = [dict(result_id="r1", analytics_read=True, data=data, args=args, tool_name="gateway__execute")]
    g = ap.Group(result_id="r1", dimensions=[], measures=["a"])
    assert ap.compute(ctx, g)["totals"] == {"a": "6"}
    data.pop("pages_fetched")
    with pytest.raises(ValueError):
        ap.compute(ctx, g)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["window", "offset", "cursor"])
async def test_bad_page_cannot_finish(mode):
    first = {"rows": [1, 2], "hasMore": True, "offset": 0, "limit": 3 if mode == "window" else 2}
    if mode == "cursor":
        first["next_cursor"] = "same"

    async def call(args):
        return first

    out = await tables.all_pages(first, {}, call)
    assert coverage.incomplete(out)


@pytest.mark.asyncio
async def test_unknown_count_short_middle():
    async def call(args):
        at = args["offset"]
        return {"offset": at, "rows": list(range(at, min(7, at + (1 if at == 4 else 2)))), "hasMore": at < 5}

    out = await tables.all_pages(await call({"offset": 0}), {}, call)
    assert out["rows"] == list(range(7)) and not coverage.incomplete(out)


@pytest.mark.asyncio
async def test_nested_metadata():
    async def call(args):
        at = args["offset"]
        return {"rows": [at], "pagination": {"offset": at, "limit": 1, "totalCount": 3, "hasMore": at < 2}}

    out = await tables.all_pages(await call({"offset": 0}), {}, call)
    assert out["rows"] == [0, 1, 2] and not coverage.incomplete(out)


def test_ranked_report_requires_proven_scope():
    from datetime import date

    ctx = deep.RunContext(db=None, user=NS(id="id"), connectors={}, query="Pine Ridge sales November")
    ctx.routing["analysis"] = ap.Intent(
        operation="total", entity="Pine Ridge", start=date(2026, 11, 1), end=date(2026, 11, 30)
    )
    data = dict(search="Pine Ridge", month="2026-11", totalRows=1, hasMore=False, rows=[{"amount": 10}])

    def check(value):
        return coverage.check(
            ctx, "get_top_items", "get_top_items", {"search": "Pine Ridge"}, value, "r1", "sales", "overall"
        )

    assert check(dict(data, month="2026-10"))
    assert check(dict(data, hasMore=True))
    assert check(dict(data, totalRows=2))
    assert check(dict(data, search="all"))
    assert check(dict(data, sampled=True))
    assert not check(data)
    assert not coverage.unresolved(ctx)


@pytest.mark.asyncio
async def test_named_month_routes_unfamiliar_metric(monkeypatch):
    from datetime import date
    from unittest.mock import AsyncMock
    from app import llm

    reply = NS(
        choices=[
            NS(message=NS(content='{"operation":"total","entity":"Riverbank","start":"2026-08-01","end":"2026-08-31"}'))
        ]
    )
    monkeypatch.setattr(llm, "chat_complete", AsyncMock(return_value=reply))
    monkeypatch.setattr(llm, "small_model", lambda: "mock")
    plan = await ap.infer(None, "Riverbank throughput for Aug", date(2026, 12, 23))
    assert plan.operation == "total" and plan.start == date(2026, 8, 1)
    assert coverage.intent("Riverbank sale for Aug month")


@pytest.mark.asyncio
async def test_full_local_count_does_not_end_windows(monkeypatch):
    monkeypatch.setattr(tables, "_limits", lambda: (10, 100, 2, 2))

    async def call(args):
        at = args["offset"]
        rows = {0: [1, 2], 2: [], 4: [3]}.get(at, [])
        return dict(rows=rows, offset=at, limit=2, totalRows=len(rows), hasMore=at < 4)

    out = await tables.all_pages(await call({"offset": 0}), {}, call)
    assert out["rows"] == [1, 2, 3] and not coverage.incomplete(out)


def test_scoped_evidence_is_distinct_from_overall_total():
    ctx = deep.RunContext(db=None, user=NS(id="id"), connectors={})
    data = {"matched": 2, "rows": [{"type": "a", "units": 3}, {"type": "b", "units": 7}]}
    ctx.query = "Riverbank volume"
    ctx.results = [
        dict(
            result_id="r",
            args={"query": "Riverbank"},
            analytics_read=True,
            data=data,
            coverage_issue="specialized breakdown cannot establish the overall figure",
        )
    ]
    ctx.derived = [dict(source_tool="aggregate_result", args=dict(result_id="r", sums=["units"], where={"type": "a"}))]
    assert "units 3" in coverage.subtotal(ctx) and "unverified" in coverage.subtotal(ctx)
    data["matched"] = 3
    assert not coverage.subtotal(ctx)
    data.update(matched=2, hasMore=True)
    assert not coverage.subtotal(ctx)


@pytest.mark.asyncio
async def test_read_budget_and_stale_preview():
    from app.agent.read_context import ReadContext
    from langchain_core.messages import ToolMessage, HumanMessage, SystemMessage
    from langchain.agents.middleware import ModelRequest

    ctx = deep.RunContext(db=None, user=NS(id="u"), connectors={})
    ctx.routing.update(analysis=ap.Intent(operation="total"), read_model_calls=7)
    old = ToolMessage(
        name="call_tool",
        tool_call_id="id",
        content=json.dumps({"result_id": "r1", "scope_warning": "incomplete", "source_data": ["a" * 4000]}),
    )
    req = ModelRequest(
        model=None,
        tools=[{"name": "call_tool"}],
        messages=[old, HumanMessage(content="a"), HumanMessage(content="b")],
        system_message=SystemMessage(content="original"),
    )

    async def handler(request):
        assert not request.tools
        assert "original" in request.system_message.content
        assert len(request.messages[0].content) < 500 and "incomplete" in request.messages[0].content
        assert request.messages[0].tool_call_id == "id"
        return "ok"

    assert await ReadContext(ctx).awrap_model_call(req, handler) == "ok"
    assert len(old.content) > 4000


def test_empty_read_retry_only_for_search():
    ctx = deep.RunContext(db=None, user=NS(id="u"), connectors={})
    ctx.routing["analysis"] = ap.Intent(operation="group", entity="Rivermist", variants=["Other", "River Mist"])
    rec = dict(
        analytics_read=True, tool_name="get_items", args={"search": "Rivermist", "month": "2026-05"}, data={"items": []}
    )
    assert ap.spacing_retry(ctx, dict(rec, data={"items": [], "hasMore": True})) is None
    assert ap.spacing_retry(ctx, dict(rec, args={"account": "Rivermist"})) is None
    assert ap.spacing_retry(ctx, rec) == {"search": "River Mist", "month": "2026-05"}
    assert ap.spacing_retry(ctx, rec) is None
