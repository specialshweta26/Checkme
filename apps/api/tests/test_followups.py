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


def test_table_report_without_generated_metadata():
    from app.agent.followups import ensure_table_report

    table = "| Month | Sales | Units |\n|---|---:|---:|\n|April|$10,000|200|\n|May|$10,000|250|"
    result = {"route": "deep", "text": table}
    ensure_table_report(result)
    assert result["followups"] == {"report": "Sales, Units by Month", "drafts": []}
    other = {
        "route": "deep",
        "text": table.replace("Month", "Site").replace("Sales", "Energy").replace("$10,000", "125 kWh"),
        "followups": {"drafts": ["Compare consumption by building"]},
    }
    ensure_table_report(other)
    assert other["followups"] == {"report": "Energy, Units by Site", "drafts": ["Compare consumption by building"]}
    for extra in [
        {"question": {"options": ["a"]}},
        {"pending_confirms": [1]},
        {"fact_check": {"unverified": ["123"]}},
        {"text": table.replace("$10,000", "N/A").replace("200", "None")},
        {"text": "```\n" + table + "\n```"},
    ]:
        skipped = {"route": "deep", "text": table, **extra}
        ensure_table_report(skipped)
        assert "followups" not in skipped


def test_the_tag_in_square_brackets_is_never_shown():
    from app.agent.followups import visible_draft

    line = '[LUMIO_NEXT]{"drafts":["Draft a warm message"],"report":null}[/LUMIO_NEXT]'
    assert split("Your goal is set.\n\n" + line) == ("Your goal is set.", {"report": None, "drafts": ["Draft a warm message"]})
    assert split('Done.\n[LUMIO_NEXT]{"drafts":[],"report":null}[/LUMIO_NEXT]') == ("Done.", {})
    assert visible_draft("Your goal is set.\n[LUMIO_N") == "Your goal is set." and visible_draft("See [1]") == "See [1]"
