"use client";

// A small left-to-right picture of a workflow for chat cards: the same icons and order as the canvas, no editing.

import type { ReactNode } from "react";
import { WfIcon } from "./WorkflowIcons";

export type DiagramStep = { name: string; who?: string; type?: string };

export function triggerIcon(text: string): string {
  const t = text.toLowerCase();
  if (t.includes("webhook")) return "webhook";
  if (t.includes("mail arrives")) return "mail";
  if (t.includes("before each meeting")) return "meeting";
  if (t.startsWith("when http") || t.includes("the page")) return "page";
  if (t.startsWith("when you")) return "manual";
  return "schedule";
}

function Tile({ icon, name, sub, tone }: { icon: string; name: string; sub?: string; tone: string }) {
  return (
    <span className={`wfd-node wfd-${tone}`}>
      <span className="wfd-tile">
        <WfIcon name={icon} size={20} />
      </span>
      <span className="wfd-name">{name}</span>
      {sub ? <span className="wfd-sub">{sub}</span> : null}
    </span>
  );
}

const Line = ({ dashed }: { dashed?: boolean }) => <span className={`wfd-line${dashed ? " dashed" : ""}`} aria-hidden />;

export function WorkflowDiagram({ mode, trigger, steps, lead }: { mode: string; trigger: string; steps: DiagramStep[]; lead?: { name: string } | null }) {
  const tile = (s: DiagramStep, i: number): ReactNode => (
    <Tile key={`${s.name}-${i}`} icon={s.type && s.type !== "agent" ? s.type : "agent"} name={s.name} sub={s.type && s.type !== "agent" ? undefined : s.who} tone={s.type && s.type !== "agent" ? "block" : "agent"} />
  );
  const stack = <span className="wfd-stack">{steps.map(tile)}</span>;
  const said = mode === "sequential" || mode === "single" ? steps.map((s) => s.name).join(", then ") : `${lead?.name || mode}: ${steps.map((s) => s.name).join(", ")}`;
  return (
    <div className="wfd" role="img" aria-label={`${trigger}: ${said}, then the result`}>
      <Tile icon={triggerIcon(trigger)} name="Start" sub={trigger} tone="trigger" />
      <Line />
      {mode === "parallel" ? (
        <>
          {stack}
          <Line />
          <Tile icon="merge" name={lead?.name || "Merge"} tone="lead" />
          <Line />
        </>
      ) : mode === "router" || mode === "supervisor" ? (
        <>
          <Tile icon={mode} name={lead?.name || (mode === "router" ? "Router" : "Supervisor")} sub={mode === "router" ? "picks one" : "hands out tasks"} tone="lead" />
          <Line dashed />
          {stack}
          <Line dashed />
        </>
      ) : (
        steps.map((s, i) => (
          <span key={i} className="wfd-pair">
            {tile(s, i)}
            <Line />
          </span>
        ))
      )}
      <Tile icon="result" name="Result" tone="result" />
    </div>
  );
}
