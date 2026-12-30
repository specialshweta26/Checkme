"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { postJSON } from "./AuthShell";
import { SelectBox } from "./SelectBox";

// A person's own privacy choices and requests (apps/api/app/privacy/routes.py, docs/PRIVACY.md), on Your data.

export type Notice = { published: boolean; version?: number; privacy?: string; terms?: string; published_at?: string };
type Ask = { id: string; kind: string; message: string; status: string; answer: string; created_at: string; due_at: string };
type Mine = {
  published: boolean;
  needed: boolean;
  withdrawn: boolean;
  consent: { action: string; version: number; at: string } | null;
  kinds: Record<string, string>;
  requests: Ask[];
};

export const day = (s?: string | null) => (s ? new Date(s).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : "");

export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

export async function loadNotice(): Promise<Notice | null> {
  try {
    const r = await fetch("/api/privacy/notice", { credentials: "include", cache: "no-store" });
    return r.ok ? await r.json() : null;
  } catch {
    return null;
  }
}

function useMine() {
  const [mine, setMine] = useState<Mine | null>(null);
  const load = useCallback(
    () =>
      fetch("/api/privacy/me", { credentials: "include", cache: "no-store" })
        .then((r) => (r.ok ? r.json() : null))
        .then(setMine)
        .catch(() => undefined),
    [],
  );
  useEffect(() => void load(), [load]);
  return { mine, load };
}

/** Consent: what was accepted, and taking it back. Shown once there is a notice. */
export function PrivacyChoices() {
  const { mine, load } = useMine();
  const [sure, setSure] = useState(false);
  const [error, setError] = useState("");
  if (!mine?.published) return null;

  async function withdraw() {
    const r = await postJSON("/api/privacy/withdraw", {});
    if (!r.ok) return setError(r.error);
    setSure(false);
    void load();
  }

  return (
    <div className="task-card">
      <div className="task-main stack">
        <strong>Your consent</strong>
        <span className="muted">
          {mine.withdrawn
            ? "You withdrew your consent, so Lumio has stopped working on your data. You can still download or delete it here."
            : mine.consent
              ? `You accepted version ${mine.consent.version} on ${day(mine.consent.at)}.`
              : "You haven't accepted the privacy notice yet."}{" "}
          <a className="auth-link" href="/privacy">Privacy notice</a> · <a className="auth-link" href="/terms">Terms of use</a>
        </span>
        {mine.needed ? (
          <div className="row"><a className="btn" href="/chat">Read and accept</a></div>
        ) : sure ? (
          <>
            <span>Lumio stops at once: no chats, reminders, workflows or mailbox checks until you accept again. Nothing is deleted.</span>
            <div className="row">
              <button className="btn danger" type="button" onClick={withdraw}>Withdraw my consent</button>
              <button className="btn secondary" type="button" onClick={() => setSure(false)}>Keep it</button>
            </div>
          </>
        ) : (
          <div className="row"><button className="btn secondary" type="button" onClick={() => setSure(true)}>Withdraw consent</button></div>
        )}
        {error ? <p className="err" role="alert">{error}</p> : null}
      </div>
    </div>
  );
}

/** Ask for something about your data, or complain, and read the answers. */
export function PrivacyRequests() {
  const { mine, load } = useMine();
  const [kind, setKind] = useState("access");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  if (!mine) return null;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setNote("");
    setError("");
    const r = await postJSON("/api/privacy/requests", { kind, message });
    setBusy(false);
    if (!r.ok) return setError(r.error);
    setMessage("");
    setNote(`Sent. You'll have an answer by ${day((r.data as { due_at?: string }).due_at)}, here and by email.`);
    void load();
  }

  return (
    <div className="task-card">
      <form className="task-main stack" onSubmit={submit}>
        <strong>Privacy requests and complaints</strong>
        <span className="muted">Ask to see, correct or erase data, name someone to act for you, or tell us something is wrong. A person answers.</span>
        <SelectBox value={kind} onChange={(e) => setKind(e.target.value)} aria-label="What it's about">
          {Object.entries(mine.kinds).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </SelectBox>
        <textarea className="field" rows={3} maxLength={4000} required aria-label="Your request" placeholder="What do you need?" value={message} onChange={(e) => setMessage(e.target.value)} />
        {error ? <p className="err" role="alert">{error}</p> : null}
        {note ? <p className="notice" role="status">{note}</p> : null}
        <div className="row"><button className="btn" type="submit" disabled={busy || !message.trim()}>{busy ? "Sending…" : "Send"}</button></div>
        {mine.requests.length ? (
          <ul className="privacy-asks">
            {mine.requests.map((r) => (
              <li key={r.id}>
                <span className="faint">{mine.kinds[r.kind] || r.kind} · {day(r.created_at)} · {r.status === "open" ? `answer by ${day(r.due_at)}` : "answered"}</span>
                <span>{r.message}</span>
                {r.answer ? <span className="privacy-answer">{r.answer}</span> : null}
              </li>
            ))}
          </ul>
        ) : null}
      </form>
    </div>
  );
}
