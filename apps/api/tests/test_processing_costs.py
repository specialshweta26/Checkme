from datetime import UTC, datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from app import costs, decisions, optimization


def entry(mode, amount, decision=0, cohort="a", **kw):
    return NS(
        id="test",
        feature="workflow",
        cohort=cohort,
        mode=mode,
        created_at=datetime.now(UTC),
        usage=dict(
            llm=amount, decisions=decision, e2b=0, seconds=0, requests=0, tokens=0, models={}, missing=False, **kw
        ),
    )


def test_baseline_only_uses_prior_comparable_successes():
    runs = [
        entry("optimize", 0.1),
        entry("shadow", 0.05, 0.01),
        entry("off", 0.15),
        entry("off", 0.2, failed=True),
        entry("workflow", 0.05, 0.02),
        entry("workflow", 0.01, cohort="other"),
        entry("off", 0.99),
    ]
    row = costs.summarize(runs)["rows"][-1]
    assert row["matched"] == 1 and row["optimized"] == 3
    assert row["baseline"] == pytest.approx(0.10)
    assert row["compared"] == pytest.approx(0.07)


def test_cached_tokens_and_unpriced():
    u = {"models": {"gpt-6-luna": [1000, 100, 500, 1], "unknown": [2, 3, 0, 1]}}
    costs.price(u, costs.RATES)
    assert u["missing"] and u["llm"] == pytest.approx(0.000105)


@pytest.mark.asyncio
async def test_local_and_public_schedule(monkeypatch):
    from app.automations import sources

    monkeypatch.setattr(optimization, "enabled", AsyncMock(return_value=True))
    assert await optimization.schedule("u", "What is 735 × 735?") == "540225"
    assert await optimization.schedule("u", "Compute 1+2 and send it") is None
    assert await optimization.schedule("u", "Compute __import__('os')") is None
    fetch = AsyncMock(return_value={"status": "healthy"})
    monkeypatch.setattr(sources, "fetch", fetch)
    prompt = "Only if JSON https://example.org/status field status equals down, report a failure"
    assert "Skipped" in await optimization.schedule("u", prompt)
    assert fetch.call_args.kwargs["pinned"]
    fetch.return_value = {}
    assert await optimization.schedule("u", prompt) is None
    fetch.side_effect = TimeoutError()
    assert await optimization.schedule("u", prompt) is None


@pytest.mark.asyncio
async def test_trigger_guards(monkeypatch):
    data = {"mode": "optimize", "answers": {"relevant": {"value": False, "confidence": 0.999}}}
    monkeypatch.setattr(decisions, "evaluate", AsyncMock(return_value=data))
    row = NS(trigger_type="source", id=1, condition="is urgent")

    async def run(text):
        return (await optimization.event("u", 1, row, text, ""))[1]

    assert await run("routine update")
    assert not await run("x" * 7000)
    assert not await run("truncated")
    data["mode"] = "shadow"
    assert not await run("routine update")


@pytest.mark.asyncio
async def test_mail_shortcuts(monkeypatch):
    data = {
        "mode": "optimize",
        "answers": {"classification": {"value": "discard", "confidence": 0.99}, "urgency": {"value": 0}},
    }
    monkeypatch.setattr(decisions, "evaluate", AsyncMock(return_value=data))
    payload = {"latest": "For information only"}
    assert (await optimization.mail("u", payload, True))[1] == "discard"
    assert (await optimization.mail("u", payload, False))[1] is None
    data["answers"]["urgency"]["value"] = 1
    assert (await optimization.mail("u", payload, True))[1] is None
    data["mode"] = "shadow"
    assert (await optimization.mail("u", payload, True))[1] is None


def test_only_resolve_known_legacy_embedding_gap():
    r = entry("off", 0)
    r.usage.update(models={"text-embedding-3-small": [37, 0, 0, 1]}, missing=True)
    report = costs.summarize([r])
    assert report["recent"][0]["llm"] == pytest.approx(0.00000074)
    assert not report["recent"][0]["missing"]
    r.usage.update(version=2)
    assert costs.summarize([r])["recent"][0]["missing"]


@pytest.mark.parametrize(
    "condition,records,expected",
    [
        ("Only when status is urgent", [{"status": "normal"}], False),
        ("Only when status is urgent", [{"status": "normal"}, {"status": "URGENT"}], True),
        ("priority equals high", [{"priority": "low"}, {}], None),
        ("customer is unhappy", [{"customer": "Claire"}], None),
        ("Only when status is urgent or delayed", [{"status": "normal"}], None),
        ("status is urgent", [{"status": "urgent and more"}], None),
        ("status is urgent", [{"status": None}], None),
        ("data.status == urgent", [{"data": {"status": "urgent"}}], True),
    ],
)
def test_checked_fields(condition, records, expected):
    result = optimization.field_verdict(condition, records)
    assert (result and result["match"]) is expected


@pytest.mark.asyncio
async def test_local_event_skips_models_and_stale_verdict_falls_back(monkeypatch):
    enabled = AsyncMock(return_value=True)
    monkeypatch.setattr(optimization, "enabled", enabled)
    remote = AsyncMock(return_value={})
    monkeypatch.setattr(decisions, "evaluate", remote)
    row = NS(trigger_type="source", condition="Only when status is urgent", id=2)
    proof = optimization.field_verdict(row.condition, [{"status": "normal"}])
    assert (await optimization.event("u", 1, row, "text", "ctx", proof))[1]
    remote.assert_not_awaited()
    row.condition = "Only when status is normal"
    assert not (await optimization.event("u", 1, row, "text", "ctx", proof))[1]
    assert len(remote.call_args.args[3]) == 1
    enabled.return_value = False
    await optimization.event("u", 1, row, "text", "ctx", proof)
    assert len(remote.call_args.args[3]) == 4


@pytest.mark.asyncio
async def test_stock_route_and_fallback(monkeypatch):
    from app.workflows import engine, service

    spec = service.clean_workflow(service.template_body("support_router"))
    options = engine._options(spec["steps"])
    evidence = {"instructions": spec["merge"]["instruction"], "request": "I was charged twice on my invoice."}
    monkeypatch.setattr(optimization, "enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(decisions, "evaluate", AsyncMock(return_value={}))
    fallback = AsyncMock(return_value={"step": "s2"})
    result = await decisions.workflow_decision("u", "route", evidence, options, fallback)
    assert result["step"] == "s1"
    decisions.evaluate.assert_not_awaited()
    fallback.assert_not_awaited()
    for ambiguous in ("refund and technical error", "no refund", "general question"):
        assert optimization.local_route({**evidence, "request": ambiguous}, options) is None
    assert (
        optimization.local_route(
            {"instructions": "Route by field issue.team", "request": '{"issue":{"team":"Sales"}}'}, options
        )
        == "s3"
    )
    options[0]["does"] = "New instruction"
    assert (await decisions.workflow_decision("u", "route", evidence, options, fallback))["step"] == "s2"
    fallback.assert_awaited_once()


@pytest.mark.asyncio
async def test_bounded_draft(monkeypatch):
    from app import llm, llm_gateway
    from app.workflows import service

    spec = service.clean_workflow(service.template_body("support_router"))
    monkeypatch.setattr(optimization, "enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(llm_gateway, "enter", AsyncMock(return_value=[]))
    response = NS(choices=[NS(message=NS(content="Draft for review"))])
    monkeypatch.setattr(llm, "chat_complete", AsyncMock(return_value=response))

    async def draft(step):
        return await optimization.draft_support(None, NS(id=1), NS(id=2), spec, step, "ticket")

    step = spec["steps"][0]
    assert await draft({**step, "agent_id": "custom"}) is None
    assert await draft({**step, "instruction": "Send an email"}) is None
    llm.chat_complete.assert_not_awaited()
    assert (await draft(step))["used_tools"] == []
    llm.chat_complete.side_effect = TimeoutError()
    assert await draft(step) is None


def test_router_subtotal_only_counts_router_calls():
    usage = {"models": {}, "requests": 0, "decisions": 0, "tokens": 0}
    token = costs.CURRENT.set({"usage": usage, "user_id": "test"})
    try:
        costs.llm("a", 1, 2, 0)
        with costs.routing_cost():
            costs.llm("a", 10, 20, 0)
            costs.decision({"input_tokens": 100})
        costs.llm("a", 3, 4, 0)
        assert usage["route_models"] == {"a": [10, 20, 0, 1]}
        assert usage["models"] == {"a": [14, 26, 0, 3]}
        assert usage["route_decisions"] == usage["decisions"]
    finally:
        costs.CURRENT.reset(token)


def test_provider_spend_counts_mixed_runs_once():
    summary = costs.summarize([
        entry("shadow", 0.01, 0.002, connector_providers={"outlook": True, "gmail": True}),
        entry("shadow", 0.03, catalog_searched=True),
    ])
    assert set(summary["connector_spend"]) == {"mixed", "catalog"}
    assert summary["connector_spend"]["mixed"]["decisions"] == 0.002
    assert summary["connector_spend"]["catalog"]["llm"] == 0.03
