"""Free-form workflows: connections decide what runs, when, and with what (app/workflows/flow.py)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.workflows import chat_tools, drafting, engine, flow, portable, service


def agent(sid, *after, **more):
    return {"id": sid, "name": more.pop("name", sid.upper()), "instruction": f"do {sid}", "after": [flow_edge(a) for a in after], **more}


def flow_edge(a):
    src, _, port = a.partition(":")
    return {"from": src, **({"port": port} if port else {})}


def check(sid, *after, value="yes please"):
    return {"id": sid, "name": sid.upper(), "type": "if", "config": {"condition": {"type": "contains", "value": value}}, "after": [flow_edge(a) for a in after]}


def switch(sid, *after):
    return {"id": sid, "name": sid.upper(), "type": "switch", "after": [flow_edge(a) for a in after],
            "config": {"instruction": "by topic", "cases": [{"id": "bill", "name": "Billing"}, {"id": "tech", "name": "Technical"}]}}  # fmt: skip


def clean(*steps):
    return service.clean_workflow({"name": "W", "mode": "flow", "steps": list(steps)})


async def go(*steps, text="hello", reply=None, decide=None, records=None):
    wf = clean(*steps)
    prompts, order, running, most = {}, [], 0, 0

    async def run_step(spec, prompt, *, untrusted):
        nonlocal running, most
        prompts[spec["id"]] = prompt
        order.append(spec["id"])
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.01)
        running -= 1
        out = (reply or {}).get(spec["id"], f"out-{spec['id']}")
        if isinstance(out, Exception):
            raise out
        return out if isinstance(out, dict) else {"text": out}

    async def on_change(recs):
        json.dumps(recs)

    recs = records or engine.new_records(wf)
    res = await engine.execute(wf, text, run_step=run_step, on_change=on_change, records=recs, decide=decide)
    return SimpleNamespace(**res, prompts=prompts, order=order, most=most, st={r["id"]: r["status"] for r in res["steps"]}, rec={r["id"]: r for r in res["steps"]})


async def test_fan_out_runs_together_and_a_join_gets_every_output():
    r = await go(agent("a", "trigger"), agent("b", "a"), agent("c", "a"), agent("d", "b", "c"))
    assert r.status == "succeeded" and r.output == "out-d" and r.most == 2
    assert r.order[0] == "a" and set(r.order[1:3]) == {"b", "c"} and r.order[3] == "d"
    assert "out-b" in r.prompts["d"] and "out-c" in r.prompts["d"] and "out-a" not in r.prompts["d"]


async def test_order_comes_from_connections_not_from_the_list():
    r = await go(agent("last", "first"), agent("first", "trigger"))
    assert r.order == ["first", "last"] and r.output == "out-last"


async def test_if_takes_one_way_and_a_later_join_still_runs():
    steps = [agent("a", "trigger"), check("q", "a"), agent("y", "q:yes"), agent("n", "q:no"), agent("n2", "n"), agent("end", "y", "n2")]
    r = await go(*steps, reply={"a": "yes please do"})
    assert r.st == {"a": "succeeded", "q": "succeeded", "y": "succeeded", "n": "skipped", "n2": "skipped", "end": "succeeded"}
    assert "yes please do" in r.prompts["y"] and "out-y" in r.prompts["end"] and r.rec["n2"]["skip_reason"] == "The run took another path."
    r = await go(*steps, reply={"a": "nope"})
    assert r.st["y"] == "skipped" and r.order == ["a", "n", "n2", "end"]


async def test_a_way_that_leads_nowhere_ends_with_what_came_before():
    r = await go(agent("a", "trigger"), check("q", "a"), agent("y", "q:yes"))
    assert r.status == "succeeded" and r.output == "out-a"


async def test_switch_picks_a_path_by_meaning_and_falls_back_with_a_reason():
    async def decide(messages):
        assert "Billing" in messages[1]["content"]
        return {"step": "technical", "reason": "It's about an error."}

    steps = [switch("s", "trigger"), agent("b", "s:bill"), agent("t", "s:Technical")]
    r = await go(*steps, decide=decide, text="error 500")
    assert r.order == ["t"] and r.rec["s"]["port"] == "tech" and "about an error" in r.rec["s"]["output"] and "error 500" in r.prompts["t"]
    r = await go(*steps)  # no model
    assert r.order == ["b"] and "couldn't be made" in r.rec["s"]["output"]


async def test_two_ends_make_one_result():
    r = await go(agent("a", "trigger"), agent("b", "trigger"))
    assert r.output == "## A\n\nout-a\n\n## B\n\nout-b"


async def test_a_failure_stops_the_run_unless_the_step_says_continue():
    boom = {"b": RuntimeError("no access")}
    r = await go(agent("a", "trigger"), agent("b", "a"), agent("c", "b"), reply=boom)
    assert r.status == "failed" and '"B" failed: no access' in r.error and r.st["c"] == "skipped"
    r = await go(agent("a", "trigger"), agent("b", "a", on_error="continue"), agent("c", "b"), reply=boom)
    assert r.status == "succeeded" and "this step failed: no access" in r.prompts["c"]
    both = {"a": RuntimeError("x"), "b": RuntimeError("y")}
    r = await go(agent("a", "trigger", on_error="continue"), agent("b", "trigger", on_error="continue"), agent("m", "a", "b"), reply=both)
    assert r.status == "failed" and "Every step connected to it failed" in r.error


async def test_unconnected_steps_dont_run_and_are_named():
    r = await go(agent("a", "trigger"), agent("x"))
    assert r.status == "succeeded" and r.order == ["a"] and r.rec["x"]["skip_reason"] == "Nothing is connected to it." and r.output == "out-a"
    r = await go(agent("x"))
    assert r.status == "failed" and "Connect the first step" in r.error


async def test_a_step_its_own_condition_skips_passes_its_input_on():
    r = await go(agent("a", "trigger"), agent("b", "a", condition={"type": "contains", "value": "zzz"}), agent("c", "b"))
    assert r.st["b"] == "skipped" and r.order == ["a", "c"] and "out-a" in r.prompts["c"]


async def test_blocks_read_and_merge_what_is_connected():
    r = await go(
        agent("a", "trigger"), agent("b", "trigger"), agent("other", "trigger"),
        {"id": "m", "name": "Join", "type": "merge", "config": {"how": "object"}, "after": ["a", "b"]},
        {"id": "p", "name": "Pick", "type": "transform", "config": {"from": "previous", "pick": "A.n"}, "after": ["m"]},
        {"id": "old", "name": "Reads a", "type": "transform", "config": {"from": "a", "pick": "n"}, "after": ["p"]},
        reply={"a": '{"n": 1}', "b": '{"n": 2}'},
    )  # fmt: skip
    assert r.rec["m"]["data"] == {"A": {"n": 1}, "B": {"n": 2}} and r.rec["p"]["data"] == 1 and r.rec["old"]["data"] == 1


async def test_an_approval_holds_its_path_and_the_run_resumes_there():
    steps = [agent("a", "trigger"), agent("b", "a"), agent("free", "trigger")]
    r = await go(*steps, reply={"a": {"text": "ask", "pending": True}})
    assert r.status == "waiting_approval" and r.st == {"a": "needs_approval", "b": "pending", "free": "succeeded"}
    r.rec["a"].update(status="succeeded", output="approved")
    again = await go(*steps, records=r.steps)
    assert again.status == "succeeded" and again.order == ["b"] and "approved" in again.prompts["b"]


async def test_a_restart_keeps_finished_steps_and_the_way_taken():
    steps = [agent("a", "trigger"), check("q", "a"), agent("y", "q:yes"), agent("n", "q:no")]
    first = await go(*steps, reply={"a": "yes please", "y": "partial"})
    first.rec["y"].update(status="running")
    again = await go(*steps, records=first.steps)
    assert again.order == ["y"] and again.st["n"] == "skipped" and again.status == "succeeded"


@pytest.mark.parametrize("steps, said", [
    ([agent("a", "b"), agent("b", "a")], "round in a loop"),
    ([agent("a", "a")], "round in a loop"),
    ([agent("a", "ghost")], "isn't there"),
    ([check("q", "trigger"), agent("a", "q")], "Choose which path"),
    ([check("q", "trigger"), agent("a", "q:maybe")], "Choose which path"),
    ([{"id": "q", "name": "Q", "type": "if", "config": {}, "after": ["trigger"]}], "say what the If checks"),
    ([{"id": "q", "name": "Q", "type": "switch", "config": {"cases": ["one"]}, "after": ["trigger"]}], "two paths"),
    ([agent("a", "trigger"), {"id": "t", "name": "T", "type": "transform", "config": {"from": "a", "pick": "x"}, "after": ["trigger"]}], "doesn't run before it"),
])  # fmt: skip
def test_connections_that_cant_work_are_refused(steps, said):
    with pytest.raises(service.WorkflowError, match=said):
        clean(*steps)


def test_a_plain_list_is_a_chain_names_work_and_ids_stay():
    got = clean({"name": "Find", "instruction": "x"}, {"name": "Write", "instruction": "y"}, {"id": "merge", "name": "Sum", "instruction": "z", "after": ["find", "Write"]})["steps"]
    assert [s["after"] for s in got] == [[{"from": "trigger"}], [{"from": "s1"}], [{"from": "s1"}, {"from": "s2"}]] and got[2]["id"] == "merge"
    with pytest.raises(service.WorkflowError, match="flow"):
        service.clean_workflow({"name": "W", "mode": "sequential", "steps": [check("q")]})


def test_export_drafts_and_chat_keep_connections():
    wf = clean(agent("a", "trigger"), check("q", "a"), agent("y", "q:yes"), agent("x"))
    row = SimpleNamespace(name="W", description="", mode="flow", trigger={"type": "manual"}, options={}, merge={}, steps=wf["steps"])
    back = service.clean_workflow(portable.import_body(portable.export_spec(row, []), []))
    assert [s["after"] for s in back["steps"]] == [s["after"] for s in wf["steps"]]
    cat = {k: [] for k in ("agents", "tools", "apis", "knowledge", "channels")}
    shown = drafting._named({"mode": "flow", "steps": wf["steps"]}, cat)
    body, _ = drafting.to_body({"name": "W", **shown}, cat, {"steps": wf["steps"]})
    assert [s["after"] for s in service.clean_workflow(body)["steps"]] == [s["after"] for s in wf["steps"]]
    assert "after Q (Yes)" in chat_tools._summary({"name": "W", **wf}, [])
    assert chat_tools.plain_steps({"mode": "flow", **wf}, [])[2]["extras"][0] == "after Q (Yes)"


# ---------------------------------------------------------------- drafts are tried before they are shown


async def _draft(monkeypatch, answers, current=None, reviews=()):
    async def catalog(db, user):
        return {k: [] for k in ("agents", "tools", "apis", "knowledge", "channels")}

    async def fine(*a):
        return None

    asked = []

    reviews = list(reviews)

    async def ask(msgs):
        if msgs[0]["content"] == drafting.REVIEW:
            assert "build it" in msgs[1]["content"]
            found = reviews.pop(0) if reviews else {"problems": []}
            if isinstance(found, Exception):
                raise found
            return found
        asked.append(msgs[-1]["content"])
        return answers[min(len(asked), len(answers)) - 1]

    monkeypatch.setattr(drafting.plugins, "catalog", catalog)
    monkeypatch.setattr(drafting.service, "check_agents", fine)
    return await drafting.draft(None, None, "build it", current, ask=ask), asked


ADD = "if not isinstance(input, list):\n    raise ValueError('needs a list')\nlen(input)"


async def test_a_draft_whose_code_cant_read_what_people_type_is_sent_back(monkeypatch):
    code = {"id": "c", "name": "Count", "type": "code", "config": {"code": ADD}, "after": ["trigger"]}
    bad = {"name": "W", "mode": "flow", "steps": [code], "sample_input": "Fern 9 days, Ivy 7 days"}
    good = {**bad, "steps": [agent("r", "trigger", output_schema={"type": "array"}, example=["Fern", "Ivy"]), {**code, "config": {"code": "len(prev)"}, "after": ["r"]}]}
    out, asked = await _draft(monkeypatch, [bad, good])
    assert len(asked) == 2 and '"Count" failed' in asked[1] and "needs a list" in asked[1]
    assert [s["id"] for s in out["body"]["steps"]] == ["r", "c"]
    # Input that a program sends as JSON is fine as it is, and so is a draft without a sample.
    for sample in ("[1, 2]", [1, 2], ""):
        _, asked = await _draft(monkeypatch, [{**bad, "sample_input": sample}])
        assert len(asked) == 1


async def test_a_new_draft_says_what_each_step_waits_for(monkeypatch):
    side = {"name": "W", "mode": "parallel", "steps": [{"name": n, "instruction": n} for n in ("Quiz", "Summary", "Review")]}
    joined = {"name": "W", "mode": "flow", "steps": [agent("a", "trigger"), agent("b", "trigger"), agent("c", "a", "b")]}
    out, asked = await _draft(monkeypatch, [side, joined])
    assert len(asked) == 2 and out["body"]["mode"] == "flow"
    # One that keeps coming back is still shown, and an open parallel workflow stays one.
    out, asked = await _draft(monkeypatch, [side])
    assert len(asked) == 3 and out["body"]["mode"] == "parallel"
    out, asked = await _draft(monkeypatch, [side], {"mode": "parallel", "steps": []})
    assert len(asked) == 1


async def test_a_draft_that_misses_part_of_the_request_is_sent_back(monkeypatch):
    first = {"name": "W", "mode": "sequential", "steps": [{"name": "Read", "instruction": "r"}]}
    ask = {**check("q", "trigger"), "config": {"condition": {"type": "judge", "value": "Is it urgent?"}}}
    fixed = {"name": "W", "mode": "flow", "steps": [ask, agent("y", "q:yes"), agent("n", "q:no")]}
    out, asked = await _draft(monkeypatch, [first, fixed], reviews=[{"problems": ["Nothing is written when it isn't urgent."]}])
    assert len(asked) == 2 and "isn't urgent" in asked[1] and len(out["body"]["steps"]) == 3
    # A review that fails or answers something else never costs the person their draft.
    for odd in (RuntimeError("down"), {}, {"problems": "?"}, []):
        out, asked = await _draft(monkeypatch, [first], reviews=[odd])
        assert len(asked) == 1 and out["body"]["name"] == "W"


READ = agent("r", "trigger", name="Read", output_schema={"type": "object"}, example={"plants": [{"name": "Fern", "days": 9}]})


async def test_every_calculation_in_a_draft_is_tried_on_example_results(monkeypatch):
    def wf(code, **more):
        steps = [{**READ, **more}, {"id": "c", "name": "Overdue", "type": "code", "config": {"code": code}, "after": [flow_edge("r")]}, agent("w", "c")]
        return {"name": "W", "mode": "flow", "steps": steps, "sample_input": "Fern 9 days"}

    good = wf("[p['name'] for p in prev['plants'] if p['days'] > 7]")
    for bad, said in ((wf("return prev"), "outside function"), (wf("[p['age'] for p in prev['plants']]"), "KeyError"),
                      (wf("len(prev)", example=None), 'an "example"')):  # fmt: skip
        out, asked = await _draft(monkeypatch, [bad, good])
        assert len(asked) == 2 and said in asked[1], asked
    _, asked = await _draft(monkeypatch, [good])
    assert len(asked) == 1
    # So is one that starts on a schedule, with nothing typed.
    out, asked = await _draft(monkeypatch, [{**wf("prev['nope']"), "sample_input": ""}, good])
    assert len(asked) == 2 and "KeyError" in asked[1]
    # A plain chain is tried too, by step name; the example never reaches the saved step.
    chain = {**good, "mode": "sequential", "steps": [{k: v for k, v in s.items() if k != "after"} for s in good["steps"]]}
    chain["steps"][1]["config"] = {"code": "steps['Read']['plants'][0]['name']"}
    out, asked = await _draft(monkeypatch, [chain])
    assert len(asked) == 1 and "example" not in out["body"]["steps"][0]


async def test_a_trial_doesnt_blame_a_path_it_had_to_guess(monkeypatch):
    path = {"id": "c", "name": "Sum", "type": "code", "config": {"code": "prev['total'] + 1"}, "after": [flow_edge("s:bill")]}
    out, asked = await _draft(monkeypatch, [{"name": "W", "mode": "flow", "steps": [READ, switch("s", "r"), path], "sample_input": "hello"}])
    assert len(asked) == 1
    field = {"id": "q", "name": "Any", "type": "if", "config": {"condition": {"type": "field", "path": "plants", "op": "exists"}}, "after": [flow_edge("r")]}
    ok = {**path, "after": [flow_edge("q:yes")], "config": {"code": "len(prev['plants'])"}}
    other = {**path, "id": "d", "name": "Other", "after": [flow_edge("q:no")]}  # not taken on this sample, so not tried
    out, asked = await _draft(monkeypatch, [{"name": "W", "mode": "flow", "steps": [READ, field, ok, other], "sample_input": "hello"}])
    assert len(asked) == 1, asked


async def test_things_asked_for_at_the_same_time_must_really_run_together(monkeypatch):
    def review(a, b):
        return {"asked": [{"n": 1, "what": "skills", "step": a, "same_time_as": [2]}, {"n": 2, "what": "red flags", "step": b, "same_time_as": [1]}], "problems": []}

    one = {"name": "W", "mode": "flow", "steps": [agent("a", "trigger"), agent("q", "a")]}
    turn = {"name": "W", "mode": "flow", "steps": [agent("a", "trigger"), agent("b", "a"), agent("q", "b")]}
    both = {"name": "W", "mode": "flow", "steps": [agent("a", "trigger"), agent("b", "trigger"), agent("q", "a", "b")]}
    out, asked = await _draft(monkeypatch, [one, turn, both], reviews=[review("a", "a"), review("a", "b")])
    assert len(asked) == 3 and all(x.count("at the same time") == 1 for x in asked[1:]) and len(out["body"]["steps"]) == 3
    _, asked = await _draft(monkeypatch, [both], reviews=[review("a", "b")])
    assert len(asked) == 1
    for odd in ([{"n": 1, "step": "zz", "same_time_as": [9, 1]}, "x"], "x", [{"n": 1, "same_time_as": 5}]):
        _, asked = await _draft(monkeypatch, [both], reviews=[{"asked": odd}])
        assert len(asked) == 1


async def test_a_step_on_a_path_runs_only_when_the_path_is_taken_whatever_else_it_reads():
    steps = [agent("c", "trigger"), check("q", "c", value="overdue"), agent("plan", "q:yes", "c"), agent("fine", "c", "q:no", "trigger")]
    for said, ran, not_run in (("2 overdue", "plan", "fine"), ("none", "fine", "plan")):
        res = await go(*steps, reply={"c": said})
        assert res.st[ran] == "succeeded" and res.st[not_run] == "skipped" and res.output == f"out-{ran}"
        assert said in res.prompts[ran]
    # A join after both paths still runs, and so does one that takes either path.
    res = await go(*steps, agent("log", "plan", "fine", "c"), agent("any", "q:yes", "q:no", "c"), reply={"c": "none"})
    assert res.st["log"] == res.st["any"] == "succeeded"


async def test_a_true_or_false_field_picks_the_path():
    q = {"id": "q", "name": "Q", "type": "if", "after": [flow_edge("a")]}
    for wanted in (True, "true", "True", False, "false"):
        cond = {"condition": {"type": "field", "path": "urgent", "op": "==", "value": wanted}}
        same = str(wanted).lower() == "true"
        for urgent, ran in ((same, "y"), (not same, "n")):
            res = await go(agent("a", "trigger", output_schema={"type": "object"}), {**q, "config": cond}, agent("y", "q:yes"), agent("n", "q:no"),
                           reply={"a": json.dumps({"urgent": urgent, "why": "no urgent symptoms"})})  # fmt: skip
            assert res.st[ran] == "succeeded" and list(res.st.values()).count("skipped") == 1


async def test_a_draft_never_branches_on_a_word_and_ends_in_plain_text(monkeypatch):
    a = agent("a", "trigger", output_schema={"type": "object"}, example={"urgent": False})
    ends = [agent("y", "q:yes", output_schema={"type": "object"}), agent("n", "q:no")]
    word = {"name": "W", "mode": "flow", "steps": [a, check("q", "a", value="urgent"), *ends], "sample_input": "yearly check up"}
    field = {"id": "q", "name": "Q", "type": "if", "config": {"condition": {"type": "field", "path": "urgent", "op": "==", "value": True}}, "after": [flow_edge("a")]}
    out, asked = await _draft(monkeypatch, [word, {**word, "steps": [a, field, *ends]}])
    assert len(asked) == 2 and 'the word "urgent"' in asked[1]
    got = {s["id"]: s for s in out["body"]["steps"]}
    assert "output_schema" in got["a"] and "output_schema" not in got["y"]
    # What the person already has stays: their own word check and their own schema.
    out, asked = await _draft(monkeypatch, [word], {"mode": "flow", "steps": clean(*word["steps"])["steps"]})
    assert len(asked) == 1 and "output_schema" in {s["id"]: s for s in out["body"]["steps"]}["y"]


def test_a_condition_keeps_zero_and_asks_for_a_missing_value():
    assert service.clean_condition({"type": "field", "path": "n", "op": ">", "value": 0})["value"] == "0"
    assert service.clean_condition({"type": "field", "path": "n", "op": "exists"})["value"] == ""
    with pytest.raises(service.WorkflowError, match="needs a value"):
        service.clean_condition({"type": "field", "path": "n", "op": "=="})


async def test_a_step_that_loses_the_database_starts_again_only_if_it_did_nothing(monkeypatch):
    from sqlalchemy.exc import PendingRollbackError

    from app.workflows import runner, scope

    tries = []

    class NoDb:
        async def __aenter__(self):
            tries.append(1)
            if len(tries) == 1:
                scope.STEP_TOOLS.get().extend(used)
                try:
                    raise error
                except Exception as exc:
                    raise RuntimeError("step failed") from exc
            raise LookupError("second try")

        async def __aexit__(self, *a):
            return False

    async def no_wait(_):
        return None

    monkeypatch.setattr(runner, "SessionLocal", NoDb)
    monkeypatch.setattr(runner.asyncio, "sleep", no_wait)
    for error, used, expected in ((PendingRollbackError("gone"), [], 2), (PendingRollbackError("gone"), ["mail_send"], 1), (ValueError("no"), [], 1)):
        tries.clear()
        with pytest.raises((RuntimeError, LookupError)):
            await runner.make_step_runner("u", "W")({"name": "S"}, "p", untrusted=False)
        assert len(tries) == expected
        assert scope.STEP_TOOLS.get() is None


async def test_what_the_person_asked_to_get_must_reach_the_last_step(monkeypatch):
    def review(included, step="note", to_read=True):
        return {"asked": [{"n": 1, "what": "a note for the nurse", "step": step, "same_time_as": [], "to_read": to_read, "included": included}], "problems": []}

    def wf(last):
        return {"name": "W", "mode": "flow", "steps": [agent("note", "trigger"), {**agent("log", "note"), "instruction": last}]}

    lost, kept = wf("Write one line for the log."), wf("Include the full  note, then write one line for the log.")
    # Not included, and words that aren't in the step: both sent back.
    for said in ("", "include the full note"):
        out, asked = await _draft(monkeypatch, [lost, kept], reviews=[review(said), review("include the full note")])
        assert len(asked) == 2 and "never sees" in asked[1] and out["body"]["steps"][1]["instruction"].startswith("Include")
    # Written by the last step itself, or only material for another piece: fine.
    for fine in (review("", step="log"), review("", to_read=False), {"asked": [{"n": 1, "step": "note"}, "x"], "problems": []}):
        _, asked = await _draft(monkeypatch, [lost], reviews=[fine])
        assert len(asked) == 1
    chain = {"name": "W", "mode": "sequential", "steps": [{k: v for k, v in s.items() if k != "after"} for s in lost["steps"]]}
    _, asked = await _draft(monkeypatch, [chain, kept], reviews=[review("")])
    assert len(asked) == 2


async def test_opposite_endings_that_would_both_run_are_sent_back(monkeypatch):
    ask = {"id": "q", "name": "Q", "type": "if", "config": {"condition": {"type": "judge", "value": "Is it urgent?"}}, "after": [flow_edge("a")]}
    start = [agent("a", "trigger"), ask, agent("y", "q:yes"), agent("n", "q:no"), agent("log", "a")]
    clash = {"name": "W", "mode": "flow", "steps": [*start, agent("ye", "y", "log"), agent("ne", "n", "log")]}
    joined = {**clash, "steps": [*start, agent("end", "y", "n", "log")]}
    out, asked = await _draft(monkeypatch, [clash, joined])
    assert len(asked) == 2 and "belong to different paths" in asked[1]
    fine = (joined["steps"], [*start[:4], agent("ye", "y"), agent("ne", "n")],
            [*start, agent("end", "y", "log")],  # one ending with something extra on a path
            [*start[:4], agent("ye", "q:yes", "a"), agent("ne", "q:no", "a")])  # fmt: skip
    for steps in fine:
        assert flow.clashing_ends(clean(*steps)["steps"]) is None
