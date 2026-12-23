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
