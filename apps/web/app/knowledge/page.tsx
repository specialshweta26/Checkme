"use client";

import { useCallback, useEffect, useState } from "react";
import { AppShell } from "../components/AppShell";
import { apiError, getMe, type Me } from "../lib";
import { Brain } from "./Brain";
import { SharedMemory } from "./SharedMemory";

// Organisation knowledge from a linked Memoryx project (docs/ORG_KNOWLEDGE.md). Agents search it with org_knowledge.

type KB = {
  id: string;
  name: string;
  description: string;
  base_url: string;
  project_id: string;
  team_id: string | null;
  team_name: string;
  enabled: boolean;
  has_key: boolean;
  last_ok_at: string | null;
  last_error: string;
  can_manage: boolean;
};
type Body = { name?: string; description?: string; base_url?: string; project_id?: string; api_key?: string; team_id?: string; enabled?: boolean };
type Hit = { source: string; passages: { title: string; path: string; snippet: string }[]; wiki: { title: string; path: string; summary: string }[]; facts: { fact: string; date: string; sources: string[] }[]; team_notes?: { text: string }[]; company_facts?: { text: string }[]; errors: string[] };

async function call<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const res = await fetch(`/api/knowledge-bases${path}`, {
    method,
    credentials: "include",
    cache: "no-store",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "Something went wrong"));
  return data as T;
}

const EMPTY: Body = { name: "", description: "", base_url: "https://", project_id: "", api_key: "", team_id: "" };

export default function KnowledgePage() {
  const [me, setMe] = useState<Me | null>(null);
  const [rows, setRows] = useState<KB[] | null>(null);
  const [teams, setTeams] = useState<{ id: string; name: string }[]>([]);
  const [editing, setEditing] = useState("");
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try {
      const d = await call<{ knowledge_bases: KB[]; teams: { id: string; name: string }[] }>("");
      setRows(d.knowledge_bases);
      setTeams(d.teams);
    } catch (e: any) {
      setError(e.message);
    }
  }, []);

  useEffect(() => {
    getMe()
      .then((u) => (u ? setMe(u) : window.location.replace("/login")))
      .catch(() => window.location.replace("/login"));
    refresh();
  }, [refresh]);

  return (
    <AppShell me={me} current="knowledge">
      <div className="page">
        <div className="tasks-page wf-page">
          <div className="page-hero">
            <div>
              <span className="eyebrow">Profile</span>
              <h1>Memory and knowledge</h1>
              <p className="muted">
                Choose where your agents&apos; memory is kept, and link a{" "}
                <a href="https://github.com/specialshweta26/Wiki_memory" target="_blank" rel="noreferrer">Memoryx</a> project so they can search your
                company&apos;s documents, wiki and knowledge graph with the <code>org_knowledge</code> tool, citing the file and page. A team&apos;s
                knowledge base is searched by every member&apos;s agents. Memoryx must be on a public https address that Lumio&apos;s server can reach (not
                localhost).
              </p>
            </div>
            <div className="routines-hero-actions">
              <button className="btn" type="button" onClick={() => setEditing("new")} disabled={editing === "new"}>
                Link a knowledge base
              </button>
            </div>
          </div>
          {error ? <p className="err">{error}</p> : null}
          {rows !== null ? <MemoryProviders knowledge={rows} /> : null}
          <h2 className="kb-h2">Knowledge bases</h2>
          {editing === "new" ? (
            <KBForm
              initial={EMPTY}
              teams={teams}
              creating
              onCancel={() => setEditing("")}
              onSave={async (b) => {
                const out = await call<KB & { test?: { ok: boolean; error?: string } }>("", "POST", b);
                setEditing("");
                if (out.test && !out.test.ok) setError(`Linked, but the check failed: ${out.test.error}`);
                await refresh();
              }}
            />
          ) : null}
          {rows === null ? (
            <p className="muted">Loading…</p>
          ) : rows.length === 0 && editing !== "new" ? (
            <div className="wf-section">
              <p className="muted">
                Nothing linked yet. In Memoryx, open <strong>Projects</strong> and copy the project id (<code>ws_…</code>), then create a{" "}
                <strong>service key</strong> with Read knowledge, Read memory and Write memory under Settings → API + MCP.
              </p>
            </div>
          ) : (
            rows.map((r) =>
              editing === r.id ? (
                <KBForm
                  key={r.id}
                  initial={{ name: r.name, description: r.description, base_url: r.base_url, project_id: r.project_id, api_key: "" }}
                  teams={teams}
                  onCancel={() => setEditing("")}
                  onSave={async (b) => {
                    await call(`/${r.id}`, "PATCH", b);
                    setEditing("");
                    await refresh();
                  }}
                />
              ) : (
                <KBCard
                  key={r.id}
                  row={r}
                  onEdit={() => setEditing(r.id)}
                  onToggle={async () => {
                    await call(`/${r.id}`, "PATCH", { enabled: !r.enabled }).catch((e) => setError(e.message));
                    await refresh();
                  }}
                  onDelete={async () => {
                    if (!window.confirm(`Unlink “${r.name}”? Agents stop searching it. Nothing in Memoryx is deleted.`)) return;
                    await call(`/${r.id}`, "DELETE").catch((e) => setError(e.message));
                    await refresh();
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

function KBCard({ row, onEdit, onToggle, onDelete }: { row: KB; onEdit: () => void; onToggle: () => void; onDelete: () => void }) {
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [hit, setHit] = useState<Hit | null>(null);
  const [brain, setBrain] = useState(false);
  const [shared, setShared] = useState(false);
  async function check() {
    setBusy(true);
    setMsg("");
    try {
      const r = await call<{ ok: boolean; project?: string; error?: string }>(`/${row.id}/test`, "POST");
      setMsg(r.ok ? `Connected to “${r.project}”.` : `Failed: ${r.error}`);
    } catch (e: any) {
      setMsg(`Failed: ${e.message}`);
    } finally {
      setBusy(false);
    }
  }
  async function search() {
    if (!q.trim()) return;
    setBusy(true);
    setMsg("");
    setHit(null);
    try {
      setHit(await call<Hit>(`/${row.id}/search`, "POST", { query: q }));
    } catch (e: any) {
      setMsg(`Failed: ${e.message}`);
    } finally {
      setBusy(false);
    }
  }
  const nothing = hit && !hit.passages.length && !hit.wiki.length && !hit.facts.length && !hit.team_notes?.length && !hit.company_facts?.length;
  return (
    <article className="wf-section">
      <div className="wf-card-head">
        <span>
          <strong>{row.name}</strong>
          <span className="faint">
            {row.team_id ? `Team: ${row.team_name || "team"}` : "Only you"} · {row.base_url} · <code>{row.project_id}</code>
          </span>
        </span>
        {row.can_manage ? (
          <span className="wf-stepform-actions">
            <button className="btn small secondary" type="button" onClick={onToggle}>
              {row.enabled ? "Turn off" : "Turn on"}
            </button>
            <button className="btn small secondary" type="button" onClick={onEdit}>
              Edit
            </button>
            <button className="btn small secondary" type="button" onClick={onDelete}>
              Unlink
            </button>
          </span>
        ) : null}
      </div>
      {row.description ? <p className="muted">{row.description}</p> : null}
      <p className="faint">
        {row.enabled ? "Agents search it" : "Off: agents don't search it"} · Key: {row.has_key ? "saved, encrypted" : "missing"}
        {row.last_ok_at ? ` · Last worked ${new Date(row.last_ok_at).toLocaleString()}` : ""}
      </p>
      {row.last_error ? <p className="err">Last problem: {row.last_error}</p> : null}
      <div className="wf-run-row kb-search">
        <input aria-label="Question to try" placeholder="Try a question, e.g. parental leave policy" value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === "Enter" && search()} className="api-test-path" />
        <button className="btn small secondary" type="button" onClick={search} disabled={busy || !q.trim()}>
          Search
        </button>
        <button className="btn small secondary" type="button" onClick={check} disabled={busy}>
          {busy ? "Checking…" : "Check connection"}
        </button>
        <button className="btn small" type="button" onClick={() => setBrain((b) => !b)} aria-expanded={brain}>
          {brain ? "Hide brain" : "Open brain"}
        </button>
        <button className="btn small secondary" type="button" onClick={() => setShared((s) => !s)} aria-expanded={shared}>
          {shared ? "Hide shared memory" : "Shared memory"}
        </button>
      </div>
      {brain ? <Brain kbId={row.id} kbName={row.name} onClose={() => setBrain(false)} /> : null}
      {shared ? <SharedMemory kbId={row.id} /> : null}
      {msg ? <p className={msg.startsWith("Failed") ? "err" : "muted"}>{msg}</p> : null}
      {nothing ? <p className="muted">Nothing matched in this knowledge base.</p> : null}
      {hit && !nothing ? (
        <div className="kb-results">
          {(hit.team_notes || []).map((n, i) => (
            <p key={`t${i}`}>
              <strong>Team note</strong> {n.text}
            </p>
          ))}
          {(hit.company_facts || []).map((n, i) => (
            <p key={`c${i}`}>
              <strong>Company fact</strong> {n.text}
            </p>
          ))}
          {hit.passages.map((p, i) => (
            <p key={`p${i}`}>
              <strong>{p.title || p.path}</strong> <span className="faint">{p.path}</span>
              <br />
              {p.snippet}
            </p>
          ))}
          {hit.facts.map((f, i) => (
            <p key={`f${i}`}>
              {f.fact} {f.sources.length ? <span className="faint">[{f.sources.join("; ")}]</span> : null}
            </p>
          ))}
          {hit.wiki.map((w, i) => (
            <p key={`w${i}`}>
              <strong>Wiki: {w.title}</strong> <span className="faint">{w.path}</span>
              <br />
              {w.summary}
            </p>
          ))}
          {hit.errors.length ? <p className="faint">Partly unavailable: {hit.errors.join("; ")}</p> : null}
        </div>
      ) : null}
    </article>
  );
}

function KBForm({ initial, teams, creating, onSave, onCancel }: { initial: Body; teams: { id: string; name: string }[]; creating?: boolean; onSave: (b: Body) => Promise<void>; onCancel: () => void }) {
  const [f, setF] = useState<Body>(initial);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const set = (p: Partial<Body>) => setF((x) => ({ ...x, ...p }));
  async function save() {
    setSaving(true);
    setError("");
    try {
      const body: Body = { ...f };
      if (!body.api_key) delete body.api_key;
      if (!creating || !body.team_id) delete body.team_id;
      await onSave(body);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  }
  return (
    <section className="wf-section" aria-label="Knowledge base">
      <div className="wf-form-grid">
        <label className="wf-field">
          <span>Name</span>
          <input value={f.name || ""} onChange={(e) => set({ name: e.target.value })} placeholder="e.g. Company handbook" />
        </label>
        <label className="wf-field">
          <span>Memoryx address</span>
          <input value={f.base_url || ""} onChange={(e) => set({ base_url: e.target.value })} placeholder="https://memoryx.onrender.com" />
        </label>
      </div>
      <div className="wf-form-grid">
        <label className="wf-field">
          <span>Project id</span>
          <input value={f.project_id || ""} onChange={(e) => set({ project_id: e.target.value })} placeholder="ws_…" />
        </label>
        <label className="wf-field">
          <span>{creating ? "Service key (stored encrypted)" : "Service key (saved; type to replace)"}</span>
          <input type="password" autoComplete="off" value={f.api_key || ""} onChange={(e) => set({ api_key: e.target.value })} placeholder={creating ? "lwk_…" : "••••••••"} />
        </label>
      </div>
      <label className="wf-field">
        <span>What's in it (agents read this to pick it)</span>
        <input value={f.description || ""} onChange={(e) => set({ description: e.target.value })} placeholder="e.g. HR policies, IT SOPs and the support help center" />
      </label>
      {creating && teams.length ? (
        <label className="wf-field">
          <span>Who uses it</span>
          <select value={f.team_id || ""} onChange={(e) => set({ team_id: e.target.value })}>
            <option value="">Only me</option>
            {teams.map((t) => (
              <option key={t.id} value={t.id}>
                Team: {t.name} (every member&apos;s agents)
              </option>
            ))}
          </select>
        </label>
      ) : null}
      {error ? <p className="err">{error}</p> : null}
      <div className="wf-run-row">
        <button className="btn" type="button" onClick={save} disabled={saving}>
          {saving ? "Saving…" : creating ? "Link and check" : "Save"}
        </button>
        <button className="btn secondary" type="button" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </section>
  );
}

type Providers = { default: string; agents: Record<string, string>; agent_list: { id: string; name: string }[]; options: { id: string; name: string; enabled: boolean }[] };

async function providersCall(method = "GET", body?: unknown): Promise<Providers> {
  const res = await fetch("/api/memory-providers", {
    method,
    credentials: "include",
    cache: "no-store",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "Couldn't save the memory provider"));
  return data as Providers;
}

// Where each agent's memory is kept (docs/ORG_KNOWLEDGE.md "Memory provider"). Lumio's own memory is always kept too.
function MemoryProviders({ knowledge }: { knowledge: KB[] }) {
  const [p, setP] = useState<Providers | null>(null);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState("");
  const load = useCallback(() => {
    providersCall()
      .then(setP)
      .catch((e) => setError(e.message));
  }, []);
  useEffect(load, [load, knowledge.length]);
  async function save(body: unknown, what: string) {
    setError("");
    setSaved("");
    try {
      const out = await providersCall("PUT", body);
      setP((x) => (x ? { ...x, ...out } : x));
      setSaved(what);
    } catch (e: any) {
      setError(e.message);
    }
  }
  if (!p) return error ? <p className="err">{error}</p> : null;
  const name = (v: string) => (v === "lumio" || !v ? "Lumio (built-in)" : p.options.find((o) => o.id === v)?.name || "Lumio (built-in)");
  const usable = p.options.filter((o) => o.enabled);
  return (
    <section className="wf-section" aria-label="Memory provider">
      <div className="wf-card-head">
        <span>
          <strong>Memory provider</strong>
          <span className="faint">Where your agents save and recall what they learn about you</span>
        </span>
      </div>
      <div className="kb-providers">
        <div className={`kb-provider ${p.default === "lumio" ? "on" : ""}`}>
          <strong>Lumio (built-in)</strong>
          <span className="faint">Always on. People, facts and past chats, kept in Lumio. It is the fallback whenever another provider is slow or off.</span>
        </div>
        <div className={`kb-provider ${p.default !== "lumio" ? "on" : ""}`}>
          <strong>Memoryx</strong>
          <span className="faint">
            Also keeps your saved memories, meeting notes, summaries of past work and finished conversations in a Memoryx project, and recalls them
            before every reply. What you say is just for one agent is left out of the conversations. Admins of that Memoryx organisation can see them
            under Agent activity.
          </span>
          {usable.length ? null : <span className="faint">Link a knowledge base below first.</span>}
        </div>
      </div>
      <label className="wf-field">
        <span>Default for all agents</span>
        <select value={p.default} onChange={(e) => save({ default: e.target.value }, "Default saved.")}>
          <option value="lumio">Lumio only</option>
          {usable.map((o) => (
            <option key={o.id} value={o.id}>
              Lumio + Memoryx: {o.name}
            </option>
          ))}
        </select>
      </label>
      {p.agent_list.length ? (
        <div className="kb-agent-table" role="table" aria-label="Memory provider per agent">
          {p.agent_list.map((a) => (
            <label key={a.id} className="kb-agent-row" role="row">
              <span role="cell">{a.name}</span>
              <select role="cell" value={p.agents[a.id] || ""} onChange={(e) => save({ agents: { [a.id]: e.target.value } }, `${a.name} saved.`)}>
                <option value="">Use the default ({name(p.default)})</option>
                <option value="lumio">Lumio only</option>
                {usable.map((o) => (
                  <option key={o.id} value={o.id}>
                    Lumio + Memoryx: {o.name}
                  </option>
                ))}
              </select>
            </label>
          ))}
        </div>
      ) : null}
      {error ? <p className="err">{error}</p> : null}
      {saved ? <p className="muted">{saved}</p> : null}
      <p className="faint">
        Memoryx keeps each person&apos;s memories apart by their Lumio account, so use a Memoryx <strong>service key</strong> with Write memory access.
        An agent&apos;s own notes are kept apart from your other agents there too; with a personal key they stay in Lumio. Deleting your Lumio account also erases your memories there.
      </p>
    </section>
  );
}
