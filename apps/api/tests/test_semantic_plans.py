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


async def test_context_restores_tools_after_discovery_or_expansion(store):
    from app.agent import read_context as rc

    await train()
    for mode in ("discovery", "expand", "failed", "permission", "pending", "unobserved"):
        c = ctx()
        await sp.recall(c, "paraphrase")
        expand = rc.expand_tool(c)
        full = [NS(name=n) for n in ("call_tool", "search_tools", "computer_exec", "inspect_result")]
        messages = []
        req = NS(tools=full + [expand], messages=messages, override=lambda **kw: NS(**kw))
        mw = rc.ReadContext(c)
        assert [t.name for t in mw.scoped(req).tools] == ["call_tool", "search_tools", "inspect_result", rc.EXPAND]
        messages.append(NS(tool_calls=[dict(name="call_tool")]))
        if mode != "unobserved":
            read(c)
            assert expand in mw.scoped(req).tools
        if mode == "discovery":
            messages.append(NS(tool_calls=[dict(name="search_tools")]))
        elif mode == "expand":
            await expand.ainvoke({})
        elif mode == "failed":
            read(c, result={"partial": True})
        elif mode == "permission":
            c.connectors.clear()
        elif mode == "pending":
            c.pending.append("confirmation")
        assert mw.scoped(req).tools == full
        assert mw.scoped(req).tools == full


async def test_bound_schemas_and_fallback():
    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.tools import StructuredTool
    from app.agent import read_context as rc

    c = ctx()
    step = ["data", "get_sales", ["brand"]]
    c.routing["semantic"] = dict(
        selected="k", plans={"k": {"steps": [step]}}, rev=sp.fingerprint(c), epoch=0, seen=[], info={}
    )
    bound = []

    class Model(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            bound.append({t.name for t in tools})
            return self

    async def execute():
        read(c)
        return "result"

    model = Model(
        responses=[
            AIMessage(content="", tool_calls=[{"id": "a", "name": "call_tool", "args": {}}]),
            AIMessage(content="", tool_calls=[{"id": "b", "name": rc.EXPAND, "args": {}}]),
            AIMessage(content="done"),
        ]
    )
    tools = [
        StructuredTool.from_function(coroutine=execute, name=n, description=n) for n in ("call_tool", "computer_exec")
    ]
    graph = create_agent(model, tools=[*tools, rc.expand_tool(c)], middleware=[rc.ReadContext(c)])
    await graph.ainvoke({"messages": [("user", "query")]})
    assert bound == [{"call_tool", rc.EXPAND}, {"call_tool", rc.EXPAND}, {"call_tool", "computer_exec"}]


async def test_direct_exact_read_and_parameter_guards(store, monkeypatch):
    from app.agent import read_binding as rb, deep
    from app.desktop import client
    from app.agent.read_context import relevant
    from langchain_core.messages import HumanMessage, AIMessage

    q = "Get net sales for Alpine on 21 December 2026"
    args = {"brand": "ALPINE", "from": "2026-12-21", "to": "2026-12-21"}
    c = ctx()
    await sp.recall(c, q)
    sp.observe(c, "data", "get_sales", "get_sales", args, {"total": 42}, True, None)
    await sp.finish(c, True)
    assert "Alpine" not in str(store) and "2026-12-21" not in str(store)
    c = ctx()
    await sp.recall(c, q)
    assert rb.resolve(c.routing["semantic"]) == ("data", "get_sales", args)
    monkeypatch.setattr(client, "prefer_local", lambda: False)
    monkeypatch.setattr(deep, "_is_user_mcp", lambda conn: True)
    monkeypatch.setattr(sp.cp, "refresh", AsyncMock())

    async def invoke(context, slug, name, fields):
        assert context.routing["binding_read"]
        sp.observe(context, slug, name, name, fields, {"total": 42}, True, None)
        return {"partial": True, "result_id": "r1", "left_out_items": 500}

    monkeypatch.setattr(deep, "call_user_tool", invoke)
    messages = await rb.run(c)
    assert messages[1].type == "tool" and messages[1].tool_call_id == messages[0].tool_calls[0]["id"]
    assert c.routing["semantic"]["info"]["direct_read"]
    assert "binding_read" not in c.routing
    c = ctx()
    await sp.recall(c, q.replace("Alpine", "Lakes"))
    assert not await rb.run(c)
    assert not rb.bind("Get Alpine today", args)
    assert not rb.bind("Alpine Alpine", {"brand": "Alpine"})
    assert not rb.bind("Get sales", {"brand": "Alpine"})
    history = [
        HumanMessage(content="Alpine"),
        AIMessage(content="old"),
        HumanMessage(content="unrelated"),
        AIMessage(content="other"),
        HumanMessage(content="recent"),
        AIMessage(content="latest"),
        HumanMessage(content=q),
    ]
    assert relevant(history, q) == history[:2] + history[4:]


async def test_account_day_rolls_forward_and_ambiguous_dates_fall_back():
    from datetime import date
    from app.agent import read_binding as rb

    q = "Sales for North today"
    key = sp.cp.digest(q)
    args = {"from": "2026-12-31", "brand": "North"}
    slots = rb.bind(q, args, date(2026, 12, 31))
    state = dict(
        text=q, selected=key, field=key, plans={key: dict(slots=slots, steps=[["data", "get_sales", sorted(args)]])}
    )
    assert rb.resolve(state, date(2027, 1, 1))[2]["from"] == "2027-01-01"
    assert not rb.bind(q, args, date(2027, 1, 1))
    assert not rb.bind(q + " and today", args, date(2026, 12, 31))


async def test_compact_only_changes_fixed_rules_and_keeps_latest_context():
    from app.agent.read_context import reduced_request
    from langchain_core.messages import SystemMessage, HumanMessage

    c = ctx()
    c.routing.update(read_rules=("original instructions", "read rules"), semantic={"text": "query", "info": {}})
    system = SystemMessage(content=[{"type": "text", "text": "original instructions\nextra policy"}])
    messages = [HumanMessage(content="context", id="checkme-turn-context"), HumanMessage(content="query")]
    req = NS(system_message=system, messages=messages, override=lambda **kw: NS(**kw))
    reduced = reduced_request(req, [], c)
    assert reduced.system_message.text == "read rules\nextra policy"
    assert req.system_message.text == "original instructions\nextra policy"
    assert reduced.messages == messages


async def test_period_plan_rebinds_and_reconciles(store, monkeypatch):
    from datetime import date
    from app.agent import deep, period_memory as pm, periods, read_binding
    from app.desktop import client

    def setup():
        c = ctx()
        c.connectors["data"].server_url = "https://example.test"
        c.routing["period_request"] = True
        c.results, c.injections, c.derived, c.used_tools = [], [], [], []
        c.db = None
        return c

    q = "alpine demand trend last 2 weeks"
    monkeypatch.setattr(client, "prefer_local", lambda: False)
    monkeypatch.setattr(read_binding, "local_day", lambda ctx: date(2026, 1, 12))
    calls = []

    async def fetch(c, slug, name, args):
        calls.append(args.copy())
        count = (date.fromisoformat(args["finish"]) - date.fromisoformat(args["begin"])).days + 1
        raw = {"total": count}
        c.results.append(
            dict(
                result_id="r" + str(len(c.results) + 1),
                connector_slug=slug,
                tool_name=name,
                source_tool="data.get_summary",
                data=raw,
                args=args,
                analytics_read=True,
                period_revision=sp.cp.revision(c.connectors[slug]),
            )
        )
        sp.observe(c, slug, name, name, args, raw, True, None)
        return raw

    monkeypatch.setattr(deep, "call_user_tool", fetch)
    c = setup()
    await sp.recall(c, q)
    await fetch(
        c,
        "data",
        "get_summary",
        dict(begin="2025-12-29", finish="2026-01-11", region="Alpine", division=None, format=""),
    )
    result = await periods.summary_tool(c).ainvoke(
        dict(
            result_id="r1",
            start="2025-12-29",
            end="2026-01-11",
            interval="week",
            start_key="begin",
            end_key="finish",
            metrics=["$.total"],
            label="private",
        )
    )
    assert result["series"][0]["reconciled"]
    await sp.finish(c, True)
    assert "ALPINE" not in str(store) and "2025-12-29" not in str(store) and "private" not in str(store)
    c = setup()
    assert await sp.recall(c, q)
    monkeypatch.setattr(read_binding, "local_day", lambda ctx: date(2026, 1, 19))
    messages = await pm.run(c)
    assert len(messages) == 2 and messages[-1].name == "summarize_periods"
    assert calls[3] == dict(region="Alpine", division=None, format="", begin="2026-01-05", finish="2026-01-18")
    assert len(calls) == 6 and c.routing["semantic"]["info"]["period_reused"]
    c = setup()
    await sp.recall(c, q)
    c.connectors["data"].credentials_enc = "rev2"
    assert not await pm.run(c)
    c = setup()
    await sp.recall(c, q.replace("alpine", "Pacific"))
    assert not await pm.run(c)
    assert len(calls) == 6
    assert not pm.window("last 4 weeks compared to last 5 days", date.today())


async def test_full_range_first_and_individual_fallback(monkeypatch):
    from datetime import date
    from app.agent import period_memory as pm, read_binding

    monkeypatch.setattr(read_binding, "local_day", lambda c: date(2026, 1, 12))
    c = ctx()
    c.routing["period_request"] = True
    c.injections = []
    c.query = "Alpine demand last 2 weeks"
    fn = lambda args: pm.interval_redirect(c, "data", "get_summary", args)
    args = dict(begin="2025-12-29", finish="2026-01-04")
    whole = dict(begin="2025-12-29", finish="2026-01-11")
    assert not fn(whole)
    assert fn(args)["full_range"] == whole
    assert not fn(args)
    c.routing["period_expanded"] = True
    assert not fn(dict(begin="2026-01-05", finish="2026-01-11"))
