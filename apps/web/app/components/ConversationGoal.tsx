"use client";

import { FormEvent, useEffect, useState } from "react";

export type ThreadGoal = {
  objective: string;
  status: "active" | "paused" | "budget_limited" | "complete";
  budget_tokens: number;
  used_tokens: number;
  left_tokens: number | null;
  summary: string;
};

const STATUS_LABEL: Record<ThreadGoal["status"], string> = {
  active: "Active",
  paused: "Paused",
  budget_limited: "Budget used up",
  complete: "Complete",
};

function tokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(n >= 10_000_000 ? 0 : 1)}M`;
  if (n >= 1000) return `${Math.round(n / 1000)}k`;
  return String(n);
}

/** The conversation's one goal (docs/GOALS.md): objective, status and optional token budget. Shown as a slim bar
 * under the chat header; "Set a goal" opens a small form. Over budget, the chat holds new work until the user raises
 * the budget, pauses or finishes the goal here. */
export function ConversationGoal({ sessionId, refreshKey }: { sessionId: string | null; refreshKey: number }) {
  const [goal, setGoal] = useState<ThreadGoal | null>(null);
  const [editing, setEditing] = useState(false);
  const [objective, setObjective] = useState("");
  const [budget, setBudget] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setEditing(false);
    setError("");
    if (!sessionId) {
      setGoal(null);
      return;
    }
    let stop = false;
    fetch(`/api/goals/thread/${sessionId}`, { credentials: "include" })
      .then((r) => (r.ok ? r.json() : { goal: null }))
      .then((data) => {
        if (!stop) setGoal(data.goal || null);
      })
      .catch(() => undefined);
    return () => {
      stop = true;
    };
  }, [sessionId, refreshKey]);

  async function call(method: string, body?: object) {
    if (!sessionId) return;
    setBusy(true);
    setError("");
    try {
      const res = await fetch(`/api/goals/thread/${sessionId}`, {
        method,
        credentials: "include",
        headers: body ? { "Content-Type": "application/json" } : undefined,
        body: body ? JSON.stringify(body) : undefined,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setError(typeof data.detail === "string" ? data.detail : "That didn't save.");
        return;
      }
      setGoal(method === "DELETE" ? null : data.goal || null);
      setEditing(false);
    } finally {
      setBusy(false);
    }
  }

  function open() {
    setObjective(goal?.objective || "");
    setBudget(goal?.budget_tokens ? String(goal.budget_tokens) : "");
    setEditing(true);
  }

  function save(e: FormEvent) {
    e.preventDefault();
    const value = objective.trim();
    if (!value) return;
    const n = budget.trim() ? Math.max(0, Math.round(Number(budget.replace(/[, _]/g, "")))) : 0;
    if (Number.isNaN(n)) {
      setError("The budget is a number of tokens.");
      return;
    }
    if (goal && value === goal.objective) void call("PATCH", { budget_tokens: n });
    else void call("PUT", { objective: value, budget_tokens: n });
  }

  if (!sessionId) return null;

  if (editing) {
    return (
      <form className="cgoal cgoal-form" onSubmit={save}>
        <label className="cgoal-field">
          <span>Goal for this chat</span>
          <input value={objective} autoFocus maxLength={500} onChange={(e) => setObjective(e.target.value)} placeholder="e.g. A launch plan the team can sign off" />
        </label>
        <label className="cgoal-field cgoal-budget">
          <span>Token budget</span>
          <input value={budget} inputMode="numeric" onChange={(e) => setBudget(e.target.value)} placeholder="None" aria-describedby="cgoal-budget-hint" />
        </label>
        <div className="cgoal-actions">
          <button type="submit" className="cgoal-primary" disabled={busy || !objective.trim()}>
            Save
          </button>
          <button type="button" onClick={() => setEditing(false)}>
            Cancel
          </button>
          {goal ? (
            <button type="button" className="cgoal-quiet" disabled={busy} onClick={() => call("DELETE")}>
              Remove goal
            </button>
          ) : null}
        </div>
        <p id="cgoal-budget-hint" className="cgoal-hint">
          Over the budget, the chat stops and asks before doing more.
        </p>
        {error ? <p className="cgoal-error">{error}</p> : null}
      </form>
    );
  }

  if (!goal) {
    return (
      <div className="cgoal cgoal-empty">
        <button type="button" className="cgoal-set" onClick={open}>
          <TargetIcon /> Set a goal for this chat
        </button>
      </div>
    );
  }

  const pct = goal.budget_tokens ? Math.min(100, Math.round((goal.used_tokens / goal.budget_tokens) * 100)) : 0;
  return (
    <div className={`cgoal cgoal-${goal.status}`} role="region" aria-label="Goal for this chat">
      <TargetIcon />
      <div className="cgoal-copy">
        <button type="button" className="cgoal-objective" onClick={open} title="Edit goal">
          {goal.objective}
        </button>
        <span className="cgoal-meta">
          <span className="cgoal-status">{STATUS_LABEL[goal.status]}</span>
          {goal.budget_tokens ? (
            <span className="cgoal-meter" title={`${goal.used_tokens.toLocaleString()} of ${goal.budget_tokens.toLocaleString()} tokens`}>
              <span className="cgoal-track" aria-hidden>
                <span style={{ width: `${pct}%` }} />
              </span>
              {tokens(goal.used_tokens)} / {tokens(goal.budget_tokens)}
            </span>
          ) : (
            <span>{tokens(goal.used_tokens)} tokens used</span>
          )}
          {goal.status === "complete" && goal.summary ? <span className="cgoal-summary">{goal.summary}</span> : null}
        </span>
      </div>
      <div className="cgoal-actions">
        {goal.status === "budget_limited" ? (
          <button type="button" className="cgoal-primary" disabled={busy} onClick={() => call("PATCH", { budget_tokens: Math.max(goal.budget_tokens * 2, goal.used_tokens + 10000) })}>
            Raise budget
          </button>
        ) : null}
        {goal.status === "active" ? (
          <button type="button" disabled={busy} onClick={() => call("PATCH", { status: "paused" })}>
            Pause
          </button>
        ) : null}
        {goal.status === "paused" || goal.status === "complete" ? (
          <button type="button" disabled={busy} onClick={() => call("PATCH", { status: "active" })}>
            Resume
          </button>
        ) : null}
        {goal.status !== "complete" ? (
          <button type="button" disabled={busy} onClick={() => call("PATCH", { status: "complete" })}>
            Done
          </button>
        ) : null}
      </div>
      {error ? <p className="cgoal-error">{error}</p> : null}
    </div>
  );
}

function TargetIcon() {
  return (
    <svg className="cgoal-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" aria-hidden>
      <circle cx="12" cy="12" r="8" stroke="currentColor" strokeWidth="1.8" />
      <circle cx="12" cy="12" r="3.2" stroke="currentColor" strokeWidth="1.8" />
    </svg>
  );
}
