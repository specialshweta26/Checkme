from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from app.agent import catalog_index as ci
from app.agent import deep

pytestmark = pytest.mark.asyncio


def context(user=1, rev="rev", agent=1):
    conn = NS(slug="gw", id=2, user_id=user, credentials_enc=rev, server_url="https://example.test", provider="mcp")
    return deep.RunContext(
        db=None, user=NS(id=user), agent=NS(id=agent), connectors={"gw": conn}, routing={"fresh_read": True}
    )


@pytest.fixture
def store(monkeypatch):
    data = {}
    redis = AsyncMock()
    redis.get.side_effect = data.get
    redis.set.side_effect = lambda k, v, ex: data.update({k: v})
    redis.delete.side_effect = lambda key: data.pop(key, None)
    monkeypatch.setattr(ci.cache, "get_redis", lambda: redis)
    monkeypatch.setattr(ci, "get_settings", lambda: NS(catalog_cache_s=600))
    return data


async def lookup(c, fetch):
    return await ci.lookup(c, c.connectors["gw"], "aggregate", fetch)


async def test_metadata_only(store):
    c = context()
    fetch = AsyncMock(
        return_value=[
            dict(connector_slug="gw", tool_name="get_energy", description="Usage", read_only=True),
            dict(connector_slug="gw", tool_name="delete_energy"),
        ]
    )
    await lookup(c, fetch)
    c.gateway_args[("gw", "get_energy")] = {"schema": {"properties": {"start_date": {"type": "string"}}}}
    c.results.append({"data": "private", "args": {"customer": "sensitive"}})
    await ci.finish(c)
    assert len(store) == 1 and all(x not in str(store) for x in ("private", "sensitive", "delete_energy"))
    hit = context()
    assert (await lookup(hit, fetch))[0]["arguments"] == ["start_date"]
    assert hit.gateway_args[("gw", "get_energy")]["read_only"] is False
    fetch.assert_awaited_once()
    for other in (context(user=2), context(rev="new"), context(agent=3)):
        await lookup(other, fetch)
        assert not other.routing.get("catalog_hits")
    await ci.invalidate(hit)
    assert not store and not hit.gateway_args.get(("gw", "get_energy"))


async def test_disconnected_during_sync(store):
    c = context()
    await lookup(c, AsyncMock(return_value=[dict(tool_name="get_stats", connector_slug="gw")]))
    c.connectors.clear()
    await ci.finish(c)
    assert not store


async def test_expired_index_refreshes_and_redis_failure_falls_back(store, monkeypatch):
    c = context()
    fetch = AsyncMock(return_value=[dict(connector_slug="gw", tool_name="get_energy")])
    await lookup(c, fetch)
    await ci.finish(c)
    key = next(iter(store))
    store[key] = '{"rows": [], "until": 0}'
    await lookup(context(), fetch)
    redis = AsyncMock()
    redis.get.side_effect = TimeoutError()
    monkeypatch.setattr(ci.cache, "get_redis", lambda: redis)
    await lookup(context(), fetch)
    assert fetch.await_count == 3


async def test_capabilities_are_bounded_to_metadata():
    from app.agent import action_memory
    from app.agent import catalog_sync as sync

    sep = action_memory._SEP
    assert sync.interests("gw", [f"gw{sep}remote__get_shipments", f"gw{sep}delete_stock", f"else{sep}get_margin"]) == [
        "shipments summary date range"
    ]
    assert sync.capability("shipments summary date range")
    assert not sync.capability("Customer 123 shipments summary date range")


async def test_background_describes_only_reads(monkeypatch):
    from app.agent import catalog_sync as sync

    c = context()
    rows = [dict(connector_slug="gw", tool_name="get_energy"), dict(connector_slug="gw", tool_name="delete_energy")]
    monkeypatch.setattr(deep, "_expand_gateway_catalog", AsyncMock(return_value=rows))
    describe = AsyncMock()
    execute = AsyncMock()
    monkeypatch.setattr(deep, "get_user_tool_schema", describe)
    monkeypatch.setattr(deep, "call_user_tool", execute)
    assert await sync.populate(c, c.connectors["gw"], sync.SEED) == rows[:1]
    describe.assert_awaited_once_with(c, "gw", "get_energy")
    execute.assert_not_awaited()


async def test_sweep_skips_current_leases_and_limits_work(monkeypatch):
    from unittest.mock import MagicMock

    from app.agent import catalog_sync as sync

    redis = AsyncMock()
    redis.mget.return_value = [b"ready", None, None]
    redis.set.return_value = True
    factory = MagicMock()
    db = factory.return_value.__aenter__.return_value
    db.scalars = AsyncMock(return_value=NS(all=lambda: [NS(user_id=1, id=i, slug=str(i)) for i in range(3)]))
    monkeypatch.setattr(sync.cache, "get_redis", lambda: redis)
    monkeypatch.setattr(sync, "get_settings", lambda: NS(catalog_cache_s=600))
    refresh = AsyncMock()
    monkeypatch.setattr(sync, "refresh_one", refresh)
    assert await sync.sweep(factory) == 1
    refresh.assert_awaited_once_with(factory, 1, 600)
    assert redis.set.await_args.kwargs["nx"]
    redis.set.return_value = None
    assert await sync.sweep(factory) is None
    refresh.assert_awaited_once()


async def test_prefetch_prioritizes_live_actions_without_reintroducing_removed_tools(monkeypatch):
    from app.agent import catalog_sync as sync

    c = context()
    c.routing["known_catalog_actions"] = {"get_shipments_region", "get_shipments_removed"}
    rows = [dict(connector_slug="gw", tool_name=f"get_shipments_{n}") for n in ("a", "b", "c", "d", "region")]
    monkeypatch.setattr(deep, "_expand_gateway_catalog", AsyncMock(return_value=rows))
    describe = AsyncMock(
        return_value={"tool_name": "get_shipments_region", "parameters": {"properties": {"start": {}, "end": {}}}}
    )
    monkeypatch.setattr(deep, "get_user_tool_schema", describe)
    chosen = await sync.populate(c, c.connectors["gw"], "shipments summary date range")
    assert chosen[0]["tool_name"] == "get_shipments_region"
    assert chosen[0]["schema"]["properties"] == {"start": {}, "end": {}}
    assert all("removed" not in call.args[2] for call in describe.await_args_list)


async def test_wrapped_resolver_metadata():
    schema = {"type": "object", "properties": {"since": {}, "until": {}}}
    wrapped = {"structuredContent": {"tool": {"name": "get_energy", "schema": schema}}}
    assert deep._schema_from_resolve("gw", "get_energy", wrapped)["parameters"] == schema


async def test_the_filters_one_question_used_are_not_kept_as_all_the_tool_takes(store):
    """Asked once by one filter, the tool was then refused every other filter it takes."""
    c = context()
    rows = [dict(connector_slug="gw", tool_name="get_visits", description="Accepts the common filters (from, to, ward, ...)", read_only=True)]
    await lookup(c, AsyncMock(return_value=rows))
    c.results.append({"analytics_read": True, "connector_slug": "gw", "tool_name": "get_visits", "args": {"doctor": "A"},
                      "period_revision": ci.cp.revision(c.connectors["gw"]), "data": {}})  # fmt: skip
    await ci.finish(c)
    later = context()
    assert (await lookup(later, AsyncMock()))[0]["arguments"] == []
    known = later.gateway_args[("gw", "get_visits")]
    assert deep.check_gateway_args(known, "get_visits", {"ward": "B"}) is None


async def test_parameter_names_remembered_before_are_not_enforced():
    from app.agent import action_memory

    c = context()
    old = {"slug": "gw", "action": "get_visits", "questions": ["visits"], "params": {"fields": ["doctor"]}}
    action_memory.preload(c, [old])
    assert ("gw", "get_visits") not in c.gateway_args and "parameters:" not in action_memory.block([old])
