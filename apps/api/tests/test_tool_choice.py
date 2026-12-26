"""The model picks the connector's tool and judges the question; no list of business words does."""

import inspect
import re
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from app.agent import action_memory, connector_plan as cp, deep


@pytest.mark.asyncio
async def test_every_known_read_reaches_the_model(monkeypatch):
    redis = AsyncMock()
    redis.get.return_value = None
    monkeypatch.setattr(cp, "get_redis", lambda: redis)
    monkeypatch.setattr(cp, "record", AsyncMock())
    monkeypatch.setattr(cp.decisions, "evaluate", AsyncMock(return_value={}))
    monkeypatch.setattr(action_memory, "known", AsyncMock(return_value=[("gw", "srv__get_article_grid")]))
    ctx = deep.RunContext(db=None, user=NS(id="u"), query="lamp sale by product", connectors={"gw": NS(provider="mcp")})
    rows = [dict(connector_slug="gw", tool_name=f"srv__get_sale_{i}", description="sale", read_only=True) for i in range(9)]
    rows.append(dict(connector_slug="gw", tool_name="srv__get_movement", description="Pieces moved per item", read_only=True))
    rows.append(dict(connector_slug="gw", tool_name="srv__delete_item", description="", destructive=True))
    got = await cp.shortlist(ctx, "lamp sale by product", rows)
    more = " ".join(got[-1]["also_available"])
    assert "srv__get_movement - Pieces moved per item" in more  # ranked out by words, still offered
    assert "srv__get_article_grid" in more  # answered this user before
    assert "delete" not in more
    names = {r["tool_name"] for r in got}
    assert all(f"srv__get_sale_{i}" in names or f"srv__get_sale_{i}" in more for i in range(9))


def test_no_business_word_lists_choose_or_judge_an_answer():
    from app.agent import analysis_plan, analytical_routes, catalog_sync, coverage, multiplan, profiling

    words = re.compile(r"(?<![a-z])(revenue|inventory|gmv|merchandis\w*|sku|mrp|sell.through)(?![a-z])", re.I)
    for module in (analysis_plan, analytical_routes, catalog_sync, coverage, multiplan, profiling):
        assert not words.search(inspect.getsource(module)), module.__name__


def test_a_leader_is_named_from_rows_split_into_variants():
    from app.agent.read_context import ANSWER

    assert "add them up by the item's name first" in ANSWER and "never answer that no leader" in ANSWER


@pytest.mark.asyncio
async def test_a_read_still_looking_for_the_right_tool_keeps_its_tools(monkeypatch):
    """"Shopper stop sale store wise": the name was tried as the wrong kind of filter first, and the turn was stopped at
    its 14th quick step while it was finding the tool that had the answer."""
    from langchain_core.messages import AIMessage, HumanMessage

    from app.agent import analysis_plan, read_context

    class Request:
        def __init__(self, tools):
            self.tools, self.messages, self.system_message = tools, [HumanMessage("q")], None

        def override(self, **changes):
            other = Request(self.tools)
            other.__dict__.update(self.__dict__)
            other.__dict__.update(changes)
            return other

    ctx = deep.RunContext(db=None, user=NS(id="u"), connectors={}, query="Shoppers Stop sale by store")
    ctx.results = [{"result_id": "r1", "analytics_read": True, "data": {"rows": []}, "tool_name": "t", "connector_slug": "gw", "args": {}}]
    tools = [NS(name=n) for n in ("search_tools", "call_tool", "aggregate_result")]
    seen = []

    async def handler(request):
        seen.append(len(request.tools))
        return AIMessage("")

    guard = read_context.ReadContext(ctx)
    monkeypatch.setattr(guard, "scoped", lambda request: request)
    ctx.routing.update(analysis=analysis_plan.Intent(operation="group"), read_model_calls=20)
    await guard.awrap_model_call(Request(tools), handler)
    assert seen == [3]
    ctx.routing["read_started"] = read_context.time.monotonic() - read_context.PERIOD_SECONDS - 1
    await guard.awrap_model_call(Request(tools), handler)
    assert seen[-1] == 0  # it does end: answer with what there is
