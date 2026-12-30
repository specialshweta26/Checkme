"""Workflow routes, background runs, webhooks and the scheduler against Postgres (docs/AGENT_BUILDER.md).

Skipped unless CHECKME_TEST_DATABASE_URL is set. Steps run through a fake step runner, so no model is called."""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI

from tests.test_teams_db import env  # noqa: F401 - the fixture is used by name
from tests.test_user_memory_db import _user_with_agents, factory  # noqa: F401 - the fixture is used by name

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


@pytest.fixture
def wired(factory, monkeypatch):  # noqa: F811
    from app.workflows import runner

    calls = []

    def fake_runner(user_id, wf_name, run_id=None):
        async def run_step(step, prompt, *, untrusted):
            calls.append({"user": user_id, "step": step.get("name"), "prompt": prompt, "untrusted": untrusted})
            await asyncio.sleep(0.01)
            if step.get("output_schema"):
                text = '{"overdue": [{"vendor": "Acme", "waiting_for": "quote"}, {"vendor": "Globex", "waiting_for": "invoice"}]}'
                return {"text": text, "used_tools": [], "pending": False, "session_id": None}
            return {"text": f"done: {step.get('name')}", "used_tools": [], "pending": False, "session_id": None}

        return run_step

    def fake_decider(user_id):
        async def decide(messages):
            text = messages[-1]["content"]
            if "short notebook" in messages[0]["content"]:
                return {"notes": ["Acme price $59", "Ticket 7 handled"]}
            if "route one piece of work" in messages[0]["content"]:
                return {"step": "s1" if "charged" in text else "s2", "reason": "fake"}
            if '"status"' in text:  # something was done already
                return {"action": "finish", "reason": "done"}
            return {"action": "delegate", "tasks": [{"worker": "s1", "task": "facts"}, {"worker": "s2", "task": "analyse"}]}

        return decide

    # The scheduler also starts due workflows that other tests left in the database; no worker runs here to pick up a
    # run that found every slot taken.
    monkeypatch.setattr(runner.get_settings(), "workflow_concurrency", 50)
    monkeypatch.setattr(runner, "SessionLocal", factory)
    monkeypatch.setattr(runner, "make_step_runner", fake_runner)
    monkeypatch.setattr(runner, "make_decider", fake_decider)
    return factory, calls


def _client(factory, user):  # noqa: F811
    from app.db import get_db
    from app.deps import current_user
    from app.workflows.routes import hook_router, router

    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.include_router(hook_router, prefix="/api")

    async def db_dep():
        async with factory() as db:
            yield db

    app.dependency_overrides[get_db] = db_dep
    app.dependency_overrides[current_user] = lambda: user
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app.test")


async def _wait(client, run_id, until=("succeeded", "failed", "needs_approval")):
    for _ in range(200):
        r = (await client.get(f"/api/workflows/runs/{run_id}")).json()
        if r["status"] in until:
            return r
        await asyncio.sleep(0.02)
    raise AssertionError(f"run stuck: {r}")


async def test_templates_become_workflows_that_run_sequentially_and_in_parallel(wired):
    factory, calls = wired
    user, (chief, writer) = await _user_with_agents(factory, "Writer")
    async with _client(factory, user) as c:
        cat = (await c.get("/api/workflows/templates")).json()
        assert len(cat["templates"]) >= 13
        seq = (await c.post("/api/workflows/from-template", json={"template": "invoice_po_reconciliation"})).json()
        par = (await c.post("/api/workflows/from-template", json={"template": "social_posts"})).json()
        assert seq["mode"] == "sequential" and par["mode"] == "parallel" and par["merge"]["instruction"]
        # Point one step at a specific agent.
        steps = seq["steps"]
        steps[1]["agent_id"] = str(writer.id)
        patched = (await c.patch(f"/api/workflows/{seq['id']}", json={"steps": steps})).json()
        assert patched["steps"][1]["agent_id"] == str(writer.id)

        run = (await c.post(f"/api/workflows/{seq['id']}/run", json={"input": "PO-1 vs INV-1"})).json()
        assert run["status"] == "queued"
        done = await _wait(c, run["id"])
        assert done["status"] == "succeeded", done
        assert [s["status"] for s in done["steps"]] == ["succeeded"] * 3
        assert done["output"] == "done: Exceptions"
        assert "done: Extract" in done["steps"][1]["input"]

        prun = (await c.post(f"/api/workflows/{par['id']}/run", json={"input": "launch news"})).json()
        pdone = await _wait(c, prun["id"])
        assert pdone["status"] == "succeeded" and pdone["steps"][-1]["kind"] == "merge"
        assert all(f"done: {n}" in pdone["steps"][-1]["input"] for n in ("LinkedIn", "X thread", "Instagram"))

        listed = (await c.get("/api/workflows")).json()["workflows"]
        assert {w["id"] for w in listed} == {seq["id"], par["id"]}
        assert all(w["last_run"]["status"] == "succeeded" for w in listed)
        history = (await c.get(f"/api/workflows/{seq['id']}/runs")).json()["runs"]
        assert len(history) == 1 and "output" not in history[0]["steps"][0]


async def test_another_user_cannot_see_or_run_a_workflow_or_use_their_agents(wired):
    factory, _ = wired
    owner, _ = await _user_with_agents(factory)
    other, (other_chief,) = await _user_with_agents(factory)
    async with _client(factory, owner) as c:
        wf = (await c.post("/api/workflows/from-template", json={"template": "policy_answers"})).json()
        bad = await c.post(
            "/api/workflows",
            json={"name": "X", "mode": "single", "steps": [{"instruction": "x", "agent_id": str(other_chief.id)}]},
        )
        assert bad.status_code == 400 and "agent you don't have" in bad.json()["detail"]
    async with _client(factory, other) as c:
        assert (await c.get(f"/api/workflows/{wf['id']}")).status_code == 404
        assert (await c.post(f"/api/workflows/{wf['id']}/run", json={})).status_code == 404
        assert (await c.get("/api/workflows")).json()["workflows"] == []


async def test_webhook_runs_once_per_event_and_needs_the_secret(wired):
    factory, calls = wired
    user, _ = await _user_with_agents(factory)
    async with _client(factory, user) as c:
        wf = (await c.post("/api/workflows/from-template", json={"template": "ticket_triage"})).json()
        secret = wf["webhook_secret"]
        assert wf["webhook_url"].endswith(f"/api/workflow-hooks/{wf['id']}")
        assert "webhook_secret" not in (await c.get(f"/api/workflows/{wf['id']}")).json()
        url = f"/api/workflow-hooks/{wf['id']}"
        assert (await c.post(url, json={"subject": "x"}, headers={"X-Lumio-Secret": "wrong"})).status_code == 404
        first = (await c.post(url, json={"subject": "Login broken"}, headers={"X-Lumio-Secret": secret, "X-Event-Id": "evt-1"})).json()
        again = (await c.post(url, json={"subject": "Login broken"}, headers={"X-Lumio-Secret": secret, "X-Event-Id": "evt-1"})).json()
        assert first["duplicate"] is False and again["duplicate"] is True and again["run_id"] == first["run_id"]
        done = await _wait(c, first["run_id"])
        assert done["trigger"] == "webhook" and done["status"] == "succeeded"
        assert all(call["untrusted"] for call in calls)  # webhook payloads are third-party data
        assert "Login broken" in calls[0]["prompt"]
        rotated = (await c.post(f"/api/workflows/{wf['id']}/webhook-secret")).json()["webhook_secret"]
        assert (await c.post(url, json={}, headers={"X-Lumio-Secret": secret})).status_code == 404
        assert (await c.post(url, json={}, headers={"X-Lumio-Secret": rotated})).status_code == 200


async def test_the_scheduler_starts_due_workflows_and_moves_them_on(wired):
    from sqlalchemy import update

    from app.models import Workflow
    from app.workflows import runner

    factory, calls = wired
    user, _ = await _user_with_agents(factory)
    async with _client(factory, user) as c:
        wf = (await c.post("/api/workflows/from-template", json={"template": "kpi_digest"})).json()
        assert wf["next_run_at"] and wf["trigger_label"] == "Weekdays at 08:30"
        async with factory() as db:
            await db.execute(update(Workflow).where(Workflow.id == wf["id"]).values(next_run_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
            await db.commit()
        started = await runner.tick()
        assert started >= 1
        runs = (await c.get(f"/api/workflows/{wf['id']}/runs")).json()["runs"]
        assert runs and runs[0]["trigger"] == "schedule"
        await _wait(c, runs[0]["id"])
        after = (await c.get(f"/api/workflows/{wf['id']}")).json()
        assert datetime.fromisoformat(after["next_run_at"]) > datetime.now(timezone.utc)
        # Turning it off stops scheduling.
        off = (await c.patch(f"/api/workflows/{wf['id']}", json={"enabled": False})).json()
        assert off["enabled"] is False and off["next_run_at"] is None


async def test_router_and_supervisor_templates_run_through_the_routes(wired):
    factory, calls = wired
    user, _ = await _user_with_agents(factory)
    async with _client(factory, user) as c:
        router = (await c.post("/api/workflows/from-template", json={"template": "support_router"})).json()
        sup = (await c.post("/api/workflows/from-template", json={"template": "research_brief"})).json()
        assert router["mode"] == "router" and router["merge"]["name"] == "Router"
        assert sup["mode"] == "supervisor" and sup["merge"]["instruction"]
        r = await _wait(c, (await c.post(f"/api/workflows/{router['id']}/run", json={"input": "I was charged twice"})).json()["id"])
        assert r["status"] == "succeeded" and r["output"] == "done: Billing"
        assert [s["status"] for s in r["steps"]] == ["succeeded", "succeeded", "skipped", "skipped"]
        s = await _wait(c, (await c.post(f"/api/workflows/{sup['id']}/run", json={"input": "free tier?"})).json()["id"])
        assert s["status"] == "succeeded" and s["output"] == "done: Supervisor"
        assert [x["kind"] for x in s["steps"]] == ["supervisor", "delegation", "delegation"]
        assert s["steps"][0]["decisions"][0]["action"] == "delegate"
        # Switching a workflow's mode gives it the new mode's lead.
        sw = (await c.patch(f"/api/workflows/{sup['id']}", json={"mode": "router"})).json()
        assert sw["mode"] == "router" and sw["merge"]["name"] == "Router"


async def test_memory_keeps_notes_between_runs_and_steps_see_them(wired):
    factory, calls = wired
    user, _ = await _user_with_agents(factory)
    async with _client(factory, user) as c:
        wf = (await c.post("/api/workflows/from-template", json={"template": "competitor_watch"})).json()
        assert wf["options"] == {"memory": True} and wf["notes"] == []
        await _wait(c, (await c.post(f"/api/workflows/{wf['id']}/run", json={"input": "Acme"})).json()["id"])
        for _ in range(50):
            got = (await c.get(f"/api/workflows/{wf['id']}")).json()
            if got["notes"]:
                break
            await asyncio.sleep(0.02)
        assert [n["text"] for n in got["notes"]] == ["Acme price $59", "Ticket 7 handled"]
        calls.clear()
        await _wait(c, (await c.post(f"/api/workflows/{wf['id']}/run", json={"input": "Acme"})).json()["id"])
        assert calls and all("Acme price $59" in call["prompt"] and call["untrusted"] for call in calls)
        # The user can edit the notes and turn memory off.
        edited = (await c.patch(f"/api/workflows/{wf['id']}", json={"notes": ["only this"], "options": {"memory": False}})).json()
        assert [n["text"] for n in edited["notes"]] == ["only this"] and edited["options"]["memory"] is False


async def test_api_connections_are_private_and_never_return_the_secret(factory, monkeypatch):  # noqa: F811
    from app.api_connections import service as api
    from app.api_connections.routes import router as api_router
    from app.connectors import urlsafety

    async def ok(url):
        return url

    monkeypatch.setattr(urlsafety, "validate_public_url", ok)
    owner, (chief, helper) = await _user_with_agents(factory, "Helper")
    other, _ = await _user_with_agents(factory)

    def client(user):
        c = _client(factory, user)
        c._transport.app.include_router(api_router, prefix="/api")
        return c

    async with client(owner) as c:
        made = await c.post("/api/api-connections", json={"name": "Shop API", "base_url": "https://api.shop.test/v1", "auth_value": "Bearer sk-1",
                                                          "allowed_methods": ["GET", "POST"], "agent_ids": [str(helper.id)]})
        body = made.json()
        assert made.status_code == 200 and body["slug"] == "shop-api" and body["has_secret"] and body["auth_header"] == "Authorization"
        assert "sk-1" not in made.text and "auth_value" not in body
        dup = (await c.post("/api/api-connections", json={"name": "Shop API", "base_url": "https://api.shop.test/v2"})).json()
        assert dup["slug"] == "shop-api-2"
        bad = await c.post("/api/api-connections", json={"name": "X", "base_url": "ftp://x"})
        assert bad.status_code == 400
        listed = (await c.get("/api/api-connections")).json()["connections"]
        assert len(listed) == 2 and "sk-1" not in str(listed)
        patched = (await c.patch(f"/api/api-connections/{body['id']}", json={"description": "orders"})).json()
        assert patched["has_secret"]  # untouched when no new value is sent
    async with factory() as db:
        assert set(await api.for_agent(db, owner, helper)) == {"shop-api", "shop-api-2"}
        assert set(await api.for_agent(db, owner, chief)) == {"shop-api-2"}  # only Helper may use the first
        assert set(await api.for_agent(db, owner, helper, only=["shop-api"])) == {"shop-api"}
    async with client(other) as c:
        assert (await c.get("/api/api-connections")).json()["connections"] == []
        assert (await c.patch(f"/api/api-connections/{body['id']}", json={"name": "mine"})).status_code == 404
        assert (await c.delete(f"/api/api-connections/{body['id']}")).status_code == 404


async def test_vendor_followups_loops_over_structured_output(wired):
    factory, calls = wired
    user, _ = await _user_with_agents(factory)
    async with _client(factory, user) as c:
        wf = (await c.post("/api/workflows/from-template", json={"template": "vendor_followups"})).json()
        assert wf["steps"][1]["for_each"]["from"] == "previous" and wf["steps"][1]["condition"]["op"] == "not_empty"
        run = await _wait(c, (await c.post(f"/api/workflows/{wf['id']}/run", json={"input": "vendors"})).json()["id"])
        assert run["status"] == "succeeded", run
        find, draft = run["steps"]
        assert find["data"]["overdue"][0]["vendor"] == "Acme"
        assert [i["name"] for i in draft["items"]] == ["Acme", "Globex"] and all(i["status"] == "succeeded" for i in draft["items"])
        assert draft["condition_result"]["ran"] is True
        listed = (await c.get(f"/api/workflows/{wf['id']}/runs")).json()["runs"][0]
        assert "output" not in listed["steps"][1]["items"][0]  # the list view stays small


async def test_mail_trigger_runs_through_a_linked_automation(wired, monkeypatch):
    from app.automations import service as automations
    from app.models import Automation

    factory, calls = wired
    user, _ = await _user_with_agents(factory)
    async with _client(factory, user) as c:
        wf = (await c.post("/api/workflows", json={"name": "Invoices in", "mode": "single", "steps": [{"instruction": "file it"}],
                                                   "trigger": {"type": "mail", "sender": "@supplier.test"}})).json()
        assert wf["trigger_label"] == "When mail arrives from @supplier.test" and "automation_id" not in wf["options"]
        async with factory() as db:
            linked = (await db.execute(Automation.__table__.select().where(Automation.user_id == user.id))).all()
            assert len(linked) == 1 and linked[0].trigger_type == "mail" and linked[0].trigger == "@supplier.test"
            assert await automations.list_automations(db, user) == []  # managed on the workflow, not in Routines
            row = await db.get(Automation, linked[0].id)
            first = await automations.queue_event(db, row, "msg-1", "mail from @supplier.test", "<mail_event>invoice 77</mail_event>")
        async with factory() as db:
            row = await db.get(Automation, linked[0].id)
            again = await automations.queue_event(db, row, "msg-1", "mail from @supplier.test", "x")
        assert first["accepted"] and not first["duplicate"] and again["duplicate"] and again["run_id"] == first["run_id"]
        done = await _wait(c, first["run_id"])
        assert done["trigger"] == "mail" and done["status"] == "succeeded" and calls[-1]["untrusted"] is True
        assert "invoice 77" in calls[-1]["prompt"]
        # Back to manual removes the automation; deleting the workflow would too.
        manual = (await c.patch(f"/api/workflows/{wf['id']}", json={"trigger": {"type": "manual"}})).json()
        assert manual["trigger"] == {"type": "manual"}
        async with factory() as db:
            assert (await db.execute(Automation.__table__.select().where(Automation.user_id == user.id))).all() == []


async def test_runs_can_wait_for_approval_before_they_start_and_deliver_results(wired, monkeypatch):
    from app.workflows import deliver, runner

    factory, calls = wired
    posted = []

    async def fake_post(url, body, headers, transport=None):
        posted.append((url, body, headers))
        return True, "HTTP 200"

    async def ok(url):
        return url

    monkeypatch.setattr(deliver, "_post", fake_post)
    monkeypatch.setattr("app.connectors.urlsafety.validate_public_url", ok)
    user, _ = await _user_with_agents(factory)
    async with _client(factory, user) as c:
        wf = (await c.post("/api/workflows/from-template", json={"template": "ticket_triage"})).json()
        secret = wf["webhook_secret"]
        patched = (await c.patch(f"/api/workflows/{wf['id']}", json={"options": {"approve_before_run": True, "deliver": {"webhook_url": "https://example.com/hook"}}})).json()
        assert patched["options"]["approve_before_run"] and patched["options"]["deliver"]["webhook_url"] == "https://example.com/hook"
        hit = (await c.post(f"/api/workflow-hooks/{wf['id']}", json={"subject": "x"}, headers={"X-Lumio-Secret": secret})).json()
        waiting = (await c.get(f"/api/workflows/runs/{hit['run_id']}")).json()
        assert waiting["status"] == "awaiting_approval" and calls == []
        approved = (await c.post(f"/api/workflows/runs/{hit['run_id']}/decision", json={"approve": True})).json()
        assert approved["status"] == "queued"
        done = await _wait(c, hit["run_id"])
        assert done["status"] == "succeeded" and calls
        for _ in range(50):
            done = (await c.get(f"/api/workflows/runs/{hit['run_id']}")).json()
            if done["deliveries"]:
                break
            await asyncio.sleep(0.02)
        assert done["deliveries"][0]["to"] == "webhook" and done["deliveries"][0]["ok"] and posted[0][0] == "https://example.com/hook"
        assert (await c.post(f"/api/workflows/runs/{hit['run_id']}/decision", json={"approve": True})).status_code == 409
        # A declined run never starts. A manual run doesn't wait.
        hit2 = (await c.post(f"/api/workflow-hooks/{wf['id']}", json={"subject": "y"}, headers={"X-Lumio-Secret": secret, "X-Event-Id": "e2"})).json()
        declined = (await c.post(f"/api/workflows/runs/{hit2['run_id']}/decision", json={"approve": False})).json()
        assert declined["status"] == "declined"
        manual = (await c.post(f"/api/workflows/{wf['id']}/run", json={"input": "z"})).json()
        assert manual["status"] == "queued"
        await _wait(c, manual["id"])
    async with factory() as db:
        assert await runner.fail_interrupted() >= 0


async def test_export_import_stats_and_daily_run_budget(wired):
    factory, calls = wired
    user, (chief, writer) = await _user_with_agents(factory, "Writer")
    async with _client(factory, user) as c:
        wf = (await c.post("/api/workflows/from-template", json={"template": "vendor_followups"})).json()
        exported = (await c.get(f"/api/workflows/{wf['id']}/export")).json()
        assert exported["format"] == "lumio.workflow" and exported["steps"][1]["for_each"]["path"] == "overdue"
        copy = (await c.post("/api/workflows/import", json={"workflow": exported})).json()
        assert copy["name"] == wf["name"] and copy["id"] != wf["id"] and copy["steps"][0]["output_schema"]
        assert (await c.post("/api/workflows/import", json={"workflow": {"format": "x"}})).status_code == 400
        capped = (await c.patch(f"/api/workflows/{copy['id']}", json={"options": {"budget": {"runs_per_day": 1}}})).json()
        assert capped["options"]["budget"] == {"runs_per_day": 1}
        first = (await c.post(f"/api/workflows/{copy['id']}/run", json={"input": "x"})).json()
        await _wait(c, first["id"])
        second = await c.post(f"/api/workflows/{copy['id']}/run", json={"input": "x"})
        assert second.status_code in (400, 429) and "runs for today" in second.json()["detail"]
        stats = (await c.get("/api/workflows/stats")).json()
        assert stats["counts"][copy["id"]] == {"succeeded": 1} and stats["counts"]["_total"]["succeeded"] >= 1


async def test_a_workflow_shared_with_a_team_becomes_a_teammates_own_copy(env):  # noqa: F811
    from app.models import Workflow
    from app.workflows import service as workflows

    ana, ben = env["c"]["ana"], env["c"]["ben"]
    people = env["people"]
    async with env["factory"]() as db:
        user = await db.get(type(people["ana"]), people["ana"].id)
        row, secret = await workflows.create(db, user, {
            "name": "Ticket triage", "mode": "sequential", "trigger": {"type": "webhook"},
            "steps": [{"name": "Classify", "instruction": "Use token ghp_abcdefghijklmnop1234 to read tickets"}],
        })  # fmt: skip
    team = (await ana.post("/api/teams", json={"name": "Support"})).json()["id"]
    await ana.post(f"/api/teams/{team}/invites", json={"email": people["ben"].email, "role": "member"})
    import re as _re

    token = _re.search(r"/teams/join\?token=(\S+)", env["sent"][-1]["text"]).group(1)
    await ben.post("/api/teams/join", json={"token": token})
    assert (await ben.post(f"/api/teams/{team}/workflows", json={"workflow_id": str(row.id)})).status_code == 404  # not his
    assert (await ana.post(f"/api/teams/{team}/workflows", json={"workflow_id": str(row.id)})).status_code == 200
    shared = (await ben.get(f"/api/teams/{team}")).json()["workflows"]
    assert shared[0]["name"] == "Ticket triage" and shared[0]["steps"] == ["Classify"] and shared[0]["shared_by"] == "Ana"
    added = (await ben.post(f"/api/teams/{team}/workflows/{shared[0]['id']}/add")).json()
    assert added["ok"] and added["webhook_secret"] and added["webhook_secret"] != secret
    async with env["factory"]() as db:
        mine = await db.get(Workflow, __import__("uuid").UUID(added["workflow_id"]))
        assert mine.user_id == people["ben"].id and "ghp_" not in str(mine.steps) and mine.webhook_secret_hash != row.webhook_secret_hash
    assert (await ben.delete(f"/api/teams/{team}/workflows/{shared[0]['id']}")).status_code == 403  # only Ana or an admin
    assert (await ana.delete(f"/api/teams/{team}/workflows/{shared[0]['id']}")).status_code == 200
    log = [a["action"] for a in (await ana.get(f"/api/teams/{team}/activity")).json()]
    assert {"workflow_shared", "workflow_added", "workflow_unshared"} <= set(log)


async def test_workflows_can_be_built_changed_and_run_from_chat(wired):
    from types import SimpleNamespace

    from app.agent.confirm import read_confirm
    from app.agent.tool_scope import GROUPS
    from app.models import Workflow
    from app.workflows import chat_tools as wf

    factory, calls = wired
    user, (chief, writer) = await _user_with_agents(factory, "Writer")
    async with factory() as db:
        ctx = SimpleNamespace(db=db, user=user, pending=[], confirmations=[], auto_confirm=False, job=None, injections=[])
        tpl = await wf.list_templates(ctx, "Operations")
        assert {t["key"] for t in tpl["templates"]} >= {"vendor_followups", "reorder_stock"}

        # From a template, adapted: a step for a named agent and a weekday schedule. It is saved as a proposal: off,
        # nothing armed, and it can't run until Save & enable on its card.
        card = await wf.request_create(ctx, template="vendor_followups", name="Chase vendors",
                                       trigger={"type": "schedule", "schedule": {"kind": "weekdays", "at": "09:00"}},
                                       steps=[{"name": "Find overdue", "instruction": "List overdue vendor threads as JSON.", "output_schema": {"type": "object"}},
                                              {"name": "Draft", "instruction": "Draft one follow-up", "agent": "writer"}])  # fmt: skip
        assert card["status"] == "proposed" and "Weekdays at 09:00" in card["preview"]["text"]
        assert "2. Draft — Writer" in card["preview"]["text"]
        shown = ctx.pending[0]
        assert shown["title"] == "Save & enable workflow: Chase vendors" and shown["preview"]["kind"] == "workflow_proposal"
        assert shown["preview"]["steps"][1] == {"name": "Draft", "who": "Writer", "does": "Draft one follow-up", "extras": []}
        draft = await db.get(Workflow, __import__("uuid").UUID(card["id"]))
        assert draft.enabled is False and draft.next_run_at is None and draft.options["status"] == "proposed"
        from app.workflows import runner

        with pytest.raises(runner.NotSaved):
            await runner.create_run(db, user, draft, trigger="manual", run_input="")
        with pytest.raises(service.WorkflowError, match="Save & enable"):
            await service.update(db, user, draft, {"enabled": True})
        assert "proposal" in (await wf.start_run(ctx, "Chase vendors"))["error"]
        # Asking for a change before saving updates the draft and shows a fresh card.
        ctx.pending.clear()
        again = await wf.request_update(ctx, "chase", name="Chase vendors", enabled=True)
        assert again["status"] == "proposed" and len(ctx.pending) == 1
        payload = read_confirm(ctx.pending[0]["token"])["payload"]
        assert payload["slug"] == wf.SLUG and payload["tool"] == wf.ENABLE
        made = await wf.run_confirmed(ctx, payload["tool"], payload["args"])
        assert made["ok"] and made["enabled"] and made["trigger"] == "Weekdays at 09:00" and made["link"].endswith(made["id"])
        row = await db.get(Workflow, __import__("uuid").UUID(made["id"]))
        await db.refresh(row)
        assert row.steps[1]["agent_id"] == str(writer.id) and row.template_key == "vendor_followups"
        assert row.enabled and row.next_run_at is not None and "status" not in row.options
        assert "already saved" in (await wf.run_confirmed(ctx, payload["tool"], payload["args"]))["error"]

        # Change it by name: off, and a daily schedule.
        ctx.pending.clear()
        change = await wf.request_update(ctx, "chase", trigger={"type": "schedule", "schedule": {"kind": "daily", "at": "08:00"}}, enabled=False)
        assert "Every day at 08:00" in change["preview"]["text"] or "08:00" in change["preview"]["text"]
        # The change is drawn as a card too, as it will be; asked for again, the new card replaces the first.
        drawn = ctx.pending[0]["preview"]
        assert drawn["kind"] == "workflow_change" and drawn["steps"] and "08:00" in drawn["trigger"] and drawn["enabled"] is False
        await wf.request_update(ctx, "chase", trigger={"type": "schedule", "schedule": {"kind": "daily", "at": "08:00"}}, enabled=False)
        assert len(ctx.pending) == 1
        p2 = read_confirm(ctx.pending[0]["token"])["payload"]
        upd = await wf.run_confirmed(ctx, p2["tool"], p2["args"])
        assert upd["ok"] and upd["enabled"] is False

        listed = await wf.list_workflows(ctx)
        assert listed["workflows"][0]["name"] == "Chase vendors" and listed["workflows"][0]["enabled"] is False

        # Mistakes come back as errors the agent can fix; no card is made.
        ctx.pending.clear()
        assert "no agent called" in (await wf.request_create(ctx, name="X", steps=[{"instruction": "x", "agent": "Nobody"}]))["error"]
        assert "at least two" in (await wf.request_create(ctx, name="X", mode="parallel", steps=[{"instruction": "x"}]))["error"]
        assert "No workflow called" in (await wf.request_update(ctx, "nope", name="Y"))["error"]
        assert ctx.pending == []

        # Not from a scheduled task, nor after injected instructions.
        unattended = SimpleNamespace(**{**ctx.__dict__, "auto_confirm": True})
        assert "error" in await wf.request_create(unattended, template="kpi_digest")
        tainted = SimpleNamespace(**{**ctx.__dict__, "injections": [{"source": "web"}]})
        assert "error" in await wf.request_create(tainted, template="kpi_digest")
        assert "error" in await wf.start_run(tainted, "Chase vendors")

    async with factory() as db:
        ctx = SimpleNamespace(db=db, user=user, pending=[], confirmations=[], auto_confirm=False, job=None, injections=[])
        started = await wf.start_run(ctx, "Chase vendors", "Acme, Globex")
        assert started["ok"] and "&run=" in started["link"]
    async with _client(factory, user) as c:
        await _wait(c, started["run_id"])
    async with factory() as db:
        ctx = SimpleNamespace(db=db, user=user, pending=[], confirmations=[], auto_confirm=False, job=None, injections=[])
        runs = await wf.recent_runs(ctx, "Chase vendors")
        assert runs["runs"][0]["status"] == "succeeded" and runs["runs"][0]["steps"][0].startswith("Find overdue")

    names, _, signal = GROUPS["workflows"]
    assert names.match("workflow_create") and signal.search("set up a workflow that runs every weekday")


async def test_chat_builds_with_the_same_checked_builder_as_the_page(wired, monkeypatch):
    from types import SimpleNamespace

    from app.agent.confirm import read_confirm
    from app.models import Workflow
    from app.workflows import chat_tools as wf
    from app.workflows import drafting

    factory, calls = wired
    user, (chief, writer) = await _user_with_agents(factory, "Writer")
    skills = {"id": "a", "name": "Skills", "instruction": "Find skills", "after": [{"from": "trigger"}]}
    flags = {"id": "b", "name": "Red flags", "instruction": "Find red flags", "after": [{"from": "trigger"}]}
    ask = {"id": "c", "name": "Questions", "instruction": "Write questions", "agent": "Writer", "after": [{"from": "a"}, {"from": "b"}]}
    answers, asked = [], []

    async def model(db, who, msgs):
        if msgs[0]["content"] == drafting.REVIEW:
            return {"problems": []}
        asked.append(msgs[1]["content"])
        return answers.pop(0)

    monkeypatch.setattr(drafting, "_ask", model)
    async with factory() as db:
        ctx = SimpleNamespace(db=db, user=user, pending=[], confirmations=[], auto_confirm=False, job=None, injections=[])
        first = {"name": "Job advert", "mode": "flow", "steps": [skills, flags, ask], "summary": "Reads an advert.", "needs": ["Paste an advert"]}
        answers.append(first)
        card = await wf.request_create(ctx, request="Skills and red flags at the same time, then questions", options={"approve_before_run": True})
        assert card["status"] == "proposed" and card["summary"] == "Reads an advert." and card["needs"] == ["Paste an advert"]
        assert "at the same time" in asked[0]
        row = await db.get(Workflow, __import__("uuid").UUID(card["id"]))
        assert row.mode == "flow" and [len(s["after"]) for s in row.steps] == [1, 1, 2] and row.steps[2]["agent_id"] == str(writer.id)
        assert row.options["approve_before_run"] and row.enabled is False
        made = read_confirm(ctx.pending[0]["token"])["payload"]
        assert (await wf.run_confirmed(ctx, made["tool"], made["args"]))["enabled"]
        await db.refresh(row)

        # A change in words touches only what it says: the card holds that and nothing else.
        ctx.pending.clear()
        answers.append({**first, "steps": [skills, flags, {**ask, "instruction": "Write ten questions"}], "options": {"memory": False}})
        assert "text" in (await wf.request_update(ctx, "job advert", request="Write ten questions"))["preview"]
        change = read_confirm(ctx.pending[0]["token"])["payload"]["args"]["changes"]
        assert set(change) == {"steps"} and change["steps"][2]["instruction"] == "Write ten questions"
        assert "open in the canvas" in asked[-1] and "Red flags" in asked[-1]

        # Another workflow is named, not given by id, and only this user's can be.
        answers.append({"name": "Weekly", "mode": "single", "steps": [{"name": "Adverts", "type": "sub_workflow", "config": {"workflow": "Job advert", "from": "input"}}]})
        weekly = await wf.request_create(ctx, request="Run my job advert workflow")
        sub = await db.get(Workflow, __import__("uuid").UUID(weekly["id"]))
        assert sub.steps[0]["config"]["workflow_id"] == str(row.id) and "Job advert" in asked[-1]

        # The builder reads what the user wrote in the chat, not only the agent's wording of it.
        from app.models import ChatMessage, ChatSession

        chat, elsewhere = ChatSession(user_id=user.id, title="POs", state={}), ChatSession(user_id=user.id, title="Other", state={})
        db.add_all([chat, elsewhere])
        await db.flush()
        db.add_all([ChatMessage(session_id=chat.id, user_id=user.id, role="user", content="POs live in our ERP", request_id="1"),
                    ChatMessage(session_id=chat.id, user_id=user.id, role="assistant", content="Noted by me", request_id="1"),
                    ChatMessage(session_id=elsewhere.id, user_id=user.id, role="user", content="Not this chat", request_id="2")])  # fmt: skip
        await db.commit()
        ctx.session_id, ctx.query = chat.id, "Send them to vendors on WhatsApp"
        answers.append(first)
        await wf.request_create(ctx, request="Write a proposal for PO messaging")
        rest, request = asked[-1].split("The request is the user's latest message:")
        assert "Send them to vendors on WhatsApp" in request and "POs live in our ERP" not in request  # one message is the request
        assert "POs live in our ERP" in rest and "It is not the request either" in rest
        assert "Write a proposal" in rest and "Write a proposal" not in request  # the agent's wording is background
        assert "Noted by me" not in asked[-1] and "Not this chat" not in asked[-1]

        # What can't be built is an error for the agent, with no card.
        ctx.pending.clear()
        answers.extend([{"name": "Bad", "steps": []}] * 3)
        assert "couldn't be turned into" in (await wf.request_create(ctx, request="?"))["error"] and ctx.pending == []


# ---------------------------------------------------------------- resumable runs (OpenHuman parity, group 3 phase 1)

from app.workflows import service  # noqa: E402


async def test_a_run_cut_off_by_a_restart_resumes_from_the_first_step_not_done(wired):
    from sqlalchemy import update

    from app.models import WorkflowRun
    from app.workflows import runner

    factory, calls = wired
    user, _ = await _user_with_agents(factory)
    async with _client(factory, user) as c:
        wf = (await c.post("/api/workflows", json={"name": "Three", "mode": "sequential", "steps": [
            {"name": "A", "instruction": "a"}, {"name": "B", "instruction": "b"}, {"name": "C", "instruction": "c"}]})).json()  # fmt: skip
        async with factory() as db:
            row = await service.get_owned(db, user, wf["id"])
            run = await runner.create_run(db, user, row, trigger="manual", run_input="go")
            steps = [dict(s) for s in run.steps]
            steps[0].update(status="succeeded", output="A before the restart")
            steps[1].update(status="running")
            old = datetime.now(timezone.utc) - timedelta(minutes=10)
            await db.execute(update(WorkflowRun).where(WorkflowRun.id == run.id).values(status="running", steps=steps, started_at=old, heartbeat_at=old))
            await db.commit()
        # A run with a fresh heartbeat is left alone.
        async with factory() as db:
            fresh = await runner.create_run(db, user, row, trigger="manual", run_input="busy")
            await db.execute(update(WorkflowRun).where(WorkflowRun.id == fresh.id).values(status="running", heartbeat_at=datetime.now(timezone.utc)))
            await db.commit()
        started = await runner.recover_runs()
        assert run.id in started and fresh.id not in started
        done = await _wait(c, str(run.id))
        assert done["status"] == "succeeded" and done["output"] == "done: C"
        mine = [x["step"] for x in calls if "go" in x["prompt"]]
        assert mine == ["B", "C"] and "A before the restart" in [x for x in calls if x["step"] == "B"][-1]["prompt"]
        async with factory() as db:
            assert (await db.get(WorkflowRun, run.id)).meta["resumes"] == 1
            # Too many restarts: it fails instead of looping.
            await db.execute(update(WorkflowRun).where(WorkflowRun.id == fresh.id).values(
                heartbeat_at=old, meta={**(await db.get(WorkflowRun, fresh.id)).meta, "resumes": runner.MAX_RESUMES}))  # fmt: skip
            await db.commit()
        assert fresh.id not in await runner.recover_runs()
        gone = (await c.get(f"/api/workflows/runs/{fresh.id}")).json()
        assert gone["status"] == "failed" and "interrupted" in gone["error"]


async def test_a_step_approval_parks_the_run_and_finishing_the_job_resumes_it(wired, monkeypatch):
    from app.jobs import service as jobs
    from app.models import AgentJob, WorkflowRun
    from app.workflows import runner

    factory, calls = wired
    user, (chief,) = await _user_with_agents(factory)
    job_ids: list = []

    def pending_runner(user_id, wf_name, run_id=None):
        async def run_step(step, prompt, *, untrusted):
            calls.append({"user": user_id, "step": step.get("name"), "prompt": prompt, "untrusted": untrusted})
            if step.get("name") == "Send":
                async with factory() as db:
                    job = AgentJob(user_id=user_id, agent_id=chief.id, status="waiting_approval", kind="scheduled", role="worker",
                                   title="Send", prompt=prompt, meta={"workflow": True, "workflow_run": str(run_id)})  # fmt: skip
                    db.add(job)
                    await db.commit()
                    job_ids.append(job.id)
                return {"text": "Draft ready, needs OK", "used_tools": [], "pending": True, "job": str(job.id), "session_id": None}
            return {"text": f"done: {step.get('name')}", "used_tools": [], "pending": False, "session_id": None}

        return run_step

    monkeypatch.setattr(runner, "make_step_runner", pending_runner)
    async with _client(factory, user) as c:
        wf = (await c.post("/api/workflows", json={"name": "Mail", "mode": "sequential", "steps": [
            {"name": "Draft", "instruction": "d"}, {"name": "Send", "instruction": "s"}, {"name": "Log", "instruction": "l"}]})).json()  # fmt: skip
        run = (await c.post(f"/api/workflows/{wf['id']}/run", json={"input": "x"})).json()
        parked = await _wait(c, run["id"], until=("waiting_approval", "failed", "succeeded"))
        assert parked["status"] == "waiting_approval" and parked["finished_at"] is None
        assert [s["status"] for s in parked["steps"]] == ["succeeded", "needs_approval", "pending"]
        assert "Log" not in [x["step"] for x in calls]
        # The user approves; the job runs the action and finishes. after_terminal hands the run back.
        async with factory() as db:
            job = await db.get(AgentJob, job_ids[0])
            job.status, job.result = "done", "Sent the mail to Acme."
            await jobs._workflow_step_ended(db, job)
            assert (await db.get(WorkflowRun, uuid.UUID(run["id"]))).status == "queued"
            await db.commit()
        done = await _wait(c, run["id"])
        assert done["status"] == "succeeded" and done["steps"][1]["output"] == "Sent the mail to Acme."
        assert [x["step"] for x in calls].count("Send") == 1 and "Sent the mail to Acme." in calls[-1]["prompt"]


async def test_a_scheduled_run_never_overlaps_one_still_going(wired):
    from sqlalchemy import update

    from app.models import WorkflowRun
    from app.workflows import runner

    factory, _ = wired
    user, _ = await _user_with_agents(factory)
    async with _client(factory, user) as c:
        wf = (await c.post("/api/workflows/from-template", json={"template": "kpi_digest"})).json()
    async with factory() as db:
        row = await service.get_owned(db, user, wf["id"])
        first = await runner.create_run(db, user, row, trigger="schedule", run_input="")
        await db.execute(update(WorkflowRun).where(WorkflowRun.id == first.id).values(status="waiting_approval"))
        await db.commit()
        with pytest.raises(runner.RunLimit, match="still busy"):
            await runner.create_run(db, user, row, trigger="schedule", run_input="")
        # The user can still start one by hand.
        assert (await runner.create_run(db, user, row, trigger="manual", run_input="")).status == "queued"


async def test_a_schedule_keeps_one_request_open_until_it_is_answered(wired):
    from sqlalchemy import select

    from app.models import Workflow, WorkflowRun
    from app.workflows import runner

    factory, _ = wired
    user, _ = await _user_with_agents(factory)
    async with _client(factory, user) as c:
        wf = (await c.post("/api/workflows/from-template", json={"template": "kpi_digest"})).json()
        other = (await c.post("/api/workflows/from-template", json={"template": "kpi_digest"})).json()
        for w in (wf, other):
            await c.patch(f"/api/workflows/{w['id']}", json={"options": {"approve_before_run": True}, "enabled": True})

        async def due() -> list:
            """Both workflows come due and the scheduler looks once; returns wf's runs, oldest first."""
            async with factory() as db:
                for w in (wf, other):
                    (await db.get(Workflow, uuid.UUID(w["id"]))).next_run_at = datetime.now(timezone.utc) - timedelta(minutes=1)
                await db.commit()
            await runner.tick()
            async with factory() as db:
                return list((await db.execute(select(WorkflowRun).where(WorkflowRun.workflow_id == uuid.UUID(wf["id"]))
                                              .order_by(WorkflowRun.created_at))).scalars())  # fmt: skip

        first = await due()
        assert [r.status for r in first] == ["awaiting_approval"]
        # The schedule comes round again, and the workflow was renamed: same request, latest version.
        await c.patch(f"/api/workflows/{wf['id']}", json={"name": "New name"})
        again = await due()
        assert [(r.id, r.status) for r in again] == [(first[0].id, "awaiting_approval")]
        assert again[0].meta["spec"]["name"] == "New name"
        # Another workflow has its own request, and so does each event from elsewhere.
        async with factory() as db:
            row = await service.get_owned(db, user, wf["id"])
            for n in ("a", "b"):
                assert (await runner.create_run(db, user, row, trigger="webhook", run_input=n)).status == "awaiting_approval"
            # Duplicates from before this rule: the newest stays.
            old = WorkflowRun(workflow_id=row.id, user_id=user.id, trigger="schedule", status="awaiting_approval",
                              created_at=datetime.now(timezone.utc) - timedelta(hours=5))  # fmt: skip
            db.add(old)
            await db.commit()
            old_id = old.id
        rows = await due()
        assert [r.id for r in rows if r.trigger == "schedule" and r.status == "awaiting_approval"] == [first[0].id]
        assert next(r for r in rows if r.id == old_id).status == "expired"
        assert sum(r.trigger == "webhook" and r.status == "awaiting_approval" for r in rows) == 2
        assert [r["status"] for r in (await c.get(f"/api/workflows/{other['id']}/runs")).json()["runs"]] == ["awaiting_approval"]
        # Answered: the next scheduled time asks again.
        await c.post(f"/api/workflows/runs/{first[0].id}/decision", json={"approve": False})
        rows = [r for r in await due() if r.trigger == "schedule"]
        assert sorted(r.status for r in rows) == ["awaiting_approval", "declined", "expired"]
        # Asking first is turned off: the open request closes and the schedule just runs.
        await c.patch(f"/api/workflows/{wf['id']}", json={"options": {"approve_before_run": False}})
        rows = [r for r in await due() if r.trigger == "schedule"]
        assert not [r for r in rows if r.status == "awaiting_approval"] and len(rows) == 4
        await _wait(c, str(rows[-1].id))


async def test_dedup_remembers_items_across_runs_and_sub_workflows_run_as_child_runs(wired):
    factory, calls = wired
    user, _ = await _user_with_agents(factory)
    async with _client(factory, user) as c:
        child = (await c.post("/api/workflows", json={"name": "Child", "mode": "sequential", "steps": [
            {"name": "Shout", "type": "code", "config": {"code": "[x.upper() for x in input]"}}]})).json()  # fmt: skip
        parent = (await c.post("/api/workflows", json={"name": "Parent", "mode": "sequential", "steps": [
            {"id": "new", "name": "New", "type": "dedup", "config": {"from": "input"}},
            {"id": "sub", "name": "Sub", "type": "sub_workflow", "config": {"workflow_id": child["id"], "from": "previous"}},
        ]})).json()  # fmt: skip
        assert parent["steps"][1]["type"] == "sub_workflow", parent
        first = await _wait(c, (await c.post(f"/api/workflows/{parent['id']}/run", json={"input": "a\nb"})).json()["id"])
        assert first["status"] == "succeeded", (first["error"], [(s["id"], s["status"], s.get("error")) for s in first["steps"]])
        assert first["steps"][0]["data"] == ["a", "b"] and '"A"' in first["output"] and calls == []
        kids = (await c.get(f"/api/workflows/{child['id']}/runs")).json()["runs"]
        assert len(kids) == 1 and kids[0]["trigger"] == "workflow" and kids[0]["status"] == "succeeded"
        second = await _wait(c, (await c.post(f"/api/workflows/{parent['id']}/run", json={"input": "b\nc"})).json()["id"])
        assert second["steps"][0]["data"] == ["c"], second["steps"][0]
        # A workflow can't run itself, nor another user's workflow.
        bad = await c.patch(f"/api/workflows/{child['id']}", json={"steps": [
            {"name": "Loop", "type": "sub_workflow", "config": {"workflow_id": child["id"]}}]})  # fmt: skip
        assert bad.status_code == 400 and "itself" in bad.json()["detail"]
    other, _ = await _user_with_agents(factory)
    async with _client(factory, other) as c:
        bad = await c.post("/api/workflows", json={"name": "Steal", "mode": "single", "steps": [
            {"name": "S", "type": "sub_workflow", "config": {"workflow_id": child["id"]}}]})  # fmt: skip
        assert bad.status_code == 400 and "you don't have" in bad.json()["detail"]


async def test_a_proposal_arms_nothing_until_save_and_enable_and_stale_ones_are_deleted(wired):
    from sqlalchemy import update

    from app.models import Automation, Workflow

    factory, _ = wired
    user, _ = await _user_with_agents(factory)
    body = {"name": "Mail watch", "mode": "single", "steps": [{"name": "Read", "instruction": "Summarise"}], "trigger": {"type": "mail", "sender": "@acme.com"}}
    async with factory() as db:
        row, secret = await service.create(db, user, body, proposed=True)
        assert secret is None and row.enabled is False and "automation_id" not in (row.options or {})
        hook, hook_secret = await service.create(db, user, {**body, "name": "Hook", "trigger": {"type": "webhook"}}, proposed=True)
        assert hook_secret is None and hook.webhook_secret_hash is None
        assert service.serialize(hook)["proposed"] is True
        row, _ = await service.enable_proposal(db, user, row)
        assert row.enabled and (await db.get(Automation, int(row.options["automation_id"]))).enabled
        hook, hook_secret = await service.enable_proposal(db, user, hook)
        assert hook_secret and service.secret_matches(hook_secret, hook.webhook_secret_hash)
        old, _ = await service.create(db, user, {**body, "name": "Old", "trigger": {"type": "manual"}}, proposed=True)
        await db.execute(update(Workflow).where(Workflow.id == old.id).values(created_at=datetime.now(timezone.utc) - timedelta(days=8)))
        await db.commit()
        assert await service.delete_stale_proposals(db) >= 1
        assert await db.get(Workflow, old.id) is None and await db.get(Workflow, hook.id) is not None


async def test_api_review_only_once(wired, monkeypatch):
    from app.workflows import http_api
    factory, calls = wired
    user, _ = await _user_with_agents(factory, "Writer")

    async def target(url):
        return url, "example.org"

    async def send(client, method, url, log, payload=None, **kw):
        calls.append(method)
        return {"rows": [2, 4]} if method == "GET" else payload

    monkeypatch.setattr(http_api, "public_target", target)
    monkeypatch.setattr(http_api, "send", send)
    async with _client(factory, user) as c:
        spec = {"name": "Daily sum", "mode": "sequential", "steps": [
            {"type": "api", "config": {"url": "https://example.org/data"}},
            {"type": "code", "config": {"code": "dict(total=sum(prev['rows']))"}},
            {"type": "api", "config": {"method": "POST", "url": "https://example.org/results"}},
        ]}
        wf = (await c.post("/api/workflows", json=spec)).json()
        run = (await c.post(f"/api/workflows/{wf['id']}/run", json={})).json()
        paused = await _wait(c, run["id"], ("waiting_approval", "failed"))
        assert paused["status"] == "waiting_approval", paused["error"]
        review = paused["steps"][2]["data"]["review"]
        assert review["body"] == {"total": 6} and calls == ["GET"]
        endpoint = f"/api/workflows/runs/{run['id']}/decision"
        body = {"api_action": "approve", "review_id": review["token"]}
        assert (await c.post(endpoint, json=body)).status_code == 200
        done = await _wait(c, run["id"])
        assert done["status"] == "succeeded", done["error"]
        assert (await c.post(endpoint, json=body)).status_code == 409
        assert calls == ["GET", "POST"]
