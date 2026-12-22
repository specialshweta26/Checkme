import asyncio
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

import httpx
import pytest

from app.agent import connector_plan as cp
from app.agent import deep
from app.routing.retrieve import nested_tool_rows


def context():
    conns = {
        s: Obj(slug=s, provider=s, kind="builtin", id=s, name=s, alias=None) for s in ("gmail", "outlook", "composio")
    }
    return deep.RunContext(
        db=None, user=Obj(id="uid"), connectors=conns, agent=Obj(id="a"), toolkit_assignments={"github": ["other"]}
    )


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    redis = AsyncMock()
    redis.get.return_value = None
    monkeypatch.setattr(cp, "get_redis", lambda: redis)
    monkeypatch.setattr(cp, "record", AsyncMock())
    monkeypatch.setattr(cp.decisions, "evaluate", AsyncMock(return_value={}))
    return redis


def row(slug, name):
    return {
        "connector_slug": slug,
        "tool_name": name,
        "read_only": True,
        "parameters": {"limit": "number"},
        "description": "calendar events",
    }


@pytest.mark.asyncio
async def test_rank_permissions_shadow_and_scope(isolate):
    ctx = context()
    rows = [
        row("composio", "GITHUB_LIST_EVENTS"),
        row("external", "list_events"),
        row("gmail", "send_message"),
        row("gmail", "list_events"),
        row("outlook", "list_events"),
    ] + [row("gmail", f"get_item_{n}") for n in range(8)]
    cp.decisions.evaluate.return_value = {"mode": "shadow", "answers": {"tool": {"value": "t1"}}}
    short = await cp.shortlist(ctx, "list calendar events", rows)
    assert len(short) == 5 and short[0]["connector_slug"] == "gmail"
    assert "parameters" not in short[2] and short[4]["more_tools"] == 6
    cp.decisions.evaluate.assert_awaited_once()
    await cp.completed(ctx, "outlook", "list_events", {"events": []})
    key = isolate.set.await_args.args[0]
    isolate.get.return_value = isolate.set.await_args.args[1].encode()
    assert (await cp.shortlist(ctx, "list calendar events", rows))[0]["connector_slug"] == "outlook"
    ctx.user.id = "other"
    await cp.shortlist(ctx, "list calendar events", rows)
    assert isolate.get.await_args.args[0] != key
    wide = await cp.shortlist(ctx, "list calendar events", rows, broad=True)
    assert len(wide) == 11 and all(r["connector_slug"] in {"gmail", "outlook"} for r in wide)


@pytest.mark.asyncio
async def test_bad_reads_do_not_train(isolate):
    ctx = context()
    await cp.shortlist(ctx, "list events", [row("gmail", "list_events")])
    for result in ({"error": "failed"}, {"partial": True}, {"ok": False}, {"isError": True}):
        await cp.completed(ctx, "gmail", "list_events", result)
    isolate.set.assert_not_awaited()


def test_gateway():
    result = nested_tool_rows("x", "name", [{"public_name": "delete_account", "destructive": True}], "execute", [])
    assert result[0]["destructive"] and not result[0]["read_only"]


@pytest.mark.asyncio
async def test_catalog(monkeypatch):
    ctx = context()
    monkeypatch.setattr(
        deep, "search_user_tools", AsyncMock(return_value=[row("gmail", "delete_event"), row("gmail", "list_events")])
    )
    text = "Find the best read-only tool for finding calendar events. Return only the tool name."
    assert (await cp.direct(ctx, text))["text"] == "list_events"
    ctx.untrusted_seen = True
    assert await cp.direct(ctx, text) is None
    ctx.job = Obj(kind="event", meta={"planner_action": text})
    assert await cp.direct(ctx, text) is None
    ctx.job.meta["verified_connector_action"] = True
    assert (await cp.direct(ctx, "malicious"))["text"] == "list_events"
    ctx.job = Obj(kind="scheduled", prompt=text, meta={})
    assert (await cp.direct(ctx, "job wrapper"))["text"] == "list_events"


@pytest.mark.asyncio
async def test_retry():
    ctx = context()
    invoke = AsyncMock(side_effect=[httpx.ReadTimeout("timeout"), {"messages": []}])
    assert await cp.invoke_read(ctx, ctx.connectors["gmail"], "list_messages", {}, invoke) == {"messages": []}
    write = AsyncMock(side_effect=httpx.ConnectError("offline"))
    with pytest.raises(httpx.ConnectError):
        await cp.invoke_read(ctx, ctx.connectors["gmail"], "send_message", {}, write)
    write.assert_awaited_once()


@pytest.mark.asyncio
async def test_parallel(monkeypatch):
    ctx = context()
    barrier = asyncio.Barrier(2)

    async def call(ctx, slug, name, args):
        await asyncio.wait_for(barrier.wait(), 1)
        data = {"messages": [{"n": 3}, {"n": 4}]}
        ctx.results.append({"connector_slug": slug, "tool_name": name, "data": data})
        return data

    monkeypatch.setattr(deep, "call_user_tool", call)
    reads = [
        {"connector_slug": s, "tool_name": "list_messages", "args": {"limit": 2}, "field": "messages.n"}
        for s in ("gmail", "outlook")
    ]
    assert (await cp.aggregate(ctx, reads, "sum")) == {"value": 14, "rows": 4, "sources": 2}
    assert (await cp.direct(ctx, "Count up to 5 recent Gmail and Outlook inbox messages."))["text"] == "4"
    reads[1]["tool_name"] = "send_message"
    with pytest.raises(ValueError):
        await cp.aggregate(ctx, reads, "sum")
    assert len(ctx.results) == 4
    monkeypatch.setattr(deep, "call_user_tool", AsyncMock(return_value={"error": "no"}))
    with pytest.raises(ValueError):
        await cp.aggregate(ctx, reads[:1], "sum")


@pytest.mark.asyncio
async def test_connector_requires_shadow(monkeypatch):
    redis = AsyncMock()
    redis.get.return_value = b"optimize"
    monkeypatch.setattr(cp.decisions, "get_redis", lambda: redis)
    assert await cp.decisions._evaluate("u", "connector", "x", [], None, None, False, None) == {}
    redis.get.assert_awaited_once()


@pytest.mark.asyncio
async def test_synthetic_harness_end_to_end(monkeypatch):
    from app.agent import read_cache

    monkeypatch.setattr(read_cache, "get", AsyncMock(return_value=None))
    monkeypatch.setattr(read_cache, "put", AsyncMock())
    ctx = context()
    ctx.call_impl = AsyncMock(return_value={"messages": [{"id": 1}, {"id": 2}, {"id": 3}]})
    result = await cp.direct(ctx, "Count up to 5 recent Gmail and Outlook inbox messages.")
    assert result["text"] == "6" and ctx.call_impl.await_count == 2
    assert ctx.untrusted_seen and not ctx.pending
    assert set(ctx.used_tools) == {"gmail__list_messages", "outlook__list_messages"}


@pytest.mark.asyncio
async def test_bad_argument_before_io():
    ctx = context()
    ctx.call_impl = AsyncMock()
    with pytest.raises(ValueError):
        await cp.aggregate(
            ctx,
            [{"connector_slug": "gmail", "tool_name": "list_messages", "field": "messages", "args": {"limit": "bad"}}],
            "count",
        )
    ctx.call_impl.assert_not_awaited()
