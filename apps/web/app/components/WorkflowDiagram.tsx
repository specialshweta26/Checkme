"use client";

// A small left-to-right picture of a workflow for chat cards: the same icons and order as the canvas, no editing.

import type { ReactNode } from "react";
import { WfIcon } from "./WorkflowIcons";

export type DiagramStep = { name: string; who?: string; type?: string; app?: string; id?: string; after?: string[] };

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
    <Tile key={`${s.name}-${i}`} icon={s.app ? `app:${s.app}` : s.type && s.type !== "agent" ? s.type : "agent"} name={s.name} sub={s.app || (s.type && s.type !== "agent" ? undefined : s.who)} tone={s.app || (s.type && s.type !== "agent") ? "block" : "agent"} />
  );
  // A flow: one column per level, a step one further than the furthest step it runs after.
  const level = new Map<string, number>();
  const depth = (id: string, trail: string[]): number => {
    if (level.has(id)) return level.get(id)!;
    if (trail.includes(id)) return 0;
    const from = (steps.find((s) => s.id === id)?.after || []).filter((a) => steps.some((s) => s.id === a));
    const n = 1 + Math.max(0, ...from.map((a) => depth(a, [...trail, id])));
    level.set(id, n);
    return n;
  };
  const columns: DiagramStep[][] = [];
  if (mode === "flow") steps.forEach((s) => (columns[depth(s.id || "", []) - 1] ||= []).push(s));
  const stack = <span className="wfd-stack">{steps.map(tile)}</span>;
  const said = mode === "sequential" || mode === "single" || mode === "flow" ? steps.map((s) => s.name).join(", then ") : `${lead?.name || mode}: ${steps.map((s) => s.name).join(", ")}`;
  return (
    <div className="wfd" role="img" aria-label={`${trigger}: ${said}, then the result`}>
      <Tile icon={triggerIcon(trigger)} name="Start" sub={trigger} tone="trigger" />
      <Line />
      {mode === "flow" ? (
        columns.filter(Boolean).map((c, i) => (
          <span key={i} className="wfd-pair">
            {c.length > 1 ? <span className="wfd-stack">{c.map(tile)}</span> : tile(c[0], 0)}
            <Line />
          </span>
        ))
      ) : mode === "parallel" ? (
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
