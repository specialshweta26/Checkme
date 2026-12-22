from datetime import date
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock
import pytest
from app.agent import coverage as cv, connector_plan as cp, action_memory, deep


@pytest.mark.parametrize(
    "envelope",
    [
        {"data": {"records": [1], "totalCount": 2}},
        {"pagination": {"next": "page2"}},
        {"pageInfo": {"hasNextPage": True}},
        {"items": [1], "offset": 1},
        {"hasMore": True},
        {"rows": [1], "pagination": {"total": 5}},
        {"partial": True},
        {"truncated": True},
    ],
)
def test_page(envelope):
    assert cv.incomplete(envelope)
    assert not cv.incomplete({"rows": [1, 2], "total": 19000, "totalRows": 2})
    assert not cv.incomplete({"items": [1], "total": 917})


def test_scope():
    today = date(2026, 1, 1)
    assert cv.problem("North arrivals today", "get_arrivals", {"region": "North"}, {"region": "South"}, today)
    assert cv.problem("arrivals today", "get_arrivals", {}, {"date": "2025-12-31"}, today)
    assert not cv.problem("arrivals yesterday", "get_arrivals", {}, {"date": "2025-12-31"}, today)
    assert cv.problem("total arrivals", "get_arrivals_split", {}, {"rows": [1]}, today)
    assert not cv.problem("arrivals by city", "get_arrivals_split", {}, {"rows": [1]}, today)
    assert not cv.problem("total arrivals", "get_arrivals_split", {}, {"grandTotal": 0}, today)


@pytest.mark.asyncio
async def test_scoped_cache_and_recovery(monkeypatch):
    catalog = ["get_visits_split", "get_daily_visits", "get_visits_forecast"]
    ctx = deep.RunContext(db=None, user=Obj(id="u"), connectors={"provider": Obj(provider="mcp")}, query="visits today")
    redis = AsyncMock()
    redis.get.return_value = cp.digest(("provider", catalog[0])).encode()
    monkeypatch.setattr(cp, "get_redis", lambda: redis)
    monkeypatch.setattr(cp, "record", AsyncMock())
    monkeypatch.setattr(cp.decisions, "evaluate", AsyncMock(return_value={}))
    rows = [dict(connector_slug="provider", tool_name=n, read_only=True) for n in catalog]
    got = await cp.shortlist(ctx, "visits split", rows)
    assert got[0]["tool_name"] == catalog[1]
    assert cv.check(ctx, catalog[0], "execute", {}, {"rows": [1]}, "r1")
    assert cv.unresolved(ctx)
    cv.check(ctx, "get_weather", "get_weather", {}, {"sunny": True}, "r2")
    assert cv.unresolved(ctx)
    cv.check(ctx, catalog[1], "execute", {}, {"visits": 0}, "r3")
    assert not cv.unresolved(ctx)
    assert not action_memory.rank(
        [{"action": catalog[0], "slug": "provider", "questions": ["visits today"]}], ctx.query, {"provider"}
    )


def test_only_compare_matching_dimensions_and_same_metric():
    ctx = deep.RunContext(db=None, user=Obj(id="u"), connectors={}, query="total visits")
    for site, count in [("north", 10), ("south", 12), ("north", 10)]:
        assert not cv.check(ctx, "get_visits", "get_visits", {"site": site}, {"visits": count}, "r1")
    assert cv.check(ctx, "get_visits", "get_visits", {"site": "north"}, {"visits": 11}, "r2")
    assert cv.unresolved(ctx)


def test_metadata_cannot_clear_missing_data():
    ctx = deep.RunContext(db=None, user=Obj(id="u"), connectors={}, query="overall visits")
    cv.check(ctx, "get_visits", "get_visits", {}, {"truncated": True}, "r1")
    cv.check(ctx, "get_visits_status", "get_visits_status", {}, {"status": "ok"}, "r2")
    assert cv.unresolved(ctx)


def test_dynamic_vocabulary_and_opaque_table():
    ctx = deep.RunContext(db=None, user=Obj(id="u"), connectors={}, query="total passengers today")
    assert not cv.binding(ctx.query, "unrequested measure")
    assert cv.check(ctx, "get_daily_riders", "get_daily_riders", {}, {"hasMore": True}, "r1", "passengers", "overall")
    assert not cv.check(ctx, "get_passengers", "get_passengers", {}, {"count": 7}, "r2")
    assert not cv.unresolved(ctx)
    assert cv.check(ctx, "get_data", "get_data", {}, {"rows": [{"col1": 5}], "nextCursor": "more"}, "r3")
    assert cv.unresolved(ctx)


@pytest.mark.asyncio
async def test_llm_binding_is_local_and_does_not_bypass_page_checks(monkeypatch):
    ctx = deep.RunContext(db=None, user=Obj(id="u"), connectors={}, query="How many people boarded?")
    received = []

    async def fake_call(c, slug, tool, args, **mapping):
        received.append((args, mapping))
        reason = cv.check(c, tool, tool, args, {"nextCursor": "more", "items": [{"n": 9}]}, "r1", **mapping)
        return {"warning": reason}

    monkeypatch.setattr(deep, "call_user_tool", fake_call)
    call = next(t for t in deep.harness_tools(ctx) if t.name == "call_tool")
    raw = await call.coroutine(
        connector_slug="transit",
        tool_name="get_ridership",
        args={"route": "A"},
        requested_metric="people boarded",
        evidence_role="overall",
    )
    assert "only part" in raw and received[0][0] == {"route": "A"}
    assert ctx.routing["plan"]["semantic_reads"] == 1
    cv.check(ctx, "get_service_info", "get_service_info", {}, {"status": "ok"}, "r2", "people boarded", "context")
    assert cv.unresolved(ctx)
    cv.check(ctx, "get_entries", "get_entries", {}, {"n": 10}, "r3", "people boarded", "overall")
    assert not cv.unresolved(ctx)
