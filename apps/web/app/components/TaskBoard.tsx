"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { SelectBox } from "./SelectBox";

export type Card = {
  id: string;
  title: string;
  status: Status;
  plan: string;
  acceptance: string;
  assignee: string;
  notes: string;
  evidence: string;
  created_by: "user" | "agent";
};

type Status = "todo" | "in_progress" | "awaiting_approval" | "ready" | "blocked" | "done" | "rejected";

const LABEL: Record<Status, string> = {
  todo: "To do",
  in_progress: "In progress",
  awaiting_approval: "Needs your OK",
  ready: "Ready",
  blocked: "Blocked",
  done: "Done",
  rejected: "Rejected",
};
const ORDER: Status[] = ["awaiting_approval", "in_progress", "blocked", "ready", "todo", "done", "rejected"];
const CLOSED: Status[] = ["done", "rejected"];

/** Loads a conversation's board and keeps it fresh while a turn runs (the agent edits it too). */
export function useBoard(sessionId: string | null, refreshKey: number) {
  const [cards, setCards] = useState<Card[]>([]);
  const load = useCallback(async () => {
    if (!sessionId) {
      setCards([]);
      return;
    }
    const res = await fetch(`/api/goals/board/${sessionId}`, { credentials: "include" }).catch(() => null);
    if (!res || !res.ok) return;
    const data = await res.json().catch(() => ({}));
    setCards(Array.isArray(data.cards) ? data.cards : []);
  }, [sessionId]);
  useEffect(() => {
    void load();
  }, [load, refreshKey]);
  return { cards, reload: load };
}

export function BoardIcon() {
  return (
    <svg width="17" height="17" viewBox="0 0 24 24" fill="none" aria-hidden>
      <rect x="4" y="4.5" width="16" height="15" rx="3" stroke="currentColor" strokeWidth="1.7" />
      <path d="M8 9.5h3M8 13h6M8 16.5h4" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
    </svg>
  );
}

/** The conversation's shared task board (docs/GOALS.md): the user and the agent edit the same cards. Opens as a
 * drawer on the right; on phones it covers the screen. The agent can't delete cards or approve its own. */
export function TaskBoard({
  sessionId,
  cards,
  reload,
  onClose,
}: {
  sessionId: string | null;
  cards: Card[];
  reload: () => Promise<void>;
  onClose: () => void;
}) {
  const [title, setTitle] = useState("");
  const [open, setOpen] = useState<string>("");
  const [showClosed, setShowClosed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  async function call(path: string, method: string, body?: object) {
    if (!sessionId) return false;
    setBusy(true);
    setError("");
    try {
      const res = await fetch(`/api/goals/board/${sessionId}${path}`, {
        method,
        credentials: "include",
        headers: body ? { "Content-Type": "application/json" } : undefined,
        body: body ? JSON.stringify(body) : undefined,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setError(typeof data.detail === "string" ? data.detail : "That didn't save.");
        return false;
      }
      await reload();
      return true;
    } finally {
      setBusy(false);
    }
  }

  async function add(e: FormEvent) {
    e.preventDefault();
    const value = title.trim();
    if (!value) return;
    if (await call("", "POST", { title: value })) setTitle("");
  }

  const live = cards.filter((c) => !CLOSED.includes(c.status));
  const closed = cards.filter((c) => CLOSED.includes(c.status));
  const sorted = [...live].sort((a, b) => ORDER.indexOf(a.status) - ORDER.indexOf(b.status));

  return (
    <>
      <button type="button" className="board-scrim" aria-label="Close board" onClick={onClose} />
      <aside className="board-panel" aria-label="Task board">
        <header className="board-head">
          <BoardIcon />
          <h2>Task board</h2>
          <span className="board-sub">{live.length} open</span>
          <button type="button" className="board-close" aria-label="Close board" onClick={onClose}>
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden>
              <path d="M7 7l10 10M17 7 7 17" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
            </svg>
          </button>
        </header>
        {!sessionId ? (
          <p className="board-empty">Send a message first; the board belongs to this conversation.</p>
        ) : (
          <>
            <form className="board-add" onSubmit={add}>
              <input value={title} maxLength={300} onChange={(e) => setTitle(e.target.value)} placeholder="Add a card…" aria-label="New card title" />
              <button type="submit" disabled={busy || !title.trim()}>
                Add
              </button>
            </form>
            {error ? <p className="board-error">{error}</p> : null}
            {cards.length === 0 ? <p className="board-empty">No cards yet. Add one, or ask the bot to plan the work here.</p> : null}
            <ul className="board-list">
              {sorted.map((card) => (
                <CardRow key={card.id} card={card} open={open === card.id} busy={busy} onToggle={() => setOpen(open === card.id ? "" : card.id)} call={call} />
              ))}
            </ul>
            {closed.length > 0 ? (
              <>
                <button type="button" className="board-closed-toggle" aria-expanded={showClosed} onClick={() => setShowClosed((v) => !v)}>
                  {showClosed ? "Hide" : "Show"} {closed.length} finished
                </button>
                {showClosed ? (
                  <ul className="board-list board-list-closed">
                    {closed.map((card) => (
                      <CardRow key={card.id} card={card} open={open === card.id} busy={busy} onToggle={() => setOpen(open === card.id ? "" : card.id)} call={call} />
                    ))}
                  </ul>
                ) : null}
              </>
            ) : null}
          </>
        )}
      </aside>
    </>
  );
}

function CardRow({
  card,
  open,
  busy,
  onToggle,
  call,
}: {
  card: Card;
  open: boolean;
  busy: boolean;
  onToggle: () => void;
  call: (path: string, method: string, body?: object) => Promise<boolean>;
}) {
  const [notes, setNotes] = useState(card.notes);
  useEffect(() => setNotes(card.notes), [card.notes]);
  const details: [string, string][] = [
    ["Plan", card.plan],
    ["Done when", card.acceptance],
    ["Evidence", card.evidence],
  ];
  return (
    <li className={`board-card status-${card.status}`}>
      <div className="board-card-top">
        <button type="button" className="board-card-title" aria-expanded={open} onClick={onToggle}>
          <span className="board-id">{card.id}</span>
          <span>{card.title}</span>
        </button>
        <SelectBox
          className="board-status"
          value={card.status}
          disabled={busy}
          aria-label={`Status of ${card.title}`}
          onChange={(e) => call(`/${card.id}`, "PATCH", { status: e.target.value })}
        >
          {(Object.keys(LABEL) as Status[]).map((s) => (
            <option key={s} value={s}>
              {LABEL[s]}
            </option>
          ))}
        </SelectBox>
      </div>
      <div className="board-card-meta">
        {card.assignee ? <span>@{card.assignee}</span> : null}
        {card.created_by === "agent" ? <span>Added by the bot</span> : null}
      </div>
      {card.status === "awaiting_approval" ? (
        <div className="board-approve">
          <button type="button" className="board-primary" disabled={busy} onClick={() => call(`/${card.id}`, "PATCH", { status: "ready" })}>
            Approve
          </button>
          <button type="button" disabled={busy} onClick={() => call(`/${card.id}`, "PATCH", { status: "rejected" })}>
            Reject
          </button>
        </div>
      ) : null}
      {open ? (
        <div className="board-card-body">
          {details
            .filter(([, v]) => v)
            .map(([k, v]) => (
              <p key={k}>
                <strong>{k}</strong> {v}
              </p>
            ))}
          <label className="board-notes">
            <span>Notes</span>
            <textarea value={notes} rows={3} onChange={(e) => setNotes(e.target.value)} />
          </label>
          <div className="board-card-actions">
            <button type="button" disabled={busy || notes === card.notes} onClick={() => call(`/${card.id}`, "PATCH", { notes })}>
              Save notes
            </button>
            <button type="button" className="board-danger" disabled={busy} onClick={() => call(`/${card.id}`, "DELETE")}>
              Delete
            </button>
          </div>
        </div>
      ) : null}
    </li>
  );
}
