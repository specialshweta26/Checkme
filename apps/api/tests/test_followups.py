import json

import pytest

from app.agent.followups import split


def test_insight_metadata_is_separate_and_bounded():
    body = "Daily volume rose but revenue was flat."
    data = {
        "report": "Channel performance",
        "drafts": [
            "Compare unit prices by channel",
            "compare unit prices by channel",
            "https://example.com",
            "x" * 130,
            None,
            "Break down the shift in volume",
            "Third question",
        ],
    }
    answer, meta = split(body + "\n<LUMIO_NEXT>" + json.dumps(data) + "</LUMIO_NEXT>")
    assert answer == body
    assert meta == {
        "report": "Channel performance",
        "drafts": ["Compare unit prices by channel", "Break down the shift in volume"],
    }


@pytest.mark.parametrize("raw", ["bad", "null", "[]", '{"report":"<script>"}', '{"drafts":"yes"}'])
def test_malformed_metadata_is_hidden(raw):
    assert split("Hello\n<LUMIO_NEXT>" + raw + "</LUMIO_NEXT>") == ("Hello", {})


def test_no_generic_fallback():
    assert split("OK") == ("OK", {})
    assert split('OK\n<LUMIO_NEXT>{"drafts":') == ("OK", {})
    assert split("Here is an inline <LUMIO_NEXT> example") == ("Here is an inline <LUMIO_NEXT> example", {})


def test_streaming_never_displays_partial_control_line():
    from app.agent.followups import visible_draft

    suffix = '<LUMIO_NEXT>{"drafts":["Compare channels"]}</LUMIO_NEXT>'
    for n in range(1, len(suffix) + 1):
        assert visible_draft("Revenue grew.\n" + suffix[:n]) == "Revenue grew."
    assert visible_draft("Loss < 1%") == "Loss < 1%"


@pytest.mark.asyncio
async def test_bounded_recovery(monkeypatch):
    from app import llm
    from app.agent.followups import recover

    async def complete(messages, **kwargs):
        assert kwargs["purpose"] == "small" and not kwargs.get("tools")
        data = json.loads(messages[1]["content"])
        assert len(data["answer"]) < 4100 and data["answer"].endswith("caveat")
        return llm._as_chat_completion('{"report":"Unit economics","drafts":["Compare prices by region"]}')

    monkeypatch.setattr(llm, "chat_complete", complete)
    assert await recover("Compare regions", "sales " * 1000 + "caveat") == {
        "report": "Unit economics",
        "drafts": ["Compare prices by region"],
    }
    assert await recover("Hello", "Hello again") == {}


@pytest.mark.asyncio
async def test_missing_suggestions_do_not_fail_chat(monkeypatch):
    from app import llm
    from app.agent.followups import recover

    async def unavailable(*args, **kwargs):
        raise TimeoutError()

    monkeypatch.setattr(llm, "chat_complete", unavailable)
    assert await recover("How?", "Example " * 20) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("reply, offered", [('{"purpose":"why sales fell","offer":true}', True), ('{"purpose":"a lookup","offer":false}', False),
                                            ('{"offer":"yes"}', False), ("not json", False)])  # fmt: skip
async def test_a_report_is_offered_only_when_judged_useful(monkeypatch, reply, offered):
    from app import llm
    from app.agent.followups import worth_a_report

    async def complete(messages, **kwargs):
        assert kwargs["purpose"] == "small"
        return llm._as_chat_completion(reply)

    monkeypatch.setattr(llm, "chat_complete", complete)
    assert await worth_a_report("Why did visits fall?", "| Month | Visits |\n|---|---|\n|May|10|") is offered


def test_the_tag_in_square_brackets_is_never_shown():
    from app.agent.followups import visible_draft

    line = '[LUMIO_NEXT]{"drafts":["Draft a warm message"],"report":null}[/LUMIO_NEXT]'
    assert split("Your goal is set.\n\n" + line) == ("Your goal is set.", {"report": None, "drafts": ["Draft a warm message"]})
    assert split('Done.\n[LUMIO_NEXT]{"drafts":[],"report":null}[/LUMIO_NEXT]') == ("Done.", {})
    assert visible_draft("Your goal is set.\n[LUMIO_N") == "Your goal is set." and visible_draft("See [1]") == "See [1]"


async def test_no_report_offer_beside_a_file_the_reply_made(monkeypatch):
    from app.agent import followups

    async def yes(question, answer):
        return True

    monkeypatch.setattr(followups, "worth_a_report", yes)
    offer = {"report": "Visits by month", "drafts": ["Compare with last year"]}
    assert await followups.settle(offer, "Why did visits fall?", "text", False) == offer
    assert await followups.settle(offer, "Why did visits fall?", "text", True) == {"report": None, "drafts": ["Compare with last year"]}
    assert await followups.settle({"report": "Visits", "drafts": []}, "q", "text", True) == {}
