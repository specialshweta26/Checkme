"""Worker contract (app/agent/outcome.py) and the no-progress breaker (app/agent/no_progress.py)."""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest

from app.agent import no_progress, outcome
from app.jobs import service


def test_clean_needs_a_root_cause_and_clips():
    assert outcome.clean({"tried": ["x"]}) is None
    assert outcome.clean("nope") is None
    r = outcome.clean({"root_cause": "  site   blocks bots ", "tried": "searched once", "next_step": ""})
    assert r == {"root_cause": "site blocks bots", "tried": ["searched once"], "next_step": "Tell me how you'd like to proceed."}


def test_report_text():
    text = outcome.report_text({"root_cause": "No access", "tried": ["a", "b"], "next_step": "Share the doc"})
    assert text == "Couldn't finish: No access\nTried: a; b\nNext step: Share the doc"


def test_state_of_and_incomplete_of():
    assert outcome.state_of({"text": "ok"}) == "done"
    assert outcome.state_of({"text": "?", "question": {"question": "Which?"}}) == "question"
    assert outcome.state_of({"text": "x", "incomplete": {"root_cause": "blocked"}}) == "incomplete"
    assert outcome.state_of({"error": "boom"}) == "incomplete"
    assert outcome.incomplete_of({"error": "boom"})["root_cause"] == "boom"
    assert outcome.incomplete_of({"text": "fine", "error": "minor"}) is None


def test_from_exception_uses_the_timeline():
    steps = [{"text": "Searched the web"}, {"text": "Searched the web"}, {"text": "Opened example.com"}]
    r = outcome.from_exception(TimeoutError("read timed out"), steps)
    assert "read timed out" in r["root_cause"]
    assert r["tried"] == ["Searched the web", "Opened example.com"]
    assert r["next_step"]
    assert outcome.from_exception(ValueError())["root_cause"].endswith("ValueError")


def test_breaker_warns_then_trips_on_repeats():
    b = no_progress.Breaker(limit=3)
    assert b.observe("web_search", "result A") == ""
    assert [b.observe("web_search", "result A") for _ in range(3)] == ["", "", "warn"]
    assert b.observe("web_fetch", "result A") == "trip"  # limit + limit // 2 stale calls
    assert b.blocked("web_search") and not b.blocked("write_todos")
    r = b.report()
    assert "No progress" in r["root_cause"] and r["tried"] == ["web_search", "web_fetch"]


def test_breaker_new_information_resets_and_waiting_tools_never_count():
    b = no_progress.Breaker(limit=2)
    for i in range(20):
        assert b.observe("web_search", f"page {i}") == ""
    for _ in range(30):
        assert b.observe("wait_for_job", "still running") == ""
        assert b.observe("job_status", "still running") == ""
    assert b.observe("web_search", "page 1") == ""  # one repeat
    assert b.observe("web_search", "page 99") == ""  # new: resets
    assert b.stale == 0 and not b.tripped


def test_breaker_middleware_warns_trips_and_blocks():
    from langchain_core.messages import ToolMessage

    ctx = SimpleNamespace(incomplete=None)
    mw = no_progress.middleware(ctx)
    assert mw is not None and ctx.breaker.limit == 8
    ran = []

    async def handler(request):
        ran.append(1)
        return ToolMessage(content="same page", tool_call_id=request.tool_call["id"], name="browser_act")

    def req(i):
        return SimpleNamespace(tool_call={"id": f"c{i}", "name": "browser_act", "args": {}})

    async def go():
        return [await mw.awrap_tool_call(req(i), handler) for i in range(14)]

    out = asyncio.run(go())
    assert "No new information" in out[8].content
    assert "Stopped" in out[12].content and ctx.incomplete["root_cause"].startswith("No progress")
    assert len(ran) == 13 and out[13].content == no_progress.TRIPPED  # the call after the trip never ran


def test_breaker_off(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "no_progress_limit", 0)
    assert no_progress.middleware(SimpleNamespace()) is None


def _job(**kw):
    job = service.new_job(uuid.uuid4(), agent=None, prompt="Find the vendor's VAT number", role="worker", kind="chat")
    for k, v in kw.items():
        setattr(job, k, v)
    return job


def test_apply_outcome_incomplete_fails_with_the_report():
    job = _job(status="running")
    events = service.apply_outcome(job, "q", {"text": "I looked.", "incomplete": {
        "root_cause": "The registry needs a login", "tried": ["registry search"], "next_step": "Sign in to the registry"}})
    assert job.status == "failed" and job.finished_at is not None
    assert job.result.startswith("I looked.\n\nCouldn't finish: The registry needs a login")
    assert "Next step: Sign in to the registry" in job.error
    assert job.meta["outcome"]["state"] == "incomplete"
    assert events[-1].data["outcome"]["root_cause"] == "The registry needs a login"


def test_apply_outcome_done_and_question_record_their_state():
    done = _job(status="running")
    service.apply_outcome(done, "q", {"text": "DE123"})
    assert done.status == "done" and done.meta["outcome"] == {"state": "done"}
    asks = _job(status="running")
    service.apply_outcome(asks, "q", {"text": "Two found", "question": {"question": "Which entity?", "options": ["GmbH", "Ltd"]}})
    assert asks.status == "waiting_input" and asks.meta["outcome"] == {"state": "question"}


def test_answer_to_a_workers_question_is_forwarded():
    child_id = str(uuid.uuid4())
    root = _job(status="waiting_input")
    root.meta = {**root.meta, "question": {"question": "Coder asks: Which branch?", "options": ["main", "dev"], "from_job": child_id}}
    events = service.answer(root, "dev")
    assert root.status == "waiting_children"
    assert root.meta["forward_answer"] == {"job_id": child_id, "text": "dev"}
    assert "question" not in root.meta and events


def test_supervisor_reads_an_incomplete_report():
    from app.workflows import engine

    assert engine._failed_output({"report": {"root_cause": "No API key", "tried": [], "next_step": "Add one"}, "error": "x"}).startswith(
        "(incomplete) Couldn't finish: No API key")
    assert engine._failed_output({"error": "boom"}) == "(failed: boom)"


@pytest.mark.parametrize("mode", ["sequential", "supervisor"])
async def test_workflow_step_incomplete_is_recorded(mode):
    from app.workflows import engine

    report = {"root_cause": "The site blocks automated access", "tried": ["fetch", "browser"], "next_step": "Upload the file"}
    seen = []

    async def run_step(step, prompt, *, untrusted):
        seen.append(prompt)
        if "final result" in prompt or "Write the final" in prompt:
            return {"text": "Summary: the worker couldn't get the file.", "session_id": "s"}
        return {"text": "", "incomplete": report, "session_id": "s"}

    async def decide(messages):
        if any("finished" in str(m.get("content")) and "(incomplete)" in str(m.get("content")) for m in messages):
            return {"action": "finish", "reason": "done"}
        return {"action": "delegate", "tasks": [{"worker": "w1", "task": "get the file"}], "reason": "start"}

    async def on_change(recs):
        return None

    wf = {"name": "W", "mode": mode, "steps": [{"id": "w1", "name": "Getter", "instruction": "Get the file"}],
          "merge": {"name": "Lead", "instruction": "Coordinate"}}
    out = await engine.execute(wf, "input", run_step=run_step, on_change=on_change, decide=decide)
    worker = next(r for r in out["steps"] if r.get("report"))
    assert worker["status"] == "failed" and worker["report"] == report
    assert "Couldn't finish: The site blocks automated access" in worker["output"]
    if mode == "supervisor":
        assert any("(incomplete) Couldn't finish" in p for p in seen)  # the supervisor's final writer saw the report


@pytest.fixture
def gave_up_on(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "worker_gave_up_check", True)


def _fake_llm(monkeypatch, answer, seen=None):
    from app import llm

    async def fake(messages, **kw):
        if seen is not None:
            seen.append((messages, kw))
        if isinstance(answer, BaseException):
            raise answer
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=answer))])

    monkeypatch.setattr(llm, "chat_complete", fake)


def test_looks_unfinished(gave_up_on):
    assert outcome.looks_unfinished("I couldn’t read the page. The browser failed with a quota error.")
    assert outcome.looks_unfinished("I was unable to reach the site")
    assert not outcome.looks_unfinished("Here is the first sentence: Q3 revenue grew 12%.")


def test_looks_unfinished_off_by_setting():
    assert not outcome.looks_unfinished("I couldn't do it")  # conftest turns the check off


async def test_infer_incomplete_writes_the_report(monkeypatch, gave_up_on):
    seen = []
    _fake_llm(monkeypatch, '{"finished": false, "root_cause": "The browser quota is used up", '
                           '"tried": ["opened the page twice"], "next_step": "Top up the browser credit"}', seen)
    r, verdict = await outcome.infer_incomplete("Read example.invalid", "I couldn't read the page: quota exceeded.",
                                                [{"text": "Opening example.invalid"}, {"text": "Plan: 2/2 done"}])
    assert verdict == "unfinished"
    assert r == {"root_cause": "The browser quota is used up", "tried": ["opened the page twice"], "next_step": "Top up the browser credit"}
    messages, kw = seen[0]
    assert "json" in messages[1]["content"].lower() and kw["response_format"] == {"type": "json_object"}
    assert "Opening example.invalid" in messages[1]["content"] and "Plan: 2/2" not in messages[1]["content"]


@pytest.mark.parametrize("answer", ['{"finished": true}', "not json", '{"finished": false}', RuntimeError("no key")])
async def test_infer_incomplete_keeps_the_reply_when_finished_or_unsure(monkeypatch, gave_up_on, answer):
    _fake_llm(monkeypatch, answer)
    report, verdict = await outcome.infer_incomplete("t", "I couldn't find a 2nd source, but here is the answer: 42.")
    assert report is None
    assert verdict == ("finished" if answer == '{"finished": true}' else verdict) and verdict != "unfinished"
    if isinstance(answer, RuntimeError):
        assert verdict == "skipped: RuntimeError"
