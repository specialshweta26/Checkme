// Editing a workflow's connections (docs/AGENT_BUILDER.md "Connections"). Each step of a "flow" keeps what it runs
// after; everything here returns new steps and leaves the ones it was given alone. The server checks the same rules
// (apps/api/app/workflows/flow.py).

import type { Workflow, WorkflowAfter, WorkflowStep } from "../lib";

export type Port = { id: string; label: string };
export type Link = { from: string; port?: string; to: string };

export const TRIGGER = "trigger";
export const newId = () => `s${Date.now().toString(36)}${Math.floor(Math.random() * 1296).toString(36)}`;

/** The ways out of a step that branches; other steps have one way out and return []. */
export function portsOf(s?: WorkflowStep): Port[] {
  if (s?.type === "if") return [{ id: "yes", label: "Yes" }, { id: "no", label: "No" }];
  if (s?.type === "switch") return (s.config?.cases || []).map((c, i) => ({ id: c.id, label: c.name || `Path ${i + 1}` }));
  return [];
}

export const linkKey = (l: Link) => [l.from, l.port || "", l.to].join("\t");
export function readKey(key: string): Link {
  const [from, port, to] = key.split("\t");
  return { from: from || "", port: port || undefined, to: to || "" };
}

const same = (a: WorkflowAfter, b: WorkflowAfter) => a.from === b.from && (a.port || "") === (b.port || "");

/** Drop connections from steps or ways out that are gone, and doubles. A plain step has no port. */
export function tidy(steps: WorkflowStep[]): WorkflowStep[] {
  const by = new Map(steps.map((s) => [s.id!, s]));
  return steps.map((s) => {
    const after: WorkflowAfter[] = [];
    for (const e of s.after || []) {
      if (e.from !== TRIGGER && !by.has(e.from)) continue;
      const ports = portsOf(by.get(e.from));
      const next: WorkflowAfter = ports.length ? { from: e.from, port: e.port || ports[0].id } : { from: e.from };
      if (ports.length && !ports.some((p) => p.id === next.port)) continue;
      if (!after.some((x) => same(x, next))) after.push(next);
    }
    return { ...s, after };
  });
}

/** Every step that runs before this one. */
export function ancestors(steps: WorkflowStep[], id: string): Set<string> {
  const by = new Map(steps.map((s) => [s.id!, s]));
  const out = new Set<string>();
  const todo = [id];
  while (todo.length)
    for (const e of by.get(todo.pop()!)?.after || [])
      if (by.has(e.from) && !out.has(e.from)) {
        out.add(e.from);
        todo.push(e.from);
      }
  return out;
}

/** The steps a run can get to from the start. */
export function reachable(steps: WorkflowStep[]): Set<string> {
  const out = new Set<string>();
  for (let grew = true; grew; ) {
    grew = false;
    for (const s of steps)
      if (!out.has(s.id!) && (s.after || []).some((e) => e.from === TRIGGER || out.has(e.from))) {
        out.add(s.id!);
        grew = true;
      }
  }
  return out;
}

/** How far each step is from the start: 1 for the first ones, one more than the furthest step before it for the rest. */
export function levels(steps: WorkflowStep[]): Map<string, number> {
  const by = new Map(steps.map((s) => [s.id!, s]));
  const out = new Map<string, number>();
  const visit = (id: string, trail: string[]): number => {
    if (out.has(id)) return out.get(id)!;
    if (trail.includes(id)) return 0;
    const n = 1 + Math.max(0, ...(by.get(id)?.after || []).filter((e) => by.has(e.from)).map((e) => visit(e.from, [...trail, id])));
    out.set(id, n);
    return n;
  };
  steps.forEach((s) => visit(s.id!, []));
  return out;
}

/** Steps with nothing after them: what they produce is the run's result. */
export const ends = (steps: WorkflowStep[]) => steps.filter((s) => !steps.some((t) => (t.after || []).some((e) => e.from === s.id)));

/** Why two steps can't be connected, or "". */
export function whyNot(steps: WorkflowStep[], l: Link): string {
  const to = steps.find((s) => s.id === l.to);
  if (!to) return "Connect it to a step.";
  if (l.from === l.to) return "A step can't run after itself.";
  if ((to.after || []).some((e) => same(e, { from: l.from, port: l.port }))) return "Those are already connected.";
  if (l.from !== TRIGGER && ancestors(steps, l.from).has(l.to)) return "That would go round in a loop. To repeat a step, use Run once per item in its settings.";
  return "";
}

export const connect = (steps: WorkflowStep[], l: Link) =>
  tidy(steps.map((s) => (s.id === l.to ? { ...s, after: [...(s.after || []), { from: l.from, ...(l.port ? { port: l.port } : {}) }] } : s)));

export const disconnect = (steps: WorkflowStep[], l: Link) =>
  steps.map((s) => (s.id === l.to ? { ...s, after: (s.after || []).filter((e) => !same(e, { from: l.from, port: l.port })) } : s));

/** Put a new step on a connection, or after a step's way out when `at.to` is empty. */
export function insert(steps: WorkflowStep[], step: WorkflowStep, at: Link): WorkflowStep[] {
  const after: WorkflowAfter[] = at.from ? [{ from: at.from, ...(at.port ? { port: at.port } : {}) }] : [];
  const placed = { ...step, after };
  const rest = at.to ? steps.map((s) => (s.id === at.to ? { ...s, after: (s.after || []).map((e) => (same(e, { from: at.from, port: at.port }) ? { from: step.id! } : e)) } : s)) : steps;
  const i = at.to ? rest.findIndex((s) => s.id === at.to) : at.from ? rest.findIndex((s) => s.id === at.from) + 1 : rest.length;
  return tidy([...rest.slice(0, i || (at.from === TRIGGER ? 0 : rest.length)), placed, ...rest.slice(i || (at.from === TRIGGER ? 0 : rest.length))]);
}

/** Take a step out; what ran after it now runs after what was before it. */
export function remove(steps: WorkflowStep[], id: string): WorkflowStep[] {
  const gone = steps.find((s) => s.id === id);
  const left = steps
    .filter((s) => s.id !== id)
    .map((s) => ((s.after || []).some((e) => e.from === id) ? { ...s, after: (s.after || []).flatMap((e) => (e.from === id ? gone?.after || [] : [e])) } : s));
  return tidy(left);
}

/** The same work with its connections written out, so they can be edited. A supervisor plans as it goes and has none. */
export function toFlow(wf: Workflow): Partial<Workflow> {
  if (wf.mode === "flow") return {};
  const steps: WorkflowStep[] = (wf.mode === "single" ? wf.steps.slice(0, 1) : wf.steps).map((s, i) => ({ ...s, id: s.id || `s${i + 1}` }));
  const start: WorkflowAfter[] = [{ from: TRIGGER }];
  let out: WorkflowStep[];
  if (wf.mode === "parallel" && wf.merge) {
    out = [...steps.map((s) => ({ ...s, after: start, on_error: "continue" as const })), { ...wf.merge, id: "merge", name: wf.merge.name || "Merge", after: steps.map((s) => ({ from: s.id! })) }];
  } else if (wf.mode === "router" && wf.merge) {
    const cases = steps.map((s) => ({ id: s.id!, name: s.name, when: (s.instruction || "").slice(0, 500) }));
    out = [
      { id: "router", name: wf.merge.name || "Router", instruction: "", type: "switch", config: { instruction: wf.merge.instruction || "", cases }, after: start },
      ...steps.map((s) => ({ ...s, after: [{ from: "router", port: s.id! }] })),
    ];
  } else {
    out = steps.map((s, i) => {
      const picked = s.type === "merge" && Array.isArray(s.config?.from) ? s.config.from.filter((x) => steps.slice(0, i).some((p) => p.id === x)) : [];
      return { ...s, after: picked.length ? picked.map((from) => ({ from })) : i ? [{ from: steps[i - 1].id! }] : start };
    });
  }
  return { mode: "flow", steps: tidy(out), merge: null };
}

/** Is it one chain, first step to last? */
export const isChain = (steps: WorkflowStep[]) =>
  steps.every((s, i) => !portsOf(s).length && (s.after || []).length === 1 && s.after![0].from === (i ? steps[i - 1].id : TRIGGER));
