"""Readable runs, step plug-ins and prompt-to-workflow drafts (docs/AGENT_BUILDER.md)."""

from __future__ import annotations

import json
import os
import uuid
from types import SimpleNamespace

import pytest

from app import llm_gateway
from app.workflows import deliver, drafting, engine, plugins, readable, runner, scope, service
from tests.test_user_memory_db import _user_with_agents, factory  # noqa: F401 - the fixture is used by name

A, B, C, KB, TOOL, KEY = (str(uuid.uuid4()) for _ in range(6))
SIGNED = "https://files.example.com/u/1/sheet.csv?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=" + "a" * 120
CAT = {
    "agents": [{"id": A, "name": "Chief", "title": "", "default": True}, {"id": B, "name": "Marketing Pro", "title": "Campaigns", "default": False}],
    "tools": [{"id": TOOL, "slug": "gmail", "name": "Gmail", "database": False}],
    "apis": [{"id": "orders-db", "name": "Orders DB", "database": False}],
    "knowledge": [{"id": KB, "name": "Company wiki", "description": ""}],
    "channels": [{"id": "slack", "name": "Slack", "available": True, "linked": True}, {"id": "teams", "name": "Microsoft Teams", "available": True, "linked": False}],
    "workflows": [],
}


# ---------------------------------------------------------------- readable runs


def _prompt(**kw):
    step = {"name": "Check stock", "role": "Buyer", "instruction": "Read <run_input> and list low stock.\n\nThen say what to order."}
    return engine.build_prompt("Hourly watch", {**step, **kw}, "step 2 of 3", "Shop: demo", [("Read the sheet", f"Saved at {SIGNED}")],
                               [{"text": "Red shirt was low"}])  # fmt: skip


def test_a_step_prompt_reads_as_its_parts():
    brief = readable.parse(_prompt())
    assert (brief["workflow"], brief["where"], brief["step"], brief["role"]) == ("Hourly watch", "Step 2 of 3", "Check stock", "Buyer")
    assert brief["task"].endswith("Then say what to order.") and "Everything inside" not in brief["task"]
    assert brief["input"] == {"text": "Shop: demo"} and brief["notes"] == ["Red shirt was low"]
    assert brief["earlier"] == [{"name": "Read the sheet", "text": f"Saved at [sheet.csv]({SIGNED})"}]


def test_empty_input_json_items_and_plain_messages():
    p = engine.build_prompt("W", {"name": "S", "instruction": "Do it"}, "step 1 of 1, item 1 of 2", "", [("Rows", json.dumps([{"sku": "A"}]))], None, ("item 1", {"sku": "A"}))
    brief = readable.parse(p)
    assert brief["input"] is None and brief["earlier"][0]["data"] == [{"sku": "A"}] and brief["item"] == {"data": {"sku": "A"}}
    assert readable.parse("Run the workflow please") is None and readable.parse(readable.START + "broken") is None
    ref = {"workflow_run": {"workflow_id": "w", "run_id": "r"}}
    assert readable.message_meta("user", p, ref)["workflow_step"]["run_id"] == "r"
    assert readable.message_meta("assistant", p, ref) == {} and readable.message_meta("user", "hi", ref) == {}


def test_short_links_leave_short_ones_and_markdown_alone():
    assert readable.short_links("see https://a.co/x") == "see https://a.co/x"
    assert readable.short_links(f"[file]({SIGNED})") == f"[file]({SIGNED})"


def test_results_are_asked_for_in_plain_words_unless_read_as_data():
    steps = [{"name": "a"}, {"name": "b", "for_each": {"from": "previous"}}, {"name": "c"}, {"name": "d", "condition": {"type": "judge", "value": "x"}}]
    assert [engine.read_as_data(steps, i) for i in range(4)] == [True, False, False, False]
    assert engine.read_as_data([{"name": "a"}, {"name": "b"}, {"type": "transform"}], 0)
    assert "at a glance" in _prompt() and "at a glance" not in _prompt(output_schema={"type": "object"})


# ---------------------------------------------------------------- plug-ins


def test_steps_keep_valid_plugins():
    s = service.clean_step({"name": "S", "instruction": "x", "agent_id": A, "handoff": [A, B, B], "model": {"key_id": KEY, "model": "m"},
                            "scope": {"knowledge": [KB]}}, 0)  # fmt: skip
    assert s["handoff"] == [B] and s["model"] == {"key_id": KEY, "model": "m"} and s["scope"] == {"knowledge": [KB]}
    assert service.clean_step({"instruction": "x", "model": "fast"}, 0)["model"] == {"use": "fast"}
    assert "model" not in service.clean_step({"instruction": "x", "model": {}}, 0)
    for bad in ({"model": "gpt"}, {"model": {"key_id": "nope", "model": "m"}}, {"model": {"key_id": KEY}}, {"handoff": ["x"]}, {"handoff": "x"},
                {"handoff": [str(uuid.uuid4()) for _ in range(5)]}):  # fmt: skip
        with pytest.raises(service.WorkflowError):
            service.clean_step({"instruction": "x", **bad}, 0)


def test_knowledge_scope_narrows_what_a_step_searches():
    bases = {"wiki": SimpleNamespace(id=KB), "hr": SimpleNamespace(id=A)}
    assert scope.filter_knowledge(bases) == bases
    token = scope.STEP_SCOPE.set({"knowledge": [KB]})
    try:
        assert list(scope.filter_knowledge(bases)) == ["wiki"]
    finally:
        scope.STEP_SCOPE.reset(token)


async def test_a_step_model_is_only_its_own_agents(monkeypatch):
    spec = llm_gateway.ModelSpec(provider="openai", model="step-model", api_key="k", source="agent")
    token = llm_gateway.STEP_MODEL.set((A, spec))
    try:
        for agent, want in ((A, "step-model"), (B, None)):
            tokens = await llm_gateway.enter(None, None, SimpleNamespace(id=agent))
            got = (llm_gateway.CHOICES.get() or {}).get("agent")
            llm_gateway.leave(tokens)
            assert (got.model if got else None) == want
    finally:
        llm_gateway.STEP_MODEL.reset(token)


async def test_results_go_to_teams_and_named_channels(monkeypatch):
    import httpx

    url = "https://prod-01.westus.logic.azure.com:443/workflows/abc/triggers/manual/paths/invoke?sig=zz"
    opts = service.clean_options({"deliver": {"channels": ["slack", "Teams", "slack"], "teams_url": url}})["deliver"]
    assert opts["channels"] == ["slack", "teams"] and "sig=" not in json.dumps(service.public_options({"deliver": opts}))
    seen, sent = [], []

    async def notify(user, wf, run, word, link, now, channel=""):
        sent.append(channel)
        return {"to": channel, "ok": True, "detail": "", "at": now}

    monkeypatch.setattr(deliver, "_to_channel", notify)
    transport = httpx.MockTransport(lambda r: (seen.append(r), httpx.Response(202))[1])
    out = await deliver.deliver(opts, SimpleNamespace(id=1, email=""), {"id": "w", "name": "Stock"}, {"id": "r", "status": "succeeded", "output": "2 low"}, transport=transport)
    card = json.loads(seen[0].content)["attachments"][0]["content"]
    assert sent == ["slack", "teams"] and [o["ok"] for o in out] == [True] * 3 and card["body"][1]["text"] == "2 low"
    for bad in ({"teams_url": "https://evil.test/x"}, {"teams_url": "http://x.webhook.office.com/a"}, {"teams_url": "https://evil.test/.webhook.office.com"}, {"channels": ["pager"]}):
        with pytest.raises(service.WorkflowError):
            service.clean_options({"deliver": bad})


# ---------------------------------------------------------------- drafts from a prompt


def test_names_become_ids_and_unknown_ones_are_reported():
    raw = {"mode": "sequential", "steps": [
        {"name": "Read", "instruction": "Read mail", "tools": ["gmail", "Orders DB", "Salesforce"], "knowledge": "company wiki", "model": "fast"},
        {"name": "Write", "instruction": "Write", "agent": "marketing pro", "hand_over": ["Chief"], "model": "gpt-9"},
    ], "options": {"deliver": {"channels": ["slack", "fax"], "email": True}}}  # fmt: skip
    body, missing = drafting.to_body(raw, CAT)
    one, two = body["steps"]
    assert one["scope"] == {"connectors": [TOOL], "apis": ["orders-db"], "knowledge": [KB]} and one["model"] == {"use": "fast"}
    assert two["agent_id"] == B and two["handoff"] == [A] and "model" not in two and missing == ["Salesforce"]
    assert body["options"]["deliver"] == {"on": "always", "email": True, "channels": ["slack"]}
    service.clean_workflow(body)


def test_changing_a_workflow_keeps_what_the_drafter_cannot_see():
    current = {"steps": [{"id": "s1", "name": "Read", "instruction": "x", "model": {"key_id": KEY, "model": "m"}, "scope": {"skills": ["k"], "connectors": [TOOL]}}]}
    shown = drafting.messages("Add a step", CAT, current)[1]["content"]
    assert KEY not in shown and '"tools": ["Gmail"]' in shown
    body, _ = drafting.to_body({"steps": [{"id": "s1", "name": "Read", "instruction": "y"}, {"name": "New", "instruction": "z"}]}, CAT, current)
    assert body["steps"][0]["model"] == {"key_id": KEY, "model": "m"} and body["steps"][0]["scope"]["skills"] == ["k"]


@pytest.mark.skipif(not os.environ.get("CHECKME_TEST_DATABASE_URL"), reason="CHECKME_TEST_DATABASE_URL not set")
async def test_a_prompt_becomes_a_proposal_the_user_turns_on(factory, monkeypatch):  # noqa: F811
    import httpx
    from fastapi import FastAPI

    from app.db import get_db
    from app.deps import current_user
    from app.workflows import routes

    user, _ = await _user_with_agents(factory)
    other, _ = await _user_with_agents(factory)
    answers = [{"name": "Bad", "steps": []},
               {"name": "Stock watch", "steps": [{"name": "Check", "instruction": "Check stock"}], "summary": "Checks stock.", "needs": ["Connect Shopify"],
                "trigger": {"type": "schedule", "schedule": {"kind": "daily", "at": "09:00"}}}]  # fmt: skip
    asked = []

    async def ask(db, who, msgs):
        if msgs[0]["content"] == drafting.REVIEW:
            return {"problems": []}
        asked.append(msgs)
        return answers[min(len(asked), len(answers)) - 1]

    monkeypatch.setattr(drafting, "_ask", ask)
    me = {"user": user}
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")

    async def _db():
        async with factory() as s:
            yield s

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[current_user] = lambda: me["user"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/api/workflows/draft", json={"prompt": "Tell me when stock is low"})
        assert r.status_code == 200, r.text
        wf = r.json()["workflow"]
        assert wf["proposed"] and not wf["enabled"] and wf["next_run_at"] is None and r.json()["needs"] == ["Connect Shopify"]
        assert len(asked) == 2 and "refused" in asked[1][-1]["content"]
        # A change is returned, not saved.
        r = await c.post("/api/workflows/draft", json={"prompt": "Rename", "current": {"name": "X", "steps": wf["steps"]}})
        assert r.json()["body"]["name"] == "Stock watch" and "open in the canvas" in asked[-1][1]["content"]
        assert (await c.get("/api/workflows/plugins")).json()["agents"]
        # Another user can neither see nor turn it on, nor use this user's agents.
        me["user"] = other
        assert (await c.post(f"/api/workflows/{wf['id']}/enable")).status_code == 404
        mine = (await c.get("/api/workflows/plugins")).json()["agents"]
        me["user"] = user
        theirs = await c.post("/api/workflows", json={"name": "N", "mode": "single", "steps": [{"instruction": "x", "handoff": [mine[-1]["id"]]}]})
        assert theirs.status_code == 400 and "don't have" in theirs.json()["detail"]
        key = await c.post("/api/workflows", json={"name": "N", "mode": "single", "steps": [{"instruction": "x", "model": {"key_id": KEY, "model": "m"}}]})
        assert key.status_code == 400 and "isn't saved" in key.json()["detail"]
        on = await c.post(f"/api/workflows/{wf['id']}/enable")
        assert on.json()["enabled"] and on.json()["next_run_at"] and not on.json()["proposed"]


@pytest.mark.skipif(not os.environ.get("CHECKME_TEST_DATABASE_URL"), reason="CHECKME_TEST_DATABASE_URL not set")
async def test_a_step_runs_with_its_helpers_model_and_a_link_to_its_run(factory, monkeypatch):  # noqa: F811
    from sqlalchemy import select

    from app.agent import deep
    from app.models import ChatMessage, WorkflowRun, WorkspaceAgent

    user, _ = await _user_with_agents(factory)
    seen = {}

    async def fake(db, who, sid, rid, history, query, **kw):
        seen.update(kw, query=query, model=llm_gateway.STEP_MODEL.get())
        return {"text": "2 products are low.", "used_tools": []}

    monkeypatch.setattr(runner, "SessionLocal", factory)
    monkeypatch.setattr(deep, "run_deep_agent", fake)
    async with factory() as db:
        agents = (await db.execute(select(WorkspaceAgent).where(WorkspaceAgent.user_id == user.id))).scalars().all()
        first = agents[0]
        helper = WorkspaceAgent(user_id=user.id, name=f"Helper {uuid.uuid4().hex[:6]}")
        db.add(helper)
        await db.commit()
        step = {"name": "Check", "instruction": "Check", "agent_id": str(first.id), "handoff": [str(helper.id)], "model": {"use": "fast"}}
        row, _ = await service.create(db, user, {"name": "Stock", "mode": "single", "steps": [step]})
        run = WorkflowRun(user_id=user.id, workflow_id=row.id, trigger="manual", status="running", input="", steps=[], meta={})
        db.add(run)
        await db.commit()
        ids = (str(row.id), str(run.id))
        run_id, helper_id = run.id, helper.id
    prompt = engine.build_prompt("Stock", step, "step 1 of 1", "", [])
    res = await runner.make_step_runner(user.id, "Stock", run_id=run_id)(step, prompt, untrusted=False)
    assert [str(t.id) for t in seen["teammates"]] == [str(first.id), str(helper_id)] and "ask_teammate" in seen["query"]
    assert seen["model"][0] == str(first.id) and seen["model"][1].model and llm_gateway.STEP_MODEL.get() is None
    async with factory() as db:
        msg = (await db.execute(select(ChatMessage).where(ChatMessage.session_id == uuid.UUID(res["session_id"]), ChatMessage.role == "user"))).scalar_one()
        brief = readable.message_meta(msg.role, msg.content, msg.meta)["workflow_step"]
    assert (brief["workflow_id"], brief["run_id"]) == ids and "ask_teammate" not in msg.content


@pytest.mark.asyncio
async def test_a_long_prompt_is_read_whole_and_one_too_long_says_so(monkeypatch):
    async def catalog(db, user):
        return CAT

    monkeypatch.setattr(drafting.plugins, "catalog", catalog)
    seen = {}

    async def ask(msgs):
        seen["text"] = msgs[1]["content"]
        raise RuntimeError("stop")

    long = "word " * 20_000 + "THE END"
    with pytest.raises(drafting.DraftError, match="couldn't be reached"):
        await drafting.draft(None, None, long, ask=ask)
    assert "THE END" in seen["text"]
    with pytest.raises(drafting.DraftError, match="200,000"):
        await drafting.draft(None, None, "x" * 200_001, ask=ask)


def test_weekdays_can_be_named():
    for given in ("Monday", "mon", 0, "0"):
        t = service.clean_trigger({"type": "schedule", "schedule": {"kind": "weekly", "weekday": given, "at": "09:00"}})
        assert service.schedule_label(t) == "Every Monday at 09:00"
    with pytest.raises(service.WorkflowError):
        service.clean_trigger({"type": "schedule", "schedule": {"kind": "weekly", "weekday": "someday", "at": "09:00"}})
