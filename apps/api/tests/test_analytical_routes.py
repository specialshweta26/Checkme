import json
from datetime import date
from types import SimpleNamespace as NS

import pytest
from app.agent import analytical_routes as ar, analysis_plan as ap, deep, coverage, periods


def fixture():
    ctx = deep.RunContext(
        db=None,
        user=NS(id="id"),
        connectors={"src": NS(provider="custom")},
        query="Hilltop visits by district last 5 days",
    )
    plan = ap.Intent(
        operation="group",
        entity="Hilltop",
        start=date(2026, 5, 1),
        end=date(2026, 5, 5),
        dimensions=["district"],
        metrics=["visits"],
    )
    ctx.routing.update(analysis=plan, semantic={"plans": {}})
    args = {"q": "Hill Top", "from": "2026-05-01", "to": "2026-05-05"}
    row = dict(
        analytics_read=True,
        connector_slug="src",
        tool_name="get_records",
        args=args,
        result_id="r1",
        data={**args, "rows": [{"district": "a", "visits": 2}, {"district": "b", "visits": 3}]},
    )
    ctx.results = [row]
    return ctx, plan, row


def test_rank_grain_and_recovery():
    ctx, p, r = fixture()
    rows = {
        ("src", k): dict(tool_name=k, description=d, read_only=True)
        for k, d in [
            ("get_months", "Visits by district, whole months only"),
            ("get_records", "Exact date range district visits"),
            ("get_other", "Daily visits"),
        ]
    }
    scores = dict.fromkeys(rows, 0)
    ar.rank(ctx, rows, scores, p)
    assert max(scores, key=scores.get) == ("src", "get_records")
    assert ar.recover(ctx, r) == [("src", "get_other")]
    ctx.connectors.clear()
    assert not ar.recover(ctx, r)


def test_resolve_spacing_only_after_verified_read():
    c, p, r = fixture()
    ar.remember(c, r, ["district"], ["visits"], None)
    s = c.routing["semantic"]
    assert "Hill" not in str(s) and "2026" not in str(s)
    s["plans"] = {"prior": {"spacing": s["spacing"]}}
    ar.restore(c, p)
    assert p.variants == ["hill top"]
    p.entity = "Another"
    p.variants = []
    ar.restore(c, p)
    assert p.variants == []


@pytest.mark.parametrize("issue", ["date", "incomplete", "bad_column"])
def test_no_invalid_shape(issue):
    c, p, r = fixture()
    if issue == "date":
        r["data"]["from"] = "2026-04-30"
    if issue == "incomplete":
        r["data"]["hasMore"] = True
    if issue == "bad_column":
        r["data"]["rows"][0]["visits"] = None
    ar.remember(c, r, ["district"], ["visits"], None)
    assert "group_shape" not in c.routing["semantic"]


def test_date_and_column_evidence():
    c, p, r = fixture()
    assert ar.check_dates(p, r["args"], {"monthGrain": True})
    assert ar.check_dates(p, {**r["args"], "to": "2026-05-04"}, r["data"])
    assert not ar.check_dates(p, r["args"], r["data"])
    # Asked for the right dates; the source's data stops a day earlier. A wider answer is still wrong.
    assert not ar.check_dates(p, r["args"], {**r["data"], "to": "2026-05-04"})
    assert ar.check_dates(p, r["args"], {**r["data"], "from": "2026-04-01"})
    assert ar.scope_notes({"totalColumns": 5, "columns": ["a", "b"]})
    assert periods.calendar_window("last 5 days", date(2026, 5, 5))[:2] == (p.start, p.end)


@pytest.mark.asyncio
async def test_worker_inline(monkeypatch):
    c, p, r = fixture()

    async def invoke(ctx, slug, tool, args, **kwargs):
        assert args == r["args"] and not kwargs
        return {"result_id": "r1"}

    monkeypatch.setattr(deep, "call_user_tool", invoke)
    call = next(t for t in deep.harness_tools(c) if t.name == "call_tool")
    result = json.loads(
        await call.coroutine("src", "get_records", r["args"], local_dimensions=["district"], local_measures=["visits"])
    )
    assert result["worker_summary"]["totals"] == {"visits": "5"}
    c.routing["coverage"] = {
        "visits": {"evidence": {"r1"}, "issues": set()},
        "other": {"issues": {"missing"}, "evidence": set()},
    }
    assert "visits 5" in ar.partial(c)
    c.routing["plan"] = {"conflict": "conflict"}
    assert not ar.partial(c)


def test_simple_table_and_refusal_of_ambiguous_scope():
    from app.agent import fast_analysis

    ctx, p, r = fixture()
    p.standalone_connector_read = True
    g = ap.Group(result_id="r1", dimensions=["district"], measures=["visits"], finish=True)
    out = ap.compute(ctx, g)
    assert "5 visits" in fast_analysis.present(ctx, g, out)
    r["data"]["hasMore"] = True
    assert not fast_analysis.present(ctx, g, out)
    del r["data"]["hasMore"]
    ctx.routing["period_expanded"] = True
    assert not fast_analysis.present(ctx, g, out)


def test_history_compaction_and_expansion():
    from app.agent import fast_analysis
    from app.agent.turn_context import with_turn_context
    from langchain_core.messages import HumanMessage, AIMessage

    c, p, _ = fixture()
    p.standalone_connector_read = True
    c.routing["fast_context"] = "current hints"
    msgs = with_turn_context(
        [HumanMessage(content="irrelevant"), AIMessage(content="old answer"), HumanMessage(content=c.query)],
        "old hints",
    )
    compact = fast_analysis.compact(c, msgs)
    assert len(compact) == 2 and "current hints" in compact[0].content
    assert "old hints" in msgs[2].content
    p.standalone_connector_read = False
    assert fast_analysis.compact(c, msgs) == msgs


@pytest.mark.asyncio
async def test_prepared_group_read(monkeypatch):
    from app.agent import multiplan
    from sqlalchemy.ext.asyncio import AsyncSession
    from unittest.mock import AsyncMock

    c, p, r = fixture()
    c.db = AsyncSession()
    p.standalone_connector_read = True
    monkeypatch.setattr(deep, "_is_user_mcp", lambda x: True)
    discover = AsyncMock(return_value="catalog")
    monkeypatch.setattr(multiplan, "discover_reads", discover)
    c.query = "Hilltop orders by district last 5 days"
    p.entity, p.discovery = "Hilltop", "Hilltop visits grouped by district"
    assert await multiplan.prepare(c) == "catalog"
    assert discover.await_args.args[1].startswith("visits grouped by district")  # the model's words, not a list's
    assert "Hilltop" not in discover.await_args.args[1]
    await c.db.close()


@pytest.mark.asyncio
async def test_scoped_prior_rebinds_dates_without_replaying_unknown_arguments(monkeypatch):
    from app.agent import fast_analysis, action_memory, connector_plan
    from unittest.mock import AsyncMock

    ctx, p, _ = fixture()
    p.standalone_connector_read = True
    ctx.connectors["src"].provider = "mcp"
    entry = dict(
        slug="src", action="get_counts", revision=connector_plan.revision(ctx.connectors["src"]), questions=[ctx.query]
    )
    args = dict(q="Hill Top", metric="visits", limit=200, **{"from": "2026-04-01", "to": "2026-04-05"})
    entry["args"] = json.dumps(args)
    monkeypatch.setattr(action_memory, "recall", AsyncMock(return_value=[entry]))
    hint = await fast_analysis.previous(ctx)
    assert "Hill Top" in hint and "2026-05-01" in hint and "2026-04" not in hint
    for key, value in [("account", "x"), ("password", "x"), ("q", "Another")]:
        entry["args"] = json.dumps({**args, key: value})
        assert not await fast_analysis.previous(ctx)
    entry["args"] = json.dumps(args)
    entry["revision"] = "obsolete"
    assert not await fast_analysis.previous(ctx)


def test_read_keeps_scoped_aggregation_without_clearing_trust_guard():
    from app.agent import fast_analysis

    ctx, plan, row = fixture()
    plan.standalone_connector_read = True
    deep.note_untrusted(ctx)
    assert not fast_analysis.standalone(ctx)
    ctx.routing["fast_context"] = "scoped before retrieval"
    g = ap.Group(result_id="r1", dimensions=["district"], measures=["visits"], finish=True)
    out = ap.compute(ctx, g)
    assert "5 visits" in fast_analysis.present(ctx, g, out)
    assert ctx.untrusted_seen
    ctx.results.append({"analytics_read": False})
    assert not fast_analysis.standalone(ctx)
    ctx.results.pop()
    ctx.injections.append("blocked")
    assert not fast_analysis.present(ctx, g, out)


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["partial", "hasMore", "truncated"])
async def test_partial_read_replacement(monkeypatch, flag):
    from app.agent import fast_analysis, action_memory, connector_plan
    from unittest.mock import AsyncMock

    ctx, p, row = fixture()
    p.standalone_connector_read = True
    ctx.connectors["src"].provider = "mcp"
    ctx.routing["fast_context"] = "scoped"
    entry = dict(
        slug="src",
        action="get_counts",
        revision=connector_plan.revision(ctx.connectors["src"]),
        questions=[ctx.query],
        args=json.dumps(row["args"]),
    )
    monkeypatch.setattr(action_memory, "recall", AsyncMock(return_value=[entry]))
    assert await fast_analysis.previous(ctx)
    result = dict(result_id="r1", source_data=row["data"])
    assert not fast_analysis.replacement(ctx, result, "src")
    row["coverage_issue"] = "partial"
    row["data"][flag] = True
    out = ap.recovery(ctx, result)  # the rows stay in view beside the warning
    assert out["source_data"] and out["use_as_total"] is False
    assert row["data"]["rows"]
    row["args"]["region"] = "east"
    assert not fast_analysis.replacement(ctx, result, "src")
    del row["args"]["region"]
    row["data"]["blocked"] = True
    assert not fast_analysis.replacement(ctx, result, "src")
    del row["data"]["blocked"]
    assert fast_analysis.replacement(ctx, result, "src") == ("get_counts", row["args"])
    assert not fast_analysis.replacement(ctx, result, "src")


@pytest.mark.parametrize(
    "data",
    [
        {"columns": {"district": ["east", "west", "east"], "visits": [2, 3, 5]}},
        {"columns": ["district", "visits"], "rows": [["east", 2], ["west", 3], ["east", 5]]},
        {
            "rows": [
                {"district": "east", "visits": 2},
                {"district": "west", "visits": 3},
                {"district": "east", "visits": 5},
            ]
        },
    ],
)
def test_shared_table_view(data):
    from app.agent import analytics_view as view, fast_analysis
    from langchain_core.messages import ToolMessage

    c, p, r = fixture()
    r["data"] = {**r["args"], **data}
    p.standalone_connector_read = True
    c.routing["fast_context"] = "test"
    full = ToolMessage(content=json.dumps(dict(result_id="r1", source_data=data)), tool_call_id="test", name="call_tool")
    assert view.compact(c, [full]) == [full]  # every row is in view: the model answers from the rows themselves
    cut = dict(result_id="r1", source_data={**data, "left_out_items": 9})
    msg = ToolMessage(content=json.dumps(cut), tool_call_id="test", name="call_tool")
    result = view.compact(c, [msg])[0]
    assert result.tool_call_id == "test" and json.loads(result.content)["row_count"] == 3
    g = ap.Group(result_id="r1", dimensions=["district"], measures=["visits"], finish=True)
    out = ap.compute(c, g)
    assert out["totals"] == {"visits": "10"} and out["groups"][0]["sums"]["visits"] == "7"
    assert "10 visits" in fast_analysis.present(c, g, out)
    r["data"]["hasMore"] = True
    assert view.compact(c, [msg]) == [msg]
    with pytest.raises(ValueError):
        ap.compute(c, g)


def test_only_a_complete_answer_is_called_whole():
    from app.agent import analytics_view as view

    rows = {"rows": [{"a": 1}]}
    assert view.whole(rows, rows)
    for flag in ("big_table", "partial", "left_out_items", "error"):
        assert not view.whole({**rows, flag: 1}, rows)
    for flag in ("hasMore", "is_sample", "big_table"):
        assert not view.whole(rows, {**rows, flag: True})


def test_ambiguous_table_axes_and_budget():
    from app.agent import analytics_view as view, usage

    assert view.oriented({"columns": {"x": [1, 2], "y": [3]}}) is None
    assert view.oriented({"columns": ["a", "a"], "rows": [[1, 2]]}) is None
    token = usage.TURN.set({"m": {"input": 19000, "output": 101}})
    try:
        assert view.remaining() == 899
    finally:
        usage.TURN.reset(token)


@pytest.mark.asyncio
async def test_share_schema_only_with_matching_scope(monkeypatch):
    from app.agent import semantic_plans as sp
    from unittest.mock import AsyncMock

    c, p, r = fixture()
    c.agent = NS(id="one", instructions="read only")
    c.connectors["src"].provider = "mcp"
    c.routing["semantic"].update(field="f", ttl=500, info={})
    key = sp.shared_key(c, "f")
    c.agent = NS(id="two", instructions="read only")
    assert sp.shared_key(c, "f") == key
    cache = AsyncMock()
    cache.get.return_value = json.dumps(
        dict(
            step=["src", "get_records", ["q"]],
            at=sp.time.time(),
            shape={"dimensions": ["district"], "measures": ["visits"]},
        )
    )
    monkeypatch.setattr(sp.cache, "get_redis", lambda: cache)
    assert "get_records" in await sp.shared_hint(c)
    c.agent.instructions = "other"
    assert sp.shared_key(c, "f") != key
    c.agent.instructions = "read only"
    c.user.id = "other"
    assert sp.shared_key(c, "f") != key
    c.connectors.clear()
    assert not await sp.shared_hint(c)


def test_axis_grouping_requires_complete_axis():
    from app.agent import analytics_view as view, fast_analysis

    c, p, r = fixture()
    r["data"]["columns"] = [{"station": "Elm", "visits": 4}, {"station": "Birch", "visits": 1}]
    p.standalone_connector_read = True
    p.dimensions = ["station"]
    c.routing["fast_context"] = "test"
    assert set(json.loads(view.describe(c, r))["axes"]) == {"rows", "columns"}
    g = ap.Group(result_id="r1", path=["columns"], dimensions=["station"], measures=["visits"], finish=True)
    assert "Elm" in fast_analysis.present(c, g, ap.compute(c, g))
    r["data"]["totalColumns"] = 9
    with pytest.raises(ValueError):
        ap.compute(c, g)


def test_exact_group_read_needs_matching_scope_and_fresh_dates():
    from app.agent import analytics_view as av, semantic_plans as sp, connector_plan as cp

    c, p, row = fixture()
    p.standalone_connector_read = True
    c.connectors["src"].provider = "mcp"
    field = cp.digest(c.query)
    step = ["src", "get_records", sorted(row["args"])]
    c.routing.update(fast_context="scoped", recovery_reads=[(cp.revision(c.connectors["src"]), row)])
    c.routing["semantic"].update(
        text=c.query,
        field=field,
        selected=field,
        epoch=0,
        rev=sp.fingerprint(c),
        plans={field: dict(steps=[step], group_shape={"dimensions": ["district"], "measures": ["visits"]})},
    )
    assert av.exact_read(c) == ("src", "get_records", row["args"])
    row["args"]["from"] = "2025-05-01"
    assert av.exact_read(c) is None
    row["args"]["from"] = "2026-05-01"
    c.routing["epoch"] = 1
    assert av.exact_read(c) is None


def test_distinguish_column_visibility_from_row_coverage():
    from app.agent import analytics_view as view, fast_analysis

    c, p, r = fixture()
    p.standalone_connector_read = True
    c.routing["fast_context"] = "scoped"
    r["data"].update(cols=[{"region": "south", "count": 4}], colsAll=3, total=2)
    info = json.loads(view.describe(c, r))
    assert info["axes"]["rows"]["count"] == 2
    assert info["column_coverage"] and not coverage.incomplete(r["data"])
    g = ap.Group(result_id="r1", dimensions=["district"], measures=["visits"], finish=True)
    assert "5 visits" in fast_analysis.present(c, g, ap.compute(c, g))
    with pytest.raises(ValueError):
        ap.compute(c, ap.Group(result_id="r1", path=["cols"], dimensions=["region"], measures=["count"]))
    r["data"]["total"] = 6
    assert coverage.incomplete(r["data"])
    assert not view.describe(c, r)
    with pytest.raises(ValueError):
        ap.compute(c, g)


def test_recover_from_wrong_time_grain_preserves_measure():
    from app.agent import fast_analysis, connector_plan

    c, p, r = fixture()
    p.standalone_connector_read = True
    c.connectors["src"].provider = "mcp"
    r.update(coverage_issue="monthly only")
    r["data"]["monthly_only"] = True
    r["args"]["metric"] = "duration"
    candidate = dict(connector_slug="src", tool_name="get_daily", args={**r["args"], "metric": "visits"})
    c.routing.update(fast_context="scoped", recovery_reads=[(connector_plan.revision(c.connectors["src"]), candidate)])
    assert fast_analysis.replacement(c, r, "src") is None
    candidate["args"]["metric"] = "duration"
    assert fast_analysis.replacement(c, r, "src") == ("get_daily", candidate["args"])


def test_matrix_profile_preserves_count_without_inventing_date_echo():
    from app.agent import analytics_view as view, profiling
    c, p, r = fixture()
    r["data"] = dict(rows=r["data"]["rows"], headers=[{"account": str(i)} for i in range(5)], total=2)
    assert view.matching_count(r["data"])
    profile = profiling.profile(r["data"])
    assert profile["pagination"] == "all reported rows" and profile["returned"] == 2
    ar.remember(c, r, ["district"], ["visits"], None)
    assert c.routing["semantic"]["verified_group"]["dimensions"] == ["district"]
    out = ap.compute(c, ap.Group(result_id="r1", dimensions=["district"], measures=["visits"]))
    assert "unconfirmed" in out["date_evidence"]
    r["data"]["hasMore"] = True
    assert not view.matching_count(r["data"])
    assert profiling.profile(r["data"])["pagination"] == "partial"
