"use client";

import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { AppShell } from "../components/AppShell";
import { AgentAvatar } from "../components/AgentAvatar";
import { AgentSelect, Select } from "../components/Select";
import { Markdown } from "../components/Markdown";
import { WorkflowCanvas } from "./Canvas";
import {
  apiConnectionsApi,
  chatHref,
  getMe,
  listConnectorSummaries,
  listSkills,
  loadWorkspace,
  workflowsApi,
  type AgentSkill,
  type ApiConnection,
  type ConnectorSummary,
  type StepScope,
  type WorkflowDeliver,
  type Me,
  type StepRecord,
  type Workflow,
  type WorkflowMode,
  type WorkflowRun,
  type WorkflowStep,
  type WorkflowStepType,
  type WorkflowBlockConfig,
  type WorkflowTemplate,
  type WorkflowTrigger,
  type WorkspaceAgent,
} from "../lib";

// What a step can be narrowed to (phase 3): the user's connectors and saved APIs, loaded once per editor.
const ToolsContext = createContext<{ connectors: ConnectorSummary[]; apis: ApiConnection[] }>({ connectors: [], apis: [] });

// Workflows (docs/AGENT_BUILDER.md): one agent or a team of agents that does a piece of repetitive work end to end.
// URL: /workflows?tab=mine|templates, /workflows?id=<workflow id>&run=<run id>

const MODE_LABEL: Record<WorkflowMode, string> = {
  single: "Single agent",
  sequential: "Sequential",
  parallel: "Parallel + merge",
  router: "Router",
  supervisor: "Supervisor",
};
const MODE_HINT: Record<WorkflowMode, string> = {
  single: "One agent does the whole task.",
  sequential: "Steps run in order; each step gets the previous step's output.",
  parallel: "Branches run at the same time on the same input; a merge step combines them.",
  router: "A quick decision picks the one step that fits the input; only that step runs.",
  supervisor: "A supervisor hands tasks to the workers (up to 6), then writes the final answer.",
};
const MODES: WorkflowMode[] = ["single", "sequential", "parallel", "router", "supervisor"];
// Modes with a lead step, kept in `merge`: the merge step, the router or the supervisor.
const LEAD: Partial<Record<WorkflowMode, { name: string; role: string; instruction: string }>> = {
  parallel: { name: "Merge", role: "Editor.", instruction: "Combine the branch outputs into one clear result." },
  router: { name: "Router", role: "", instruction: "Pick the one step that fits the input best." },
  supervisor: { name: "Supervisor", role: "Team lead.", instruction: "Get the work done well using the workers, then write the final result." },
};
const leadNames = (mode: WorkflowMode, steps: string[]) =>
  mode === "parallel" ? [...steps, "Merge"] : mode === "router" ? ["Router", ...steps] : mode === "supervisor" ? ["Supervisor", ...steps] : steps;
const STATUS_LABEL: Record<string, string> = {
  queued: "Queued",
  pending: "Waiting",
  running: "Running",
  retrying: "Retrying",
  succeeded: "Done",
  failed: "Failed",
  skipped: "Skipped",
  needs_approval: "Needs approval",
  awaiting_approval: "Waiting for your OK",
  waiting_approval: "Paused for approval",
  declined: "Declined",
  expired: "Expired",
};
const TRIGGER_LABEL: Record<string, string> = {
  manual: "Run by hand",
  schedule: "On a schedule",
  webhook: "Webhook",
  mail: "When mail arrives",
  meeting: "Before meetings",
  page: "When a page changes",
};
const RUN_TRIGGER: Record<string, string> = { workflow: "From another workflow", schedule: "On schedule", webhook: "Webhook", mail: "From mail", meeting: "Before a meeting", page: "Page changed" };
const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

function params() {
  if (typeof window === "undefined") return { id: "", run: "", tab: "mine" };
  const q = new URLSearchParams(window.location.search);
  return { id: q.get("id") || "", run: q.get("run") || "", tab: q.get("tab") === "templates" ? "templates" : "mine" };
}

function setUrl(next: { id?: string; run?: string; tab?: string }) {
  const q = new URLSearchParams();
  if (next.id) q.set("id", next.id);
  if (next.run) q.set("run", next.run);
  if (!next.id && next.tab && next.tab !== "mine") q.set("tab", next.tab);
  const s = q.toString();
  window.history.pushState(null, "", `/workflows${s ? `?${s}` : ""}`);
}

function when(iso?: string | null) {
  if (!iso) return "—";
  const d = new Date(iso);
  return d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

function secs(ms?: number | null) {
  if (ms == null) return "";
  return ms < 1000 ? `${ms} ms` : ms < 60000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms / 60000)} min`;
}

function StatusBadge({ status }: { status: string }) {
  return <span className={`wf-status wf-status-${status}`}>{STATUS_LABEL[status] || status}</span>;
}

function ModeBadge({ mode }: { mode: WorkflowMode }) {
  return <span className={`wf-mode wf-mode-${mode}`}>{MODE_LABEL[mode] || mode}</span>;
}

/** A small left-to-right chain of step names, used on cards. */
function MiniChain({ mode, names }: { mode: WorkflowMode; names: string[] }) {
  if (mode === "router" || mode === "supervisor") {
    const lead = mode === "router" ? "Router" : "Supervisor";
    const rest = names.filter((n) => n !== lead);
    return (
      <div className="wf-mini" aria-label={mode === "router" ? `A router picks one of ${rest.join(", ")}` : `A supervisor directs ${rest.join(", ")}`}>
        <span className="wf-mini-node wf-mini-merge">{lead}</span>
        <span className="wf-mini-arrow" aria-hidden>
          {mode === "router" ? "→ one of" : "⇄"}
        </span>
        <span className="wf-mini-stack">
          {rest.map((n) => (
            <span key={n} className="wf-mini-node">
              {n}
            </span>
          ))}
        </span>
      </div>
    );
  }
  if (mode === "parallel") {
    const branches = names.filter((n) => n !== "Merge");
    return (
      <div className="wf-mini" aria-label={`${branches.join(", ")} in parallel, then merge`}>
        <span className="wf-mini-stack">
          {branches.map((n) => (
            <span key={n} className="wf-mini-node">
              {n}
            </span>
          ))}
        </span>
        <span className="wf-mini-arrow" aria-hidden>
          →
        </span>
        <span className="wf-mini-node wf-mini-merge">Merge</span>
      </div>
    );
  }
  return (
    <div className="wf-mini" aria-label={names.join(", then ")}>
      {names.map((n, i) => (
        <span key={`${n}-${i}`} className="wf-mini-item">
          {i ? (
            <span className="wf-mini-arrow" aria-hidden>
              →
            </span>
          ) : null}
          <span className="wf-mini-node">{n}</span>
        </span>
      ))}
    </div>
  );
}

export default function WorkflowsPage() {
  const [me, setMe] = useState<Me | null>(null);
  const [agents, setAgents] = useState<WorkspaceAgent[]>([]);
  const [tab, setTab] = useState("mine");
  const [openId, setOpenId] = useState("");
  const [openRun, setOpenRun] = useState("");
  const [workflows, setWorkflows] = useState<Workflow[] | null>(null);
  const [templates, setTemplates] = useState<WorkflowTemplate[]>([]);
  const [categories, setCategories] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [counts, setCounts] = useState<Record<string, Record<string, number>>>({});
  const importRef = useRef<HTMLInputElement>(null);

  const refresh = useCallback(async () => {
    workflowsApi
      .stats(7)
      .then((d) => setCounts(d.counts))
      .catch(() => undefined);
    try {
      setWorkflows(await workflowsApi.list());
    } catch (e: any) {
      setError(e.message);
    }
  }, []);

  useEffect(() => {
    const p = params();
    setTab(p.tab);
    setOpenId(p.id);
    setOpenRun(p.run);
    getMe()
      .then((user) => {
        if (!user) window.location.replace("/login");
        else setMe(user);
      })
      .catch(() => window.location.replace("/login"));
    loadWorkspace()
      .then((w) => setAgents((w.agents || []).filter((a: WorkspaceAgent) => !a.archived)))
      .catch(() => undefined);
    workflowsApi
      .templates()
      .then((d) => {
        setTemplates(d.templates);
        setCategories(d.categories);
      })
      .catch(() => undefined);
    refresh();
    const onPop = () => {
      const q = params();
      setTab(q.tab);
      setOpenId(q.id);
      setOpenRun(q.run);
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, [refresh]);

  function open(id: string, run = "") {
    setOpenId(id);
    setOpenRun(run);
    setUrl({ id, run });
    window.scrollTo({ top: 0 });
  }

  function back() {
    setOpenId("");
    setOpenRun("");
    setUrl({ tab });
    refresh();
  }

  async function useTemplate(key: string) {
    setBusy(key);
    setError("");
    try {
      const wf = await workflowsApi.fromTemplate(key);
      await refresh();
      if (wf.webhook_secret) sessionStorageSet(`wf-secret-${wf.id}`, wf.webhook_secret);
      open(wf.id);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy("");
    }
  }

  async function importFile(file: File) {
    setBusy("import");
    setError("");
    try {
      const text = await file.text();
      let spec: unknown;
      try {
        spec = JSON.parse(text);
      } catch {
        throw new Error("That file isn't JSON.");
      }
      const wf = await workflowsApi.importJson(spec);
      await refresh();
      if (wf.webhook_secret) sessionStorageSet(`wf-secret-${wf.id}`, wf.webhook_secret);
      open(wf.id);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy("");
      if (importRef.current) importRef.current.value = "";
    }
  }

  async function blank() {
    setBusy("blank");
    setError("");
    try {
      const wf = await workflowsApi.create({
        name: "New workflow",
        mode: "sequential",
        steps: [
          { name: "Research", role: "", instruction: "Describe what this step should do." },
          { name: "Write up", role: "", instruction: "Turn the previous step's output into the final result." },
        ],
        trigger: { type: "manual" },
      });
      await refresh();
      open(wf.id);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy("");
    }
  }

  const current = workflows?.find((w) => w.id === openId) || null;
  const template = current ? templates.find((t) => t.key === current.template_key) : undefined;

  return (
    <AppShell me={me} current="workflows">
      <div className="page">
        <div className="tasks-page wf-page">
          {openId ? (
            current ? (
              <Editor
                key={current.id}
                workflow={current}
                agents={agents}
                sampleInput={template?.sample_input || ""}
                initialRun={openRun}
                onBack={back}
                onSaved={(wf) => setWorkflows((rows) => (rows || []).map((r) => (r.id === wf.id ? { ...r, ...wf } : r)))}
                onDeleted={() => {
                  setWorkflows((rows) => (rows || []).filter((r) => r.id !== current.id));
                  back();
                }}
                onRunOpened={(runId) => setUrl({ id: current.id, run: runId })}
                others={(workflows || []).filter((w) => w.id !== current.id).map((w) => ({ id: w.id, name: w.name }))}
              />
            ) : workflows === null ? (
              <p className="muted">Loading…</p>
            ) : (
              <div className="task-empty">
                <p className="muted">This workflow doesn't exist any more.</p>
                <button className="btn secondary" onClick={back}>
                  Back to workflows
                </button>
              </div>
            )
          ) : (
            <>
              <div className="page-hero">
                <div>
                  <span className="eyebrow">Profile</span>
                  <h1>Workflows</h1>
                  <p className="muted">
                    Put one agent or a team of agents on repetitive work. Steps run in order or side by side, use each agent's memory, tools and
                    skills, and start by hand, on a schedule or from a webhook.
                  </p>
                </div>
                <div className="routines-hero-actions">
                  <button className="btn secondary" type="button" onClick={() => switchTab("templates")}>
                    Browse templates
                  </button>
                  <input
                    ref={importRef}
                    type="file"
                    accept="application/json,.json"
                    hidden
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      if (f) importFile(f);
                    }}
                  />
                  <button className="btn secondary" type="button" disabled={busy === "import"} onClick={() => importRef.current?.click()}>
                    {busy === "import" ? "Importing…" : "Import"}
                  </button>
                  <button className="btn" type="button" disabled={busy === "blank"} onClick={blank}>
                    {busy === "blank" ? "Creating…" : "New workflow"}
                  </button>
                </div>
              </div>
              {error ? <p className="err">{error}</p> : null}
              <div className="tasks-toolbar">
                <div className="tasks-tabs" role="tablist" aria-label="View">
                  <button role="tab" aria-selected={tab === "mine"} className={`pill${tab === "mine" ? " on" : ""}`} onClick={() => switchTab("mine")}>
                    My workflows <span className="pill-count">{workflows?.length ?? 0}</span>
                  </button>
                  <button role="tab" aria-selected={tab === "templates"} className={`pill${tab === "templates" ? " on" : ""}`} onClick={() => switchTab("templates")}>
                    Templates <span className="pill-count">{templates.length}</span>
                  </button>
                </div>
              </div>
              {tab === "templates" ? (
                <TemplateGallery templates={templates} categories={categories} busy={busy} onUse={useTemplate} />
              ) : workflows === null ? (
                <p className="muted">Loading…</p>
              ) : workflows.length === 0 ? (
                <div className="task-empty">
                  <p className="muted">No workflows yet. Start from a template, such as a daily KPI digest or ticket triage, or build your own.</p>
                  <button className="btn" onClick={() => switchTab("templates")}>
                    Browse templates
                  </button>
                </div>
              ) : (
                <div className="wf-grid">
                  {workflows.map((w) => (
                    <button key={w.id} type="button" className="wf-card" onClick={() => open(w.id)}>
                      <span className="wf-card-head">
                        <strong>{w.name}</strong>
                        <ModeBadge mode={w.mode} />
                      </span>
                      <MiniChain mode={w.mode} names={leadNames(w.mode, w.steps.map((s) => s.name))} />
                      <span className="wf-card-foot">
                        <span className="muted">{w.proposed ? <span className="wf-proposal-badge">Proposal, not saved</span> : w.enabled ? w.trigger_label : "Turned off"}</span>
                        {w.last_run ? <StatusBadge status={w.last_run.status} /> : <span className="faint">Not run yet</span>}
                      </span>
                      {counts[w.id] ? (
                        <span className="faint wf-counts">
                          Last 7 days: {counts[w.id].succeeded || 0} done · {counts[w.id].failed || 0} failed
                          {counts[w.id].needs_approval || counts[w.id].awaiting_approval || counts[w.id].waiting_approval
                            ? ` · ${(counts[w.id].needs_approval || 0) + (counts[w.id].awaiting_approval || 0) + (counts[w.id].waiting_approval || 0)} waiting for you`
                            : ""}
                        </span>
                      ) : null}
                    </button>
                  ))}
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </AppShell>
  );

  function switchTab(next: string) {
    setTab(next);
    setUrl({ tab: next });
  }
}

function sessionStorageSet(key: string, value: string) {
  try {
    sessionStorage.setItem(key, value);
  } catch {
    /* private mode */
  }
}

/** Options as the server takes them: deliver sends slack_url only when typed, so a saved URL is kept. */
function saveOptions(o: Workflow["options"]) {
  const opts: Record<string, any> = { memory: !!o?.memory, approve_before_run: !!o?.approve_before_run, budget: o?.budget || {} };
  if (o && "layout" in o) opts.layout = o.layout || {};
  if (o?.deliver) {
    const d = o.deliver;
    const out: Record<string, any> = { on: d.on || "always", email: !!d.email, channel: !!d.channel, webhook_url: d.webhook_url || "" };
    if (d.slack_url !== undefined && d.slack_url !== "") out.slack_url = d.slack_url;
    if (d.slack_url === "" && !d.slack) out.slack_url = "";
    opts.deliver = out;
  }
  return opts;
}

function sessionStorageTake(key: string) {
  try {
    const v = sessionStorage.getItem(key);
    if (v) sessionStorage.removeItem(key);
    return v || "";
  } catch {
    return "";
  }
}

function TemplateGallery({
  templates,
  categories,
  busy,
  onUse,
}: {
  templates: WorkflowTemplate[];
  categories: string[];
  busy: string;
  onUse: (key: string) => void;
}) {
  const [cat, setCat] = useState("");
  const shown = templates.filter((t) => !cat || t.category === cat);
  return (
    <>
      <div className="tasks-tabs wf-cats" role="tablist" aria-label="Area">
        {["", ...categories].map((c) => (
          <button key={c || "all"} role="tab" aria-selected={cat === c} className={`pill${cat === c ? " on" : ""}`} onClick={() => setCat(c)}>
            {c || "All"}
          </button>
        ))}
      </div>
      <div className="wf-grid">
        {shown.map((t) => (
          <article key={t.key} className="wf-card wf-template">
            <span className="wf-card-head">
              <span>
                <span className="eyebrow">{t.category}</span>
                <strong>{t.name}</strong>
              </span>
              <ModeBadge mode={t.mode} />
            </span>
            <p className="muted">{t.summary}</p>
            <MiniChain mode={t.mode} names={t.steps} />
            <p className="faint wf-needs">
              {TRIGGER_LABEL[t.trigger] || t.trigger} · Uses {t.needs.join(", ")}
            </p>
            <button className="btn small" type="button" disabled={!!busy} onClick={() => onUse(t.key)}>
              {busy === t.key ? "Adding…" : "Use template"}
            </button>
          </article>
        ))}
      </div>
    </>
  );
}

// ---------------------------------------------------------------- editor

function Editor({
  workflow,
  agents,
  sampleInput,
  initialRun,
  onBack,
  onSaved,
  onDeleted,
  onRunOpened,
  others = [],
}: {
  others?: { id: string; name: string }[];
  workflow: Workflow;
  agents: WorkspaceAgent[];
  sampleInput: string;
  initialRun: string;
  onBack: () => void;
  onSaved: (wf: Workflow) => void;
  onDeleted: () => void;
  onRunOpened: (runId: string) => void;
}) {
  const [draft, setDraft] = useState<Workflow>(workflow);
  const [selected, setSelected] = useState<string>("");
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [secret, setSecret] = useState(() => sessionStorageTake(`wf-secret-${workflow.id}`));
  const [runInput, setRunInput] = useState("");
  const [runs, setRuns] = useState<WorkflowRun[] | null>(null);
  const [runOpen, setRunOpen] = useState(initialRun);
  const [starting, setStarting] = useState(false);
  const [notesDirty, setNotesDirty] = useState(false);
  const [tools, setTools] = useState<{ connectors: ConnectorSummary[]; apis: ApiConnection[] }>({ connectors: [], apis: [] });
  const chief = agents.find((a) => a.kind === "default") || agents[0];

  useEffect(() => {
    Promise.all([listConnectorSummaries(), apiConnectionsApi.list().then((d) => d.connections).catch(() => [] as ApiConnection[])]).then(([connectors, apis]) =>
      setTools({ connectors, apis }),
    );
  }, []);

  const loadRuns = useCallback(async () => {
    try {
      const rows = await workflowsApi.runs(workflow.id);
      setRuns(rows);
      if (!rows.length) setRunInput((v) => v || sampleInput);
      return rows;
    } catch (e: any) {
      setError(e.message);
      return [];
    }
  }, [workflow.id, sampleInput]);

  useEffect(() => {
    loadRuns();
  }, [loadRuns]);

  // Poll while a run is going; slower while one is paused for an approval answered elsewhere (its conversation).
  const active = (runs || []).some((r) => r.status === "queued" || r.status === "running");
  const paused = (runs || []).some((r) => r.status === "waiting_approval");
  useEffect(() => {
    if (!active && !paused) return;
    const t = window.setInterval(loadRuns, active ? 2500 : 10000);
    return () => window.clearInterval(t);
  }, [active, paused, loadRuns]);

  function change(patch: Partial<Workflow>) {
    setDraft((d) => ({ ...d, ...patch }));
    setDirty(true);
  }

  function changeStep(index: number, patch: Partial<WorkflowStep>) {
    change({ steps: draft.steps.map((s, i) => (i === index ? { ...s, ...patch } : s)) });
  }

  function moveStep(index: number, by: number) {
    const next = [...draft.steps];
    const [row] = next.splice(index, 1);
    next.splice(index + by, 0, row);
    change({ steps: next });
  }

  function addStep() {
    const n = draft.steps.length + 1;
    const step = { id: `s${Date.now().toString(36)}`, name: draft.mode === "parallel" ? `Branch ${n}` : draft.mode === "supervisor" ? `Worker ${n}` : `Step ${n}`, role: "", instruction: "" };
    change({ steps: [...draft.steps, step], mode: draft.mode === "single" ? "sequential" : draft.mode });
    setSelected(step.id);
  }

  function removeStep(index: number) {
    const next = draft.steps.filter((_, i) => i !== index);
    change({ steps: next });
    setSelected("");
  }

  function setMode(mode: WorkflowMode) {
    let steps = draft.steps;
    if (mode === "single") steps = steps.slice(0, 1);
    if ((mode === "parallel" || mode === "router") && steps.length < 2)
      steps = [...steps, { id: `s${Date.now().toString(36)}`, name: mode === "parallel" ? "Branch 2" : "Step 2", role: "", instruction: "" }];
    const lead = LEAD[mode];
    change({ mode, steps, merge: lead ? (draft.mode === mode && draft.merge ? draft.merge : { ...lead, agent_id: null }) : null });
  }

  async function save() {
    setSaving(true);
    setError("");
    try {
      const body: Partial<Workflow> = {
        name: draft.name,
        description: draft.description,
        mode: draft.mode,
        steps: draft.steps,
        trigger: draft.trigger,
        enabled: draft.enabled,
        options: saveOptions(draft.options),
      };
      if (notesDirty) body.notes = draft.notes || [];
      if (LEAD[draft.mode]) body.merge = draft.merge;
      const saved = await workflowsApi.update(workflow.id, body);
      if (saved.webhook_secret) setSecret(saved.webhook_secret);
      setDraft(saved);
      onSaved(saved);
      setDirty(false);
      setNotesDirty(false);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  }

  async function remove() {
    if (!window.confirm(`Delete “${workflow.name}” and its run history?`)) return;
    try {
      await workflowsApi.remove(workflow.id);
      onDeleted();
    } catch (e: any) {
      setError(e.message);
    }
  }

  async function runNow() {
    if (dirty) await save();
    setStarting(true);
    setError("");
    try {
      const run = await workflowsApi.run(workflow.id, runInput);
      setRuns((rows) => [run, ...(rows || [])]);
      setRunOpen(run.id);
      onRunOpened(run.id);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setStarting(false);
    }
  }

  async function rotate() {
    try {
      const r = await workflowsApi.newSecret(workflow.id);
      setSecret(r.webhook_secret);
    } catch (e: any) {
      setError(e.message);
    }
  }

  const agentById = (id?: string | null) => agents.find((a) => a.id === id) || chief;
  const agentName = useCallback((id?: string | null) => (agents.find((a) => a.id === id) || chief)?.name || "Chief", [agents, chief]);
  const [view, setView] = useState<"canvas" | "list">(() => {
    if (typeof window === "undefined") return "canvas";
    const kept = window.localStorage.getItem("wf-view");
    return kept === "list" || kept === "canvas" ? kept : window.innerWidth < 768 ? "list" : "canvas";
  });
  const sel = draft.steps.findIndex((s) => s.id === selected);
  const mergeSelected = selected === "merge";

  return (
    <div className="wf-editor">
      <button type="button" className="link-btn wf-back" onClick={onBack}>
        ← All workflows
      </button>
      <div className="wf-titlebar">
        <input className="wf-name" aria-label="Workflow name" value={draft.name} onChange={(e) => change({ name: e.target.value })} />
        <label className="wf-toggle">
          <input type="checkbox" checked={draft.enabled} disabled={!!workflow.proposed} onChange={(e) => change({ enabled: e.target.checked })} />
          <span>{workflow.proposed ? "Proposal" : draft.enabled ? "On" : "Off"}</span>
        </label>
        <button className="btn" type="button" disabled={!dirty || saving} onClick={save}>
          {saving ? "Saving…" : dirty ? "Save" : "Saved"}
        </button>
        <WorkflowMenu workflow={workflow} onError={setError} />
        <button className="btn secondary" type="button" onClick={remove}>
          Delete
        </button>
      </div>
      <textarea
        className="wf-desc"
        aria-label="Description"
        rows={2}
        placeholder="What this workflow is for"
        value={draft.description}
        onChange={(e) => change({ description: e.target.value })}
      />
      {workflow.proposed ? (
        <p className="wf-proposal-banner" role="status">
          This workflow was proposed in chat and isn&apos;t saved yet: it is off and can&apos;t run. Use <strong>Save &amp; enable</strong> on its
          card in chat (or ask there to save it). You can still edit it here. Unsaved proposals are deleted after 7 days.
        </p>
      ) : null}
      {error ? <p className="err">{error}</p> : null}

      <ToolsContext.Provider value={tools}>
      <section className="wf-section" aria-label="How the agents work together">
        <h2 className="wf-h">Team</h2>
        <div className="wf-modes" role="radiogroup" aria-label="Mode">
          {MODES.map((m) => (
            <button key={m} type="button" role="radio" aria-checked={draft.mode === m} className={`wf-modebtn${draft.mode === m ? " on" : ""}`} onClick={() => setMode(m)}>
              <strong>{MODE_LABEL[m]}</strong>
              <span>{MODE_HINT[m]}</span>
            </button>
          ))}
        </div>

        <div className="wf-view-toggle" role="radiogroup" aria-label="View">
          {(["canvas", "list"] as const).map((v) => (
            <button
              key={v}
              type="button"
              role="radio"
              aria-checked={view === v}
              className={`wf-view-btn${view === v ? " on" : ""}`}
              onClick={() => {
                setView(v);
                window.localStorage.setItem("wf-view", v);
              }}
            >
              {v === "canvas" ? "Canvas" : "List"}
            </button>
          ))}
          {view === "canvas" && draft.steps.length < 8 ? (
            <button type="button" className="btn small secondary" onClick={addStep}>
              + Add {draft.mode === "parallel" ? "branch" : draft.mode === "supervisor" ? "worker" : "step"}
            </button>
          ) : null}
        </div>
        {view === "canvas" ? (
          <WorkflowCanvas
            draft={draft}
            agentName={agentName}
            run={runs && runs.length ? runs[0] : null}
            selected={selected}
            onSelect={(id) => setSelected((cur) => (cur === id ? "" : id))}
            onLayout={(layout) => {
              change({ options: { ...(draft.options || {}), layout: layout || {} } });
            }}
          />
        ) : (
          <FlowCanvas
            draft={draft}
            agentById={agentById}
            selected={selected}
            onSelect={(id) => setSelected((cur) => (cur === id ? "" : id))}
            onAdd={draft.steps.length < 8 ? addStep : undefined}
          />
        )}

        {sel >= 0 ? (
          <StepForm
            step={draft.steps[sel]}
            index={sel}
            count={draft.steps.length}
            label={draft.mode === "parallel" ? "Branch" : draft.mode === "supervisor" ? "Worker" : "Step"}
            agents={agents}
            chiefId={chief?.id || ""}
            canRemove={draft.steps.length > (draft.mode === "parallel" || draft.mode === "router" ? 2 : 1)}
            mode={draft.mode}
            earlier={draft.mode === "sequential" ? draft.steps.slice(0, sel).map((x, j) => ({ id: x.id || `s${j + 1}`, name: x.name })) : []}
            others={others}
            onChange={(p) => changeStep(sel, p)}
            onMove={(by) => moveStep(sel, by)}
            onRemove={() => removeStep(sel)}
            onClose={() => setSelected("")}
          />
        ) : null}
        {mergeSelected && draft.merge ? (
          <StepForm
            step={draft.merge}
            index={-1}
            count={0}
            label={LEAD[draft.mode]?.name || "Merge"}
            agents={agents}
            chiefId={chief?.id || ""}
            canRemove={false}
            lead={draft.mode}
            onChange={(p) => change({ merge: { ...(draft.merge as WorkflowStep), ...p } })}
            onClose={() => setSelected("")}
          />
        ) : null}
      </section>

      </ToolsContext.Provider>

      <section className="wf-section" aria-label="When it runs">
        <h2 className="wf-h">Trigger</h2>
        <TriggerForm trigger={draft.trigger} onChange={(t) => change({ trigger: t })} />
        {draft.trigger.type === "webhook" ? (
          <div className="wf-hook">
            {workflow.webhook_url && workflow.trigger.type === "webhook" ? (
              <>
                <p className="muted">
                  POST JSON to this address with the header <code>X-Lumio-Secret</code>. Add <code>X-Event-Id</code> so a retried delivery runs once.
                </p>
                <code className="wf-code">{workflow.webhook_url}</code>
                {secret ? (
                  <p className="wf-secret">
                    Secret (shown once, copy it now): <code>{secret}</code>
                  </p>
                ) : (
                  <button className="btn small secondary" type="button" onClick={rotate}>
                    Make a new secret
                  </button>
                )}
              </>
            ) : (
              <p className="muted">Save to get the webhook address and secret.</p>
            )}
          </div>
        ) : null}
        {workflow.next_run_at && draft.enabled ? <p className="faint">Next run: {when(workflow.next_run_at)}</p> : null}
      </section>

      <section className="wf-section" aria-label="Memory between runs">
        <h2 className="wf-h">Memory</h2>
        <label className="wf-toggle">
          <input type="checkbox" checked={!!draft.options?.memory} onChange={(e) => change({ options: { ...(draft.options || {}), memory: e.target.checked } })} />
          Remember between runs: after each successful run, short notes (prices, counts, what was handled) are kept and every step sees them next
          time.
        </label>
        {(draft.notes || []).length ? (
          <>
            <ul className="wf-notes">
              {(draft.notes || []).map((n, i) => (
                <li key={`${i}-${n.text}`}>
                  <span>{n.text}</span>
                  <button
                    type="button"
                    className="link-btn"
                    aria-label={`Forget: ${n.text}`}
                    onClick={() => {
                      change({ notes: (draft.notes || []).filter((_, j) => j !== i) });
                      setNotesDirty(true);
                    }}
                  >
                    Forget
                  </button>
                </li>
              ))}
            </ul>
            <div>
              <button
                type="button"
                className="btn small secondary"
                onClick={() => {
                  change({ notes: [] });
                  setNotesDirty(true);
                }}
              >
                Clear all notes
              </button>
            </div>
          </>
        ) : draft.options?.memory ? (
          <p className="faint">No notes yet. They appear after the next successful run.</p>
        ) : null}
      </section>

      <section className="wf-section" aria-label="Results and approval">
        <h2 className="wf-h">Results</h2>
        <DeliverForm
          deliver={draft.options?.deliver || {}}
          onChange={(d) => change({ options: { ...(draft.options || {}), deliver: d } })}
        />
        <div className="wf-form-grid">
          <label className="wf-field">
            <span>Budget: runs per day (empty for no limit)</span>
            <input
              type="number"
              min={1}
              max={500}
              value={draft.options?.budget?.runs_per_day ?? ""}
              onChange={(e) =>
                change({ options: { ...(draft.options || {}), budget: { ...(draft.options?.budget || {}), runs_per_day: e.target.value ? Number(e.target.value) : undefined } } })
              }
            />
          </label>
          <label className="wf-field">
            <span>Budget: agent turns per run (steps, items, retries)</span>
            <input
              type="number"
              min={1}
              max={200}
              value={draft.options?.budget?.turns_per_run ?? ""}
              onChange={(e) =>
                change({ options: { ...(draft.options || {}), budget: { ...(draft.options?.budget || {}), turns_per_run: e.target.value ? Number(e.target.value) : undefined } } })
              }
            />
          </label>
        </div>
        <p className="faint">Each agent&apos;s own daily and monthly budget (About → Limits) also applies: a step whose agent is over it fails and says so.</p>
        {draft.trigger.type !== "manual" ? (
          <label className="wf-toggle">
            <input
              type="checkbox"
              checked={!!draft.options?.approve_before_run}
              onChange={(e) => change({ options: { ...(draft.options || {}), approve_before_run: e.target.checked } })}
            />
            Ask me before each run that its trigger starts (runs you start yourself don&apos;t ask)
          </label>
        ) : null}
      </section>

      <section className="wf-section" aria-label="Run">
        <h2 className="wf-h">Run</h2>
        <label className="wf-field">
          <span>Input (optional): what this run should work on</span>
          <textarea rows={3} value={runInput} onChange={(e) => setRunInput(e.target.value)} placeholder="e.g. the job description and résumés, a ticket, a list of competitors" />
        </label>
        <div className="wf-run-row">
          <button className="btn" type="button" disabled={starting || active || !!workflow.proposed} onClick={runNow}>
            {starting ? "Starting…" : active ? "Running…" : dirty ? "Save and run now" : "Run now"}
          </button>
          <span className="faint">Agents draft and report; anything they would send or change waits for your approval.</span>
        </div>
      </section>

      <section className="wf-section" aria-label="Run history">
        <h2 className="wf-h">Run history</h2>
        {runs === null ? (
          <p className="muted">Loading…</p>
        ) : runs.length === 0 ? (
          <p className="muted">No runs yet.</p>
        ) : (
          <div className="wf-runs">
            {runs.map((r) => (
              <RunItem
                key={r.id}
                run={r}
                open={runOpen === r.id}
                agentById={agentById}
                onToggle={() => {
                  const next = runOpen === r.id ? "" : r.id;
                  setRunOpen(next);
                  onRunOpened(next);
                }}
                onDecide={async (approve) => {
                  try {
                    await workflowsApi.decide(r.id, approve);
                    await loadRuns();
                  } catch (e: any) {
                    setError(e.message);
                  }
                }}
              />
            ))}
          </div>
        )}
      </section>
    </div>
  );
}

function FlowCanvas({
  draft,
  agentById,
  selected,
  onSelect,
  onAdd,
}: {
  draft: Workflow;
  agentById: (id?: string | null) => WorkspaceAgent | undefined;
  selected: string;
  onSelect: (id: string) => void;
  onAdd?: () => void;
}) {
  const node = (s: WorkflowStep, i: number, key: string, kind = "step") => {
    const a = agentById(s.agent_id);
    const block = kind === "step" && s.type && s.type !== "agent" ? STEP_TYPES.find((t) => t.value === s.type) : undefined;
    if (block) {
      return (
        <button key={key} type="button" className={`wf-node wf-node-block${selected === key ? " on" : ""}`} onClick={() => onSelect(key)} aria-pressed={selected === key}>
          <span className="wf-node-top">
            <span className="wf-node-num">{i + 1}</span>
            <strong>{s.name || `Step ${i + 1}`}</strong>
          </span>
          <span className="wf-node-agent">
            <span className="wf-block-icon" aria-hidden>
              {block.icon}
            </span>
            <span>{block.label}</span>
          </span>
          <span className="wf-node-text">{blockSummary(s)}</span>
        </button>
      );
    }
    return (
      <button key={key} type="button" className={`wf-node wf-node-${kind}${selected === key ? " on" : ""}`} onClick={() => onSelect(key)} aria-pressed={selected === key}>
        <span className="wf-node-top">
          {kind === "merge" ? <span className="wf-node-num">⇢</span> : kind === "router" ? <span className="wf-node-num">⑂</span> : kind === "supervisor" ? <span className="wf-node-num">★</span> : <span className="wf-node-num">{i + 1}</span>}
          <strong>{s.name || (kind === "merge" ? "Merge" : `Step ${i + 1}`)}</strong>
        </span>
        <span className="wf-node-agent">
          {kind === "router" ? (
            <span>Quick decision</span>
          ) : (
            <>
              {a ? <AgentAvatar name={a.name} color={a.color} avatar={a.avatar} className="agent-avatar tiny" /> : null}
              <span>{a?.name || "Chief"}</span>
            </>
          )}
        </span>
        <span className="wf-node-text">{s.instruction ? s.instruction.slice(0, 110) + (s.instruction.length > 110 ? "…" : "") : <em>Add an instruction</em>}</span>
        {s.condition || s.for_each || s.output_schema || s.retry ? (
          <span className="wf-node-tags">
            {s.condition ? <span className="wf-tag">if</span> : null}
            {s.for_each ? <span className="wf-tag">for each</span> : null}
            {s.output_schema ? <span className="wf-tag">JSON</span> : null}
            {s.retry ? <span className="wf-tag">retry ×{s.retry.attempts}</span> : null}
          </span>
        ) : null}
      </button>
    );
  };
  const input = (
    <div className="wf-node wf-node-io" aria-hidden>
      <strong>Input</strong>
      <span className="faint">{draft.trigger.type === "webhook" ? "Webhook payload" : draft.trigger.type === "schedule" ? "Scheduled run" : "What you type"}</span>
    </div>
  );
  const add = onAdd ? (
    <button type="button" className="wf-add" onClick={onAdd}>
      + Add {draft.mode === "parallel" ? "branch" : draft.mode === "supervisor" ? "worker" : "step"}
    </button>
  ) : null;
  if ((draft.mode === "router" || draft.mode === "supervisor") && draft.merge) {
    const router = draft.mode === "router";
    return (
      <div className="wf-flow wf-flow-parallel" aria-label="Flow">
        {input}
        <div className="wf-arrow" aria-hidden />
        {node(draft.merge, 0, "merge", draft.mode)}
        <div className="wf-arrow" aria-hidden />
        <p className="faint wf-flow-note">{router ? "Runs exactly one of:" : "Hands tasks to any of these workers, in rounds:"}</p>
        <div className="wf-branches">
          {draft.steps.map((s, i) => node(s, i, s.id || `s${i}`))}
          {add}
        </div>
      </div>
    );
  }
  if (draft.mode === "parallel") {
    return (
      <div className="wf-flow wf-flow-parallel" aria-label="Flow">
        {input}
        <div className="wf-arrow" aria-hidden />
        <div className="wf-branches">
          {draft.steps.map((s, i) => node(s, i, s.id || `s${i}`))}
          {add}
        </div>
        <div className="wf-arrow" aria-hidden />
        {draft.merge ? node(draft.merge, 0, "merge", "merge") : null}
      </div>
    );
  }
  return (
    <div className="wf-flow" aria-label="Flow">
      {input}
      {draft.steps.map((s, i) => (
        <div key={s.id || i} className="wf-seq-item">
          <div className="wf-arrow" aria-hidden />
          {node(s, i, s.id || `s${i}`)}
        </div>
      ))}
      {add ? (
        <div className="wf-seq-item">
          <div className="wf-arrow wf-arrow-faint" aria-hidden />
          {add}
        </div>
      ) : null}
    </div>
  );
}

function blockSummary(s: WorkflowStep): string {
  const c = s.config || {};
  if (s.type === "code") return (c.code || "").split("\n").filter((l) => l.trim() && !l.trim().startsWith("#")).slice(-1)[0]?.slice(0, 110) || "Add code";
  if (s.type === "transform") return [c.pick ? `take ${c.pick}` : "", c.rename ? `keep ${Object.keys(c.rename).join(", ")}` : "", c.template ? `"${c.template}"` : ""].filter(Boolean).join(" · ") || "Set what to pick";
  if (s.type === "dedup") return `New items only${c.key ? ` (by ${c.key})` : ""}`;
  if (s.type === "merge") return `${c.how || "concat"} of ${(Array.isArray(c.from) && c.from.length) || "all"} step(s)`;
  if (s.type === "sub_workflow") return c.workflow_id ? "Runs another workflow" : "Choose a workflow";
  return "";
}

function StepForm({
  step,
  index,
  count,
  label,
  agents,
  chiefId,
  canRemove,
  onChange,
  onMove,
  onRemove,
  onClose,
  lead,
  mode,
  earlier = [],
  others = [],
}: {
  lead?: WorkflowMode;
  mode?: WorkflowMode;
  earlier?: { id: string; name: string }[];
  others?: { id: string; name: string }[];
  step: WorkflowStep;
  index: number;
  count: number;
  label: string;
  agents: WorkspaceAgent[];
  chiefId: string;
  canRemove: boolean;
  onChange: (p: Partial<WorkflowStep>) => void;
  onMove?: (by: number) => void;
  onRemove?: () => void;
  onClose: () => void;
}) {
  return (
    <div className="wf-stepform" role="group" aria-label={`${label} settings`}>
      <div className="wf-stepform-head">
        <strong>{index >= 0 ? `${label} ${index + 1}` : label}</strong>
        <span className="wf-stepform-actions">
          {onMove && index > 0 ? (
            <button type="button" className="btn small secondary" onClick={() => onMove(-1)}>
              Move up
            </button>
          ) : null}
          {onMove && index >= 0 && index < count - 1 ? (
            <button type="button" className="btn small secondary" onClick={() => onMove(1)}>
              Move down
            </button>
          ) : null}
          {canRemove && onRemove ? (
            <button type="button" className="btn small secondary" onClick={onRemove}>
              Remove
            </button>
          ) : null}
          <button type="button" className="btn small secondary" onClick={onClose}>
            Done
          </button>
        </span>
      </div>
      {!lead && mode && BLOCK_MODES.includes(mode) ? (
        <div className="wf-field">
          <span>Step type</span>
          <Select
            label="Step type"
            value={step.type || "agent"}
            onChange={(v) => onChange(v === "agent" ? { type: "agent", config: undefined } : { type: v as WorkflowStepType, config: defaultConfig(v as WorkflowStepType, earlier), agent_id: null })}
            options={STEP_TYPES.filter((t) => t.value !== "merge" || (mode === "sequential" && index > 0)).map((t) => ({ value: t.value, label: t.label }))}
          />
          <span className="faint">{STEP_TYPES.find((t) => t.value === (step.type || "agent"))?.hint}</span>
        </div>
      ) : null}
      {!lead && step.type && step.type !== "agent" ? (
        <>
          <label className="wf-field">
            <span>Name</span>
            <input value={step.name} onChange={(e) => onChange({ name: e.target.value })} />
          </label>
          <BlockEditor step={step} earlier={earlier} others={others} onChange={onChange} />
        </>
      ) : (
      <>
      <div className="wf-form-grid">
        <label className="wf-field">
          <span>Name</span>
          <input value={step.name} onChange={(e) => onChange({ name: e.target.value })} />
        </label>
        {lead === "router" ? (
          <p className="faint wf-field">The router is a quick model decision, not an agent turn, so it has no agent.</p>
        ) : (
          <div className="wf-field">
            <span>{lead === "supervisor" ? "Agent that writes the final answer" : "Agent (its memory, tools and skills are used)"}</span>
            <AgentSelect value={step.agent_id || chiefId} onChange={(id) => onChange({ agent_id: id === chiefId ? null : id })} label="Agent" agents={agents} />
          </div>
        )}
      </div>
      {lead === "router" ? null : (
        <label className="wf-field">
          <span>{lead === "supervisor" ? "Supervisor's role" : "Role for this step"}</span>
          <input value={step.role || ""} placeholder="e.g. Fair, structured résumé screener." onChange={(e) => onChange({ role: e.target.value })} />
        </label>
      )}
      <label className="wf-field">
        <span>{lead === "router" ? "How to choose" : lead === "supervisor" ? "Goal" : "Instruction"}</span>
        <textarea
          rows={4}
          value={step.instruction}
          onChange={(e) => onChange({ instruction: e.target.value })}
          placeholder={
            lead === "router"
              ? "e.g. Billing: charges and refunds. Technical: errors and bugs. Sales: pricing and demos."
              : lead === "supervisor"
                ? "What the team should deliver, and which workers to use first"
                : "What should this step do with the input?"
          }
        />
      </label>
      {lead === "router" ? null : <ScopeEditor scope={step.scope} agentId={step.agent_id || chiefId} onChange={(scope) => onChange({ scope })} />}
      {lead ? null : <AdvancedEditor step={step} first={index === 0} onChange={onChange} />}
      </>
      )}
    </div>
  );
}

const BLOCK_MODES: WorkflowMode[] = ["single", "sequential", "parallel"];
const STEP_TYPES: { value: WorkflowStepType; label: string; hint: string; icon: string }[] = [
  { value: "agent", label: "Agent", hint: "An agent does the work with its memory, tools and skills.", icon: "" },
  { value: "code", label: "Code", hint: "A few lines of Python over the data. No imports, files or network; 3 seconds at most.", icon: "{ }" },
  { value: "transform", label: "Transform", hint: "Pick a field, rename fields, or write a line per item. No agent.", icon: "⇄" },
  { value: "dedup", label: "Skip seen items", hint: "Lets through only items this workflow hasn't handled in an earlier successful run.", icon: "≠" },
  { value: "sub_workflow", label: "Run a workflow", hint: "Runs another of your workflows with this data and waits for its result.", icon: "↳" },
  { value: "merge", label: "Merge", hint: "Joins the outputs of earlier steps into one.", icon: "⋈" },
];

function defaultConfig(type: WorkflowStepType, earlier: { id: string }[]): WorkflowBlockConfig {
  if (type === "code") return { code: "# input, prev and steps hold the data. The last line is the result.\nprev" };
  if (type === "transform") return { from: "previous", pick: "" };
  if (type === "dedup") return { from: "previous", path: "", key: "" };
  if (type === "merge") return { how: "concat", from: earlier.map((e) => e.id) };
  if (type === "sub_workflow") return { from: "previous", workflow_id: "" };
  return {};
}

function BlockEditor({
  step,
  earlier,
  others,
  onChange,
}: {
  step: WorkflowStep;
  earlier: { id: string; name: string }[];
  others: { id: string; name: string }[];
  onChange: (p: Partial<WorkflowStep>) => void;
}) {
  const cfg = step.config || {};
  const set = (patch: Partial<WorkflowBlockConfig>) => onChange({ config: { ...cfg, ...patch } });
  const [renameText, setRenameText] = useState(() =>
    Object.entries(cfg.rename || {})
      .map(([k, v]) => `${k} = ${v}`)
      .join("\n"),
  );
  const sources = [
    { value: "previous", label: "The previous step's output" },
    { value: "input", label: "The run's input" },
    ...earlier.map((e) => ({ value: e.id, label: `Step: ${e.name}` })),
  ];
  const from =
    step.type === "merge" ? null : (
      <div className="wf-field">
        <span>Read from</span>
        <Select label="Read from" value={typeof cfg.from === "string" ? cfg.from : "previous"} onChange={(v) => set({ from: v })} options={sources} />
      </div>
    );
  if (step.type === "code") {
    return (
      <label className="wf-field">
        <span>
          Python. <code>input</code> is the run&apos;s input, <code>prev</code> the previous step&apos;s output and <code>steps</code> earlier steps by
          id or name. Set <code>result</code> or end with an expression.
        </span>
        <textarea className="wf-codebox" rows={8} spellCheck={false} value={cfg.code || ""} onChange={(e) => set({ code: e.target.value })} />
      </label>
    );
  }
  if (step.type === "transform") {
    return (
      <>
        {from}
        <label className="wf-field">
          <span>Pick (optional): a path such as rows or data.items.0</span>
          <input value={cfg.pick || ""} onChange={(e) => set({ pick: e.target.value })} placeholder="rows" />
        </label>
        <label className="wf-field">
          <span>Rename (optional): one per line, new = path</span>
          <textarea
            rows={3}
            spellCheck={false}
            value={renameText}
            placeholder={"vendor = name\ntotal = amount.value"}
            onChange={(e) => {
              setRenameText(e.target.value);
              const rename: Record<string, string> = {};
              for (const line of e.target.value.split("\n")) {
                const [k, ...rest] = line.split("=");
                if (k && k.trim()) rename[k.trim()] = rest.join("=").trim() || ".";
              }
              set({ rename: Object.keys(rename).length ? rename : undefined });
            }}
          />
        </label>
        <label className="wf-field">
          <span>Template (optional): a line per item, with {"{{field}}"}</span>
          <input value={cfg.template || ""} onChange={(e) => set({ template: e.target.value })} placeholder="{{vendor}} owes {{total}}" />
        </label>
      </>
    );
  }
  if (step.type === "dedup") {
    return (
      <>
        {from}
        <div className="wf-form-grid">
          <label className="wf-field">
            <span>List path (empty: the whole output, or one item per line)</span>
            <input value={cfg.path || ""} onChange={(e) => set({ path: e.target.value })} placeholder="items" />
          </label>
          <label className="wf-field">
            <span>Key field (empty: the whole item)</span>
            <input value={cfg.key || ""} onChange={(e) => set({ key: e.target.value })} placeholder="id" />
          </label>
        </div>
      </>
    );
  }
  if (step.type === "sub_workflow") {
    return (
      <>
        <div className="wf-field">
          <span>Workflow to run</span>
          <Select
            label="Workflow to run"
            value={cfg.workflow_id || ""}
            onChange={(v) => set({ workflow_id: v })}
            options={others.map((o) => ({ value: o.id, label: o.name }))}
            placeholder={others.length ? "Choose a workflow" : "Make another workflow first"}
          />
        </div>
        {from}
      </>
    );
  }
  if (step.type === "merge") {
    const picked = Array.isArray(cfg.from) ? cfg.from : [];
    return (
      <>
        <div className="wf-field">
          <span>How</span>
          <Select
            label="How"
            value={cfg.how || "concat"}
            onChange={(v) => set({ how: v as WorkflowBlockConfig["how"] })}
            options={[
              { value: "concat", label: "One after another (lists joined, texts stacked)" },
              { value: "object", label: "One object, by step name" },
              { value: "zip", label: "Item by item (first with first, …)" },
            ]}
          />
        </div>
        <fieldset className="wf-field wf-checks">
          <legend>Steps to join</legend>
          {earlier.map((e) => (
            <label key={e.id} className="wf-toggle">
              <input
                type="checkbox"
                checked={picked.includes(e.id)}
                onChange={(ev) => set({ from: ev.target.checked ? [...picked, e.id] : picked.filter((x) => x !== e.id) })}
              />
              {e.name}
            </label>
          ))}
        </fieldset>
      </>
    );
  }
  return null;
}

function TriggerForm({ trigger, onChange }: { trigger: WorkflowTrigger; onChange: (t: WorkflowTrigger) => void }) {
  const s = trigger.schedule || { kind: "daily", at: "09:00" };
  const setSchedule = (patch: Partial<typeof s>) => onChange({ type: "schedule", schedule: { ...s, ...patch } as WorkflowTrigger["schedule"] });
  return (
    <div className="wf-trigger">
      <div className="tasks-tabs" role="radiogroup" aria-label="Trigger">
        {(["manual", "schedule", "webhook", "mail", "meeting", "page"] as const).map((t) => (
          <button
            key={t}
            type="button"
            role="radio"
            aria-checked={trigger.type === t}
            className={`pill${trigger.type === t ? " on" : ""}`}
            onClick={() =>
              onChange(
                t === "schedule"
                  ? { type: "schedule", schedule: s }
                  : t === "mail"
                    ? { type: "mail", sender: trigger.sender || "" }
                    : t === "meeting"
                      ? { type: "meeting", minutes: trigger.minutes || 15 }
                      : t === "page"
                        ? { type: "page", url: trigger.url || "https://", every_minutes: trigger.every_minutes || 60, phrase: trigger.phrase || "" }
                        : { type: t },
              )
            }
          >
            {TRIGGER_LABEL[t]}
          </button>
        ))}
      </div>
      {trigger.type === "schedule" ? (
        <div className="wf-form-grid wf-sched">
          <div className="wf-field">
            <span>Repeat</span>
            <Select
              value={s.kind}
              label="Repeat"
              onChange={(v) => setSchedule({ kind: v as any, every_minutes: v === "interval" ? s.every_minutes || 60 : undefined })}
              options={[
                { value: "daily", label: "Every day" },
                { value: "weekdays", label: "Weekdays" },
                { value: "weekly", label: "Every week" },
                { value: "interval", label: "Every few minutes or hours" },
              ]}
            />
          </div>
          {s.kind === "interval" ? (
            <label className="wf-field">
              <span>Every (minutes, at least 15)</span>
              <input type="number" min={15} step={15} value={s.every_minutes || 60} onChange={(e) => setSchedule({ every_minutes: Number(e.target.value) })} />
            </label>
          ) : (
            <label className="wf-field">
              <span>At (your time)</span>
              <input type="time" value={s.at || "09:00"} onChange={(e) => setSchedule({ at: e.target.value })} />
            </label>
          )}
          {s.kind === "weekly" ? (
            <div className="wf-field">
              <span>On</span>
              <Select value={String(s.weekday ?? 0)} label="Day" onChange={(v) => setSchedule({ weekday: Number(v) })} options={WEEKDAYS.map((d, i) => ({ value: String(i), label: d }))} />
            </div>
          ) : null}
        </div>
      ) : null}
      {trigger.type === "mail" ? (
        <label className="wf-field">
          <span>From (an address, @domain or name) — checked after each inbox sync</span>
          <input value={trigger.sender || ""} placeholder="e.g. @supplier.com or billing@acme.com" onChange={(e) => onChange({ ...trigger, sender: e.target.value })} />
        </label>
      ) : null}
      {trigger.type === "meeting" ? (
        <label className="wf-field">
          <span>Minutes before each meeting on your calendar</span>
          <input type="number" min={1} max={240} value={trigger.minutes || 15} onChange={(e) => onChange({ ...trigger, minutes: Number(e.target.value) })} />
        </label>
      ) : null}
      {trigger.type === "page" ? (
        <div className="wf-form-grid">
          <label className="wf-field">
            <span>Page address</span>
            <input value={trigger.url || ""} placeholder="https://example.com/pricing" onChange={(e) => onChange({ ...trigger, url: e.target.value })} />
          </label>
          <label className="wf-field">
            <span>Check every (minutes, at least 15)</span>
            <input type="number" min={15} step={15} value={trigger.every_minutes || 60} onChange={(e) => onChange({ ...trigger, every_minutes: Number(e.target.value) })} />
          </label>
          <label className="wf-field">
            <span>Only when it shows (optional)</span>
            <input value={trigger.phrase || ""} placeholder="e.g. In stock" onChange={(e) => onChange({ ...trigger, phrase: e.target.value })} />
          </label>
        </div>
      ) : null}
      {trigger.type === "mail" || trigger.type === "meeting" || trigger.type === "page" ? (
        <p className="faint">What arrives (the mail, the meeting or the page change) becomes the run&apos;s input, treated as data from outside.</p>
      ) : null}
    </div>
  );
}

/** Where a finished run's result goes (phase 5). URLs are stored encrypted; only a hint comes back. */
function DeliverForm({ deliver, onChange }: { deliver: WorkflowDeliver; onChange: (d: WorkflowDeliver) => void }) {
  return (
    <div className="wf-scope">
      <div className="wf-form-grid">
        <div className="wf-field">
          <span>Send results</span>
          <Select
            label="When"
            value={deliver.on || "always"}
            onChange={(v) => onChange({ ...deliver, on: v as any })}
            options={[
              { value: "always", label: "After every run" },
              { value: "success", label: "Only when it succeeds" },
              { value: "failure", label: "Only when it fails" },
            ]}
          />
        </div>
        <label className="wf-check">
          <input type="checkbox" checked={!!deliver.email} onChange={(e) => onChange({ ...deliver, email: e.target.checked })} />
          Email me the result
        </label>
        <label className="wf-check">
          <input type="checkbox" checked={!!deliver.channel} onChange={(e) => onChange({ ...deliver, channel: e.target.checked })} />
          Message me on my default channel
        </label>
      </div>
      <label className="wf-field">
        <span>Slack incoming-webhook URL{deliver.slack ? ` (saved: ${deliver.slack}; type a new one to replace it)` : ""}</span>
        <input
          value={deliver.slack_url ?? ""}
          placeholder={deliver.slack ? "Leave empty to keep the saved one" : "https://hooks.slack.com/services/…"}
          onChange={(e) => onChange({ ...deliver, slack_url: e.target.value })}
        />
      </label>
      {deliver.slack ? (
        <div>
          <button type="button" className="link-btn" onClick={() => onChange({ ...deliver, slack: "", slack_url: "" })}>
            Stop sending to Slack
          </button>
        </div>
      ) : null}
      <label className="wf-field">
        <span>Webhook URL (a signed JSON POST: header X-Lumio-Signature)</span>
        <input value={deliver.webhook_url || ""} placeholder="https://example.com/hooks/lumio" onChange={(e) => onChange({ ...deliver, webhook_url: e.target.value })} />
      </label>
    </div>
  );
}

function RunItem({
  run: initial,
  open,
  agentById,
  onToggle,
  onDecide,
}: {
  onDecide?: (approve: boolean) => void;
  run: WorkflowRun;
  open: boolean;
  agentById: (id?: string | null) => WorkspaceAgent | undefined;
  onToggle: () => void;
}) {
  const [full, setFull] = useState<WorkflowRun | null>(null);
  const live =
    initial.status === "queued" || initial.status === "running" || initial.status === "awaiting_approval" || initial.status === "waiting_approval";
  const sig = `${initial.status}:${initial.steps.map((s) => s.status).join(",")}`;
  const last = useRef("");
  useEffect(() => {
    if (!open) return;
    if (last.current === sig && full) return;
    last.current = sig;
    workflowsApi.getRun(initial.id).then(setFull).catch(() => undefined);
  }, [open, sig, initial.id, full]);
  const run = full && open ? { ...full, status: initial.status } : initial;
  const steps = (open && full ? full.steps : initial.steps) as StepRecord[];
  return (
    <article className={`wf-run${open ? " open" : ""}`}>
      <button type="button" className="wf-run-head" onClick={onToggle} aria-expanded={open}>
        <StatusBadge status={run.status} />
        <span className="wf-run-when">{when(run.created_at)}</span>
        <span className="faint">{RUN_TRIGGER[run.trigger] || "By you"}</span>
        <span className="wf-run-dots" aria-label="Steps">
          {initial.steps.map((s) => (
            <span key={s.id} className={`wf-dot wf-dot-${s.status}`} title={`${s.name}: ${STATUS_LABEL[s.status] || s.status}`} />
          ))}
        </span>
        <span className="faint">{secs(run.duration_ms)}</span>
      </button>
      {open ? (
        <div className="wf-run-body">
          {run.input ? (
            <details className="wf-run-input">
              <summary>Input</summary>
              <pre>{run.input}</pre>
            </details>
          ) : null}
          {run.status === "awaiting_approval" ? (
            <div className="wf-run-row">
              <span>This run was started by its trigger and waits for your OK.</span>
              <button className="btn small" type="button" onClick={() => onDecide?.(true)}>
                Approve and run
              </button>
              <button className="btn small secondary" type="button" onClick={() => onDecide?.(false)}>
                Decline
              </button>
            </div>
          ) : null}
          {run.status === "waiting_approval" ? (
            <p className="wf-run-row">
              A step is waiting for your approval in its conversation (open it below). When you answer, the run carries on from
              the next step.
            </p>
          ) : null}
          {run.error ? <p className="err">{run.error}</p> : null}
          {run.deliveries && run.deliveries.length ? (
            <p className="faint">
              Delivered:{" "}
              {run.deliveries.map((d, i) => (
                <span key={`${d.to}-${i}`} className={d.ok ? "" : "err"}>
                  {i ? " · " : ""}
                  {d.to} {d.ok ? "✓" : `✗ (${d.detail})`}
                </span>
              ))}
            </p>
          ) : null}
          <ol className="wf-timeline">
            {steps.map((s) => {
              const a = agentById(s.agent_id);
              return (
                <li key={s.id} className={`wf-tl wf-tl-${s.status}`}>
                  <div className="wf-tl-head">
                    <strong>
                      {s.kind === "merge" ? `Merge · ${s.name}` : s.kind === "router" ? `Router` : s.kind === "supervisor" ? `Supervisor · ${s.name}` : s.kind === "delegation" ? `Task for ${s.name}` : s.name}
                    </strong>
                    <StatusBadge status={s.status} />
                    {s.type && s.type !== "agent" ? (
                      <span className="faint">{STEP_TYPES.find((t) => t.value === s.type)?.label || s.type}</span>
                    ) : a ? (
                      <span className="faint">{a.name}</span>
                    ) : null}
                    {s.note ? <span className="faint">{s.note}</span> : null}
                    {s.duration_ms != null ? <span className="faint">{secs(s.duration_ms)}</span> : null}
                    {s.session_id ? (
                      <a className="link-btn" href={chatHref({ agent: s.agent_id || a?.id, conversation: s.session_id })}>
                        Open conversation
                      </a>
                    ) : null}
                  </div>
                  {s.used_tools && s.used_tools.length ? (
                    <div className="wf-tools">
                      {s.used_tools.slice(0, 8).map((t, i) => (
                        <span key={`${t}-${i}`} className="wf-tool">
                          {t}
                        </span>
                      ))}
                    </div>
                  ) : null}
                  {s.task ? <p className="wf-task">“{s.task}”</p> : null}
                  {s.skip_reason ? <p className="faint">{s.skip_reason}</p> : null}
                  {s.condition_result && s.condition_result.ran ? <p className="faint">Condition met: {s.condition_result.reason}</p> : null}
                  {s.attempts && s.attempts > 1 ? <p className="faint">Took {s.attempts} attempts.</p> : null}
                  {s.items && s.items.length ? (
                    <ul className="wf-items">
                      {s.items.map((it) => (
                        <li key={it.id}>
                          <details>
                            <summary>
                              <StatusBadge status={it.status} />
                              <span className="wf-item-name">{it.name}</span>
                              {it.duration_ms != null ? <span className="faint">{secs(it.duration_ms)}</span> : null}
                              {it.session_id ? (
                                <a className="link-btn wf-item-link" href={chatHref({ agent: it.agent_id || a?.id, conversation: it.session_id })}>
                                  Open conversation
                                </a>
                              ) : null}
                            </summary>
                            {it.error ? <p className="err">{it.error}</p> : null}
                            {open && full && it.output ? (
                              <div className="wf-output">
                                <Markdown text={it.output} />
                              </div>
                            ) : null}
                          </details>
                        </li>
                      ))}
                    </ul>
                  ) : null}
                  {open && full && s.data !== undefined && s.data !== null && !(s.items && s.items.length) ? (
                    <details className="wf-run-input" open>
                      <summary>Structured output (JSON)</summary>
                      <pre className="wf-json">{JSON.stringify(s.data, null, 2)}</pre>
                    </details>
                  ) : null}
                  {s.decisions && s.decisions.length ? (
                    <ol className="wf-decisions">
                      {s.decisions.map((d) => (
                        <li key={d.round}>
                          <strong>Round {d.round}:</strong>{" "}
                          {d.action === "finish" ? "finished" : `handed out ${d.tasks?.length || 0} task${(d.tasks?.length || 0) === 1 ? "" : "s"} (${(d.tasks || []).map((t) => t.worker).join(", ")})`}
                          {d.reason ? <span className="faint"> — {d.reason}</span> : null}
                        </li>
                      ))}
                    </ol>
                  ) : null}
                  {s.error ? <p className="err">{s.error}</p> : null}
                  {s.status === "needs_approval" ? <p className="muted">An action is waiting for your approval in this step's conversation.</p> : null}
                  {open && full && s.output && !(s.items && s.items.length) && (s.data === undefined || s.data === null) ? (
                    <div className="wf-output">
                      <Markdown text={s.output} />
                    </div>
                  ) : s.status === "running" || s.status === "retrying" ? (
                    <p className="faint">Working…</p>
                  ) : null}
                </li>
              );
            })}
          </ol>
          {live ? <p className="faint">This run is still going; it updates by itself.</p> : null}
        </div>
      ) : null}
    </article>
  );
}


/** Narrow a step's tools below its agent's (phase 3). A group left on "all" passes no list, so the agent keeps everything. */
function ScopeEditor({ scope, agentId, onChange }: { scope?: StepScope; agentId: string; onChange: (s: StepScope | undefined) => void }) {
  const { connectors, apis } = useContext(ToolsContext);
  const [skills, setSkills] = useState<AgentSkill[]>([]);
  const [open, setOpen] = useState(!!scope && Object.keys(scope).length > 0);
  useEffect(() => {
    if (!open || !agentId) return;
    listSkills(agentId)
      .then((d) => setSkills(d.skills || []))
      .catch(() => setSkills([]));
  }, [open, agentId]);
  const groups: { key: keyof StepScope; label: string; items: { id: string; name: string }[] }[] = [
    { key: "connectors", label: "Connectors", items: connectors.map((c) => ({ id: c.id, name: c.name })) },
    { key: "apis", label: "API connections", items: apis.map((a) => ({ id: a.slug, name: a.name })) },
    { key: "skills", label: "Skills", items: skills.map((k) => ({ id: k.id, name: k.name })) },
  ];
  function set(key: keyof StepScope, value: string[] | undefined) {
    const next: StepScope = { ...(scope || {}) };
    if (value === undefined) delete next[key];
    else next[key] = value;
    onChange(Object.keys(next).length ? next : undefined);
  }
  const narrowed = groups.filter((g) => scope?.[g.key] !== undefined).length;
  return (
    <div className="wf-field">
      <span>Tools for this step</span>
      {!open ? (
        <div>
          <button type="button" className="link-btn" onClick={() => setOpen(true)}>
            {narrowed ? `Narrowed (${narrowed} group${narrowed === 1 ? "" : "s"}) · change` : "Uses all of the agent's tools · narrow it"}
          </button>
        </div>
      ) : (
        <div className="wf-scope">
          {groups.map((g) => {
            const chosen = scope?.[g.key];
            return (
              <div key={g.key} className="wf-scope-group" role="group" aria-label={g.label}>
                <label className="wf-check">
                  <input type="checkbox" checked={chosen === undefined} onChange={(e) => set(g.key, e.target.checked ? undefined : [])} />
                  <strong>{g.label}:</strong> all of the agent&apos;s
                </label>
                {chosen !== undefined ? (
                  g.items.length ? (
                    <div className="wf-checks">
                      {g.items.map((it) => (
                        <label key={it.id} className="wf-check">
                          <input
                            type="checkbox"
                            checked={chosen.includes(it.id)}
                            onChange={() => set(g.key, chosen.includes(it.id) ? chosen.filter((x) => x !== it.id) : [...chosen, it.id])}
                          />
                          {it.name}
                        </label>
                      ))}
                    </div>
                  ) : (
                    <span className="faint">None to choose from: this step gets no {g.label.toLowerCase()}.</span>
                  )
                ) : null}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}


/** Conditions, structured output, loops and retries for one step (phase 4). */
function AdvancedEditor({ step, first, onChange }: { step: WorkflowStep; first: boolean; onChange: (p: Partial<WorkflowStep>) => void }) {
  const [open, setOpen] = useState(!!(step.condition || step.for_each || step.output_schema || step.retry));
  const [schemaText, setSchemaText] = useState(step.output_schema ? JSON.stringify(step.output_schema, null, 2) : "");
  const [schemaError, setSchemaError] = useState("");
  const cond = step.condition || null;
  const fe = step.for_each || null;
  const against = first ? "the run's input" : "the previous step's output";
  if (!open) {
    return (
      <div className="wf-field">
        <span>Advanced</span>
        <div>
          <button type="button" className="link-btn" onClick={() => setOpen(true)}>
            Condition, JSON output, loop or retry
          </button>
        </div>
      </div>
    );
  }
  return (
    <div className="wf-field">
      <span>Advanced</span>
      <div className="wf-scope">
        <div className="wf-scope-group">
          <strong>Run this step only if</strong>
          <span className="faint wf-hint">Checked against {against}.</span>
          <div className="wf-adv-grid">
            <div className="wf-field">
              <span>Check</span>
              <Select
                label="Condition"
                value={cond?.type || "always"}
                onChange={(v) => onChange({ condition: v === "always" ? null : { type: v as any, value: cond?.value || "", path: cond?.path, op: cond?.op || "not_empty" } })}
                options={[
                  { value: "always", label: "Always run" },
                  { value: "contains", label: "Text contains…" },
                  { value: "not_contains", label: "Text doesn't contain…" },
                  { value: "field", label: "A JSON field…" },
                  { value: "judge", label: "A quick model check" },
                ]}
              />
            </div>
            {cond && cond.type === "field" ? (
              <>
                <label className="wf-field">
                  <span>Field</span>
                  <input placeholder="e.g. overdue or totals.count" value={cond.path || ""} onChange={(e) => onChange({ condition: { ...cond, path: e.target.value } })} />
                </label>
                <div className="wf-field">
                  <span>Is</span>
                  <Select
                    label="Operator"
                    value={cond.op || "not_empty"}
                    onChange={(v) => onChange({ condition: { ...cond, op: v } })}
                    options={[
                      { value: "not_empty", label: "not empty" },
                      { value: "empty", label: "empty" },
                      { value: "exists", label: "present" },
                      { value: "==", label: "equal to" },
                      { value: "!=", label: "not equal to" },
                      { value: ">", label: "more than" },
                      { value: ">=", label: "at least" },
                      { value: "<", label: "less than" },
                      { value: "<=", label: "at most" },
                    ]}
                  />
                </div>
                {["exists", "empty", "not_empty"].includes(cond.op || "") ? null : (
                  <label className="wf-field">
                    <span>Value</span>
                    <input placeholder="e.g. 0" value={cond.value || ""} onChange={(e) => onChange({ condition: { ...cond, value: e.target.value } })} />
                  </label>
                )}
              </>
            ) : cond ? (
              <label className="wf-field wf-adv-wide">
                <span>{cond.type === "judge" ? "Question" : "Text"}</span>
                <input
                  placeholder={cond.type === "judge" ? "e.g. Did it find any overdue invoices?" : "text to look for"}
                  value={cond.value || ""}
                  onChange={(e) => onChange({ condition: { ...cond, value: e.target.value } })}
                />
              </label>
            ) : null}
          </div>
        </div>

        <div className="wf-scope-group">
          <label className="wf-check">
            <input
              type="checkbox"
              checked={!!fe}
              onChange={(e) => onChange({ for_each: e.target.checked ? { from: first ? "input" : "previous", path: "", max: 20, concurrency: 3 } : null })}
            />
            <span>
              <strong>Run once per item</strong> <span className="faint">(up to 20, a few at a time)</span>
            </span>
          </label>
          {fe ? (
            <div className="wf-adv-grid">
              <div className="wf-field">
                <span>Items from</span>
                <Select
                  label="Items from"
                  value={fe.from}
                  onChange={(v) => onChange({ for_each: { ...fe, from: v as any } })}
                  options={[
                    ...(first ? [] : [{ value: "previous", label: "Previous step's output" }]),
                    { value: "input", label: "The run's input" },
                  ]}
                />
              </div>
              <label className="wf-field">
                <span>List field (empty: one item per line)</span>
                <input placeholder="e.g. overdue" value={fe.path || ""} onChange={(e) => onChange({ for_each: { ...fe, path: e.target.value } })} />
              </label>
            </div>
          ) : null}
        </div>

        <div className="wf-scope-group">
          <strong>Structured output (JSON Schema)</strong>
          <textarea
            rows={4}
            aria-label="Output JSON Schema"
            placeholder={'{"type": "object", "required": ["overdue"], "properties": {"overdue": {"type": "array"}}}'}
            value={schemaText}
            onChange={(e) => setSchemaText(e.target.value)}
            onBlur={() => {
              const t = schemaText.trim();
              if (!t) {
                setSchemaError("");
                onChange({ output_schema: null });
                return;
              }
              try {
                const parsed = JSON.parse(t);
                if (!parsed || typeof parsed !== "object" || !parsed.type) throw new Error('It needs a "type", such as "object".');
                setSchemaError("");
                onChange({ output_schema: parsed });
              } catch (err: any) {
                setSchemaError(err?.message || "That isn't valid JSON.");
              }
            }}
          />
          {schemaError ? <p className="err">{schemaError}</p> : <span className="faint wf-hint">The step must reply with matching JSON; the next step gets the JSON.</span>}
        </div>

        <div className="wf-scope-group wf-field wf-adv-narrow">
          <span>If it fails</span>
          <Select
            label="Retry"
            value={String(step.retry?.attempts || 1)}
            onChange={(v) => onChange({ retry: Number(v) > 1 ? { attempts: Number(v), backoff_s: step.retry?.backoff_s || 5 } : null })}
            options={[
              { value: "1", label: "Don't retry" },
              { value: "2", label: "Try up to 2 times" },
              { value: "3", label: "Try up to 3 times" },
            ]}
          />
        </div>
      </div>
    </div>
  );
}


/** Export as JSON, or share a copy with a team (phase 6). */
function WorkflowMenu({ workflow, onError }: { workflow: Workflow; onError: (m: string) => void }) {
  const [teams, setTeams] = useState<{ id: string; name: string; role: string }[] | null>(null);
  const [note, setNote] = useState("");
  async function download() {
    try {
      const spec = await workflowsApi.exportJson(workflow.id);
      const blob = new Blob([JSON.stringify(spec, null, 2)], { type: "application/json" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `${workflow.name.replace(/[^a-z0-9]+/gi, "-").toLowerCase() || "workflow"}.lumio-workflow.json`;
      a.click();
      URL.revokeObjectURL(a.href);
    } catch (e: any) {
      onError(e.message);
    }
  }
  async function loadTeams() {
    try {
      setTeams((await workflowsApi.teams()).filter((t) => t.role !== "viewer"));
    } catch (e: any) {
      onError(e.message);
    }
  }
  return (
    <span className="wf-menu">
      <button className="btn secondary" type="button" onClick={download}>
        Export
      </button>
      {teams === null ? (
        <button className="btn secondary" type="button" onClick={loadTeams}>
          Share
        </button>
      ) : teams.length === 0 ? (
        <span className="faint">You&apos;re not in a team you can share with.</span>
      ) : (
        <select
          className="field"
          aria-label="Share with a team"
          defaultValue=""
          onChange={async (e) => {
            const id = e.target.value;
            if (!id) return;
            try {
              await workflowsApi.share(id, workflow.id);
              setNote(`Shared a copy with ${teams.find((t) => t.id === id)?.name || "the team"}.`);
            } catch (err: any) {
              onError(err.message);
            }
            e.target.value = "";
          }}
        >
          <option value="">Share a copy with…</option>
          {teams.map((t) => (
            <option key={t.id} value={t.id}>
              {t.name}
            </option>
          ))}
        </select>
      )}
      {note ? <span className="faint">{note}</span> : null}
    </span>
  );
}
