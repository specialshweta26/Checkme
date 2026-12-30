"use client";

// The workflow canvas (docs/AGENT_BUILDER.md "Canvas"): the workflow left to right as icon nodes on a dotted board.
// Agent steps are wider and carry their plug-ins underneath (model, memory, knowledge, database, tools, hand over), each
// one a round node on a dashed line. "+" on a line or at the end adds a step there. Clicking a node, a plug-in or "+"
// selects it, and the editor shows its settings beside the board. Nodes are dragged with a mouse, or a finger after a
// short hold; positions are kept in options.layout. The latest run's status is shown on every node.
//
// Connections are edited here: drag from the dot on a step's right to another step (or to an empty spot to add one
// there), or press the dot and then the step. Each line has + (a step in between) and × (remove). Every arrangement but
// the supervisor's can be edited this way; the editor turns it into a flow (flow.ts) on the first such change.

import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent, type ReactNode } from "react";
import type { StepPlugins, StepRecord, Workflow, WorkflowRun, WorkflowStep } from "../lib";
import { WfIcon } from "../components/WorkflowIcons";
import { ends, levels, linkKey, portsOf, reachable, TRIGGER, type Link, type Port } from "./flow";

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
const WAYS = 90; // more room after a step that branches, for the names of its paths
/** The room a new step takes on a line. */
export const roomFor = (type: string) => (type === "agent" ? AW : TW) + GAP + (type === "if" || type === "switch" ? WAYS : 0);
export const HORIZONTAL = "_h"; // marks positions saved for this left-to-right board; older ones were top to bottom

type Pos = { x: number; y: number };
type Node = { id: string; kind: "trigger" | "step" | "lead" | "result"; agent: boolean; icon: string; title: string; sub: string; step?: WorkflowStep; index?: number; tags: string[]; ports: Port[]; loose?: boolean };
type Edge = { from: string; to: string; label?: string; dashed?: boolean; bypass?: boolean; down?: boolean; addAt?: number; port?: string; link?: boolean };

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
const BLOCK_WORD: Record<string, string> = { prompt: "Ask the model", filter: "Filter", api: "HTTP API", code: "Code", transform: "Transform", dedup: "Skip seen items", sub_workflow: "Run a workflow", merge: "Merge", if: "If", switch: "Choose a path" };
const TRIGGER_WORD: Record<string, string> = { manual: "Run by hand", schedule: "Schedule", webhook: "Webhook", mail: "New mail", meeting: "Before a meeting", page: "Page change" };

const width = (n: Node) => (n.agent ? AW : TW);
const tall = (n: Node) => (n.agent ? AH : Math.max(TW, n.ports.length * 30 + 10)); // the box itself
const full = (n: Node) => (n.agent ? FULL : tall(n) + TILE_FULL - TW);
const portY = (n: Node, port?: string) => {
  const i = n.ports.findIndex((p) => p.id === port);
  return i < 0 ? MID : (tall(n) * (i + 0.5)) / n.ports.length;
};

function graph(wf: Workflow, agentName: (id?: string | null) => string): { nodes: Node[]; edges: Edge[] } {
  const lead = wf.merge;
  const nodes: Node[] = [
    { id: "trigger", kind: "trigger", agent: false, icon: wf.trigger.type, title: TRIGGER_WORD[wf.trigger.type] || "Start", sub: wf.trigger_label || "When you run it", tags: [], ports: [] },
  ];
  const edges: Edge[] = [];
  const steps = wf.mode === "single" ? wf.steps.slice(0, 1) : wf.steps;
  const ids = steps.map((s, i) => s.id || `s${i + 1}`);
  const live = reachable(steps);
  steps.forEach((s, i) => {
    const app = s.app !== undefined && (!s.type || s.type === "agent"); // one job in one app: a tile, not an agent
    const agent = !app && (!s.type || s.type === "agent");
    const tags = [
      ...(s.condition ? ["if"] : []),
      ...(s.for_each || s.config?.each ? ["each row"] : []),
      ...(s.output_schema ? ["fields"] : []),
      ...(s.retry ? [`retry ×${s.retry.attempts}`] : []),
    ];
    nodes.push({ id: ids[i], kind: "step", agent, icon: app ? (s.app ? `app:${s.app}` : "app") : agent ? "agent" : s.type!, title: s.name || `Step ${i + 1}`, sub: app ? s.app || "Choose an app" : agent ? agentName(s.agent_id) : s.name && s.name !== BLOCK_WORD[s.type!] ? BLOCK_WORD[s.type!] || s.type! : "", step: s, index: i, tags, ports: wf.mode === "flow" ? portsOf(s) : [], loose: wf.mode === "flow" && !live.has(ids[i]) });
  });
  const cond = (s: WorkflowStep) => (s.condition ? `if ${s.condition.type === "field" ? s.condition.path : s.condition.value}`.slice(0, 22) : undefined);
  if (wf.mode === "flow") {
    for (const s of steps) for (const e of s.after || []) edges.push({ from: e.from, port: e.port, to: s.id!, label: e.from === TRIGGER || s.condition ? cond(s) : undefined, dashed: !!s.condition, link: true });
    for (const s of ends(steps)) if (live.has(s.id!)) edges.push({ from: s.id!, to: "result", dashed: true });
  } else if (wf.mode === "parallel" && lead) {
    nodes.push({ id: "merge", kind: "lead", agent: true, icon: "merge", title: lead.name || "Merge", sub: agentName(lead.agent_id), step: lead, tags: [], ports: [] });
    steps.forEach((s, i) => {
      edges.push({ from: "trigger", to: ids[i], label: cond(s), dashed: !!s.condition, link: true });
      edges.push({ from: ids[i], to: "merge", link: true });
    });
    edges.push({ from: "merge", to: "result" });
  } else if (wf.mode === "router" && lead) {
    nodes.splice(1, 0, { id: "router", kind: "lead", agent: false, icon: "router", title: lead.name || "Router", sub: "Picks one path", step: lead, tags: [], ports: [] });
    edges.push({ from: "trigger", to: "router" });
    ids.forEach((id) => {
      edges.push({ from: "router", port: id, to: id, dashed: true, link: true });
      edges.push({ from: id, to: "result", dashed: true });
    });
  } else if (wf.mode === "supervisor" && lead) {
    nodes.splice(1, 0, { id: "supervisor", kind: "lead", agent: true, icon: "supervisor", title: lead.name || "Supervisor", sub: agentName(lead.agent_id), step: lead, tags: [], ports: [] });
    edges.push({ from: "trigger", to: "supervisor" });
    ids.forEach((id) => edges.push({ from: "supervisor", to: id, dashed: true, down: true }));
    edges.push({ from: "supervisor", to: "result" });
  } else {
    let prev = "trigger";
    steps.forEach((s, i) => {
      edges.push({ from: prev, to: ids[i], label: cond(s), dashed: !!s.condition, addAt: wf.mode === "sequential" ? i : undefined, link: true });
      if (s.condition && i + 1 < steps.length) edges.push({ from: prev, to: ids[i + 1], label: "else skip", dashed: true, bypass: true });
      prev = ids[i];
    });
    edges.push({ from: prev, to: "result", addAt: steps.length });
  }
  const d = wf.options?.deliver;
  const to = d ? [d.email ? "Email" : "", ...(d.channels || []).map((c) => c[0].toUpperCase() + c.slice(1)), d.slack || d.slack_url ? "Slack" : "", d.teams || d.teams_url ? "Teams" : "", d.channel ? "Your channel" : "", d.webhook_url ? "Webhook" : ""].filter(Boolean) : [];
  nodes.push({ id: "result", kind: "result", agent: false, icon: "result", title: "Result", sub: Array.from(new Set(to)).join(", ") || "In run history", tags: [], ports: [] });
  return { nodes, edges };
}

/** Default positions, left to right; branches and routed steps stack, a supervisor's workers sit under it. */
function autoLayout(wf: Workflow, nodes: Node[]): Record<string, Pos> {
  const out: Record<string, Pos> = {};
  if (wf.mode === "flow") return flowLayout(wf, nodes);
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

/** A flow in columns: each step one column after the furthest step before it, in the order of what it follows. */
function flowLayout(wf: Workflow, nodes: Node[]): Record<string, Pos> {
  const by = new Map(nodes.map((n) => [n.id, n]));
  const level = levels(wf.steps);
  const live = reachable(wf.steps);
  const columns: Node[][] = [];
  const loose: Node[] = [];
  for (const s of wf.steps) {
    const n = by.get(s.id!)!;
    if (live.has(s.id!)) (columns[level.get(s.id!)! - 1] ||= []).push(n);
    else loose.push(n);
  }
  const cols = columns.filter(Boolean);
  const space = 30;
  const tallOf = (c: Node[]) => c.reduce((a, n) => a + full(n) + space, -space);
  const most = Math.max(TILE_FULL, ...cols.map(tallOf));
  const out: Record<string, Pos> = {};
  // Lines meet a node at MID, so a column of one lines up with the start when its step is as tall as the tallest one.
  const mid = PAD + 24 + most / 2;
  const centre = (id: string, port?: string) => (out[id] ? out[id].y + portY(by.get(id)!, port) : mid);
  let x = PAD;
  out.trigger = { x, y: mid - full(by.get("trigger")!) / 2 };
  x += TW + GAP;
  for (const col of cols) {
    const want = new Map(col.map((n) => [n.id, ((n.step?.after || []).reduce((a, e) => a + centre(e.from, e.port), 0) || mid) / Math.max(1, (n.step?.after || []).length)]));
    col.sort((a, b) => want.get(a.id)! - want.get(b.id)!);
    let y = col.length === 1 ? Math.max(PAD + 24, want.get(col[0].id)! - MID) : mid - tallOf(col) / 2;
    for (const n of col) {
      out[n.id] = { x, y };
      y += full(n) + space;
    }
    x += Math.max(...col.map(width)) + GAP + (col.some((n) => n.ports.length) ? WAYS : 0);
  }
  const last = ends(wf.steps).filter((s) => live.has(s.id!));
  out.result = { x, y: last.length ? Math.max(PAD + 24, last.reduce((a, s) => a + centre(s.id!), 0) / last.length - MID) : out.trigger.y };
  let lx = PAD + TW + GAP;
  const under = Math.max(...Object.entries(out).map(([id, p]) => p.y + full(by.get(id)!))) + 50;
  for (const n of loose) {
    out[n.id] = { x: lx, y: under };
    lx += width(n) + GAP;
  }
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
    const before = nodes.find((x) => x.id === n.step?.after?.[0]?.from && out[x.id]);
    const p = { ...(before ? { x: out[before.id].x + width(before) + GAP + (before.ports.length ? WAYS : 0), y: out[before.id].y } : auto[n.id] || { x: PAD, y: PAD }) };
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
  onConnect,
  onDisconnect,
  onAdd,
  onDuplicate,
  onRemove,
  undo,
  redo,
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
  /** Connect two steps. Returns why it can't be done, or "". */
  onConnect: (l: Link) => string;
  onDisconnect: (l: Link) => void;
  /** Choose a step to add: on a connection, after a step (no `to`), or loose (no `from`); `at` is where it was dropped and
   * `all` where everything is, so the rest stays put. */
  onAdd: (l: Link, at?: Pos, all?: Record<string, Pos>) => void;
  onDuplicate: (id: string) => void;
  onRemove: (id: string) => void;
  undo?: () => void;
  redo?: () => void;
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
  const free = draft.mode !== "supervisor"; // its connections can be edited
  const flow = draft.mode === "flow";
  const [hover, setHover] = useState("");
  // Connecting: the way out it starts from. `at` follows the pointer while dragging; without it the next step pressed is
  // the one to connect.
  const [wire, setWire] = useState<{ from: string; port?: string; at?: Pos; over?: string } | null>(null);
  const [said, setSaid] = useState("");
  const inner = useRef<HTMLDivElement>(null);
  const shell = useRef<HTMLDivElement>(null);
  const board = useRef<HTMLDivElement>(null);
  const drag = useRef<{ id: string; sx: number; sy: number; ox: number; oy: number; moved: boolean; held?: boolean; touch?: boolean; timer?: number } | null>(null);
  const pan = useRef<{ sx: number; sy: number; left: number; top: number } | null>(null);
  const pos = (id: string): Pos => (moving && moving.id === id ? moving.pos : placed[id] || { x: PAD, y: PAD });
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const w = Math.max(...nodes.map((n) => pos(n.id).x + width(n))) + PAD + (canAdd && draft.mode === "supervisor" ? 150 : 0) + (flow ? 80 : 0);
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
    if (!said) return;
    const t = window.setTimeout(() => setSaid(""), 6000);
    return () => window.clearTimeout(t);
  }, [said]);

  const spot = (cx: number, cy: number): Pos => {
    const r = inner.current!.getBoundingClientRect();
    return { x: (cx - r.left) / zoom, y: (cy - r.top) / zoom };
  };
  const under = (cx: number, cy: number) => (document.elementFromPoint(cx, cy)?.closest("[data-node]") as HTMLElement | null)?.dataset.node || "";
  const link = (l: Link) => {
    setWire(null);
    setSaid(onConnect(l));
  };
  const wireStart = useRef<{ x: number; y: number; moved: boolean } | null>(null);
  const skipDot = useRef(false);

  // Delete, undo and redo from the keyboard, while the board (not a field) has the focus.
  const act = useRef<(e: KeyboardEvent) => void>(() => undefined);
  act.current = (e) => {
    const t = e.target as HTMLElement;
    if (t.closest("input, textarea, select, [contenteditable]")) return;
    if (e.key === "Escape" && wire) return setWire(null);
    const inside = shell.current?.contains(t) || t === document.body;
    if (!inside) return;
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") {
      const go = e.shiftKey ? redo : undo;
      if (!go) return;
      e.preventDefault();
      go();
    } else if ((e.key === "Delete" || e.key === "Backspace") && selected && free) {
      if (selected.startsWith("link:")) {
        e.preventDefault();
        const [from, port, to] = selected.slice(5).split("\t");
        onDisconnect({ from, port: port || undefined, to });
      } else if (steps.some((n) => n.id === selected.split("/")[0])) {
        e.preventDefault();
        onRemove(selected.split("/")[0]);
      }
    }
  };
  useEffect(() => {
    const key = (e: KeyboardEvent) => act.current(e);
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, []);

  useEffect(() => {
    if (!big) return;
    const esc = (e: KeyboardEvent) => e.key === "Escape" && !document.querySelector(".wfc.wiring") && setBig(false);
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
    // A node held long enough to be dragged by a finger moves with it; the board must not scroll as well.
    const hold = (e: TouchEvent) => drag.current?.held && e.preventDefault();
    el.addEventListener("wheel", wheel, { passive: false });
    el.addEventListener("touchmove", hold, { passive: false });
    return () => {
      el.removeEventListener("wheel", wheel);
      el.removeEventListener("touchmove", hold);
    };
  }, []);

  // Keep the node being edited in sight when its settings open beside (or over) the board.
  const view = useRef({ pos, zoom });
  view.current = { pos, zoom };
  useEffect(() => {
    const el = board.current;
    const id = selected.split("/")[0];
    if (!el || !id || id.startsWith("add:") || id.includes("\t")) return;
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
    if (e.button !== 0 || wire) return;
    const p = pos(id);
    const touch = e.pointerType === "touch"; // a finger scrolls the board, and moves a node only after a short hold
    const d: NonNullable<typeof drag.current> = { id, sx: e.clientX, sy: e.clientY, ox: p.x, oy: p.y, moved: false, touch };
    drag.current = d;
    if (touch)
      d.timer = window.setTimeout(() => {
        if (drag.current !== d) return;
        d.held = true;
        setMoving({ id, pos: p });
      }, 380);
    else e.currentTarget.setPointerCapture(e.pointerId);
  }
  function move(e: ReactPointerEvent<HTMLButtonElement>) {
    const d = drag.current;
    if (!d || (d.touch && !d.held)) return;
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
    window.clearTimeout(d?.timer);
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
    const y1 = a.y + portY(from, flow ? e.port : undefined);
    const x2 = b.x;
    const y2 = b.y + MID;
    if (e.bypass) {
      const top = Math.min(y1, y2) - MID - 26;
      return { d: `M${x1},${y1} C${x1 + 50},${top} ${x1 + 50},${top} ${(x1 + x2) / 2},${top} S${x2 - 50},${top} ${x2},${y2}`, lx: (x1 + x2) / 2, ly: top - 4 };
    }
    const c = Math.max(40, Math.abs(x2 - x1) / 2);
    // The + goes in the middle, or on a long line at the point nearest the middle that no step covers.
    let mid = { x: (x1 + x2) / 2, y: (y1 + y2) / 2 };
    const at = (t: number): Pos => {
      const u = 1 - t;
      return { x: u * u * u * x1 + 3 * u * u * t * (x1 + c) + 3 * u * t * t * (x2 - c) + t * t * t * x2, y: (u * u * u + 3 * u * u * t) * y1 + (3 * u * t * t + t * t * t) * y2 };
    };
    if (flow && e.port) mid = at(0.7); // clear of the path's name
    if (e.link && x2 - x1 > GAP * 2) {
      const clear = (p: Pos) => nodes.every((n) => {
        const q = pos(n.id);
        return p.x < q.x - 34 || p.x > q.x + width(n) + 34 || p.y < q.y - 22 || p.y > q.y + full(n) + 16;
      });
      for (const t of [0.5, 0.42, 0.58, 0.34, 0.66, 0.26, 0.74, 0.18, 0.82]) {
        const p = at(t);
        if (clear(p)) {
          mid = p;
          break;
        }
      }
    }
    return { d: `M${x1},${y1} C${x1 + c},${y1} ${x2 - c},${y2} ${x2},${y2}`, lx: mid.x, ly: mid.y };
  };

  // Ways out of a node, for its dots: every branch of a step that branches, or the one on its right.
  const outs = (n: Node): Port[] => (n.kind === "result" || !free || (draft.mode === "router" && n.kind === "lead") ? [] : n.ports.length ? n.ports : [{ id: "", label: "" }]);
  const used = (id: string, port: string) => edges.some((e) => e.link && e.from === id && (!flow || (e.port || "") === port));
  const canTake = (n: Node) => n.kind === "step" || n.kind === "lead";
  const fromNode = wire && byId.get(wire.from);
  const steps = nodes.filter((n) => n.kind === "step");
  const last = steps[steps.length - 1];
  const extra = canAdd && last && !flow && draft.mode !== "sequential" && draft.mode !== "single";

  return (
    <div ref={shell} className={`wfc${big ? " big" : ""}${panel ? " has-panel" : ""}${wire ? " wiring" : ""}`}>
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
              <div ref={inner} className="wfc-inner" style={{ width: w, height: h, transform: `scale(${zoom})` }}>
                <svg className="wfc-lines" width={w} height={h} aria-hidden>
                  {edges.map((e, i) => {
                    const p = path(e);
                    const done = statusOf(byId.get(e.from)!, run) === "succeeded" && ["succeeded", "running", "needs_approval", "failed"].includes(statusOf(byId.get(e.to)!, run));
                    return (
                      <g key={`${e.from}-${e.to}-${i}`} className={`wfc-line${e.dashed ? " dashed" : ""}${done ? " done" : ""}${e.link && selected === `link:${linkKey(e)}` ? " on" : ""}`}>
                        <path d={p.d} />
                        {e.link && free ? (
                          <path className="wfc-hit" d={p.d} onPointerEnter={() => setHover(linkKey(e))} onPointerLeave={() => setHover("")} onClick={() => onSelect(`link:${linkKey(e)}`)} />
                        ) : null}
                        {e.label ? (
                          <text x={p.lx} y={p.ly - (e.addAt !== undefined || e.link ? 20 : 6)} textAnchor="middle">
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
                {wire && fromNode && wire.at ? (
                  <svg className="wfc-lines wfc-wire" width={w} height={h} aria-hidden>
                    <path d={`M${pos(wire.from).x + width(fromNode)},${pos(wire.from).y + portY(fromNode, wire.port)} L${wire.at.x},${wire.at.y}`} />
                  </svg>
                ) : null}
                {edges.map((e, i) =>
                  e.link && free ? (
                    <span
                      key={`link-${i}`}
                      className={`wfc-tools${hover === linkKey(e) || selected === `link:${linkKey(e)}` ? " on" : ""}`}
                      style={{ left: path(e).lx, top: path(e).ly }}
                      onPointerEnter={() => setHover(linkKey(e))}
                      onPointerLeave={() => setHover("")}
                    >
                      {canAdd ? (
                        <button
                          type="button"
                          aria-label={`Add a step between ${byId.get(e.from)?.title} and ${byId.get(e.to)?.title}`}
                          title="Add a step here"
                          onClick={() => (e.addAt !== undefined ? onSelect(`add:${e.addAt}`) : onAdd({ from: e.from, port: e.port, to: e.to }))}
                        >
                          <WfIcon name="plus" size={14} />
                        </button>
                      ) : null}
                      <button type="button" className="wfc-cut" aria-label={`Remove the connection from ${byId.get(e.from)?.title} to ${byId.get(e.to)?.title}`} title="Remove this connection" onClick={() => onDisconnect(e)}>
                        <WfIcon name="trash" size={14} />
                      </button>
                    </span>
                  ) : canAdd && e.addAt !== undefined ? (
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
                    <div key={n.id} data-node={n.id} className={`wfc-node wfc-${n.kind}${n.agent ? " wfc-agent" : ""}${n.loose ? " loose" : ""}${wire && canTake(n) && n.id !== wire.from ? " target" : ""}${wire?.over === n.id ? " over" : ""}${on ? " on" : ""}${moving?.id === n.id ? " moving" : ""}${st ? ` wfc-st-${st}` : ""}`} style={{ left: p.x, top: p.y, width: width(n) }}>
                      <button
                        type="button"
                        className="wfc-body"
                        style={n.agent ? undefined : { height: tall(n) }}
                        aria-pressed={on}
                        aria-label={`${n.title}: ${n.sub}${st ? `, ${STATUS_WORD[st] || st}` : ""}`}
                        onPointerDown={(e) => down(e, n.id)}
                        onPointerMove={move}
                        onPointerUp={up}
                        onPointerCancel={() => {
                          window.clearTimeout(drag.current?.timer);
                          drag.current = null;
                          setMoving(null);
                        }}
                        onContextMenu={(e) => drag.current?.touch && e.preventDefault()}
                        onClick={() => {
                          if (skipClick.current) return;
                          if (!wire) return onSelect(key);
                          if (canTake(n)) link({ from: wire.from, port: wire.port, to: n.id });
                          else setSaid(n.kind === "result" ? "The last step on each path leads to the result by itself." : "Nothing can run before the start.");
                        }}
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
                        {n.kind !== "result" && !outs(n).length ? <span className="wfc-dot out" aria-hidden /> : null}
                        {badge}
                      </button>
                      {outs(n).map((o) => (
                        <button
                          key={`out-${o.id}`}
                          type="button"
                          className={`wfc-out${wire && wire.from === n.id && (wire.port || "") === o.id ? " on" : ""}`}
                          style={{ top: portY(n, o.id) }}
                          aria-label={`Connect ${n.title}${o.label ? ` (${o.label})` : ""} to a step`}
                          title="Drag to a step to connect it, or press and then choose the step"
                          onPointerDown={(e) => {
                            if (e.button !== 0) return;
                            e.currentTarget.setPointerCapture(e.pointerId);
                            wireStart.current = { x: e.clientX, y: e.clientY, moved: false };
                          }}
                          onPointerMove={(e) => {
                            const d = wireStart.current;
                            if (!d || (!d.moved && Math.abs(e.clientX - d.x) + Math.abs(e.clientY - d.y) < 6)) return;
                            d.moved = true;
                            // Near an edge the board scrolls, so a step out of sight can be reached.
                            const el = board.current!;
                            const r = el.getBoundingClientRect();
                            const push = (v: number, lo: number, hi: number) => (v < lo + 36 ? -14 : v > hi - 36 ? 14 : 0);
                            el.scrollBy(push(e.clientX, r.left, r.right), push(e.clientY, r.top, r.bottom));
                            const over = under(e.clientX, e.clientY);
                            setWire({ from: n.id, port: o.id || undefined, at: spot(e.clientX, e.clientY), over: over !== n.id ? over : "" });
                          }}
                          onPointerUp={(e) => {
                            const d = wireStart.current;
                            wireStart.current = null;
                            if (!d?.moved) return;
                            skipDot.current = true;
                            window.setTimeout(() => (skipDot.current = false), 0);
                            const to = byId.get(under(e.clientX, e.clientY));
                            const r = board.current!.getBoundingClientRect();
                            const inside = e.clientX > r.left && e.clientX < r.right && e.clientY > r.top && e.clientY < r.bottom;
                            if (to && canTake(to) && to.id !== n.id) return link({ from: n.id, port: o.id || undefined, to: to.id });
                            setWire(null);
                            if (to?.kind === "result") setSaid("The last step on each path leads to the result by itself.");
                            else if (!to && inside && canAdd) {
                              const p = spot(e.clientX, e.clientY);
                              onAdd({ from: n.id, port: o.id || undefined, to: "" }, { x: Math.max(0, Math.round(p.x)), y: Math.max(0, Math.round(p.y - MID)) }, { ...placed, [HORIZONTAL]: { x: 1, y: 1 } });
                            }
                          }}
                          onPointerCancel={() => {
                            wireStart.current = null;
                            setWire(null);
                          }}
                          onClick={() => {
                            if (skipDot.current) return;
                            setSaid("");
                            setWire((cur) => (cur && cur.from === n.id && (cur.port || "") === o.id ? null : { from: n.id, port: o.id || undefined }));
                          }}
                        >
                          <span className="wfc-dot" aria-hidden />
                          {o.label ? <span className="wfc-port">{o.label}</span> : null}
                        </button>
                      ))}
                      {flow && canAdd
                        ? outs(n).filter((o) => !used(n.id, o.id) && (n.kind !== "trigger" || o.id === "")).map((o) => (
                            <button
                              key={`next-${o.id}`}
                              type="button"
                              className={`wfc-next${o.label ? " far" : ""}`}
                              style={{ top: portY(n, o.id) }}
                              aria-label={`Add a step after ${n.title}${o.label ? ` (${o.label})` : ""}`}
                              title="Add the next step"
                              onClick={() => onAdd({ from: n.id, port: o.id || undefined, to: "" })}
                            >
                              <WfIcon name="plus" size={14} />
                            </button>
                          ))
                        : null}
                      {n.kind === "step" && free ? (
                        <span className="wfc-actions">
                          {canAdd ? (
                            <button type="button" aria-label={`Duplicate ${n.title}`} title="Duplicate" onClick={() => onDuplicate(n.id)}>
                              <WfIcon name="copy" size={15} />
                            </button>
                          ) : null}
                          {steps.length > 1 ? (
                            <button type="button" aria-label={`Remove ${n.title}`} title="Remove" onClick={() => onRemove(n.id)}>
                              <WfIcon name="trash" size={15} />
                            </button>
                          ) : null}
                        </span>
                      ) : null}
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
                        <span className="wfc-caption" style={{ top: tall(n) + 6 }} aria-hidden>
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
          {wire && !wire.at ? (
            <div className="wfc-hint" role="status">
              <span>Choose the step to run after {fromNode?.title}{wire.port ? ` (${fromNode?.ports.find((p) => p.id === wire.port)?.label || ""})` : ""}.</span>
              {canAdd ? (
                <button
                  type="button"
                  onClick={() => {
                    setWire(null);
                    onAdd({ from: wire.from, port: wire.port, to: "" });
                  }}
                >
                  New step
                </button>
              ) : null}
              <button type="button" onClick={() => setWire(null)}>
                Cancel
              </button>
            </div>
          ) : said ? (
            <div className="wfc-hint" role="status">
              <span>{said}</span>
              <button type="button" onClick={() => setSaid("")}>
                OK
              </button>
            </div>
          ) : null}
          <div className="wfc-zoom" role="group" aria-label="View">
            <button type="button" onClick={undo} disabled={!undo} aria-label="Undo" title="Undo">
              <WfIcon name="undo" size={16} />
            </button>
            <button type="button" onClick={redo} disabled={!redo} aria-label="Redo" title="Redo">
              <WfIcon name="redo" size={16} />
            </button>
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
