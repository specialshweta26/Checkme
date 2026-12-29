"""A brief as a PowerPoint deck: one grid, native charts and tables people can edit, and text measured to its box."""

from __future__ import annotations

import io
from copy import deepcopy

from lxml import etree
from pptx import Presentation
from pptx.chart.data import CategoryChartData, XyChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_MARKER_STYLE, XL_TICK_LABEL_POSITION, XL_TICK_MARK
from pptx.enum.dml import MSO_LINE
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

from app.reports import figures, theme
from app.reports.brief import Brief, Chart, Page, Point, Table, sites
from app.reports.measure import fit, height, longest, width

W, H = 13.333, 7.5
LEFT, RIGHT = 0.6, 12.733
WIDE = RIGHT - LEFT
TOP, BOTTOM = 1.62, 6.72  # the body
SHAPES = {"rect": MSO_SHAPE.RECTANGLE, "round": MSO_SHAPE.ROUNDED_RECTANGLE, "oval": MSO_SHAPE.OVAL, "chevron": MSO_SHAPE.PENTAGON}
NO_STYLE = "{2D5ABB26-0587-4C30-8999-92F81FD0307C}"


def _rgb(color: str) -> RGBColor:
    return RGBColor.from_string(color)


class Deck:
    def __init__(self, brief: Brief, made: str = ""):
        self.brief = brief
        self.made = made
        self.accent = theme.series_colors(brief.accent)[0]
        self.colors = theme.series_colors(brief.accent)
        self.problems: list[str] = []
        self.prs = Presentation()
        self.prs.slide_width, self.prs.slide_height = Inches(W), Inches(H)
        self._template()
        self.slide = None
        self.number = 0

    # The file's own theme, so slides someone adds later match.
    def _template(self) -> None:
        master = self.prs.slide_master
        layouts = self.prs.slide_layouts
        for layout in [x for x in layouts if x.name not in {"Title Only", "Title Slide"}]:
            layouts.remove(layout)
        part = next(r.target_part for r in master.part.rels.values() if r.reltype.endswith("/theme"))
        root = etree.fromstring(part.blob)
        ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
        for tag, face in (("majorFont", theme.HEAD), ("minorFont", theme.BODY)):
            root.find(f".//a:{tag}/a:latin", ns).set("typeface", face)
        scheme = root.find(".//a:clrScheme", ns)
        for name, color in {"dk2": theme.INK, "lt2": theme.TINT, **{f"accent{i}": c for i, c in enumerate([*self.colors, "7A8698"], 1)}}.items():
            node = scheme.find(f"a:{name}", ns)
            for child in list(node):
                node.remove(child)
            etree.SubElement(node, qn("a:srgbClr")).set("val", color)
        part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        for holder in (master, *layouts):
            for shape in list(holder.placeholders):
                if shape.placeholder_format.type in (1, 3):  # titles
                    shape.left, shape.top, shape.width, shape.height = Inches(LEFT), Inches(0.62), Inches(WIDE), Inches(0.86)
                elif holder is not master:
                    shape._element.getparent().remove(shape._element)
                else:
                    shape.left, shape.width = Inches(LEFT), Inches(WIDE)

    # Drawing.
    def shape(self, kind: str, x, y, w, h, fill: str | None = None, line: str | None = None, radius: float = 0.05):
        s = self.slide.shapes.add_shape(SHAPES[kind], Inches(x), Inches(y), Inches(w), Inches(h))
        self._flat(s)
        if kind == "round":
            s.adjustments[0] = min(0.5, radius / max(0.01, min(w, h)))
        if kind == "chevron":
            s.adjustments[0] = min(0.5, 0.12 / max(0.01, h))
        if fill:
            s.fill.solid()
            s.fill.fore_color.rgb = _rgb(fill)
        else:
            s.fill.background()
        if line:
            s.line.color.rgb = _rgb(line)
            s.line.width = Pt(1)
        else:
            s.line.fill.background()
        return s

    @staticmethod
    def _flat(shape) -> None:
        """No shadow: the default shape style brings one."""
        ref = shape._element.find(f".//{qn('a:effectRef')}")
        if ref is not None:
            ref.set("idx", "0")

    def rule(self, x1, y1, x2, y2, color: str = theme.RULE, weight: float = 0.75, dash: bool = False):
        c = self.slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(x1), Inches(y1), Inches(x2), Inches(y2))
        self._flat(c)
        c.line.color.rgb = _rgb(color)
        c.line.width = Pt(weight)
        if dash:
            c.line.dash_style = MSO_LINE.DASH
        return c

    def _fill(self, frame, runs, size, color, align, anchor, face):
        frame.word_wrap = True
        frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
        frame.vertical_anchor = {"top": MSO_ANCHOR.TOP, "middle": MSO_ANCHOR.MIDDLE, "bottom": MSO_ANCHOR.BOTTOM}[anchor]
        para = frame.paragraphs[0]
        para.alignment = {"left": PP_ALIGN.LEFT, "center": PP_ALIGN.CENTER, "right": PP_ALIGN.RIGHT}[align]
        for text, bold, own in runs:
            run = para.add_run()
            run.text = text
            run.font.size, run.font.bold, run.font.name = Pt(size), bold, face
            run.font.color.rgb = _rgb(own or color)

    def text(self, value, x, y, w, h, size: float = 14, least: float | None = None, bold: bool = False, color: str = theme.TEXT,
             align: str = "left", anchor: str = "top", serif: bool = False, what: str = "") -> float:  # fmt: skip
        """Write ``value`` in the box at the largest size that fits. Returns the size used."""
        runs = value if isinstance(value, list) else [(str(value), bold, "")]
        plain = "".join(r[0] for r in runs)
        if not plain:
            return size
        heavy = sum(len(r[0]) for r in runs if r[1]) > len(plain) / 2
        used, ok = fit(plain, w, h, size, least if least is not None else size, heavy, serif)
        if not ok:
            need = height(plain, used, w, heavy, serif)
            keep = max(10, int(len(plain) * h / need * 0.95))
            self.problems.append(f"Page {self.number - 1}: {what or 'text'} is too long for its space. Shorten \"{plain[:50]}…\" to about {keep} characters.")
        box = self.slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
        self._fill(box.text_frame, runs, used, color, align, anchor, theme.HEAD if serif else theme.BODY)
        return used

    # Pages.
    def new(self, page: Page) -> None:
        layout = next(x for x in self.prs.slide_layouts if x.name == "Title Only")
        self.slide = self.prs.slides.add_slide(layout)
        self.number += 1
        if page.section:
            self.text(page.section.upper(), LEFT, 0.34, WIDE, 0.22, 10, bold=True, color=self.accent, what="section")
        size, ok = fit(page.title, WIDE, 0.86, 24, 20, True, True)
        if not ok:
            self.problems.append(f"Page {self.number - 1}: the title needs more than two lines. Shorten it to about 130 characters: \"{page.title[:60]}…\"")
        self._fill(self.slide.shapes.title.text_frame, [(page.title, True, "")], size, theme.INK, "left", "top", theme.HEAD)
        if page.notes:
            self.slide.notes_slide.notes_text_frame.text = page.notes
        foot = 7.0
        self.rule(LEFT, foot - 0.08, RIGHT, foot - 0.08, theme.RULE, 0.5)
        if page.source:
            self.text(f"Source: {sites(page.source)}", LEFT, foot, WIDE - 1.2, 0.3, 9, 8, color=theme.MUTED, what="source")
        box = self.slide.shapes.add_textbox(Inches(RIGHT - 0.8), Inches(foot), Inches(0.8), Inches(0.2))
        self._fill(box.text_frame, [], 9, theme.MUTED, "right", "top", theme.BODY)
        field = etree.SubElement(box.text_frame.paragraphs[0]._p, qn("a:fld"))
        field.set("id", "{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}")
        field.set("type", "slidenum")
        style = etree.SubElement(field, qn("a:rPr"))
        style.set("lang", "en-US")
        style.set("sz", "900")
        fill = etree.SubElement(etree.SubElement(style, qn("a:solidFill")), qn("a:srgbClr"))
        fill.set("val", theme.MUTED)
        etree.SubElement(field, qn("a:t")).text = str(self.number)

    def cover(self) -> None:
        b = self.brief
        self.slide = self.prs.slides.add_slide(next(x for x in self.prs.slide_layouts if x.name == "Title Slide"))
        self.number += 1
        self.slide.background.fill.solid()
        self.slide.background.fill.fore_color.rgb = _rgb(theme.INK)
        title = self.slide.shapes.title
        size, ok = fit(b.title, 10.4, 2.1, 44, 30, True, True)
        if not ok:
            self.problems.append("The cover title is too long. Keep it under 90 characters.")
        title.left, title.top, title.width, title.height = Inches(0.9), Inches(1.6), Inches(10.4), Inches(2.2)
        self._fill(title.text_frame, [(b.title, True, "")], size, theme.WHITE, "left", "bottom", theme.HEAD)
        self.shape("rect", 0.9, 4.1, 0.9, 0.06, self.accent)
        if b.subtitle:
            self.text(b.subtitle, 0.9, 4.4, 10.2, 0.9, 20, 14, color="D3DCEA", what="subtitle")
        line = "   |   ".join(x for x in (b.period, b.audience, b.author, self.made) if x)
        self.text(line, 0.9, 6.45, 11.4, 0.4, 13, 10, color="A9B8CE", what="period, audience and author")

    def so_what(self, page: Page, bottom: float = BOTTOM) -> float:
        """The page's conclusion along its foot. Returns where the body must end."""
        if not page.so_what:
            return bottom
        tall = min(0.85, max(0.5, height(page.so_what, 14, WIDE - 0.5, True) + 0.26))
        y = bottom - tall
        self.shape("rect", LEFT, y, WIDE, tall, theme.INK)
        self.text(page.so_what, LEFT + 0.25, y + 0.08, WIDE - 0.5, tall - 0.16, 14, 12, True, theme.WHITE, anchor="middle", what="so_what")
        return y - 0.22

    def insights(self, points: list[Point], x, y, w, h, across: bool = False) -> None:
        """What the evidence says, beside it (a column) or under it (across)."""
        if not points:
            return
        gap = 0.35
        if across:
            each = (w - gap * (len(points) - 1)) / len(points)
            for i, p in enumerate(points):
                left = x + i * (each + gap)
                self.rule(left, y, left + each, y, self.accent, 1.5)
                self._point(p, left, y + 0.12, each, h - 0.12)
            return
        self.rule(x, y, x, y + h, theme.RULE)
        left, wide = x + 0.25, w - 0.25
        size = 14.0
        while size > 11 and sum(self._point_height(p, wide, size) for p in points) + 0.22 * (len(points) - 1) > h:
            size -= 0.5
        tall = [self._point_height(p, wide, size) for p in points]
        spare = min(0.45, max(0.12, (h - sum(tall)) / max(1, len(points))))
        for p, t in zip(points, tall, strict=True):
            self._point(p, left, y, wide, t + 0.03, size)
            y += t + spare

    def _point_height(self, p: Point, w: float, size: float) -> float:
        big = height(p.figure, 24, w, True) + 0.04 if p.figure else 0
        return big + (height(p.head, size, w, True) + 0.04 if p.head else 0) + (height(p.text, size - 1, w) if p.text else 0)

    def _point(self, p: Point, x, y, w, h, size: float = 14) -> None:
        while size > 11 and self._point_height(p, w, size) > h:
            size -= 0.5
        end = y + h
        if p.figure:
            t = height(p.figure, 24, w, True)
            self.text(p.figure, x, y, w, t, 24, 16, True, self.accent, what="insight figure")
            y += t + 0.04
        if p.head:
            t = height(p.head, size, w, True) + 0.01
            self.text(p.head, x, y, w, t, size, bold=True, color=theme.INK, what="insight")
            y += t + 0.03
        if p.text:
            self.text(p.text, x, y, w, max(0.2, end - y), size - 1, 10.5, what="insight")

    def grid(self, columns: list[tuple[str, float, str]], rows: list[list], y: float, bottom: float, base: float = 16, wide: float = WIDE) -> None:
        """Rows of text under a header, as tall as their text, spread to fill. A cell is text, (head, text), or a pill."""
        head_h = 0.36
        lead = 0.55
        inner = wide - lead
        total = sum(c[1] for c in columns)
        gap = 0.24
        spans, x = [], LEFT + lead
        for _, share, _ in columns:
            w = inner * share / total
            spans.append((x, w - gap))
            x += w
        for (name, _, align), (cx, cw) in zip(columns, spans, strict=True):
            self.text(name, cx, y, cw, 0.24, 11, 10, True, theme.MUTED, align, "middle")
        y += head_h - 0.06
        self.rule(LEFT, y, LEFT + wide, y, theme.INK, 1.25)

        def tall(row, size):
            out = 0.0
            for cell, (_, cw) in zip(row, spans, strict=True):
                if isinstance(cell, tuple) and cell[0] == "pill":
                    out = max(out, 0.28)
                elif isinstance(cell, tuple):
                    out = max(out, height(cell[0], size, cw, True) + (height(cell[1], size - 2, cw) + 0.04 if cell[1] else 0))
                else:
                    out = max(out, height(cell, size - 1.5, cw))
            return out

        def broken(size):
            cells = [(c[0] if isinstance(c, tuple) else c, size if isinstance(c, tuple) else size - 1.5, isinstance(c, tuple), cw)
                     for row in rows for c, (_, cw) in zip(row, spans, strict=True) if not (isinstance(c, tuple) and c[0] == "pill")]  # fmt: skip
            return any(longest(text, s, bold) > cw for text, s, bold, cw in cells)

        size, room = base, bottom - y
        while size > 11 and (broken(size) or sum(tall(r, size) + 0.16 for r in rows) > room):
            size -= 0.5
        heights = [tall(r, size) for r in rows]
        spare = (room - sum(heights)) / len(rows)
        if spare < 0.1:
            self.problems.append(f"Page {self.number - 1}: the rows hold too much text for one slide. Shorten each cell or split the page.")
        pad = max(0.1, min(0.7, spare))
        for n, (row, t) in enumerate(zip(rows, heights, strict=True), 1):
            top = y + pad / 2
            self.shape("oval", LEFT + 0.02, top - 0.02, 0.34, 0.34, self.accent)
            self.text(str(n), LEFT + 0.02, top - 0.02, 0.34, 0.34, 12, bold=True, color=theme.WHITE, align="center", anchor="middle")
            for cell, (_, _, align), (cx, cw) in zip(row, columns, spans, strict=True):
                if isinstance(cell, tuple) and cell[0] == "pill":
                    color = theme.LEVEL[cell[1]]
                    self.shape("round", cx, top, 0.95, 0.28, theme.mix(color, 0.14), radius=0.14)
                    self.text(cell[1].capitalize(), cx, top, 0.95, 0.28, 11, bold=True, color=color, align="center", anchor="middle")
                elif isinstance(cell, tuple):
                    ht = height(cell[0], size, cw, True)
                    self.text(cell[0], cx, top, cw, ht + 0.02, size, bold=True, color=theme.INK, align=align)
                    if cell[1]:
                        self.text(cell[1], cx, top + ht + 0.04, cw, t - ht + 0.05, size - 2, color=theme.MUTED, align=align)
                elif cell:
                    self.text(cell, cx, top + 0.02, cw, t + 0.05, size - 1.5, align=align)
            y += t + pad
            self.rule(LEFT, y, LEFT + wide, y, theme.RULE, 0.5)

    def summary(self, p: Page) -> None:
        end = self.so_what(p)
        y = TOP
        if p.answer:
            tall = min(1.15, height(p.answer, 17, WIDE - 0.7, True) + 0.36)
            self.shape("rect", LEFT, y, WIDE, tall, theme.mix(self.accent, 0.09))
            self.text(p.answer, LEFT + 0.35, y + 0.1, WIDE - 0.7, tall - 0.2, 17, 14, True, theme.INK, anchor="middle", what="answer")
            y += tall + 0.18
        figures_ = any(x.figure for x in p.points)
        big = 2.3 if figures_ else 0.6
        size = 15.0
        wide = WIDE - big

        def tall_of(x, s):
            return max((height(x.head, s, wide, True) + 0.03 if x.head else 0) + (height(x.text, s - 1.5, wide) if x.text else 0), 0.45 if x.figure else 0.3)

        while size > 12 and sum(tall_of(x, size) + 0.2 for x in p.points) > end - y:
            size -= 0.5
        heights = [tall_of(x, size) for x in p.points]
        pad = min(0.5, (end - y - sum(heights)) / len(p.points))
        if pad < 0.12:
            self.problems.append(f"Page {self.number - 1}: the summary holds too much text. Keep each point to two lines, or use fewer points.")
        for n, (x, t) in enumerate(zip(p.points, heights, strict=True), 1):
            if n > 1:
                self.rule(LEFT, y, RIGHT, y, theme.RULE, 0.5)
            top = y + pad / 2
            if x.figure:
                self.text(x.figure, LEFT, top, big - 0.3, 0.5, 26, 14, True, self.accent, what="summary figure")
            elif not figures_:
                self.text(str(n), LEFT, top - 0.02, 0.4, 0.4, 18, bold=True, color=self.accent, serif=True)
            hh = height(x.head, size, wide, True) + 0.03 if x.head else 0
            if x.head:
                self.text(x.head, LEFT + big, top, wide, hh, size, bold=True, color=theme.INK)
            if x.text:
                self.text(x.text, LEFT + big, top + hh, wide, max(0.25, t - hh + 0.04), size - 1.5)
            y += t + pad

    def kpis(self, p: Page) -> None:
        end = self.so_what(p)
        below = bool(p.charts or p.insights)
        tall = 1.55 if below else 2.3
        gap = 0.22
        each = (WIDE - gap * (len(p.kpis) - 1)) / len(p.kpis)
        y = TOP
        for i, k in enumerate(p.kpis):
            x = LEFT + i * (each + gap)
            self.shape("rect", x, y, each, tall, theme.TINT)
            self.shape("rect", x, y, each, 0.05, theme.TONE[k.tone] if k.tone else self.accent)
            self.text(k.label, x + 0.18, y + 0.17, each - 0.36, 0.38, 12, 9.5, color=theme.MUTED, what="kpi label")
            self.text(k.value, x + 0.18, y + 0.56, each - 0.36, 0.52, 30 if each > 1.9 else 24, 15, True, theme.INK, anchor="middle", what="kpi value")
            sub = [(k.delta, True, theme.TONE[k.tone])] if k.delta else []
            if k.note:
                sub.append((("  " if sub else "") + k.note, False, theme.MUTED))
            if sub:
                self.text(sub, x + 0.18, y + 1.12, each - 0.36, tall - 1.18, 12, 9, what="kpi change and note")
        y += tall + 0.28
        if p.charts:
            self._evidence(p, y, end)
        elif p.insights:
            self.insights(p.insights, LEFT, y + 0.1, WIDE, end - y - 0.1, across=True)

    def _evidence(self, p: Page, y: float, end: float) -> None:
        if len(p.charts) == 2:
            under = 1.25 if p.insights else 0
            each = (WIDE - 0.5) / 2
            for i, c in enumerate(p.charts):
                self.chart(c, LEFT + i * (each + 0.5), y, each, end - y - under)
            self.insights(p.insights, LEFT, end - under + 0.12, WIDE, under - 0.12, across=True)
        elif p.insights:
            wide = WIDE * 0.665
            self.chart(p.charts[0], LEFT, y, wide, end - y)
            self.insights(p.insights, LEFT + wide + 0.35, y, WIDE - wide - 0.35, end - y)
        else:
            self.chart(p.charts[0], LEFT, y, WIDE, end - y)

    def chart_page(self, p: Page) -> None:
        self._evidence(p, TOP, self.so_what(p))

    # Charts.
    def chart(self, c: Chart, x, y, w, h) -> None:
        size, _ = fit(c.title, w, 0.46, 12.5, 11, True)
        t = height(c.title, size, w, True)
        self.text(c.title, x, y, w, t + 0.02, size, bold=True, color=theme.INK, what="chart title")
        y, h = y + t + 0.08, h - t - 0.08
        keys = figures.legend(c, self.brief.accent)
        if keys:
            left = x
            for name, color in keys:
                wide = width(name, 10.5) + 0.42
                if left + wide > x + w and left > x:
                    left, y, h = x, y + 0.23, h - 0.23
                self.shape("rect", left, y + 0.06, 0.13, 0.13, color)
                self.text(name, left + 0.2, y, min(wide, w), 0.24, 10.5, 9, color=theme.MUTED, anchor="middle", what="series name")
                left += wide
            y, h = y + 0.3, h - 0.3
        if c.type == "column" and self._long_labels(c, w):
            c = c.model_copy(update={"type": "bar"})
        {"doughnut": self._doughnut, "scatter": self._scatter}.get(c.type, self._bars_lines)(c, x, y, w, h)

    def _long_labels(self, c: Chart, w: float) -> bool:
        side = 0.2 if figures.labelled(c, w - 0.2) else 0.7
        slot = (w - side - (width(figures.reference_words(c), 10, True) + 0.22 if c.reference else 0)) / len(c.labels) - 0.08
        return len(c.labels) <= 14 and any(width(word, 10.5) > slot for name in c.labels for word in name.split()) and not (len(c.labels) > 7)

    def _frame(self, chart, inner: tuple[float, float, float, float], w: float, h: float) -> None:
        """Fix where the plot sits inside its frame, so labels have room and lines can be drawn over it."""
        area = chart._chartSpace.chart.plotArea
        old = area.find(qn("c:layout"))
        if old is not None:
            area.remove(old)
        layout = etree.Element(qn("c:layout"))
        manual = etree.SubElement(layout, qn("c:manualLayout"))
        x, y, pw, ph = inner
        for tag, val in (("layoutTarget", "inner"), ("xMode", "edge"), ("yMode", "edge"), ("x", x / w), ("y", y / h), ("w", pw / w), ("h", ph / h)):
            etree.SubElement(manual, qn(f"c:{tag}")).set("val", val if isinstance(val, str) else f"{val:.5f}")
        area.insert(0, layout)

    def _format(self, c: Chart, decimals: int | None = None) -> str:
        n = c.decimals if decimals is None else decimals
        quote = lambda s: f'"{s}"' if s else ""  # noqa: E731
        body = f"{quote(c.prefix)}#,##0{'.' + '0' * n if n else ''}{quote(c.suffix)}"
        return f'{body};"−"{body}'

    def _axis_text(self, axis, size: float = 10.5) -> None:
        axis.tick_labels.font.size = Pt(size)
        axis.tick_labels.font.name = theme.BODY
        axis.tick_labels.font.color.rgb = _rgb(theme.MUTED)

    def _label(self, point, text: str, color: str, position=None, size: float = 10.5, bold: bool = True) -> None:
        label = point.data_label
        frame = label.text_frame
        frame.text = text
        font = frame.paragraphs[0].runs[0].font
        font.size, font.bold, font.name = Pt(size), bold, theme.BODY
        font.color.rgb = _rgb(color)
        if position is not None:
            label.position = position

    def _bars_lines(self, c: Chart, x, y, w, h) -> None:
        sideways = c.type == "bar"
        line = c.type in {"line", "area"}
        low, high, step = figures.span(c)
        shown = figures.labelled(c, w - 0.2)
        data = CategoryChartData()
        data.categories = c.labels
        steps = figures.waterfall(c) if c.type == "waterfall" else []
        totals = [sum(s.values[i] or 0 for s in c.series) for i in range(len(c.labels))]
        room = (high - low) * 0.09
        if steps:
            data.add_series("Base", [min(b.start, b.end) if min(b.start, b.end) >= 0 else max(b.start, b.end) if max(b.start, b.end) <= 0 else 0 for b in steps])
            data.add_series("Change", [abs(b.end - b.start) if min(b.start, b.end) >= 0 else -abs(b.end - b.start) if max(b.start, b.end) <= 0 else max(b.start, b.end) for b in steps])
            data.add_series("Below zero", [min(b.start, b.end) if min(b.start, b.end) < 0 < max(b.start, b.end) else 0 for b in steps])
            data.add_series("Label", [room if max(b.start, b.end) > 0 else -room for b in steps])
            high = max(max(b.start, b.end) for b in steps) + room if high > 0 else high
            low = low - room if low < 0 else low
        elif c.type == "share":
            for s, vals in zip(c.series, figures.shares(c), strict=True):
                data.add_series(s.name, vals)
        else:
            for s in c.series:
                data.add_series(s.name or c.title, s.values)
            if c.type == "stacked":
                data.add_series("Total", [room] * len(c.labels))
                high = max(totals) + room
        if shown and not steps and c.type in {"column", "bar"}:
            top, foot = max(figures.values(c)), min(figures.values(c))
            pad = (max(top, 0) - min(foot, 0)) * (0.16 if sideways else 0.1)
            high = max(top, c.reference.value if c.reference else top, 0) + (pad if top > 0 else 0)
            low = min(foot, c.reference.value if c.reference else foot, 0) - (pad if foot < 0 else 0)
        kind = {
            "column": XL_CHART_TYPE.COLUMN_CLUSTERED, "bar": XL_CHART_TYPE.BAR_CLUSTERED, "stacked": XL_CHART_TYPE.COLUMN_STACKED,
            "share": XL_CHART_TYPE.COLUMN_STACKED, "waterfall": XL_CHART_TYPE.COLUMN_STACKED, "line": XL_CHART_TYPE.LINE_MARKERS,
            "area": XL_CHART_TYPE.AREA,
        }[c.type]  # fmt: skip
        frame = self.slide.shapes.add_chart(kind, Inches(x), Inches(y), Inches(w), Inches(h), data)
        frame.name = c.title[:80]
        frame._element.nvGraphicFramePr.cNvPr.set("descr", self._describe(c))
        chart = frame.chart
        chart.has_legend = chart.has_title = False
        chart.font.name, chart.font.size = theme.BODY, Pt(10.5)
        cat, val = chart.category_axis, chart.value_axis
        val.minimum_scale, val.maximum_scale = low, high
        val.major_unit = step
        val.format.line.fill.background()
        val.major_tick_mark = cat.major_tick_mark = XL_TICK_MARK.NONE
        cat.format.line.color.rgb = _rgb("9AA6B6")
        cat.tick_label_position = XL_TICK_LABEL_POSITION.LOW
        self._axis_text(cat)
        cat.tick_labels.font._element.getparent().getparent().getparent().find(qn("a:bodyPr")).set("rot", "0")  # wrap long names, don't tilt them
        val.has_major_gridlines = not shown
        # The plot's place in its frame.
        side = 0.1
        if shown:
            val.tick_label_position = XL_TICK_LABEL_POSITION.NONE
        else:
            val.major_gridlines.format.line.color.rgb = _rgb(theme.GRID)
            val.major_gridlines.format.line.width = Pt(0.75)
            val.tick_labels.number_format = '0"%"' if c.type == "share" else self._format(c, figures.tick_decimals(step))
            val.tick_labels.number_format_is_linked = False
            self._axis_text(val)
            side = max(width(figures.tick(c, v, step), 10.5) for v in (low, high)) + 0.18
        right = 0.1
        if line:
            right = max((width(c.fmt(s.values[-1]), 11, True) for s in c.series if s.values[-1] is not None), default=0) + 0.15
        elif c.reference and not steps and c.type != "share":
            right = width(figures.reference_words(c), 10, True) + 0.22
        if sideways:
            cat.reverse_order = True
            names = max(width(n, 10.5) for n in c.labels)
            side = min(names + 0.2, w * 0.36)
            foot = 0.1 if shown else 0.35
            inner = (side, 0.05, w - side - 0.1, h - 0.05 - foot)
        else:
            slot = (w - side - right) / len(c.labels)
            skip = 1
            if len(c.labels) > 8:
                widest = max(width(n, 10.5) for n in c.labels) + 0.14
                while slot * skip < widest and skip < len(c.labels):
                    skip += 1
            rows = 1 if skip > 1 else max(1, max(min(3, -(-width(n, 10.5) // max(0.2, slot - 0.08))) for n in c.labels))
            foot = 0.14 + 0.18 * rows
            if skip > 1:  # every few labels, written here: apps differ in how they thin out a crowded axis
                cat.tick_label_position = XL_TICK_LABEL_POSITION.NONE
                for i in range(0, len(c.labels), skip):
                    left = x + side + slot * (i + 0.5) - slot * skip / 2
                    self.text(c.labels[i], left, y + h - foot + 0.06, slot * skip, 0.22, 10.5, 8, color=theme.MUTED, align="center", what="axis label")
            inner = (side, 0.18, w - side - right, h - 0.18 - foot)
        self._frame(chart, inner, w, h)

        plot = chart.plots[0]
        colors = figures.series_colors(c, self.brief.accent)
        points = figures.point_colors(c, self.brief.accent)
        if not line:
            many = len(c.series) if c.type in {"column", "bar"} else 1
            thick = (inner[3] if sideways else inner[2]) / len(c.labels)
            plot.gap_width = int(max(35, min(400, (thick - min(thick * 0.7, 0.95)) / (min(thick * 0.7, 0.95) / many) * 100)))
            plot.overlap = 100 if kind == XL_CHART_TYPE.COLUMN_STACKED else -6
        real = list(plot.series)
        if steps:
            for n in (0, 3):
                real[n].format.fill.background()
            for i, (b, color) in enumerate(zip(steps, points, strict=True)):
                for n in (1, 2):
                    pt = real[n].points[i]
                    pt.format.fill.solid()
                    pt.format.fill.fore_color.rgb = _rgb(color)
                value = c.fmt(b.end) if b.total else ("+" if b.end > b.start else "") + c.fmt(b.end - b.start)
                self._label(real[3].points[i], value, theme.TEXT, XL_LABEL_POSITION.INSIDE_BASE)
        elif c.type in {"stacked", "share"}:
            pct = figures.shares(c)
            for n, s in enumerate(real[: len(c.series)]):
                s.format.fill.solid()
                s.format.fill.fore_color.rgb = _rgb(colors[n])
                s.format.line.color.rgb = _rgb(theme.WHITE)
                s.format.line.width = Pt(1)
                ink = theme.TEXT if theme.light(colors[n]) else theme.WHITE
                for i, v in enumerate(c.series[n].values):
                    part = pct[n][i] if c.type == "share" else (v or 0) / (high - low) * 100
                    words = f"{pct[n][i]:.0f}%" if c.type == "share" else c.fmt(v)
                    if part / 100 * inner[3] > 0.2 and width(words, 10, True) < thick * 0.7:
                        self._label(s.points[i], words, ink, XL_LABEL_POSITION.CENTER, 10)
            if c.type == "stacked":
                real[-1].format.fill.background()
                for i, total in enumerate(totals):
                    self._label(real[-1].points[i], c.fmt(total), theme.TEXT, XL_LABEL_POSITION.INSIDE_BASE)
        elif line:
            picks = figures.line_labels(c)
            for n, s in enumerate(real):
                if c.type == "area":
                    s.format.fill.solid()
                    s.format.fill.fore_color.rgb = _rgb(theme.mix(colors[n], 0.35))
                    s.format.line.color.rgb = _rgb(colors[n])
                    s.format.line.width = Pt(2)
                    continue
                s.smooth = False
                s.format.line.color.rgb = _rgb(colors[n])
                s.format.line.width = Pt(2.25)
                s.marker.style = XL_MARKER_STYLE.NONE
                for i in picks.get(n, []):
                    pt = s.points[i]
                    pt.marker.style, pt.marker.size = XL_MARKER_STYLE.CIRCLE, 8
                    pt.marker.format.fill.solid()
                    pt.marker.format.fill.fore_color.rgb = _rgb(colors[n])
                    pt.marker.format.line.color.rgb = _rgb(theme.WHITE)
                    last = i == len(c.labels) - 1
                    self._label(pt, c.fmt(c.series[n].values[i]), theme.TEXT, XL_LABEL_POSITION.RIGHT if last else XL_LABEL_POSITION.BELOW if figures.dips(c, n, i) else XL_LABEL_POSITION.ABOVE, 11)
        else:
            for n, s in enumerate(real):
                s.invert_if_negative = False
                s.format.fill.solid()
                s.format.fill.fore_color.rgb = _rgb(colors[n])
                if len(c.series) == 1 and c.highlight:
                    for i, color in enumerate(points):
                        s.points[i].format.fill.solid()
                        s.points[i].format.fill.fore_color.rgb = _rgb(color)
                if shown:
                    labels = s.data_labels
                    labels.show_value = True
                    labels.number_format, labels.number_format_is_linked = self._format(c), False
                    labels.position = XL_LABEL_POSITION.OUTSIDE_END
                    labels.font.size, labels.font.bold, labels.font.name = Pt(10.5), True, theme.BODY
                    labels.font.color.rgb = _rgb(theme.TEXT)
                    self._clear_reference(c, n, s, points if len(c.series) == 1 else [colors[n]] * len(c.labels), (high - low) / (inner[2] if sideways else inner[3]), sideways)
        if c.reference and not steps and c.type != "share":
            self._reference(c, x + inner[0], y + inner[1], inner[2], inner[3], low, high, sideways)

    def _reference(self, c: Chart, x, y, w, h, low, high, sideways) -> None:
        part = (c.reference.value - low) / (high - low)
        words = figures.reference_words(c)
        wide = min(w, width(words, 10, True) + 0.12)
        if sideways:
            at = x + w * part
            self.rule(at, y, at, y + h, theme.MUTED, 1.25, True)
            left = min(at + 0.06, x + w - wide)
            self._tag(words, left, y + h - 0.22, wide)
        else:
            at = y + h * (1 - part)
            self.rule(x, at, x + w, at, theme.MUTED, 1.25, True)
            self._tag(words, x + 0.04 if c.type in {"line", "area"} else x + w + 0.04, at - (0.23 if c.type in {"line", "area"} else 0.1), wide)

    def _clear_reference(self, c: Chart, n: int, series, colors: list[str], per_inch: float, sideways: bool) -> None:
        """A value the reference line would run through goes inside its bar."""
        if not c.reference:
            return
        for i, v in enumerate(c.series[n].values):
            if v is None or v < 0:
                continue
            words = c.fmt(v)
            room = (width(words, 10.5, True) + 0.15 if sideways else 0.28) * per_inch
            if v <= c.reference.value <= v + room and v > room:
                self._label(series.points[i], words, theme.TEXT if theme.light(colors[i]) else theme.WHITE, XL_LABEL_POSITION.INSIDE_END)

    def _tag(self, words, x, y, w) -> None:
        self.shape("rect", x, y, w, 0.2, theme.WHITE)
        self.text(words, x + 0.04, y, w, 0.2, 10, 8, True, theme.MUTED, anchor="middle", what="reference label")

    def _describe(self, c: Chart) -> str:
        rows = [f"{s.name or 'Value'}: " + ", ".join(f"{n} {c.fmt(v)}" for n, v in zip(c.labels, s.values, strict=False)) for s in c.series]
        return f"{c.type} chart. {c.title}. {'; '.join(rows)}"[:900]

    def _doughnut(self, c: Chart, x, y, w, h) -> None:
        data = CategoryChartData()
        data.categories = c.labels
        vals = [v or 0 for v in c.series[0].values]
        data.add_series(c.series[0].name or c.title, vals)
        side = min(h, w * 0.48)
        frame = self.slide.shapes.add_chart(XL_CHART_TYPE.DOUGHNUT, Inches(x), Inches(y + (h - side) / 2), Inches(side), Inches(side), data)
        frame.name = c.title[:80]
        frame._element.nvGraphicFramePr.cNvPr.set("descr", self._describe(c))
        chart = frame.chart
        chart.has_legend = chart.has_title = False
        colors = figures.point_colors(c, self.brief.accent)
        ring = chart.plots[0]
        for i, color in enumerate(colors):
            pt = ring.series[0].points[i]
            pt.format.fill.solid()
            pt.format.fill.fore_color.rgb = _rgb(color)
            pt.format.line.color.rgb = _rgb(theme.WHITE)
            pt.format.line.width = Pt(1.5)
        hole = ring._element.find(qn("c:holeSize"))
        if hole is not None:
            hole.set("val", "62")
        total = sum(vals) or 1
        # The names and shares beside the ring, in place of a legend to look up.
        left, wide = x + side + 0.3, w - side - 0.3
        each = min(0.62, h / len(vals))
        top = y + (h - each * len(vals)) / 2
        for name, v, color in zip(c.labels, vals, colors, strict=True):
            self.shape("rect", left, top + 0.07, 0.15, 0.15, color)
            self.text([(f"{v / total * 100:.0f}%  ", True, theme.INK), (name, False, ""), (f"  {c.fmt(v)}", False, theme.MUTED)], left + 0.25, top, wide - 0.25, each, 12.5, 9, what="share label")
            top += each

    def _scatter(self, c: Chart, x, y, w, h) -> None:
        data = XyChartData()
        for s in c.series:
            one = data.add_series(s.name or c.title)
            for px, py in zip(c.x, s.values, strict=True):
                if py is not None:
                    one.add_data_point(px, py)
        frame = self.slide.shapes.add_chart(XL_CHART_TYPE.XY_SCATTER, Inches(x), Inches(y), Inches(w), Inches(h), data)
        frame.name = c.title[:80]
        chart = frame.chart
        chart.has_legend = chart.has_title = False
        chart.font.name, chart.font.size = theme.BODY, Pt(10.5)
        low, high, step = figures.span(c)
        xl, xh, xs = figures.nice(min(c.x), max(c.x))
        for axis, a, b, s, name in ((chart.value_axis, low, high, step, c.y_title), (chart.category_axis, xl, xh, xs, c.x_title)):
            axis.minimum_scale, axis.maximum_scale, axis.major_unit = a, b, s
            axis.major_tick_mark = XL_TICK_MARK.NONE
            axis.has_major_gridlines = axis is chart.value_axis or axis._element is chart.value_axis._element
            if axis.has_major_gridlines:
                axis.major_gridlines.format.line.color.rgb = _rgb(theme.GRID)
            axis.format.line.color.rgb = _rgb("9AA6B6")
            self._axis_text(axis)
            if name:
                axis.axis_title.text_frame.text = name
                font = axis.axis_title.text_frame.paragraphs[0].runs[0].font
                font.size, font.bold, font.color.rgb = Pt(10.5), True, _rgb(theme.MUTED)
        chart.value_axis.tick_labels.number_format = self._format(c, figures.tick_decimals(step))
        chart.value_axis.tick_labels.number_format_is_linked = False
        for s, color in zip(chart.plots[0].series, figures.series_colors(c, self.brief.accent), strict=True):
            s.format.line.fill.background()
            s.marker.style, s.marker.size = XL_MARKER_STYLE.CIRCLE, 9
            s.marker.format.fill.solid()
            s.marker.format.fill.fore_color.rgb = _rgb(color)
            s.marker.format.line.color.rgb = _rgb(theme.WHITE)
            for i, name in enumerate(c.labels[: len(c.x)]):
                if len(c.x) <= 15 or name in c.highlight:
                    self._label(s.points[i], name, theme.TEXT, XL_LABEL_POSITION.RIGHT, 10, name in c.highlight)

    # Tables.
    def table(self, p: Page) -> None:
        end = self.so_what(p)
        t = p.table
        beside = bool(p.insights) and len(t.columns) <= 5
        under = 1.2 if p.insights and not beside else 0
        wide = WIDE * 0.665 if beside else WIDE
        self._grid_table(t, LEFT, TOP, wide, end - TOP - under)
        if beside:
            self.insights(p.insights, LEFT + wide + 0.35, TOP, WIDE - wide - 0.35, end - TOP)
        elif p.insights:
            self.insights(p.insights, LEFT, end - under + 0.12, WIDE, under - 0.12, across=True)

    def _grid_table(self, t: Table, x, y, w, h) -> None:
        right = numeric_columns(t)
        n = len(t.columns)

        def widths(size):
            want = [max(width(c, size, True) for c in [t.columns[i], *[r[i] for r in t.rows]]) + 0.24 for i in range(n)]
            floor = [max((width(word, size, True) for c in [t.columns[i], *[r[i] for r in t.rows]] for word in c.split()), default=0.3) + 0.24 for i in range(n)]
            if sum(want) <= w:
                extra = (w - sum(want)) / n
                return [a + extra for a in want]
            spare = w - sum(floor)
            if spare <= 0:
                return [w * f / sum(floor) for f in floor]
            over = [a - b for a, b in zip(want, floor, strict=True)]
            return [b + spare * o / (sum(over) or 1) for b, o in zip(floor, over, strict=True)]

        def heights(size, cols):
            return [max(height(c, size, cols[i] - 0.22, True) for i, c in enumerate(row)) for row in [t.columns, *t.rows]]

        size = 14.0
        while True:
            cols = widths(size)
            tall = heights(size, cols)
            pad = (h - sum(tall)) / len(tall)
            if pad >= 0.12 or size <= 10:
                break
            size -= 0.5
        if pad < 0.06:
            self.problems.append(f"Page {self.number - 1}: the table is too tall. Keep about {max(3, int(len(t.rows) * h / (sum(tall) + 0.1 * len(tall))))} rows and add the rest up, or shorten the cells.")
        pad = max(0.06, min(0.34, pad))
        frame = self.slide.shapes.add_table(len(t.rows) + 1, n, Inches(x), Inches(y), Inches(w), Inches(sum(tall) + pad * len(tall)))
        grid = frame.table
        grid._tbl.tblPr.find(qn("a:tableStyleId")).text = NO_STYLE
        grid.horz_banding = False
        for i, c in enumerate(cols):
            grid.columns[i].width = Inches(c)
        for r, row in enumerate([t.columns, *t.rows]):
            grid.rows[r].height = Inches(tall[r] + pad)
            total = t.total_row and r == len(t.rows)
            for i, value in enumerate(row):
                cell = grid.cell(r, i)
                strong = r == 0 or total or r in t.highlight
                self._fill(cell.text_frame, [(value, strong or i == 0 and False, "")], size if r else min(size, 12), theme.MUTED if r == 0 else theme.INK if strong else theme.TEXT, "right" if i in right else "left", "middle", theme.BODY)
                cell.vertical_anchor = MSO_ANCHOR.BOTTOM if r == 0 else MSO_ANCHOR.MIDDLE
                cell.margin_left = cell.margin_right = Inches(0.11)
                cell.margin_top = cell.margin_bottom = Inches(0.02)
                if r in t.highlight and r:
                    cell.fill.solid()
                    cell.fill.fore_color.rgb = _rgb(theme.mix(self.accent, 0.1))
                self._edge(cell, "b", theme.INK if r == 0 or t.total_row and r == len(t.rows) - 1 else theme.RULE, 1.25 if r == 0 or t.total_row and r == len(t.rows) - 1 else 0.5)

    def _edge(self, cell, side: str, color: str, weight: float) -> None:
        props = cell._tc.get_or_add_tcPr()
        line = etree.Element(qn(f"a:ln{side.upper()}"), w=str(int(weight * 12700)))
        etree.SubElement(etree.SubElement(line, qn("a:solidFill")), qn("a:srgbClr")).set("val", color)
        props.insert(0, line)

    def drivers(self, p: Page) -> None:
        end = self.so_what(p)
        n = len(p.branches)
        gap = 0.2
        each = min(1.35, (end - TOP - gap * (n - 1)) / n)
        block = each * n + gap * (n - 1)
        y0 = TOP + (end - TOP - block) / 2
        middle = y0 + block / 2
        self.shape("rect", LEFT, middle - 0.75, 2.7, 1.5, theme.INK)
        self.text(p.root or p.title, LEFT + 0.2, middle - 0.65, 2.3, 1.3, 16, 11, True, theme.WHITE, anchor="middle", what="root")
        trunk, x = LEFT + 3.0, LEFT + 3.3
        self.rule(LEFT + 2.7, middle, trunk, middle, "9AA6B6", 1.25)
        if n > 1:
            self.rule(trunk, y0 + each / 2, trunk, y0 + block - each / 2, "9AA6B6", 1.25)
        for i, b in enumerate(p.branches):
            y = y0 + i * (each + gap)
            color = theme.TONE[b.tone] if b.tone else self.accent
            self.rule(trunk, y + each / 2, x, y + each / 2, "9AA6B6", 1.25)
            self.shape("rect", x, y, WIDE - 3.3, each, theme.TINT)
            self.shape("rect", x, y, 0.07, each, color)
            self.text(b.head, x + 0.25, y + 0.08, 2.75, each - 0.16, 14.5, 11, True, theme.INK, anchor="middle", what="branch head")
            if b.value:
                self.text(b.value, x + 3.1, y + 0.08, 1.55, each - 0.16, 20, 11, True, color, anchor="middle", what="branch value")
            self._bullets(b.items, x + 4.8, y + 0.08, WIDE - 3.3 - 5.0, each - 0.16, 12.5, "middle")

    def _bullets(self, items: list[str], x, y, w, h, size: float, anchor: str = "top") -> None:
        if not items:
            return
        inner = w - 0.18
        while size > 10 and sum(height(i, size, inner) + 0.05 for i in items) > h:
            size -= 0.5
        if sum(height(i, size, inner) for i in items) > h + 0.03:
            self.problems.append(f"Page {self.number - 1}: too much text in the list starting \"{items[0][:40]}…\". Use fewer or shorter items.")
        box = self.slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
        frame = box.text_frame
        self._fill(frame, [(items[0], False, "")], size, theme.TEXT, "left", anchor, theme.BODY)
        for item in items[1:]:
            para = frame.add_paragraph()
            run = para.add_run()
            run.text = item
            run.font.size, run.font.name = Pt(size), theme.BODY
            run.font.color.rgb = _rgb(theme.TEXT)
        for para in frame.paragraphs:
            props = para._p.get_or_add_pPr()
            props.set("marL", str(Inches(0.18)))
            props.set("indent", str(-Inches(0.18)))
            para.space_after = Pt(3)
            etree.SubElement(props, qn("a:buFont")).set("typeface", "Arial")
            etree.SubElement(props, qn("a:buChar")).set("char", "•")

    def cards(self, p: Page) -> None:
        end = self.so_what(p)
        gap, n = 0.35, len(p.cards)
        each = (WIDE - gap * (n - 1)) / n
        need = 0.0
        for c in p.cards:
            need = max(need, 1.2 + height(c.text, 15, each - 0.5) + sum(height(i, 14.5, each - 0.7) + 0.08 for i in c.items))
        tall = min(end - TOP, max(3.4, need + 0.4))
        for i, c in enumerate(p.cards):
            x = LEFT + i * (each + gap)
            self.shape("rect", x, TOP, each, tall, theme.TINT)
            self.shape("rect", x, TOP, each, 0.06, self.accent)
            hh = min(0.75, height(c.head, 18, each - 0.5, True) + 0.02)
            self.text(c.head, x + 0.25, TOP + 0.25, each - 0.5, hh, 18, 12, True, theme.INK, what="card head")
            y = TOP + 0.25 + hh + 0.12
            if c.text:
                room = TOP + tall - 0.2 - y - (sum(height(i, 11, each - 0.7) for i in c.items) if c.items else 0)
                t = min(room, height(c.text, 15, each - 0.5) + 0.02)
                self.text(c.text, x + 0.25, y, each - 0.5, t, 15, 10.5, what="card text")
                y += t + 0.12
            self._bullets(c.items, x + 0.25, y, each - 0.5, TOP + tall - 0.2 - y, 14.5)

    def matrix(self, p: Page) -> None:
        end = self.so_what(p)
        beside = bool(p.insights)
        x, y = LEFT + 0.45, TOP
        w = (WIDE * 0.665 if beside else WIDE) - 0.45
        h = end - TOP - 0.4
        names = p.quadrants or [""] * 4
        for i, name in enumerate(names):
            cx, cy = x + (i % 2) * (w / 2 + 0.03), y + (i // 2) * (h / 2 + 0.03)
            self.shape("rect", cx, cy, w / 2 - 0.03, h / 2 - 0.03, theme.mix(self.accent, 0.13) if i == 1 else theme.TINT)
            if name:
                self.text(name, cx + 0.15, cy + 0.1, w / 2 - 0.3, 0.26, 12, 9, True, self.accent if i == 1 else theme.MUTED, what="quadrant name")
        self.text(f"{p.x_axis}  →", x, y + h + 0.1, w, 0.26, 11.5, 9, True, theme.MUTED, "center", what="x axis")
        axis = self.slide.shapes.add_textbox(Inches(LEFT + 0.12 - h / 2), Inches(y + h / 2 - 0.13), Inches(h), Inches(0.26))
        axis.rotation = -90
        self._fill(axis.text_frame, [(f"{p.y_axis}  →", True, "")], 11.5, theme.MUTED, "center", "middle", theme.BODY)
        taken: list[tuple[float, float, float, float]] = []
        spots = [(x + 0.2 + s.x * (w - 0.4), y + 0.48 + (1 - s.y) * (h - 0.68)) for s in p.items]
        taken += [(a - 0.1, b - 0.1, 0.2, 0.2) for a, b in spots]
        for s, (px, py) in zip(p.items, spots, strict=True):
            self.shape("oval", px - 0.09, py - 0.09, 0.18, 0.18, self.accent if s.highlight or not any(i.highlight for i in p.items) else "7A8698")
            wide = width(s.name, 11, True) + 0.05
            choices = [(px + 0.14, py - 0.11), (px - 0.14 - wide, py - 0.11), (px - wide / 2, py - 0.33), (px - wide / 2, py + 0.12)]
            inside = [c for c in choices if c[0] >= x and c[0] + wide <= x + w and y <= c[1] and c[1] + 0.22 <= y + h]
            free = [c for c in inside if not any(c[0] < a + aw and a < c[0] + wide and c[1] < b + bh and b < c[1] + 0.22 for a, b, aw, bh in taken)]
            tx, ty = (free or inside or choices)[0]
            taken.append((tx, ty, wide, 0.22))
            self.text(s.name, tx, ty, wide, 0.22, 11, 8, s.highlight, theme.INK, anchor="middle", what="matrix item")
        if beside:
            self.insights(p.insights, x + w + 0.35, TOP, RIGHT - (x + w + 0.35), end - TOP)

    def recommendations(self, p: Page) -> None:
        end = self.so_what(p)
        cols = [("Recommendation", 5.4, "left"), ("Expected impact", 2.6, "left"), ("Owner", 1.6, "left"), ("Timing", 1.5, "left")]
        got = [True, any(a.impact for a in p.actions), any(a.owner for a in p.actions), any(a.timing for a in p.actions)]
        rows = [[(a.action, a.why), (a.impact, ""), a.owner or "To be named", a.timing] for a in p.actions]
        self.grid([c for c, g in zip(cols, got, strict=True) if g], [[c for c, g in zip(r, got, strict=True) if g] for r in rows], TOP, end)

    def risks(self, p: Page) -> None:
        end = self.so_what(p)
        order = sorted(p.risks, key=lambda r: -theme.SCORE[r.likelihood] * theme.SCORE[r.impact])
        cols = [("Risk", 3.7, "left"), ("Level", 1.3, "left"), ("What we do about it", 3.5, "left")]
        rows = [[(r.risk, ""), ("pill", theme.severity(r.likelihood, r.impact)), r.mitigation] for r in order]
        if any(r.owner for r in order):
            cols.append(("Owner", 1.6, "left"))
            rows = [[*row, r.owner] for row, r in zip(rows, order, strict=True)]
        self.grid(cols, rows, TOP, end, 15, 8.75)
        # Where each one sits: likelihood up, impact across.
        side, x, y = 0.88, RIGHT - 0.88 * 3, TOP + 0.36
        self.text("Likelihood and impact", x, TOP, side * 3, 0.24, 11, bold=True, color=theme.MUTED, anchor="middle")
        scale = ["low", "medium", "high"]
        for row, chance in enumerate(reversed(scale)):
            self.text(chance.capitalize(), x - 0.72, y + row * side, 0.64, side, 10, color=theme.MUTED, align="right", anchor="middle")
            for col, impact in enumerate(scale):
                self.shape("rect", x + col * side + 0.02, y + row * side + 0.02, side - 0.04, side - 0.04, theme.mix(theme.LEVEL[theme.severity(chance, impact)], 0.2))
                here = [n for n, r in enumerate(order, 1) if (r.likelihood, r.impact) == (chance, impact)]
                per = 3 if len(here) > 4 else 2 if len(here) > 1 else 1
                dot = 0.26 if per == 3 else 0.32
                for k, n in enumerate(here):
                    rows_ = -(-len(here) // per)
                    left = x + col * side + side / 2 - per * (dot + 0.03) / 2 + (k % per) * (dot + 0.03)
                    top = y + row * side + side / 2 - rows_ * (dot + 0.03) / 2 + (k // per) * (dot + 0.03)
                    self.shape("oval", left, top, dot, dot, theme.INK)
                    self.text(str(n), left, top, dot, dot, 11, bold=True, color=theme.WHITE, align="center", anchor="middle")
        for col, impact in enumerate(scale):
            self.text(impact.capitalize(), x + col * side, y + 3 * side + 0.04, side, 0.22, 10, color=theme.MUTED, align="center")
        self.text("Impact  →", x, y + 3 * side + 0.27, side * 3, 0.22, 10, bold=True, color=theme.MUTED, align="center")

    def roadmap(self, p: Page) -> None:
        end = self.so_what(p)
        names = 2.3
        n = len(p.periods)
        slot = (WIDE - names) / n
        for i, name in enumerate(p.periods):
            x = LEFT + names + i * slot
            self.shape("rect", x + 0.02, TOP, slot - 0.04, 0.4, theme.INK)
            self.text(name, x + 0.06, TOP, slot - 0.12, 0.4, 12, 8.5, True, theme.WHITE, "center", "middle", what="period")
        y = TOP + 0.5
        each = min(1.25, (end - y) / len(p.tracks))
        for i in range(1, n):
            self.rule(LEFT + names + i * slot, y, LEFT + names + i * slot, y + each * len(p.tracks), theme.GRID)
        for t in p.tracks:
            self.text(t.name, LEFT, y + 0.06, names - 0.2, each - 0.12, 13.5, 10, True, theme.INK, anchor="middle", what="track name")
            lanes: list[int] = []
            place = []
            for s in sorted(t.steps, key=lambda s: s.start):
                lane = next((k for k, busy in enumerate(lanes) if busy < s.start), len(lanes))
                if lane == len(lanes):
                    lanes.append(0)
                lanes[lane] = s.end
                place.append((s, lane))
            tall = (each - 0.16) / len(lanes)
            for k, (s, lane) in enumerate(place):
                x = LEFT + names + (s.start - 1) * slot + 0.05
                w = (s.end - s.start + 1) * slot - 0.1
                top = y + 0.08 + lane * tall
                self.shape("round", x, top + 0.02, w, tall - 0.04, theme.mix(self.accent, 0.16 if k % 2 else 0.26))
                self.text(s.name, x + 0.1, top + 0.04, w - 0.2, tall - 0.08, 12, 9, color=theme.INK, anchor="middle", what="roadmap step")
            y += each
            self.rule(LEFT, y, RIGHT, y, theme.RULE, 0.5)

    def decisions(self, p: Page) -> None:
        end = self.so_what(p)
        rows = [[(d.decision, ""), d.owner, d.by] for d in p.decisions]
        self.grid([("Decision or next step", 7.4, "left"), ("Owner", 2.2, "left"), ("By", 1.8, "left")], rows, TOP, end)

    def appendix(self, p: Page) -> None:
        end = self.so_what(p)
        points = [x.model_copy(update={"text": sites(x.text)}) for x in p.points]
        half = (len(p.points) + 1) // 2 if len(p.points) > 3 else len(p.points)
        wide = (WIDE - 0.5) / 2 if half < len(p.points) else WIDE
        for i, group in enumerate([points[:half], points[half:]]):
            y = TOP
            for x in group:
                t = self._point_height(x, wide, 13) + 0.04
                if y + t > end:
                    self.problems.append(f"Page {self.number - 1}: the appendix holds too much text.")
                    break
                self._point(x, LEFT + i * (wide + 0.5), y, wide, t, 13)
                y += t + 0.25

    def build(self) -> bytes:
        self.cover()
        for page in self.brief.pages:
            self.new(page)
            getattr(self, "chart_page" if page.kind == "chart" else page.kind)(page)
        props = self.prs.core_properties
        props.title, props.author, props.subject = self.brief.title, self.brief.author, self.brief.subtitle
        out = io.BytesIO()
        self.prs.save(out)
        return out.getvalue()


def numeric_columns(t: Table) -> set[int]:
    """Columns of figures, which line up on the right."""
    out = set()
    for i in range(1, len(t.columns)):
        cells = [r[i] for r in t.rows if r[i] and r[i] not in "–—-"]
        if cells and sum(any(ch.isdigit() for ch in c.split()[0]) and len(c.split()) <= 2 for c in cells) >= len(cells) * 0.7:
            out.add(i)
    return out


def build(brief: Brief, made: str = "") -> tuple[bytes, list[str]]:
    """(the .pptx, what doesn't fit)."""
    deck = Deck(deepcopy(brief), made)
    return deck.build(), deck.problems
