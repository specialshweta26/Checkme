"use client";

import { FormEvent, useEffect, useState } from "react";

export type Goal = {
  id: string;
  text: string;
  status: "active" | "proposed" | "done" | "retired";
  source: "user" | "agent" | "reflect";
  note?: string;
  headline?: string;
};

type Proposal = { id: number; op: "done" | "retire" | "reword"; goal_id: string; goal_text: string; text: string; why: string };

const OP_LABEL: Record<Proposal["op"], string> = { done: "Mark done", retire: "Retire", reword: "Reword" };

/** Long-term goals on the Daily Digest (docs/GOALS.md): what the user is working toward. Every agent reads the active ones.
 * Goals an agent suggested wait here for Accept; nothing an agent proposes goes live on its own. */
export function GoalsPanel({ onActive }: { onActive?: (count: number) => void } = {}) {
  const [goals, setGoals] = useState<Goal[]>([]);
  const [max, setMax] = useState(12);
  const [text, setText] = useState("");
  const [editing, setEditing] = useState<string>("");
  const [draft, setDraft] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [proposals, setProposals] = useState<Proposal[]>([]);
  const [reflectNote, setReflectNote] = useState("");

  async function load() {
    const res = await fetch("/api/goals", { credentials: "include" });
    const data = await res.json().catch(() => ({}));
    if (res.ok) {
      const rows: Goal[] = Array.isArray(data.goals) ? data.goals : [];
      setGoals(rows);
      onActive?.(rows.filter((g) => g.status === "active").length);
      if (data.max_active) setMax(data.max_active);
      setLoaded(true);
    }
    const more = await fetch("/api/goals/proposals", { credentials: "include" }).catch(() => null);
    if (more && more.ok) {
      const d = await more.json().catch(() => ({}));
      setProposals(Array.isArray(d.proposals) ? d.proposals : []);
    }
  }

  async function decide(id: number, verb: "accept" | "dismiss") {
    setBusy(true);
    setError("");
    try {
      const res = await fetch(`/api/goals/proposals/${id}/${verb}`, { method: "POST", credentials: "include" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) setError(typeof data.detail === "string" ? data.detail : "That didn't save.");
      await load();
    } finally {
      setBusy(false);
    }
  }

  async function suggest() {
    setBusy(true);
    setError("");
    setReflectNote("");
    try {
      const res = await fetch("/api/goals/reflect", { method: "POST", credentials: "include" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) setError(typeof data.detail === "string" ? data.detail : "Couldn't suggest changes now.");
      else setReflectNote(data.reason || (data.proposed ? "Suggestions are above. Nothing changes until you accept." : "No changes to suggest. Your goals look current."));
      await load();
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    load();
    const timer = window.setInterval(load, 60000);
    return () => window.clearInterval(timer);
  }, []);

  async function send(url: string, method: string, body: object) {
    setBusy(true);
    setError("");
    try {
      const res = await fetch(url, {
        method,
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setError(typeof data.detail === "string" ? data.detail : "That didn't save. Try again.");
        return false;
      }
      await load();
      return true;
    } finally {
      setBusy(false);
    }
  }

  async function add(e: FormEvent) {
    e.preventDefault();
    const value = text.trim();
    if (!value) return;
    if (await send("/api/goals", "POST", { text: value })) setText("");
  }

  async function saveEdit(id: string) {
    const value = draft.trim();
    setEditing("");
    const current = goals.find((g) => g.id === id);
    if (!value || !current || value === current.text) return;
    await send(`/api/goals/${id}`, "PATCH", { text: value });
  }

  const active = goals.filter((g) => g.status === "active");
  const proposed = goals.filter((g) => g.status === "proposed");

  return (
    <section className="today-card goals-card" id="goals" aria-labelledby="goals-title">
      <header>
        <svg className="today-mark goal" width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden>
          <circle cx="12" cy="12" r="8" stroke="currentColor" strokeWidth="1.8" />
          <circle cx="12" cy="12" r="3.2" stroke="currentColor" strokeWidth="1.8" />
        </svg>
        <h2 id="goals-title">Goals</h2>
        {active.length > 0 ? <span className="today-count">{active.length}</span> : null}
        <span className="goals-hint">I plan these with you and check in. <a href="/goals">Open goals</a></span>
        {active.length > 0 ? (
          <button type="button" className="goals-suggest" disabled={busy} onClick={suggest}>
            Suggest changes
          </button>
        ) : null}
      </header>
      {reflectNote ? (
        <p className="goals-full" role="status">
          {reflectNote}
        </p>
      ) : null}
      {proposals.length > 0 ? (
        <ul className="goals-list goals-proposed" aria-label="Suggested changes">
          {proposals.map((p) => (
            <li key={p.id}>
              <span className="goals-tag">{OP_LABEL[p.op] || "Change"}</span>
              <span className="goals-text">
                {p.op === "reword" ? (
                  <>
                    {p.goal_text} → {p.text}
                  </>
                ) : (
                  p.goal_text
                )}
                <small>{p.why}</small>
              </span>
              <span className="goals-actions">
                <button type="button" className="goals-accept" disabled={busy} onClick={() => decide(p.id, "accept")}>
                  Accept
                </button>
                <button type="button" disabled={busy} onClick={() => decide(p.id, "dismiss")}>
                  Dismiss
                </button>
              </span>
            </li>
          ))}
        </ul>
      ) : null}
      {proposed.length > 0 ? (
        <ul className="goals-list goals-proposed" aria-label="Suggested goals">
          {proposed.map((goal) => (
            <li key={goal.id}>
              <span className="goals-tag">Suggested</span>
              <span className="goals-text">
                {goal.text}
                {goal.note ? <small>{goal.note}</small> : null}
              </span>
              <span className="goals-actions">
                <button type="button" className="goals-accept" disabled={busy} onClick={() => send(`/api/goals/${goal.id}`, "PATCH", { status: "active" })}>
                  Accept
                </button>
                <button type="button" disabled={busy} onClick={() => send(`/api/goals/${goal.id}`, "PATCH", { status: "retired" })}>
                  Dismiss
                </button>
              </span>
            </li>
          ))}
        </ul>
      ) : null}
      {active.length === 0 && loaded ? <p className="today-empty goals-empty">No goals yet. Add what you&apos;re working toward this year.</p> : null}
      {active.length > 0 ? (
        <ul className="goals-list" aria-label="Active goals">
          {active.map((goal) => (
            <li key={goal.id}>
              {editing === goal.id ? (
                <input
                  className="goals-edit"
                  value={draft}
                  autoFocus
                  aria-label="Edit goal"
                  maxLength={300}
                  onChange={(e) => setDraft(e.target.value)}
                  onBlur={() => saveEdit(goal.id)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") saveEdit(goal.id);
                    if (e.key === "Escape") setEditing("");
                  }}
                />
              ) : (
                <button
                  type="button"
                  className="goals-text goals-text-btn"
                  title="Edit"
                  onClick={() => {
                    setEditing(goal.id);
                    setDraft(goal.text);
                  }}
                >
                  {goal.text}
                  {goal.headline ? <small>{goal.headline}</small> : goal.source !== "user" ? <small>Added by a bot</small> : null}
                </button>
              )}
              <span className="goals-actions">
                <button type="button" aria-label={`Mark done: ${goal.text}`} title="Done" disabled={busy} onClick={() => send(`/api/goals/${goal.id}`, "PATCH", { status: "done" })}>
                  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" aria-hidden>
                    <path d="M6 12.5 10 16.5 18 8" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
                  </svg>
                </button>
                <button type="button" aria-label={`Retire: ${goal.text}`} title="Retire" disabled={busy} onClick={() => send(`/api/goals/${goal.id}`, "PATCH", { status: "retired" })}>
                  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" aria-hidden>
                    <path d="M7 7l10 10M17 7 7 17" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
                  </svg>
                </button>
              </span>
            </li>
          ))}
        </ul>
      ) : null}
      {active.length < max ? (
        <form className="goals-add" onSubmit={add}>
          <input value={text} maxLength={300} onChange={(e) => setText(e.target.value)} placeholder="Add a goal, and I'll write to you to plan it…" aria-label="Add a goal" />
          <button type="submit" disabled={busy || !text.trim()}>
            Add
          </button>
        </form>
      ) : (
        <p className="goals-full">{max} active goals is the most. Finish or retire one to add another.</p>
      )}
      {error ? <p className="today-error">{error}</p> : null}
    </section>
  );
}
