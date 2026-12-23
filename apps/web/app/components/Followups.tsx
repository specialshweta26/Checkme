"use client";

import { useEffect, useRef, useState } from "react";
import s from "./Followups.module.css";

const printCSS = `
@page {size:A4;margin:0}
*{box-sizing:border-box}
body{margin:0;background:#e8edef;color:#182b36;font:15px/1.4 system-ui,sans-serif}
main{width:210mm;min-height:296mm;padding:15mm;background:white;overflow-wrap:anywhere;border-top:7px solid #117869}
header{font:bold 12px system-ui;color:#117869;letter-spacing:2px}
h1{font: bold 2em/1.13 Georgia,serif;margin:.6em 0 .8em}
h2{font-size:1.12em;color:#10645b;margin:1em 0 .3em}
p{margin:.45em 0;white-space:pre-wrap}
table{width:100%;table-layout:fixed;border-collapse:collapse;margin:.8em 0;font-size:.94em}
td,th{text-align:right;padding:.38em;border-bottom:1px solid #cddadb}
th{color:#10645b;background:#edf6f3}
th:first-child,td:first-child{text-align:left}
@media print{main{transform:none!important;zoom:1!important}}
`;

// Only text nodes enter the print document. No chat UI, active links or remote images.
function render(doc: Document, title: string, body: string) {
  doc.title = title;
  const el = (tag: string, text = "") => {
    const node = doc.createElement(tag);
    node.textContent = text;
    return node;
  };
  doc.head.replaceChildren(el("style", printCSS), el("title", title));
  const page = el("main");
  doc.body.replaceChildren(page);
  page.append(el("header", "LUMIO   /   INSIGHTS"), el("h1", title));
  let table: HTMLElement | null = null;
  for (const line of body.split("\n")) {
    const raw = line.trim();
    const clean = raw.replace(/!?\[([^\]]*)\]\([^)]+\)/g, "$1").replace(/\*\*|`/g, "");
    if (clean.startsWith("|") && clean.endsWith("|") && clean.length > 2) {
      const cells = clean.slice(1, -1).split("|");
      if (cells.every((v) => /^:?-+:?$/.test(v.trim()))) continue;
      const cellType = table ? "td" : "th";
      if (!table) {
        table = el("table");
        page.append(table);
      }
      const row = el("tr");
      for (const cell of cells) row.append(el(cellType, cell.trim()));
      table.append(row);
    } else {
      table = null;
      if (!clean) continue;
      const heading = /^#{1,6} |^\*\*[^*]+\*\*$/.test(raw);
      page.append(el(heading ? "h2" : "p", clean.replace(/^#{1,6} /, "").replace(/^[-*] /, "• ")));
    }
  }
  let fits = false;
  for (let size = 16; size >= 12; size--) {
    page.style.fontSize = size + "px";
    if (page.scrollHeight <= 1120 && page.scrollWidth <= 795) {
      fits = true;
      break;
    }
  }
  page.style.zoom = String(Math.min(1, doc.documentElement.clientWidth / 797));
  return fits;
}

function Report({ answer, title, close }: { answer: string; title: string; close: () => void }) {
  const [heading, setHeading] = useState(title),
    [body, setBody] = useState(answer),
    [fits, setFits] = useState(false);
  const modal = useRef<HTMLDialogElement>(null),
    frame = useRef<HTMLIFrameElement>(null);
  useEffect(() => {
    modal.current?.showModal();
  }, []);
  useEffect(() => {
    const target = frame.current!;
    const draw = () => {
      if (target.contentDocument) setFits(render(target.contentDocument, heading, body));
    };
    draw();
    const observer = new ResizeObserver(draw);
    observer.observe(target);
    return () => observer.disconnect();
  }, [heading, body]);
  return (
    <dialog className={s.modal} ref={modal} onClose={close} aria-label="One-page report">
      <div className={s.bar}>
        <strong>One-page report</strong>
        <button onClick={() => modal.current?.close()}>Close</button>
      </div>
      <div className={s.layout}>
        <div className={s.fields}>
          <label>
            Title
            <input value={heading} maxLength={160} onChange={(e) => setHeading(e.target.value)} />
          </label>
          <label>
            Report text
            <textarea rows={13} value={body} onChange={(e) => setBody(e.target.value)} />
          </label>
          <small>Edits stay in this preview. Check figures and data limitations before sharing.</small>
          {!fits && <p role="alert">Shorten the text to fit one A4 page. Keep dates, units and limitations.</p>}
          <button
            className={s.print}
            disabled={!fits || !heading.trim() || !body.trim()}
            onClick={() => frame.current?.contentWindow?.print()}
          >
            Print or save as PDF
          </button>
        </div>
        <iframe title="Report preview" ref={frame} />
      </div>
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
