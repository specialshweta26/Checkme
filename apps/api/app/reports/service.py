"""Makes the file: checks the brief and its figures, draws it, stores it with the chat (docs/REPORTS.md)."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

from app.reports import brief as briefs
from app.reports import deck, document

log = logging.getLogger(__name__)

PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
FORMATS = {"deck", "report", "both"}

GUIDE = """Make a business-ready slide deck (.pptx) and/or report (PDF and web page) and attach it to the chat. Use it when the user asks for a report, deck, slides, presentation or board paper, or picked one in the message box. Lumio does the design: the grid, type, native charts and spacing. You do the thinking, like a consultant preparing a leadership meeting.

Before calling, do the analysis: get the data (again, and deeper than an earlier answer: more periods, breakdowns, comparisons), find what changed, why, how much it matters, what to do and what could go wrong. Use only figures you read or worked out from data; mark an estimate or assumption as one. Don't reformat an earlier answer.

format: deck, report or both. purpose: decision (needs a summary first, 2 or more evidence pages, a chart, recommendations and risks) or general (training, a plan, a story: any pages). accent: the brand's hex colour if known. period, audience: shown on the cover.
Titles are conclusions, not topics: "Two channels caused 70% of the decline", not "Revenue by channel". Read in order, the titles must tell the whole story. One message per page, two lines at most. Usual deck: 8 to 12 pages; fewer when the question is small. Write in the user's language, plainly and briefly.

pages: a list; each has kind, title, and optional section (small label), so_what (one-sentence conclusion bar), source (where the data is from and its period; required on evidence), insights [{head, text, figure}] (up to 4: what it means, not what it shows), notes (speaker notes). By kind:
- summary: answer (the recommendation in one sentence), points [{figure, head, text}] (3 to 5)
- kpis: kpis [{label, value, delta, tone, note}] (3 to 6; tone good, bad or watch says whether the change is good), optional charts
- chart: charts (1 or 2, see below) with insights
- table: table {columns, rows, highlight: [row numbers], total_row}
- drivers: root (what is explained), branches [{head, value, tone, items}] (a cause tree)
- cards: cards [{head, text, items}] (2 to 4 options or themes, side by side)
- matrix: x_axis, y_axis, quadrants [top-left, top-right, bottom-left, bottom-right], items [{name, x, y, highlight}] with x and y from 0 to 1
- recommendations: actions [{action, why, impact, owner, timing}] (impact in numbers where the data supports it; owner is a role)
- risks: risks [{risk, likelihood, impact, mitigation, owner}] with low, medium or high
- roadmap: periods [names], tracks [{name, steps: [{name, start, end}]}] with start and end as period numbers from 1
- decisions: decisions [{decision, owner, by}]
- appendix: points [{head, text}] (method, scope, limits, assumptions)
A chart: {type, title (what is measured, unit, period), labels, series: [{name, values}], prefix, suffix, decimals, highlight: [labels or series names that make the point], reference: {label, value}}. Types: column or bar (compare; bar for rankings and long names), line (time), stacked (parts and total), share (mix in %), waterfall (what moved a total: start, steps as signed changes, end, with totals: [start and end labels]), doughnut (one split, up to 6 parts), scatter (x: [numbers], x_title, y_title; relation of two measures), area. Values are plain numbers in one readable unit: 6.5 with suffix "M", not 6500000.

If it returns fix, correct those points and call again with the whole brief. When it works, reply with the main conclusion in two or three sentences and say what is attached; don't repeat the pages."""


def _sources(ctx: Any) -> list[dict]:
    return [*(getattr(ctx, "derived", None) or []), *(getattr(ctx, "results", None) or [])]


def untraced(brief: briefs.Brief, ctx: Any) -> list[str]:
    """Figures in the brief that aren't in this turn's data, nor follow from it. Nothing to say without data to check."""
    from app.agent import fact_check

    results = _sources(ctx)
    if not results:
        return []
    results = [*results, {"data": f"{getattr(ctx, 'query', '')}\n{getattr(ctx, 'route_query', '')}"}]
    out: list[str] = []
    text = briefs.words(brief).split("\n")
    for i in range(0, len(text), 40):  # the check reads a limited number of figures at a time
        out += [f for f in fact_check.unverified("\n".join(text[i : i + 40]), results) if f not in out]
    return out


async def create(ctx: Any, title: str, pages: list, format: str = "deck", subtitle: str = "", period: str = "", audience: str = "",
                 purpose: str = "decision", accent: str = "") -> dict:  # fmt: skip
    from app.agent.attachments import store_blob
    from app.agent.office_files import file_name
    from connector_core import BinaryResult

    kind = str(format or "deck").strip().lower()
    kind = kind if kind in FORMATS else "deck"
    tries = ctx.routing["report_tries"] = ctx.routing.get("report_tries", 0) + 1
    try:
        brief = briefs.load({"title": title, "subtitle": subtitle, "period": period, "audience": audience, "purpose": purpose or "decision", "accent": accent, "pages": pages})
    except briefs.BriefError as exc:
        return {"ok": False, "fix": exc.issues, "note": "Nothing was made yet. Correct these and call create_report again with the whole brief."}

    made = _today(ctx)
    files: list[tuple[str, str, bytes]] = []
    fix: list[str] = []
    if kind in {"deck", "both"}:
        data, problems = await asyncio.to_thread(deck.build, brief, made)
        fix += problems
        files.append((file_name(title, "pptx"), PPTX, data))
    try:
        loose = await asyncio.to_thread(untraced, brief, ctx)
    except Exception:  # noqa: BLE001 - an unchecked report is still a report; say it wasn't checked
        log.warning("report figures not checked", exc_info=True)
        loose = []
    if loose and not ctx.routing.get("report_figures_told"):
        ctx.routing["report_figures_told"] = True
        fix.append(
            f"These figures aren't in the data read this turn: {', '.join(loose[:20])}. Correct them. Keep one only if it comes from a "
            "source or calculation you can name: then name it on that page, or call it an estimate."
        )
    if fix and tries < 4:
        return {"ok": False, "fix": fix[:14], "note": "Nothing was attached yet. Correct these and call create_report again with the whole brief."}

    if kind in {"report", "both"}:
        page = await asyncio.to_thread(document.build, brief, made)
        paper = await document.pdf(page)
        if paper:
            files.append((file_name(title, "pdf"), "application/pdf", paper))
        files.append((file_name(title, "html"), "text/html", page.encode()))
    cards = []
    for name, mime, data in files:
        card = await store_blob(ctx.user.id, BinaryResult(filename=name, content_type=mime, data=data))
        ctx.attachments.append(card)
        cards.append({"filename": name, "download_url": card.get("download_url")})
    out: dict[str, Any] = {"ok": True, "files": cards, "pages": len(brief.pages) + (kind != "report")}
    if loose:
        out["tell_the_user"] = f"These figures couldn't be matched to the data read: {', '.join(loose[:8])}. Say where they come from."
    if fix:
        out["layout"] = "Some text is tight; mention nothing unless asked."
    return out


def _today(ctx: Any) -> str:
    from zoneinfo import ZoneInfo

    try:
        now = datetime.now(ZoneInfo(getattr(ctx.user, "timezone", "") or "UTC"))
    except Exception:  # noqa: BLE001 - an unknown zone
        now = datetime.now()
    return f"{now.day} {now:%B %Y}"
