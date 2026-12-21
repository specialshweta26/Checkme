"use client";

// What a workflow asked its agent to do, in that step's conversation (apps/api/app/workflows/readable.py). The agent
// gets the full prompt; the chat shows this card: which workflow and step, the task, and what it was given.

import { WfIcon } from "./WorkflowIcons";
import { ReadableText, ReadableValue } from "./ReadableValue";

type Given = { text?: string; data?: unknown };
export type WorkflowStepBrief = {
  workflow: string;
  where: string;
  step: string;
  task: string;
  role?: string;
  input: Given | null;
  earlier: ({ name: string } & Given)[];
  notes: string[];
  item: Given | null;
  workflow_id?: string;
  run_id?: string;
};

function Value({ given }: { given: Given }) {
  return given.data !== undefined ? <ReadableValue value={given.data} /> : <ReadableText text={given.text || ""} />;
}

function Part({ label, open, children }: { label: string; open?: boolean; children: React.ReactNode }) {
  return (
    <details className="wfm-part" open={open}>
      <summary>{label}</summary>
      <div className="wfm-value">{children}</div>
    </details>
  );
}

export function WorkflowStepMessage({ brief }: { brief: WorkflowStepBrief }) {
  const href = brief.workflow_id ? `/workflows?id=${brief.workflow_id}${brief.run_id ? `&run=${brief.run_id}` : ""}` : "/workflows";
  return (
    <section className="wfm" aria-label={`Workflow step: ${brief.step}`}>
      <header className="wfm-head">
        <span className="wfm-icon" aria-hidden>
          <WfIcon name="flow" size={18} />
        </span>
        <span className="wfm-title">
          <strong>{brief.step}</strong>
          <span>
            {brief.where} · {brief.workflow}
          </span>
        </span>
        <a className="link-btn" href={href}>
          {brief.run_id ? "Open run" : "Open workflows"}
        </a>
      </header>
      <div className="wfm-task">
        <ReadableText text={brief.task} lines={5} />
      </div>
      {brief.item ? (
        <Part label="The item it worked on" open>
          <Value given={brief.item} />
        </Part>
      ) : null}
      {brief.input ? (
        <Part label="What the run started with">
          <Value given={brief.input} />
        </Part>
      ) : null}
      {brief.earlier.map((e, i) => (
        <Part key={`${e.name}-${i}`} label={`From “${e.name}”`}>
          <Value given={e} />
        </Part>
      ))}
      {brief.notes.length ? (
        <Part label={`Remembered from earlier runs (${brief.notes.length})`}>
          <ReadableText text={brief.notes.map((n) => `- ${n}`).join("\n")} />
        </Part>
      ) : null}
    </section>
  );
}
