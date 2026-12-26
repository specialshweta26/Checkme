"""A source's catalog is searched a little and remembered: ten searches for one question took minutes under load."""

from types import SimpleNamespace as NS

import pytest

from app.agent import connector_plan, deep, known_actions

pytestmark = pytest.mark.asyncio
SURFACE = {"search": "gateway__tool_search", "search_schema": {"type": "object", "properties": {"query": {}}}, "execute": "gateway__execute",
           "resolve": "gateway__resolve", "resolve_schema": {"type": "object", "properties": {"query": {}}}}  # fmt: skip


class Redis:
    def __init__(self):
        self.hashes = {}

    async def hgetall(self, key):
        return {k.encode(): v.encode() for k, v in self.hashes.get(key, {}).items()}

    async def hset(self, key, mapping):
        self.hashes.setdefault(key, {}).update(mapping)

    async def expire(self, key, seconds):
        pass

    async def get(self, key):
        return None

    async def set(self, *a, **k):
        pass


@pytest.fixture
def world(monkeypatch):
    redis, calls = Redis(), []
    monkeypatch.setattr(known_actions.cache, "get_redis", lambda: redis)

    async def invoke(db, user, conn, tool, args, attachments=None):
        calls.append((tool, args.get("query")))
        if tool == "gateway__resolve":
            return {"ok": True, "rows": [1, 2, 3]}  # it ran the action instead of describing it
        return {"candidates": [{"public_name": f"clinic__get_{n}", "description": f"{n} per ward. Accepts the common filters (from, to, ward, ...)"}
                               for n in ("visits", "beds", "staff", "bills", "tests", "drugs", "rooms", "calls", "meals", "scans", "plans", "teams")]}  # fmt: skip

    async def named(*a, **k):
        return []

    async def same(ctx, *a, **k):
        return None

    monkeypatch.setattr(deep, "invoke_named", invoke)
    monkeypatch.setattr(deep, "load_named", named)
    monkeypatch.setattr(connector_plan, "refresh", same)

    def turn(user="u1"):
        conn = NS(slug="gw", name="gw", alias="", kind="mcp", provider="mcp", server_url="https://gw.test/mcp", server_key="mcp:gw",
                  id="c1", health="ok", user_id=user, enabled=True, credentials_enc="")  # fmt: skip
        ctx = deep.RunContext(db=None, user=NS(id=user), connectors={"gw": conn})
        ctx.gateway_surface["gw"] = dict(SURFACE)
        return ctx, conn

    return turn, calls


async def test_describing_an_action_uses_what_the_catalog_said_and_never_runs_it_twice(world):
    turn, calls = world
    ctx, conn = turn()
    await deep._expand_gateway_catalog(ctx, conn, "visits per ward")
    first = await deep.get_user_tool_schema(ctx, "gw", "clinic__get_visits")
    assert "Accepts the common filters (from, to, ward" in first["description"] and first["parameters"]["additionalProperties"] is True
    assert sum(t == "gateway__resolve" for t, _ in calls) == 1
    calls.clear()
    ctx, conn = turn()  # the next question
    again = await deep.get_user_tool_schema(ctx, "gw", "clinic__get_beds")
    assert "beds per ward" in again["description"] and not calls
    ctx, conn = turn("u2")  # someone else's connection knows nothing of it
    assert await known_actions.candidates(ctx, conn) == []


async def test_more_wordings_are_answered_from_what_the_source_already_listed(world):
    turn, calls = world
    ctx, conn = turn()
    for words in ("visits per ward", "ward footfall", "patients by ward", "busiest ward"):
        rows = await deep.search_user_tools(ctx, words)
        assert "clinic__get_visits" in {r.get("tool_name") for r in rows}
    assert len(calls) == deep.LIVE_SEARCHES
    await deep.search_user_tools(ctx, "something else entirely", broad=True)
    assert len(calls) == deep.LIVE_SEARCHES + 1  # a broad search still asks the source


async def test_a_kept_entry_never_grants_permission(world, monkeypatch):
    turn, calls = world
    ctx, conn = turn()
    await known_actions.save(ctx, conn, [{"public_name": "clinic__run_export", "description": "x", "read_only": True, "arguments": ["day"]}])
    ctx, conn = turn()
    assert await known_actions.describe(ctx, conn, "clinic__run_export") is None and ("gw", "clinic__run_export") not in ctx.gateway_args
