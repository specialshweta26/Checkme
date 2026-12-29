"""Self-contained analytics HTML: charts plus sortable, filterable tables."""

from __future__ import annotations

import json
import re
from html import escape
from typing import Any

from connector_core import BinaryResult, ToolError


def _as_list(value: Any) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return [value]
        return parsed if isinstance(parsed, list) else [parsed]
    return []


def _as_dict(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip().startswith("{"):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").replace(",", "").replace("₹", "").replace("%", "").strip()
    if not text:
        return None
    token = text.split()[0]
    try:
        return float(token)
    except ValueError:
        return None


def _looks_date(label: str) -> bool:
    return bool(re.search(r"\d{4}|\d{1,2}[-/]\d{1,2}|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec", label, re.I))


def _auto_charts(tables: list[dict]) -> list[dict]:
    charts: list[dict] = []
    for table in tables[:3]:
        columns = [str(c) for c in (table.get("columns") or [])]
        rows = table.get("rows") or []
        if len(columns) < 2 or len(rows) < 2:
            continue
        numeric_cols = []
        for idx, col in enumerate(columns[1:], start=1):
            values = [_num(row[idx] if idx < len(row) else None) for row in rows]
            if sum(v is not None for v in values) >= max(2, len(rows) // 2):
                numeric_cols.append((col, [0.0 if v is None else v for v in values]))
        if not numeric_cols:
            continue
        labels = [str(row[0] if row else "") for row in rows]
        dateish = sum(_looks_date(label) for label in labels) >= max(2, len(labels) // 2)
        kind = "line" if dateish else "bar"
        if len(numeric_cols) == 1 and not dateish:
            total = sum(numeric_cols[0][1]) or 1
            shares = [v / total for v in numeric_cols[0][1]]
            if 0.85 <= sum(shares) <= 1.15 and len(labels) <= 12:
                kind = "pie"
        charts.append(
            {
                "title": table.get("title") or columns[0],
                "type": kind,
                "labels": labels,
                "series": [{"name": name, "values": values} for name, values in numeric_cols[:4]],
            }
        )
    return charts


def _coerce(args: dict) -> dict:
    tables = []
    for raw in _as_list(args.get("tables")):
        item = _as_dict(raw) if not isinstance(raw, dict) else raw
        columns = [str(c) for c in (item.get("columns") or item.get("headers") or [])]
        rows = []
        for row in item.get("rows") or []:
            if isinstance(row, dict):
                rows.append([row.get(col, "") for col in columns] if columns else list(row.values()))
            else:
                rows.append(list(row) if isinstance(row, (list, tuple)) else [row])
        if columns:
            tables.append({"title": str(item.get("title") or "Table"), "columns": columns, "rows": rows})
    charts = []
    for raw in _as_list(args.get("charts")):
        item = _as_dict(raw) if not isinstance(raw, dict) else raw
        labels = [str(x) for x in (item.get("labels") or [])]
        series = []
        for serie in item.get("series") or []:
            row = _as_dict(serie) if not isinstance(serie, dict) else serie
            values = [_num(v) or 0.0 for v in (row.get("values") or [])]
            series.append({"name": str(row.get("name") or "Series"), "values": values})
        if not series and item.get("values"):
            series = [{"name": str(item.get("name") or "Value"), "values": [_num(v) or 0.0 for v in item.get("values")]}]
        kind = str(item.get("type") or item.get("kind") or "bar").lower()
        if kind not in {"line", "bar", "pie"}:
            kind = "bar"
        if labels and series:
            charts.append({"title": str(item.get("title") or "Chart"), "type": kind, "labels": labels, "series": series})
    if not charts:
        charts = _auto_charts(tables)
    findings = args.get("findings") or []
    actions = args.get("actions") or []
    if isinstance(findings, str):
        findings = [line.strip() for line in findings.split("\n") if line.strip()]
    if isinstance(actions, str):
        actions = [line.strip() for line in actions.split("\n") if line.strip()]
    return {
        "title": str(args.get("title") or "Analytics report"),
        "period": str(args.get("period") or ""),
        "summary": str(args.get("summary") or ""),
        "source": str(args.get("source") or ""),
        "findings": [str(x) for x in _as_list(findings) or findings],
        "actions": [str(x) for x in _as_list(actions) or actions],
        "tables": tables,
        "charts": charts,
    }


def _draw(chart: dict, wide: int, tall: int) -> str:
    """The chart as a labelled picture, by the same code as the business reports."""
    from app.reports.brief import Chart
    from app.reports.document import chart_svg
    from app.reports.figures import legend

    n = min(len(chart["labels"]), *(len(s["values"]) for s in chart["series"]))
    series = [{"name": s["name"], "values": s["values"][:n]} for s in chart["series"]]
    values = [v for s in series for v in s["values"]]
    kind = "line" if chart["type"] == "line" else "column" if n <= 12 else "bar"
    if chart["type"] == "pie" and n <= 6 and len(series) == 1 and min(values, default=0) >= 0 and sum(values) > 0:
        kind = "doughnut"
    made = Chart(type=kind, title=chart["title"], labels=chart["labels"][:n], series=series, decimals=0 if all(v == int(v) for v in values) else 2)
    keys = "".join(f"<span style='margin-right:14px;color:#5b6779;font-size:13px'><i style='display:inline-block;width:11px;height:11px;margin-right:6px;background:#{color}'></i>{escape(name)}</span>" for name, color in legend(made))
    return f"<div>{keys}</div>{chart_svg(made, wide, tall)}"


def build_html(spec: dict) -> str:
    payload = json.dumps({"tables": spec["tables"]}, ensure_ascii=False).replace("<", "\\u003c")
    findings = "".join(f"<li>{escape(item)}</li>" for item in spec["findings"])
    actions = "".join(f"<li>{escape(item)}</li>" for item in spec["actions"])
    table_blocks = []
    for idx, table in enumerate(spec["tables"]):
        heads = "".join(f"<th data-col='{i}'>{escape(col)}</th>" for i, col in enumerate(table["columns"]))
        table_blocks.append(
            f"<section class='block' data-table='{idx}'>"
            f"<div class='toolbar'><h2>{escape(table['title'])}</h2>"
            f"<input type='search' placeholder='Filter table…' data-filter='{idx}'></div>"
            f"<div class='table-wrap'><table><thead><tr>{heads}</tr></thead><tbody></tbody></table></div>"
            f"</section>"
        )
    chart_blocks = []
    for chart in spec["charts"]:
        chart_blocks.append(
            f"<section class='block'><h2>{escape(chart['title'])}</h2>"
            f"<div class='wide'>{_draw(chart, 860, 320)}</div><div class='narrow'>{_draw(chart, 340, 270)}</div></section>"
        )
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(spec["title"])}</title>
<style>
body {{ font: 15px/1.5 ui-sans-serif, system-ui, sans-serif; margin: 0; background: #f5f7fb; color: #111827; }}
main {{ max-width: 1100px; margin: 0 auto; padding: 28px 20px 48px; }}
h1 {{ margin: 0 0 6px; font-size: 28px; }}
.period, .source {{ color: #64748b; margin: 0 0 8px; }}
.summary {{ background: #fff; border: 1px solid #e5e7eb; border-radius: 14px; padding: 16px 18px; }}
.grid {{ display: grid; gap: 16px; margin-top: 16px; }}
.block {{ background: #fff; border: 1px solid #e5e7eb; border-radius: 14px; padding: 16px; overflow: auto; }}
.toolbar {{ display: flex; gap: 12px; align-items: center; justify-content: space-between; margin-bottom: 10px; }}
.toolbar h2, .block h2 {{ margin: 0 0 10px; font-size: 16px; }}
input[type=search] {{ border: 1px solid #e5e7eb; border-radius: 8px; padding: 8px 10px; min-width: 200px; }}
table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
th, td {{ padding: 8px 10px; border-bottom: 1px solid #eef2f7; text-align: left; white-space: nowrap; }}
th {{ cursor: pointer; background: #f8faff; position: sticky; top: 0; }}
th.sort-asc::after {{ content: " \\25B2"; font-size: 10px; }}
th.sort-desc::after {{ content: " \\25BC"; font-size: 10px; }}
tr:nth-child(even) {{ background: #f8faff; }}
tr.hide {{ display: none; }}
svg {{ display: block; width: 100%; height: auto; }}
.narrow {{ display: none; }}
@media (max-width: 680px) {{ .wide {{ display: none; }} .narrow {{ display: block; }} }}
</style></head>
<body><main>
<h1>{escape(spec["title"])}</h1>
<p class="period">{escape(spec["period"])}</p>
{f'<p class="source">Source: {escape(spec["source"])}</p>' if spec["source"] else ""}
{f'<div class="summary">{escape(spec["summary"])}</div>' if spec["summary"] else ""}
<div class="grid">{"".join(chart_blocks)}</div>
<div class="grid">{"".join(table_blocks)}</div>
{f'<section class="block"><h2>Findings</h2><ul>{findings}</ul></section>' if findings else ""}
{f'<section class="block"><h2>Recommended actions</h2><ul>{actions}</ul></section>' if actions else ""}
<script>
const DATA = {payload};
function num(v) {{
  const n = Number(String(v).replace(/[^0-9.+-]/g, ""));
  return Number.isFinite(n) ? n : String(v).toLowerCase();
}}
DATA.tables.forEach((table, ti) => {{
  const root = document.querySelector("[data-table='" + ti + "']");
  if (!root) return;
  const tbody = root.querySelector("tbody");
  const state = {{ col: 0, dir: 1, q: "" }};
  function render() {{
    const q = state.q.toLowerCase();
    const rows = table.rows.slice().sort((a, b) => {{
      const av = num(a[state.col]), bv = num(b[state.col]);
      if (av < bv) return -state.dir; if (av > bv) return state.dir; return 0;
    }});
    tbody.innerHTML = rows.map(row => {{
      const hide = q && !row.join(" ").toLowerCase().includes(q);
      return "<tr class='" + (hide ? "hide" : "") + "'>" + row.map(c => "<td>" + String(c ?? "") + "</td>").join("") + "</tr>";
    }}).join("");
  }}
  root.querySelectorAll("th").forEach(th => th.addEventListener("click", () => {{
    const col = Number(th.getAttribute("data-col"));
    state.dir = state.col === col ? -state.dir : 1;
    state.col = col;
    root.querySelectorAll("th").forEach(x => x.classList.remove("sort-asc", "sort-desc"));
    th.classList.add(state.dir === 1 ? "sort-asc" : "sort-desc");
    render();
  }}));
  const filter = root.querySelector("[data-filter]");
  if (filter) filter.addEventListener("input", e => {{ state.q = e.target.value; render(); }});
  render();
}});
</script></main></body></html>"""


def render_report(args: dict) -> BinaryResult:
    spec = _coerce(args or {})
    if not spec["tables"] and not spec["charts"]:
        raise ToolError("write_analytics_report needs tables or charts from the fetched data.")
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", spec["title"])[:80] or "analytics-report"
    html = build_html(spec)
    return BinaryResult(filename=f"{slug}.html", content_type="text/html", data=html.encode("utf-8"))
