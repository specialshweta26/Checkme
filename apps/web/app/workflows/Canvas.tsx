"use client";

// The workflow canvas (docs/AGENT_BUILDER.md "Canvas"): a graph of the trigger, the steps and the lead step, with the
// edges each mode implies (in order, side by side then merged, one of, handed out by a supervisor), conditions and
// loops, and the latest run's status on every node. Nodes can be dragged; positions are saved in options.layout.
// Editing stays in the step form: clicking a node opens it.

import { useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";
import type { StepRecord, Workflow, WorkflowRun, WorkflowStep } from "../lib";

const W = 200;
const H = 88;
const GAP_X = 40;
const GAP_Y = 56;
const PAD = 24;

type Pos = { x: number; y: number };
type Node = { id: string; kind: "trigger" | "step" | "lead" | "result"; title: string; sub: string; step?: WorkflowStep; index?: number; tags: string[] };
type Edge = { from: string; to: string; label?: string; dashed?: boolean; both?: boolean; bypass?: boolean };

const STATUS_WORD: Record<string, string> = {
  pending: "Waiting",
  queued: "Queued",
  running: "Running",
  retrying: "Retrying",
  succeeded: "Done",
  failed: "Failed",
  skipped: "Skipped",
  needs_approval: "Needs approval",
  waiting_approval: "Paused for approval",
  awaiting_approval: "Waiting for your OK",
};

const BLOCK_WORD: Record<string, string> = { code: "Code", transform: "Transform", dedup: "Skip seen items", sub_workflow: "Run a workflow", merge: "Merge" };

function graph(wf: Workflow, agentName: (id?: string | null) => string): { nodes: Node[]; edges: Edge[] } {
  const lead = wf.merge;
  const nodes: Node[] = [{ id: "trigger", kind: "trigger", title: "Trigger", sub: wf.trigger_label || "When you run it", tags: [] }];
  const edges: Edge[] = [];
  const steps = wf.mode === "single" ? wf.steps.slice(0, 1) : wf.steps;
  steps.forEach((s, i) => {
    const block = s.type && s.type !== "agent" ? BLOCK_WORD[s.type] || s.type : "";
    const tags = [
      ...(s.condition ? ["if"] : []),
      ...(s.for_each ? ["for each"] : []),
      ...(s.output_schema ? ["JSON"] : []),
      ...(s.retry ? [`retry ×${s.retry.attempts}`] : []),
    ];
    nodes.push({ id: s.id || `s${i + 1}`, kind: "step", title: s.name || `Step ${i + 1}`, sub: block || agentName(s.agent_id), step: s, index: i, tags });
  });
  const ids = steps.map((s, i) => s.id || `s${i + 1}`);
  const condLabel = (s: WorkflowStep) => (s.condition ? `if ${s.condition.type === "field" ? s.condition.path : s.condition.value}`.slice(0, 28) : undefined);
  if (wf.mode === "parallel" && lead) {
    nodes.push({ id: "merge", kind: "lead", title: lead.name || "Merge", sub: agentName(lead.agent_id), tags: [] });
    steps.forEach((s, i) => {
      edges.push({ from: "trigger", to: ids[i], label: condLabel(s), dashed: !!s.condition });
      edges.push({ from: ids[i], to: "merge" });
    });
    edges.push({ from: "merge", to: "result" });
  } else if ((wf.mode === "router" || wf.mode === "supervisor") && lead) {
    const id = wf.mode;
    nodes.splice(1, 0, { id, kind: "lead", title: lead.name || (id === "router" ? "Router" : "Supervisor"), sub: id === "router" ? "Quick decision" : agentName(lead.agent_id), tags: [] });
    edges.push({ from: "trigger", to: id });
    ids.forEach((sid) => edges.push(id === "router" ? { from: id, to: sid, label: "one of", dashed: true } : { from: id, to: sid, dashed: true, both: true }));
    if (id === "router") ids.forEach((sid) => edges.push({ from: sid, to: "result", dashed: true }));
    else edges.push({ from: id, to: "result" });
  } else {
    let prev = "trigger";
    steps.forEach((s, i) => {
      edges.push({ from: prev, to: ids[i], label: condLabel(s), dashed: !!s.condition });
      if (s.condition && i + 1 < steps.length) edges.push({ from: prev, to: ids[i + 1], label: "else skip", dashed: true, bypass: true });
      prev = ids[i];
    });
    edges.push({ from: prev, to: "result" });
  }
  nodes.push({ id: "result", kind: "result", title: "Result", sub: wf.options?.deliver && Object.keys(wf.options.deliver).length ? "Delivered as set below" : "In run history", tags: [] });
  return { nodes, edges };
}

/** Default positions: rows from top to bottom (trigger, lead, steps side by side or one per row, result). */
function autoLayout(wf: Workflow, nodes: Node[]): Record<string, Pos> {
  const out: Record<string, Pos> = {};
  const steps = nodes.filter((n) => n.kind === "step");
  const wide = wf.mode === "parallel" || wf.mode === "router" || wf.mode === "supervisor";
  const cols = wide ? Math.max(1, steps.length) : 1;
  const width = cols * W + (cols - 1) * GAP_X;
  const left = wide ? PAD : PAD + 70; // room on the left for "else skip" edges around a step
  const center = (w: number) => left + (width - w) / 2;
  let y = PAD;
  out.trigger = { x: center(W), y };
  y += H + GAP_Y;
  const lead = nodes.find((n) => n.kind === "lead");
  if (lead && wf.mode !== "parallel") {
    out[lead.id] = { x: center(W), y };
    y += H + GAP_Y;
  }
  if (wide) {
    steps.forEach((n, i) => (out[n.id] = { x: PAD + i * (W + GAP_X), y }));
    y += H + GAP_Y;
  } else {
    steps.forEach((n) => {
      out[n.id] = { x: center(W), y };
      y += H + GAP_Y;
    });
  }
  if (lead && wf.mode === "parallel") {
    out[lead.id] = { x: center(W), y };
    y += H + GAP_Y;
  }
  out.result = { x: center(W), y };
  return out;
}

/** Saved positions win. A node without one (a step added after the layout was saved) takes its automatic spot,
 * moved down until it overlaps no other node. */
export function placeNodes(ids: string[], auto: Record<string, Pos>, saved?: Record<string, Pos>): Record<string, Pos> {
  if (!saved) return auto;
  const out: Record<string, Pos> = {};
  for (const id of ids) if (saved[id]) out[id] = saved[id];
  const clash = (p: Pos) => Object.values(out).some((q) => Math.abs(q.x - p.x) < W && Math.abs(q.y - p.y) < H + 8);
  for (const id of ids) {
    if (out[id]) continue;
    const p = { ...(auto[id] || { x: PAD, y: PAD }) };
    while (clash(p)) p.y += H + GAP_Y;
    out[id] = p;
  }
  return out;
}

function statusOf(node: Node, run?: WorkflowRun | null): string {
  if (!run) return "";
  if (node.kind === "trigger") return run.status === "queued" ? "queued" : "succeeded";
  if (node.kind === "result") return ["succeeded", "failed", "waiting_approval", "needs_approval"].includes(run.status) ? run.status : "";
  const rec = (run.steps || []).find((r: StepRecord) => r.id === node.id);
  return rec?.status || "";
}

export function WorkflowCanvas({
  draft,
  agentName,
  run,
  selected,
  onSelect,
  onLayout,
}: {
  draft: Workflow;
  agentName: (id?: string | null) => string;
  run?: WorkflowRun | null;
  selected: string;
  onSelect: (id: string) => void;
  onLayout: (layout: Record<string, Pos> | undefined) => void;
}) {
  const { nodes, edges } = useMemo(() => graph(draft, agentName), [draft, agentName]);
  const auto = useMemo(() => autoLayout(draft, nodes), [draft, nodes]);
  const kept = draft.options?.layout;
  const saved = kept && Object.keys(kept).length ? kept : undefined;
  const placed = useMemo(() => placeNodes(nodes.map((n) => n.id), auto, saved), [nodes, auto, saved]);
  const [moving, setMoving] = useState<{ id: string; pos: Pos } | null>(null);
  const drag = useRef<{ id: string; sx: number; sy: number; ox: number; oy: number; moved: boolean } | null>(null);
  const pos = (id: string): Pos => (moving && moving.id === id ? moving.pos : placed[id] || { x: PAD, y: PAD });

  useEffect(() => () => void (drag.current = null), []);

  const all = nodes.map((n) => pos(n.id));
  const width = Math.max(...all.map((p) => p.x + W)) + PAD + 48; // room for loop arcs on the right
  const height = Math.max(...all.map((p) => p.y + H)) + PAD;

  function down(e: ReactPointerEvent<HTMLButtonElement>, id: string) {
    if (e.button !== 0) return;
    const p = pos(id);
    drag.current = { id, sx: e.clientX, sy: e.clientY, ox: p.x, oy: p.y, moved: false };
    e.currentTarget.setPointerCapture(e.pointerId);
  }
  function move(e: ReactPointerEvent<HTMLButtonElement>) {
    const d = drag.current;
    if (!d) return;
    const dx = e.clientX - d.sx;
    const dy = e.clientY - d.sy;
    if (!d.moved && Math.abs(dx) + Math.abs(dy) < 5) return;
    d.moved = true;
    setMoving({ id: d.id, pos: { x: Math.max(0, Math.round(d.ox + dx)), y: Math.max(0, Math.round(d.oy + dy)) } });
  }
  function up(e: ReactPointerEvent<HTMLButtonElement>, node: Node) {
    const d = drag.current;
    drag.current = null;
    if (d?.moved && moving) {
      const next: Record<string, Pos> = {};
      for (const n of nodes) next[n.id] = n.id === moving.id ? moving.pos : pos(n.id);
      setMoving(null);
      onLayout(next);
      return;
    }
    setMoving(null);
    if (node.kind === "step" || node.kind === "lead") onSelect(node.kind === "lead" ? "merge" : node.id);
  }

  const edgePath = (a: Pos, b: Pos, bypass = false) => {
    if (bypass) {
      // Around the left of the step it skips.
      const sx = a.x;
      const sy = a.y + H / 2;
      const ex = b.x;
      const ey = b.y + H / 2;
      const out = Math.min(sx, ex) - 56;
      return { d: `M${sx},${sy} C${out},${sy} ${out},${ey} ${ex},${ey}`, lx: out + 18, ly: (sy + ey) / 2 };
    }
    const x1 = a.x + W / 2;
    const y1 = a.y + H;
    const x2 = b.x + W / 2;
    const y2 = b.y;
    if (y2 < y1 + 24) {
      // Going up or sideways (a node dragged above or level): leave from the side.
      const sx = a.x + (b.x >= a.x ? W : 0);
      const sy = a.y + H / 2;
      const ex = b.x + (b.x >= a.x ? 0 : W);
      const ey = b.y + H / 2;
      const mid = (sx + ex) / 2;
      return { d: `M${sx},${sy} C${mid},${sy} ${mid},${ey} ${ex},${ey}`, lx: mid, ly: (sy + ey) / 2 };
    }
    const my = (y1 + y2) / 2;
    return { d: `M${x1},${y1} C${x1},${my} ${x2},${my} ${x2},${y2}`, lx: (x1 + x2) / 2, ly: my };
  };

  return (
    <div className="wf-canvas-wrap">
      <div className="wf-canvas-bar">
        <span className="faint">Drag nodes to arrange them; click one to edit it below.{run ? ` Showing the latest run: ${STATUS_WORD[run.status] || run.status}.` : ""}</span>
        {saved ? (
          <button type="button" className="link-btn" onClick={() => onLayout(undefined)}>
            Reset layout
          </button>
        ) : null}
      </div>
      <div className="wf-canvas" role="group" aria-label="Workflow canvas">
        <div className="wf-canvas-inner" style={{ width, height }}>
          <svg className="wf-canvas-edges" width={width} height={height} aria-hidden>
            <defs>
              <marker id="wf-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M0,0 L10,5 L0,10 z" fill="currentColor" />
              </marker>
            </defs>
            {edges.map((e, i) => {
              const { d, lx, ly } = edgePath(pos(e.from), pos(e.to), e.bypass);
              return (
                <g key={`${e.from}-${e.to}-${i}`} className={`wf-edge${e.dashed ? " dashed" : ""}`}>
                  <path d={d} markerEnd="url(#wf-arrow)" markerStart={e.both ? "url(#wf-arrow)" : undefined} />
                  {e.label ? (
                    <text x={lx} y={ly} textAnchor="middle" dy="-4">
                      {e.label}
                    </text>
                  ) : null}
                </g>
              );
            })}
            {nodes
              .filter((n) => n.step?.for_each)
              .map((n) => {
                const p = pos(n.id);
                const x = p.x + W;
                return (
                  <g key={`loop-${n.id}`} className="wf-edge">
                    <path d={`M${x},${p.y + 24} C${x + 34},${p.y + 14} ${x + 34},${p.y + H - 14} ${x},${p.y + H - 24}`} markerEnd="url(#wf-arrow)" />
                    <text x={x + 30} y={p.y + H / 2 + 4} textAnchor="start">
                      each
                    </text>
                  </g>
                );
              })}
          </svg>
          {nodes.map((n) => {
            const p = pos(n.id);
            const st = statusOf(n, run);
            const key = n.kind === "lead" ? "merge" : n.id;
            const clickable = n.kind === "step" || n.kind === "lead";
            return (
              <button
                key={n.id}
                type="button"
                className={`wf-cv-node wf-cv-${n.kind}${n.step?.type && n.step.type !== "agent" ? " wf-cv-block" : ""}${st ? ` wf-cv-st-${st}` : ""}${selected === key ? " on" : ""}${moving?.id === n.id ? " moving" : ""}`}
                style={{ left: p.x, top: p.y, width: W, height: H }}
                aria-pressed={clickable ? selected === key : undefined}
                aria-label={`${n.title}: ${n.sub}${st ? `, ${STATUS_WORD[st] || st}` : ""}`}
                onPointerDown={(e) => down(e, n.id)}
                onPointerMove={move}
                onPointerUp={(e) => up(e, n)}
                onPointerCancel={() => {
                  drag.current = null;
                  setMoving(null);
                }}
                onKeyDown={(e) => {
                  if ((e.key === "Enter" || e.key === " ") && clickable) {
                    e.preventDefault();
                    onSelect(key);
                  }
                }}
              >
                <span className="wf-cv-top">
                  {n.kind === "step" ? <span className="wf-cv-num">{(n.index || 0) + 1}</span> : null}
                  <strong>{n.title}</strong>
                  {st ? <span className={`wf-cv-status wf-status-${st}`}>{STATUS_WORD[st] || st}</span> : null}
                </span>
                <span className="wf-cv-sub">{n.sub}</span>
                <span className="wf-cv-foot">
                  {n.tags.map((t) => (
                    <span key={t} className="wf-tag">
                      {t}
                    </span>
                  ))}
                </span>
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}
