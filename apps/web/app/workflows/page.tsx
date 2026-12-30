"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { AppShell } from "../components/AppShell";
import { AgentAvatar } from "../components/AgentAvatar";
import { AgentSelect, Select } from "../components/Select";
import { Markdown } from "../components/Markdown";
import { ReadableText, ReadableValue } from "../components/ReadableValue";
import { WfIcon } from "../components/WorkflowIcons";
import { BuildBox, ChangeBar } from "./AskBar";
import { HORIZONTAL, roomFor, WorkflowCanvas } from "./Canvas";
import { ancestors, connect, disconnect, ends, insert, isChain, linkKey, newId, portsOf, reachable, readKey, remove as without, tidy, toFlow, TRIGGER, whyNot, type Link } from "./flow";
import { PluginEditor, PluginsContext } from "./PluginEditor";
import {
  chatHref,
  getMe,
  loadWorkspace,
  workflowsApi,
  type StepCondition,
  type StepPlugins,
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
import { PageHead, Tabs } from "../components/PageHead";
import { SelectBox } from "../components/SelectBox";

// Workflows (docs/AGENT_BUILDER.md): one agent or a team of agents that does a piece of repetitive work end to end.
// URL: /workflows?tab=mine|templates, /workflows?id=<workflow id>&run=<run id>

const MODE_LABEL: Record<WorkflowMode, string> = {
  flow: "Free flow",
  single: "Single agent",
  sequential: "Sequential",
  parallel: "Parallel + merge",
  router: "Router",
  supervisor: "Supervisor",
};
const MODE_HINT: Record<WorkflowMode, string> = {
  flow: "Connect steps any way you like: drag from the dot on a step's right to another step, or press the dot and then the step. Steps that don't wait for each other run at the same time.",
  single: "One agent does the whole task.",
  sequential: "Steps run in order; each step gets the previous step's output.",
  parallel: "Branches run at the same time on the same input; a merge step combines them.",
  router: "A quick decision picks the one step that fits the input; only that step runs.",
  supervisor: "A supervisor hands tasks to the workers (up to 6), then writes the final answer.",
};
const MODES: WorkflowMode[] = ["flow", "single", "sequential", "parallel", "router", "supervisor"];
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
  if (mode === "flow") {
    return (
      <div className="wf-mini" aria-label={`Connected steps: ${names.join(", ")}`}>
        {names.map((n, i) => (
          <span key={`${n}-${i}`} className="wf-mini-node">
            {n}
          </span>
        ))}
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

  async function build(prompt: string) {
    setBusy("draft");
    setError("");
    try {
      const d = await workflowsApi.draft(prompt);
      await refresh();
      sessionStorageSet(`wf-built-${d.workflow.id}`, JSON.stringify({ summary: d.summary, needs: d.needs }));
      open(d.workflow.id);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy("");
    }
  }

  async function blank() {
    setBusy("blank");
    setError("");
    try {
      const wf = await workflowsApi.create({
        name: "New workflow",
        mode: "flow",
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
              <PageHead
                page="workflows"
                lead={<>Put one agent or a team of agents on repetitive work. Describe it here or in any agent&apos;s chat, then adjust it on the canvas.</>}
              >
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
                    {busy === "blank" ? "Creating…" : "Start blank"}
                  </button>
              </PageHead>
              <BuildBox busy={busy === "draft"} onBuild={build}>
                {error ? (
                  <p className="err" role="alert">
                    {error}
                  </p>
                ) : null}
              </BuildBox>
              <div className="tasks-toolbar">
                <Tabs label="View" value={tab} onChange={switchTab} options={[{ id: "mine", label: "My workflows", count: workflows?.length }, { id: "templates", label: "Templates", count: templates.length }]} />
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
                      <MiniChain mode={w.mode === "flow" && isChain(w.steps) ? "sequential" : w.mode} names={leadNames(w.mode, w.steps.map((s) => s.name))} />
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
    const out: Record<string, any> = { on: d.on || "always", email: !!d.email, channel: !!d.channel, channels: d.channels || [], webhook_url: d.webhook_url || "" };
    if (d.teams_url) out.teams_url = d.teams_url;
    if (d.teams_url === "" && !d.teams) out.teams_url = "";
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
  const [find, setFind] = useState("");
  const words = find.toLowerCase().split(/\s+/).filter(Boolean);
  const shown = templates.filter((t) => {
    const text = [t.name, t.summary, t.category, ...t.steps, ...(t.apps || []), ...t.needs].join(" ").toLowerCase();
    return (!cat || t.category === cat) && words.every((w) => text.includes(w));
  });
  return (
    <>
      <div className="wf-cats">
        <Tabs filter label="Area" value={cat} onChange={setCat} options={["", ...categories].map((c) => ({ id: c, label: c || "All" }))} />
        <input type="search" className="wf-find" aria-label="Search templates" placeholder="Search, e.g. WhatsApp or invoice" value={find} onChange={(e) => setFind(e.target.value)} />
      </div>
      {shown.length ? null : <p className="muted">No template matches that. Describe what you need above and Lumio builds it.</p>}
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
            {t.apps?.length ? (
              <span className="wf-apps">
                {t.apps.map((a) => (
                  <span key={a}>
                    <WfIcon name={`app:${a}`} size={18} />
                    {a}
                  </span>
                ))}
              </span>
            ) : null}
            <MiniChain mode={t.mode === "flow" ? "sequential" : t.mode} names={t.steps} />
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
  const [plugins, setPlugins] = useState<StepPlugins | null>(null);
  const [asking, setAsking] = useState(false);
  const [built, setBuilt] = useState<{ summary: string; needs: string[]; undo?: { draft: Workflow; dirty: boolean } } | null>(() => {
    try {
      return JSON.parse(sessionStorageTake(`wf-built-${workflow.id}`) || "null");
    } catch {
      return null;
    }
  });
  const chief = agents.find((a) => a.kind === "default") || agents[0];

  useEffect(() => {
    workflowsApi.plugins().then(setPlugins).catch(() => undefined);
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

  // Undo and redo. Typing in one field is one change: edits to the same thing within a second are kept together.
  const history = useRef<{ past: Workflow[]; next: Workflow[]; at: number; what: string }>({ past: [], next: [], at: 0, what: "" });
  function change(patch: Partial<Workflow>, what = Object.keys(patch).sort().join()) {
    const h = history.current;
    const now = Date.now();
    if (what !== h.what || now - h.at > 1000) h.past = [...h.past.slice(-49), draft];
    Object.assign(h, { next: [], at: now, what });
    setDraft((d) => ({ ...d, ...patch }));
    setDirty(true);
  }
  function step(back: boolean) {
    const h = history.current;
    const to = (back ? h.past : h.next).pop();
    if (!to) return;
    (back ? h.next : h.past).push(draft);
    h.what = "";
    setDraft(to);
    setDirty(true);
    setSelected("");
  }

  /** A change to the connections. The other arrangements become a flow with the same connections first. */
  function rewire(edit: (steps: WorkflowStep[]) => WorkflowStep[], extra: Partial<Workflow> = {}) {
    const flow = toFlow(draft);
    change({ ...flow, steps: edit(flow.steps || draft.steps), ...extra }, `rewire-${Date.now()}`);
  }
  const stepsAsFlow = () => toFlow(draft).steps || draft.steps;
  function addLink(l: Link): string {
    const why = whyNot(stepsAsFlow(), l);
    if (!why) rewire((steps) => connect(steps, l));
    return why;
  }
  function cutLink(l: Link) {
    rewire((steps) => disconnect(steps, l));
    if (selected.startsWith("link:")) setSelected("");
  }
  const drop = useRef<{ at: { x: number; y: number }; all: Record<string, { x: number; y: number }> } | null>(null);
  function askStep(l: Link, at?: { x: number; y: number }, all?: Record<string, { x: number; y: number }>) {
    drop.current = at && all ? { at, all } : null;
    setSelected(`plus:${linkKey(l)}`);
  }
  function addAt(kind: StepKind, l: Link) {
    const type: WorkflowStepType = kind === "app" ? "agent" : kind;
    const steps = stepsAsFlow();
    const word = kind === "agent" ? "Step" : STEP_TYPES.find((t) => t.value === kind)?.label || "Step";
    let name = kind === "agent" ? `Step ${steps.length + 1}` : word;
    for (let n = 2; steps.some((s) => s.name === name); n++) name = `${word} ${kind === "agent" ? steps.length + n : n}`;
    const row: WorkflowStep = { id: newId(), name, role: "", instruction: "", ...(kind === "app" ? { app: "" } : type === "agent" ? {} : { type, config: defaultConfig(type, []) }) };
    let layout = draft.options?.layout;
    if (drop.current) layout = { ...drop.current.all, [row.id!]: drop.current.at };
    else if (layout?.[HORIZONTAL] && l.to && layout[l.to]) {
      // Make room on the line: what comes after moves right.
      const place = layout[l.to];
      const later = new Set([l.to, "result", ...steps.filter((s) => ancestors(steps, s.id!).has(l.to)).map((s) => s.id!)]);
      layout = Object.fromEntries(Object.entries(layout).map(([id, p]) => [id, later.has(id) ? { ...p, x: p.x + roomFor(kind) } : p]));
      layout[row.id!] = place;
    }
    drop.current = null;
    rewire((all) => insert(all, row, l), { options: { ...(draft.options || {}), ...(layout ? { layout } : {}) } });
    setSelected(row.id!);
  }
  /** The step new ones follow when nothing says where: the one being edited, or the only last one. */
  function addNext() {
    const steps = stepsAsFlow();
    const at = steps.find((s) => s.id === selected.split("/")[0]);
    const last = ends(steps).filter((s) => reachable(steps).has(s.id!));
    const from = at || (last.length === 1 ? last[0] : undefined);
    askStep({ from: from ? from.id! : steps.length ? "" : TRIGGER, port: from ? portsOf(from)[0]?.id : undefined, to: "" });
  }
  function duplicate(id: string) {
    const row = stepsAsFlow().find((s) => s.id === id);
    if (!row) return;
    const copy: WorkflowStep = { ...JSON.parse(JSON.stringify(row)), id: newId(), name: `${row.name} copy`, after: [] };
    rewire((steps) => [...steps, copy]);
    setSelected(copy.id!);
  }
  function removeById(id: string) {
    const i = draft.steps.findIndex((s, n) => (s.id || `s${n + 1}`) === id);
    if (draft.steps.length < 2 || i < 0) return;
    if (draft.mode === "flow" || ((draft.mode === "parallel" || draft.mode === "router") && draft.steps.length < 3)) {
      rewire((steps) => without(steps, id));
      setSelected("");
    } else removeStep(i);
  }

  function changeStep(index: number, patch: Partial<WorkflowStep>) {
    let steps = draft.steps.map((s, i) => (i === index ? { ...s, ...patch } : s));
    if (draft.mode === "flow") {
      const id = steps[index].id!;
      // Another kind of step has other ways out: its connections move to the first one.
      if ("type" in patch) steps = steps.map((s) => ({ ...s, after: (s.after || []).map((e) => (e.from === id ? { from: id } : e)) }));
      steps = tidy(steps);
    }
    change({ steps }, `step-${index}-${Object.keys(patch).join()}`);
  }

  function moveStep(index: number, by: number) {
    const next = [...draft.steps];
    const [row] = next.splice(index, 1);
    next.splice(index + by, 0, row);
    change({ steps: next });
  }

  function addStep(pick: StepKind = "agent", at = draft.steps.length) {
    const type: WorkflowStepType = pick === "app" ? "agent" : pick;
    const n = draft.steps.length + 1;
    const kind = STEP_TYPES.find((t) => t.value === pick);
    const name = pick !== "agent" ? kind?.label || "Step" : draft.mode === "parallel" ? `Branch ${n}` : draft.mode === "supervisor" ? `Worker ${n}` : at < draft.steps.length ? "New step" : `Step ${n}`;
    const step: WorkflowStep = { id: `s${Date.now().toString(36)}`, name, role: "", instruction: "", ...(pick === "app" ? { app: "" } : {}) };
    if (type !== "agent") {
      step.type = type;
      step.config = defaultConfig(type, draft.steps.slice(0, at).map((x, j) => ({ id: x.id || `s${j + 1}` })));
    }
    const steps = [...draft.steps];
    steps.splice(at, 0, step);
    // A step put between others moves the rest along, so the board is laid out again.
    const options = at < draft.steps.length ? { ...(draft.options || {}), layout: {} } : draft.options;
    change({ steps, options, mode: draft.mode === "single" ? "sequential" : draft.mode });
    setSelected(step.id!);
  }

  async function ask(prompt: string): Promise<boolean> {
    setAsking(true);
    setError("");
    try {
      const { name, description, mode, steps, merge, trigger, options } = draft;
      const d = await workflowsApi.redraft(prompt, { name, description, mode, steps, merge, trigger, options });
      setBuilt({ summary: d.summary, needs: d.needs, undo: { draft, dirty } });
      const deliver = d.body.options?.deliver;
      change({
        ...d.body,
        merge: LEAD[d.body.mode || mode] ? d.body.merge || { ...LEAD[d.body.mode || mode]!, agent_id: null } : null,
        options: { ...(options || {}), ...(d.body.options || {}), ...(deliver ? { deliver: { ...(options?.deliver || {}), ...deliver } } : {}), layout: {} },
        trigger_label: d.body.trigger ? triggerLabel(d.body.trigger) : draft.trigger_label,
      });
      setSelected("");
      return true;
    } catch (e: any) {
      setError(e.message);
      return false;
    } finally {
      setAsking(false);
    }
  }

  async function enable() {
    if (dirty && !(await save())) return;
    setSaving(true);
    try {
      const saved = await workflowsApi.enable(workflow.id);
      if (saved.webhook_secret) setSecret(saved.webhook_secret);
      setDraft(saved);
      onSaved(saved);
      setBuilt(null);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  }

  function removeStep(index: number) {
    const next = draft.steps.filter((_, i) => i !== index);
    change({ steps: next });
    setSelected("");
  }

  function setMode(mode: WorkflowMode) {
    if (mode === draft.mode) return;
    setSelected("");
    if (mode === "flow" && draft.mode !== "supervisor") return change(toFlow(draft));
    let steps = draft.steps;
    if (draft.mode === "flow") {
      const plain = steps.filter((s) => !portsOf(s).length);
      const kept = ["router", "supervisor"].includes(mode) ? plain.filter((s) => !s.type || s.type === "agent") : plain;
      if ((!isChain(steps) || kept.length < steps.length) && !window.confirm(`${MODE_LABEL[mode]} has fixed connections: yours will be replaced${kept.length < steps.length ? ", and steps that don't fit it are taken out" : ""}. Undo brings them back.`)) return;
      steps = (kept.length ? kept : [{ name: "Step 1", role: "", instruction: "" } as WorkflowStep]).map((s) => ({ ...s, id: !s.id || ["merge", "router", "supervisor"].includes(s.id) ? newId() : s.id, after: undefined, on_error: undefined }));
    }
    if (mode === "flow") {
      // A supervisor hands out work as it goes; as a flow, its workers run at the same time.
      steps = steps.map((s, i) => ({ ...s, id: s.id || `s${i + 1}`, after: [{ from: TRIGGER }] }));
      return change({ mode, steps, merge: null, options: { ...(draft.options || {}), layout: {} } });
    }
    if (mode === "single") steps = steps.slice(0, 1);
    if ((mode === "parallel" || mode === "router") && steps.length < 2)
      steps = [...steps, { id: `s${Date.now().toString(36)}`, name: mode === "parallel" ? "Branch 2" : "Step 2", role: "", instruction: "" }];
    const lead = LEAD[mode];
    change({ mode, steps, merge: lead ? (draft.mode === mode && draft.merge ? draft.merge : { ...lead, agent_id: null }) : null });
  }

  async function save(): Promise<boolean> {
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
      return true;
    } catch (e: any) {
      setError(e.message);
      return false;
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
    if (dirty && !(await save())) return;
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
    return kept === "list" ? kept : "canvas";
  });
  // "<step id>" or "<step id>/<plug-in>", "merge" for the lead step, "trigger", "result", or "add:<position>".
  const [target, focus] = selected.split("/");
  const sel = draft.steps.findIndex((s, i) => (s.id || `s${i + 1}`) === target);
  const mergeSelected = target === "merge";
  const link = selected.startsWith("link:") ? readKey(selected.slice(5)) : null;
  const plus = selected.startsWith("plus:") ? readKey(selected.slice(5)) : null;
  const nameOf = (id: string, port?: string) => {
    if (id === TRIGGER) return "the start";
    const s = stepsAsFlow().find((x) => x.id === id);
    const way = portsOf(s).find((p) => p.id === port)?.label;
    return `“${s?.name || "a step"}”${way ? ` (${way})` : ""}`;
  };
  const adding = selected.startsWith("add:") ? Number(selected.slice(4)) : -1;
  const pick = (id: string) => setSelected((cur) => (cur === id ? "" : id));
  const canAdd = draft.steps.length < 20;
  const changeTrigger = (t: WorkflowTrigger) => change({ trigger: t, trigger_label: triggerLabel(t) });

  const loose = draft.mode === "flow" ? draft.steps.filter((s) => !reachable(draft.steps).has(s.id!)) : [];
  const above = draft.mode === "flow" && sel >= 0 ? ancestors(draft.steps, draft.steps[sel].id!) : null;

  const form =
    link && link.to ? (
      <PanelBox title="Connection" onClose={() => setSelected("")}>
        <p>
          {nameOf(link.to)} runs after {nameOf(link.from, link.port)}.
        </p>
        <div className="wf-run-row">
          {canAdd ? (
            <button type="button" className="btn small" onClick={() => askStep(link)}>
              Add a step between
            </button>
          ) : null}
          <button type="button" className="btn small secondary" onClick={() => cutLink(link)}>
            Remove connection
          </button>
        </div>
      </PanelBox>
    ) : plus && canAdd ? (
      <AddStep
        mode="flow"
        at={1}
        title={plus.to ? "Add a step between" : plus.from ? `Add a step after ${nameOf(plus.from, plus.port)}` : "Add a step"}
        onPick={(t) => addAt(t, plus)}
        onClose={() => setSelected("")}
      />
    ) : sel >= 0 ? (
      <StepForm
        key={draft.steps[sel].id || sel}
        step={draft.steps[sel]}
        index={sel}
        count={draft.steps.length}
        label={draft.mode === "parallel" ? "Branch" : draft.mode === "supervisor" ? "Worker" : "Step"}
        agents={agents}
        chiefId={chief?.id || ""}
        canRemove={draft.steps.length > (draft.mode === "parallel" || draft.mode === "router" ? 2 : 1)}
        mode={draft.mode}
        focus={focus}
        links={
          draft.mode === "flow" ? (
            <Links steps={draft.steps} step={draft.steps[sel]} nameOf={nameOf} onAdd={addLink} onCut={(l) => rewire((steps) => disconnect(steps, l))} />
          ) : null
        }
        onDuplicate={draft.mode !== "supervisor" && canAdd ? () => duplicate(draft.steps[sel].id || `s${sel + 1}`) : undefined}
        earlier={above ? draft.steps.filter((x) => above.has(x.id!)).map((x) => ({ id: x.id!, name: x.name })) : draft.mode === "sequential" ? draft.steps.slice(0, sel).map((x, j) => ({ id: x.id || `s${j + 1}`, name: x.name })) : []}
        others={others}
        onChange={(p) => changeStep(sel, p)}
        onMove={draft.mode === "flow" ? undefined : (by) => moveStep(sel, by)}
        onRemove={() => removeById(draft.steps[sel].id || `s${sel + 1}`)}
        onClose={() => setSelected("")}
      />
    ) : mergeSelected && draft.merge ? (
      <StepForm
        step={draft.merge}
        index={-1}
        count={0}
        label={LEAD[draft.mode]?.name || "Merge"}
        agents={agents}
        chiefId={chief?.id || ""}
        canRemove={false}
        lead={draft.mode}
        focus={focus}
        onChange={(p) => change({ merge: { ...(draft.merge as WorkflowStep), ...p } })}
        onClose={() => setSelected("")}
      />
    ) : adding >= 0 && canAdd ? (
      <AddStep mode={draft.mode} at={adding} onPick={(t) => addStep(t, adding)} onClose={() => setSelected("")} />
    ) : target === "trigger" ? (
      <PanelBox title="When it starts" onClose={() => setSelected("")}>
        <TriggerForm trigger={draft.trigger} onChange={changeTrigger} />
        {draft.trigger.type === "webhook" ? <p className="faint">Its address and secret are under Trigger, below the canvas, once saved.</p> : null}
      </PanelBox>
    ) : target === "result" ? (
      <PanelBox title="Where the result goes" onClose={() => setSelected("")}>
        <DeliverForm deliver={draft.options?.deliver || {}} channels={plugins?.channels || []} onChange={(d) => change({ options: { ...(draft.options || {}), deliver: d } })} />
        <p className="faint">Every result is also kept in the run history.</p>
      </PanelBox>
    ) : null;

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
          <span>
            This is a draft: it is off and can&apos;t run yet. Look it over, change what you like, then turn it on. Drafts are deleted after 7 days.
          </span>
          <button type="button" className="btn small" disabled={saving} onClick={enable}>
            {saving ? "Saving…" : "Save & enable"}
          </button>
        </p>
      ) : null}
      {!workflow.proposed && !draft.enabled && !workflow.last_run && draft.trigger.type !== "manual" && draft.steps.some((s) => s.app) ? (
        <p className="wf-proposal-banner" role="status">
          <span>
            This is off, so nothing starts by itself yet. Connect {Array.from(new Set(draft.steps.map((s) => s.app).filter(Boolean))).join(", ")} under <a href="/connectors">Connectors</a>, press Run now to try it, then switch it on.
          </span>
        </p>
      ) : null}
      {built && (built.summary || built.needs.length || built.undo) ? (
        <div className="wf-built" role="status">
          <div>
            {built.summary || built.undo ? <p>{built.summary || "Changed. Look over the canvas, then save it."}</p> : null}
            {built.needs.length ? (
              <>
                <strong>Before it works</strong>
                <ul>
                  {built.needs.map((n) => (
                    <li key={n}>{n}</li>
                  ))}
                </ul>
              </>
            ) : null}
          </div>
          <span className="wf-built-actions">
            {built.undo ? (
              <button
                type="button"
                className="btn small secondary"
                onClick={() => {
                  setDraft(built.undo!.draft);
                  setDirty(built.undo!.dirty);
                  setBuilt(null);
                }}
              >
                Undo change
              </button>
            ) : null}
            <button type="button" className="link-btn" onClick={() => setBuilt(null)}>
              Hide
            </button>
          </span>
        </div>
      ) : null}
      {error ? (
        <p className="err" role="alert">
          {error}
        </p>
      ) : null}

      <PluginsContext.Provider value={{ plugins, memory: !!draft.options?.memory, setMemory: (on) => change({ options: { ...(draft.options || {}), memory: on } }) }}>
      <section className="wf-section" aria-label="How the agents work together">
        <div className="wf-teamrow">
          <div className="wf-view-toggle" role="radiogroup" aria-label="How the agents work together">
            {MODES.map((m) => (
              <button key={m} type="button" role="radio" aria-checked={draft.mode === m} title={MODE_HINT[m]} className={`wf-view-btn${draft.mode === m ? " on" : ""}`} onClick={() => setMode(m)}>
                {MODE_LABEL[m]}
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
          </div>
        </div>
        <p className="faint wf-modehint">{MODE_HINT[draft.mode]}</p>
        {loose.length ? (
          <p className="wf-loose" role="status">
            {loose.map((s) => `“${s.name}”`).join(", ")} {loose.length === 1 ? "isn't" : "aren't"} connected to the start, so {loose.length === 1 ? "it" : "they"} won&apos;t run.
          </p>
        ) : null}
        {view === "canvas" ? (
          <WorkflowCanvas
            draft={draft}
            agentName={agentName}
            plugins={plugins}
            chiefId={chief?.id || ""}
            run={runs && runs.length ? runs[0] : null}
            selected={selected}
            onSelect={pick}
            onLayout={(layout) => change({ options: { ...(draft.options || {}), layout: layout || {} } })}
            canAdd={canAdd}
            onConnect={addLink}
            onDisconnect={cutLink}
            onAdd={askStep}
            onDuplicate={duplicate}
            onRemove={removeById}
            undo={history.current.past.length ? () => step(true) : undefined}
            redo={history.current.next.length ? () => step(false) : undefined}
            toolbar={
              <>
                {canAdd && draft.mode === "flow" ? (
                  <button className="btn small secondary" type="button" onClick={addNext}>
                    + Add step
                  </button>
                ) : null}
                <ChangeBar busy={asking} onAsk={ask} />
                <button className="btn small secondary wfc-save" type="button" disabled={!dirty || saving} onClick={save}>
                  {saving ? "Saving…" : dirty ? "Save" : "Saved"}
                </button>
                {workflow.proposed ? null : (
                  <button className="btn small" type="button" disabled={starting || active} onClick={runNow}>
                    {starting ? "Starting…" : active ? "Running…" : "Run now"}
                  </button>
                )}
              </>
            }
            panel={form}
          />
        ) : (
          <>
            <FlowCanvas draft={draft} agentById={agentById} selected={target} onSelect={pick} nameOf={nameOf} onAdd={canAdd ? (draft.mode === "flow" ? addNext : () => addStep()) : undefined} />
            {form}
          </>
        )}
      </section>

      </PluginsContext.Provider>

      <section className="wf-section" aria-label="When it runs">
        <h2 className="wf-h">Trigger</h2>
        <TriggerForm trigger={draft.trigger} onChange={changeTrigger} />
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
          channels={plugins?.channels || []}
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
                onDecide={async (approve, action, reviewId) => {
                  try {
                    await workflowsApi.decide(r.id, approve, action, reviewId);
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
  nameOf,
}: {
  nameOf: (id: string, port?: string) => string;
  draft: Workflow;
  agentById: (id?: string | null) => WorkspaceAgent | undefined;
  selected: string;
  onSelect: (id: string) => void;
  onAdd?: () => void;
}) {
  const node = (s: WorkflowStep, i: number, key: string, kind = "step") => {
    const a = agentById(s.agent_id);
    const block = kind === "step" && kindOf(s) !== "agent" ? STEP_TYPES.find((t) => t.value === kindOf(s)) : undefined;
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
            <span>{s.app || block.label}</span>
          </span>
          <span className="wf-node-text">{s.app !== undefined ? s.instruction.slice(0, 110) : blockSummary(s)}</span>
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
  if (draft.mode === "flow") {
    return (
      <div className="wf-flow wf-flow-parallel" aria-label="Flow">
        {input}
        {draft.steps.map((s, i) => (
          <div key={s.id || i} className="wf-flow-step">
            <p className="faint wf-flow-note">{(s.after || []).length ? `After ${s.after!.map((e) => nameOf(e.from, e.port)).join(" and ")}` : "Not connected"}</p>
            {node(s, i, s.id || `s${i + 1}`)}
          </div>
        ))}
        {add}
      </div>
    );
  }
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
  if (s.type === "api") return (c.method || "GET") + " " + (c.url || "Set endpoint");
  if (s.type === "transform") return [c.pick ? `take ${c.pick}` : "", c.rename ? `keep ${Object.keys(c.rename).join(", ")}` : "", c.template ? `"${c.template}"` : ""].filter(Boolean).join(" · ") || "Set what to pick";
  if (s.type === "dedup") return `New items only${c.key ? ` (by ${c.key})` : ""}`;
  if (s.type === "if") return c.condition && (c.condition.value || c.condition.path) ? `${c.condition.type === "field" ? `${c.condition.path} ${c.condition.op}` : c.condition.type === "judge" ? "" : c.condition.type === "contains" ? "text has" : "text doesn't have"} ${c.condition.value || ""}`.trim() : "Set what to check";
  if (s.type === "switch") return (c.cases || []).map((x) => x.name).join(" / ");
  if (s.type === "merge") return `${c.how || "concat"} of ${(Array.isArray(c.from) && c.from.length) || "all"} step(s)`;
  if (s.type === "prompt") return (c.prompt || "Write what to ask").slice(0, 110);
  if (s.type === "filter") return [...(c.where || []).map((w) => `${w.path} ${w.op} ${w.value || ""}`.trim()), c.sort ? `sorted by ${c.sort}` : "", c.limit ? `at most ${c.limit}` : ""].filter(Boolean).join(" · ") || "Set which rows to keep";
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
  focus,
  links,
  onDuplicate,
  earlier = [],
  others = [],
}: {
  links?: React.ReactNode;
  onDuplicate?: () => void;
  lead?: WorkflowMode;
  focus?: string;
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
              Earlier
            </button>
          ) : null}
          {onMove && index >= 0 && index < count - 1 ? (
            <button type="button" className="btn small secondary" onClick={() => onMove(1)}>
              Later
            </button>
          ) : null}
          {onDuplicate ? (
            <button type="button" className="btn small secondary" onClick={onDuplicate}>
              Duplicate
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
            value={kindOf(step)}
            onChange={(v) => onChange(v === "agent" || v === "app" ? { type: "agent", config: undefined, app: v === "app" ? step.app || "" : undefined } : { type: v as WorkflowStepType, config: defaultConfig(v as WorkflowStepType, earlier), agent_id: null, app: undefined })}
            options={STEP_TYPES.filter((t) => mode === "flow" || (!t.flow && (t.value !== "merge" || (mode === "sequential" && index > 0)))).map((t) => ({ value: t.value, label: t.label }))}
          />
          <span className="faint">{STEP_TYPES.find((t) => t.value === kindOf(step))?.hint}</span>
        </div>
      ) : null}
      {!lead && step.type && step.type !== "agent" ? (
        <>
          <label className="wf-field">
            <span>Name</span>
            <input value={step.name} onChange={(e) => onChange({ name: e.target.value })} />
          </label>
          <BlockEditor step={step} earlier={earlier} others={others} joins={mode === "flow"} onChange={onChange} />
          {mode === "flow" && step.type !== "if" && step.type !== "switch" ? <KeepGoing step={step} onChange={onChange} /> : null}
        </>
      ) : !lead && step.app !== undefined ? (
        <AppStep step={step} first={mode === "flow" ? !earlier.length : index === 0} onChange={onChange}>
          {mode === "flow" ? <KeepGoing step={step} onChange={onChange} /> : null}
        </AppStep>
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
            <AgentSelect value={step.agent_id || chiefId} onChange={(id) => onChange({ agent_id: id === chiefId ? null : id, ...(step.handoff?.includes(id) ? { handoff: step.handoff.filter((x) => x !== id) } : {}) })} label="Agent" agents={agents} />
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
      {lead === "router" ? null : <PluginEditor step={step} agentId={step.agent_id || chiefId} lead={!!lead} focus={focus} onChange={onChange} />}
      {lead ? null : <AdvancedEditor step={step} first={mode === "flow" ? !earlier.length : index === 0} onChange={onChange} />}
      {mode === "flow" ? <KeepGoing step={step} onChange={onChange} /> : null}
      </>
      )}
      {links}
    </div>
  );
}

/** One job in one app. The app is any name: a connection of that name is used, or a marketplace the user has connected. */
function AppStep({ step, first, onChange, children }: { step: WorkflowStep; first: boolean; onChange: (p: Partial<WorkflowStep>) => void; children?: React.ReactNode }) {
  const [plugins, setPlugins] = useState<StepPlugins | null>(null);
  useEffect(() => {
    let on = true;
    workflowsApi.plugins().then((p) => on && setPlugins(p)).catch(() => undefined);
    return () => {
      on = false;
    };
  }, []);
  const mine = [...(plugins?.tools || []), ...(plugins?.apis || [])].map((t) => t.name);
  const known = mine.some((n) => n.toLowerCase() === (step.app || "").trim().toLowerCase());
  return (
    <>
      <div className="wf-form-grid">
        <label className="wf-field">
          <span>Name</span>
          <input value={step.name} onChange={(e) => onChange({ name: e.target.value })} />
        </label>
        <label className="wf-field">
          <span>App, database or API</span>
          <input list={`apps-${step.id}`} value={step.app || ""} placeholder="e.g. Google Sheets" onChange={(e) => onChange({ app: e.target.value, scope: undefined })} />
          <datalist id={`apps-${step.id}`}>
            {Array.from(new Set([...mine, "Google Sheets", "Excel", "Google Drive", "Gmail", "Outlook", "WhatsApp Business", "Slack", "HubSpot", "Jira", "Notion", "Airtable", "PostgreSQL", "MySQL", "Shopify"])).map((n) => (
              <option key={n} value={n} />
            ))}
          </datalist>
        </label>
      </div>
      {plugins && step.app?.trim() && !known ? (
        <p className="faint">
          You have no connection called {step.app}. The step looks for it in your connected marketplaces; if it isn&apos;t there, connect it under <a href="/connectors">Connectors</a>.
        </p>
      ) : null}
      <label className="wf-field">
        <span>What to do there</span>
        <textarea rows={5} value={step.instruction} placeholder="e.g. Open my leads sheet and return every row whose status is empty: row, name, phone" onChange={(e) => onChange({ instruction: e.target.value })} />
      </label>
      <p className="faint">Anything it sends or changes waits for your OK first.</p>
      <AdvancedEditor step={step} first={first} onChange={onChange} />
      {children}
    </>
  );
}

/** The conditions of a filter: every one has to hold. */
function WhereRows({ where, onChange }: { where: StepCondition[]; onChange: (w: StepCondition[]) => void }) {
  return (
    <div className="wf-field">
      <span>Keep rows where</span>
      <div className="wf-links">
        {where.map((c, i) => (
          <div key={i} className="wf-case">
            <div className="wf-adv-grid">
              <ConditionValue cond={c} onChange={(next) => onChange(where.map((x, n) => (n === i ? next : x)))} />
            </div>
            <button type="button" className="link-btn" aria-label={`Remove condition ${i + 1}`} onClick={() => onChange(where.filter((_, n) => n !== i))}>
              Remove
            </button>
          </div>
        ))}
        {where.length < 8 ? (
          <button type="button" className="btn small secondary" onClick={() => onChange([...where, { type: "field", path: "", op: "not_empty", value: "" }])}>
            + Add a condition
          </button>
        ) : null}
      </div>
    </div>
  );
}

/** The fields a prompt answers with. Kept as rows while typing, so a name can be edited freely. */
function AnswerFields({ fields, onChange }: { fields: NonNullable<WorkflowBlockConfig["fields"]>; onChange: (f: WorkflowBlockConfig["fields"]) => void }) {
  const [rows, setRows] = useState(() => Object.entries(fields).map(([name, f]) => ({ name, type: f.type, choices: (f.enum || []).join(", "), rest: f })));
  const save = (next: typeof rows) => {
    setRows(next);
    const out: NonNullable<WorkflowBlockConfig["fields"]> = {};
    for (const r of next) {
      const name = r.name.trim().replace(/\s+/g, "_");
      const choices = r.choices.split(",").map((c) => c.trim()).filter(Boolean);
      const { enum: _old, ...rest } = r.rest;
      if (name) out[name] = { ...rest, type: r.type, ...(choices.length && r.type === "string" ? { enum: choices } : {}) };
    }
    onChange(Object.keys(out).length ? out : undefined);
  };
  const edit = (i: number, patch: Partial<(typeof rows)[number]>) => save(rows.map((r, n) => (n === i ? { ...r, ...patch } : r)));
  return (
    <div className="wf-field">
      <span>Fields to answer with (none: it writes plain text)</span>
      <div className="wf-links">
        {rows.map((r, i) => (
          <div key={i} className="wf-case">
            <div className="wf-adv-grid">
              <label className="wf-field">
                <span>Field</span>
                <input value={r.name} placeholder="e.g. score" onChange={(e) => edit(i, { name: e.target.value })} />
              </label>
              <div className="wf-field">
                <span>Kind</span>
                <Select label="Kind" value={r.type} onChange={(type) => edit(i, { type })} options={FIELD_TYPES.some((t) => t.value === r.type) ? FIELD_TYPES : [...FIELD_TYPES, { value: r.type, label: r.type }]} />
              </div>
              {r.type === "string" ? (
                <label className="wf-field wf-adv-wide">
                  <span>Only these answers (optional)</span>
                  <input value={r.choices} placeholder="e.g. hot, warm, cold" onChange={(e) => edit(i, { choices: e.target.value })} />
                </label>
              ) : null}
            </div>
            <button type="button" className="link-btn" aria-label={`Remove field ${r.name || i + 1}`} onClick={() => save(rows.filter((_, n) => n !== i))}>
              Remove
            </button>
          </div>
        ))}
        {rows.length < 20 ? (
          <button type="button" className="btn small secondary" onClick={() => setRows([...rows, { name: "", type: "string", choices: "", rest: { type: "string" } }])}>
            + Add a field
          </button>
        ) : null}
      </div>
    </div>
  );
}

function KeepGoing({ step, onChange }: { step: WorkflowStep; onChange: (p: Partial<WorkflowStep>) => void }) {
  return (
    <label className="wf-toggle">
      <input type="checkbox" checked={step.on_error === "continue"} onChange={(e) => onChange({ on_error: e.target.checked ? "continue" : undefined })} />
      If this step fails, go on with the rest
    </label>
  );
}

/** What a step runs after and what runs after it, as a list: the way to edit connections without the canvas. */
function Links({ steps, step, nameOf, onAdd, onCut }: { steps: WorkflowStep[]; step: WorkflowStep; nameOf: (id: string, port?: string) => string; onAdd: (l: Link) => string; onCut: (l: Link) => void }) {
  const [said, setSaid] = useState("");
  const id = step.id!;
  const ways = (s: WorkflowStep) => (portsOf(s).length ? portsOf(s).map((p) => ({ from: s.id!, port: p.id as string | undefined })) : [{ from: s.id!, port: undefined }]);
  const before = [{ from: TRIGGER, port: undefined }, ...steps.flatMap(ways)].map((x) => ({ ...x, to: id })).filter((l) => !whyNot(steps, l));
  const next = ways(step).flatMap((x) => steps.map((s) => ({ ...x, to: s.id! }))).filter((l) => !whyNot(steps, l));
  const out = steps.flatMap((s) => (s.after || []).filter((e) => e.from === id).map((e) => ({ from: id, port: e.port, to: s.id! })));
  const cap = (t: string) => t[0].toUpperCase() + t.slice(1);
  const way = (l: Link) => portsOf(step).find((p) => p.id === l.port)?.label;
  const list = (title: string, links: Link[], label: (l: Link) => string, empty: string, options: Link[], ask: string) => (
    <div className="wf-field">
      <span>{title}</span>
      <div className="wf-links">
        {links.map((l) => (
          <div key={linkKey(l)}>
            <span>{label(l)}</span>
            <button type="button" className="link-btn" aria-label={`Disconnect ${label(l)}`} onClick={() => onCut(l)}>
              Disconnect
            </button>
          </div>
        ))}
        {links.length ? null : <span className="faint">{empty}</span>}
        {options.length ? <Select label={ask} value="" placeholder={ask} onChange={(v) => setSaid(onAdd(readKey(v)))} options={options.map((l) => ({ value: linkKey(l), label: label(l) }))} /> : null}
      </div>
    </div>
  );
  return (
    <>
      {list("Runs after", (step.after || []).map((e) => ({ ...e, to: id })), (l) => cap(nameOf(l.from, l.port)), "Nothing yet, so it won't run.", before, "Connect it after…")}
      {list("Then", out, (l) => `${way(l) ? `${way(l)}: ` : ""}${nameOf(l.to)}`, "The result", next, "Connect a step after it…")}
      {said ? <p className="err">{said}</p> : null}
    </>
  );
}

const BLOCK_MODES: WorkflowMode[] = ["flow", "single", "sequential", "parallel"];
/** What the pickers offer. "app" is saved as an agent step with an app's name (docs/AGENT_BUILDER.md "App steps"). */
type StepKind = WorkflowStepType | "app";
const kindOf = (s: WorkflowStep): StepKind => ((!s.type || s.type === "agent") && s.app !== undefined ? "app" : s.type || "agent");
const FIELD_TYPES = [
  { value: "string", label: "Text" },
  { value: "number", label: "Number" },
  { value: "integer", label: "Whole number" },
  { value: "boolean", label: "Yes or no" },
];
const STEP_TYPES: { value: StepKind; label: string; hint: string; icon: string; flow?: boolean }[] = [
  { value: "app", label: "App", hint: "One job in one app: read a sheet, update a database or CRM, send a message.", icon: "▦" },
  { value: "agent", label: "Agent", hint: "An agent does the work with its memory, tools and skills.", icon: "" },
  { value: "prompt", label: "Ask the model", hint: "Sorts, scores, extracts or writes from the data, once or for every row. No tools.", icon: "✎" },
  { value: "if", label: "If", hint: "Goes one way for yes, another for no: the whole run, or every row on its own.", icon: "?", flow: true },
  { value: "filter", label: "Filter", hint: "Keeps the rows that match, sorts them and limits how many go on.", icon: "≡" },
  { value: "switch", label: "Choose a path", hint: "Picks the one path that fits, such as billing, technical or sales.", icon: "⑂", flow: true },
  { value: "code", label: "Code", hint: "A few lines of Python over the data. No imports, files or network; 3 seconds at most.", icon: "{ }" },
  { value: "api", label: "HTTP API", hint: "Read public JSON or review a write before sending. Runs on the worker.", icon: "↗" },
  { value: "transform", label: "Transform", hint: "Pick a field, rename fields, or write a line per item. No agent.", icon: "⇄" },
  { value: "dedup", label: "Skip seen items", hint: "Lets through only items this workflow hasn't handled in an earlier successful run.", icon: "≠" },
  { value: "sub_workflow", label: "Run a workflow", hint: "Runs another of your workflows with this data and waits for its result.", icon: "↳" },
  { value: "merge", label: "Merge", hint: "Joins the outputs of several steps into one.", icon: "⋈" },
];

function defaultConfig(type: WorkflowStepType, earlier: { id: string }[]): WorkflowBlockConfig {
  if (type === "if") return { condition: { type: "contains", value: "" } };
  if (type === "switch") return { instruction: "", cases: [{ id: "c1", name: "Path 1", when: "" }, { id: "c2", name: "Path 2", when: "" }] };
  if (type === "code") return { code: "# input, prev and steps hold the data. The last line is the result.\nprev" };
  if (type === "api") return { method: "GET", url: "" };
  if (type === "transform") return { from: "previous", pick: "" };
  if (type === "dedup") return { from: "previous", path: "", key: "" };
  if (type === "merge") return { how: "concat", from: earlier.map((e) => e.id) };
  if (type === "sub_workflow") return { from: "previous", workflow_id: "" };
  if (type === "prompt") return { from: "previous", prompt: "", each: false };
  if (type === "filter") return { from: "previous", where: [], sort: "", order: "asc", limit: 50 };
  return {};
}

function BlockEditor({
  step,
  earlier,
  others,
  joins,
  onChange,
}: {
  joins?: boolean; // in a flow a merge joins what is connected to it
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
  if (step.type === "if") {
    const cond = cfg.condition || { type: "contains" as const, value: "" };
    return (
      <>
        <label className="wf-toggle">
          <input
            type="checkbox"
            checked={!!cfg.each}
            onChange={(e) => set(e.target.checked ? { each: true, condition: cond.type === "field" ? cond : { type: "field", path: "", op: "not_empty", value: "" } } : { each: undefined, path: undefined })}
          />
          Send every row its own way
        </label>
        <div className="wf-field">
          <span>Go to Yes when</span>
          {cfg.each ? (
            <div className="wf-adv-grid">
              <ConditionValue cond={cond} onChange={(condition) => set({ condition })} />
            </div>
          ) : (
            <ConditionFields cond={cond} onChange={(condition) => set({ condition })} />
          )}
          <span className="faint">
            {cfg.each ? "Checked on each row. Yes gets the rows it holds for, No gets the others, and a path without rows doesn't run." : "Checked against what the connected step hands on. The Yes and No paths get that same text."}
          </span>
        </div>
      </>
    );
  }
  if (step.type === "filter") {
    return (
      <>
        {from}
        <WhereRows where={cfg.where || []} onChange={(where) => set({ where })} />
        <div className="wf-adv-grid">
          <label className="wf-field">
            <span>Sort by field (optional)</span>
            <input value={cfg.sort || ""} placeholder="e.g. amount" onChange={(e) => set({ sort: e.target.value })} />
          </label>
          <div className="wf-field">
            <span>Order</span>
            <Select label="Order" value={cfg.order || "asc"} onChange={(v) => set({ order: v as "asc" | "desc" })} options={[{ value: "asc", label: "Smallest first" }, { value: "desc", label: "Largest first" }]} />
          </div>
          <label className="wf-field">
            <span>At most (empty: all)</span>
            <input type="number" min={0} max={1000} inputMode="numeric" value={cfg.limit || ""} onChange={(e) => set({ limit: Number(e.target.value) || 0 })} />
          </label>
        </div>
      </>
    );
  }
  if (step.type === "prompt") {
    return (
      <>
        {from}
        <label className="wf-field">
          <span>What to ask</span>
          <textarea rows={5} value={cfg.prompt || ""} placeholder="e.g. Score this lead 0-100 and say why" onChange={(e) => set({ prompt: e.target.value })} />
        </label>
        <label className="wf-toggle">
          <input type="checkbox" checked={!!cfg.each} onChange={(e) => set({ each: e.target.checked })} />
          Ask for every row (at most 50) and add the answer to it
        </label>
        <AnswerFields key={step.id} fields={cfg.fields || {}} onChange={(fields) => set({ fields })} />
      </>
    );
  }
  if (step.type === "switch") {
    const cases = cfg.cases || [];
    const edit = (i: number, patch: Partial<(typeof cases)[number]>) => set({ cases: cases.map((c, n) => (n === i ? { ...c, ...patch } : c)) });
    return (
      <>
        <label className="wf-field">
          <span>How to choose (optional)</span>
          <textarea rows={2} value={cfg.instruction || ""} placeholder="e.g. By what the customer needs" onChange={(e) => set({ instruction: e.target.value })} />
        </label>
        <div className="wf-field">
          <span>Paths</span>
          <div className="wf-links">
            {cases.map((c, i) => (
              <div key={c.id} className="wf-case">
                <input aria-label={`Path ${i + 1} name`} value={c.name} onChange={(e) => edit(i, { name: e.target.value })} />
                {cases.length > 2 ? (
                  <button type="button" className="link-btn" aria-label={`Remove path ${c.name}`} onClick={() => set({ cases: cases.filter((_, n) => n !== i) })}>
                    Remove
                  </button>
                ) : null}
                <textarea rows={2} aria-label={`When to take ${c.name}`} placeholder="When to take it, e.g. charges, invoices and refunds" value={c.when || ""} onChange={(e) => edit(i, { when: e.target.value })} />
              </div>
            ))}
            {cases.length < 8 ? (
              <button type="button" className="btn small secondary" onClick={() => set({ cases: [...cases, { id: newId(), name: `Path ${cases.length + 1}`, when: "" }] })}>
                + Add a path
              </button>
            ) : null}
          </div>
        </div>
      </>
    );
  }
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
  if (step.type === "api") {
    return <>
      <Select label="Method" value={cfg.method || "GET"} options={["GET","POST","PATCH"].map(value=>({value,label:value}))} onChange={method=>set({method})}/>
      <label className="wf-field">Public HTTPS endpoint<input value={cfg.url || ""} placeholder="https://example.com/items" onChange={e=>set({url:e.target.value})}/></label>
      <p className="faint">Use a connector for credentials. This step stores the response as JSON. Writes require approval.</p>
      {cfg.method && cfg.method !== "GET" && <>
        <label className="wf-field">JSON body<textarea value={cfg.body || ""} placeholder="Leave blank to use data from another step" onChange={e=>set({body:e.target.value})}/></label>
        {!cfg.body?.trim() && <>{from}<label className="wf-field">Source field (optional)<input value={cfg.pick||""} onChange={e=>set({pick:e.target.value})}/></label></>}
        <label><input type="checkbox" checked={!!cfg.batch} onChange={e=>set({batch:e.target.checked})}/> Send one request per keyed item after review</label>
        {cfg.method==="PATCH" && <label><input type="checkbox" checked={!!cfg.verify} onChange={e=>set({verify:e.target.checked})}/> Read back after each update</label>}
      </>}
    </>;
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
        {joins ? <p className="faint">Joins every step connected to it.</p> : null}
        <fieldset className="wf-field wf-checks" hidden={joins}>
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
function DeliverForm({ deliver, channels, onChange }: { deliver: WorkflowDeliver; channels: StepPlugins["channels"]; onChange: (d: WorkflowDeliver) => void }) {
  const picked = deliver.channels || [];
  // "Email" is the checkbox above it. A channel that was picked and later unlinked stays listed so it can be cleared.
  const linked = channels.filter((c) => c.id !== "email" && (c.linked || picked.includes(c.id)));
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
        {linked.map((c) => (
          <label key={c.id} className="wf-check">
            <input type="checkbox" checked={picked.includes(c.id)} onChange={() => onChange({ ...deliver, channels: picked.includes(c.id) ? picked.filter((x) => x !== c.id) : [...picked, c.id] })} />
            Message me on {c.name}
          </label>
        ))}
      </div>
      <p className="faint">
        <a href="/connectors">Link Slack, Teams, WhatsApp, Telegram and other channels</a> to message yourself there, or post to a shared channel below.
      </p>
      <label className="wf-field">
        <span>Post to a Slack channel: incoming-webhook URL{deliver.slack ? ` (saved: ${deliver.slack}; type a new one to replace it)` : ""}</span>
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
        <span>Post to a Teams channel: webhook URL{deliver.teams ? ` (saved: ${deliver.teams}; type a new one to replace it)` : ""}</span>
        <input
          value={deliver.teams_url ?? ""}
          placeholder={deliver.teams ? "Leave empty to keep the saved one" : "https://….webhook.office.com/… or a Teams Workflows address"}
          onChange={(e) => onChange({ ...deliver, teams_url: e.target.value })}
        />
      </label>
      {deliver.teams ? (
        <div>
          <button type="button" className="link-btn" onClick={() => onChange({ ...deliver, teams: "", teams_url: "" })}>
            Stop sending to Teams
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

/** "gmail__SEND_EMAIL" as "Gmail: send email". */
function toolWord(name: string): string {
  const [app, ...rest] = name.split(/__|:/);
  const words = (x: string) => x.replace(/[_-]+/g, " ").toLowerCase().trim();
  const first = words(app);
  return rest.length ? `${first[0]?.toUpperCase() || ""}${first.slice(1)}: ${words(rest.join(" "))}` : `${first[0]?.toUpperCase() || ""}${first.slice(1)}`;
}

function RunItem({
  run: initial,
  open,
  agentById,
  onToggle,
  onDecide,
}: {
  onDecide?: (approve: boolean, action?: string, reviewId?: string) => void;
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
  const apiStep = steps.find(s=>s.backend==="public_api" && s.status===(run.status==="failed"?"failed":"needs_approval"));
  const review = apiStep?.data?.review;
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
              <div className="wf-output">
                <ReadableText text={run.input} />
              </div>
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
          {run.status === "failed" && apiStep && !apiStep.sending ? (
            <button className="btn small" onClick={()=>onDecide?.(false,"retry")}>Resume from failed API step</button>
          ) : run.status === "waiting_approval" && review ? (
            <section className="wf-final">
              <strong>{review.method} {review.url}</strong>
              <pre style={{whiteSpace:"pre-wrap",overflowWrap:"anywhere"}}>{JSON.stringify(review.body,null,2)}</pre>
              <button className="btn small" onClick={()=>onDecide?.(true,"approve",review.token)}>Approve and send</button>
              <button className="btn small secondary" onClick={()=>onDecide?.(false,"reject",review.token)}>Decline request</button>
            </section>
          ) : run.status === "waiting_approval" ? (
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
          {open && full && full.output && steps.length > 1 && !live ? (
            <section className="wf-final" aria-label="Result">
              <strong>Result</strong>
              <ReadableText text={full.output} lines={14} />
            </section>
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
                      <a className="link-btn" href={chatHref({ conversation: s.session_id })}>
                        Open conversation
                      </a>
                    ) : null}
                  </div>
                  {s.used_tools && s.used_tools.length ? (
                    <div className="wf-tools">
                      {Array.from(new Set(s.used_tools)).slice(0, 8).map((t, i) => (
                        <span key={`${t}-${i}`} className="wf-tool">
                          {toolWord(t)}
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
                                <a className="link-btn wf-item-link" href={chatHref({ conversation: it.session_id })}>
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
                      <summary>What it found</summary>
                      <div className="wf-output">
                        <ReadableValue value={s.data} />
                      </div>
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


function PanelBox({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  return (
    <div className="wf-stepform" role="group" aria-label={title}>
      <div className="wf-stepform-head">
        <strong>{title}</strong>
        <button type="button" className="btn small secondary" onClick={onClose}>
          Done
        </button>
      </div>
      {children}
    </div>
  );
}

function AddStep({ mode, at, title, onPick, onClose }: { title?: string; mode: WorkflowMode; at: number; onPick: (t: StepKind) => void; onClose: () => void }) {
  const types = STEP_TYPES.filter((t) => t.value === "agent" || t.value === "app" || mode === "flow" || (!t.flow && BLOCK_MODES.includes(mode) && (t.value !== "merge" || (mode !== "parallel" && at > 0))));
  return (
    <PanelBox title={title || (mode === "parallel" ? "Add a branch" : mode === "supervisor" ? "Add a worker" : mode === "router" ? "Add a path" : "Add a step")} onClose={onClose}>
      <div className="wf-addlist">
        {types.map((t) => (
          <button key={t.value} type="button" onClick={() => onPick(t.value)}>
            <span className="wf-addicon">
              <WfIcon name={t.value} size={20} />
            </span>
            <span>
              <strong>{t.label}</strong>
              <span>{t.hint}</span>
            </span>
          </button>
        ))}
      </div>
    </PanelBox>
  );
}

/** What starts the workflow, in words, for a trigger that isn't saved yet (the server's schedule_label). */
function triggerLabel(t: WorkflowTrigger): string {
  if (t.type === "webhook") return "When the webhook is called";
  if (t.type === "mail") return `When mail arrives from ${t.sender || "a sender"}`;
  if (t.type === "meeting") return `${t.minutes || 15} minutes before each meeting`;
  if (t.type === "page") return `When ${t.url || "the page"} ${t.phrase ? `shows "${t.phrase}"` : "changes"}`;
  if (t.type !== "schedule") return "When you run it";
  const s = t.schedule;
  const at = s?.at || "09:00";
  if (s?.kind === "interval") {
    const m = s.every_minutes || 60;
    return m === 60 ? "Every hour" : m % 60 === 0 ? `Every ${m / 60} hours` : `Every ${m} minutes`;
  }
  if (s?.kind === "weekdays") return `Weekdays at ${at}`;
  if (s?.kind === "weekly") return `Every ${WEEKDAYS[s.weekday || 0]} at ${at}`;
  return `Every day at ${at}`;
}

const CHECKS: { value: string; label: string }[] = [
  { value: "contains", label: "Text contains…" },
  { value: "not_contains", label: "Text doesn't contain…" },
  { value: "field", label: "A JSON field…" },
  { value: "judge", label: "A quick model check" },
];

function ConditionFields({ cond, onChange }: { cond: StepCondition; onChange: (c: StepCondition) => void }) {
  return (
    <div className="wf-adv-grid">
      <div className="wf-field">
        <span>Check</span>
        <Select label="Check" value={cond.type} onChange={(v) => onChange({ type: v as StepCondition["type"], value: cond.value || "", path: cond.path, op: cond.op || "not_empty" })} options={CHECKS} />
      </div>
      <ConditionValue cond={cond} onChange={onChange} />
    </div>
  );
}

function ConditionValue({ cond, onChange }: { cond: StepCondition; onChange: (c: StepCondition) => void }) {
  if (cond.type !== "field")
    return (
      <label className="wf-field wf-adv-wide">
        <span>{cond.type === "judge" ? "Question" : "Text"}</span>
        <input
          placeholder={cond.type === "judge" ? "e.g. Did it find any overdue invoices?" : "text to look for"}
          value={cond.value || ""}
          onChange={(e) => onChange({ ...cond, value: e.target.value })}
        />
      </label>
    );
  return (
    <>
      <label className="wf-field">
        <span>Field</span>
        <input placeholder="e.g. overdue or totals.count" value={cond.path || ""} onChange={(e) => onChange({ ...cond, path: e.target.value })} />
      </label>
      <div className="wf-field">
        <span>Is</span>
        <Select
          label="Operator"
          value={cond.op || "not_empty"}
          onChange={(v) => onChange({ ...cond, op: v })}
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
          <input placeholder="e.g. 0" value={cond.value || ""} onChange={(e) => onChange({ ...cond, value: e.target.value })} />
        </label>
      )}
    </>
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
                  ...CHECKS,
                ]}
              />
            </div>
            {cond ? <ConditionValue cond={cond} onChange={(condition) => onChange({ condition })} /> : null}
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
        <SelectBox
          className="field"
          aria-label="Share with a team"
          value=""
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
        </SelectBox>
      )}
      {note ? <span className="faint">{note}</span> : null}
    </span>
  );
}
