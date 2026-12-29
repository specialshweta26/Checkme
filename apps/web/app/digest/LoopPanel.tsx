"use client";

import { useEffect, useState } from "react";
import { relativeTime } from "../lib";

type LoopNote = {
  id: number;
  kind: "note" | "escalate";
  goal_id: string;
  text: string;
  data: { job_id?: string; task?: string };
  status: string;
  created_at: string | null;
};

type LoopState = { enabled: boolean; ticked_at: string | null; ok_at: string | null; error: string; ticks: number };

/** The background loop on the Daily Digest (docs/GOALS.md): what it noticed about the user's goals, and the plans it proposed.
 * It never acts by itself: a plan waits on Approvals until the user starts it. */
export function LoopPanel({ hasGoals }: { hasGoals: boolean }) {
  const [state, setState] = useState<LoopState | null>(null);
  const [notes, setNotes] = useState<LoopNote[]>([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  async function load() {
    const res = await fetch("/api/goals/loop", { credentials: "include" }).catch(() => null);
    if (!res || !res.ok) return;
    const data = await res.json().catch(() => ({}));
    setState(data.state || null);
    setNotes(Array.isArray(data.notes) ? data.notes : []);
  }

  useEffect(() => {
    load();
    const timer = window.setInterval(load, 60000);
    return () => window.clearInterval(timer);
  }, []);

  async function toggle() {
    if (!state) return;
    setBusy(true);
    try {
      await fetch("/api/goals/loop/settings", {
        method: "PATCH",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: !state.enabled }),
      });
      await load();
    } finally {
      setBusy(false);
    }
  }

  async function runNow() {
    setBusy(true);
    setMessage("");
    try {
      const res = await fetch("/api/goals/loop/run", { method: "POST", credentials: "include" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) setMessage(typeof data.detail === "string" ? data.detail : "The check didn't run.");
      else if (data.error) setMessage(data.error);
      else setMessage(data.notes || data.escalated ? "Checked. New notes below." : "Checked. Nothing new for your goals.");
      await load();
    } finally {
      setBusy(false);
    }
  }

  async function dismiss(id: number) {
    setNotes((rows) => rows.filter((n) => n.id !== id));
    await fetch(`/api/goals/loop/notes/${id}`, {
      method: "PATCH",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status: "dismissed" }),
    }).catch(() => undefined);
  }

  if (!hasGoals && notes.length === 0) return null;
  const on = state ? state.enabled : true;

  return (
    <section className="today-card loop-card" aria-labelledby="loop-title">
      <header>
        <svg className="today-mark loop" width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden>
          <path d="M20 12a8 8 0 1 1-2.34-5.66M20 4v4h-4" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
        <h2 id="loop-title">Background check</h2>
        <span className="loop-when">
          {!on ? "Off" : state?.ticked_at ? `Checked ${relativeTime(state.ticked_at)}` : "Checks every 15 minutes"}
        </span>
        <span className="loop-actions">
          {on ? (
            <button type="button" disabled={busy} onClick={runNow}>
              Check now
            </button>
          ) : null}
          <button type="button" role="switch" aria-checked={on} aria-label="Background check" disabled={busy || !state} onClick={toggle} className={`loop-switch${on ? " on" : ""}`}>
            <span />
          </button>
        </span>
      </header>
      {state?.error && on ? <p className="loop-error">Last check didn&apos;t finish: {state.error}</p> : null}
      {message ? (
        <p className="loop-message" role="status">
          {message}
        </p>
      ) : null}
      {notes.length === 0 ? (
        <p className="today-empty loop-empty">
          {on ? "Nothing new for your goals. New mail, finished tasks and watches are weighed against them." : "The background check is off."}
        </p>
      ) : (
        <ul className="loop-list">
          {notes.map((note) => (
            <li key={note.id}>
              <span className={`loop-kind ${note.kind}`}>{note.kind === "escalate" ? "Plan" : "Note"}</span>
              <span className="loop-text">
                {note.text}
                <small>{relativeTime(note.created_at || undefined)}</small>
              </span>
              {note.kind === "escalate" ? (
                <a className="loop-open" href="/needs?show=approvals">
                  Review
                </a>
              ) : null}
              <button type="button" className="loop-dismiss" aria-label="Dismiss note" onClick={() => dismiss(note.id)}>
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" aria-hidden>
                  <path d="M7 7l10 10M17 7 7 17" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
                </svg>
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
