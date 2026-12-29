"use client";

import { useCallback, useEffect, useState } from "react";
import { Empty, Topic, Waiting } from "../components/Topic";
import css from "./digest.module.css";

// Emails that need the user's reply (apps/api/app/inbox/alerts.py), on the Daily Digest: key contacts, urgent mail and
// promises first, then the rest of the week's. Built from the inbox's own summary and draft; nothing goes out until Send.

type Mail = {
  id: string;
  subject: string;
  from: string;
  summary: string;
  draft: string;
  alert_reason: string;
  alert_label: string;
};

const SHOW = 4;
const REFRESH_MS = 60_000;

function senderName(from: string) {
  const name = (from || "").split("<")[0].replace(/"/g, "").trim();
  return name || (from || "").replace(/[<>]/g, "") || "Someone";
}

export function MailCards({ order, onCount }: { order: number; onCount?: (n: number) => void }) {
  const [mails, setMails] = useState<Mail[] | null>(null);
  const [error, setError] = useState("");
  const [expanded, setExpanded] = useState(false);

  const load = useCallback(() => {
    fetch("/api/inbox/alerts?every=true", { credentials: "include" })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error())))
      .then((d) => {
        setMails(d.alerts || []);
        setError("");
      })
      .catch(() => setError("Couldn't load your mail. It will try again in a minute."));
  }, []);

  useEffect(() => {
    load();
    const id = window.setInterval(load, REFRESH_MS);
    window.addEventListener("focus", load);
    return () => {
      window.clearInterval(id);
      window.removeEventListener("focus", load);
    };
  }, [load]);

  const all = mails || [];
  const count = all.length;
  useEffect(() => onCount?.(count), [count, onCount]);
  const visible = expanded ? all : all.slice(0, SHOW);
  return (
    <section className={css.card} style={{ ["--at" as string]: order }} aria-labelledby="digest-mail">
      <header className={css.head}>
        <Topic name="mail" />
        <h2 id="digest-mail">Emails to answer</h2>
        {all.length ? <span className={css.count}>{all.length}</span> : null}
        <a className={css.link} href="/inbox">Inbox</a>
      </header>
      {error ? <p className={css.err}>{error}</p> : null}
      {mails === null ? (error ? null : <Waiting />) : all.length === 0 ? <Empty topic="mail">No emails are waiting for your reply.</Empty> : null}
      {visible.map((m) => (
        <MailCard key={m.id} mail={m} onGone={() => setMails((rows) => (rows || []).filter((r) => r.id !== m.id))} />
      ))}
      {all.length > SHOW ? (
        <button type="button" className={css.btn} onClick={() => setExpanded((v) => !v)}>
          {expanded ? "Show fewer" : `Show ${all.length - SHOW} more`}
        </button>
      ) : null}
    </section>
  );
}

function MailCard({ mail, onGone }: { mail: Mail; onGone: () => void }) {
  const [open, setOpen] = useState(false);
  const [edit, setEdit] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState("");
  const draft = edit ?? mail.draft;

  async function post(path: string, body: Record<string, unknown>) {
    setBusy(true);
    setError("");
    const res = await fetch(`/api/inbox/${mail.id}${path}`, {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }).catch(() => null);
    setBusy(false);
    if (res?.ok) return true;
    const data = res ? await res.json().catch(() => ({})) : {};
    setError(typeof data.detail === "string" ? data.detail : "That didn't work. Try again, or open it in the inbox.");
    return false;
  }

  async function send() {
    if (!(await post("/send", { draft }))) return;
    setSent(true);
    window.setTimeout(onGone, 2500);
  }

  return (
    <article className={css.mail}>
      <div className={css.mailTop}>
        <span className={css.face} aria-hidden>{(senderName(mail.from).match(/[\p{L}\p{N}]/u)?.[0] || "?").toUpperCase()}</span>
        <strong>{senderName(mail.from)}</strong>
        {mail.alert_label ? <span className={`${css.tag} ${css[mail.alert_reason] || ""}`}>{mail.alert_label}</span> : null}
      </div>
      <p className={css.subject}>{mail.subject || "(no subject)"}</p>
      {mail.summary ? <p>{mail.summary}</p> : null}
      {error ? <p className={css.err}>{error}</p> : null}
      {sent ? (
        <p role="status">Sent.</p>
      ) : open ? (
        <>
          {edit !== null || !mail.draft ? (
            <textarea className="field" rows={5} aria-label="Your reply" placeholder="Write your reply" value={draft} onChange={(e) => setEdit(e.target.value)} />
          ) : (
            <div className={css.draft}>{mail.draft}</div>
          )}
          <div className={css.acts}>
            <button type="button" className={`${css.btn} ${css.main}`} disabled={busy || !draft.trim()} onClick={send}>{busy ? "Sending…" : "Send"}</button>
            {edit === null && mail.draft ? <button type="button" className={css.btn} onClick={() => setEdit(mail.draft)}>Edit</button> : null}
            <button type="button" className={css.btn} onClick={() => { setOpen(false); setEdit(null); }}>Close</button>
          </div>
        </>
      ) : (
        <div className={css.acts}>
          <button type="button" className={`${css.btn} ${css.main}`} onClick={() => setOpen(true)}>{mail.draft ? "Review reply" : "Write reply"}</button>
          <a className={css.btn} href={`/inbox?mail=${encodeURIComponent(mail.id)}`}>Open</a>
          <button type="button" className={css.btn} disabled={busy} title="Hide it here. The email stays in your inbox." onClick={async () => (await post("/alert", { state: "dismissed" })) && onGone()}>
            Not now
          </button>
        </div>
      )}
    </article>
  );
}
