"use client";

import { useEffect, useRef, useState } from "react";
import s from "./Followups.module.css";

const printCSS = `
@page {size:A4;margin:0}
*{box-sizing:border-box}
body{margin:0;background:#e5ecec;color:#152e38;font:15px/1.45 system-ui,sans-serif}
main{width:210mm;min-height:296mm;padding:14mm 15mm;background:white;overflow-wrap:anywhere;border-top:8px solid #117869}
header,footer{display:flex;justify-content:space-between;align-items:center;font:600 11px system-ui;color:#48636e;letter-spacing:1.5px;text-transform:uppercase}
header b{font-size:15px;color:#10645b;letter-spacing:3px}
h1{font:bold 2.1em/1.13 Georgia,serif;margin:.65em 0;padding-bottom:.55em;border-bottom:2px solid #163d44}
h2{font-size:.91em;color:#10645b;text-transform:uppercase;letter-spacing:1.2px;margin:1.45em 0 .55em}
p{margin:.55em 0;white-space:pre-wrap}
.summary{font-size:1.07em;background:#eef7f6;border-left:4px solid #117869;padding:.8em 1em}
table{width:100%;table-layout:fixed;border-collapse:collapse;margin:.65em 0;font-size:.93em;font-variant-numeric:tabular-nums}
td,th{text-align:right;padding:.6em;border-bottom:1px solid #cddadb}
th{color:white;background:#16474b}
th:first-child,td:first-child{text-align:left}
tr:nth-child(odd) td{background:#f3f7f8}
footer{margin-top:2em;border-top:1px solid #bfcfd1;padding-top:1em}
[contenteditable]:hover,[contenteditable]:focus{outline:1px dashed #369e90;outline-offset:2px;cursor:text}
@media print{main{zoom:1!important;print-color-adjust:exact;-webkit-print-color-adjust:exact}[contenteditable]{outline:none!important}}
`;

// Keep every supplied figure. Only text nodes can be edited or pasted into the report.
function render(doc: Document, title: string, body: string) {
  const el = (tag: string, text = "") => {
    const node = doc.createElement(tag);
    node.textContent = text;
    return node;
  };
  const edit = (tag: string, text: string) => {
    const node = el(tag, text);
    node.contentEditable = "plaintext-only";
    node.spellcheck = false;
    return node;
  };
  doc.head.replaceChildren(el("style", printCSS), el("title", title));
  const page = el("main");
  doc.body.replaceChildren(page);
  const header = el("header");
  header.append(el("b", "LUMIO"), el("span", "Business insights"));
  const heading = edit("h1", title);
  page.append(header, heading);
  const paragraphs: HTMLElement[] = [],
    tables: HTMLElement[] = [],
    notes: HTMLElement[] = [];
  let table: HTMLElement | null = null,
    section = paragraphs;
  for (const line of body.split("\n")) {
    const raw = line.trim();
    const clean = raw
      .replace(/!?\[([^\]]*)\]\([^)]+\)/g, "$1")
      .replace(/\*\*|`/g, "")
      .replace(/^#{1,6} /, "")
      .replace(/^\*([^*]+)\*/, "$1");
    if (clean.startsWith("|") && clean.endsWith("|") && clean.length > 2) {
      const cells = clean.slice(1, -1).split("|");
      if (cells.every((v) => /^:?-+:?$/.test(v.trim()))) continue;
      const cellType = table ? "td" : "th";
      if (!table) {
        table = el("table");
        // Keep each caption with its data when several comparisons share a page.
        const caption = section.at(-1);
        if (caption?.tagName === "H2" || caption?.textContent?.endsWith(":")) {
          tables.push(section.pop()!);
        }
        tables.push(table);
      }
      const row = el("tr");
      for (const cell of cells) row.append(edit(cellType, cell.trim()));
      table.append(row);
    } else {
      table = null;
      if (!clean || /^(-{3,}|\*{3,})$/.test(clean)) continue;
      const subhead = /^#{1,6} |^\*\*[^*]+\*\*$/.test(raw);
      if (subhead) section = paragraphs;
      const note =
        /^(?:caveats?|limitations?|data limitations?|scope and limitations|assumptions?|sources?|methodology)\s*(?:[:–—]|$)/i;
      if (note.test(clean)) {
        const value = clean.replace(note, "").trim();
        if (value) notes.push(edit("p", clean));
        if (subhead || !value) section = notes;
        continue;
      }
      if (subhead && /^(executive summary|key findings|summary|key metrics)$/i.test(clean)) continue;
      section.push(edit(subhead ? "h2" : "p", clean.replace(/^[-*] /, "• ")));
    }
  }
  function block(label: string, nodes: HTMLElement[]) {
    if (nodes.length) page.append(edit("h2", label), ...nodes);
  }
  if (paragraphs[0]?.tagName === "P") {
    const summary = paragraphs.shift()!;
    summary.className = "summary";
    block("Executive summary", [summary]);
  }
  block("Key metrics", tables);
  if (paragraphs[0]?.tagName === "H2") page.append(...paragraphs);
  else block("Key findings", paragraphs);
  block("Notes and limitations", notes);
  const footer = el("footer");
  footer.append(el("span", "Analysis brief"), el("span", "01 / 01"));
  page.append(footer);
  return () => {
    page.style.zoom = "1";
    doc.title = heading.textContent || title;
    let fits = false;
    for (let size = 16; size >= 12; size--) {
      page.style.fontSize = size + "px";
      if (page.scrollHeight <= 1120 && page.scrollWidth <= 795) {
        fits = true;
        break;
      }
    }
    page.style.zoom = String(Math.min(1, doc.documentElement.clientWidth / 797));
    return (
      fits &&
      !!heading.textContent?.trim() &&
      Array.from(page.querySelectorAll("td,p")).some((n) => n.textContent?.trim())
    );
  };
}

function Report({ answer, title, close }: { answer: string; title: string; close: () => void }) {
  const [fits, setFits] = useState(false);
  const modal = useRef<HTMLDialogElement>(null),
    frame = useRef<HTMLIFrameElement>(null);
  useEffect(() => {
    const dialog = modal.current!,
      target = frame.current!,
      doc = target.contentDocument!;
    dialog.showModal();
    const fit = render(doc, title, answer);
    const draw = () => setFits(fit());
    draw();
    doc.addEventListener("input", draw);
    const observer = new ResizeObserver(draw);
    observer.observe(target);
    return () => {
      observer.disconnect();
      doc.removeEventListener("input", draw);
    };
  }, [title, answer]);
  return (
    <dialog className={s.modal} ref={modal} onClose={close} aria-label="One-page report">
      <div className={s.bar}>
        <strong>One-page report</strong>
        <button onClick={() => modal.current?.close()}>Close</button>
      </div>
      <div className={s.bar}>
        <small>Click a heading, paragraph or table cell to edit. Changes stay in this preview.</small>
        <button className={s.print} disabled={!fits} onClick={() => frame.current?.contentWindow?.print()}>
          Print or save as PDF
        </button>
      </div>
      {!fits && (
        <p role="alert">
          Keep the title and content within one A4 page. Shorten long text without removing limitations.
        </p>
      )}
      <iframe title="Report preview" ref={frame} />
    </dialog>
  );
}
export function Followups({
  answer,
  data,
  draft,
}: {
  answer: string;
  data?: { report?: string; drafts?: string[] };
  draft: (text: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const title = typeof data?.report === "string" ? data.report : "";
  const options = Array.isArray(data?.drafts)
    ? data.drafts.filter((v) => typeof v === "string" && v.trim()).slice(0, 3)
    : [];
  if (!title && !options.length) return null;
  return (
    <div aria-label="Suggested follow-ups" className={s.options}>
      {title && (
        <button onClick={() => setOpen(true)}>
          Make this into a one-page report <span aria-hidden>↗</span>
        </button>
      )}
      {options.map((label) => (
        <button key={label} onClick={() => draft(label)}>
          {label} <span aria-hidden>↗</span>
        </button>
      ))}
      {open && title && <Report title={title} answer={answer} close={() => setOpen(false)} />}
    </div>
  );
}
