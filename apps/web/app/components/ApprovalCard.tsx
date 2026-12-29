"use client";

import { Facts } from "./Needs";

type Prepared = { token: string; title: string; preview: any; kind?: string };

// The same fields, in the same order, as preview_lines in apps/api/app/approvals/service.py.
const FIELDS = ["summary", "to", "recipient", "subject", "repo", "branch", "pr", "amount", "url", "command", "title"];
const WORDS = ["body", "text", "message", "content"];

export function previewLines(preview: any): string[] {
  if (typeof preview === "string") return preview.trim() ? [preview.slice(0, 300)] : [];
  if (!preview || typeof preview !== "object") return [];
  const out: string[] = [];
  for (const key of FIELDS) {
    const v = preview[key];
    const text = Array.isArray(v) ? v.filter((x) => typeof x === "string").join(", ") : typeof v === "string" || typeof v === "number" ? String(v).trim() : "";
    if (text) out.push(`${key[0].toUpperCase()}${key.slice(1)}: ${text.slice(0, 200)}`);
  }
  return out.slice(0, 5);
}

const isHandoff = (p: Prepared) => p.kind === "handoff" || p.preview?.kind === "handoff";

/** What the agent prepared and stopped before doing: what it is, exactly what it contains, yes or no. Answering in the
 * chat's own words still works, and is how to change something first. */
export function ApprovalCard({ items, busy, onApprove, onDecline, onScreen }: { items: Prepared[]; busy: boolean; onApprove: () => void; onDecline: () => void; onScreen: () => void }) {
  if (items.some(isHandoff)) {
    return (
      <section className="ask-card" aria-label="Your turn">
        <h2>{items.find(isHandoff)?.title || "Your turn on the computer"}</h2>
        <p>Do this step yourself on the screen, then hand it back.</p>
        <div className="ask-acts"><button className="btn large" type="button" onClick={onScreen}>Open the screen</button></div>
      </section>
    );
  }
  return (
    <section className="ask-card" aria-label="Needs your yes" role="status">
      {items.map((p, i) => {
        const words = WORDS.map((k) => p.preview?.[k]).find((v) => typeof v === "string" && v.trim());
        return (
          <div key={p.token || i}>
            <h2>{(p.title || "Go ahead with this").replace(/[?.]+$/, "")}?</h2>
            <Facts lines={previewLines(p.preview)} />
            {words ? <div className="ask-words">{words}</div> : null}
          </div>
        );
      })}
      <div className="ask-acts">
        <button className="btn large" type="button" disabled={busy} onClick={onApprove}>{items.length > 1 ? `Approve all ${items.length}` : "Approve"}</button>
        <button className="btn large secondary" type="button" disabled={busy} onClick={onDecline}>Leave it</button>
        <span>Or say below what to change.</span>
      </div>
    </section>
  );
}
