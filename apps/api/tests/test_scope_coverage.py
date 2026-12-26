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


def test_only_facts_the_source_states_are_problems():
    assert not cv.problem({"rows": [1]})
    assert not cv.problem({"metric": "sold", "rows": [1]})
    assert cv.problem({"rows": [1], "hasMore": True})
    assert cv.problem({"rows": [1], "args_ignored": True})
    assert cv.problem({"rows": [1], "sampled": True})


def test_a_source_label_goes_to_the_model_and_does_not_block_the_read():
    """The source calls the measure "sold" where the model asked for "sale": the same thing, once refused outright."""
    from app.agent import analysis_plan as ap

    ctx = deep.RunContext(db=None, user=Obj(id="u"), connectors={}, query="Hill top sale last 2 days")
    ctx.routing["analysis"] = ap.Intent(
        operation="total", entity="Hill top", start=date(2026, 5, 4), end=date(2026, 5, 5)
    )
    sent = {"q": "hill top", "from": "2026-05-04", "to": "2026-05-05", "metric": "sale"}
    data = {"metric": "sold", "cols": [{"key": "web", "total": 90}], "rows": [{"article": "A1", "tot": 4}], "total": 1}
    assert cv.check(ctx, "get_grid", "get_grid", sent, data, "r1", "sale", "overall") == ""
    assert not cv.unresolved(ctx)
    assert cv.relabelled(sent, data) == [{"argument": "metric", "sent": "sale", "source_says": "sold"}]
    ctx.results = [dict(result_id="r1", tool_name="get_grid", args=sent, analytics_read=True, data=data)]
    out = ap.compute(ctx, ap.Group(result_id="r1", dimensions=["article"], measures=["tot"]))
    assert out["totals"] == {"tot": "4"}


def test_a_gap_is_added_to_the_answer_and_never_replaces_it():
    answer = "Hill top sold 4 pairs."
    assert cv.caveat(answer, []) == answer
    noted = cv.caveat(answer, ["source returned only part of the requested data"])
    assert noted.startswith(answer) and noted.count("\n\n") == 1
    assert "Cannot verify" in cv.caveat("  ", ["source returned a sample"])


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
    assert cv.check(ctx, catalog[0], "execute", {}, {"rows": [1], "hasMore": True}, "r1", "visits")
    assert cv.unresolved(ctx)
    cv.check(ctx, "get_weather", "get_weather", {}, {"sunny": True}, "r2", "weather")
    assert cv.unresolved(ctx)
    cv.check(ctx, catalog[1], "execute", {}, {"visits": 0}, "r3", "visits")
    assert not cv.unresolved(ctx)
    assert not action_memory.rank(
        [{"action": catalog[0], "slug": "provider", "questions": ["visits today"]}], ctx.query, {"provider"}
    )


def test_metadata_cannot_clear_missing_data():
    ctx = deep.RunContext(db=None, user=Obj(id="u"), connectors={}, query="overall visits")
    cv.check(ctx, "get_visits", "get_visits", {}, {"truncated": True}, "r1", "visits")
    cv.check(ctx, "get_visits_status", "get_visits_status", {}, {"status": "ok"}, "r2", "visits", "context")
    assert cv.unresolved(ctx)


def test_the_measure_can_be_any_word_the_model_picks():
    ctx = deep.RunContext(db=None, user=Obj(id="u"), connectors={}, query="कितने passagers aujourd'hui")
    more = {"hasMore": True}
    assert cv.check(ctx, "get_daily_riders", "get_daily_riders", {}, more, "r1", "passagers", "overall")
    assert not cv.check(ctx, "get_boardings", "get_boardings", {}, {"count": 7}, "r2", "Passagers")
    assert not cv.unresolved(ctx)


def test_mail_with_more_pages_is_not_a_gap():
    ctx = deep.RunContext(db=None, user=Obj(id="u"), connectors={}, query="show my latest orders emails")
    assert not cv.check(ctx, "list_messages", "list_messages", {}, {"messages": [1], "nextPageToken": "x"}, "r1")
    assert not cv.unresolved(ctx)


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
