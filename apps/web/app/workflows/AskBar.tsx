"use client";

// Build or change a workflow by describing it (docs/AGENT_BUILDER.md "From a prompt").

import { useRef, useState } from "react";
import { WfIcon } from "../components/WorkflowIcons";

const EXAMPLES: { icon: string; label: string; prompt: string }[] = [
  { icon: "schedule", label: "Morning brief", prompt: "Every weekday at 8:30, read my unread email and today's calendar, then send me a short brief: what needs a reply, what I'm meeting about and one suggested focus." },
  { icon: "mail", label: "Sort new requests", prompt: "When mail arrives from @customers.com, decide if it is billing, technical or sales, let the right agent draft a reply for me to approve, and log it." },
  { icon: "page", label: "Watch competitors", prompt: "Every Monday at 9, check three competitor pricing pages at the same time, compare them with last week and email me only what changed." },
  { icon: "database", label: "Low stock alert", prompt: "Every hour, check product stock, find items below 10 units that I haven't been told about yet, and message me a table with a reorder suggestion." },
  { icon: "handoff", label: "Agent team", prompt: "A supervisor plans a blog post on a topic I give it, a researcher gathers sources, a writer drafts it and an editor checks facts before I get the final version." },
  { icon: "knowledge", label: "Answer from documents", prompt: "When the webhook is called with a question, search our knowledge base, answer with sources, and say so if the documents don't cover it." },
];

export function BuildBox({ busy, onBuild, children }: { busy: boolean; onBuild: (prompt: string) => void; children?: React.ReactNode }) {
  const [text, setText] = useState("");
  const box = useRef<HTMLTextAreaElement>(null);
  const go = () => text.trim() && !busy && onBuild(text.trim());
  return (
    <section className="wfb" aria-label="Build a workflow from a description">
      <h2>What should run by itself?</h2>
      <div className="wfb-box">
        <textarea
          ref={box}
          rows={3}
          value={text}
          maxLength={4000}
          disabled={busy}
          aria-label="Describe the workflow"
          placeholder="Say when it starts, what should happen and where the result goes. Lumio draws the workflow and you adjust it."
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              go();
            }
          }}
        />
        <button className="btn" type="button" disabled={busy || !text.trim()} onClick={go}>
          {busy ? "Drawing your workflow…" : "Build workflow"}
        </button>
      </div>
      <div className="wfb-chips" role="group" aria-label="Examples">
        {EXAMPLES.map((x) => (
          <button
            key={x.label}
            type="button"
            className="wfb-chip"
            disabled={busy}
            onClick={() => {
              setText(x.prompt);
              box.current?.focus();
            }}
          >
            <WfIcon name={x.icon} size={15} /> {x.label}
          </button>
        ))}
      </div>
      {children}
    </section>
  );
}

export function ChangeBar({ busy, onAsk }: { busy: boolean; onAsk: (prompt: string) => Promise<boolean> }) {
  const [text, setText] = useState("");
  return (
    <form
      className="wfc-ask"
      onSubmit={async (e) => {
        e.preventDefault();
        if (text.trim() && !busy && (await onAsk(text.trim()))) setText("");
      }}
    >
      <WfIcon name="spark" size={17} />
      <input value={text} maxLength={4000} disabled={busy} aria-label="Describe a change to this workflow" placeholder="Describe a change, e.g. check facts before sending" onChange={(e) => setText(e.target.value)} />
      <button type="submit" className="btn small" disabled={busy || !text.trim()}>
        {busy ? "Changing…" : "Change"}
      </button>
    </form>
  );
}
