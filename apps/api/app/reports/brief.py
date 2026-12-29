"""The brief an agent writes for a report or deck, and the checks it must pass before anything is drawn."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

MAX_PAGES = 30
Tone = Literal["good", "bad", "watch", ""]
Level = Literal["low", "medium", "high"]
EVIDENCE = ("kpis", "chart", "table")


class BriefError(ValueError):
    def __init__(self, issues: list[str]):
        super().__init__("; ".join(issues))
        self.issues = issues


def _text(value: Any) -> str:
    return " ".join(str("" if value is None else value).split())


class Part(BaseModel):
    model_config = ConfigDict(extra="ignore", coerce_numbers_to_str=True, str_strip_whitespace=True)


FIGURE = 16  # letters that still read as one big figure ("-12% vs plan")


class Point(Part):
    head: str = ""
    text: str = ""
    figure: str = ""

    @model_validator(mode="before")
    @classmethod
    def plain(cls, v):
        return {"text": v} if isinstance(v, str) else v


class Kpi(Part):
    label: str
    value: str
    delta: str = ""
    tone: Tone = ""
    note: str = ""


class Series(Part):
    name: str = ""
    values: list[float | None]


class Mark(Part):
    label: str = ""
    value: float


class Chart(Part):
    model_config = ConfigDict(extra="ignore", coerce_numbers_to_str=True, str_strip_whitespace=False)  # " Cr" keeps its space

    type: Literal["column", "bar", "stacked", "share", "line", "area", "waterfall", "doughnut", "scatter"]
    title: str = Field(min_length=1)  # what is measured, with unit and period
    labels: list[str] = []
    series: list[Series] = Field(min_length=1)
    prefix: str = ""
    suffix: str = ""
    decimals: int = Field(default=0, ge=0, le=3)
    highlight: list[str] = []
    totals: list[str] = []  # waterfall: labels that are totals, not steps
    reference: Mark | None = None  # a target or average line
    x: list[float] = []  # scatter
    x_title: str = ""
    y_title: str = ""

    @field_validator("labels", "highlight", "totals", mode="before")
    @classmethod
    def words(cls, v):
        return [_text(x) for x in v] if isinstance(v, list) else v

    def fmt(self, value: float | None) -> str:
        if value is None:
            return ""
        sign = "−" if value < 0 else ""
        return f"{sign}{self.prefix}{abs(value):,.{self.decimals}f}{self.suffix}"


class Table(Part):
    columns: list[str] = Field(min_length=2, max_length=9)
    rows: list[list[str]] = Field(min_length=1)
    highlight: list[int] = []  # row numbers from 1
    total_row: bool = False

    @field_validator("rows", mode="before")
    @classmethod
    def cells(cls, v):
        return [[_text(c) for c in row] if isinstance(row, list) else row for row in v] if isinstance(v, list) else v


class Branch(Part):
    head: str
    value: str = ""
    tone: Tone = ""
    items: list[str] = []

    @model_validator(mode="after")
    def value_is_a_figure(self):
        if len(self.value) > FIGURE:  # a phrase in the place of a figure: it reads better as the first line
            self.items, self.value = [self.value, *self.items], ""
        return self


class Card(Part):
    head: str
    text: str = ""
    items: list[str] = []


class Spot(Part):
    name: str
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    highlight: bool = False


def _unnumbered(text: str) -> str:
    return re.sub(r"^\s*\d{1,2}[.)]\s+", "", text)  # the page numbers its rows itself


class Action(Part):
    action: str
    why: str = ""
    impact: str = ""
    owner: str = ""
    timing: str = ""

    _plain = field_validator("action")(_unnumbered)


class Risk(Part):
    risk: str
    likelihood: Level = "medium"
    impact: Level = "medium"
    mitigation: str = ""
    owner: str = ""

    _plain = field_validator("risk")(_unnumbered)


class Step(Part):
    name: str
    start: int = Field(ge=1)
    end: int = Field(ge=1)


class Track(Part):
    name: str
    steps: list[Step] = Field(min_length=1)


class Decision(Part):
    decision: str
    owner: str = ""
    by: str = ""


NEEDS = {
    "summary": "points", "kpis": "kpis", "chart": "charts", "table": "table", "drivers": "branches", "cards": "cards",
    "matrix": "items", "recommendations": "actions", "risks": "risks", "roadmap": "tracks", "decisions": "decisions",
    "appendix": "points",
}  # fmt: skip
MOST = {
    "points": 6, "kpis": 6, "charts": 2, "branches": 5, "cards": 4, "items": 12, "actions": 6, "risks": 6, "tracks": 6,
    "decisions": 6, "insights": 4,
}  # fmt: skip


class Page(Part):
    kind: Literal["summary", "kpis", "chart", "table", "drivers", "cards", "matrix", "recommendations", "risks", "roadmap", "decisions", "appendix"]
    title: str = Field(min_length=3)
    section: str = ""
    answer: str = ""  # summary: the one-sentence answer
    points: list[Point] = []
    kpis: list[Kpi] = []
    charts: list[Chart] = []
    table: Table | None = None
    root: str = ""  # drivers: what is being explained
    branches: list[Branch] = []
    cards: list[Card] = []
    x_axis: str = ""
    y_axis: str = ""
    quadrants: list[str] = []  # top-left, top-right, bottom-left, bottom-right
    items: list[Spot] = []
    actions: list[Action] = []
    risks: list[Risk] = []
    periods: list[str] = []
    tracks: list[Track] = []
    decisions: list[Decision] = []
    insights: list[Point] = []
    so_what: str = ""
    source: str = ""
    notes: str = ""  # speaker notes


class Brief(Part):
    title: str = Field(min_length=3)
    subtitle: str = ""
    purpose: Literal["decision", "general"] = "decision"
    audience: str = ""
    author: str = ""
    period: str = ""
    accent: str = ""
    pages: list[Page] = Field(min_length=1, max_length=MAX_PAGES)

    @field_validator("accent")
    @classmethod
    def color(cls, v):
        v = v.lstrip("#").upper()
        return v if len(v) == 6 and all(c in "0123456789ABCDEF" for c in v) else ""


def _where(loc: tuple) -> str:
    out = ""
    for part in loc:
        out += f" {part + 1}" if isinstance(part, int) else ("" if not out else ", ") + str(part)
    return out


def _chart_issues(c: Chart) -> list[str]:
    out = []
    if c.type == "scatter":
        for s in c.series:
            if len(s.values) != len(c.x):
                out.append(f"series '{s.name}' has {len(s.values)} values for {len(c.x)} x values")
        return out
    if len(c.labels) < 2:
        out.append("needs at least 2 labels; show a single figure on a kpis page")
    if len(set(c.labels)) != len(c.labels):
        out.append("has repeated labels")
    for s in c.series:
        if len(s.values) != len(c.labels):
            out.append(f"series '{s.name}' has {len(s.values)} values for {len(c.labels)} labels")
    most = {"bar": 14, "column": 24, "stacked": 16, "share": 12, "waterfall": 12, "doughnut": 6}.get(c.type, 60)
    if len(c.labels) > most:
        out.append(f"has {len(c.labels)} categories; show the top {most - 1} and add the rest up as 'Others'")
    if len(c.series) > 5:
        out.append("has more than 5 series; keep the ones that make the point")
    if c.type in {"waterfall", "doughnut"} and len(c.series) != 1:
        out.append(f"a {c.type} chart takes one series")
    if c.type in {"stacked", "share"} and len(c.series) < 2:
        out.append(f"a {c.type} chart splits each bar into parts, so it needs one series per part (labels are the bars, such as years); for one figure per label use column or bar")
    if c.type in {"doughnut", "share", "stacked"} and any((v or 0) < 0 for s in c.series for v in s.values):
        out.append(f"a {c.type} chart can't show negative values")
    for name in (*c.highlight, *c.totals):
        if name not in c.labels and name not in [s.name for s in c.series]:
            out.append(f"'{name}' in highlight or totals isn't one of its labels")
    return out


def issues(brief: Brief) -> list[str]:
    """What would make this brief wrong or thin, in words the agent can act on."""
    out = []
    for n, p in enumerate(brief.pages, 1):
        at = f"Page {n} ({p.kind})"
        need = NEEDS[p.kind]
        if not getattr(p, need):
            out.append(f"{at} needs {need}.")
        for field, most in MOST.items():
            if len(getattr(p, field)) > most:
                out.append(f"{at} has {len(getattr(p, field))} {field}; {most} is the most that reads well. Merge or split the page.")
        for i, c in enumerate(p.charts, 1):
            out += [f"{at}, chart {i} {text}." for text in _chart_issues(c)]
        if p.table:
            wide = len(p.table.columns)
            for i, row in enumerate(p.table.rows, 1):
                if len(row) != wide:
                    out.append(f"{at}: table row {i} has {len(row)} cells for {wide} columns.")
        if p.kind == "roadmap":
            if not 2 <= len(p.periods) <= 12:
                out.append(f"{at} needs 2 to 12 periods.")
            elif any(s.end < s.start or s.end > len(p.periods) for t in p.tracks for s in t.steps):
                out.append(f"{at}: each step's start and end are period numbers from 1 to {len(p.periods)}, end not before start.")
        if p.kind == "matrix" and p.quadrants and len(p.quadrants) != 4:
            out.append(f"{at}: name all 4 quadrants (top-left, top-right, bottom-left, bottom-right) or none.")
        if p.kind in EVIDENCE and brief.purpose == "decision" and not p.source:
            out.append(f"{at} needs a source line: where the data is from and its period.")
        if p.kind in EVIDENCE and brief.purpose == "decision" and not (p.insights or p.so_what):
            out.append(f"{at} shows data without saying what it means: add insights or so_what.")
    titles = [p.title.strip().lower() for p in brief.pages]
    for n, t in enumerate(titles, 1):
        if t in titles[: n - 1]:
            out.append(f"Pages {titles.index(t) + 1} and {n} have the same title. Drop or merge one.")
    if brief.purpose == "decision":
        kinds = [p.kind for p in brief.pages]
        if "summary" not in kinds[:2]:
            out.append("Start with a summary page that gives the answer first.")
        if sum(k in EVIDENCE for k in kinds) < 2:
            out.append("Needs at least 2 pages of evidence (kpis, chart or table) from the data.")
        if "chart" not in kinds:
            out.append("Needs at least one chart of the figures that carry the argument.")
        for kind in ("recommendations", "risks"):
            if kind not in kinds:
                out.append(f"Needs a {kind} page.")
    return out


def load(raw: Any) -> Brief:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise BriefError([f"The brief isn't valid JSON: {str(exc)[:120]}"]) from exc
    try:
        brief = Brief.model_validate(raw)
    except ValidationError as exc:
        raise BriefError([f"{_where(e['loc'])}: {e['msg']}"[:200] for e in exc.errors()[:12]]) from exc
    found = issues(brief)
    if found:
        raise BriefError(found[:14])
    return brief


def sites(source: str) -> str:
    """A source line for print: a web address becomes its site, so the line stays readable."""
    return re.sub(r"https?://(?:www\.)?([^/\s;,)]+)[^\s;,)]*", r"\1", source)


def words(brief: Brief) -> str:
    """All of its text and chart figures, one line each, to check the figures against the data."""
    lines: list[str] = []

    def walk(value: Any, chart: Chart | None = None) -> None:
        if isinstance(value, Chart):
            lines.append(value.title)
            for s in value.series:
                lines.extend(value.fmt(v) for v in s.values if v is not None)
        elif isinstance(value, BaseModel):
            for name in type(value).model_fields:
                walk(getattr(value, name))
        elif isinstance(value, list):
            for item in value:
                walk(item)
        elif isinstance(value, str) and value:
            lines.append(value)

    walk(brief)
    return "\n".join(lines)
