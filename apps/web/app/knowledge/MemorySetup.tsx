"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { apiError, isLumioDesktop } from "../lib";
import { SelectBox } from "../components/SelectBox";

// Where each agent's memory is kept (docs/ORG_KNOWLEDGE.md "Memory provider"). Lumio's own memory is always kept too.

type Link = { id: string; name: string; base_url: string; enabled: boolean; last_error: string };
type Choices = { default: string; agents: Record<string, string> };
type Providers = Choices & { agent_list: { id: string; name: string }[]; options: { id: string; name: string; team_name: string; enabled: boolean }[]; memoryx_url: string };
type Team = { id: string; name: string };
type Project = { id: string; name: string };
type Connected = Choices & { projects?: undefined; connected: string; team: boolean; personal_key: boolean; documents: boolean };

async function api<T>(path = "", method = "GET", body?: unknown): Promise<T> {
  const res = await fetch(`/api/memory-providers${path}`, {
    method,
    credentials: "include",
    cache: "no-store",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "Couldn't save the memory setting"));
  return data as T;
}

export function MemorySetup({ knowledge, teams, onChange }: { knowledge: Link[]; teams: Team[]; onChange: () => Promise<void> }) {
  const [p, setP] = useState<Providers | null>(null);
  const [open, setOpen] = useState(false);
  const [fresh, setFresh] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState("");
  const [waiting, setWaiting] = useState(""); // a sign-in to Memoryx that isn't finished
  const load = useCallback(async () => {
    try {
      setP(await api<Providers>());
    } catch (e: any) {
      setError(e.message);
    }
  }, []);
  useEffect(() => {
    load();
  }, [load, knowledge]);

  const connected = useCallback(
    async (out: Connected) => {
      setP((x) => (x ? { ...x, default: out.default, agents: out.agents } : x));
      setOpen(false);
      setError("");
      setSaved(
        out.team
          ? "Connected for the team. Members' agents now read its team notes and company facts. Nobody's own memory was moved; each member can turn that on here."
          : [
              "Memory is on. Lumio is copying what it already knows; this can take a few minutes.",
              out.personal_key ? "This is a personal key, so notes meant for one agent stay in Lumio." : "",
              out.documents ? "" : "The key can't read documents (Read knowledge), so agents can't search this project's documents.",
            ]
              .filter(Boolean)
              .join(" "),
      );
      await onChange();
    },
    [onChange],
  );

  // Back from Memoryx's sign-in page: the address says which sign-in this was.
  useEffect(() => {
    const attempt = new URLSearchParams(window.location.search).get("memoryx");
    if (!attempt) return;
    window.history.replaceState(null, "", window.location.pathname);
    setWaiting(attempt);
  }, []);

  // The desktop app signs in in the normal browser, so this page asks until it is done.
  useEffect(() => {
    if (!waiting) return;
    let stop = false;
    const until = Date.now() + 15 * 60_000;
    async function ask() {
      const out = await api<Partial<Connected> & { error?: string }>(`/sign-in/${encodeURIComponent(waiting)}`).catch(() => null);
      if (stop) return;
      if (out?.error || Date.now() > until) {
        setWaiting("");
        setError(out?.error || "The sign-in wasn't finished. Start it again.");
      } else if (out?.connected) {
        setWaiting("");
        await connected(out as Connected);
      } else timer = window.setTimeout(ask, 2500);
    }
    let timer = window.setTimeout(ask, 0);
    return () => {
      stop = true;
      window.clearTimeout(timer);
    };
  }, [waiting, connected]);

  async function save(body: unknown, what: string) {
    setBusy(true);
    setError("");
    setSaved("");
    try {
      const out = await api<Choices>("", "PUT", body);
      setP((x) => (x ? { ...x, ...out } : x));
      setSaved(what);
      setOpen(false);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  if (!p) return error ? <p className="err">{error}</p> : null;
  const on = p.default !== "lumio";
  const current = knowledge.find((k) => k.id === p.default);
  const usable = p.options.filter((o) => o.enabled);
  const others = usable.filter((o) => o.id !== p.default);
  const defaultName = on ? `Lumio + Memoryx: ${current?.name || "Memoryx"}` : "Lumio only";
  const showForm = fresh || !others.length;
  const fromTeam = others.find((o) => o.team_name);
  const label = (o: { name: string; team_name: string }) => (o.team_name ? `${o.name} (team ${o.team_name})` : o.name);

  function openSetup() {
    setFresh(false);
    setError("");
    setSaved("");
    setOpen(true);
  }

  return (
    <section className="wf-section kb-setup" aria-label="Memory">
      <div className="wf-card-head">
        <span>
          <strong>Memory</strong>
          <span className="faint">Where your agents save and recall what they learn about you</span>
        </span>
      </div>
      <div className="kb-providers" role="group" aria-label="Where memory is kept">
        <button
          type="button"
          className={`kb-provider ${!on && !open ? "on" : ""}`}
          aria-pressed={!on}
          disabled={busy}
          onClick={() => {
            if (on) save({ default: "lumio" }, "New memories now stay in Lumio. What was already copied stays in Memoryx.");
            else setOpen(false);
          }}
        >
          <strong>Lumio only</strong>
          <span className="faint">Built in, nothing to set up. People, facts and past chats stay in Lumio.</span>
        </button>
        <button type="button" className={`kb-provider ${on || open ? "on" : ""}`} aria-pressed={on} aria-expanded={open} disabled={busy} onClick={() => (on || open ? undefined : openSetup())}>
          <strong>Lumio + Memoryx</strong>
          <span className="faint">Also keeps a long-term copy in Memoryx and recalls it before replies. You sign in to your Memoryx account, or use your team&apos;s.</span>
        </button>
      </div>

      {on && !open ? (
        <div className="wf-run-row">
          <span>
            <strong>On</strong> · {current?.name || "Memoryx"} {current ? <span className="faint">{current.base_url}</span> : null}
          </span>
          <button className="btn small secondary" type="button" onClick={openSetup}>
            Change project or account
          </button>
          <a className="btn small secondary" href="/memory">
            See what is saved
          </a>
        </div>
      ) : null}
      {!on && !open && fromTeam ? (
        <div className="wf-run-row">
          <span>
            Team <strong>{fromTeam.team_name}</strong> has Memoryx connected. Your agents already read its team notes and company facts. Your own memory
            stays in Lumio unless you turn this on.
          </span>
          <button className="btn small secondary" type="button" onClick={openSetup}>
            Keep my memory there too
          </button>
        </div>
      ) : null}
      {on && !open && current && !current.enabled ? <p className="err">This project is turned off below, so your agents use Lumio only for now.</p> : null}
      {on && !open && current?.last_error ? <p className="err">Last problem: {current.last_error}</p> : null}

      {open && !showForm ? <UseLinked options={others.map((o) => ({ id: o.id, name: label(o) }))} busy={busy} onUse={(id, name) => save({ default: id }, `Memory is on, in ${name}.`)} onNew={() => setFresh(true)} onCancel={() => setOpen(false)} /> : null}
      {waiting ? (
        <div className="wf-run-row" role="status">
          <span>Waiting for you to sign in to Memoryx and choose Allow…</span>
          <button className="btn small secondary" type="button" onClick={() => setWaiting("")}>
            Stop waiting
          </button>
        </div>
      ) : null}
      {open && showForm && !waiting ? (
        <ConnectForm
          teams={teams}
          address={current?.base_url || knowledge[0]?.base_url || p.memoryx_url}
          onCancel={() => setOpen(false)}
          onDone={connected}
          onSignIn={(attempt) => {
            setError("");
            setSaved("");
            setWaiting(attempt);
          }}
        />
      ) : null}

      {error ? <p className="err" role="alert">{error}</p> : null}
      {saved ? <p className="muted" role="status">{saved}</p> : null}

      {usable.length && p.agent_list.length ? (
        <details>
          <summary>Choose differently for one agent</summary>
          <div className="kb-agent-table" role="table" aria-label="Memory for each agent">
            {p.agent_list.map((a) => (
              <label key={a.id} className="kb-agent-row" role="row">
                <span role="cell">{a.name}</span>
                <SelectBox aria-label={`Memory for ${a.name}`} value={p.agents[a.id] || ""} onChange={(e) => save({ agents: { [a.id]: e.target.value } }, `${a.name} saved.`)}>
                  <option value="">Same as above ({defaultName})</option>
                  <option value="lumio">Lumio only</option>
                  {usable.map((o) => (
                    <option key={o.id} value={o.id}>
                      Lumio + Memoryx: {label(o)}
                    </option>
                  ))}
                </SelectBox>
              </label>
            ))}
          </div>
        </details>
      ) : null}
    </section>
  );
}

function WhatIsSent() {
  return (
    <p className="faint">
      Turning this on copies your saved memories, meeting notes and summaries of past work to Memoryx, and then each finished chat. Admins of that
      Memoryx organisation can read them. Chats where you said something is just for one agent are left out.
    </p>
  );
}

function UseLinked({ options, busy, onUse, onNew, onCancel }: { options: Project[]; busy: boolean; onUse: (id: string, name: string) => void; onNew: () => void; onCancel: () => void }) {
  const [id, setId] = useState(options[0].id);
  const chosen = options.find((o) => o.id === id) || options[0];
  return (
    <div className="kb-connect">
      <label className="wf-field">
        <span>Project already linked</span>
        <SelectBox aria-label="Project already linked" value={chosen.id} onChange={(e) => setId(e.target.value)}>
          {options.map((o) => (
            <option key={o.id} value={o.id}>
              {o.name}
            </option>
          ))}
        </SelectBox>
      </label>
      <WhatIsSent />
      <div className="wf-run-row">
        <button className="btn" type="button" disabled={busy} onClick={() => onUse(chosen.id, chosen.name)}>
          {busy ? "Turning on…" : "Turn on"}
        </button>
        <button className="btn secondary" type="button" onClick={onNew}>
          Connect another project
        </button>
        <button className="btn secondary" type="button" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </div>
  );
}

function ConnectForm({ address, teams, onDone, onSignIn, onCancel }: { address: string; teams: Team[]; onDone: (out: Connected) => Promise<void>; onSignIn: (attempt: string) => void; onCancel: () => void }) {
  const [byKey, setByKey] = useState(false);
  const [url, setUrl] = useState(address);
  const [key, setKey] = useState("");
  const [projects, setProjects] = useState<Project[]>([]);
  const [project, setProject] = useState("");
  const [team, setTeam] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // Another address or key may open other projects: ask again.
  const forget = () => {
    setProjects([]);
    setProject("");
  };
  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const typed = url.trim();
      const base_url = typed && !typed.includes("://") ? `https://${typed}` : typed;
      if (!byKey) {
        const go = await api<{ url: string; attempt: string }>("/sign-in", "POST", { base_url, ...(team ? { team_id: team } : {}) });
        if (isLumioDesktop()) onSignIn(go.attempt); // the app opens other sites in the normal browser and stays here
        window.location.href = go.url;
        return;
      }
      const out = await api<Connected | { projects: Project[] }>("/connect", "POST", { base_url, api_key: key.trim(), ...(project ? { project_id: project } : {}), ...(team ? { team_id: team } : {}) });
      if (out.projects) {
        setProjects(out.projects);
        setProject(out.projects[0].id);
      } else await onDone(out as Connected);
    } catch (err: any) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <form className="kb-connect" onSubmit={submit} aria-label="Connect Memoryx">
      {teams.length ? (
        <label className="wf-field">
          <span>Who is it for</span>
          <SelectBox aria-label="Who is it for" value={team} onChange={(e) => setTeam(e.target.value)}>
            <option value="">Only me: my own long-term memory</option>
            {teams.map((t) => (
              <option key={t.id} value={t.id}>
                Team {t.name}: shared notes and company facts
              </option>
            ))}
          </SelectBox>
        </label>
      ) : null}
      <div className="wf-form-grid">
        <label className="wf-field">
          <span>Memoryx address</span>
          <input
            value={url}
            onChange={(e) => {
              setUrl(e.target.value);
              forget();
            }}
            placeholder="https://memoryx.onrender.com"
            inputMode="url"
            autoComplete="off"
            required
          />
        </label>
        {byKey ? <label className="wf-field">
          <span>Service key (stored encrypted)</span>
          <input
            type="password"
            value={key}
            onChange={(e) => {
              setKey(e.target.value);
              forget();
            }}
            placeholder="lwk_…"
            autoComplete="off"
            required
          />
        </label> : null}
      </div>
      {byKey ? (
        <p className="faint">
          In Memoryx: Settings → API + MCP → Manage keys → <strong>Service key</strong>, with Read memory, Write memory and Read knowledge.
        </p>
      ) : (
        <p className="faint">You sign in on Memoryx&apos;s own page and pick the project Lumio may use. You can disconnect it there or here at any time.</p>
      )}
      {projects.length ? (
        <label className="wf-field">
          <span>This key opens {projects.length} projects. Keep memory in</span>
          <SelectBox aria-label="Project for memory" value={project} onChange={(e) => setProject(e.target.value)}>
            {projects.map((x) => (
              <option key={x.id} value={x.id}>
                {x.name}
              </option>
            ))}
          </SelectBox>
        </label>
      ) : null}
      {team ? (
        <p className="faint">
          Every member&apos;s agents will read what the team shares here. Nothing personal is sent: something is shared only when a member approves the exact
          text, and a Memoryx administrator approves company facts. Members can also choose to keep their own memory here; admins of that Memoryx
          organisation could then read it.
        </p>
      ) : (
        <WhatIsSent />
      )}
      {error ? <p className="err" role="alert">{error}</p> : null}
      <div className="wf-run-row">
        <button className="btn" type="submit" disabled={busy || !url.trim() || (byKey && !key.trim())}>
          {!byKey ? (busy ? "Opening Memoryx…" : "Sign in to Memoryx") : busy ? "Checking…" : team ? "Connect for the team" : "Connect and turn on"}
        </button>
        <button
          className="btn secondary"
          type="button"
          disabled={busy}
          onClick={() => {
            setByKey(!byKey);
            setKey("");
            setError("");
            forget();
          }}
        >
          {byKey ? "Sign in instead" : "Use a service key instead"}
        </button>
        <button className="btn secondary" type="button" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}
