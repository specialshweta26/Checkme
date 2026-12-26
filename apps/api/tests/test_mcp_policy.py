import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agent import deep, multiplan
from app.connectors import mcp_policy as policy
from app.routing.retrieve import resolve_call_args


@pytest.fixture
def connector(monkeypatch):
    monkeypatch.setattr(policy, "metric", AsyncMock())
    return SimpleNamespace(id="one", user_id=1, slug="sample", server_url="https://api.example.test", kind="mcp")


async def test_parallel_reads_and_circuit_isolation(connector):
    current = maximum = 0

    async def read():
        nonlocal current, maximum
        current += 1
        maximum = max(maximum, current)
        await asyncio.sleep(0.01)
        current -= 1
        return 1

    with policy.reading("list_items"):
        assert sum(await asyncio.gather(*(policy.run(connector, "list_items", {}, read) for i in range(12)))) == 12
        assert maximum == 8
    with policy.reading("get_stock"):
        fail = AsyncMock(side_effect=ConnectionError("connection closed"))
        for _ in range(3):
            with pytest.raises(ConnectionError):
                await policy.run(connector, "execute", {}, fail)
        with pytest.raises(RuntimeError, match="cooling down"):
            await policy.run(connector, "execute", {}, fail)
        assert fail.await_count == 3
        connector.user_id = 2
        assert await policy.run(connector, "execute", {}, read) == 1
        connector.user_id = 1
    assert await policy.run(connector, "execute", {}, read) == 1


def test_half_open_and_adaptive_deadline():
    h = policy.Health()
    assert h.budget(600, True) == 45
    for _ in range(5):
        h.success(1)
    assert h.budget(600, False) == 90
    assert h.budget(60, False) == 60
    for _ in range(3):
        h.fail(1)
    assert not h.admit(30)
    assert h.admit(32) and not h.admit(33)


async def test_simultaneous_schema_discovery(connector):
    fetch = AsyncMock(return_value={"candidates": [{"name": "get_stock"}]})
    ctx = SimpleNamespace(routing={}, gateway_surface={}, gateway_args={}, call_impl=fetch)

    async def lookup():
        return await deep._catalog_search(ctx, connector, "gateway__tool_search", {"query": "stock"})

    await asyncio.gather(lookup(), lookup())
    assert fetch.await_count == 1
    connector.credentials_enc = "new auth"
    await lookup()
    assert fetch.await_count == 2
    ctx.gateway_surface[connector.slug] = {"search_schema": {"required": ["query"]}}
    assert (await deep._catalog_search(ctx, connector, "gateway__tool_search", {"query": " "}))["not_run"]
    assert fetch.await_count == 2


async def test_inflight_failure_shared_but_not_cached():
    ctx = SimpleNamespace(routing={})
    calls = 0

    async def fail():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        raise ConnectionError()

    outcomes = await asyncio.gather(*(multiplan.once(ctx, "same", fail) for _ in range(3)), return_exceptions=True)
    assert all(isinstance(e, ConnectionError) for e in outcomes) and calls == 1
    assert await multiplan.once(ctx, "same", AsyncMock(return_value={"rows": [1]})) == {"rows": [1]}


def test_declared_source_controls_only():
    schema = {
        "properties": {"query": {"type": "string"}, "groupBy": {"type": "array"}, "token": {"type": "string"}},
        "required": ["query"],
    }
    assert policy.aggregate_options(schema) == {"groupBy": {"type": "array"}}
    assert resolve_call_args(schema, "get_sales") == {"query": "get_sales"}
    assert policy.validate_required(schema, {"query": ""}) == ["query"]


def test_public_timing_excludes_private_values():
    data = policy.public_timing(
        {"timing": {"reply_ms": 3210, "llm_calls": 2, "calls": [{"ms": 715, "args": "private"}, {"cached": True}]}}
    )
    assert data == {"performance": {"elapsed": 3210, "model_calls": 2, "calls": 2, "connector": 715, "cached": 1}}
    assert policy.public_timing({}) == {}


async def test_a_catalog_search_does_not_wait_behind_a_long_table(connector):
    done = asyncio.Event()

    async def page():
        await done.wait()
        return 1

    async def search():
        return "found"

    async def read():
        with policy.reading("get_rows"):
            return await policy.run(connector, "get_rows", {}, page)

    pages = [asyncio.create_task(read()) for _ in range(12)]
    await asyncio.sleep(0.01)
    with policy.reading("tool_search", "catalog"):
        assert await asyncio.wait_for(policy.run(connector, "tool_search", {}, search), 1) == "found"
    done.set()
    assert sum(await asyncio.gather(*pages)) == 12
