"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { apiError } from "../lib";

// The Brain view of a linked Memoryx project (docs/ORG_KNOWLEDGE.md "Brain"): what Memoryx remembers about you, the
// knowledge-graph facts around those topics and the wiki pages about them, drawn as a graph like an Obsidian vault.

type Memory = { id: string; content: string; kind: string; entities: string[]; created_at: string };
type Fact = { subject: string; subject_type: string; predicate: string; object: string; object_type: string; statement: string; date: string; sources: string[] };
type Wiki = { title: string; path: string; summary: string };
type BrainData = { source: string; query: string; topics: string[]; memories: Memory[]; facts: Fact[]; wiki: Wiki[]; errors: string[] };

type Kind = "memory" | "entity" | "wiki";
type Node = { id: string; label: string; kind: Kind; x: number; y: number; vx: number; vy: number; degree: number; detail: string };
type Edge = { a: string; b: string; label: string };

const W = 900;
const H = 560;
const COLORS: Record<Kind, string> = { memory: "#f26b3a", entity: "#4c7dff", wiki: "#2bb39a" };

async function load(kbId: string, q: string): Promise<BrainData> {
  const res = await fetch(`/api/knowledge-bases/${kbId}/brain${q ? `?q=${encodeURIComponent(q)}` : ""}`, { credentials: "include", cache: "no-store" });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "Couldn't open the brain"));
  return data as BrainData;
}

function short(text: string, n = 38) {
  return text.length > n ? `${text.slice(0, n - 1)}…` : text;
}

export function buildGraph(d: BrainData): { nodes: Node[]; edges: Edge[] } {
  const nodes = new Map<string, Node>();
  const edges: Edge[] = [];
  const add = (id: string, label: string, kind: Kind, detail = "") => {
    if (!nodes.has(id)) {
      // Deterministic start positions (a spiral), so the same data always settles into the same picture.
      const i = nodes.size;
      const r = 20 + 9 * Math.sqrt(i) * 6;
      const t = i * 2.4;
      nodes.set(id, { id, label, kind, x: W / 2 + r * Math.cos(t), y: H / 2 + r * Math.sin(t), vx: 0, vy: 0, degree: 0, detail });
    }
    return id;
  };
  const ent = (name: string) => add(`e:${name.toLowerCase()}`, name, "entity");
  const link = (a: string, b: string, label = "") => {
    if (a === b) return;
    edges.push({ a, b, label });
    nodes.get(a)!.degree++;
    nodes.get(b)!.degree++;
  };
  for (const m of d.memories) {
    const id = add(`m:${m.id}`, short(m.content), "memory", `${m.kind}: ${m.content}`);
    for (const e of m.entities) link(id, ent(e));
  }
  for (const f of d.facts) {
    const s = ent(f.subject);
    if (f.object && f.object_type) link(s, ent(f.object), f.predicate);
    const n = nodes.get(s)!;
    n.detail = n.detail ? `${n.detail}\n${f.statement}` : f.statement;
  }
  const names = [...nodes.values()].filter((n) => n.kind === "entity");
  for (const w of d.wiki) {
    const id = add(`w:${w.path || w.title}`, short(w.title || w.path), "wiki", `${w.title}\n${w.path}\n${w.summary}`);
    const title = (w.title + " " + w.summary).toLowerCase();
    for (const n of names) if (n.label.length > 2 && title.includes(n.label.toLowerCase())) link(id, n.id);
  }
  return { nodes: [...nodes.values()], edges };
}

/** A small force layout: nodes repel, links pull, everything drifts to the middle. */
function settle(nodes: Node[], edges: Edge[], rounds = 260) {
  const at = new Map(nodes.map((n) => [n.id, n]));
  for (let r = 0; r < rounds; r++) {
    const cool = 1 - r / rounds;
    for (let i = 0; i < nodes.length; i++) {
      const a = nodes[i];
      for (let j = i + 1; j < nodes.length; j++) {
        const b = nodes[j];
        let dx = a.x - b.x;
        let dy = a.y - b.y;
        const d2 = dx * dx + dy * dy || 0.01;
        if (d2 > 90000) continue;
        const f = 900 / d2;
        dx *= f;
        dy *= f;
        a.vx += dx;
        a.vy += dy;
        b.vx -= dx;
        b.vy -= dy;
      }
    }
    for (const e of edges) {
      const a = at.get(e.a)!;
      const b = at.get(e.b)!;
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const d = Math.sqrt(dx * dx + dy * dy) || 1;
      const f = (d - 55) * 0.02;
      a.vx += (dx / d) * f;
      a.vy += (dy / d) * f;
      b.vx -= (dx / d) * f;
      b.vy -= (dy / d) * f;
    }
    for (const n of nodes) {
      n.vx += (W / 2 - n.x) * 0.004;
      n.vy += (H / 2 - n.y) * 0.004;
      const step = Math.min(12, Math.hypot(n.vx, n.vy)) * cool;
      const len = Math.hypot(n.vx, n.vy) || 1;
      n.x += (n.vx / len) * step;
      n.y += (n.vy / len) * step;
      n.vx *= 0.5;
      n.vy *= 0.5;
    }
  }
}

export function Brain({ kbId, kbName, onClose }: { kbId: string; kbName: string; onClose: () => void }) {
  const [tab, setTab] = useState<"graph" | "memories" | "wiki">("graph");
  const [q, setQ] = useState("");
  const [data, setData] = useState<BrainData | null>(null);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [picked, setPicked] = useState<string>("");
  const [view, setView] = useState({ x: 0, y: 0, k: 1 });
  const drag = useRef<{ x: number; y: number } | null>(null);

  async function open(query = q) {
    setBusy(true);
    setError("");
    setPicked("");
    try {
      setData(await load(kbId, query.trim()));
      setView({ x: 0, y: 0, k: 1 });
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    open("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [kbId]);

  const graph = useMemo(() => {
    if (!data) return null;
    const g = buildGraph(data);
    settle(g.nodes, g.edges);
    // Fit the picture to the nodes (room on the right for labels), whatever size the graph settled to.
    const xs = g.nodes.map((n) => n.x);
    const ys = g.nodes.map((n) => n.y);
    const x0 = Math.min(...xs, W / 2) - 40;
    const y0 = Math.min(...ys, H / 2) - 30;
    const bw = Math.max(Math.max(...xs, W / 2) - x0 + 150, 360);
    const bh = Math.max(Math.max(...ys, H / 2) - y0 + 30, 240);
    return { ...g, box: { x: x0, y: y0, w: bw, h: bh } };
  }, [data]);

  const near = useMemo(() => {
    const s = new Set<string>();
    if (!graph || !picked) return s;
    s.add(picked);
    for (const e of graph.edges) {
      if (e.a === picked) s.add(e.b);
      if (e.b === picked) s.add(e.a);
    }
    return s;
  }, [graph, picked]);

  async function forget(m: Memory) {
    try {
      const res = await fetch(`/api/knowledge-bases/${kbId}/memories/${m.id}`, { method: "DELETE", credentials: "include" });
      const out = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(apiError(out, "Couldn't delete it"));
      setData((d) => (d ? { ...d, memories: d.memories.filter((x) => x.id !== m.id) } : d));
    } catch (e: any) {
      setError(e.message);
    }
  }

  const node = graph?.nodes.find((n) => n.id === picked);
  const pickedEdges = graph && picked ? graph.edges.filter((e) => e.a === picked || e.b === picked) : [];
  const byId = new Map(graph?.nodes.map((n) => [n.id, n]) || []);

  return (
    <section className="kb-brain" aria-label={`Brain of ${kbName}`}>
      <div className="kb-brain-head">
        <div className="kb-brain-tabs" role="tablist">
          {(["graph", "memories", "wiki"] as const).map((t) => (
            <button key={t} role="tab" aria-selected={tab === t} className={`btn small ${tab === t ? "" : "secondary"}`} type="button" onClick={() => setTab(t)}>
              {t === "graph" ? "Graph" : t === "memories" ? `Memories${data ? ` (${data.memories.length})` : ""}` : `Wiki${data ? ` (${data.wiki.length})` : ""}`}
            </button>
          ))}
        </div>
        <div className="wf-run-row">
          <input aria-label="Topic" className="api-test-path" placeholder="Focus on a topic, person or project" value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === "Enter" && open()} />
          <button className="btn small secondary" type="button" onClick={() => open()} disabled={busy}>
            {busy ? "Loading…" : q.trim() ? "Focus" : "Refresh"}
          </button>
          <button className="btn small secondary" type="button" onClick={onClose}>
            Close
          </button>
        </div>
      </div>
      {error ? <p className="err">{error}</p> : null}
      {data?.errors.length ? <p className="faint">Partly unavailable: {data.errors.join("; ")}</p> : null}
      {data && tab === "graph" ? (
        <>
          <p className="faint">
            {graph!.nodes.length} nodes · {graph!.edges.length} links{data.topics.length ? ` · around ${data.topics.join(", ")}` : ""}
            <span className="kb-legend">
              <i style={{ background: COLORS.memory }} /> Memory <i style={{ background: COLORS.entity }} /> Entity <i style={{ background: COLORS.wiki }} /> Wiki page
            </span>
          </p>
          {graph!.nodes.length ? (
            <div className="kb-graph-wrap">
              <svg
                className="kb-graph"
                viewBox={`${graph!.box.x} ${graph!.box.y} ${graph!.box.w} ${graph!.box.h}`}
                role="img"
                aria-label="Memory graph"
                onWheel={(e) => {
                  const k = Math.min(4, Math.max(0.3, view.k * (e.deltaY < 0 ? 1.12 : 0.89)));
                  setView((v) => ({ ...v, k }));
                }}
                onPointerDown={(e) => (drag.current = { x: e.clientX, y: e.clientY })}
                onPointerMove={(e) => {
                  if (!drag.current) return;
                  // Screen pixels to drawing units, so the graph follows the pointer at any size.
                  const unit = graph!.box.w / (e.currentTarget.getBoundingClientRect().width || graph!.box.w);
                  const dx = (e.clientX - drag.current.x) * unit;
                  const dy = (e.clientY - drag.current.y) * unit;
                  drag.current = { x: e.clientX, y: e.clientY };
                  setView((v) => ({ ...v, x: v.x + dx, y: v.y + dy }));
                }}
                onPointerUp={() => (drag.current = null)}
                onPointerLeave={() => (drag.current = null)}
              >
                <g
                  transform={`translate(${view.x} ${view.y}) translate(${graph!.box.x + graph!.box.w / 2} ${graph!.box.y + graph!.box.h / 2}) scale(${view.k}) translate(${-(graph!.box.x + graph!.box.w / 2)} ${-(graph!.box.y + graph!.box.h / 2)})`}
                >
                  {graph!.edges.map((e, i) => {
                    const a = byId.get(e.a)!;
                    const b = byId.get(e.b)!;
                    const lit = picked && (e.a === picked || e.b === picked);
                    return <line key={i} x1={a.x} y1={a.y} x2={b.x} y2={b.y} className={lit ? "kb-edge lit" : picked ? "kb-edge dim" : "kb-edge"} />;
                  })}
                  {graph!.nodes.map((n) => {
                    const r = Math.min(11, 3.5 + Math.sqrt(n.degree) * 1.6);
                    const dim = picked && !near.has(n.id);
                    return (
                      <g key={n.id} className={dim ? "kb-node dim" : "kb-node"} onClick={(ev) => { ev.stopPropagation(); setPicked(n.id === picked ? "" : n.id); }}>
                        <circle cx={n.x} cy={n.y} r={r} fill={COLORS[n.kind]} stroke={n.id === picked ? "currentColor" : "none"} strokeWidth={2} />
                        {graph!.nodes.length <= 60 || n.degree > 2 || near.has(n.id) ? (
                          <text x={n.x + r + 3} y={n.y + 3}>
                            {n.label}
                          </text>
                        ) : (
                          <title>{n.label}</title>
                        )}
                      </g>
                    );
                  })}
                </g>
              </svg>
              {node ? (
                <aside className="kb-node-card">
                  <strong>{node.label}</strong> <span className="faint">{node.kind === "wiki" ? "Wiki page" : node.kind === "memory" ? "Memory" : "Entity"}</span>
                  {node.detail ? node.detail.split("\n").slice(0, 8).map((line, i) => <p key={i}>{line}</p>) : null}
                  {pickedEdges.filter((e) => e.label).slice(0, 10).map((e, i) => (
                    <p key={`r${i}`} className="faint">
                      {byId.get(e.a)!.label} — {e.label} → {byId.get(e.b)!.label}
                    </p>
                  ))}
                  <button className="btn small secondary" type="button" onClick={() => { setQ(node.kind === "entity" ? node.label : q); if (node.kind === "entity") open(node.label); }} disabled={node.kind !== "entity"}>
                    Focus on this
                  </button>
                </aside>
              ) : null}
            </div>
          ) : (
            <p className="muted">
              Nothing to draw yet. Ask an agent whose memory is on Memoryx to remember something, or build the knowledge graph for this project in Memoryx, then refresh.
            </p>
          )}
        </>
      ) : null}
      {data && tab === "memories" ? (
        data.memories.length ? (
          <div className="kb-results">
            {data.memories.map((m) => (
              <p key={m.id} className="kb-memory">
                <span>
                  <span className="faint">{m.kind}{m.created_at ? ` · ${new Date(m.created_at).toLocaleString()}` : ""}</span>
                  <br />
                  {m.content}
                  {m.entities.length ? <span className="faint"> · {m.entities.join(", ")}</span> : null}
                </span>
                <button className="btn small secondary" type="button" onClick={() => forget(m)}>
                  Forget
                </button>
              </p>
            ))}
          </div>
        ) : (
          <p className="muted">Memoryx has no memories about you in this project yet. What an agent on Memoryx remembers appears here within a minute.</p>
        )
      ) : null}
      {data && tab === "wiki" ? (
        data.wiki.length ? (
          <div className="kb-results">
            {data.wiki.map((w, i) => (
              <p key={i}>
                <strong>{w.title || w.path}</strong> <span className="faint">{w.path}</span>
                <br />
                {w.summary}
              </p>
            ))}
          </div>
        ) : (
          <p className="muted">No wiki pages about {data.topics.join(", ") || "this"} yet. Try a topic above.</p>
        )
      ) : null}
    </section>
  );
}
