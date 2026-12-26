import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agent import multiplan as mp
from app.agent import connector_plan as cp


@pytest.mark.asyncio
async def test_reads():
    ctx = SimpleNamespace(routing={})
    fetch = AsyncMock(return_value={"units": 15})
    await asyncio.gather(*(mp.once(ctx, k, fetch) for k in ("a", "a", "b")))
    assert fetch.await_count == 2
    ctx.routing["epoch"] = 1
    fetch.return_value = {"error": "retry"}
    await mp.once(ctx, "a", fetch)
    await mp.once(ctx, "a", fetch)
    assert fetch.await_count == 4


@pytest.mark.asyncio
async def test_shadow(monkeypatch):
    ctx = SimpleNamespace(user=SimpleNamespace(id="u"), agent=None, routing={}, connectors={})
    keys = [("a", "get_inventory"), ("b", "list_sales"), ("c", "delete_records")]
    mock = AsyncMock(return_value={"mode": "shadow", "answers": {"tool": {"value": "t1"}, "support": {"value": "t0"}}})
    monkeypatch.setattr(mp.decisions, "evaluate", mock)
    monkeypatch.setattr(cp, "record", AsyncMock())
    for _ in range(2):
        await mp.compare(ctx, "privatebrand inventory sales", dict.fromkeys(keys, {}), keys, dict.fromkeys(keys, 1))
    mock.assert_awaited_once()
    assert "privatebrand" not in str(mock.await_args)
    assert "delete_records" not in str(mock.await_args)
    assert ctx.routing["plan"]["suggested"] == ["b.list_sales", "a.get_inventory"]
    assert keys[0][0] == "a"


def test_totals_cover_unsampled_rows():
    ctx = SimpleNamespace(routing={})
    raw = [{"units": i} for i in range(120)]
    out = mp.analytics(ctx, raw, "r1")
    assert out["column_totals"]["units"] == sum(range(120))
    assert out["partial"] and len(raw) == 120 and out["result_id"] == "r1"


@pytest.mark.asyncio
async def test_indexed_read_plan(monkeypatch):
    from sqlalchemy.ext.asyncio import AsyncSession
    from app.agent import deep

    redis = AsyncMock()
    redis.get.return_value = None
    monkeypatch.setattr(cp, "get_redis", lambda: redis)
    monkeypatch.setattr(cp, "record", AsyncMock())
    monkeypatch.setattr(mp.decisions, "evaluate", AsyncMock(return_value={}))
    ctx = deep.RunContext(
        db=AsyncSession(),
        user=SimpleNamespace(id="u"),
        query="inventory and sales today",
        connectors={"gateway": SimpleNamespace(provider="mcp")},
    )
    hits = [
        SimpleNamespace(
            slug="gateway",
            connector_name="tools",
            tool_name=x,
            destructive=False,
            read_only=True,
            schema={},
            description="",
        )
        for x in ("a__get_sales", "b__get_inventory", "delete_sales")
    ]
    monkeypatch.setattr(deep, "search_tools", AsyncMock(return_value=hits))
    from app.agent.analysis_plan import Intent

    ctx.routing["analysis"] = Intent(operation="total", discovery="sales and inventory totals")
    result = await mp.prepare(ctx)
    assert "a__get_sales" in result and "b__get_inventory" in result and "delete_sales" not in result
    await asyncio.gather(*list(mp._RUNNING))  # it runs beside the reply, which never waits for it
    mp.decisions.evaluate.assert_awaited_once()
    del ctx.connectors["gateway"]
    assert await mp.prepare(ctx) == ""
    await ctx.db.close()


async def test_period_preflight_uses_capabilities_only(monkeypatch):
    from sqlalchemy.ext.asyncio import AsyncSession
    from app.agent import deep

    ctx = deep.RunContext(
        db=AsyncSession(),
        user=SimpleNamespace(id="u"),
        query="Acme shipments last 5 weeks",
        connectors={"data": SimpleNamespace(slug="data", provider="mcp", server_url="https://example.test")},
    )
    ctx.routing["period_request"] = True
    search = AsyncMock(
        return_value=[dict(connector_slug="data", tool_name=n) for n in ("get_shipments", "delete_orders")]
    )
    monkeypatch.setattr(cp, "refresh", AsyncMock())
    monkeypatch.setattr(deep, "_expand_gateway_catalog", AsyncMock(return_value=[]))
    monkeypatch.setattr(deep, "search_user_tools", search)
    monkeypatch.setattr(cp, "shortlist", AsyncMock(side_effect=lambda c, q, rows: rows))
    monkeypatch.setattr(
        deep,
        "get_user_tool_schema",
        AsyncMock(return_value={"parameters": {"properties": {"begin": {"type": "string"}}}}),
    )
    monkeypatch.setattr(deep, "call_user_tool", AsyncMock())
    assert "call_tool" in await mp.prepare(ctx)
    assert "Acme" not in search.await_args.args[1]
    a, b = ctx.routing["read_discovery"]
    assert a.tool_calls[0]["id"] == b.tool_call_id
    assert "begin" in b.content and "delete_orders" not in b.content
    deep.call_user_tool.assert_not_awaited()
    ctx.query = "delete shipments last 5 weeks"
    assert await mp.prepare(ctx) == ""
    search.assert_awaited_once()
    await ctx.db.close()


@pytest.mark.asyncio
async def test_a_slow_comparison_never_holds_up_the_search(monkeypatch):
    from app.agent import deep

    release = asyncio.Event()

    async def slow(*a, **k):
        await release.wait()
        return {}

    redis = AsyncMock()
    redis.get.return_value = None
    monkeypatch.setattr(cp, "get_redis", lambda: redis)
    monkeypatch.setattr(cp, "record", AsyncMock())
    monkeypatch.setattr(mp.decisions, "evaluate", slow)
    ctx = deep.RunContext(db=None, user=SimpleNamespace(id="u"), query="sales today", connectors={"gw": SimpleNamespace(provider="mcp")})
    rows = [dict(connector_slug="gw", tool_name=n, read_only=True) for n in ("get_sales", "get_daily_sales")]
    got = await asyncio.wait_for(cp.shortlist(ctx, "sales today", rows), 2)
    assert {r["tool_name"] for r in got} == {"get_sales", "get_daily_sales"}
    release.set()
    await asyncio.gather(*list(mp._RUNNING))
