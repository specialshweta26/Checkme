"use client";

import { useCallback, useEffect, useState } from "react";
import { AppShell } from "../components/AppShell";
import { apiConnectionsApi, getMe, loadWorkspace, type ApiConnection, type ApiConnectionBody, type Me, type WorkspaceAgent } from "../lib";

// Saved HTTP APIs that agents call with the http_request tool (docs/AGENT_BUILDER.md "API connections").

const EMPTY: ApiConnectionBody = { name: "", base_url: "https://", description: "", auth_header: "Authorization", auth_value: "", allowed_methods: ["GET"], agent_ids: [] };

export default function ApiConnectionsPage() {
  const [me, setMe] = useState<Me | null>(null);
  const [agents, setAgents] = useState<WorkspaceAgent[]>([]);
  const [rows, setRows] = useState<ApiConnection[] | null>(null);
  const [methods, setMethods] = useState<string[]>(["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"]);
  const [editing, setEditing] = useState<string>(""); // "" closed, "new", or an id
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try {
      const d = await apiConnectionsApi.list();
      setRows(d.connections);
      setMethods(d.methods);
    } catch (e: any) {
      setError(e.message);
    }
  }, []);

  useEffect(() => {
    getMe()
      .then((user) => {
        if (!user) window.location.replace("/login");
        else setMe(user);
      })
      .catch(() => window.location.replace("/login"));
    loadWorkspace()
      .then((w) => setAgents((w.agents || []).filter((a: WorkspaceAgent) => !a.archived)))
      .catch(() => undefined);
    refresh();
  }, [refresh]);

  return (
    <AppShell me={me} current="apis">
      <div className="page">
        <div className="tasks-page wf-page">
          <div className="page-hero">
            <div>
              <span className="eyebrow">Profile</span>
              <h1>API connections</h1>
              <p className="muted">
                Save an HTTP API once and your agents can call it with the <code>http_request</code> tool, in chat and in workflow steps. Reads run
                at once; anything that changes data asks you first.
              </p>
            </div>
            <div className="routines-hero-actions">
              <button className="btn" type="button" onClick={() => setEditing("new")} disabled={editing === "new"}>
                Add API
              </button>
            </div>
          </div>
          {error ? <p className="err">{error}</p> : null}
          {editing === "new" ? (
            <ApiForm
              initial={EMPTY}
              methods={methods}
              agents={agents}
              onCancel={() => setEditing("")}
              onSave={async (body) => {
                await apiConnectionsApi.create(body);
                setEditing("");
                await refresh();
              }}
            />
          ) : null}
          {rows === null ? (
            <p className="muted">Loading…</p>
          ) : rows.length === 0 && editing !== "new" ? (
            <div className="wf-section">
              <p className="muted">
                No APIs yet. Add one with its base URL (for example <code>https://api.example.com/v1</code>) and, if it needs a key, the header
                that carries it.
              </p>
            </div>
          ) : (
            rows.map((r) =>
              editing === r.id ? (
                <ApiForm
                  key={r.id}
                  initial={{ ...r, auth_value: "" }}
                  hasSecret={r.has_secret}
                  methods={methods}
                  agents={agents}
                  onCancel={() => setEditing("")}
                  onSave={async (body) => {
                    await apiConnectionsApi.update(r.id, body);
                    setEditing("");
                    await refresh();
                  }}
                />
              ) : (
                <ApiCard
                  key={r.id}
                  row={r}
                  agents={agents}
                  onEdit={() => setEditing(r.id)}
                  onDelete={async () => {
                    if (!window.confirm(`Delete the API connection “${r.name}”? Agents and workflow steps can no longer call it.`)) return;
                    try {
                      await apiConnectionsApi.remove(r.id);
                      await refresh();
                    } catch (e: any) {
                      setError(e.message);
                    }
                  }}
                />
              ),
            )
          )}
        </div>
      </div>
    </AppShell>
  );
}

function ApiCard({ row, agents, onEdit, onDelete }: { row: ApiConnection; agents: WorkspaceAgent[]; onEdit: () => void; onDelete: () => void }) {
  const [path, setPath] = useState("/");
  const [result, setResult] = useState<string>("");
  const [testing, setTesting] = useState(false);
  const who = row.agent_ids.length ? row.agent_ids.map((id) => agents.find((a) => a.id === id)?.name || "an agent").join(", ") : "Every agent";
  async function test() {
    setTesting(true);
    setResult("");
    try {
      const r = await apiConnectionsApi.test(row.id, path);
      setResult(r.error ? `Failed: ${r.error}` : `${r.status} ${r.ok ? "OK" : ""} · ${r.content_type || ""}\n${r.preview || ""}`);
    } catch (e: any) {
      setResult(`Failed: ${e.message}`);
    } finally {
      setTesting(false);
    }
  }
  return (
    <article className="wf-section">
      <div className="wf-card-head">
        <span>
          <strong>{row.name}</strong>
          <span className="faint">
            <code>{row.slug}</code> · {row.base_url}
          </span>
        </span>
        <span className="wf-stepform-actions">
          <button className="btn small secondary" type="button" onClick={onEdit}>
            Edit
          </button>
          <button className="btn small secondary" type="button" onClick={onDelete}>
            Delete
          </button>
        </span>
      </div>
      {row.description ? <p className="muted">{row.description}</p> : null}
      <p className="faint">
        Methods: {row.allowed_methods.join(", ")} · Auth: {row.has_secret ? `${row.auth_header} (saved, encrypted)` : "none"} · Used by: {who}
      </p>
      <div className="wf-run-row">
        <input aria-label="Path to test" value={path} onChange={(e) => setPath(e.target.value)} className="api-test-path" />
        <button className="btn small secondary" type="button" onClick={test} disabled={testing}>
          {testing ? "Testing…" : "Test with GET"}
        </button>
      </div>
      {result ? <pre className="wf-output api-test-out">{result}</pre> : null}
    </article>
  );
}

function ApiForm({
  initial,
  hasSecret,
  methods,
  agents,
  onSave,
  onCancel,
}: {
  initial: ApiConnectionBody;
  hasSecret?: boolean;
  methods: string[];
  agents: WorkspaceAgent[];
  onSave: (b: ApiConnectionBody) => Promise<void>;
  onCancel: () => void;
}) {
  const [f, setF] = useState<ApiConnectionBody>(initial);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const set = (p: Partial<ApiConnectionBody>) => setF((x) => ({ ...x, ...p }));
  const toggle = (list: string[] | undefined, v: string) => ((list || []).includes(v) ? (list || []).filter((x) => x !== v) : [...(list || []), v]);
  async function save() {
    setSaving(true);
    setError("");
    try {
      const body: ApiConnectionBody = { ...f };
      if (!body.auth_value) delete body.auth_value; // keep the saved value
      await onSave(body);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  }
  return (
    <section className="wf-section" aria-label="API connection">
      <div className="wf-form-grid">
        <label className="wf-field">
          <span>Name</span>
          <input value={f.name || ""} onChange={(e) => set({ name: e.target.value })} placeholder="e.g. Shop orders API" />
        </label>
        <label className="wf-field">
          <span>Base URL (requests stay under it)</span>
          <input value={f.base_url || ""} onChange={(e) => set({ base_url: e.target.value })} placeholder="https://api.example.com/v1" />
        </label>
      </div>
      <label className="wf-field">
        <span>What it's for (agents read this to pick it)</span>
        <input value={f.description || ""} onChange={(e) => set({ description: e.target.value })} placeholder="e.g. Orders and stock levels; GET /orders?status=open" />
      </label>
      <div className="wf-form-grid">
        <label className="wf-field">
          <span>Auth header</span>
          <input value={f.auth_header || ""} onChange={(e) => set({ auth_header: e.target.value })} placeholder="Authorization or X-Api-Key" />
        </label>
        <label className="wf-field">
          <span>{hasSecret ? "Auth value (saved; type to replace)" : "Auth value (stored encrypted)"}</span>
          <input type="password" autoComplete="off" value={f.auth_value || ""} onChange={(e) => set({ auth_value: e.target.value })} placeholder={hasSecret ? "••••••••" : "e.g. Bearer sk-…"} />
        </label>
      </div>
      <div className="wf-field">
        <span>Methods agents may use (anything but GET and HEAD asks you first)</span>
        <div className="wf-checks">
          {methods.map((m) => (
            <label key={m} className="wf-check">
              <input type="checkbox" checked={(f.allowed_methods || []).includes(m)} onChange={() => set({ allowed_methods: toggle(f.allowed_methods, m) })} />
              {m}
            </label>
          ))}
        </div>
      </div>
      <div className="wf-field">
        <span>Agents that may use it (none ticked means every agent)</span>
        <div className="wf-checks">
          {agents.map((a) => (
            <label key={a.id} className="wf-check">
              <input type="checkbox" checked={(f.agent_ids || []).includes(a.id)} onChange={() => set({ agent_ids: toggle(f.agent_ids, a.id) })} />
              {a.name}
            </label>
          ))}
        </div>
      </div>
      {error ? <p className="err">{error}</p> : null}
      <div className="wf-run-row">
        <button className="btn" type="button" onClick={save} disabled={saving}>
          {saving ? "Saving…" : "Save"}
        </button>
        <button className="btn secondary" type="button" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </section>
  );
}
