"use client";

import { useCallback, useEffect, useState } from "react";
import { AppShell } from "../components/AppShell";
import { apiError, getMe, type Me } from "../lib";
import { Brain } from "./Brain";
import { MemorySetup } from "./MemorySetup";
import { SharedMemory } from "./SharedMemory";
import { PageHead } from "../components/PageHead";
import { SelectBox } from "../components/SelectBox";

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
          <PageHead
            page="knowledge"
            lead={<>Choose where your agents&apos; memory is kept, and which company documents they can search. Both can use{" "}<a href="https://github.com/specialshweta26/Wiki_memory" target="_blank" rel="noreferrer">Memoryx</a>.</>}
          >
            <button className="btn" type="button" onClick={() => setEditing("new")} disabled={editing === "new"}>
                Link documents
              </button>
          </PageHead>
          {error ? <p className="err">{error}</p> : null}
          {rows !== null ? <MemorySetup knowledge={rows} teams={teams} onChange={refresh} /> : null}
          <h2 className="kb-h2">Company documents</h2>
          <p className="faint kb-lead">Memoryx projects your agents can search. The one you connect for memory is listed here too.</p>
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
                No documents linked yet. <strong>Link documents</strong> is for a team, or for a project you only want to search. For memory, use the
                setup above.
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
          <SelectBox aria-label="Team" value={f.team_id || ""} onChange={(e) => set({ team_id: e.target.value })}>
            <option value="">Only me</option>
            {teams.map((t) => (
              <option key={t.id} value={t.id}>
                Team: {t.name} (every member&apos;s agents)
              </option>
            ))}
          </SelectBox>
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
