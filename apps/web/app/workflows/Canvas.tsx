"use client";

// The workflow canvas (docs/AGENT_BUILDER.md "Canvas"): the workflow left to right as icon nodes on a dotted board.
// Agent steps are wider and carry their plug-ins underneath (model, memory, knowledge, database, tools, hand over), each
// one a round node on a dashed line. "+" on a line or at the end adds a step there. Clicking a node, a plug-in or "+"
// selects it, and the editor shows its settings beside the board. Nodes can be dragged with a mouse; positions are kept
// in options.layout. The latest run's status is shown on every node.

import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent, type ReactNode } from "react";
import type { StepPlugins, StepRecord, Workflow, WorkflowRun, WorkflowStep } from "../lib";
import { WfIcon } from "../components/WorkflowIcons";

export type PlugKey = "model" | "memory" | "knowledge" | "database" | "tools" | "handoff";
export const PLUGS: { key: PlugKey; label: string }[] = [
  { key: "model", label: "Model" },
  { key: "memory", label: "Memory" },
  { key: "knowledge", label: "Knowledge" },
  { key: "database", label: "Database" },
  { key: "tools", label: "Tools" },
  { key: "handoff", label: "Hand over" },
];

const AW = 324; // agent node
const AH = 78;
const TW = 84; // tile node (trigger, block, router, result)
const PORT = AW / PLUGS.length;
const SUB_Y = AH + 34; // top of a plug-in's circle, from the node's top
const SUB = 38;
const FULL = SUB_Y + SUB + 34; // an agent with its plug-ins and their labels
const TILE_FULL = TW + 40; // a tile with its name under it
const MID = 42; // where lines meet a node, from its top
const GAP = 80;
const PAD = 40;
const HORIZONTAL = "_h"; // marks positions saved for this left-to-right board; older ones were top to bottom

type Pos = { x: number; y: number };
type Node = { id: string; kind: "trigger" | "step" | "lead" | "result"; agent: boolean; icon: string; title: string; sub: string; step?: WorkflowStep; index?: number; tags: string[] };
type Edge = { from: string; to: string; label?: string; dashed?: boolean; bypass?: boolean; down?: boolean; addAt?: number };

export const STATUS_WORD: Record<string, string> = {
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
const STATUS_MARK: Record<string, string> = { succeeded: "✓", failed: "!", needs_approval: "?", waiting_approval: "?", skipped: "–" };
const BLOCK_WORD: Record<string, string> = { api: "HTTP API", code: "Code", transform: "Transform", dedup: "Skip seen items", sub_workflow: "Run a workflow", merge: "Merge" };
const TRIGGER_WORD: Record<string, string> = { manual: "Run by hand", schedule: "Schedule", webhook: "Webhook", mail: "New mail", meeting: "Before a meeting", page: "Page change" };

const width = (n: Node) => (n.agent ? AW : TW);
const full = (n: Node) => (n.agent ? FULL : TILE_FULL);

function graph(wf: Workflow, agentName: (id?: string | null) => string): { nodes: Node[]; edges: Edge[] } {
  const lead = wf.merge;
  const nodes: Node[] = [
    { id: "trigger", kind: "trigger", agent: false, icon: wf.trigger.type, title: TRIGGER_WORD[wf.trigger.type] || "Start", sub: wf.trigger_label || "When you run it", tags: [] },
  ];
  const edges: Edge[] = [];
  const steps = wf.mode === "single" ? wf.steps.slice(0, 1) : wf.steps;
  const ids = steps.map((s, i) => s.id || `s${i + 1}`);
  steps.forEach((s, i) => {
    const agent = !s.type || s.type === "agent";
    const tags = [
      ...(s.condition ? ["if"] : []),
      ...(s.for_each ? ["each item"] : []),
      ...(s.output_schema ? ["fields"] : []),
      ...(s.retry ? [`retry ×${s.retry.attempts}`] : []),
    ];
    nodes.push({ id: ids[i], kind: "step", agent, icon: agent ? "agent" : s.type!, title: s.name || `Step ${i + 1}`, sub: agent ? agentName(s.agent_id) : s.name && s.name !== BLOCK_WORD[s.type!] ? BLOCK_WORD[s.type!] || s.type! : "", step: s, index: i, tags });
  });
  const cond = (s: WorkflowStep) => (s.condition ? `if ${s.condition.type === "field" ? s.condition.path : s.condition.value}`.slice(0, 22) : undefined);
  if (wf.mode === "parallel" && lead) {
    nodes.push({ id: "merge", kind: "lead", agent: true, icon: "merge", title: lead.name || "Merge", sub: agentName(lead.agent_id), step: lead, tags: [] });
    steps.forEach((s, i) => {
      edges.push({ from: "trigger", to: ids[i], label: cond(s), dashed: !!s.condition });
      edges.push({ from: ids[i], to: "merge" });
    });
    edges.push({ from: "merge", to: "result" });
  } else if (wf.mode === "router" && lead) {
    nodes.splice(1, 0, { id: "router", kind: "lead", agent: false, icon: "router", title: lead.name || "Router", sub: "Picks one path", step: lead, tags: [] });
    edges.push({ from: "trigger", to: "router" });
    ids.forEach((id) => {
      edges.push({ from: "router", to: id, dashed: true });
      edges.push({ from: id, to: "result", dashed: true });
    });
  } else if (wf.mode === "supervisor" && lead) {
    nodes.splice(1, 0, { id: "supervisor", kind: "lead", agent: true, icon: "supervisor", title: lead.name || "Supervisor", sub: agentName(lead.agent_id), step: lead, tags: [] });
    edges.push({ from: "trigger", to: "supervisor" });
    ids.forEach((id) => edges.push({ from: "supervisor", to: id, dashed: true, down: true }));
    edges.push({ from: "supervisor", to: "result" });
  } else {
    let prev = "trigger";
    steps.forEach((s, i) => {
      edges.push({ from: prev, to: ids[i], label: cond(s), dashed: !!s.condition, addAt: wf.mode === "sequential" ? i : undefined });
      if (s.condition && i + 1 < steps.length) edges.push({ from: prev, to: ids[i + 1], label: "else skip", dashed: true, bypass: true });
      prev = ids[i];
    });
    edges.push({ from: prev, to: "result", addAt: steps.length });
  }
  const d = wf.options?.deliver;
  const to = d ? [d.email ? "Email" : "", ...(d.channels || []).map((c) => c[0].toUpperCase() + c.slice(1)), d.slack || d.slack_url ? "Slack" : "", d.teams || d.teams_url ? "Teams" : "", d.channel ? "Your channel" : "", d.webhook_url ? "Webhook" : ""].filter(Boolean) : [];
  nodes.push({ id: "result", kind: "result", agent: false, icon: "result", title: "Result", sub: Array.from(new Set(to)).join(", ") || "In run history", tags: [] });
  return { nodes, edges };
}

/** Default positions, left to right; branches and routed steps stack, a supervisor's workers sit under it. */
function autoLayout(wf: Workflow, nodes: Node[]): Record<string, Pos> {
  const out: Record<string, Pos> = {};
  const steps = nodes.filter((n) => n.kind === "step");
  const lead = nodes.find((n) => n.kind === "lead");
  const stacked = wf.mode === "parallel" || wf.mode === "router";
  const heights = steps.map((n) => full(n) + 26);
  const mid = stacked ? PAD + Math.max(0, (heights.reduce((a, b) => a + b, 0) - 26 - AH) / 2 - 20) : PAD;
  let x = PAD;
  const put = (n: Node, y: number) => {
    out[n.id] = { x, y };
  };
  const trigger = nodes[0];
  put(trigger, mid);
  x += TW + GAP;
  if (lead && wf.mode !== "parallel") {
    put(lead, mid);
    if (wf.mode === "supervisor") {
      const left = x;
      steps.forEach((n, i) => (out[n.id] = { x: left + i * (AW + 36), y: PAD + FULL + 70 }));
    }
    x += width(lead) + GAP;
  }
  if (stacked) {
    let y = PAD;
    steps.forEach((n, i) => {
      put(n, y);
      y += heights[i];
    });
    x += Math.max(...steps.map(width), TW) + GAP;
  } else if (wf.mode !== "supervisor") {
    steps.forEach((n) => {
      put(n, mid);
      x += width(n) + GAP;
    });
  }
  if (lead && wf.mode === "parallel") {
    put(lead, mid);
    x += width(lead) + GAP;
  }
  put(nodes[nodes.length - 1], mid);
  return out;
}

/** Saved positions win. A node without one (a step added after the layout was saved) takes its automatic spot, moved
 * down until it overlaps no other node. */
export function placeNodes(nodes: Node[], auto: Record<string, Pos>, saved?: Record<string, Pos>): Record<string, Pos> {
  if (!saved) return auto;
  const out: Record<string, Pos> = {};
  const box = new Map(nodes.map((n) => [n.id, { w: width(n), h: full(n) }]));
  for (const n of nodes) if (saved[n.id]) out[n.id] = saved[n.id];
  for (const n of nodes) {
    if (out[n.id]) continue;
    const p = { ...(auto[n.id] || { x: PAD, y: PAD }) };
    const me = box.get(n.id)!;
    const clash = () =>
      Object.entries(out).some(([id, q]) => {
        const b = box.get(id);
        return b && p.x < q.x + b.w + 12 && q.x < p.x + me.w + 12 && p.y < q.y + b.h && q.y < p.y + me.h;
      });
    while (clash()) p.y += 60;
    out[n.id] = p;
  }
  return out;
}

function statusOf(node: Node, run?: WorkflowRun | null): string {
  if (!run) return "";
  if (node.kind === "trigger") return run.status === "queued" ? "queued" : "succeeded";
  if (node.kind === "result") return ["succeeded", "failed", "waiting_approval", "needs_approval"].includes(run.status) ? run.status : "";
  return (run.steps || []).find((r: StepRecord) => r.id === node.id)?.status || "";
}

/** What each plug-in of an agent step is set to, in a word or two. `on` is false for an empty slot. */
export function plugState(step: WorkflowStep, plugins: StepPlugins | null, chiefId: string): Record<PlugKey, { text: string; on: boolean }> {
  const scope = step.scope || {};
  const count = (names: string[], one: string) => (names.length === 1 ? names[0] : `${names.length} ${one}`);
  const all = [...(plugins?.tools || []), ...(plugins?.apis || [])];
  const picked = scope.connectors || scope.apis ? all.filter((t) => (scope.connectors || []).includes(t.id) || (scope.apis || []).includes(t.id)) : null;
  const dbs = (picked || all).filter((t) => t.database).map((t) => t.name);
  const tools = picked ? picked.filter((t) => !t.database).map((t) => t.name) : null;
  const kb = (plugins?.knowledge || []).filter((k) => !scope.knowledge || scope.knowledge.includes(k.id)).map((k) => k.name);
  const helpers = (step.handoff || []).map((id) => plugins?.agents.find((a) => a.id === id)?.name || "Agent");
  const own = plugins?.agent_models[step.agent_id || chiefId] || plugins?.default_model;
  return {
    model: { text: step.model?.use === "fast" ? "Fast" : step.model?.model || own || "Lumio", on: true },
    memory: { text: "On", on: true },
    knowledge: { text: kb.length ? count(kb, "bases") : "Add", on: kb.length > 0 },
    database: { text: dbs.length ? count(dbs, "databases") : "Add", on: dbs.length > 0 },
    tools: { text: tools ? (tools.length ? count(tools, "tools") : "None") : "All", on: !tools || tools.length > 0 },
    handoff: { text: helpers.length ? count(helpers, "agents") : "Add", on: helpers.length > 0 },
  };
}

const ZOOMS = [0.4, 0.5, 0.6, 0.75, 0.9, 1, 1.2];

export function WorkflowCanvas({
  draft,
  agentName,
  plugins,
  chiefId,
  run,
  selected,
  onSelect,
  onLayout,
  canAdd,
  toolbar,
  panel,
}: {
  draft: Workflow;
  agentName: (id?: string | null) => string;
  plugins: StepPlugins | null;
  chiefId: string;
  run?: WorkflowRun | null;
  selected: string;
  onSelect: (id: string) => void;
  onLayout: (layout: Record<string, Pos> | undefined) => void;
  canAdd: boolean;
  toolbar?: ReactNode;
  panel?: ReactNode;
}) {
  const { nodes, edges } = useMemo(() => graph(draft, agentName), [draft, agentName]);
  const auto = useMemo(() => autoLayout(draft, nodes), [draft, nodes]);
  const kept = draft.options?.layout;
  const saved = kept && kept[HORIZONTAL] ? kept : undefined;
  const placed = useMemo(() => placeNodes(nodes, auto, saved), [nodes, auto, saved]);
  const [moving, setMoving] = useState<{ id: string; pos: Pos } | null>(null);
  const [zoom, setZoom] = useState(1);
  const [big, setBig] = useState(false);
  const board = useRef<HTMLDivElement>(null);
  const drag = useRef<{ id: string; sx: number; sy: number; ox: number; oy: number; moved: boolean } | null>(null);
  const pan = useRef<{ sx: number; sy: number; left: number; top: number } | null>(null);
  const pos = (id: string): Pos => (moving && moving.id === id ? moving.pos : placed[id] || { x: PAD, y: PAD });
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const w = Math.max(...nodes.map((n) => pos(n.id).x + width(n))) + PAD + (canAdd && draft.mode === "supervisor" ? 150 : 0);
  const h = Math.max(...nodes.map((n) => pos(n.id).y + full(n))) + PAD + (canAdd && draft.mode !== "sequential" && draft.mode !== "single" ? 60 : 10);
  const size = useRef({ w, h });
  size.current = { w, h };

  const fit = useCallback(() => {
    const el = board.current;
    if (!el) return;
    // The whole width when that stays readable; a wider workflow scrolls sideways.
    setZoom(Math.min(1, Math.max(0.75, Math.floor((el.clientWidth / size.current.w) * 100) / 100)));
    el.scrollTo({ left: 0, top: 0 });
  }, []);
  useEffect(() => fit(), [fit, big]);

  useEffect(() => {
    if (!big) return;
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setBig(false);
    document.addEventListener("keydown", esc);
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", esc);
      document.body.style.overflow = "";
    };
  }, [big]);

  // Ctrl or pinch zooms on a trackpad; a plain wheel scrolls the board. React's wheel listener is passive, so add one.
  useEffect(() => {
    const el = board.current;
    if (!el) return;
    const wheel = (e: WheelEvent) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      setZoom((z) => Math.min(1.2, Math.max(0.4, z - e.deltaY * 0.004)));
    };
    el.addEventListener("wheel", wheel, { passive: false });
    return () => el.removeEventListener("wheel", wheel);
  }, []);

  // Keep the node being edited in sight when its settings open beside (or over) the board.
  const view = useRef({ pos, zoom });
  view.current = { pos, zoom };
  useEffect(() => {
    const el = board.current;
    const id = selected.split("/")[0];
    if (!el || !id || id.startsWith("add:")) return;
    const n = nodes.find((x) => (x.kind === "lead" ? "merge" : x.id) === id);
    if (!n) return;
    const p = view.current.pos(n.id);
    const z = view.current.zoom;
    const left = p.x * z - 24;
    const right = (p.x + width(n)) * z + 24;
    if (left < el.scrollLeft || right > el.scrollLeft + el.clientWidth) el.scrollTo({ left: Math.max(0, (left + right - el.clientWidth) / 2), behavior: "smooth" });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only when another node is picked
  }, [selected]);

  const step = (by: 1 | -1) => setZoom((z) => (by > 0 ? ZOOMS.find((x) => x > z + 0.01) || 1.2 : [...ZOOMS].reverse().find((x) => x < z - 0.01) || 0.4));

  function down(e: ReactPointerEvent<HTMLButtonElement>, id: string) {
    if (e.button !== 0 || e.pointerType === "touch") return; // a finger scrolls the board; a tap still opens the node
    const p = pos(id);
    drag.current = { id, sx: e.clientX, sy: e.clientY, ox: p.x, oy: p.y, moved: false };
    e.currentTarget.setPointerCapture(e.pointerId);
  }
  function move(e: ReactPointerEvent<HTMLButtonElement>) {
    const d = drag.current;
    if (!d) return;
    const dx = (e.clientX - d.sx) / zoom;
    const dy = (e.clientY - d.sy) / zoom;
    if (!d.moved && Math.abs(dx) + Math.abs(dy) < 5) return;
    d.moved = true;
    setMoving({ id: d.id, pos: { x: Math.max(0, Math.round(d.ox + dx)), y: Math.max(0, Math.round(d.oy + dy)) } });
  }
  const skipClick = useRef(false);
  function up() {
    const d = drag.current;
    drag.current = null;
    if (d?.moved && moving) {
      const next: Record<string, Pos> = { [HORIZONTAL]: { x: 1, y: 1 } };
      for (const n of nodes) next[n.id] = n.id === moving.id ? moving.pos : pos(n.id);
      onLayout(next);
      skipClick.current = true;
      window.setTimeout(() => (skipClick.current = false), 0);
    }
    setMoving(null);
  }

  const path = (e: Edge) => {
    const a = pos(e.from);
    const b = pos(e.to);
    const from = byId.get(e.from)!;
    if (e.down) {
      // A supervisor to a worker under it: out of the right side of its plug-ins, down to the worker's top.
      const x1 = a.x - 18;
      const y1 = a.y + MID;
      const x2 = b.x + AW / 2;
      const y2 = b.y - 2;
      const bend = a.y + FULL + 30;
      return { d: `M${a.x},${y1} H${x1 + 8} Q${x1},${y1} ${x1},${y1 + 8} V${bend - 8} Q${x1},${bend} ${x1 + 8},${bend} H${x2 - 8} Q${x2},${bend} ${x2},${bend + 8} V${y2}`, lx: x2, ly: bend };
    }
    const x1 = a.x + width(from);
    const y1 = a.y + MID;
    const x2 = b.x;
    const y2 = b.y + MID;
    if (e.bypass) {
      const top = Math.min(y1, y2) - MID - 26;
      return { d: `M${x1},${y1} C${x1 + 50},${top} ${x1 + 50},${top} ${(x1 + x2) / 2},${top} S${x2 - 50},${top} ${x2},${y2}`, lx: (x1 + x2) / 2, ly: top - 4 };
    }
    const c = Math.max(40, Math.abs(x2 - x1) / 2);
    return { d: `M${x1},${y1} C${x1 + c},${y1} ${x2 - c},${y2} ${x2},${y2}`, lx: (x1 + x2) / 2, ly: (y1 + y2) / 2 };
  };

  const steps = nodes.filter((n) => n.kind === "step");
  const last = steps[steps.length - 1];
  const extra = canAdd && last && draft.mode !== "sequential" && draft.mode !== "single";

  return (
    <div className={`wfc${big ? " big" : ""}${panel ? " has-panel" : ""}`}>
      {toolbar ? <div className="wfc-toolbar">{toolbar}</div> : null}
      <div className="wfc-stage">
        <div className="wfc-frame">
          <div
            ref={board}
            className="wfc-board"
            style={big ? undefined : { height: Math.max(340, h * zoom + 64) }}
            role="group"
            aria-label="Workflow canvas"
            onPointerDown={(e) => {
              const el = board.current;
              if (!el || e.pointerType === "touch" || e.button !== 0 || (e.target as HTMLElement).closest("button")) return;
              pan.current = { sx: e.clientX, sy: e.clientY, left: el.scrollLeft, top: el.scrollTop };
              el.setPointerCapture(e.pointerId);
            }}
            onPointerMove={(e) => {
              const p = pan.current;
              if (p && board.current) board.current.scrollTo(p.left - (e.clientX - p.sx), p.top - (e.clientY - p.sy));
            }}
            onPointerUp={() => (pan.current = null)}
            onPointerCancel={() => (pan.current = null)}
          >
            <div className="wfc-size" style={{ width: w * zoom, height: h * zoom }}>
              <div className="wfc-inner" style={{ width: w, height: h, transform: `scale(${zoom})` }}>
                <svg className="wfc-lines" width={w} height={h} aria-hidden>
                  {edges.map((e, i) => {
                    const p = path(e);
                    const done = statusOf(byId.get(e.from)!, run) === "succeeded" && ["succeeded", "running", "needs_approval", "failed"].includes(statusOf(byId.get(e.to)!, run));
                    return (
                      <g key={`${e.from}-${e.to}-${i}`} className={`wfc-line${e.dashed ? " dashed" : ""}${done ? " done" : ""}`}>
                        <path d={p.d} />
                        {e.label ? (
                          <text x={p.lx} y={p.ly - (e.addAt !== undefined ? 18 : 6)} textAnchor="middle">
                            {e.label}
                          </text>
                        ) : null}
                      </g>
                    );
                  })}
                  {nodes
                    .filter((n) => n.agent)
                    .map((n) => {
                      const p = pos(n.id);
                      return PLUGS.map((pl, i) => {
                        if (pl.key === "handoff" && n.kind === "lead") return null;
                        const cx = p.x + PORT * (i + 0.5);
                        return <path key={`${n.id}-${i}`} className="wfc-plugline" d={`M${cx},${p.y + AH + 6} V${p.y + SUB_Y}`} />;
                      });
                    })}
                </svg>
                {edges.map((e, i) =>
                  canAdd && e.addAt !== undefined ? (
                    <button
                      key={`add-${i}`}
                      type="button"
                      className={`wfc-plus${selected === `add:${e.addAt}` ? " on" : ""}`}
                      style={{ left: path(e).lx - 13, top: path(e).ly - 13 }}
                      aria-label={e.addAt === steps.length ? "Add a step at the end" : `Add a step before ${steps[e.addAt]?.title}`}
                      onClick={() => onSelect(`add:${e.addAt}`)}
                    >
                      <WfIcon name="plus" size={14} />
                    </button>
                  ) : null,
                )}
                {extra ? (
                  <button
                    type="button"
                    className={`wfc-more${selected === `add:${steps.length}` ? " on" : ""}`}
                    style={draft.mode === "supervisor" ? { left: pos(last.id).x + AW + 30, top: pos(last.id).y + 18 } : { left: pos(last.id).x, top: pos(last.id).y + full(last) + 14 }}
                    onClick={() => onSelect(`add:${steps.length}`)}
                  >
                    <WfIcon name="plus" size={16} /> Add {draft.mode === "supervisor" ? "worker" : draft.mode === "router" ? "path" : "branch"}
                  </button>
                ) : null}
                {nodes.map((n) => {
                  const p = pos(n.id);
                  const st = statusOf(n, run);
                  const key = n.kind === "lead" ? "merge" : n.id;
                  const on = selected === key || selected.startsWith(`${key}/`);
                  const plugs = n.agent && n.step ? plugState(n.step, plugins, chiefId) : null;
                  const badge = st ? (
                    <span className={`wfc-badge wfc-b-${st}`} title={STATUS_WORD[st] || st}>
                      {STATUS_MARK[st] || ""}
                    </span>
                  ) : null;
                  return (
                    <div key={n.id} className={`wfc-node wfc-${n.kind}${n.agent ? " wfc-agent" : ""}${on ? " on" : ""}${moving?.id === n.id ? " moving" : ""}${st ? ` wfc-st-${st}` : ""}`} style={{ left: p.x, top: p.y, width: width(n) }}>
                      <button
                        type="button"
                        className="wfc-body"
                        aria-pressed={on}
                        aria-label={`${n.title}: ${n.sub}${st ? `, ${STATUS_WORD[st] || st}` : ""}`}
                        onPointerDown={(e) => down(e, n.id)}
                        onPointerMove={move}
                        onPointerUp={up}
                        onPointerCancel={() => {
                          drag.current = null;
                          setMoving(null);
                        }}
                        onClick={() => !skipClick.current && onSelect(key)}
                      >
                        {n.kind !== "trigger" ? <span className="wfc-dot in" aria-hidden /> : null}
                        <span className="wfc-icon">
                          <WfIcon name={n.icon} size={n.agent ? 24 : 32} />
                        </span>
                        {n.agent ? (
                          <span className="wfc-text">
                            <strong>{n.title}</strong>
                            <span>{n.sub}</span>
                          </span>
                        ) : null}
                        {n.kind !== "result" ? <span className="wfc-dot out" aria-hidden /> : null}
                        {badge}
                      </button>
                      {n.tags.length ? (
                        <span className="wfc-tags">
                          {n.tags.map((t) => (
                            <span key={t} className="wf-tag">
                              {t}
                            </span>
                          ))}
                        </span>
                      ) : null}
                      {!n.agent ? (
                        <span className="wfc-caption" aria-hidden>
                          <strong>{n.title}</strong>
                          <span>{n.sub}</span>
                        </span>
                      ) : null}
                      {plugs
                        ? PLUGS.map((pl, i) => pl.key === "handoff" && n.kind === "lead" ? null : (
                            <button
                              key={pl.key}
                              type="button"
                              className={`wfc-plug${plugs[pl.key].on ? "" : " empty"}${selected === `${key}/${pl.key}` ? " on" : ""}`}
                              style={{ left: PORT * i, top: AH - 6, width: PORT }}
                              aria-label={`${pl.label} of ${n.title}: ${plugs[pl.key].text}`}
                              onClick={() => onSelect(`${key}/${pl.key}`)}
                            >
                              <span className="wfc-diamond" aria-hidden />
                              <span className="wfc-round">
                                <WfIcon name={plugs[pl.key].on ? pl.key : "plus"} size={plugs[pl.key].on ? 18 : 14} />
                              </span>
                              <span className="wfc-plugname">{pl.label}</span>
                              <span className="wfc-plugval">{plugs[pl.key].on ? plugs[pl.key].text : ""}</span>
                            </button>
                          ))
                        : null}
                    </div>
                  );
                })}
              </div>
            </div>
          </div>
          <div className="wfc-zoom" role="group" aria-label="View">
            <button type="button" onClick={() => step(-1)} aria-label="Zoom out">
              −
            </button>
            <button type="button" className="wfc-pct" onClick={fit} title="Fit the board">
              {Math.round(zoom * 100)}%
            </button>
            <button type="button" onClick={() => step(1)} aria-label="Zoom in">
              +
            </button>
            <button type="button" className="wfc-word" onClick={() => setBig(!big)}>
              {big ? "Close" : "Full screen"}
            </button>
            {saved ? (
              <button type="button" className="wfc-word" onClick={() => onLayout(undefined)}>
                Tidy up
              </button>
            ) : null}
          </div>
        </div>
        {panel ? <aside className="wfc-panel">{panel}</aside> : null}
      </div>
    </div>
  );
}
