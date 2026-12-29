"use client";

import { useEffect, useState } from "react";

/**
 * A chat turn in flight: three typing dots and one short status, until the answer is ready. The agent's individual steps
 * aren't narrated here (background jobs keep their own timeline), except while it works on the computer: then the last few
 * are listed, so what happens on the screen beside the chat can be followed (docs/CHAT.md "Work view"). While the model writes its answer, the streamed draft
 * shows above the dots, so the reply appears as it is typed.
 */
const LONG_MS = 25_000;
const VERY_LONG_MS = 70_000;

export function thinkingStatus({ steps, draft, stopping, waitedMs }: { steps: string[]; draft: string; stopping: boolean; waitedMs: number }): string {
  if (stopping) return "Stopping";
  if (draft.trim()) return "Writing";
  if (waitedMs > VERY_LONG_MS) return "Still working, this one takes a little longer";
  if (waitedMs > LONG_MS) return "Working through it";
  return steps.some((s) => s && s !== "Done") ? "Processing" : "Thinking";
}

export function Thinking({
  steps = [],
  draft = "",
  stopping = false,
  stalled = false,
  listed = false,
}: {
  steps?: string[];
  draft?: string;
  stopping?: boolean;
  /** No update for a while (or the connection dropped): say so, so the row never looks stuck. */
  stalled?: boolean;
  /** List the last steps. */
  listed?: boolean;
}) {
  const [waitedMs, setWaited] = useState(0);
  useEffect(() => {
    const started = Date.now();
    const id = window.setInterval(() => setWaited(Date.now() - started), 1000);
    return () => window.clearInterval(id);
  }, []);
  const done = listed ? steps.filter((s, i) => s && s !== "Done" && s !== steps[i - 1]).slice(-5) : [];
  const status = thinkingStatus({ steps, draft, stopping, waitedMs });
  return (
    <div className="turn assistant">
      {draft.trim() ? <div className="think-draft">{draft}</div> : null}
      {done.length ? (
        <ol className="work-steps">
          {done.map((s, i) => <li key={`${i}-${s}`} className={i === done.length - 1 ? "now" : ""}>{s}</li>)}
        </ol>
      ) : null}
      <div className="typing" role="status" aria-live="polite">
        <span className="typing-dots" aria-hidden>
          <i />
          <i />
          <i />
        </span>
        <span className="typing-copy" key={status}>
          {status}
        </span>
      </div>
      {stalled && !stopping ? (
        <p className="think-stalled">No update for a while. It may still be working. Use Stop in the message box, or send a new message to redirect it.</p>
      ) : null}
    </div>
  );
}
