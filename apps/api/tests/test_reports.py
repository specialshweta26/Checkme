"""Reports and decks (docs/REPORTS.md): what a brief must hold, that text fits its slide, and that figures are real."""

import copy
import io
import re
from types import SimpleNamespace

import pytest
from pptx import Presentation

from app.reports import brief as briefs
from app.reports import deck, document, figures, service

POINT = [{"head": "Two rooms use most of the power", "text": "They run overnight without anyone in them."}]
BRIEF = {
    "title": "Cutting the school's power bill",
    "period": "2025",
    "pages": [
        {"kind": "summary", "title": "Two rooms cause most of the bill", "answer": "Switch the two rooms off at night.", "points": POINT},
        {"kind": "chart", "title": "The laboratory and the gym lead by far", "source": "Meter readings, 2025", "insights": POINT,
         "charts": [{"type": "bar", "title": "Use by room, kWh, 2025", "labels": ["Laboratory", "Gym", "Library"], "highlight": ["Laboratory"],
                     "series": [{"values": [5200, 4100, 900]}], "suffix": " kWh", "reference": {"label": "Average", "value": 3400}}]},
        {"kind": "table", "title": "Night use is half of the total", "source": "Meter readings, 2025", "so_what": "Nights are the place to start.",
         "table": {"columns": ["Room", "Day", "Night"], "rows": [["Laboratory", "2,100", "3,100"], ["Gym", "2,300", "1,800"]], "total_row": False}},
        {"kind": "recommendations", "title": "Two timers would pay back in a term", "actions": [{"action": "Fit two timers", "impact": "−4,900 kWh", "owner": "Caretaker", "timing": "May"}]},
        {"kind": "risks", "title": "Freezers must stay on", "risks": [{"risk": "A freezer is switched off", "likelihood": "low", "impact": "high", "mitigation": "Wire it separately."}]},
    ],
}  # fmt: skip


def with_page(**page):
    data = copy.deepcopy(BRIEF)
    data["pages"].append(page)
    return data


def test_a_decision_report_needs_evidence_actions_and_risks():
    briefs.load(BRIEF)
    thin = {**BRIEF, "pages": BRIEF["pages"][:1]}
    with pytest.raises(briefs.BriefError) as err:
        briefs.load(thin)
    said = " ".join(err.value.issues)
    assert "evidence" in said and "chart" in said and "recommendations" in said and "risks" in said
    assert briefs.load({**thin, "purpose": "general"}).pages


@pytest.mark.parametrize(
    "chart, words",
    [
        ({"type": "bar", "labels": ["A", "B"], "series": [{"values": [1]}]}, "1 values for 2 labels"),
        ({"type": "doughnut", "labels": ["A", "B"], "series": [{"values": [4, -1]}]}, "negative"),
        ({"type": "bar", "labels": [f"R{i}" for i in range(30)], "series": [{"values": list(range(30))}]}, "Others"),
        ({"type": "column", "labels": ["A", "B"], "series": [{"values": [1, 2]}], "highlight": ["C"]}, "'C'"),
        ({"type": "share", "labels": ["2024 metro", "2024 other"], "series": [{"values": [69, 31]}]}, "one series per part"),
    ],
)
def test_a_wrong_chart_is_sent_back_with_the_reason(chart, words):
    page = {"kind": "chart", "title": "A chart", "source": "s", "insights": POINT, "charts": [{"title": "Measure", **chart}]}
    with pytest.raises(briefs.BriefError) as err:
        briefs.load(with_page(**page))
    assert words in " ".join(err.value.issues)


def test_evidence_says_where_it_is_from_and_what_it_means():
    page = {"kind": "chart", "title": "A chart", "charts": [{"type": "bar", "title": "M", "labels": ["A", "B"], "series": [{"values": [1, 2]}]}]}
    with pytest.raises(briefs.BriefError) as err:
        briefs.load(with_page(**page))
    said = " ".join(err.value.issues)
    assert "source" in said and "what it means" in said


def test_the_deck_has_native_charts_and_tables_and_nothing_leaves_the_slide():
    data, problems = deck.build(briefs.load(BRIEF))
    assert problems == []
    prs = Presentation(io.BytesIO(data))
    slides = list(prs.slides)
    assert len(slides) == 6 and slides[1].shapes.title.text_frame.text == "Two rooms cause most of the bill"
    assert any(s.has_chart for s in slides[2].shapes) and any(s.has_table for s in slides[3].shapes)
    for slide in slides:
        for s in slide.shapes:
            if s.rotation == 0:
                assert s.left >= 0 and s.top >= 0 and s.left + s.width <= prs.slide_width + 9525 and s.top + s.height <= prs.slide_height + 9525, s.name


def test_text_that_cannot_fit_is_reported_with_its_page():
    page = {"kind": "cards", "title": "Too much", "cards": [{"head": "One", "text": "many words in a card " * 120}, {"head": "Two", "text": "short"}]}
    _, problems = deck.build(briefs.load(with_page(**page)))
    assert problems and "Page 6" in problems[0] and "Shorten" in problems[0]


def test_a_waterfall_adds_up_through_zero():
    chart = briefs.Chart(type="waterfall", title="t", labels=["Start", "Up", "Down", "End"], totals=["Start", "End"], series=[{"values": [-6, 14, -5, 3]}])
    assert [(b.start, b.end) for b in figures.waterfall(chart)] == [(0, -6), (-6, 8), (8, 3), (0, 3)]


def test_the_report_page_escapes_text_and_draws_labelled_charts():
    data = copy.deepcopy(BRIEF)
    data["title"] = "Power <script>alert(1)</script>"
    page = document.build(briefs.load(data))
    assert "<script" not in page and "http" not in re.sub(r"</?svg[^>]*>", "", page)
    assert page.count("<svg") == 2  # one for wide screens and paper, one for phones
    assert "5,200 kWh" in page and "Average 3,400 kWh" in page and "Source: Meter readings, 2025" in page


def ctx(**extra):
    return SimpleNamespace(user=SimpleNamespace(id="u", timezone="Asia/Kolkata"), routing={}, results=[], derived=[], attachments=[], query="", route_query="", **extra)


ROWS = [{"room": "Laboratory", "kwh": 5200, "day": 2100, "night": 3100}, {"room": "Gym", "kwh": 4100, "day": 2300, "night": 1800}, {"room": "Library", "kwh": 900, "average": 3400}]


@pytest.fixture
def stored(monkeypatch):
    kept = {}

    async def store_blob(user_id, blob):
        kept[blob.filename] = blob
        return {"filename": blob.filename, "download_url": f"/f/{blob.filename}", "preview_url": f"/p/{blob.filename}" if blob.content_type != service.PPTX else None}

    async def pdf(html, timeout=90):
        return b"%PDF-1.7"

    monkeypatch.setattr("app.agent.attachments.store_blob", store_blob)
    async def review(brief):
        return []

    monkeypatch.setattr(document, "pdf", pdf)
    monkeypatch.setattr(service, "review", review)
    return kept


async def make(c, brief=BRIEF, fmt="both"):
    return await service.create(c, brief["title"], copy.deepcopy(brief["pages"]), fmt, period="2025")


async def test_both_formats_are_attached(stored):
    c = ctx()
    c.results = [{"data": ROWS}]
    out = await make(c)
    assert out["ok"], out
    assert sorted(n.rsplit(".", 1)[1] for n in stored) == ["html", "pdf", "pptx"] and len(c.attachments) == 3
    assert "tell_the_user" not in out
    slides = next(a for a in c.attachments if a["filename"].endswith("pptx"))
    assert slides["preview_kind"] == "html" and slides["preview_url"].endswith(".html")


async def test_a_made_up_figure_is_sent_back_once_then_named(stored):
    c = ctx()
    c.results = [{"data": ROWS}]
    bad = copy.deepcopy(BRIEF)
    bad["pages"][0]["answer"] = "Switch them off and save 77,777 kWh."
    first = await make(c, bad, "deck")
    assert not first["ok"] and "77,777" in " ".join(first["fix"]) and not c.attachments
    second = await make(c, bad, "deck")
    assert second["ok"] and "77,777" in second["tell_the_user"]


async def test_a_wrong_brief_makes_nothing(stored):
    out = await make(ctx(), {**BRIEF, "pages": [{"kind": "poem", "title": "x"}]})
    assert not out["ok"] and out["fix"] and not stored


async def test_the_draft_is_reviewed_before_it_is_attached(stored, monkeypatch):
    seen = []

    async def review(brief):
        seen.append(brief.title)
        return ["Page 2 charts scores nobody measured. Use the meter readings."] if len(seen) == 1 else []

    monkeypatch.setattr(service, "review", review)
    c = ctx()
    first = await make(c, fmt="deck")
    assert not first["ok"] and "nobody measured" in " ".join(first["fix"]) and not c.attachments
    assert (await make(c, fmt="deck"))["ok"] and len(seen) == 2  # and once more, after the corrections


async def test_a_reviewer_that_fails_does_not_stop_the_report(monkeypatch):
    from app import llm

    async def broken(*a, **k):
        raise TimeoutError

    monkeypatch.setattr(llm, "chat_complete", broken)
    assert await service.review(briefs.load(BRIEF)) == []


async def test_a_correction_sends_only_the_pages_it_changes(stored):
    c = ctx()
    broken = copy.deepcopy(BRIEF)
    page = broken["pages"][1]
    source = page.pop("source")
    first = await make(c, broken, "deck")
    assert not first["ok"] and "source" in " ".join(first["fix"]) and not c.attachments
    out = await service.create(c, replace={"2": {**page, "source": source}, "9": {"kind": "cards", "title": "Two ways to run it", "cards": [{"head": "Now", "text": "a"}, {"head": "Later", "text": "b"}]}})
    assert out["ok"] and out["pages"] == len(BRIEF["pages"]) + 2  # the cover and the added page
    assert [n.rsplit(".", 1)[1] for n in stored if n.endswith("pptx")] == ["pptx"] and not any(n.endswith("pdf") for n in stored)


def test_a_phrase_is_not_shown_as_a_big_figure():
    b = briefs.Branch(head="Price", value="Pack prices fell nearly a third", items=["More supply"])
    assert b.value == "" and b.items == ["Pack prices fell nearly a third", "More supply"]
    assert briefs.Branch(head="Price", value="-30%").value == "-30%"


def test_a_source_address_is_shown_as_its_site():
    line = "Grid report: https://www.example.org/a/long/path_2025.pdf ; own meters"
    assert briefs.sites(line) == "Grid report: example.org ; own meters"
    assert document._source(line).count("example.org") == 2 and ">example.org</a> ; own meters" in document._source(line)


async def test_a_corrected_page_sent_under_a_wrong_number_is_not_added_twice(stored):
    c = ctx()
    broken = copy.deepcopy(BRIEF)
    source = broken["pages"][1].pop("source")
    await make(c, broken, "deck")
    out = await service.create(c, replace={"12": {**broken["pages"][1], "source": source}})
    assert out["ok"] and out["pages"] == len(BRIEF["pages"]) + 1
    with pytest.raises(briefs.BriefError) as err:
        briefs.load({**BRIEF, "pages": [*BRIEF["pages"], BRIEF["pages"][1]]})
    assert "same title" in " ".join(err.value.issues)


def test_rows_are_not_numbered_twice():
    assert briefs.Action(action="1. Fix the vents").action == "Fix the vents"
    assert briefs.Risk(risk="2) Power cuts").risk == "Power cuts" and briefs.Action(action="24 vents to fix").action == "24 vents to fix"
