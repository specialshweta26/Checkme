"use client";

// The card under a chat reply that proposes a workflow, or a change to a saved one (apps/api/app/workflows/chat_tools.py).
// A new workflow is saved as a draft that is off; Save & enable is the only way to turn it on. A change isn't saved
// until Save change. Both buttons approve the card's token.

import { WorkflowDiagram } from "./WorkflowDiagram";

export type WorkflowProposal = {
  kind: "workflow_proposal" | "workflow_change";
  enabled?: boolean;
  id: string;
  name: string;
  description?: string;
  mode: string;
  trigger: string;
  lead?: { name: string; does: string } | null;
  steps: { id?: string; after?: string[]; name: string; type?: string; app?: string; who: string; does: string; extras?: string[] }[];
  link: string;
};

const MODE_WORDS: Record<string, string> = {
  flow: "Connected steps",
  single: "One agent",
  sequential: "Steps in order",
  parallel: "Steps at the same time, then merged",
  router: "Picks one step per input",
  supervisor: "A supervisor hands out tasks",
};

export function isWorkflowProposal(p: any): boolean {
  return p?.preview?.kind === "workflow_proposal" || p?.preview?.kind === "workflow_change";
}

export function WorkflowProposalCard({
  proposal,
  busy,
  onSave,
  onDismiss,
}: {
  proposal: WorkflowProposal;
  busy?: boolean;
  onSave: () => void;
  onDismiss: () => void;
}) {
  const change = proposal.kind === "workflow_change";
  const label = change ? "Changed workflow" : "Proposed workflow";
  const href = (() => {
    try {
      const u = new URL(proposal.link);
      return `${u.pathname}${u.search}`;
    } catch {
      return `/workflows?id=${proposal.id}`;
    }
  })();
  return (
    <section className="wf-proposal" aria-label={`${label}: ${proposal.name}`}>
      <div className="wf-proposal-head">
        <span className="wf-proposal-badge">{label}</span>
        <strong>{proposal.name}</strong>
      </div>
      {proposal.description ? <p className="wf-proposal-desc">{proposal.description}</p> : null}
      <p className="wf-proposal-meta">
        <span>{proposal.trigger}</span>
        <span aria-hidden>·</span>
        <span>{MODE_WORDS[proposal.mode] || proposal.mode}</span>
      </p>
      <WorkflowDiagram mode={proposal.mode} trigger={proposal.trigger} steps={proposal.steps} lead={proposal.lead} />
      <details className="wf-proposal-more">
        <summary>What each step does</summary>
      {proposal.lead && proposal.mode !== "parallel" ? (
        <p className="wf-proposal-lead">
          <strong>{proposal.lead.name}:</strong> {proposal.lead.does}
        </p>
      ) : null}
      <ol className="wf-proposal-steps">
        {proposal.steps.map((s, i) => (
          <li key={`${i}-${s.name}`}>
            <span className="wf-proposal-step-name">{s.name}</span>
            <span className="wf-proposal-who">{s.who}</span>
            <span className="wf-proposal-does">
              {s.does}
              {s.extras && s.extras.length ? <span className="faint"> ({s.extras.join(", ")})</span> : null}
            </span>
          </li>
        ))}
      </ol>
      {proposal.lead && proposal.mode === "parallel" ? (
        <p className="wf-proposal-lead">
          <strong>Then {proposal.lead.name}:</strong> {proposal.lead.does}
        </p>
      ) : null}
      </details>
      <p className="faint wf-proposal-note">
        {change
          ? `This is how it will look. Nothing changes until you save it.${proposal.enabled === undefined ? "" : ` Saving also turns it ${proposal.enabled ? "on" : "off"}.`}`
          : "Saved as a draft that is off. Nothing runs until you save and enable it."}
      </p>
      <div className="wf-proposal-actions">
        <button className="btn small" type="button" disabled={busy} onClick={onSave}>
          {change ? "Save change" : "Save & enable"}
        </button>
        <a className="btn small secondary" href={href}>
          {change ? "Open current" : "Open canvas"}
        </a>
        <button className="btn small secondary" type="button" disabled={busy} onClick={onDismiss}>
          Not now
        </button>
      </div>
    </section>
  );
}
