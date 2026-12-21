from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app import decisions as d
from app.workflows import engine, runner

Q = d.predicate("answer", "Is there a refund?")
P = {"name": "answer", "type": "predicate", "probability": 0.99}


@pytest.mark.parametrize(
    "item",
    [
        {**P, "type": "refusal"},
        {**P, "probability": 1.1},
        {**P, "probability": float("nan")},
        {**P, "probability": True},
        {**P, "name": "other"},
    ],
)
def test_invalid(item):
    with pytest.raises(ValueError):
        d.parse({"answers": [item]}, [Q])


def test_mixed():
    choice = {"name": "document", "type": "choice", "choice": "invoice", "confidence": 0.95}
    score = {"name": "urgency", "type": "score", "score": 1.5, "confidence": 0.7}
    result = d.parse({"answers": [choice, score, {**P, "probability": 0.01}]}, [Q, d.DOCUMENT, d.URGENCY])
    assert result["answer"] == {"value": False, "confidence": 0.99}
    assert result["document"]["value"] == "invoice" and result["urgency"]["value"] == 1.5
    with pytest.raises(ValueError):
        d.parse({"answers": [{**choice, "choice": "other-tenant"}]}, [d.DOCUMENT])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,confidence,used", [("shadow", 1, False), ("workflow", 0.94, False), ("workflow", 0.99, True)]
)
async def test_workflows(monkeypatch, mode, confidence, used):
    async def evaluate(uid, feature, evidence, questions):
        return {
            "mode": mode,
            "answers": {
                "answer": {"value": False, "confidence": confidence},
                "step": {"value": "step1", "confidence": confidence},
            },
        }

    monkeypatch.setattr(d, "evaluate", evaluate)
    monkeypatch.setattr(d, "compare", AsyncMock())
    original = AsyncMock(return_value={"step": "a", "answer": True})
    options = engine._options([{"id": "a"}, {"id": "b"}])
    out = await d.workflow_decision("user", "route", "test", options, original)
    assert out["step"] == ("b" if used else "a")
    out = await d.workflow_decision("user", "judge", "test", None, original)
    assert out["answer"] is (not used)
    assert original.await_count == (0 if used else 2)


@pytest.mark.asyncio
async def test_engine_judge_and_local_rules(monkeypatch):
    mock = AsyncMock(return_value={"mode": "workflow", "answers": {"answer": {"value": True, "confidence": 1}}})
    monkeypatch.setattr(d, "evaluate", mock)
    decide = runner.make_decider("uid")
    assert (await engine.condition_holds({"type": "contains", "value": "refund"}, "refund", {}, decide))[0]
    mock.assert_not_awaited()
    ok, reason = await engine.condition_holds({"type": "judge", "value": "Is this a refund?"}, "refund", {}, decide)
    assert ok and "OpenAI Decisions" in reason
    mock.assert_awaited_once()


@pytest.fixture
def configured(monkeypatch):
    from app import db
    from app.model_keys import service

    store = {}

    @asynccontextmanager
    async def session():
        yield None

    async def get(k):
        return store.get(k)

    async def set_(k, v, ex=None):
        store[k] = v

    r = SimpleNamespace(get=get, set=set_, delete=AsyncMock(), incr=AsyncMock(return_value=1), expire=AsyncMock())
    monkeypatch.setattr(db, "SessionLocal", session)
    monkeypatch.setattr(service, "load_choices", AsyncMock(return_value={}))
    monkeypatch.setattr(
        d, "get_settings", lambda: SimpleNamespace(decisions_enabled=True, openai_api_key="fake-test-value")
    )
    monkeypatch.setattr(d, "get_redis", lambda: r)
    monkeypatch.setattr(d, "count", AsyncMock())
    monkeypatch.setattr(d, "reserve", AsyncMock(return_value=True))
    monkeypatch.setattr(d, "request", AsyncMock(return_value={"answers": [P], "usage": {"input_tokens": 50}}))
    return store


@pytest.mark.asyncio
async def test_opt_in_cache_and_scope(configured):
    async def run(uid):
        return await d.evaluate(uid, "judge", "secret=abc123 https://example.org", [Q])

    assert not await run("a")
    for uid in ("a", "b"):
        configured[d.keys(uid)[0]] = b"shadow"
        assert await run(uid)
        assert await run(uid)
    assert d.request.await_count == 2
    assert "abc123" not in str(d.request.call_args) and "example.org" not in str(d.request.call_args)
    assert "secret=" not in str(configured)


@pytest.mark.asyncio
async def test_fallback_retry_limits_and_unsupported_provider(configured):
    from app.model_keys import service

    configured[d.keys("a")[0]] = b"shadow"
    d.request.side_effect = httpx.ConnectError("unavailable")
    assert not await d.evaluate("a", "judge", "test", [Q])
    assert d.request.await_count == 2
    d.reserve.return_value = False
    assert not await d.evaluate("a", "judge", "test", [Q])
    d.reserve.return_value = True
    service.load_choices.return_value = {"small": d.llm_gateway.ModelSpec("anthropic", "other", api_key="test")}
    assert not await d.evaluate("a", "judge", "test", [Q])
    assert d.request.await_count == 2


@pytest.mark.asyncio
async def test_scoped_comparison_isolated(configured):
    configured[d.keys("a")[0]] = b"watch:42"
    for uid, feature, ident in (("b", "watch", 42), ("a", "watch", 43), ("a", "inbox", 42), ("a", "scheduled", None)):
        assert not await d.evaluate(uid, feature, "test", [Q], watch_id=ident)
    d.request.assert_not_awaited()
    assert (await d.evaluate("a", "watch", "test", [Q], watch_id=42))["mode"] == "shadow"
    d.request.assert_awaited_once()
