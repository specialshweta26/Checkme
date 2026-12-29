"use client";

import { useState } from "react";
import type { Attachment } from "../AttachmentWidget";
import { MailFiles } from "./MailFiles";
import { IconMail } from "./Markdown";

export type MailThreadRef = {
  connector_slug?: string;
  thread_id?: string;
  message_id?: string;
  subject?: string;
  item_id?: string;
  from?: string;
  date?: string;
  /** null or missing: the mailbox didn't say. */
  has_attachments?: boolean | null;
  /** Other emails of the same conversation that the answer read. */
  thread_messages?: string[];
  /** The title of the item that sums up this notice together with others like it. */
  group?: string;
};

/** Whether a file came with this email, or with another one of its conversation. */
export function fileOf(file: Attachment, ref: MailThreadRef) {
  return Boolean(file.message_id) && (file.message_id === ref.message_id || Boolean(ref.thread_messages?.includes(file.message_id!)));
}

type ThreadMsg = {
  has_attachments?: boolean;
  message_id?: string;
  from?: string;
  to?: string;
  cc?: string;
  date?: string;
  subject?: string;
  body?: string;
};

export function mailRefsFromMeta(meta?: any): MailThreadRef[] {
  const rows = Array.isArray(meta?.mail_threads) ? meta.mail_threads : [];
  const refs = rows.filter((row: any) => row && (row.thread_id || row.message_id || row.item_id));
  if (refs.length) return refs;
  const args = meta?.source?.args || {};
  const slug = meta?.source?.connector_slug || "";
  if (args.thread_id || args.message_id) {
    return [{ connector_slug: slug, thread_id: args.thread_id, message_id: args.message_id }];
  }
  return [];
}

/** The emails behind an answer: one row each, saying which email it is, with a button that opens it right there. */
export function EmailThreadButton({ refs, label = "Read full email", files = [] }: { refs: MailThreadRef[]; label?: string; files?: Attachment[] }) {
  const usable = refs.filter((row) => row.item_id || row.thread_id || row.message_id);
  if (!usable.length) return null;
  return (
    <div className="email-thread-actions">
      {usable.map((row, i) => (
        <EmailThreadPanel key={`${row.item_id || row.thread_id || row.message_id}-${i}`} refData={row} label={label} files={files.filter((f) => fileOf(f, row))} />
      ))}
    </div>
  );
}

function senderName(from?: string) {
  return (from || "").split("<")[0].replace(/"/g, "").trim() || (from || "").replace(/[<>]/g, "");
}

function EmailThreadPanel({ refData, label, files }: { refData: MailThreadRef; label: string; files: Attachment[] }) {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [messages, setMessages] = useState<ThreadMsg[] | null>(null);
  const [subject, setSubject] = useState(refData.subject || "");
  const [slug, setSlug] = useState(refData.connector_slug || "");

  async function toggle() {
    if (open) {
      setOpen(false);
      return;
    }
    setOpen(true);
    if (messages) return;
    setLoading(true);
    setError("");
    try {
      const url = refData.item_id
        ? `/api/inbox/${refData.item_id}/thread`
        : `/api/chat/thread?${new URLSearchParams({
            slug: refData.connector_slug || "",
            thread_id: refData.thread_id || "",
            message_id: refData.message_id || "",
          })}`;
      const res = await fetch(url, { credentials: "include" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const detail = typeof data.detail === "string" ? data.detail : data.detail?.[0]?.msg;
        throw new Error(detail || "Could not load the full email");
      }
      setSubject(data.subject || refData.subject || "");
      setSlug(data.connector_slug || refData.connector_slug || "");
      setMessages(data.messages || []);
    } catch (err: any) {
      setError(err.message || "Could not load the full email");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="email-thread">
      <button className="email-row" type="button" aria-expanded={open} onClick={toggle}>
        <span className="email-row-icon"><IconMail size={18} /></span>
        <span className="email-row-copy">
          <strong>{subject || "The email behind this answer"}</strong>
          {refData.from || refData.date ? <small>{[senderName(refData.from), refData.date].filter(Boolean).join(" · ")}</small> : null}
        </span>
        <span className="email-row-go">{open ? "Close" : label}</span>
      </button>
      {refData.has_attachments === false && !files.length ? null : <MailFiles slug={refData.connector_slug} messageId={refData.message_id} known={files} />}
      {open ? (
        <div className="email-full">
          {loading ? <p className="muted">Loading the full thread…</p> : null}
          {error ? <p className="err">{error}</p> : null}
          {(messages || []).map((msg, i) => (
            <article key={msg.message_id || i} className="email-msg">
              <p className="email-msg-meta">
                {msg.from || "Unknown sender"}
                {msg.date ? ` · ${msg.date}` : ""}
                {msg.to ? ` · To ${msg.to}` : ""}
              </p>
              <pre className="email-msg-body">{msg.body || "(no body)"}</pre>
              {msg.has_attachments && msg.message_id !== refData.message_id ? <MailFiles slug={slug} messageId={msg.message_id} /> : null}
            </article>
          ))}
          {!loading && !error && messages && messages.length === 0 ? <p className="muted">No messages in this thread.</p> : null}
        </div>
      ) : null}
    </div>
  );
}
