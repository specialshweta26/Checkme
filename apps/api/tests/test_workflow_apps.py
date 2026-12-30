"""App, prompt, filter and per-row If steps, and the templates built from them (docs/AGENT_BUILDER.md)."""

from __future__ import annotations

import json

import pytest

from app.workflows import blocks, drafting, engine, plugins, sandbox, service, templates
from app.workflows.template_library import LIBRARY

LEADS = [
    {"row": 2, "name": "Asha", "phone": "+91 98765 43210", "interest": "uniforms", "status": None},
    {"row": 3, "name": "Ravi", "phone": "98765", "interest": "bags", "status": "Pending"},
    {"row": 4, "name": "No phone", "phone": "", "interest": "", "status": None},
]


async def _run(workflow, *, given=None, said=None, text=""):
    """Run a workflow with stand-ins: ``given`` {step name: what it hands on}, ``said`` {word in the prompt: answer}."""
    prompts, asked = {}, []

    def fake(schema):
        kinds = schema.get("type")
        kind = next((k for k in kinds if k != "null"), "string") if isinstance(kinds, list) else kinds
        if schema.get("enum"):
            return schema["enum"][0]
        if kind == "object":
            return {k: ("2026-01-10" if "date" in k or k == "last_activity" else fake(v)) for k, v in (schema.get("properties") or {}).items()}
        if kind == "array":
            return [fake(schema.get("items") or {})]
        return {"number": 1, "integer": 1, "boolean": True}.get(kind, "x")

    async def run_step(step, prompt, *, untrusted):
        prompts.setdefault(step["name"], []).append(prompt)
        out = (given or {}).get(step["name"])
        if out is None:
            out = fake(step["output_schema"]) if step.get("output_schema") else f"{step['name']} done"
        return {"text": out if isinstance(out, str) else json.dumps(out)}

    async def ask(messages, wants_json):
        asked.append(messages[-1]["content"])
        hit = next((v for k, v in (said or {}).items() if k in messages[-1]["content"]), None)
        if hit is not None:
            return hit
        return fake(json.loads(messages[-1]["content"].rsplit("JSON Schema:\n", 1)[1])) if wants_json else "written"

    async def seen(step_id, keys):
        return set()

    async def nothing(_):
        return None

    res = await engine.execute(workflow, text, run_step=run_step, on_change=nothing, ask=ask, seen=seen)
    return res, {r["name"]: r for r in res["steps"]}, prompts, asked


@pytest.mark.parametrize("key", [t["key"] for t in LIBRARY])
async def test_every_library_template_runs_to_the_end(key):
    body = service.clean_workflow(service.template_body(key))
    sample = templates.get_template(key).get("sample_input") or ""
    res, recs, *_ = await _run(body, text=sample)
    assert res["status"] == "succeeded", res["error"]
    assert res["output"].strip()
    assert not any(r["status"] == "failed" for r in recs.values())


async def test_leads_go_two_ways_and_each_row_is_marked():
    body = service.clean_workflow(service.template_body("lead_whatsapp_welcome"))
    res, recs, prompts, asked = await _run(body, given={"Read new leads": {"rows": LEADS}})
    assert res["status"] == "succeeded"
    assert [r["row"] for r in recs["Number usable?"]["split"]["yes"]] == [2]
    assert [r["row"] for r in recs["Number usable?"]["split"]["no"]] == [3]  # the one without a phone never got past the filter
    assert len(asked) == 1 and "Asha" in asked[0]
    written = recs["Write each message"]["data"]
    assert written[0]["row"] == 2 and written[0]["phone"] == "+919876543210" and written[0]["message"]  # the row is kept
    assert "Asha" in prompts["Send on WhatsApp"][0] and "Ravi" not in prompts["Send on WhatsApp"][0]
    assert "Ravi" in prompts["Mark as not sent"][0] and "Asha" not in prompts["Mark as not sent"][0]
    assert "This step works in one app only: Google Sheets" in prompts["Mark as not sent"][0]


async def test_a_path_without_rows_does_not_run():
    body = service.clean_workflow(service.template_body("lead_whatsapp_welcome"))
    _, recs, prompts, _ = await _run(body, given={"Read new leads": {"rows": LEADS[:1]}})
    assert recs["Mark as not sent"]["status"] == "skipped" and "Mark as not sent" not in prompts
    res, recs, prompts, _ = await _run(body, given={"Read new leads": {"rows": []}})
    assert res["status"] == "succeeded" and "nothing to handle" in res["output"]
    assert list(prompts) == ["Read new leads"]


async def test_an_invoice_is_booked_only_when_it_matches():
    body = service.clean_workflow(service.template_body("invoice_inbox"))
    inv = {"supplier": "Acme", "invoice_number": "A1", "po_number": "PO-7", "invoice_date": "2026-01-02", "due_date": None, "currency": "INR", "tax": 18, "total": 118}
    for order, booked in (({"po_number": "po-7", "total": 118, "invoiced": False}, True), ({"po_number": "PO-7", "total": 100, "invoiced": False}, False),
                          ({"po_number": "PO-7", "total": 118, "invoiced": True}, False), ({"po_number": "PO-9", "total": 118, "invoiced": False}, False)):  # fmt: skip
        _, recs, prompts, _ = await _run(body, given={"Find the order": {"rows": [order]}}, said={"Take the invoice's details": inv}, text="mail")
        assert ("Record the bill" in prompts) is booked, order
        assert (recs["Explain the problem"]["status"] == "succeeded") is not booked


async def test_access_review_names_only_people_who_left():
    body = service.clean_workflow(service.template_body("access_review"))
    given = {"Staff list": {"rows": [{"email": "A@x.test"}]}, "Accounts with access": {"rows": [{"email": "a@x.test", "role": "admin"}, {"email": "gone@x.test", "role": "user"}]}}
    _, recs, *_ = await _run(body, given=given)
    assert [r["email"] for r in recs["Compare the lists"]["data"]] == ["gone@x.test"]
    res, *_ = await _run(body, given={**given, "Staff list": {"rows": []}})
    assert res["status"] == "failed" and "staff list came back empty" in res["error"]  # never "everyone left"


async def test_filter_sorts_limits_and_puts_rows_without_a_value_last():
    data = [{"n": 3}, {"n": None}, {"n": 10}, {"n": 1}]
    rows, total = await blocks.filter_rows({"sort": "n", "order": "desc", "limit": 3}, data)
    assert [r["n"] for r in rows] == [10, 3, 1] and total == 4
    rows, _ = await blocks.filter_rows({"sort": "n"}, {"rows": data})
    assert [r["n"] for r in rows] == [1, 3, 10, None]
    rows, _ = await blocks.filter_rows({"where": [{"type": "field", "path": "n", "op": ">", "value": "2"}]}, data)
    assert [r["n"] for r in rows] == [3, 10]


async def test_a_prompt_asks_again_once_when_a_field_is_wrong_then_fails():
    answers = [{"mood": "angry"}, {"mood": "bad"}]

    async def ask(messages, wants_json):
        return answers.pop(0)

    cfg = {"prompt": "How do they feel?", "fields": {"mood": {"type": "string", "enum": ["good", "bad"]}}}
    assert await blocks.ask_prompt(cfg, "text", ask) == {"mood": "bad"}
    answers[:] = [{"mood": "x"}, {"mood": "y"}]
    with pytest.raises(blocks.BlockError):
        await blocks.ask_prompt(cfg, "text", ask)
    with pytest.raises(blocks.BlockError, match="at most 50"):
        await blocks.ask_prompt({"prompt": "x", "each": True}, [{"a": 1}] * 51, ask)


async def test_code_can_count_days():
    today = {"today": "2026-03-01"}
    assert await sandbox.run('days_between("2026-02-27", today)', today) == 2
    assert await sandbox.run('days_between("2024-02-28T10:00:00Z", "2024-03-01")', today) == 2  # a leap year
    assert await sandbox.run('days_between("2027-01-01", "2026-01-01")', today) == -365
    with pytest.raises(sandbox.CodeError):
        await sandbox.run('days_between("soon", today)', today)


@pytest.mark.parametrize("step, says", [
    ({"type": "if", "config": {"each": True, "condition": {"type": "judge", "value": "ok?"}}}, "field of the row"),
    ({"type": "filter", "config": {}}, "which rows"),
    ({"type": "prompt", "config": {}}, "what to ask"),
    ({"type": "prompt", "config": {"prompt": "x", "fields": {"a b": "string"}}}, "simple name"),
])  # fmt: skip
def test_unfinished_steps_are_refused_with_a_reason(step, says):
    with pytest.raises(service.WorkflowError, match=says):
        service.clean_workflow({"name": "W", "mode": "flow", "steps": [{"name": "S", **step}]})


async def test_an_app_step_uses_its_own_connection_then_a_marketplace_then_says_so(monkeypatch):
    cat = {"tools": [{"id": "c1", "slug": "slack", "name": "Slack"}], "apis": [{"id": "bank", "name": "Bank API"}]}
    markets = ["m1"]

    async def catalog(db, user):
        return cat

    async def marketplaces(db, user):
        return markets

    monkeypatch.setattr(plugins, "catalog", catalog)
    monkeypatch.setattr(plugins, "_marketplaces", marketplaces)
    assert (await plugins.app_scope(None, None, "Slack"))["connectors"] == ["c1"]
    assert (await plugins.app_scope(None, None, "Bank API"))["apis"] == ["bank"]
    assert (await plugins.app_scope(None, None, "Google Sheets"))["connectors"] == ["m1"]
    assert (await plugins.app_scope(None, None, "Slack", {"connectors": ["mine"]}))["connectors"] == ["mine"]
    markets.clear()
    with pytest.raises(plugins.AppMissing, match="Google Sheets isn't connected"):
        await plugins.app_scope(None, None, "Google Sheets")


async def test_the_builder_accepts_exact_steps_and_tries_them():
    cat = {"agents": [], "tools": [], "apis": [], "knowledge": [], "channels": [], "workflows": []}
    raw = {"name": "W", "mode": "flow", "steps": [
        {"id": "r", "name": "Read", "app": "Google Sheets", "instruction": "Read rows", "after": ["trigger"], "example": {"rows": [{"row": 2, "ok": True}]},
         "output_schema": {"type": "object"}},
        {"id": "i", "name": "Ok?", "type": "if", "config": {"each": True, "condition": {"type": "field", "path": "ok", "op": "==", "value": True}}, "after": ["r"]},
        {"id": "c", "name": "Code", "type": "code", "config": {"code": 'prev[0]["row"]'}, "after": [{"from": "i", "port": "yes"}]},
        {"id": "m", "name": "Mark", "app": "Google Sheets", "instruction": "Mark rows", "after": [{"from": "i", "port": "no"}]},
    ]}  # fmt: skip
    body, _ = drafting.to_body(raw, cat)
    assert body.pop("_apps") == ["Google Sheets"]
    cleaned = service.clean_workflow(body)
    assert cleaned["steps"][0]["app"] == "Google Sheets" and cleaned["steps"][1]["config"]["each"]
    assert await drafting._weak(cleaned, raw, None) == ""
    raw["steps"][2]["config"]["code"] = 'prev["rows"]'
    body, _ = drafting.to_body(raw, cat)
    body.pop("_apps")
    assert '"Code" failed' in await drafting._weak(service.clean_workflow(body), raw, None)


def test_a_template_that_starts_by_itself_waits_until_its_apps_are_connected():
    assert service.template_body("lead_whatsapp_welcome")["enabled"] is False
    assert service.template_body("expense_receipts")["enabled"] is True  # only runs when asked
    assert service.template_body("kpi_digest")["enabled"] is True  # needs no app of its own


async def test_a_value_typed_in_the_editor_matches_a_yes_or_no():
    kept, _ = await blocks.filter_rows({"where": [{"type": "field", "path": "ok", "op": "==", "value": "true"}]}, [{"ok": True}, {"ok": False}])
    assert kept == [{"ok": True}]


async def test_an_app_that_could_not_be_reached_fails_the_run_instead_of_looking_done():
    body = service.clean_workflow(service.template_body("lead_whatsapp_welcome"))
    res, recs, prompts, _ = await _run(body, given={"Read new leads": {"app_error": "Google Sheets isn't connected"}})
    assert res["status"] == "failed" and "Google Sheets isn't connected" in res["error"]
    assert "Send on WhatsApp" not in prompts
