"use client";

// JSON shown for a person: a list of records as a table, a record as labelled lines, a list as bullets. Used for what
// workflow steps pass to each other and for structured outputs.

import { useState } from "react";
import { DataTable } from "./DataTable";
import { Markdown, inline } from "./Markdown";

export function humanKey(key: string): string {
  const s = key.replace(/([a-z0-9])([A-Z])/g, "$1 $2").replace(/[_-]+/g, " ").trim();
  if (/^(sku|id|url|api|eta|vat|gst|kpi|roi)$/i.test(s)) return s.toUpperCase();
  return s ? s[0].toUpperCase() + s.slice(1) : key;
}

/** The JSON in a reply that is only JSON (or a ```json block); undefined for ordinary text. */
export function jsonOf(text: string): unknown {
  const raw = (text || "").trim().replace(/^```(?:json)?\s*([\s\S]*?)\s*```$/, "$1");
  if (!/^[[{][\s\S]*[\]}]$/.test(raw)) return undefined;
  try {
    return JSON.parse(raw);
  } catch {
    return undefined;
  }
}

const plain = (v: unknown) => v === null || ["string", "number", "boolean"].includes(typeof v);

function say(v: unknown): string {
  if (v === null || v === undefined || v === "") return "—";
  if (typeof v === "boolean") return v ? "Yes" : "No";
  if (Array.isArray(v)) return v.every(plain) ? v.map(say).join(", ") : `${v.length} item${v.length === 1 ? "" : "s"}`;
  if (typeof v === "object") return Object.entries(v as object).map(([k, x]) => `${humanKey(k)}: ${say(x)}`).join("; ");
  return String(v);
}

const MAX_ROWS = 200;

export function ReadableValue({ value, depth = 0 }: { value: unknown; depth?: number }) {
  if (value === null || value === undefined || value === "") return <span className="faint">Nothing</span>;
  if (typeof value === "string") return value.length > 60 || value.includes("\n") ? <Markdown text={value} /> : <span>{inline(value)}</span>;
  if (typeof value !== "object") return <span>{say(value)}</span>;
  if (Array.isArray(value)) {
    if (!value.length) return <span className="faint">None</span>;
    if (value.every((v) => v && typeof v === "object" && !Array.isArray(v))) {
      const rows = value.slice(0, MAX_ROWS) as Record<string, unknown>[];
      const keys = Array.from(new Set(rows.flatMap((r) => Object.keys(r)))).slice(0, 12);
      return (
        <div className="rv-table prose">
          <DataTable head={keys.map(humanKey)} body={rows.map((r) => keys.map((k) => say(r[k])))} cell={(t) => inline(t)} />
          {value.length > MAX_ROWS ? <p className="faint">Showing the first {MAX_ROWS} of {value.length}.</p> : null}
        </div>
      );
    }
    return (
      <ul className="rv-list">
        {value.slice(0, MAX_ROWS).map((v, i) => (
          <li key={i}>{plain(v) || depth > 2 ? inline(say(v)) : <ReadableValue value={v} depth={depth + 1} />}</li>
        ))}
      </ul>
    );
  }
  const entries = Object.entries(value as object);
  if (!entries.length) return <span className="faint">None</span>;
  return (
    <dl className="rv-dl">
      {entries.map(([k, v]) => (
        <div key={k} className={plain(v) || depth > 2 ? "rv-row" : "rv-row rv-block"}>
          <dt>{humanKey(k)}</dt>
          <dd>{depth > 2 ? inline(say(v)) : <ReadableValue value={v} depth={depth + 1} />}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Text that may be JSON, folded after a few lines. */
export function ReadableText({ text, lines = 8 }: { text: string; lines?: number }) {
  const [open, setOpen] = useState(false);
  const data = jsonOf(text);
  if (data !== undefined) return <ReadableValue value={data} />;
  const long = text.length > lines * 90 || text.split("\n").length > lines;
  return (
    <div>
      <div className={long && !open ? "rv-clip" : undefined}>
        <Markdown text={text} />
      </div>
      {long ? (
        <button type="button" className="link-btn" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "Show less" : "Show all"}
        </button>
      ) : null}
    </div>
  );
}
