"use client";

import { DeployPlatforms } from "../components/DeployPlatforms";
import { FormEvent, useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { AppShell } from "../components/AppShell";
import { ChannelsPanel } from "../components/ChannelsPanel";
import { AgentAvatar } from "../components/AgentAvatar";
import {
  assignConnectorAgents,
  assignToolkitAgents,
  connectMarketplace,
  errorFromQuery,
  getMe,
  loadWorkspace,
  nextAssignedAgents,
  saveConnectorKey,
  channelsOverview,
  type Me,
  type ChannelsOverview,
  type WorkspaceAgent,
} from "../lib";
import { Select } from "../components/Select";
import { BackButton, Directory, type Entry } from "./Directory";
import s from "./connectors.module.css";
import { PageHead } from "../components/PageHead";

type Connector = {
  id: string;
  name: string;
  alias?: string;
  description?: string;
  slug: string;
  kind: string;
  provider: string;
  enabled: boolean;
  health: string;
  health_detail?: string;
  auth_type?: string;
  tags: string[];
  default_for: string[];
  tool_count?: number;
  card?: string;
};

type GithubStatus = {
  configured: boolean;
  connected: boolean;
  login: string;
  git_transport: "git" | "api" | "";
  managed_auth?: boolean;
  error?: string;
};

type MarketApp = {
  slug: string;
  name: string;
  description?: string;
  logo?: string;
  connected?: boolean;
  connection_id?: string | null;
  tools_count?: number;
  auth_kind?: string;
  auth_schemes?: string[];
  categories?: string[];
};

type RailItem =
  | { key: string; kind: "connector"; title: string; connector: Connector }
  | { key: string; kind: "app"; title: string; app: MarketApp }
  | { key: string; kind: "github" | "deploy" | "mcp" | "whatsapp"; title: string };

const HEALTH_NOTE: Record<string, string> = {
  auth_expired: "Sign-in expired. Reconnect to keep using it.",
  pending: "Finish signing in to use it.",
};

export default function ConnectorsPage() {
  const [me, setMe] = useState<Me | null>(null);
  const [rows, setRows] = useState<Connector[]>([]);
  const [error, setError] = useState("");
  const [url, setUrl] = useState("");
  const [token, setToken] = useState("");
  const [authType, setAuthType] = useState("oauth");
  const [alias, setAlias] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);
  const [drafts, setDrafts] = useState<Record<string, { alias: string; description: string }>>({});
  const [saving, setSaving] = useState<string>("");
  const [editing, setEditing] = useState<string>("");
  const [apps, setApps] = useState<MarketApp[]>([]);
  const [marketReady, setMarketReady] = useState<boolean | null>(null);
  const [marketLoading, setMarketLoading] = useState(true);
  const [connecting, setConnecting] = useState("");
  const [notice, setNotice] = useState("");
  const [agents, setAgents] = useState<WorkspaceAgent[]>([]);
  const [assignments, setAssignments] = useState<Record<string, string[]>>({});
  const [toolkitAssignments, setToolkitAssignments] = useState<Record<string, string[]>>({});
  const [assigning, setAssigning] = useState("");
  const [github, setGithub] = useState<GithubStatus | null>(null);
  const [selected, setSelected] = useState(""); // the open connector; "" shows the directory
  const [channels, setChannels] = useState<ChannelsOverview | null>(null);

  const loadWhatsapp = useCallback(() => {
    void channelsOverview().then(setChannels);
  }, []);

  useEffect(() => {
    loadWhatsapp();
  }, [loadWhatsapp]);

  useEffect(() => {
    // Back from a channel app install (e.g. "Add to Slack"): open Messaging channels and say how it went.
    const q = new URLSearchParams(window.location.search);
    const channel = q.get("channels");
    if (!channel) return;
    setSelected("channels");
    const result = q.get("result");
    const name = channel.charAt(0).toUpperCase() + channel.slice(1);
    if (result === "installed") setNotice(`${name} is installed and connected to your account.`);
    else if (result === "failed") setError(`${name} couldn't be installed. Try again.`);
    window.history.replaceState(null, "", window.location.pathname);
  }, []);

  async function loadGithub() {
    const res = await fetch("/api/connectors/github/status", { credentials: "include" });
    if (res.ok) setGithub(await res.json());
  }

  async function connectGithub() {
    setConnecting("github");
    setError("");
    try {
      const res = await fetch("/api/connectors/github/connect", { method: "POST", credentials: "include" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.redirect_url) {
        setError(data.detail || "Could not start the GitHub connection through Composio.");
        return;
      }
      window.location.href = data.redirect_url;
    } finally {
      setConnecting("");
    }
  }

  async function refresh() {
    const [res, roster] = await Promise.all([fetch("/api/connectors", { credentials: "include" }), loadWorkspace()]);
    if (res.status === 401) {
      window.location.replace("/login");
      return;
    }
    const data = await res.json();
    setRows(data.connectors || []);
    setAgents((roster.agents || []).filter((a) => !a.archived));
    setAssignments(roster.connector_assignments || {});
    setToolkitAssignments(roster.toolkit_assignments || {});
  }

  useEffect(() => {
    getMe().then((user) => {
      if (!user) {
        window.location.replace("/login");
        return;
      }
      setMe(user);
    });
    setError(errorFromQuery(window.location.search));
    const q = new URLSearchParams(window.location.search);
    if (q.get("composio") === "connected") {
      setNotice(
        q.get("toolkit") === "github"
          ? "GitHub connected through Composio. Your Coder can clone, push agent/* branches, open PRs and merge, each write with your approval."
          : "Composio app connected. You can use it from chat."
      );
    }
    refresh();
    loadGithub();
    loadMarket();
    if (q.get("deploy")) setSelected("deploy");
  }, []);

  async function loadMarket() {
    try {
      const res = await fetch("/api/connectors/marketplace?query=", { credentials: "include" });
      if (!res.ok) return;
      const data = await res.json();
      setMarketReady(Boolean(data.configured));
      setApps(data.apps || []);
    } finally {
      setMarketLoading(false);
    }
  }

  async function connectApp(slug: string, credentials?: Record<string, string>, agentIds?: string[]) {
    setConnecting(slug);
    setError("");
    try {
      const selected = agentIds || toolkitAssignments[slug] || [];
      const data = await connectMarketplace(slug, undefined, credentials, selected);
      if (data.redirect_url) {
        window.location.href = data.redirect_url;
        return data;
      }
      if (data.connected) {
        setNotice(`${data.name || slug} connected. Agents can use it from chat.`);
        await loadMarket();
        await refresh();
        return data;
      }
      if (data.needs_credentials) return data;
      throw new Error("Could not connect this app");
    } catch (err: any) {
      setError(err.message);
      return null;
    } finally {
      setConnecting("");
    }
  }

  async function disconnectApp(accountId: string) {
    setConnecting(accountId);
    setError("");
    try {
      const res = await fetch(`/api/connectors/marketplace/connections/${encodeURIComponent(accountId)}`, {
        method: "DELETE",
        credentials: "include",
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Could not disconnect");
      await loadMarket();
    } catch (err: any) {
      setError(err.message);
    } finally {
      setConnecting("");
    }
  }

  async function add(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const res = await fetch("/api/connectors", {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          url,
          auth_type: authType,
          token: token || undefined,
          alias: alias || undefined,
          description: description || undefined,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Could not add MCP");
      if (data.start_url) {
        window.location.href = data.start_url;
        return;
      }
      if (data.oauth_url) {
        window.location.href = data.oauth_url;
        return;
      }
      setUrl("");
      setToken("");
      setAlias("");
      setDescription("");
      await refresh();
    } catch (err: any) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function patch(id: string, body: Record<string, unknown>) {
    const res = await fetch(`/api/connectors/${id}`, {
      method: "PATCH",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(typeof data.detail === "string" ? data.detail : "Could not update connector");
    }
    await refresh();
  }

  async function saveDescribe(c: Connector) {
    const draft = drafts[c.id] || { alias: c.alias || "", description: c.description || "" };
    setSaving(c.id);
    setError("");
    try {
      await patch(c.id, { alias: draft.alias, description: draft.description });
      setEditing("");
    } catch (err: any) {
      setError(err.message);
    } finally {
      setSaving("");
    }
  }

  async function remove(id: string) {
    const res = await fetch(`/api/connectors/${id}`, { method: "DELETE", credentials: "include" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      setError(typeof data.detail === "string" ? data.detail : "Could not remove connector");
      return;
    }
    back();
    refresh();
  }

  // Opening a connector is a step in the browser's history, so Back (and a phone's back gesture) returns to the list.
  function open(key: string) {
    setNotice("");
    setError("");
    setSelected(key);
    window.history.pushState({ connector: key }, "");
    document.querySelector(".page.conn-page")?.scrollTo?.({ top: 0 });
    window.scrollTo({ top: 0 });
  }

  function back() {
    if (window.history.state?.connector) window.history.back();
    else setSelected("");
  }

  useEffect(() => {
    const pop = (e: PopStateEvent) => setSelected(e.state?.connector || "");
    window.addEventListener("popstate", pop);
    return () => window.removeEventListener("popstate", pop);
  }, []);

  function draftFor(c: Connector) {
    return drafts[c.id] || { alias: c.alias || "", description: c.description || "" };
  }

  const { items, own, catalog } = useMemo(() => {
    const items = new Map<string, RailItem>();
    const own: Entry[] = [];
    const catalog: Entry[] = [];
    for (const c of rows) {
      if (c.slug === "github") continue; // shown once, as GitHub below, with its real account status
      const key = `conn:${c.id}`;
      const title = c.alias || c.name;
      items.set(key, { key, kind: "connector", title, connector: c });
      const attention = !c.enabled ? "Turned off" : c.health === "ok" ? "" : HEALTH_NOTE[c.health] || c.health_detail || "Not responding right now.";
      own.push({ key, title, logo: connectorLogo(c), connected: c.enabled && c.health === "ok", attention, note: c.description || (c.tool_count ? `${c.tool_count} tools` : "") });
    }
    const add = (key: string, kind: "github" | "deploy" | "mcp" | "whatsapp", title: string, note: string, connected: boolean, action: string) => {
      items.set(key, { key, kind, title });
      own.push({ key, title, note, connected, action, logo: <OwnMark kind={kind} /> });
    };
    add("mcp", "mcp", "Add an MCP server", "Your company's own system or any MCP address", false, "Add");
    add("github", "github", "GitHub", "Repositories, pull requests and code", Boolean(github?.connected), "Connect");
    add("channels", "whatsapp", "Messaging channels", "WhatsApp, Slack and other places your agents can write to you", Boolean(channels?.channels?.some((c) => c.links.length)), "Set up");
    add("deploy", "deploy", "Deploy platforms", "Keys your Coder uses to deploy", false, "Set up");
    const taken = new Set(rows.flatMap((c) => [c.slug, c.provider].map((value) => String(value || "").toLowerCase()).filter(Boolean)));
    taken.add("composio");
    taken.add("github");
    for (const app of apps) {
      const slug = String(app.slug || "").toLowerCase();
      if (!slug || taken.has(slug)) continue;
      const key = `app:${app.slug}`;
      items.set(key, { key, kind: "app", title: app.name, app });
      catalog.push({
        key,
        title: app.name,
        note: app.description,
        logo: app.logo ? <img src={app.logo} alt="" loading="lazy" decoding="async" /> : undefined,
        connected: Boolean(app.connected),
        category: app.categories?.[0],
      });
    }
    return { items, own, catalog };
  }, [rows, apps, github, channels]);

  const githubRow = rows.find((c) => c.slug === "github");

  function assignConnector(id: string, nextIds: string[], previous: string[]) {
    setAssignments((cur) => ({ ...cur, [id]: nextIds }));
    setAssigning(id);
    setError("");
    void assignConnectorAgents(id, nextIds)
      .then((next) => setAssignments((cur) => ({ ...cur, [id]: next.agent_ids || nextIds })))
      .catch((err: any) => {
        setAssignments((cur) => ({ ...cur, [id]: previous }));
        setError(err.message || "Could not update agents");
      })
      .finally(() => setAssigning(""));
  }

  const current = selected ? items.get(selected) : undefined;

  function connectFromList(key: string) {
    const item = items.get(key);
    // One tap for a normal sign-in; anything that needs a key or a choice opens its page.
    if (item?.kind === "app" && appAuth(item.app) !== "api_key") void connectApp(item.app.slug);
    else if (item?.kind === "github" && github?.configured) void connectGithub();
    else open(key);
  }

  return (
    <AppShell me={me} current="connectors">
      <div className="page conn-page">
        <div className={s.page}>
        {selected ? (
          <div className={s.top}>
            <BackButton onClick={back} label="Back to connectors" />
          </div>
        ) : (
          <PageHead page="connectors" lead="Apps and systems your agents can use. Connect one here, and choose which agents may use it." />
        )}
        {error ? <p className="err">{error}</p> : null}
        {notice ? <p className="ok">{notice}</p> : null}
        {!selected && marketReady === false ? (
          <p className="muted">Add a Composio platform API key on the server to list every marketplace app here.</p>
        ) : null}
        {!selected ? (
          <Directory own={own} apps={catalog} loading={marketLoading} busy={connecting ? (connecting === "github" ? "github" : `app:${connecting}`) : ""} onOpen={open} onConnect={connectFromList} />
        ) : (
          <section className={s.detail}>
            {current?.kind === "github" ? (
              <>
                <GithubDetail github={github} connecting={connecting === "github"} onConnect={connectGithub} />
                {githubRow ? (
                  <AgentAssign agents={agents} restricted={assignments[githubRow.id] || []} assigning={assigning === githubRow.id} onToggle={(nextIds, previous) => assignConnector(githubRow.id, nextIds, previous)} />
                ) : null}
              </>
            ) : current?.kind === "whatsapp" ? (
              <ChannelsPanel onChange={loadWhatsapp} />
            ) : current?.kind === "deploy" ? (
              <DeployPlatforms />
            ) : current?.kind === "mcp" ? (
              <form className="card stack" onSubmit={add}>
                <strong>Add a system</strong>
                <p className="muted" style={{ margin: 0 }}>
                  Point at an MCP server. The assistant will discover its tools after you connect.
                </p>
                <input type="url" required placeholder="https://mcp.example.com/mcp" value={url} onChange={(e) => setUrl(e.target.value)} />
                <input type="text" placeholder="Short name, e.g. digital" value={alias} onChange={(e) => setAlias(e.target.value)} />
                <textarea
                  className="field"
                  placeholder="Describe what this connector is for. Example: patient bookings, project status, finance reports."
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                />
                <Select
                  value={authType}
                  onChange={setAuthType}
                  label="Sign-in method"
                  options={[
                    { value: "oauth", label: "OAuth (MCP spec)" },
                    { value: "bearer", label: "Bearer token" },
                    { value: "none", label: "No auth" },
                  ]}
                />
                {authType === "bearer" ? (
                  <input type="text" placeholder="Token" value={token} onChange={(e) => setToken(e.target.value)} />
                ) : null}
                <button className="btn" disabled={busy}>
                  {busy ? "Connecting…" : "Connect"}
                </button>
              </form>
            ) : current?.kind === "app" ? (
              <AppDetail
                key={current.app.slug}
                app={current.app}
                agents={agents}
                assignments={toolkitAssignments}
                connecting={connecting}
                assigning={assigning}
                onConnect={(credentials, agentIds) => connectApp(current.app.slug, credentials, agentIds)}
                onDisconnect={() => current.app.connection_id && disconnectApp(current.app.connection_id)}
                onAssign={(slug, nextIds, previous) => {
                  setToolkitAssignments((cur) => ({ ...cur, [slug]: nextIds }));
                  setAssigning(slug);
                  setError("");
                  void assignToolkitAgents(slug, nextIds)
                    .then((next) => setToolkitAssignments((cur) => ({ ...cur, [slug]: next.agent_ids || nextIds })))
                    .catch((err: any) => {
                      setToolkitAssignments((cur) => ({ ...cur, [slug]: previous }));
                      setError(err.message || "Could not update agents");
                    })
                    .finally(() => setAssigning(""));
                }}
              />
            ) : current?.kind === "connector" ? (
              <ConnectorDetail
                c={current.connector}
                draft={draftFor(current.connector)}
                open={editing === current.connector.id}
                saving={saving === current.connector.id}
                agents={agents}
                assignments={assignments}
                assigning={assigning === current.connector.id}
                onDraft={(next) => setDrafts((d) => ({ ...d, [current.connector.id]: next }))}
                onEdit={() => setEditing(editing === current.connector.id ? "" : current.connector.id)}
                onSave={() => saveDescribe(current.connector)}
                onPatch={(body) => patch(current.connector.id, body)}
                onRemove={() => remove(current.connector.id)}
                onAssign={(nextIds, previous) => assignConnector(current.connector.id, nextIds, previous)}
                onReconnected={refresh}
              />
            ) : (
              <p className="muted">{marketLoading ? "Loading…" : "That connector isn't here any more."}</p>
            )}
          </section>
        )}
        </div>
      </div>
    </AppShell>
  );
}

function appAuth(app: MarketApp) {
  return app.auth_kind || ((app.auth_schemes || []).includes("API_KEY") ? "api_key" : "oauth");
}

function connectorLogo(c: Connector): ReactNode {
  if (c.slug === "gmail" || c.provider === "gmail") return <GoogleMark />;
  if (c.slug === "outlook" || c.provider === "microsoft") return <MicrosoftMark />;
  return undefined;
}

function AgentAssign({
  agents,
  restricted,
  assigning,
  onToggle,
}: {
  agents: WorkspaceAgent[];
  restricted: string[];
  assigning: boolean;
  onToggle: (nextIds: string[], previous: string[]) => void;
}) {
  if (!agents.length) return null;
  return (
    <div className="conn-agents">
      <span className="conn-agents-label">Available to</span>
      {agents.map((agent) => {
        const checked = !restricted.length || restricted.includes(agent.id);
        return (
          <label key={agent.id} className="agent-check">
            <input
              type="checkbox"
              checked={checked}
              disabled={assigning}
              onChange={() => {
                onToggle(
                  nextAssignedAgents(
                    restricted,
                    agent.id,
                    agents.map((a) => a.id),
                  ),
                  restricted,
                );
              }}
            />
            <AgentAvatar name={agent.name} color={agent.color} avatar={agent.avatar} className="agent-avatar tiny" />
            <span className="agent-check-name">{agent.name}</span>
          </label>
        );
      })}
      <small className="muted">
        {restricted.length ? `${restricted.length} of ${agents.length} agents can use this app` : "Every agent can use this app after you connect"}
      </small>
    </div>
  );
}

/** Connected with a pasted key or token, so it is reconnected with a new one, not by signing in. */
function usesKey(c: Connector) {
  return c.kind === "mcp" && (c.auth_type === "bearer" || c.auth_type === "header");
}

function NewKey({ c, onSaved }: { c: Connector; onSaved: () => void }) {
  const [key, setKey] = useState("");
  const [header, setHeader] = useState(c.auth_type === "header" ? "" : "Authorization");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function save(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await saveConnectorKey(c.id, key.trim(), header.trim());
      onSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save that key");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="stack" onSubmit={save}>
      {c.auth_type === "header" ? (
        <input type="text" aria-label="Header name" placeholder="Header name, e.g. X-API-Key" value={header} onChange={(e) => setHeader(e.target.value)} />
      ) : null}
      <input type="password" autoComplete="off" aria-label="New key" placeholder="Paste a new key or token" value={key} onChange={(e) => setKey(e.target.value)} />
      <button className="btn" type="submit" disabled={busy || !key.trim() || !header.trim()}>
        {busy ? "Checking…" : "Reconnect"}
      </button>
      {error ? <p className="err">{error}</p> : null}
    </form>
  );
}

function ConnectorDetail({
  c,
  draft,
  open,
  saving,
  agents,
  assignments,
  assigning,
  onDraft,
  onEdit,
  onSave,
  onPatch,
  onRemove,
  onAssign,
  onReconnected,
}: {
  c: Connector;
  draft: { alias: string; description: string };
  open: boolean;
  saving: boolean;
  agents: WorkspaceAgent[];
  assignments: Record<string, string[]>;
  assigning: boolean;
  onDraft: (next: { alias: string; description: string }) => void;
  onEdit: () => void;
  onSave: () => void;
  onPatch: (body: Record<string, unknown>) => Promise<void>;
  onRemove: () => void;
  onAssign: (nextIds: string[], previous: string[]) => void;
  onReconnected: () => void;
}) {
  const restricted = assignments[c.id] || [];
  const canRemove = c.slug !== "computer";
  return (
    <div className="conn-tile conn-detail-card">
      <header>
        <span className="conn-icon-mark lg">{connectorLogo(c) || (c.alias || c.name).slice(0, 1).toUpperCase()}</span>
        <strong>{c.alias || c.name}</strong>
        <span className={`badge ${c.health === "ok" ? "ok" : "down"}`}>{c.health === "ok" ? "Connected" : HEALTH_NOTE[c.health] || c.health}</span>
      </header>
      <p>{c.description || "No description yet. Add one so chat knows when to use this."}</p>
      <div className="conn-count">
        {c.kind} · @{c.slug}
        {c.tool_count != null ? ` · ${c.tool_count} tools` : ""}
      </div>
      {(c.health === "auth_expired" || c.health === "down") && usesKey(c) ? <NewKey c={c} onSaved={onReconnected} /> : null}
      {c.kind === "mcp" && !usesKey(c) && (c.health === "pending" || c.health === "auth_expired") ? (
        <a className="btn" href={`/api/connectors/${c.id}/oauth/start`}>
          Finish sign-in
        </a>
      ) : null}
      {c.health === "auth_expired" && c.provider !== "mcp" ? (
        <a className="btn" href={c.provider === "gmail" ? "/api/auth/google/login?mode=link" : "/api/auth/microsoft/login?mode=link"}>
          Reconnect
        </a>
      ) : null}
      {open ? (
        <div className="stack">
          <input
            type="text"
            placeholder="Short name the assistant should recognize"
            value={draft.alias}
            onChange={(e) => onDraft({ ...draft, alias: e.target.value })}
          />
          <textarea
            className="field"
            placeholder="What this MCP can do, what data it has, when to use it"
            value={draft.description}
            onChange={(e) => onDraft({ ...draft, description: e.target.value })}
          />
          <button className="btn secondary" disabled={saving} onClick={onSave}>
            {saving ? "Saving…" : "Save description"}
          </button>
        </div>
      ) : null}
      <AgentAssign agents={agents} restricted={restricted} assigning={assigning} onToggle={onAssign} />
      <div className="conn-actions">
        <button className="icon-btn" onClick={onEdit}>
          {open ? "Close" : "Edit"}
        </button>
        <button className="icon-btn" onClick={() => onPatch({ enabled: !c.enabled })}>
          {c.enabled ? "Disable" : "Enable"}
        </button>
        {canRemove ? (
          <button className="icon-btn" onClick={onRemove}>
            Remove
          </button>
        ) : null}
      </div>
    </div>
  );
}

function AppDetail({
  app,
  agents,
  assignments,
  connecting,
  assigning,
  onConnect,
  onDisconnect,
  onAssign,
}: {
  app: MarketApp;
  agents: WorkspaceAgent[];
  assignments: Record<string, string[]>;
  connecting: string;
  assigning: string;
  onConnect: (credentials?: Record<string, string>, agentIds?: string[]) => Promise<any>;
  onDisconnect: () => void;
  onAssign: (slug: string, nextIds: string[], previous: string[]) => void;
}) {
  const restricted = assignments[app.slug] || [];
  const needsKey = appAuth(app) === "api_key" && !app.connected;
  const [apiKey, setApiKey] = useState("");
  return (
    <div className="conn-tile conn-detail-card">
      <header className="conn-detail-head">
        {app.logo ? <img className="conn-detail-logo" src={app.logo} alt="" /> : <span className="conn-icon-mark lg">{(app.name || "?").slice(0, 1)}</span>}
        <div>
          <strong>{app.name}</strong>
          <div className="conn-count">@{app.slug}{app.tools_count != null ? ` · ${app.tools_count} tools` : ""}</div>
        </div>
        <span className={`badge ${app.connected ? "ok" : "down"}`}>{app.connected ? "Connected" : "Not connected"}</span>
      </header>
      <p className="conn-detail-copy">{app.description || "Connect it, then your agents can use it from chat."}</p>
      {needsKey ? (
        <label className="conn-key-field">
          API key
          <input
            type="password"
            autoComplete="off"
            placeholder={`Paste your ${app.name} API key`}
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
          />
          <small className="muted">Composio does not manage OAuth for this app. Paste the key from the provider dashboard.</small>
        </label>
      ) : null}
      <AgentAssign
        agents={agents}
        restricted={restricted}
        assigning={assigning === app.slug}
        onToggle={(nextIds, previous) => onAssign(app.slug, nextIds, previous)}
      />
      <div className="conn-actions">
        <button
          className="btn"
          disabled={connecting === app.slug || (needsKey && !apiKey.trim())}
          onClick={() => void onConnect(needsKey ? { generic_api_key: apiKey.trim() } : undefined, restricted)}
        >
          {connecting === app.slug ? "Connecting…" : app.connected ? "Reconnect" : needsKey ? "Save key" : "Connect"}
        </button>
        {app.connected && app.connection_id ? (
          <button className="icon-btn" disabled={connecting === app.connection_id} onClick={onDisconnect}>
            Remove
          </button>
        ) : null}
      </div>
    </div>
  );
}

function GithubDetail({
  github,
  connecting,
  onConnect,
}: {
  github: GithubStatus | null;
  connecting: boolean;
  onConnect: () => void;
}) {
  return (
    <div className="card stack">
      <header className="row" style={{ justifyContent: "space-between" }}>
        <strong>GitHub</strong>
        <span className={`badge ${github?.connected ? "ok" : "down"}`}>
          {!github ? "checking" : !github.configured ? "not set up" : github.connected ? "connected" : "not connected"}
        </span>
      </header>
      <p className="muted" style={{ margin: 0 }}>
        Connect your GitHub account through Composio. Your Coder can clone, branch, commit and test on its computer, push
        only to agent/* branches, and open or merge PRs with your approval.
      </p>
      {github && !github.configured ? (
        <p className="muted" style={{ margin: 0 }}>
          GitHub needs COMPOSIO_API_KEY on this server. A GitHub MCP server below still works.
        </p>
      ) : null}
      {github?.connected ? (
        <p className="muted" style={{ margin: 0 }}>
          {github.login ? `Connected as @${github.login}. ` : "Connected. "}
          {github.git_transport === "git"
            ? "Git clone and push use your connection directly."
            : "Private repos are copied as snapshots and pushes go through the GitHub API."}
        </p>
      ) : null}
      {github?.error ? <p className="err" style={{ margin: 0 }}>{github.error}</p> : null}
      {github?.configured ? (
        <div className="conn-actions">
          <button className="btn" disabled={connecting} onClick={onConnect}>
            {connecting ? "Opening GitHub…" : github.connected ? "Reconnect GitHub" : "Connect GitHub"}
          </button>
        </div>
      ) : null}
    </div>
  );
}

const OWN_ICONS = {
  mcp: "M12 5v14M5 12h14",
  github: "M9 19c-4 1.2-4-2.2-6-2.6M15 21v-3.4c0-1 .1-1.4-.5-2 2.8-.3 5.5-1.4 5.5-6a4.6 4.6 0 0 0-1.3-3.2 4.2 4.2 0 0 0-.1-3.2s-1.1-.3-3.5 1.3a12 12 0 0 0-6.2 0C6.500 2.900 5.400 3.200 5.400 3.200a4.200 4.200 0 0 0-.1 3.200A4.600 4.600 0 0 0 4 9.600c0 4.600 2.700 5.700 5.500 6-.6.6-.6 1.200-.5 2V21",
  whatsapp: "M6 16.500 4 20l4.200-1.400A8 8 0 1 0 6 16.500Z",
  deploy: "M12 15V4m0 0L8 8m4-4 4 4M5 14v4a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-4",
};

function OwnMark({ kind }: { kind: keyof typeof OWN_ICONS }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      <path d={OWN_ICONS[kind]} />
    </svg>
  );
}

function GoogleMark() {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" aria-hidden>
      <path fill="#4285F4" d="M23.5 12.3c0-.8-.1-1.6-.2-2.3H12v4.4h6.5c-.3 1.5-1.1 2.8-2.4 3.7v3h3.9c2.3-2.1 3.5-5.2 3.5-8.8z" />
      <path fill="#34A853" d="M12 24c3.2 0 5.9-1 7.9-2.9l-3.9-3c-1.1.7-2.4 1.2-4 1.2-3.1 0-5.7-2.1-6.6-4.9H1.4v3.1C3.4 21.4 7.4 24 12 24z" />
      <path fill="#FBBC05" d="M5.4 14.4c-.2-.7-.4-1.4-.4-2.4s.1-1.7.4-2.4V6.5H1.4C.5 8.3 0 10.1 0 12s.5 3.7 1.4 5.5l4-3.1z" />
      <path fill="#EA4335" d="M12 4.8c1.7 0 3.3.6 4.5 1.8l3.4-3.4C17.9 1.1 15.2 0 12 0 7.4 0 3.4 2.6 1.4 6.5l4 3.1C6.3 6.8 8.9 4.8 12 4.8z" />
    </svg>
  );
}

function MicrosoftMark() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" aria-hidden>
      <path fill="#F25022" d="M1 1h10v10H1z" />
      <path fill="#7FBA00" d="M13 1h10v10H13z" />
      <path fill="#00A4EF" d="M1 13h10v10H1z" />
      <path fill="#FFB900" d="M13 13h10v10H13z" />
    </svg>
  );
}
