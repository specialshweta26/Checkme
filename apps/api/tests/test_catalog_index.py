from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import pytest
from app.agent import catalog_index as ci, deep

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
