"""A brief as a report: one HTML page that reads well on a phone, a laptop and paper, with charts drawn as SVG.
The PDF is made from the same page."""

from __future__ import annotations

import asyncio
import logging
import math
import sys
import re
from html import escape

from app.reports import figures, theme
from app.reports.brief import Brief, Chart, Page, Point, Table, sites
from app.reports.deck import numeric_columns
from app.reports.measure import width

log = logging.getLogger(__name__)
PX = 96  # measure works in inches at 72 points; SVG units here are CSS pixels


def _w(text: str, px: float, bold: bool = False) -> float:
    return width(text, px * 0.75, bold) * PX


def _wrap(text: str, px: float, wide: float, most: int = 3) -> list[str]:
    out, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if line and _w(trial, px) > wide:
            out.append(line)
            line = word
        else:
            line = trial
    out.append(line)
    if len(out) > most:
        out = [*out[: most - 1], out[most - 1].rstrip(",.") + "…"]
    return out


def _t(x, y, text, size=12, color=theme.MUTED, anchor="middle", bold=False) -> str:
    weight = ' font-weight="700"' if bold else ""
    return f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="#{color}" text-anchor="{anchor}"{weight}>{escape(text)}</text>'


def _rect(x, y, w, h, color, tip="") -> str:
    inner = f"<title>{escape(tip)}</title>" if tip else ""
    return f'<rect x="{x:.1f}" y="{y:.1f}" width="{max(0, w):.1f}" height="{max(0, h):.1f}" fill="#{color}">{inner}</rect>'


def _line(x1, y1, x2, y2, color=theme.GRID, weight=1, dash="") -> str:
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="#{color}" stroke-width="{weight}"{d}/>'


def chart_svg(c: Chart, w: float, h: float, accent: str = "") -> str:
    if c.type == "column":  # long names need rows, not columns
        slot = (w - 20) / max(1, len(c.labels)) - 6
        if len(c.labels) <= 14 and any(_w(word, 12) > slot for name in c.labels for word in name.split()):
            c = c.model_copy(update={"type": "bar"})
    if c.type == "bar":
        h = max(h * 0.5, 20 + len(c.labels) * max(34, 20 * len(c.series) + 12))
    draw = {"bar": _bars, "doughnut": _ring, "scatter": _dots}.get(c.type, _upright)
    said = f"{c.title}: " + "; ".join(f"{s.name} " + ", ".join(f"{n} {c.fmt(v)}" for n, v in zip(c.labels, s.values, strict=False)) for s in c.series)
    return (f'<svg viewBox="0 0 {w:.0f} {h:.0f}" role="img" aria-label="{escape(said[:900])}" font-family="{theme.BODY}, Helvetica, sans-serif">'
            + draw(c, w, h, accent) + "</svg>")  # fmt: skip


def _upright(c: Chart, w: float, h: float, accent: str) -> str:
    low, high, step = figures.span(c)
    shown = figures.labelled(c, (w - 12) / PX)
    steps = figures.waterfall(c) if c.type == "waterfall" else []
    totals = [sum(s.values[i] or 0 for s in c.series) for i in range(len(c.labels))]
    line = c.type in {"line", "area"}
    top, left, right = 24.0, 6.0, 6.0
    if shown and c.type != "share":
        peak = max(max(b.start, b.end) for b in steps) if steps else max(totals) if c.type == "stacked" else max(figures.values(c))
        foot = min(min(b.start, b.end) for b in steps) if steps else 0 if c.type == "stacked" else min(figures.values(c))
        mark = c.reference.value if c.reference else 0
        high, low = max(peak, mark, 0), min(foot, mark, 0)
        if low < 0:
            low -= (high - low) * 0.08
    if not shown:
        ticks = [low + i * step for i in range(round((high - low) / step) + 1)]
        left = max(_w(figures.tick(c, v, step), 11) for v in ticks) + 12
    if line:
        right = max((_w(c.fmt(s.values[-1]), 12, True) for s in c.series if s.values[-1] is not None), default=0) + 16
    elif c.reference and c.type != "share":
        right = _w(figures.reference_words(c), 11, True) + 12
    n = len(c.labels)
    slot = (w - left - right) / n
    every = 1
    if n > 6:
        widest = max(_w(name, 11) for name in c.labels) + 10
        while slot * every < widest and every < n:
            every += 1
    names = [_wrap(name, 11, slot * every - 4) for name in c.labels]
    tall = 14 * max(len(x) for i, x in enumerate(names) if i % every == 0) + 8
    plot = h - top - tall
    colors = figures.series_colors(c, accent)

    def y(v: float) -> float:
        return top + plot * (1 - (v - low) / ((high - low) or 1))

    def mid(i: int) -> float:
        return left + slot * (i + 0.5)

    out = []
    if not shown:
        for v in ticks:
            out += [_line(left, y(v), w - right, y(v)), _t(left - 8, y(v) + 4, figures.tick(c, v, step), 11, anchor="end")]
    thick = min(slot * 0.7, 64)
    if steps:
        for i, (b, color) in enumerate(zip(steps, figures.point_colors(c, accent), strict=True)):
            up, down = y(max(b.start, b.end)), y(min(b.start, b.end))
            said = c.fmt(b.end) if b.total else ("+" if b.end > b.start else "") + c.fmt(b.end - b.start)
            out.append(_rect(mid(i) - thick / 2, up, thick, max(2, down - up), color, f"{c.labels[i]}: {said}"))
            under = max(b.start, b.end) <= 0
            out.append(_t(mid(i), down + 14 if under else up - 6, said, 12, theme.TEXT, bold=True))
            if i + 1 < n:
                out.append(_line(mid(i) + thick / 2, y(b.end), mid(i + 1) - thick / 2, y(b.end), "9AA6B6"))
    elif c.type in {"stacked", "share"}:
        pct = figures.shares(c)
        for i in range(n):
            base = 0.0
            for k, s in enumerate(c.series):
                v = pct[k][i] if c.type == "share" else s.values[i] or 0
                said = f"{pct[k][i]:.0f}%" if c.type == "share" else c.fmt(s.values[i])
                a, b = y(base + v), y(base)
                out.append(_rect(mid(i) - thick / 2, a + 1, thick, b - a - 1, colors[k], f"{c.labels[i]}, {s.name}: {said}"))
                if b - a > 17 and _w(said, 11, True) < thick - 4:
                    out.append(_t(mid(i), (a + b) / 2 + 4, said, 11, theme.TEXT if theme.light(colors[k]) else theme.WHITE, bold=True))
                base += v
            if c.type == "stacked":
                out.append(_t(mid(i), y(base) - 6, c.fmt(totals[i]), 12, theme.TEXT, bold=True))
    elif line:
        picks = figures.line_labels(c)
        for k, s in enumerate(c.series):
            runs, run = [], []
            for i, v in enumerate(s.values):
                if v is None:
                    runs, run = [*runs, run], []
                else:
                    run.append((mid(i), y(v)))
            for pts in [r for r in [*runs, run] if r]:
                path = "M" + " L".join(f"{a:.1f},{b:.1f}" for a, b in pts)
                if c.type == "area":
                    out.append(f'<path d="{path} L{pts[-1][0]:.1f},{y(max(low, 0)):.1f} L{pts[0][0]:.1f},{y(max(low, 0)):.1f} Z" fill="#{theme.mix(colors[k], 0.18)}"/>')
                out.append(f'<path d="{path}" fill="none" stroke="#{colors[k]}" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round"/>')
            for i in picks.get(k, []):
                last = i == n - 1
                out.append(f'<circle cx="{mid(i):.1f}" cy="{y(s.values[i]):.1f}" r="4.5" fill="#{colors[k]}" stroke="#fff" stroke-width="2"/>')
                out.append(_t(mid(i) + (9 if last else 0), y(s.values[i]) + (4 if last else 20 if figures.dips(c, k, i) else -10), c.fmt(s.values[i]), 12, theme.TEXT, "start" if last else "middle", True))
            for i, v in enumerate(s.values):  # a target to hover or tap
                if v is not None:
                    said = f"{c.labels[i]}{', ' + s.name if s.name else ''}: {c.fmt(v)}"
                    out.append(f'<circle cx="{mid(i):.1f}" cy="{y(v):.1f}" r="11" fill="#fff" fill-opacity="0"><title>{escape(said)}</title></circle>')
    else:
        points = figures.point_colors(c, accent)
        each = thick / len(c.series)
        for i in range(n):
            for k, s in enumerate(c.series):
                v = s.values[i]
                if v is None:
                    continue
                color = points[i] if len(c.series) == 1 else colors[k]
                x = mid(i) - thick / 2 + k * each
                a, b = y(max(v, 0)), y(min(v, 0))
                out.append(_rect(x + (1 if k else 0), a, each - (1 if k else 0), max(1, b - a), color, f"{c.labels[i]}{', ' + s.name if s.name else ''}: {c.fmt(v)}"))
                if shown:
                    clash = c.reference and abs(y(c.reference.value) - (a - 11)) < 11 and b - a > 24 and v > 0
                    out.append(_t(x + each / 2, a + 15 if clash else a - 6 if v >= 0 else b + 14, c.fmt(v), 12 if len(c.series) == 1 else 11,
                                  (theme.TEXT if theme.light(color) else theme.WHITE) if clash else theme.TEXT, bold=True))  # fmt: skip
    out.append(_line(left, y(max(low, 0) if low >= 0 or high <= 0 else 0), w - right, y(max(low, 0) if low >= 0 or high <= 0 else 0), "9AA6B6"))
    for i, rows in enumerate(names):
        if i % every == 0:
            out += [_t(mid(i), h - tall + 16 + 14 * k, row, 11) for k, row in enumerate(rows)]
    if c.reference and c.type != "share":
        at = y(c.reference.value)
        said = figures.reference_words(c)
        out += [_line(left, at, w - right, at, theme.MUTED, 1.5, "6 4"), _t(left + 4 if line else w - right + 6, at - 6 if line else at + 4, said, 11, bold=True, anchor="start")]
    return "".join(out)


def _bars(c: Chart, w: float, h: float, accent: str) -> str:
    names_w = min(w * 0.36, max(_w(n, 12) for n in c.labels) + 14)
    got = figures.values(c)
    high, low = max(*got, c.reference.value if c.reference else 0, 0), min(*got, 0)
    pad = max(_w(c.fmt(v), 12, True) for v in got) + 12
    left, right = names_w + (pad if low < 0 else 0), w - (pad if high > 0 else 4)
    top, foot = 4.0, 22.0 if c.reference else 4.0
    slot = (h - top - foot) / len(c.labels)
    colors, points = figures.series_colors(c, accent), figures.point_colors(c, accent)

    def x(v: float) -> float:
        return left + (right - left) * (v - low) / ((high - low) or 1)

    out = []
    thick = min(slot * 0.7, 30 * len(c.series))
    each = thick / len(c.series)
    for i, name in enumerate(c.labels):
        middle = top + slot * (i + 0.5)
        rows = _wrap(name, 12, names_w - 12, 2)
        out += [_t(names_w - 10, middle + 4 + 14 * (k - (len(rows) - 1) / 2), row, 12, theme.TEXT, "end") for k, row in enumerate(rows)]
        for k, s in enumerate(c.series):
            v = s.values[i]
            if v is None:
                continue
            color = points[i] if len(c.series) == 1 else colors[k]
            y = middle - thick / 2 + k * each
            a, b = x(min(v, 0)), x(max(v, 0))
            said = c.fmt(v)
            out.append(_rect(a, y + (1 if k else 0), max(1, b - a), each - (1 if k else 0), color, f"{name}{', ' + s.name if s.name else ''}: {said}"))
            wide = _w(said, 12, True)
            clash = c.reference and b - 4 < x(c.reference.value) < b + wide + 10 and b - a > wide + 12
            if clash:
                out.append(_t(b - 6, y + each / 2 + 4, said, 12, theme.TEXT if theme.light(color) else theme.WHITE, "end", True))
            else:
                out.append(_t(b + 6 if v >= 0 else a - 6, y + each / 2 + 4, said, 12, theme.TEXT, "start" if v >= 0 else "end", True))
    out.append(_line(x(0), top, x(0), h - foot, "9AA6B6"))
    if c.reference:
        at = x(c.reference.value)
        said = figures.reference_words(c)
        half = _w(said, 11, True) / 2
        out += [_line(at, top, at, h - foot + 4, theme.MUTED, 1.5, "6 4"), _t(min(max(at, half + 2), w - half - 2), h - 6, said, 11, bold=True)]
    return "".join(out)


def _ring(c: Chart, w: float, h: float, accent: str) -> str:
    vals = [v or 0 for v in c.series[0].values]
    total = sum(vals) or 1
    colors = figures.point_colors(c, accent)
    r = min(h / 2 - 6, w * 0.22)
    cx, cy, hole = r + 8, h / 2, r * 0.62
    out, angle = [], -math.pi / 2
    for name, v, color in zip(c.labels, vals, colors, strict=True):
        turn = v / total * 2 * math.pi
        if turn <= 0:
            continue
        end = angle + min(turn, 2 * math.pi - 0.0001)
        big = 1 if turn > math.pi else 0
        p = lambda rad, a: f"{cx + rad * math.cos(a):.2f},{cy + rad * math.sin(a):.2f}"  # noqa: E731
        out.append(f'<path d="M{p(r, angle)} A{r:.1f},{r:.1f} 0 {big} 1 {p(r, end)} L{p(hole, end)} A{hole:.1f},{hole:.1f} 0 {big} 0 {p(hole, angle)} Z" '
                   f'fill="#{color}" stroke="#fff" stroke-width="2"><title>{escape(f"{name}: {c.fmt(v)}, {v / total * 100:.0f}%")}</title></path>')  # fmt: skip
        angle += turn
    left = 2 * r + 34
    blocks = [_wrap(f"{name}  {c.fmt(v)}", 12, w - left - 62, 3) for name, v in zip(c.labels, vals, strict=True)]
    each = min(44, h / len(vals))
    y = cy - each * len(vals) / 2 + each / 2
    for rows, v, color in zip(blocks, vals, colors, strict=True):
        out += [_rect(left, y - 6, 12, 12, color), _t(left + 20, y + 5, f"{v / total * 100:.0f}%", 14, theme.INK, "start", True)]
        out += [_t(left + 60, y + 4 + 14 * (k - (len(rows) - 1) / 2), row, 12, theme.TEXT, "start") for k, row in enumerate(rows)]
        y += each
    return "".join(out)


def _dots(c: Chart, w: float, h: float, accent: str) -> str:
    low, high, step = figures.span(c)
    xl, xh, xs = figures.nice(min(c.x), max(c.x))
    ticks = [low + i * step for i in range(round((high - low) / step) + 1)]
    left = max(_w(figures.tick(c, v, step), 11) for v in ticks) + 12
    top, right, foot = 24.0, 14.0, 44.0

    def x(v: float) -> float:
        return left + (w - left - right) * (v - xl) / ((xh - xl) or 1)

    def y(v: float) -> float:
        return top + (h - top - foot) * (1 - (v - low) / ((high - low) or 1))

    out = [_t(2, 12, c.y_title, 11, anchor="start", bold=True), _t((left + w - right) / 2, h - 6, c.x_title, 11, bold=True)]
    for v in ticks:
        out += [_line(left, y(v), w - right, y(v)), _t(left - 8, y(v) + 4, figures.tick(c, v, step), 11, anchor="end")]
    for i in range(round((xh - xl) / xs) + 1):
        v = xl + i * xs
        out.append(_t(x(v), h - foot + 18, f"{v:,.{figures.tick_decimals(xs)}f}", 11))
    for s, color in zip(c.series, figures.series_colors(c, accent), strict=True):
        for i, (px, v) in enumerate(zip(c.x, s.values, strict=True)):
            if v is None:
                continue
            name = c.labels[i] if i < len(c.labels) else ""
            out.append(f'<circle cx="{x(px):.1f}" cy="{y(v):.1f}" r="5.5" fill="#{color}" stroke="#fff" stroke-width="2"><title>{escape(f"{name or s.name}: {px:g}, {c.fmt(v)}")}</title></circle>')
            if name and (len(c.x) <= 15 or name in c.highlight):
                end = x(px) + 10 + _w(name, 11) > w
                out.append(_t(x(px) + (-10 if end else 10), y(v) + 4, name, 11, theme.TEXT, "end" if end else "start"))
    return "".join(out)


CSS = """
:root{--ink:#0B1F3A;--text:#1F2A3C;--muted:#5B6779;--rule:#D5DBE4;--tint:#F2F5F9;--accent:%ACCENT%;--wash:%WASH%}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:#E9EDF2;color:var(--text);font:16px/1.55 Arial,Helvetica,"Liberation Sans","Noto Sans",sans-serif}
main{max-width:960px;margin:0 auto;background:#fff}
h1,h2{font-family:Georgia,"Noto Serif","Liberation Serif",serif;color:var(--ink);line-height:1.25;margin:0;font-variant-numeric:lining-nums}
.cover{background:var(--ink);color:#fff;padding:64px 56px 40px}
.cover h1{color:#fff;font-size:38px}
.cover i{display:block;width:72px;height:4px;background:var(--accent);margin:22px 0}
.cover p{margin:0;font-size:18px;color:#D3DCEA}
.cover small{display:block;margin-top:36px;font-size:13px;color:#A9B8CE}
section{padding:40px 56px 8px}
section:last-of-type{padding-bottom:48px}
.kick{font-size:12px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--accent);margin:0 0 8px}
h2{font-size:23px;margin-bottom:20px}
h3{font-size:14px;margin:0 0 8px;color:var(--ink)}
.answer{background:var(--wash);padding:16px 20px;font-weight:700;font-size:18px;color:var(--ink);margin:0 0 8px}
.rows>div{display:flex;gap:24px;padding:14px 0;border-bottom:1px solid var(--rule)}
.rows>div:last-child{border-bottom:0}
.rows .fig{flex:0 0 120px;font-size:26px;line-height:1.2;font-weight:700;color:var(--accent)}
.rows .txt{flex:1}
b.head{display:block;color:var(--ink)}
.kpis{display:flex;flex-wrap:wrap;gap:12px;margin-bottom:24px}
.kpi{flex:1 1 140px;background:var(--tint);border-top:4px solid var(--accent);padding:14px 14px 12px}
.kpi span{display:block;font-size:13px;color:var(--muted)}
.kpi strong{display:block;font-size:26px;line-height:1.3;color:var(--ink)}
.kpi em{font-style:normal;font-weight:700;font-size:13px;margin-right:6px}
.kpi small{font-size:13px;color:var(--muted)}
.charts{display:flex;gap:32px;margin-bottom:12px}
.charts figure{flex:1 1 0;min-width:0}
figure{margin:0 0 12px}
svg{display:block;width:100%;height:auto}
.narrow{display:none}
.keys{display:flex;flex-wrap:wrap;gap:4px 16px;font-size:13px;color:var(--muted);margin:0 0 6px}
.keys span i{display:inline-block;width:11px;height:11px;margin-right:6px}
.notes{display:flex;gap:24px;margin:8px 0 14px}
.notes>div{flex:1 1 0;border-top:2px solid var(--accent);padding-top:10px;font-size:15px}
.notes strong{display:block;font-size:22px;line-height:1.25;color:var(--accent)}
.so{background:var(--ink);color:#fff;font-weight:700;padding:13px 18px;margin:12px 0}
.src{font-size:12px;color:var(--muted);margin:8px 0 0}
.wrap{overflow-x:auto;margin-bottom:14px}
table{width:100%;border-collapse:collapse;font-size:14.5px}
th{font-size:13px;color:var(--muted);text-align:left;vertical-align:bottom;border-bottom:2px solid var(--ink);padding:8px 10px}
td{border-bottom:1px solid var(--rule);padding:10px;vertical-align:top}
.n{text-align:right;font-variant-numeric:tabular-nums}
tr.hi td{background:var(--wash);font-weight:700}
tr.sum td{border-top:2px solid var(--ink);font-weight:700}
td small{display:block;font-size:13px;color:var(--muted);margin-top:2px}
td.no{width:34px;font-weight:700;color:var(--accent)}
.pill{display:inline-block;border-radius:12px;padding:2px 11px;font-size:12.5px;font-weight:700}
.branch{display:flex;gap:18px;background:var(--tint);border-left:5px solid var(--accent);padding:13px 16px;margin-bottom:10px;align-items:center}
.branch b{flex:0 0 26%;color:var(--ink)}
.branch strong{flex:0 0 17%;font-size:20px}
.branch ul{flex:1}
ul{margin:0;padding-left:18px}
.root{background:var(--ink);color:#fff;font-weight:700;padding:13px 16px;margin:0 0 10px}
.cards{display:flex;gap:20px;margin-bottom:14px}
.card{flex:1 1 0;background:var(--tint);border-top:4px solid var(--accent);padding:16px 18px;font-size:15px}
.card b{display:block;font-size:17px;color:var(--ink);margin-bottom:6px}
.card p{margin:0 0 8px}
.plan td{border-bottom:1px solid var(--rule);padding:6px 4px;vertical-align:middle}
.plan th{border:0;background:var(--ink);color:#fff;text-align:center}
.plan th:first-child{background:none}
.plan .step{background:var(--wash);border-left:3px solid var(--accent);color:var(--ink);font-size:13px;padding:8px 9px}
.cards,.kpis,.notes,.branch,figure,tr,.so,.answer,.rows>div{break-inside:avoid}
h2,h3,.kick{break-after:avoid}
@media screen and (max-width:680px){
 .cover{padding:40px 20px 28px}.cover h1{font-size:28px}
 section{padding:30px 20px 4px}h2{font-size:20px}
 .charts,.notes,.cards{flex-direction:column;gap:16px}
 .kpi{flex-basis:44%}
 .rows>div{flex-direction:column;gap:2px}.rows .fig{flex:none}
 .branch{flex-direction:column;align-items:flex-start;gap:4px}
 .wide{display:none}.narrow{display:block}
 .stack thead{display:none}.stack tr{display:block;border-bottom:1px solid var(--rule);padding:10px 0}
 .stack td{display:block;border:0;padding:2px 0;width:auto!important}
 .stack td[data-k]::before{content:attr(data-k) ": ";color:var(--muted);font-size:13px}
 .plan{min-width:560px}
}
@page{size:A4;margin:17mm 15mm 18mm;@bottom-right{content:counter(page);font:8.5pt Arial,"Liberation Sans",sans-serif;color:#5B6779}@bottom-left{content:"%FOOT%";font:8.5pt Arial,"Liberation Sans",sans-serif;color:#5B6779}}
@page :first{margin-top:0;}
@media print{
 body{background:#fff;font-size:10.5pt;line-height:1.45}main{max-width:none}
 .cover{margin:0 -15mm;padding:22mm 15mm 12mm;-webkit-print-color-adjust:exact;print-color-adjust:exact}
 *{-webkit-print-color-adjust:exact;print-color-adjust:exact}
 .cover h1{font-size:27pt}.cover p{font-size:13pt}.cover small{margin-top:10mm;font-size:9.5pt}
 section{padding:8mm 0 0;break-inside:avoid}.tight>div{padding:6px 0}section:last-of-type{padding-bottom:0}
 h2{font-size:15.5pt;margin-bottom:4mm}table{font-size:9.5pt}th{font-size:8.5pt}td{padding:6px 7px}
 .answer{font-size:12pt}.rows .fig{font-size:18pt;flex-basis:30mm}.kpi strong{font-size:17pt}.kpi{flex-basis:26mm}.six .kpi{flex-basis:50mm}
 .notes>div,.card{font-size:10pt}.wrap{overflow:visible}
}
"""  # fmt: skip


def _e(text: str) -> str:
    return escape(text or "")


def _source(text: str) -> str:
    """The source line, with each web address as a link that shows only its site."""
    out, at = "", 0
    for m in re.finditer(r"https?://[^\s;,)<>\"']+", text):
        out += f'{_e(text[at:m.start()])}<a href="{_e(m.group())}" rel="noreferrer noopener" target="_blank">{_e(sites(m.group()))}</a>'
        at = m.end()
    return out + _e(text[at:])


def _figure(c: Chart, accent: str, half: bool) -> str:
    keys = "".join(f'<span><i style="background:#{color}"></i>{_e(name)}</span>' for name, color in figures.legend(c, accent))
    wide = chart_svg(c, 350, 250, accent) if half else chart_svg(c, 720, 270, accent)
    return (f'<figure><h3>{_e(c.title)}</h3>{f"<div class=keys>{keys}</div>" if keys else ""}'
            f'<div class="wide">{wide}</div><div class="narrow">{chart_svg(c, 340, 270, accent)}</div></figure>')  # fmt: skip


def _notes(points: list[Point]) -> str:
    cells = "".join(f'<div>{f"<strong>{_e(p.figure)}</strong>" if p.figure else ""}{f"<b class=head>{_e(p.head)}</b>" if p.head else ""}{_e(p.text)}</div>' for p in points)
    return f'<div class="notes">{cells}</div>' if cells else ""


def _table(t: Table) -> str:
    right = numeric_columns(t)
    cls = lambda i: ' class="n"' if i in right else ""  # noqa: E731
    head = "".join(f"<th{cls(i)}>{_e(c)}</th>" for i, c in enumerate(t.columns))
    body = ""
    for r, row in enumerate(t.rows, 1):
        kind = "sum" if t.total_row and r == len(t.rows) else "hi" if r in t.highlight else ""
        body += f'<tr class="{kind}">' + "".join(f"<td{cls(i)}>{_e(v)}</td>" for i, v in enumerate(row)) + "</tr>"
    return f'<div class="wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _listing(columns: list[str], rows: list[list[str]]) -> str:
    """Numbered rows of ready HTML cells; empty columns are left out. Each row stacks on a phone."""
    keep = [i for i in range(len(columns)) if any(r[i] for r in rows)]
    head = "<th></th>" + "".join(f"<th>{_e(columns[i])}</th>" for i in keep)
    body = "".join(
        f'<tr><td class="no">{n}</td>' + "".join(f'<td{f" data-k={chr(34)}{_e(columns[i])}{chr(34)}" if i else ""}>{r[i]}</td>' for i in keep if r[i] or True) + "</tr>"
        for n, r in enumerate(rows, 1)
    )
    return f'<table class="stack"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'


def _pill(level: str) -> str:
    color = theme.LEVEL[level]
    return f'<span class="pill" style="background:#{theme.mix(color, 0.14)};color:#{color}">{level.capitalize()}</span>'


def _matrix(p: Page, w: float, accent: str) -> str:
    h = w * (0.5 if w > 500 else 0.9)
    x0, y0, iw, ih = 26, 4, w - 30, h - 34
    main = theme.series_colors(accent)[0]
    out = []
    for i, name in enumerate(p.quadrants or [""] * 4):
        x, y = x0 + (i % 2) * iw / 2, y0 + (i // 2) * ih / 2
        out += [_rect(x + 1, y + 1, iw / 2 - 2, ih / 2 - 2, theme.mix(main, 0.13) if i == 1 else theme.TINT), _t(x + 12, y + 20, name, 12, main if i == 1 else theme.MUTED, "start", True)]
    lit = any(s.highlight for s in p.items)
    for s in p.items:
        x, y = x0 + 14 + s.x * (iw - 28), y0 + 34 + (1 - s.y) * (ih - 50)
        end = x + 12 + _w(s.name, 12, True) > w
        out += [f'<circle cx="{x:.1f}" cy="{y:.1f}" r="7" fill="#{main if s.highlight or not lit else "7A8698"}" stroke="#fff" stroke-width="2"/>',
                _t(x + (-12 if end else 12), y + 4, s.name, 12, theme.INK, "end" if end else "start", s.highlight)]  # fmt: skip
    out.append(_t(x0 + iw / 2, h - 8, f"{p.x_axis} →", 12, bold=True))
    out.append(f'<g transform="translate(14 {y0 + ih / 2:.1f}) rotate(-90)">{_t(0, 0, f"{p.y_axis} →", 12, bold=True)}</g>')
    return f'<svg viewBox="0 0 {w:.0f} {h:.0f}" role="img" aria-label="{_e(p.title)}" font-family="{theme.BODY}, sans-serif">{"".join(out)}</svg>'


def _body(p: Page, accent: str) -> str:
    if p.kind in {"summary", "appendix"}:
        rows = "".join(f'<div>{f"<div class=fig>{_e(x.figure)}</div>" if x.figure else ""}<div class="txt">{f"<b class=head>{_e(x.head)}</b>" if x.head else ""}{_source(x.text)}</div></div>' for x in p.points)
        return (f'<p class="answer">{_e(p.answer)}</p>' if p.answer else "") + f'<div class="rows{" tight" if p.kind == "appendix" else ""}">{rows}</div>'
    if p.kind in {"kpis", "chart"}:
        cells = "".join(
            f'<div class="kpi" style="border-color:#{theme.TONE[k.tone] if k.tone else theme.series_colors(accent)[0]}"><span>{_e(k.label)}</span><strong>{_e(k.value)}</strong>'
            f'{f"<em style={chr(34)}color:#{theme.TONE[k.tone]}{chr(34)}>{_e(k.delta)}</em>" if k.delta else ""}<small>{_e(k.note)}</small></div>'
            for k in p.kpis
        )
        charts = "".join(_figure(c, accent, len(p.charts) > 1) for c in p.charts)
        return (f'<div class="kpis{" six" if len(p.kpis) == 6 else ""}">{cells}</div>' if cells else "") + (f'<div class="charts">{charts}</div>' if charts else "")
    if p.kind == "table":
        return _table(p.table)
    if p.kind == "drivers":
        out = f'<p class="root">{_e(p.root)}</p>' if p.root else ""
        for b in p.branches:
            color = theme.TONE[b.tone] if b.tone else theme.series_colors(accent)[0]
            items = "".join(f"<li>{_e(i)}</li>" for i in b.items)
            out += f'<div class="branch" style="border-color:#{color}"><b>{_e(b.head)}</b><strong style="color:#{color}">{_e(b.value)}</strong><ul>{items}</ul></div>'
        return out
    if p.kind == "cards":
        return '<div class="cards">' + "".join(f'<div class="card"><b>{_e(c.head)}</b>{f"<p>{_e(c.text)}</p>" if c.text else ""}<ul>{"".join(f"<li>{_e(i)}</li>" for i in c.items)}</ul></div>' for c in p.cards) + "</div>"
    if p.kind == "matrix":
        return f'<figure><div class="wide">{_matrix(p, 720, accent)}</div><div class="narrow">{_matrix(p, 340, accent)}</div></figure>'
    if p.kind == "recommendations":
        return _listing(["Recommendation", "Expected impact", "Owner", "Timing"], [[f"<b class=head>{_e(a.action)}</b>" + (f"<small>{_e(a.why)}</small>" if a.why else ""), _e(a.impact), _e(a.owner or "To be named"), _e(a.timing)] for a in p.actions])
    if p.kind == "risks":
        order = sorted(p.risks, key=lambda r: -theme.SCORE[r.likelihood] * theme.SCORE[r.impact])
        return _listing(["Risk", "Likelihood", "Impact", "What we do about it", "Owner"], [[f"<b class=head>{_e(r.risk)}</b>", _pill(r.likelihood), _pill(r.impact), _e(r.mitigation), _e(r.owner)] for r in order])
    if p.kind == "decisions":
        return _listing(["Decision or next step", "Owner", "By"], [[f"<b class=head>{_e(d.decision)}</b>", _e(d.owner), _e(d.by)] for d in p.decisions])
    # roadmap: a row for each step that overlaps another in its track
    n, body = len(p.periods), ""
    for t in p.tracks:
        lanes: list[list] = []
        for s in sorted(t.steps, key=lambda s: s.start):
            lane = next((x for x in lanes if x[-1].end < s.start), None)
            lanes.append([s]) if lane is None else lane.append(s)
        for k, lane in enumerate(lanes):
            cells, at = "", 1
            for s in lane:
                cells += "<td></td>" * (s.start - at) + f'<td colspan="{s.end - s.start + 1}"><div class="step">{_e(s.name)}</div></td>'
                at = s.end + 1
            body += f"<tr>{f'<td rowspan={len(lanes)}><b class=head>{_e(t.name)}</b></td>' if not k else ''}{cells}{'<td></td>' * (n + 1 - at)}</tr>"
    head = "".join(f'<th style="width:{78 / n:.1f}%">{_e(x)}</th>' for x in p.periods)
    return f'<div class="wrap"><table class="plan"><thead><tr><th></th>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def build(brief: Brief, made: str = "") -> str:
    accent = theme.series_colors(brief.accent)[0]
    line = "  |  ".join(x for x in (brief.period, brief.audience, brief.author, made) if x)
    out, last = [], ""
    for p in brief.pages:
        kick = f'<p class="kick">{_e(p.section)}</p>' if p.section and p.section != last else ""
        last = p.section
        out.append(f"<section>{kick}<h2>{_e(p.title)}</h2>{_body(p, brief.accent)}{_notes(p.insights)}"
                   f'{f"<p class=so>{_e(p.so_what)}</p>" if p.so_what else ""}{f"<p class=src>Source: {_source(p.source)}</p>" if p.source else ""}</section>')  # fmt: skip
    foot = _wrap(brief.title.replace("\\", "").replace('"', "'").replace("<", ""), 11, 520, 1)[0]
    css = CSS.replace("%ACCENT%", f"#{accent}").replace("%WASH%", f"#{theme.mix(accent, 0.1)}").replace("%FOOT%", foot)
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{_e(brief.title)}</title>'
            f'<style>{css}</style></head><body><main><header class="cover"><h1>{_e(brief.title)}</h1><i></i>{f"<p>{_e(brief.subtitle)}</p>" if brief.subtitle else ""}'
            f'<small>{_e(line)}</small></header>{"".join(out)}</main></body></html>')  # fmt: skip


# The PDF maker runs on its own, so its memory goes back when it ends and a stuck page can't hold up the server.
_PDF = """
import sys
from weasyprint import HTML
def none(url, *a, **k): raise ValueError("no outside files")
sys.stdout.buffer.write(HTML(string=sys.stdin.buffer.read().decode(), url_fetcher=none).write_pdf())
"""


async def pdf(html: str, timeout: float = 90) -> bytes | None:
    """The report as a PDF, or None when this server can't make one (the web page still prints to PDF)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-c", _PDF, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
    except OSError:
        return None
    try:
        data, err = await asyncio.wait_for(proc.communicate(html.encode()), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        log.warning("report pdf timed out")
        return None
    if proc.returncode or not data.startswith(b"%PDF"):
        log.warning("report pdf failed: %s", err.decode(errors="replace")[-300:])
        return None
    return data
