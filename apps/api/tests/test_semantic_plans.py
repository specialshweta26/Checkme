from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import pytest
from app.agent import semantic_plans as sp

pytestmark = pytest.mark.asyncio


@pytest.fixture
def store(monkeypatch):
    db = {}
    r = AsyncMock()
    r.hgetall.side_effect = lambda k: db.get(k, {}).copy()
    r.hdel.side_effect = lambda k, f: db[k].pop(f, None)
    r.hset.side_effect = lambda k, f, v: db.setdefault(k, {}).update({f: v})
    monkeypatch.setattr(sp.cache, "get_redis", lambda: r)
    monkeypatch.setattr(sp.action_memory, "_days", lambda: 14)
    monkeypatch.setattr(sp.llm, "embed_one", AsyncMock(return_value=[1, 0]))
    return db


def ctx(**kw):
    return NS(
        user=NS(id=1),
        agent=None,
        connectors={"data": NS(provider="mcp", credentials_enc="rev")},
        toolkit_assignments={},
        routing={},
        group=None,
        pending=[],
        question=None,
        incomplete=None,
        untrusted_seen=False,
        job=kw.get("job"),
    )


def read(c, name="get_sales", result=None):
    sp.observe(c, "data", name, name, {"brand": "private_value"}, result or {"total": 123456789}, True, None)


async def train():
    c = ctx()
    assert not await sp.recall(c, "private question")
    read(c)
    await sp.finish(c, True)


async def test_reuse(store):
    await train()
    assert all(x not in str(store) for x in ["private", "123456789"])
    c = ctx()
    assert "get_sales" in await sp.recall(c, "private question")
    assert sp.llm.embed_one.await_count == 1
    read(c)
    await sp.finish(c, True)
    assert c.routing["plan"]["semantic"]["match"] == "exact"
    c = ctx()
    assert "brand" in await sp.recall(c, "paraphrase")
    read(c)
    await sp.finish(c, True)
    assert c.routing["plan"]["semantic"] == dict(match="semantic", steps=1, used=1)


async def test_invalidation(store):
    await train()
    c = ctx()
    c.connectors["data"].credentials_enc = "new"
    assert not await sp.recall(c, "private question")
    c = ctx()
    c.user.id = 2
    assert not await sp.recall(c, "private question")
    c = ctx()
    await sp.recall(c, "private question")
    read(c, result={"partial": True})
    await sp.finish(c, True)
    assert not await sp.recall(ctx(), "private question")


async def test_guardrails(store):
    c = ctx()
    await sp.recall(c, "delete")
    read(c, "delete_record")
    await sp.finish(c, True)
    assert not store
    await train()
    job = NS(kind="event", meta={})
    assert not await sp.recall(ctx(job=job), "private question")
    job.meta = dict(verified_connector_action=True, planner_action="private question")
    assert await sp.recall(ctx(job=job), "payload")
    assert await sp.recall(ctx(job=NS(kind="scheduled", meta={}, prompt="private question")), "")
    sp.llm.embed_one.side_effect = RuntimeError()
    assert not await sp.recall(ctx(), "different")
    assert await sp.recall(ctx(), "private question")
    sp.cache.get_redis().hgetall.side_effect = RuntimeError()
    assert not await sp.recall(ctx(), "private question")


async def test_multi_step_ambiguity_and_expiry(store, monkeypatch):
    await train()
    sp.llm.embed_one.return_value = [0, 1]
    c = ctx()
    assert not await sp.recall(c, "new task")
    read(c, "get_stock")
    read(c, "list_orders")
    await sp.finish(c, True)
    hint = await sp.recall(ctx(), "new task")
    assert hint.index("get_stock") < hint.index("list_orders")
    sp.llm.embed_one.return_value = [1, 1]
    assert not await sp.recall(ctx(), "uncertain")
    key = next(iter(store))
    import json

    for field, value in store[key].items():
        store[key][field] = json.dumps({**json.loads(value), "at": 0})
    assert not await sp.recall(ctx(), "new task")
    assert not store[key]


async def test_unrelated_partial_lookup_preserves_valid_plan(store):
    await train()
    c = ctx()
    assert await sp.recall(c, "paraphrase")
    read(c)
    read(c, "get_report", {"partial": True})
    await sp.finish(c, True)
    assert "get_sales" in await sp.recall(ctx(), "private question")
    assert len(next(iter(store.values()))) == 1


async def test_redirect_only_after_complete_match(store, monkeypatch):
    await train()
    c = ctx()
    await sp.recall(c, "new wording")
    refresh = AsyncMock()
    monkeypatch.setattr(sp.cp, "refresh", refresh)

    async def hint(q="new wording", slug=None, broad=False, offset=0):
        return await sp.discovery_hint(c, q, slug, broad, offset)

    assert not await hint()
    read(c)
    assert not await hint("other fact")
    assert not await hint(slug="other")
    assert not await hint(broad=True)
    assert not await hint(offset=10)
    assert (await hint())["already_read"][0]["tool_name"] == "get_sales"
    assert not await hint()
    refresh.assert_awaited_once()
    c.routing["epoch"] = 1
    assert not await hint("get_sales")


async def test_no_redirect_if_scope_changes_or_incomplete(store, monkeypatch):
    await train()
    c = ctx()
    await sp.recall(c, "private question")
    read(c)

    async def revoke(ctx, **kwargs):
        ctx.connectors.clear()

    monkeypatch.setattr(sp.cp, "refresh", revoke)
    assert not await sp.discovery_hint(c, "get_sales", None, False, 0)
    c = ctx()
    await sp.recall(c, "private question")
    read(c, result={"partial": True})
    assert not sp.completed_reads(c)
