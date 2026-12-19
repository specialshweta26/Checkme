"""Workflow steps that aren't agents (OpenHuman parity, group 3 phase 2): code, transform, dedup, sub_workflow, merge.
Engine-level, with fake hooks, so no model or database is needed."""

from __future__ import annotations

import pytest

from app.workflows import blocks, engine, sandbox, service


class Recorder:
    def __init__(self):
        self.calls = []

    async def run_step(self, step, prompt, *, untrusted):
        self.calls.append(step["name"])
        return {"text": '{"rows": [{"id": 1, "name": "Acme", "amount": 5}, {"id": 2, "name": "Globex", "amount": 7}]}',
                "used_tools": [], "pending": False, "session_id": None}  # fmt: skip

    async def on_change(self, steps):
        pass


def wf(*steps, mode="sequential"):
    return service.clean_workflow({"name": "B", "mode": mode, "steps": list(steps)})


AGENT = {"id": "fetch", "name": "Fetch", "instruction": "Get rows"}


async def test_code_transform_merge_run_without_an_agent_and_pass_json_on():
    spec = wf(
        AGENT,
        {"id": "total", "name": "Total", "type": "code", "config": {"code": "sum(r['amount'] for r in prev['rows'])"}},
        {"id": "names", "name": "Names", "type": "transform", "config": {"from": "fetch", "pick": "rows", "rename": {"who": "name", "n": "amount"}}},
        {"id": "lines", "name": "Lines", "type": "transform", "config": {"from": "names", "template": "{{who}} owes {{n}}"}},
        {"id": "all", "name": "All", "type": "merge", "config": {"how": "object", "from": ["total", "lines"]}},
    )
    rec = Recorder()
    res = await engine.execute(spec, "", run_step=rec.run_step, on_change=rec.on_change)
    assert res["status"] == "succeeded" and rec.calls == ["Fetch"]
    by = {s["id"]: s for s in res["steps"]}
    assert by["total"]["data"] == 12 and by["total"]["type"] == "code"
    assert by["names"]["data"] == [{"who": "Acme", "n": 5}, {"who": "Globex", "n": 7}]
    assert by["lines"]["output"] == "Acme owes 5\nGlobex owes 7"
    assert by["all"]["data"] == {"Total": 12, "Lines": "Acme owes 5\nGlobex owes 7"}


async def test_code_sees_input_prev_and_steps_and_a_failure_fails_the_run():
    spec = wf({"id": "c", "name": "C", "type": "code", "config": {"code": "result = {'n': len(input['items']), 'prev': prev}"}})
    res = await engine.execute(spec, '{"items": [1, 2, 3]}', run_step=Recorder().run_step, on_change=Recorder().on_change)
    assert res["steps"][0]["data"] == {"n": 3, "prev": None}
    bad = wf({"id": "c", "name": "C", "type": "code", "config": {"code": "1 / 0"}}, AGENT)
    res = await engine.execute(bad, "", run_step=Recorder().run_step, on_change=Recorder().on_change)
    assert res["status"] == "failed" and "ZeroDivisionError" in res["steps"][0]["error"] and res["steps"][1]["status"] == "skipped"


async def test_the_sandbox_blocks_imports_io_dunders_and_runaway_code():
    for code, why in [
        ("import os", "import"), ("from os import path", "import"), ("().__class__.__bases__", "can't use .__"),
        ("open('/etc/passwd').read()", "open"), ("'{0.__class__}'.format(1)", ".format"), ("eval('1')", "eval"),
        ("__import__('os')", "underscore"), ("def f(_x): return 1", "underscore"), ("class A: pass", "class"),
    ]:  # fmt: skip
        with pytest.raises(sandbox.CodeError, match="|".join([why, "not defined"])):
            await sandbox.run(code, {})
    with pytest.raises(sandbox.CodeError, match="CPU|seconds"):
        await sandbox.run("while True:\n    pass", {})
    assert await sandbox.run("sorted(x, reverse=True)[:2]", {"x": [3, 1, 2]}) == [3, 2]


async def test_dedup_drops_items_seen_before_and_reports_its_keys():
    seen_store: set = set()
    asked = []

    async def seen(step_id, keys):
        asked.append(step_id)
        return seen_store & set(keys)

    spec = wf(AGENT, {"id": "new", "name": "New only", "type": "dedup", "config": {"path": "rows", "key": "id"}})
    res = await engine.execute(spec, "", run_step=Recorder().run_step, on_change=Recorder().on_change, seen=seen)
    first = res["steps"][1]
    assert [r["id"] for r in first["data"]] == [1, 2] and len(first["dedup_keys"]) == 2 and asked == ["new"]
    seen_store.add(first["dedup_keys"][0])  # the runner keeps the keys of a successful run
    res = await engine.execute(spec, "", run_step=Recorder().run_step, on_change=Recorder().on_change, seen=seen)
    assert [r["id"] for r in res["steps"][1]["data"]] == [2] and res["steps"][1]["note"] == "1 new, 1 seen before"


async def test_sub_workflow_runs_through_the_hook_and_parks_when_the_child_waits():
    calls = []

    async def run_sub(workflow_id, text, *, existing=None, rec=None):
        calls.append((workflow_id, text, existing))
        if len(calls) == 1:
            return {"status": "succeeded", "output": '{"ok": true}', "run_id": "r1", "name": "Child"}
        return {"status": "waiting_approval", "run_id": "r2", "name": "Child"}

    child = "11111111-1111-1111-1111-111111111111"
    spec = wf({"id": "sub", "name": "Sub", "type": "sub_workflow", "config": {"workflow_id": child, "from": "input"}})
    res = await engine.execute(spec, "hello", run_step=Recorder().run_step, on_change=Recorder().on_change, run_sub=run_sub)
    assert res["status"] == "succeeded" and res["steps"][0]["data"] == {"ok": True} and calls[0] == (child, "hello", None)
    res = await engine.execute(spec, "again", run_step=Recorder().run_step, on_change=Recorder().on_change, run_sub=run_sub)
    assert res["status"] == "waiting_approval" and res["steps"][0]["child_run"] == "r2"


def test_validation_of_block_steps():
    ok = wf(AGENT, {"name": "T", "type": "transform", "config": {"pick": "rows"}})
    assert ok["steps"][1]["type"] == "transform" and ok["steps"][1]["agent_id"] is None
    bad = [
        ({"type": "code", "config": {"code": "import os"}}, "import"),
        ({"type": "code", "config": {"code": ""}}, "empty"),
        ({"type": "transform", "config": {}}, "pick, a rename or a template"),
        ({"type": "merge", "config": {"how": "smash"}}, "merge must be one of"),
        ({"type": "sub_workflow", "config": {}}, "pick the workflow"),
        ({"type": "teleport"}, "type must be one of"),
        ({"type": "transform", "config": {"from": "later", "pick": "x"}}, "earlier step"),
    ]
    for step, msg in bad:
        with pytest.raises(service.WorkflowError, match=msg):
            wf(AGENT, {"name": "X", **step})
    with pytest.raises(service.WorkflowError, match="sequential workflow and a step before it"):
        wf({"name": "M", "type": "merge", "config": {}})
    with pytest.raises(service.WorkflowError, match="single, sequential and parallel"):
        service.clean_workflow({"name": "R", "mode": "router", "steps": [AGENT, {"name": "C", "type": "code", "config": {"code": "1"}}]})


def test_transform_and_merge_helpers():
    assert blocks.transform({"template": "{{.}}!"}, ["a", "b"]) == "a!\nb!"
    assert blocks.merge({"how": "zip", "from": ["a", "b"]}, {"a": {"name": "A", "data": [1, 2]}, "b": {"name": "B", "data": ["x", "y"]}}, []) == [
        {"A": 1, "B": "x"}, {"A": 2, "B": "y"}]  # fmt: skip
    assert blocks.merge({"how": "concat"}, {"a": {"data": [1]}, "b": {"data": [2, 3]}}, ["a", "b"]) == [1, 2, 3]


def test_canvas_layout_is_kept_clamped_and_optional():
    out = service.clean_options({"layout": {"trigger": {"x": 10, "y": 20.6}, "s1": {"x": -5, "y": 99999}, "bad": "x", "": {"x": 1, "y": 1}}})
    assert out["layout"] == {"trigger": {"x": 10, "y": 21}, "s1": {"x": 0, "y": service.CANVAS_MAX}}
    assert "layout" not in service.clean_options({"layout": {}}, {"layout": {"a": {"x": 1, "y": 1}}})
    with pytest.raises(service.WorkflowError):
        service.clean_options({"layout": [1, 2]})
    # Other options keep the saved layout.
    assert service.clean_options({"memory": True}, {"layout": {"a": {"x": 1, "y": 1}}})["layout"] == {"a": {"x": 1, "y": 1}}
