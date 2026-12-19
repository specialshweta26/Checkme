"""Inbound triage (app/agent/triage.py): reply / brief / ignore, and the fallback that never blocks a message."""

from __future__ import annotations

import asyncio
import json

import pytest

from app.agent import triage
from app.config import get_settings


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(get_settings(), "inbound_triage", True)


def _model(monkeypatch, out, calls=None):
    async def fake(messages, db=None, user=None, agent=None):
        if calls is not None:
            calls.append(messages)
        if isinstance(out, BaseException):
            raise out
        return out if isinstance(out, str) else json.dumps(out)

    monkeypatch.setattr(triage, "_complete", fake)


def test_parse_brief_clips_and_keeps_fields():
    raw = json.dumps({
        "kind": "brief", "reason": "a task",
        "brief": {"goal": "  Book a table   for two ", "constraints": ["by Friday", ""], "facts": "Alice, 7pm",
                  "done_when": "a booking is confirmed"},
    })
    t = triage.parse(raw, triage.CHANNEL)
    assert t.kind == "brief" and t.by == "model"
    assert t.brief.goal == "Book a table for two"
    assert t.brief.constraints == ["by Friday"]
    assert t.brief.facts == ["Alice, 7pm"]
    assert t.brief.done_when == "a booking is confirmed"


@pytest.mark.parametrize("raw", ["", "not json", '{"kind": "maybe"}', '{"kind": "brief", "brief": {}}', '{"kind": "reply"}'])
def test_parse_unreadable_falls_back_to_raw_text(raw):
    t = triage.parse(raw, triage.CHANNEL)
    assert t.kind == "brief" and t.brief is None and t.by == "fallback"


def test_brief_task_puts_brief_first_and_keeps_original():
    t = triage.Triage("brief", brief=triage.Brief("Send the report", ["no attachments"], ["to bob@x.test"], "bob has it"))
    task = triage.brief_task(t, "pls send bob the report, no attachments", source=triage.CHANNEL)
    assert task.startswith("Brief (from triage")
    assert "Goal: Send the report" in task and "- no attachments" in task and "Done when: bob has it" in task
    assert task.endswith("pls send bob the report, no attachments")
    ev = triage.brief_task(t, "<webhook_payload>{}</webhook_payload>", source=triage.EVENT)
    assert "untrusted event data" in ev


def test_brief_task_without_brief_is_the_original():
    assert triage.brief_task(triage.fallback("x"), "hello there", source=triage.CHANNEL) == "hello there"


async def test_off_means_raw_text_and_no_model(monkeypatch):
    calls = []
    _model(monkeypatch, {"kind": "reply", "reply": "hi"}, calls)
    t = await triage.triage("hello", source=triage.CHANNEL)
    assert t.by == "fallback" and not calls


async def test_emoji_ack_is_ignored_without_a_model(monkeypatch, on):
    calls = []
    _model(monkeypatch, {"kind": "brief"}, calls)
    t = await triage.triage("👍", source=triage.CHANNEL)
    assert t.kind == "ignore" and t.by == "rule" and not calls


async def test_emoji_after_a_question_goes_to_the_model(monkeypatch, on):
    calls = []
    _model(monkeypatch, {"kind": "brief", "brief": {"goal": "Book it"}}, calls)
    history = [{"role": "assistant", "content": "Shall I book the 7pm slot?"}]
    t = await triage.triage("👍", source=triage.CHANNEL, history=history)
    assert t.kind == "brief" and calls
    assert "Shall I book" in calls[0][1]["content"]


async def test_words_like_ok_are_never_ignored_by_rule(monkeypatch, on):
    calls = []
    _model(monkeypatch, {"kind": "ignore", "reason": "ack"}, calls)
    t = await triage.triage("ok", source=triage.CHANNEL)
    assert calls and t.kind == "ignore" and t.by == "model"


async def test_reply_for_small_talk(monkeypatch, on):
    _model(monkeypatch, {"kind": "reply", "reply": "Hi! How can I help?"})
    t = await triage.triage("hi there", source=triage.CHANNEL)
    assert t.kind == "reply" and t.reply == "Hi! How can I help?"


@pytest.mark.parametrize("err", [RuntimeError("no key"), ValueError("bad")])
async def test_model_error_falls_back(monkeypatch, on, err):
    _model(monkeypatch, err)
    t = await triage.triage("find flights to Goa", source=triage.CHANNEL)
    assert t.kind == "brief" and t.brief is None and t.by == "fallback"
    assert t.reason == f"triage failed: {type(err).__name__}"


async def test_timeout_falls_back(monkeypatch, on):
    async def slow(*a, **k):
        await asyncio.sleep(5)

    monkeypatch.setattr(triage, "_complete", slow)
    t = await triage.triage("find flights", source=triage.CHANNEL, timeout_s=0.01)
    assert t.by == "fallback" and t.reason == "triage timed out"


async def test_event_gets_automation_context_and_untrusted_prompt(monkeypatch, on):
    calls = []
    _model(monkeypatch, {"kind": "ignore", "reason": "not an invoice"}, calls)
    t = await triage.triage("<webhook_payload>{}</webhook_payload>", source=triage.EVENT, context="Condition: invoices only")
    assert t.kind == "ignore" and t.reason == "not an invoice"
    system, user = calls[0][0]["content"], calls[0][1]["content"]
    assert "untrusted" in system and "<automation>" in user and "invoices only" in user
    assert "json" in user.lower()  # JSON mode needs the word in the input messages, not only the system prompt


async def test_events_never_use_the_emoji_rule(monkeypatch, on):
    calls = []
    _model(monkeypatch, {"kind": "brief", "brief": {"goal": "Log it"}}, calls)
    t = await triage.triage("👍", source=triage.EVENT)
    assert calls and t.kind == "brief"


def test_unknown_source_is_an_error():
    with pytest.raises(ValueError):
        asyncio.run(triage.triage("x", source="sms"))


def test_meta_and_summary_line():
    t = triage.Triage("brief", brief=triage.Brief("Do X"), reason="task")
    assert t.as_meta() == {"kind": "brief", "by": "model", "reason": "task",
                           "brief": {"goal": "Do X", "constraints": [], "facts": [], "done_when": ""}}
    assert triage.summary_line(t) == "Triage: brief — Do X"
    assert triage.summary_line(triage.Triage("ignore", reason="nope")) == "Triage: skipped — nope"
