"use client";

import { useEffect, useState } from "react";
import { AttachmentWidget, type Attachment } from "../AttachmentWidget";

type FileName = { attachment_id: string; filename: string; size: number };

function size(bytes: number) {
  if (!bytes) return "";
  return bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** One email's attachments by name. A file is only fetched when it is opened; then it can be read, saved or summarized. */
export function MailFiles({ slug, messageId, known = [] }: { slug?: string; messageId?: string; known?: Attachment[] }) {
  const [files, setFiles] = useState<FileName[]>([]);
  const [opened, setOpened] = useState<Record<string, Attachment>>({});
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const have = known.length > 0;

  useEffect(() => {
    if (have || !slug || !messageId) return;
    let on = true;
    fetch(`/api/chat/mail/files?${new URLSearchParams({ slug, message_id: messageId })}`, { credentials: "include" })
      .then((r) => (r.ok ? r.json() : { files: [] }))
      .then((d) => on && setFiles(d.files || []))
      .catch(() => undefined); // the email itself still opens
    return () => {
      on = false;
    };
  }, [slug, messageId, have]);

  async function open(f: FileName) {
    if (opened[f.attachment_id]) {
      setOpened((all) => {
        const next = { ...all };
        delete next[f.attachment_id];
        return next;
      });
      return;
    }
    setBusy(f.attachment_id);
    setError("");
    try {
      const res = await fetch("/api/chat/mail/file", {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message_id: messageId, attachment_id: f.attachment_id, connector_slug: slug }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "That file couldn't be opened.");
      setOpened((all) => ({ ...all, [f.attachment_id]: data }));
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy("");
    }
  }

  if (have) return <AttachmentWidget items={known} />;
  if (!files.length) return null;
  return (
    <div className="mail-files">
      <div className="mail-files-row" role="group" aria-label="Attachments">
        {files.map((f) => (
          <button key={f.attachment_id} type="button" className="mail-file" aria-expanded={Boolean(opened[f.attachment_id])} disabled={busy === f.attachment_id} onClick={() => void open(f)}>
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
              <path d="m20 11.500-8.300 8.200a5.200 5.200 0 0 1-7.400-7.400l8.500-8.400a3.500 3.500 0 0 1 4.900 4.900l-8.400 8.400a1.700 1.700 0 0 1-2.500-2.500l7.700-7.600" />
            </svg>
            <span>{busy === f.attachment_id ? "Opening…" : f.filename}</span>
            {size(f.size) ? <small>{size(f.size)}</small> : null}
          </button>
        ))}
      </div>
      {error ? <p className="err">{error}</p> : null}
      {Object.keys(opened).length ? <AttachmentWidget items={Object.values(opened)} /> : null}
    </div>
  );
}
