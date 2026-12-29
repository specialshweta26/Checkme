"""What a chart shows, worked out once for the deck and the report: colours, axis, labels, waterfall steps."""

from __future__ import annotations

import math
from dataclasses import dataclass

from app.reports import theme
from app.reports.brief import Chart
from app.reports.measure import width


def nice(low: float, high: float, ticks: int = 5) -> tuple[float, float, float]:
    """(from, to, step) with round numbers."""
    if high == low:
        high = low + (abs(low) or 1)
    raw = (high - low) / ticks
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw * 0.999)
    return math.floor(low / step + 1e-9) * step, math.ceil(high / step - 1e-9) * step, step


@dataclass
class Bar:
    """One waterfall column: from ``start`` to ``end``."""

    start: float
    end: float
    total: bool


def waterfall(chart: Chart) -> list[Bar]:
    out, running = [], 0.0
    for label, value in zip(chart.labels, chart.series[0].values, strict=True):
        v = value or 0.0
        if label in chart.totals:
            out.append(Bar(0.0, v, True))
            running = v
        else:
            out.append(Bar(running, running + v, False))
            running += v
    return out


def values(chart: Chart) -> list[float]:
    return [v for s in chart.series for v in s.values if v is not None]


def span(chart: Chart) -> tuple[float, float, float]:
    """The value axis. Bars and areas start at zero; a line may not, when its values sit far from it."""
    if chart.type == "share":
        return 0, 100, 25
    if chart.type == "waterfall":
        got = [x for b in waterfall(chart) for x in (b.start, b.end)]
    elif chart.type == "stacked":
        got = [sum(s.values[i] or 0 for s in chart.series) for i in range(len(chart.labels))]
    else:
        got = values(chart)
    if chart.reference:
        got = [*got, chart.reference.value]
    low, high = min(got or [0]), max(got or [1])
    if chart.type not in {"line", "scatter"} or (low >= 0 and low < 0.5 * high) or low < 0 < high:
        low, high = min(low, 0), max(high, 0)
    return nice(low, high)


def shares(chart: Chart) -> list[list[float]]:
    """Each series as a percentage of its column."""
    totals = [sum(s.values[i] or 0 for s in chart.series) or 1 for i in range(len(chart.labels))]
    return [[(v or 0) / totals[i] * 100 for i, v in enumerate(s.values)] for s in chart.series]


def tick_decimals(step: float) -> int:
    return next((d for d in range(4) if abs(step * 10**d - round(step * 10**d)) < 1e-6), 3)


def tick(chart: Chart, value: float, step: float) -> str:
    if chart.type == "share":
        return f"{value:.0f}%"
    sign = "−" if value < 0 else ""
    return f"{sign}{chart.prefix}{abs(value):,.{tick_decimals(step)}f}{chart.suffix}"


def point_colors(chart: Chart, accent: str = "") -> list[str]:
    """One colour per label, for a chart with a single series."""
    first = theme.series_colors(accent)[0]
    if chart.type == "waterfall":
        return [theme.INK if b.total else theme.TONE["good"] if b.end >= b.start else theme.TONE["bad"] for b in waterfall(chart)]
    if chart.type == "doughnut":
        ramp = [*theme.series_colors(accent), "7A8698"]
        if chart.highlight:
            grays = iter([theme.REST, "CDD5DF", "98A5B7", "DDE3EA", "8593A7", "E6EAF0"])
            return [first if name in chart.highlight else next(grays) for name in chart.labels]
        return ramp[: len(chart.labels)]
    if chart.highlight:
        return [first if name in chart.highlight else theme.REST for name in chart.labels]
    return [first] * len(chart.labels)


def series_colors(chart: Chart, accent: str = "") -> list[str]:
    names = [s.name for s in chart.series]
    colors = theme.series_colors(accent)
    if any(n in chart.highlight for n in names):
        grays = iter([theme.REST, "8593A7", "CDD5DF", "98A5B7", "DDE3EA"])
        return [colors[0] if n in chart.highlight else next(grays) for n in names]
    return colors[: len(names)]


def legend(chart: Chart, accent: str = "") -> list[tuple[str, str]]:
    if chart.type == "waterfall":
        tones = [("Increase", theme.TONE["good"]), ("Decrease", theme.TONE["bad"])]
        return tones
    if chart.type == "doughnut" or len(chart.series) < 2:
        return []
    return list(zip([s.name for s in chart.series], series_colors(chart, accent), strict=True))


def labelled(chart: Chart, wide: float) -> bool:
    """Every value is written on the chart (``wide`` inches across), so it needs no value axis."""
    if chart.type in {"waterfall", "share", "doughnut", "stacked"}:
        return True
    if chart.type == "bar":
        return len(chart.labels) * len(chart.series) <= 28
    if chart.type != "column":
        return False
    slot, many = wide / len(chart.labels), len(chart.series)
    return max(width(chart.fmt(v), 10.5, True) for v in values(chart)) <= (min(slot * 0.7, 0.95) / many if many > 1 else slot * 0.95)


def reference_words(chart: Chart) -> str:
    r = chart.reference
    return f"{r.label} {chart.fmt(r.value)}".strip() if r else ""


def dips(chart: Chart, series: int, i: int) -> bool:
    """The line turns up again here, so a label reads better below it."""
    vals = chart.series[series].values
    near = [vals[k] for k in (i - 1, i + 1) if 0 <= k < len(vals) and vals[k] is not None]
    low, high, _ = span(chart)
    return len(near) == 2 and all(v > vals[i] for v in near) and vals[i] - low > (high - low) * 0.12


def line_labels(chart: Chart) -> dict[int, list[int]]:
    """Series number -> the points whose value is written: the last, plus the first or highlighted ones of a lone line."""
    out: dict[int, list[int]] = {}
    low, high, _ = span(chart)
    taken: list[float] = []
    for n, s in enumerate(chart.series):
        known = [i for i, v in enumerate(s.values) if v is not None]
        if not known:
            continue
        picks = set()
        last = s.values[known[-1]]
        if all(abs(last - t) > (high - low) * 0.07 for t in taken):
            picks.add(known[-1])
            taken.append(last)
        if len(chart.series) == 1:
            picks |= {known[0]} | {i for i in known if chart.labels[i] in chart.highlight}
        out[n] = sorted(picks)
    return out
