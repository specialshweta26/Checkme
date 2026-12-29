"""The emails a chat reply links to (app/agent/deep.py _mail_threads): one per email it talks about, named."""

from __future__ import annotations

from types import SimpleNamespace

from app.agent.deep import _mail_threads

LIST = {"messages": [
    {"message_id": f"m{n}", "thread_id": f"t{n}", "subject": s, "from": f, "date": "Mon"}
    for n, (s, f) in enumerate([("Re: Signed lease", "Priya Nair <priya@example.com>"), ("Studio invoice", "Banyan <pay@banyan.example>"),
                                ("Sale ends today", "Shop <no@shop.example>"), ("Weekly news", "News <n@news.example>")])
]}  # fmt: skip


def _ctx(*data):
    return SimpleNamespace(results=[{"source_tool": "gmail__list_messages", "connector_slug": "gmail", "args": {}, "data": d} for d in data])


def test_a_list_links_each_email_the_answer_names():
    refs = _mail_threads(_ctx(LIST), "Priya wants the signed lease, and the studio invoice is due.")
    assert [(r["thread_id"], r["subject"], r["from"]) for r in refs] == [
        ("t0", "Re: Signed lease", "Priya Nair <priya@example.com>"), ("t1", "Studio invoice", "Banyan <pay@banyan.example>")]  # fmt: skip


def test_a_long_list_the_answer_names_nothing_from_links_nothing():
    assert _mail_threads(_ctx(LIST), "You have four unread emails.") == []


def test_an_opened_email_is_always_linked_once():
    opened = {"thread_id": "t0", "subject": "Signed lease", "messages": [{"message_id": "m0", "from": "Priya <p@example.com>", "date": "Mon"}]}
    refs = _mail_threads(_ctx(LIST, opened, opened), "She asks for the signed lease.")
    assert [(r["thread_id"], r["from"]) for r in refs] == [("t0", "Priya Nair <priya@example.com>")]


def test_a_sender_named_without_a_subject_links_their_newest_few():
    many = {"messages": [{"message_id": f"n{i}", "thread_id": f"n{i}", "subject": f"Notice number {i}", "from": "Priya Nair <p@x.co>"} for i in range(9)]}
    assert [r["thread_id"] for r in _mail_threads(_ctx(many), "Priya Nair wrote to you several times.")] == ["n0", "n1", "n2"]


def test_five_days_of_mail_link_every_email_that_is_summarised():
    many = {"messages": [{"message_id": f"n{i}", "thread_id": f"n{i}", "subject": f"Notice number {i}x", "from": f"Sender{i} <s{i}@x.co>",
                          "has_attachments": i == 2} for i in range(20)]}  # fmt: skip
    refs = _mail_threads(_ctx(many), "\n".join(f"{i + 1}. **Notice number {i}x** from Sender{i}" for i in range(20)))
    assert len(refs) == 20 and [r["has_attachments"] for r in refs[:3]] == [False, False, True]


def test_emails_from_before_the_period_asked_for_are_not_linked():
    from datetime import datetime, timedelta

    now = datetime.now()
    rows = [{"message_id": f"d{n}", "thread_id": f"d{n}", "subject": f"Usage alert {n}", "from": "Usage <u@x.co>",
             "date": f"{now - timedelta(days=n):%d %b %Y}, 5:31 AM IST"} for n in (0, 4, 9)]  # fmt: skip
    ctx = _ctx({"messages": rows})
    text = "**Usage alert 0**, **Usage alert 4**, **Usage alert 9**"
    ctx.query = "Summarize my emails from the last 5 days"
    assert [r["message_id"] for r in _mail_threads(ctx, text)] == ["d0", "d4"]
    ctx.query = "Summarize my usage alerts"
    assert len(_mail_threads(ctx, text)) == 3


def test_a_plain_read_is_also_told_to_keep_every_email_apart():
    """A read runs on the short rules, where this was missing: the answer came back as a digest by topic."""
    from app.agent.read_context import MAIL_ITEMS, compact_rules

    assert MAIL_ITEMS in compact_rules("You are Lumio.", "", "detailed")
