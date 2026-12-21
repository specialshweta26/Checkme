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
