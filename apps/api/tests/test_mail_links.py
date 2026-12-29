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


def test_an_address_inside_a_subject_does_not_name_a_sender():
    rows = [{"message_id": "q", "thread_id": "q", "subject": "Messages quarantined for me@x.co", "from": "Sophos <no@sophos.example>"},
            {"message_id": "own", "thread_id": "own", "subject": "Release watch", "from": "Me <me@x.co>"}]  # fmt: skip
    assert [r["message_id"] for r in _mail_threads(_ctx({"messages": rows}), "1. **Messages quarantined for me@x.co**, one message")] == ["q"]


def test_an_email_knows_the_others_of_its_conversation_so_their_files_are_shown_under_it():
    rows = [{"message_id": "new", "thread_id": "t", "subject": "Re: Proposal", "from": "Sho <s@x.co>"},
            {"message_id": "old", "thread_id": "t", "subject": "Proposal", "from": "Sho <s@x.co>"},
            {"message_id": "z", "thread_id": "z", "subject": "Studio invoice", "from": "Banyan <b@x.co>"}]  # fmt: skip
    refs = _mail_threads(_ctx({"messages": rows}), "**Re: Proposal** and **Studio invoice**")
    assert [(r["message_id"], r.get("thread_messages")) for r in refs] == [("new", ["old"]), ("z", None)]


def test_a_sender_listed_from_one_page_gets_no_extra_emails_from_the_next():
    first = {"messages": [{"message_id": f"a{i}", "thread_id": f"a{i}", "subject": f"Upload update {i}x", "from": "Adi Kumar <a@x.co>"} for i in range(3)]}
    second = {"messages": [{"message_id": f"b{i}", "thread_id": f"b{i}", "subject": f"Older upload {i}x", "from": "Adi Kumar <a@x.co>"} for i in range(2)]}
    refs = _mail_threads(_ctx(first, second), "1. **Upload update 0x** from Adi Kumar\n2. **Upload update 1x** from Adi Kumar")
    assert [r["message_id"] for r in refs] == ["a0", "a1"]


def test_repeated_notices_summed_up_in_one_item_keep_every_button():
    from datetime import datetime, timedelta

    now = datetime.now()

    def mail(mid, subject, sender, days=0):
        return {"message_id": mid, "thread_id": mid, "subject": subject, "from": sender, "date": f"{now - timedelta(days=days):%d %b %Y}, 5:31 AM IST"}

    sophos, konnect, github = "do-not-reply@cloud.sophos.com", "Konnect Insights <no-reply@konnectinsights.com>", "agi-engg <notifications@github.com>"
    first = [mail(f"q{i}", f"Messages quarantined since Dec {i} for me@x.co", sophos) for i in range(6)] + [mail("p", "Signed lease", "Priya Nair <p@x.co>")]
    second = [mail(f"k{i}", f"Account Monthly Mentions Limit Reached 8{i}%", konnect, i) for i in range(6)]  # k5 is the day before the five asked for
    second += [mail("d1", 'The "agi" team "dev" has been deleted', github), mail("r1", 'You\'ve been removed from the "agi" team "ops"', github),
               mail("o1", "Your invoice is ready", github)]  # fmt: skip
    ctx = _ctx({"messages": first}, {"messages": second})
    ctx.query = "Summarize my emails from the last 5 days"
    answer = """1. **Signed lease** from Priya Nair
2. **Sophos: messages quarantined (6 emails)**. One message each.
3. **Konnect Insights: monthly mentions limit reached** (5 emails). Rose to 89%.
4. **GitHub: teams deleted (1 emails)**
5. **GitHub: removed from teams (1 emails)**"""
    refs = {r["message_id"]: r.get("group") for r in _mail_threads(ctx, answer)}
    assert refs == {"p": None, **{f"q{i}": "Sophos: messages quarantined" for i in range(6)},
                    **{f"k{i}": "Konnect Insights: monthly mentions limit reached" for i in range(5)},
                    "d1": "GitHub: teams deleted", "r1": "GitHub: removed from teams"}  # fmt: skip
