export type Me = {
  user_id: string;
  email: string;
  name: string;
  primary_provider: string;
  timezone?: string;
  admin?: boolean;
  admin_setup?: boolean; // may become the first admin at /admin
  consent_needed?: boolean; // has to accept the privacy notice first (components/ConsentGate.tsx)
  two_step_needed?: boolean; // an admin who has to turn on two-step sign-in first
  accounts: { provider: string; email: string }[];
  connectors: { id: string; name: string; slug: string; provider: string; health: string; enabled: boolean }[];
};

export type ChatSessionRow = {
  id: string;
  title: string;
  updated_at: string;
  agent_id?: string | null;
  group_id?: string | null;
  channel?: string; // "main": listed on the Chat page, not under its agent
};

export type WorkspaceAgent = {
  id: string;
  name: string;
  title?: string;
  instructions?: string;
  focus?: string;
  focus_label?: string;
  suggested_tasks?: { title: string; prompt: string }[];
  color: string;
  avatar?: string;
  kind?: string;
  pinned?: boolean;
  archived?: boolean;
  unread?: boolean;
  session_id?: string;
  preview?: string;
  updated_at?: string;
  lessons?: { id: string; text: string }[];
  accepts_from?: HandoffRule;
  limits?: AgentLimits;
  browser?: { mode: "shared" | "own" };
};

export type AgentGroup = {
  id: string;
  name: string;
  outcome?: string;
  owner_id?: string | null;
  members: WorkspaceAgent[];
  session_id?: string;
  preview?: string;
  updated_at?: string;
};

export type SkillStatus = "recording" | "writing" | "ready";

export type SkillStep = {
  t?: number;
  kind?: string;
  text?: string;
  window?: string;
  key?: string;
  x?: number;
  y?: number;
  tool?: string;
  said?: string;
  masked?: boolean;
  [key: string]: unknown;
};

export type AgentSkill = {
  id: string;
  agent_id?: string | null;
  name: string;
  kind: string;
  status?: SkillStatus | string;
  error?: string;
  instruction?: string;
  steps?: SkillStep[];
  duration_ms?: number;
  created_at?: string;
  updated_at?: string;
  step_count?: number;
  frame_count?: number;
  has_transcript?: boolean;
  transcript?: { t?: number; text?: string }[];
  notes?: string[];
  frames?: { index: number; t?: number }[];
  flow?: import("./components/SkillFlow").Flow;
  description?: string;
  source?: SkillSource;
  files?: { path: string; size: number }[];
  revision?: number;
};

// Claude-format skills (apps/api/app/skills/claude_format.py, library.py; docs/SKILLS.md).
export type SkillSource = {
  type?: "github" | "upload";
  label?: string;
  url?: string;
  repo_url?: string;
  path?: string;
  ref?: string;
  sha?: string;
  name?: string;
  license?: string;
  imported_at?: string;
  filename?: string;
  skipped?: { path: string; why: string }[];
};
export type LibrarySource = { id: string; name: string; url: string; about: string };
export type LibrarySkill = {
  path: string;
  folder: string;
  name: string;
  title: string;
  description: string;
  license: string;
  category?: string;
  files: number;
  size: number;
  has_scripts: boolean;
  error?: string;
};
export type LibraryCatalog = {
  source: { owner: string; repo: string; ref: string; sha: string; path: string; url: string; label: string };
  skills: LibrarySkill[];
  more: number;
  truncated: boolean;
};
export type ImportResult = {
  imported: { skill: AgentSkill; created: boolean; skipped: { path: string; why: string }[] }[];
  errors: { path: string; error: string }[];
};

async function skillCall<T>(path: string, init: RequestInit, fallback: string): Promise<T> {
  const res = await fetch(path, { credentials: "include", ...init });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, fallback));
  return data as T;
}

export const skillLibrarySources = () => skillCall<{ sources: LibrarySource[] }>("/api/skills/library/sources", {}, "Couldn't load libraries");
export const skillLibrary = (url: string) => skillCall<LibraryCatalog>(`/api/skills/library?url=${encodeURIComponent(url)}`, {}, "Couldn't read that library");
export const importLibrarySkills = (body: { url: string; paths: string[]; ref?: string; agent_id?: string | null }) =>
  skillCall<ImportResult>("/api/skills/import", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }, "Couldn't import");
export function uploadSkill(file: File, agentId?: string | null) {
  const form = new FormData();
  form.append("file", file);
  if (agentId) form.append("agent_id", agentId);
  return skillCall<ImportResult>("/api/skills/import/upload", { method: "POST", body: form }, "Couldn't import that file");
}
export const skillUpdateFromSource = (id: string, check = false) =>
  skillCall<{ update: boolean; updated?: boolean; sha: string; skill: AgentSkill }>(`/api/skills/${id}/update${check ? "?check=true" : ""}`, { method: "POST" }, "Couldn't reach the library");
export const skillFileText = (id: string, path: string) =>
  skillCall<{ path: string; size: number; text: string }>(`/api/skills/${id}/file?path=${encodeURIComponent(path)}`, {}, "Couldn't open that file");
export const skillExportUrl = (id: string) => `/api/skills/${id}/export`;
/** Matches a library row to a skill already imported from it (same repository folder). */
export function importedFrom(skills: AgentSkill[], repoUrl: string, path: string) {
  const repo = repoUrl.toLowerCase();
  return skills.filter((s) => s.source?.type === "github" && (s.source.repo_url || "").toLowerCase() === repo && (s.source.path || "") === path);
}

export function skillBusy(skill: Pick<AgentSkill, "status"> | null | undefined) {
  return skill?.status === "recording" || skill?.status === "writing";
}

/** One recorded step as a short line (mirrors the API's narration.describe). */
export function describeSkillStep(step: SkillStep) {
  const kind = String(step.kind || "");
  const where = step.window ? ` in “${step.window}”` : "";
  if (kind === "say") return `said “${step.text || ""}”`;
  if (kind === "click") return `clicked${typeof step.x === "number" ? ` at (${step.x}, ${step.y})` : ""}${where}`;
  if (kind === "type" || kind === "input") return `typed “${step.text || ""}”${where}`;
  if (kind === "key") return `pressed ${step.key || step.text || "a key"}${where}`;
  if (kind === "scroll") return `scrolled${where}`;
  if (kind === "window") return `switched to “${step.window || step.text || "a window"}”`;
  if (kind === "tool") return `ran ${step.tool || "a tool"}`;
  return `${kind || "step"}${step.text ? ` “${step.text}”` : ""}${where}`;
}

export type WorkspaceRoster = {
  agents: WorkspaceAgent[];
  groups: AgentGroup[];
  default_agent_id?: string;
  chat_session_id?: string | null; // the Chat page's latest chat
  connector_assignments?: Record<string, string[]>;
  toolkit_assignments?: Record<string, string[]>;
};

/** Fired on window when a chat turn created, changed, or deleted agents or groups. */
export const WORKSPACE_CHANGED_EVENT = "checkme:workspace-changed";

export function announceWorkspaceChanged() {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(WORKSPACE_CHANGED_EVENT));
}

let workspaceInflight: Promise<WorkspaceRoster> | null = null;

export async function loadWorkspace(): Promise<WorkspaceRoster> {
  if (!workspaceInflight) {
    workspaceInflight = fetch("/api/agents", { credentials: "include" })
      .then((res) => (res.ok ? res.json() : { agents: [], groups: [] }))
      .finally(() => {
        workspaceInflight = null;
      });
  }
  return workspaceInflight;
}

export function apiError(data: unknown, fallback: string) {
  const detail = data && typeof data === "object" ? (data as { detail?: unknown }).detail : undefined;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const first = detail
      .map((row) => (typeof row === "string" ? row : row && typeof row === "object" ? (row as { msg?: string }).msg : ""))
      .find((row) => row);
    if (first) return String(first);
  }
  return fallback;
}

export async function createAgent(body: { name: string; title?: string; instructions?: string; color?: string; avatar?: string }) {
  const res = await fetch("/api/agents", {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "Could not create agent"));
  return data as WorkspaceAgent;
}

export async function deleteAgent(id: string) {
  const res = await fetch(`/api/agents/${id}`, { method: "DELETE", credentials: "include" });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Could not delete agent");
  return res.ok;
}

async function agentAction(path: string, method: string, body?: unknown) {
  const res = await fetch(path, {
    method,
    credentials: "include",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "Could not update agent"));
  return data;
}

export async function updateAgent(
  id: string,
  body: {
    name?: string;
    title?: string;
    instructions?: string;
    focus?: string;
    color?: string;
    avatar?: string;
    pinned?: boolean;
    archived?: boolean;
    unread?: boolean;
  },
) {
  return agentAction(`/api/agents/${id}`, "PATCH", body) as Promise<WorkspaceAgent>;
}

export type AgentOnboarding = {
  greeting: string;
  questions: string[];
  tasks: { title: string; prompt: string }[];
  skills: { title: string; prompt: string }[];
};

export async function getAgentOnboarding(id: string): Promise<AgentOnboarding> {
  const res = await fetch(`/api/agents/${id}/onboarding`, { credentials: "include" });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "Could not prepare agent onboarding"));
  return data as AgentOnboarding;
}

export async function duplicateAgent(id: string) {
  return agentAction(`/api/agents/${id}/duplicate`, "POST") as Promise<WorkspaceAgent>;
}

export async function clearAgentChat(id: string) {
  return agentAction(`/api/agents/${id}/clear`, "POST");
}

export async function moveAgentToGroup(agentId: string, groupId: string) {
  return agentAction(`/api/agents/${agentId}/move`, "POST", { group_id: groupId });
}

export async function assignConnectorAgents(connectorId: string, agentIds: string[]) {
  return agentAction(`/api/agents/connector-assignments/${connectorId}`, "PUT", { agent_ids: agentIds }) as Promise<{
    connector_id: string;
    agent_ids: string[];
  }>;
}

export async function grantConnectorAgent(connectorId: string, agentId: string) {
  return agentAction(`/api/agents/connector-assignments/${connectorId}/grant`, "POST", { agent_id: agentId });
}

export async function assignToolkitAgents(toolkit: string, agentIds: string[]) {
  return agentAction(`/api/agents/toolkit-assignments/${encodeURIComponent(toolkit)}`, "PUT", { agent_ids: agentIds }) as Promise<{
    toolkit: string;
    agent_ids: string[];
  }>;
}

export async function grantToolkitAgent(toolkit: string, agentId: string) {
  return agentAction(`/api/agents/toolkit-assignments/${encodeURIComponent(toolkit)}/grant`, "POST", { agent_id: agentId });
}

/** Save an API key for an MCP connector from a chat card; the key goes straight to the API, never into chat. */
export async function saveConnectorKey(connectorId: string, token: string, header = "Authorization") {
  const res = await fetch(`/api/connectors/${encodeURIComponent(connectorId)}/credentials`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token, header }),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "Could not save that key"));
  return data as { connected?: boolean; connector?: { name?: string; tool_count?: number | null } };
}

export async function connectMarketplace(
  toolkit: string,
  agentId?: string,
  credentials?: Record<string, string>,
  agentIds?: string[],
) {
  const res = await fetch("/api/connectors/marketplace/connect", {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      toolkit,
      agent_id: agentId || undefined,
      agent_ids: agentIds?.length ? agentIds : undefined,
      credentials,
    }),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "Could not start Composio sign-in"));
  return data as {
    redirect_url?: string;
    toolkit?: string;
    name?: string;
    logo?: string;
    connected?: boolean;
    needs_credentials?: boolean;
    fields?: { name: string; label?: string; secret?: boolean; description?: string }[];
  };
}

export function nextAssignedAgents(assigned: string[] | undefined, agentId: string, allAgentIds: string[]) {
  const restricted = assigned || [];
  const current = restricted.length ? restricted : allAgentIds;
  const checked = !restricted.length || restricted.includes(agentId);
  return checked ? current.filter((id) => id !== agentId) : [...current.filter((id) => id !== agentId), agentId];
}

export async function createGroup(body: { name: string; member_ids: string[]; outcome?: string; owner_id?: string | null }) {
  const res = await fetch("/api/agents/groups", {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Could not create group");
  return data as AgentGroup;
}

export async function listSkills(agentId?: string) {
  const q = agentId ? `?agent_id=${encodeURIComponent(agentId)}` : "";
  const res = await fetch(`/api/skills${q}`, { credentials: "include" });
  if (!res.ok) return { skills: [] as AgentSkill[] };
  return res.json() as Promise<{ skills: AgentSkill[] }>;
}

export async function saveSkill(body: { name: string; agent_id?: string; instruction?: string }) {
  return agentAction("/api/skills", "POST", body) as Promise<AgentSkill>;
}

export async function getSkill(id: string) {
  const res = await fetch(`/api/skills/${encodeURIComponent(id)}`, { credentials: "include", cache: "no-store" });
  const data = await res.json().catch(() => ({}));
  if (res.status === 404) return null;
  if (!res.ok) throw new Error(apiError(data, "Could not load the skill"));
  return data as AgentSkill;
}

export async function updateSkill(id: string, body: { name?: string; instruction?: string; flow?: { nodes: unknown[] } }) {
  return agentAction(`/api/skills/${encodeURIComponent(id)}`, "PATCH", body) as Promise<AgentSkill>;
}

export async function deleteSkill(id: string) {
  return agentAction(`/api/skills/${encodeURIComponent(id)}`, "DELETE") as Promise<{ ok: boolean }>;
}

export async function rewriteSkill(id: string) {
  return agentAction(`/api/skills/${encodeURIComponent(id)}/rewrite`, "POST") as Promise<AgentSkill>;
}

export function skillFrameUrl(id: string, index: number) {
  return `/api/skills/${encodeURIComponent(id)}/frames/${index}`;
}

/** The theme the app shell saved ("lumio.theme"); dark when nothing is saved, as in AppShell. */
export const THEME_KEY = "lumio.theme";
export function savedTheme(): "dark" | "light" {
  try {
    const v = window.localStorage.getItem(THEME_KEY);
    // "auto" (Theme Studio) follows the system setting.
    if (v === "auto") return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
    return v === "light" ? "light" : "dark";
  } catch {
    return "dark";
  }
}

/** Pages outside the app shell (sign-in) wear the same theme: toggles body.app-dark and undoes it on unmount. */
export function applySavedTheme() {
  document.body.classList.toggle("app-dark", savedTheme() === "dark");
  return () => document.body.classList.remove("app-dark");
}

/** Whether the API offers the local demo sign-in (DEV_LOGIN on a localhost PUBLIC_WEB_URL only). */
export async function devLoginAvailable(): Promise<boolean> {
  try {
    const res = await fetch("/api/auth/status", { credentials: "include" });
    if (!res.ok) return false;
    const data = await res.json();
    return data?.dev_login === true;
  } catch {
    return false;
  }
}

export function isLumioDesktop() {
  return typeof window !== "undefined" && Boolean((window as { __lumioDesktop?: boolean }).__lumioDesktop);
}

function downloadName(href: string, header: string | null, fallback: string) {
  const match = /filename\*=UTF-8''([^;]+)|filename="([^"]+)"/i.exec(header || "");
  const named = decodeURIComponent(match?.[1] || match?.[2] || "");
  if (named) return named;
  if (fallback) return fallback;
  try {
    const last = new URL(href, window.location.origin).pathname.split("/").pop() || "";
    return decodeURIComponent(last) || "download";
  } catch {
    return "download";
  }
}

/** Save a chat file. The desktop webview swallows same-site window.open, so that app hands the link to the system browser. */
export async function saveDownload(href: string, filename = "") {
  const url = (href || "").trim();
  if (!url || typeof window === "undefined") return;
  const tauri = (window as { __TAURI__?: { core?: { invoke?: (name: string, args: { url: string }) => Promise<unknown> } } }).__TAURI__?.core;
  if (isLumioDesktop() && tauri?.invoke && /^https?:\/\//i.test(url)) {
    await tauri.invoke("open_external", { url });
    return;
  }
  const res = await fetch(url, { credentials: "include" });
  if (!res.ok) throw new Error("Could not download this file");
  const blob = await res.blob();
  const objectUrl = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = objectUrl;
  link.download = downloadName(url, res.headers.get("content-disposition"), filename);
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1500);
}

export type TeachStart = { ok?: boolean; teaching?: boolean; max_seconds?: number; elapsed?: number; audio_optional?: boolean; skill_id?: string | null };

export async function startTeaching(agentId?: string, page?: { url?: string; title?: string }) {
  return agentAction("/api/skills/teach/start", "POST", {
    agent_id: agentId,
    page_url: page?.url || "",
    page_title: page?.title || "",
  }) as Promise<TeachStart>;
}

export async function stopTeaching(name?: string) {
  return agentAction("/api/skills/teach/stop", "POST", { name: name || "" }) as Promise<AgentSkill & { writing?: boolean; narrated?: boolean; recovered?: boolean }>;
}

export async function teachingStatus() {
  const res = await fetch("/api/skills/teach/status", { credentials: "include", cache: "no-store" });
  if (!res.ok) return { teaching: false } as { teaching: boolean; max_seconds?: number; elapsed?: number; remaining?: number };
  return res.json() as Promise<{ teaching: boolean; max_seconds?: number; elapsed?: number; remaining?: number }>;
}

/** File extension the API (and OpenAI transcription) accepts for a MediaRecorder blob type. */
export function audioExtension(type: string) {
  const base = (type || "").split(";")[0].trim().toLowerCase();
  if (base.endsWith("/webm")) return "webm";
  if (base.endsWith("/ogg")) return "ogg";
  if (base === "audio/aac" || base === "audio/x-m4a") return "m4a";
  if (base.endsWith("/mpeg")) return "mp3";
  if (base.endsWith("/wav")) return "wav";
  return "mp4"; // iOS Safari records audio/mp4 (AAC)
}

/** Upload one narration clip recorded while teaching. offsetMs = when the clip started, since teaching began. */
export async function uploadNarration(blob: Blob, offsetMs: number, index = 0) {
  const form = new FormData();
  form.append("audio", blob, `narration-${index}.${audioExtension(blob.type)}`);
  form.append("offset_ms", String(Math.max(0, Math.round(offsetMs))));
  const res = await fetch("/api/skills/teach/audio", { method: "POST", credentials: "include", body: form });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "Could not upload the narration"));
  return data as { ok: boolean; clips: number };
}

export async function deleteGroup(id: string) {
  const res = await fetch(`/api/agents/groups/${id}`, { method: "DELETE", credentials: "include" });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Could not delete group");
  return res.ok;
}

export const LAST_AGENT_KEY = "assistant.lastAgent";
export const LAST_GROUP_KEY = "assistant.lastGroup";

/** Stands in for an agent id for the Chat page: its own window beside the agents (docs/CHAT.md). */
export const MAIN_CHAT = "main";

/** The window a chat is listed in: the Chat page, its agent or its group. */
export function windowOf(s: { agent_id?: string | null; group_id?: string | null; channel?: string }) {
  if (s.group_id) return { agent: null, group: s.group_id };
  return { agent: s.channel === MAIN_CHAT ? MAIN_CHAT : s.agent_id || null, group: null };
}

export function chatHref(opts: { agent?: string | null; group?: string | null; conversation?: string | null; fresh?: boolean } = {}) {
  const q = new URLSearchParams();
  if (opts.group) q.set("group", opts.group);
  else if (opts.agent && opts.agent !== MAIN_CHAT) q.set("agent", opts.agent);
  if (opts.conversation) q.set("c", opts.conversation);
  if (opts.fresh) q.set("new", "1");
  const search = q.toString();
  return search ? `/chat?${search}` : "/chat";
}

export function rememberScope(agentId?: string | null, groupId?: string | null) {
  if (typeof window === "undefined") return;
  if (groupId) {
    window.localStorage.setItem(LAST_GROUP_KEY, groupId);
    window.localStorage.removeItem(LAST_AGENT_KEY);
    return;
  }
  if (agentId) {
    window.localStorage.setItem(LAST_AGENT_KEY, agentId);
    window.localStorage.removeItem(LAST_GROUP_KEY);
  }
}

export function rememberedScope() {
  if (typeof window === "undefined") return { agent: "", group: "" };
  return {
    agent: window.localStorage.getItem(LAST_AGENT_KEY) || "",
    group: window.localStorage.getItem(LAST_GROUP_KEY) || "",
  };
}

let meInflight: Promise<Me | null> | null = null;

// Only a 401 means signed out. A server restart (a deploy) or a network blip answers 502/503 or nothing for a few
// seconds: retry instead of sending the user to the sign-in page.
async function fetchMe(): Promise<Me | null> {
  for (let attempt = 0; ; attempt++) {
    try {
      const res = await fetch("/api/me", { credentials: "include", signal: AbortSignal.timeout(8000) });
      if (res.status === 401 || res.status === 403) return null;
      if (res.ok) {
        const user = await res.json();
        window.dispatchEvent(new Event("checkme-auth-ready"));
        return user;
      }
    } catch {
      // network error or timeout: try again
    }
    window.dispatchEvent(new Event("checkme-auth-retry"));
    await new Promise((resolve) => setTimeout(resolve, Math.min(15000, 2000 + attempt * 1000)));
  }
}

export async function getMe(): Promise<Me | null> {
  if (!meInflight) {
    meInflight = fetchMe().finally(() => {
      meInflight = null;
    });
  }
  return meInflight;
}

export async function listSessions(): Promise<ChatSessionRow[]> {
  const res = await fetch("/api/chat/sessions", { credentials: "include" });
  if (!res.ok) return [];
  const data = await res.json();
  return data.sessions || [];
}

export async function loadSession(id: string) {
  const res = await fetch(`/api/chat/sessions/${id}`, { credentials: "include" });
  if (!res.ok) return null;
  return res.json();
}

export async function deleteSession(id: string) {
  const res = await fetch(`/api/chat/sessions/${id}`, { method: "DELETE", credentials: "include" });
  return res.ok;
}

export type InboxAlert = {
  id: string;
  subject: string;
  from: string;
  date: string;
  classification: string;
  unread?: boolean;
  seen?: boolean;
  recipient_role?: string;
};

export type InboxBadge = {
  count: number;
  pending: number;
  items: InboxAlert[];
  inbox?: any[];
  connected?: boolean;
};

export type UploadedFile = {
  key: string;
  filename: string;
  content_type?: string;
  kind?: string;
  size?: number;
  download_url?: string;
  preview_url?: string;
  previewable?: boolean;
  extracted_text?: string;
};

export async function uploadFiles(files: File[]): Promise<UploadedFile[]> {
  if (!files.length) return [];
  const body = new FormData();
  for (const file of files) body.append("files", file);
  const res = await fetch("/api/files/upload", { method: "POST", credentials: "include", body });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Upload failed");
  return data.files || [];
}

export type RecentFile = { key: string; filename: string; at: string; mine: boolean; kind: string };

/** Files from this user's chats: attached by them or made by their agents. */
export async function recentFiles(q = ""): Promise<RecentFile[]> {
  const res = await fetch(`/api/files/recent?q=${encodeURIComponent(q)}`, { credentials: "include" });
  if (!res.ok) throw new Error("Couldn't load your files.");
  return (await res.json()).files || [];
}

export async function reuseFile(file: RecentFile): Promise<UploadedFile> {
  const res = await fetch("/api/files/reuse", {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ key: file.key, filename: file.filename }),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Couldn't attach that file.");
  return data;
}

export function subscribeInbox(onData: (data: InboxBadge) => void): () => void {
  const es = new EventSource("/api/inbox/events");
  let fallback: number | null = null;
  const apply = (data: InboxBadge) => onData(data);
  const handler = (ev: MessageEvent) => {
    try {
      apply(JSON.parse(ev.data));
    } catch {
      /* ignore malformed frames */
    }
  };
  es.addEventListener("inbox", handler);
  es.onmessage = handler;
  es.onerror = () => {
    if (fallback != null) return;
    fallback = window.setInterval(() => {
      inboxBadge().then(apply);
    }, 3000);
  };
  es.onopen = () => {
    if (fallback == null) return;
    window.clearInterval(fallback);
    fallback = null;
  };
  return () => {
    es.close();
    if (fallback != null) window.clearInterval(fallback);
  };
}

function readBadge(data: Partial<InboxBadge> | null | undefined): InboxBadge {
  const count = Number(data?.count || 0);
  return {
    count,
    pending: Number(data?.pending ?? count),
    items: data?.items || [],
    inbox: data?.inbox,
    connected: data?.connected,
  };
}

export async function inboxBadge(): Promise<InboxBadge> {
  try {
    const res = await fetch("/api/inbox/badge", { credentials: "include" });
    if (!res.ok) return { count: 0, pending: 0, items: [] };
    return readBadge(await res.json());
  } catch {
    return { count: 0, pending: 0, items: [] };
  }
}

export async function markInboxSeen(): Promise<InboxBadge> {
  try {
    const res = await fetch("/api/inbox/seen", { method: "POST", credentials: "include" });
    if (!res.ok) return { count: 0, pending: 0, items: [] };
    return readBadge(await res.json());
  } catch {
    return { count: 0, pending: 0, items: [] };
  }
}

export function initials(name?: string, email?: string) {
  const src = (name || email || "A").trim();
  const parts = src.split(/[\s.@]+/).filter(Boolean);
  return `${(parts[0]?.[0] || "A")}${(parts[1]?.[0] || "")}`.toUpperCase();
}

export function relativeTime(iso?: string) {
  if (!iso) return "";
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return "";
  const mins = Math.max(0, Math.round((Date.now() - then) / 60000));
  if (mins < 1) return "Just now";
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.round(mins / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.round(hours / 24);
  if (days < 7) return `${days}d ago`;
  return new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short" });
}

export function errorFromQuery(search: string) {
  const q = new URLSearchParams(search);
  const err = q.get("error");
  if (!err) return "";
  const map: Record<string, string> = {
    invalid_state: "Sign-in expired. Try again.",
    oauth_failed: "The provider refused sign-in. Check the OAuth app settings.",
    bad_client_secret:
      "Microsoft rejected the client secret. In Azure → App registrations → Certificates & secrets, create a new client secret and paste the Secret Value (the long string shown once), not the Secret ID (the GUID).",
    bad_redirect_uri:
      "Microsoft rejected the app or redirect URI. Add http://localhost:3000/api/auth/microsoft/callback under Azure Authentication → Redirect URIs (Web).",
    unauthorized_client:
      "Microsoft does not recognize this app for personal Outlook accounts. In Azure App registration Overview, copy the full Application (client) ID (8-4-4-4-12). Under Authentication, set Supported account types to “Accounts in any organizational directory and personal Microsoft accounts”, add redirect URI http://localhost:3000/api/auth/microsoft/callback, then update .env.",
    access_denied:
      "Google blocked the app because it is in Testing and this account is not a test user. Add the account under Google Auth Platform → Audience → Test users, then try again.",
    signin_required: "Sign in first, then connect the other account.",
    suspended: "This account is suspended. Contact the Lumio team.",
    signup_closed: "Lumio isn't open for new sign-ups yet. If you were invited, sign in with the address you were invited with.",
    account_linked_elsewhere: "That mailbox is already linked to another user.",
    missing_connector: "That MCP connection was not found.",
  };
  return map[err] || err.replaceAll("_", " ");
}

export type WhatsAppLink = {
  id: string;
  channel: string;
  address: string;
  display_name: string;
  sticky_agent: string | null;
  linked_at: string;
  last_inbound_at: string;
  window_open: boolean;
  queued: number;
};

export type WhatsAppStatus = { enabled: boolean; business_number: string; wa_link: string; links: WhatsAppLink[] };

export type WhatsAppCode = { code: string; message: string; expires_at: string; wa_link: string; business_number: string };

export async function whatsappStatus(): Promise<WhatsAppStatus | null> {
  const res = await fetch("/api/channels/whatsapp", { credentials: "include", cache: "no-store" });
  if (!res.ok) return null;
  return res.json() as Promise<WhatsAppStatus>;
}

export async function whatsappLinkCode(): Promise<WhatsAppCode> {
  const res = await fetch("/api/channels/whatsapp/link-code", { method: "POST", credentials: "include" });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "Could not create a link code"));
  return data as WhatsAppCode;
}

export async function whatsappUnlink(id: string) {
  const res = await fetch(`/api/channels/whatsapp/links/${encodeURIComponent(id)}`, { method: "DELETE", credentials: "include" });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "Could not disconnect WhatsApp"));
  return true;
}

// Routines: scheduled tasks per agent, their run history and the dashboard (apps/api/app/tasks; docs/ROUTINES.md).
export type Routine = {
  id: string;
  agent_id?: string | null;
  agent_name?: string;
  agent_color?: string;
  chat_session_id?: string | null;
  title: string;
  instruction: string;
  prompt: string;
  schedule_kind: string;
  schedule_label: string;
  next_run_at?: string | null;
  next_run_label: string;
  last_run_at?: string | null;
  last_run_label: string;
  last_result: string;
  last_error: string;
  status: string;
  connected_apps: string[];
  run_count: number;
};
export type RoutineRunStatus = "succeeded" | "failed" | "needs_approval";
export type RoutineRun = {
  id: string;
  task_id: string;
  task_title: string;
  agent_id?: string | null;
  agent_name: string;
  agent_color: string;
  session_id?: string | null;
  job_id?: string | null;
  status: RoutineRunStatus;
  trigger: "schedule" | "manual" | "earlier";
  started_at: string;
  started_label: string;
  duration_ms: number | null;
  result: string;
  error: string;
};
export type RoutineAgentStats = { agent_id: string | null; agent_name: string; agent_color: string; routines: number; active: number; succeeded: number; failed: number; needs_approval: number };
export type RoutineSummary = {
  days: number;
  runs: number;
  succeeded: number;
  failed: number;
  needs_approval: number;
  success_rate: number | null;
  routines: number;
  active: number;
  paused: number;
  last_failure: RoutineRun | null;
  agents: RoutineAgentStats[];
};

const qs = (params: Record<string, string | number | null | undefined>) => {
  const q = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== null && v !== undefined && v !== "") q.set(k, String(v));
  });
  const text = q.toString();
  return text ? `?${text}` : "";
};

export const listRoutines = (agentId?: string | null) => skillCall<{ tasks: Routine[] }>(`/api/tasks${qs({ agent_id: agentId })}`, {}, "Couldn't load routines");
export const routineSummary = (agentId?: string | null, days = 30) => skillCall<RoutineSummary>(`/api/tasks/summary${qs({ agent_id: agentId, days })}`, {}, "Couldn't load the dashboard");
export const routineRuns = (opts: { agentId?: string | null; status?: string; days?: number; taskId?: string; limit?: number } = {}) =>
  skillCall<{ runs: RoutineRun[] }>(
    `/api/tasks/runs${qs({ agent_id: opts.agentId, status: opts.status, days: opts.days ?? 30, task_id: opts.taskId, limit: opts.limit })}`,
    {},
    "Couldn't load run history",
  );
export const createRoutine = (prompt: string, agentId?: string | null) =>
  skillCall<Routine>("/api/tasks", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ prompt, agent_id: agentId || undefined }) }, "Couldn't schedule that");
export const routineRunNow = (id: string) => skillCall<Routine>(`/api/tasks/${id}/run`, { method: "POST" }, "Couldn't run it");
export const routineSetStatus = (id: string, status: "active" | "paused") =>
  skillCall<Routine>(`/api/tasks/${id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ status }) }, "Couldn't change it");
export const routineDelete = (id: string) => skillCall<{ ok: boolean }>(`/api/tasks/${id}`, { method: "DELETE" }, "Couldn't delete it");

// Quality loop: ratings on replies and how each agent is doing (apps/api/app/quality; docs/QUALITY.md).
export type QualityReasonKey = "wrong" | "incomplete" | "not_done" | "unwanted" | "slow" | "tone";
export const QUALITY_REASONS: { key: QualityReasonKey; label: string }[] = [
  { key: "wrong", label: "Wrong or made up" },
  { key: "incomplete", label: "Incomplete" },
  { key: "not_done", label: "Didn't do what I asked" },
  { key: "unwanted", label: "Did something I didn't want" },
  { key: "slow", label: "Too slow" },
  { key: "tone", label: "Wrong tone or style" },
];
export type ReplyRating = {
  id: string;
  rating: number;
  reasons: string[];
  reason_labels: string[];
  note: string;
  prompt: string;
  reply: string;
  tools: string[];
  session_id: string;
  request_id: string;
  agent_id: string | null;
  agent_name: string;
  agent_color: string;
  at: string;
};
export type QualitySummary = {
  days: number;
  up: number;
  down: number;
  satisfaction: number | null;
  routines: { succeeded: number; failed: number; success_rate: number | null };
  drafts: { unchanged: number; light: number; rewritten: number; sent: number; kept_rate: number | null };
  reasons: { reason: string; label: string; count: number }[];
  agents: { agent_id: string | null; agent_name: string; agent_color: string; up: number; down: number; satisfaction: number | null; routine_ok: number; routine_failed: number }[];
};
export const rateReply = (body: { session_id: string; request_id: string; rating: number; reasons?: string[]; note?: string; agent_id?: string }) =>
  skillCall<{ rating: number; lesson?: string | null }>("/api/quality/feedback", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }, "Couldn't save your rating");
export const sessionRatings = (sessionId: string) => skillCall<{ ratings: Record<string, number> }>(`/api/quality/feedback/session/${sessionId}`, {}, "Couldn't load ratings");
export const qualitySummary = (days = 30, agentId = "") => skillCall<QualitySummary>(`/api/quality/summary${qs({ days, agent_id: agentId })}`, {}, "Couldn't load quality");
export const qualityFeedback = (opts: { rating?: number; agentId?: string; days?: number } = {}) =>
  skillCall<{ feedback: ReplyRating[] }>(`/api/quality/feedback${qs({ rating: opts.rating, agent_id: opts.agentId, days: opts.days ?? 30 })}`, {}, "Couldn't load ratings");
export const qualityExport = (ids: string[] = [], days = 90) => skillCall<{ cases: unknown[] }>(`/api/quality/export${qs({ ids: ids.join(","), days })}`, {}, "Couldn't export");

// Learning loop: lessons agents propose from a thumbs-down; accepted ones go into the agent's prompt.
export type AgentLesson = {
  id: string;
  agent_id: string;
  agent_name: string;
  agent_color: string;
  text: string;
  why: string;
  status: "proposed" | "accepted" | "dismissed";
  source: "feedback" | "manual";
  feedback_id: string | null;
  at: string;
};
export const listLessons = (status = "", agentId = "") => skillCall<{ lessons: AgentLesson[] }>(`/api/quality/lessons${qs({ status, agent_id: agentId })}`, {}, "Couldn't load lessons");
export const acceptLesson = (id: string, text = "") =>
  skillCall<AgentLesson>(`/api/quality/lessons/${id}/accept`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }) }, "Couldn't accept the lesson");
export const dismissLesson = (id: string) => skillCall<{ ok: boolean }>(`/api/quality/lessons/${id}/dismiss`, { method: "POST" }, "Couldn't dismiss the lesson");
export const removeLesson = (id: string) => skillCall<{ ok: boolean }>(`/api/quality/lessons/${id}`, { method: "DELETE" }, "Couldn't remove the lesson");
export const addLesson = (agentId: string, text: string) =>
  skillCall<AgentLesson>("/api/quality/lessons", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ agent_id: agentId, text }) }, "Couldn't add the lesson");

// Watches: agents wake when a page changes or the inbox fills up (apps/api/app/automations/watches.py).
export type Watch = {
  id: number;
  name: string;
  trigger: string;
  trigger_type: "page" | "inbox" | "source";
  condition: string;
  action: string;
  enabled: boolean;
  agent_id: string | null;
  url?: string;
  secret?: string;
  watch: {
    source?: Omit<import("./components/SourceWatch").Config,"token"|"signing_key">;
    subscription?: string;
    via?: string;
    pushed_at?: string;
    every_minutes: number | null;
    checked_at: string | null;
    changed_at: string | null;
    fired: number;
    error: string;
    title: string;
    count: number | null;
    last_change: { added: string[]; removed: string[] } | null;
    baseline: boolean | null;
  };
};
export async function listWatches(agentId?: string | null) {
  const data = await skillCall<{ automations: (Watch & { trigger_type: string })[] }>(`/api/automations${qs({ agent_id: agentId })}`, {}, "Couldn't load watches");
  return data.automations.filter((a): a is Watch => a.trigger_type === "page" || a.trigger_type === "inbox" || a.trigger_type === "source");
}
export const createWatch = (body: { trigger_type: "page" | "inbox" | "source";
  source?: import("./components/SourceWatch").Config; name: string; trigger: string; action: string; condition?: string; every_minutes?: number; agent_id?: string | null }) =>
  skillCall<Watch>("/api/automations/watches", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }, "Couldn't create the watch");
export const renewWatchSecret = (id: number) =>
  skillCall<Watch>(`/api/automations/${id}/watch-secret`, { method: "POST" }, "Could not generate a secret");
export const checkWatch = (id: number) => skillCall<Watch>(`/api/automations/${id}/check`, { method: "POST" }, "Couldn't check it");
export const setWatchEnabled = (id: number, enabled: boolean) =>
  skillCall<Watch>(`/api/automations/${id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled }) }, "Couldn't change it");
export const deleteWatch = (id: number) => skillCall<{ ok: boolean }>(`/api/automations/${id}`, { method: "DELETE" }, "Couldn't delete it");

// Triggers: "before each meeting" and "when mail from X arrives" (apps/api/app/automations/triggers.py).
export type Trigger = {
  id: number;
  name: string;
  trigger: string;
  trigger_type: "meeting" | "mail" | "webhook";
  condition: string;
  action: string;
  enabled: boolean;
  requires_approval: boolean;
  agent_id: string | null;
};
export async function listTriggers(agentId?: string | null) {
  const data = await skillCall<{ automations: (Trigger & { trigger_type: string })[] }>(`/api/automations${qs({ agent_id: agentId })}`, {}, "Couldn't load triggers");
  return data.automations.filter((a): a is Trigger => a.trigger_type === "meeting" || a.trigger_type === "mail" || a.trigger_type === "webhook");
}
export const updateTrigger = (id: number, changes: Partial<Pick<Trigger, "enabled" | "requires_approval" | "name" | "action" | "condition" | "trigger">>) =>
  skillCall<Trigger>(`/api/automations/${id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(changes) }, "Couldn't change it");
export const deleteTrigger = (id: number) => skillCall<{ ok: boolean }>(`/api/automations/${id}`, { method: "DELETE" }, "Couldn't delete it");
export const routineEdit = (id: string, changes: { title?: string; instruction?: string }) =>
  skillCall<Routine>(`/api/tasks/${id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(changes) }, "Couldn't save it");

// ---- One approvals queue (docs/APPROVALS.md) ----
export type ApprovalKind = "plan" | "action" | "question" | "handoff" | "chat";
export type ApprovalItem = {
  id: string;
  kind: ApprovalKind;
  title: string;
  lines: string[];
  agent_id: string | null;
  agent_name: string;
  agent_color: string;
  agent_avatar: string;
  session_id: string | null;
  job_id: string | null;
  job_title?: string;
  token?: string;
  message_id?: number;
  options?: string[];
  since: string | null;
  expires_at?: number | null;
  expired?: boolean;
};
const JSON_POST = (body: unknown) => ({ method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
// A separate browser per agent (docs/AGENT_BROWSERS.md)
export type AgentBrowserState = { agent_id: string; mode: "shared" | "own"; saved_cookies: number; saved_at: string | null };
export const getAgentBrowser = (agentId: string) => skillCall<AgentBrowserState>(`/api/agent-browsers/${agentId}`, {}, "Couldn't load the browser setting");
export const setAgentBrowser = (agentId: string, mode: AgentBrowserState["mode"]) =>
  skillCall<AgentBrowserState>(`/api/agent-browsers/${agentId}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ mode }) }, "Couldn't change the browser");
export const resetAgentBrowser = (agentId: string) =>
  skillCall<AgentBrowserState>(`/api/agent-browsers/${agentId}/reset`, { method: "POST" }, "Couldn't sign it out");

// Per-agent budgets and limits (docs/BUDGETS.md)
export type AgentLimits = { daily_usd?: number; monthly_usd?: number; daily_tokens?: number; task_minutes?: number };
export type AgentBudget = {
  agent_id: string;
  limits: AgentLimits;
  today_usd: number;
  month_usd: number;
  today_tokens: number;
  tokens_month: number;
  unpriced: boolean;
  priced: boolean;
  over: "daily" | "monthly" | "tokens" | null;
};
export const getAgentBudget = (agentId: string) => skillCall<AgentBudget>(`/api/budgets/${agentId}`, {}, "Couldn't load limits");
export const setAgentLimits = (agentId: string, limits: { daily_usd: number | null; monthly_usd: number | null; daily_tokens: number | null; task_minutes: number | null }) =>
  skillCall<AgentBudget>(`/api/budgets/${agentId}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(limits) }, "Couldn't save the limits");

// Agent-to-agent handoffs (docs/HANDOFFS.md)
export type HandoffRule = { mode: "anyone" | "selected" | "nobody"; agents: string[] };
export type HandoffStatus = "sent" | "received" | "done" | "failed" | "cancelled" | "refused";
export type Handoff = {
  id: string;
  from_agent_id: string | null;
  to_agent_id: string | null;
  from_name: string;
  to_name: string;
  channel: "delegate" | "teammate";
  status: HandoffStatus;
  task: string;
  reply: string;
  reason: string;
  job_id: string | null;
  session_id: string | null;
  created_at: string | null;
  received_at: string | null;
  finished_at: string | null;
};
export const listHandoffs = (agentId?: string, limit = 20) =>
  skillCall<{ messages: Handoff[] }>(`/api/handoffs?limit=${limit}${agentId ? `&agent_id=${agentId}` : ""}`, {}, "Couldn't load handoffs");
export const setHandoffRule = (agentId: string, rule: HandoffRule) =>
  skillCall<{ agent_id: string; accepts_from: HandoffRule }>(`/api/handoffs/rules/${agentId}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(rule) }, "Couldn't save that");
export const decideApprovals = (decisions: { id: string; kind: ApprovalKind; job_id: string; token?: string; approve: boolean }[]) =>
  skillCall<{ results: { id: string; ok: boolean; error?: string; status?: string }[]; done: number }>("/api/approvals/decide", JSON_POST({ decisions }), "Couldn't apply that");
export const answerApproval = (job_id: string, text: string) => skillCall("/api/approvals/answer", JSON_POST({ job_id, text }), "Couldn't send the answer");
export const dismissChatApproval = (message_id: number, token: string) => skillCall("/api/approvals/dismiss", JSON_POST({ message_id, token }), "Couldn't decline it");
// ---- Needs you: everything waiting on the user in one list, most urgent first (docs/NEEDS_YOU.md) ----
export type NeedGroup = "approvals" | "replies" | "bills" | "goals";
export type NeedItem = Partial<Pick<ApprovalItem, "agent_id" | "agent_name" | "agent_color" | "agent_avatar" | "session_id" | "job_id" | "job_title" | "token" | "message_id" | "options" | "expired">> & {
  id: string;
  group: NeedGroup;
  kind: "plan" | "action" | "chat" | "question" | "handoff" | "run" | "request" | "mail" | "promise" | "bill" | "checkin" | "goal" | "proposal";
  title: string;
  who: string;
  why: string;
  quote: { from: string; at: string; text: string } | null;
  lines: string[];
  text: string;
  since: string | null;
  due_at: string | null;
  expires_at: number | null;
  href: string;
  mail_id?: string;
  draft?: string;
  run_id?: string;
  review_id?: string;
  record_id?: number;
  goal_id?: string;
};
export type Needs = { items: NeedItem[]; count: number; counts: Record<NeedGroup, number> };
export const NEEDS_EVENT = "lumio-needs";
export const listNeeds = () => skillCall<Needs>("/api/needs", {}, "Couldn't load what needs you");
export const needsCount = () => skillCall<{ count: number }>("/api/needs/count", {}, "");
export const needLater = (id: string) => skillCall<{ until: string }>("/api/needs/later", JSON_POST({ id }), "Couldn't put it off");
export const finishTodo = (kind: "commitment" | "bill", id: number) => skillCall(`/api/digest/todo/${kind}/${id}/done`, { method: "POST" }, "Couldn't mark it as done");
export const decideRun = (id: string, approve: boolean) => skillCall(`/api/workflows/runs/${id}/decision`, JSON_POST({ approve }), "Couldn't apply that");
export const setGoalStatus = (id: string, status: "active" | "retired") =>
  skillCall(`/api/goals/${id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ status }) }, "Couldn't change the goal");
export const answerGoalProposal = (id: number, yes: boolean) => skillCall(`/api/goals/proposals/${id}/${yes ? "accept" : "dismiss"}`, { method: "POST" }, "Couldn't apply that");
export const mailAct = <T,>(id: string, path: "send" | "rephrase" | "alert" | "delete", body: Record<string, unknown> = {}) =>
  skillCall<T>(`/api/inbox/${id}/${path}`, JSON_POST(body), "That didn't work. Try again, or open it in the inbox.");
export type WorkingRow = { id: string; agent_id: string | null; agent_name: string; agent_color: string; agent_avatar: string; detail: string; href: string };
export const loadWorking = () => skillCall<{ working: WorkingRow[] }>("/api/today", {}, "").then((d) => d.working || []);

/** Say something in a chat that isn't open here (answering a goal's check-in). Settles when the reply is ready. */
export async function sayInChat(message: string, sessionId: string, agentId?: string | null) {
  await chatTurn({ message, session_id: sessionId, agent_id: agentId || null }, "Couldn't send your answer");
}

async function chatTurn(body: Record<string, unknown>, fallback: string): Promise<string> {
  const res = await fetch("/api/chat", { method: "POST", credentials: "include", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const raw = (await res.text()).trim();
  let data: any = {};
  try {
    data = raw ? JSON.parse(raw) : {};
  } catch {
    /* heartbeat-only or non-JSON */
  }
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : fallback);
  return String(data.text || "");
}

/** Approve a chat approval the same way the chat does: a plain "Yes" with its token, sent into that chat. */
export const approveChatApproval = (item: Pick<NeedItem, "session_id" | "agent_id" | "token">) =>
  chatTurn({ message: "Yes", mode: "interrupt", session_id: item.session_id, agent_id: item.agent_id, confirmations: [{ token: item.token }] }, "Couldn't approve it");

// ---------------------------------------------------------------- Workflows (docs/AGENT_BUILDER.md)

export type WorkflowMode = "flow" | "single" | "sequential" | "parallel" | "router" | "supervisor";
export type StepScope = { connectors?: string[]; skills?: string[]; apis?: string[]; knowledge?: string[] };
/** The model one step runs on: Lumio's small model, or a model on one of the user's own keys. */
export type StepModel = { use?: "fast"; key_id?: string; model?: string };
/** What a user's agent steps can plug in (GET /workflows/plugins). */
export type StepPlugins = {
  agents: { id: string; name: string; title: string; default: boolean }[];
  tools: { id: string; slug: string; name: string; database: boolean }[];
  apis: { id: string; name: string; database: boolean }[];
  knowledge: { id: string; name: string; description: string }[];
  channels: { id: string; name: string; available: boolean; linked: boolean }[];
  workflows: { id: string; name: string }[];
  models: { id: string; label: string; hint: string; provider: string; models: string[] }[];
  agent_models: Record<string, string>;
  default_model: string;
};
export type StepCondition = { type: "contains" | "not_contains" | "field" | "judge"; value?: string; path?: string; op?: string };
export type StepForEach = { from: "previous" | "input"; path?: string; max?: number; concurrency?: number };
export type WorkflowStep = {
  id?: string;
  name: string;
  agent_id?: string | null;
  role?: string;
  /** The one app, database or API this step works in, by name. */
  app?: string;
  instruction: string;
  scope?: StepScope;
  condition?: StepCondition | null;
  output_schema?: Record<string, any> | null;
  for_each?: StepForEach | null;
  retry?: { attempts: number; backoff_s?: number } | null;
  /** agent (default) or a step that doesn't call an agent (docs/AGENT_BUILDER.md "Steps without an agent"). */
  type?: WorkflowStepType;
  config?: WorkflowBlockConfig;
  model?: StepModel | null;
  /** Agents this step may hand part of its work to. */
  handoff?: string[];
  /** In a flow: what this step runs after. `port` is the way out of a step that branches. */
  after?: WorkflowAfter[];
  /** In a flow: "continue" lets the run go on when this step fails. */
  on_error?: "continue";
};
export type WorkflowAfter = { from: string; port?: string };
export type WorkflowStepType = "agent" | "prompt" | "filter" | "api" | "code" | "transform" | "dedup" | "sub_workflow" | "merge" | "if" | "switch";
export type WorkflowBlockConfig = {
  method?: string; url?: string; body?: string; batch?: boolean; verify?: boolean;
  code?: string;
  from?: string | string[];
  pick?: string;
  rename?: Record<string, string>;
  template?: string;
  path?: string;
  key?: string;
  how?: "concat" | "object" | "zip";
  workflow_id?: string;
  condition?: StepCondition | null;
  instruction?: string;
  cases?: { id: string; name: string; when?: string }[];
  /** if and prompt: work row by row. */
  each?: boolean;
  prompt?: string;
  fields?: Record<string, { type: string; enum?: string[]; description?: string }>;
  where?: StepCondition[];
  sort?: string;
  order?: "asc" | "desc";
  limit?: number;
};
export type WorkflowNote = { text: string; at?: string; run_id?: string | null };
export type WorkflowSchedule = { kind: "interval" | "daily" | "weekdays" | "weekly"; at?: string; weekday?: number; every_minutes?: number };
export type WorkflowTrigger = {
  type: "manual" | "schedule" | "webhook" | "mail" | "meeting" | "page";
  schedule?: WorkflowSchedule;
  sender?: string;
  minutes?: number;
  url?: string;
  every_minutes?: number;
  phrase?: string;
};
export type WorkflowDeliver = { on?: "always" | "success" | "failure"; email?: boolean; channel?: boolean; channels?: string[]; teams?: string; teams_url?: string; slack?: string; webhook_url?: string; slack_url?: string };
export type StepRecord = {
  backend?: string; sending?: boolean;
  id: string;
  name: string;
  kind: "step" | "merge" | "router" | "supervisor" | "delegation" | "item";
  items?: StepRecord[];
  data?: any;
  attempts?: number;
  skip_reason?: string;
  condition_result?: { ran: boolean; reason: string };
  agent_id?: string | null;
  task?: string;
  decision?: { step: string; reason: string };
  decisions?: { round: number; action: "delegate" | "finish"; reason: string; tasks?: { worker: string; task: string }[] }[];
  status: "pending" | "running" | "retrying" | "succeeded" | "failed" | "skipped" | "needs_approval";
  input?: string;
  output?: string;
  error?: string;
  used_tools?: string[];
  session_id?: string | null;
  job_id?: string;
  type?: WorkflowStepType;
  note?: string;
  child_run?: string;
  started_at?: string | null;
  finished_at?: string | null;
  duration_ms?: number | null;
};
export type WorkflowRun = {
  id: string;
  workflow_id: string;
  trigger: "manual" | "schedule" | "webhook" | "mail" | "meeting" | "page" | "workflow";
  status: "queued" | "running" | "succeeded" | "failed" | "needs_approval" | "awaiting_approval" | "waiting_approval" | "declined" | "expired";
  deliveries?: { to: string; ok: boolean; detail: string; at?: string }[];
  input: string;
  output: string;
  error: string;
  steps: StepRecord[];
  started_at?: string | null;
  finished_at?: string | null;
  created_at?: string | null;
  duration_ms?: number | null;
};
export type Workflow = {
  id: string;
  name: string;
  description: string;
  mode: WorkflowMode;
  steps: WorkflowStep[];
  merge: WorkflowStep | null;
  trigger: WorkflowTrigger;
  trigger_label: string;
  webhook_url: string | null;
  webhook_ready: boolean;
  webhook_secret?: string;
  template_key: string;
  enabled: boolean;
  /** A draft proposed in chat: off and unable to run until Save & enable on its chat card. */
  proposed?: boolean;
  next_run_at: string | null;
  last_run_at: string | null;
  last_run?: WorkflowRun | null;
  options?: {
    memory?: boolean;
    approve_before_run?: boolean;
    deliver?: WorkflowDeliver;
    budget?: { runs_per_day?: number; turns_per_run?: number };
    /** Canvas positions by node id (trigger, result, step ids, merge/router/supervisor). */
    layout?: Record<string, { x: number; y: number }>;
  };
  notes?: WorkflowNote[];
};
export type WorkflowTemplate = {
  key: string;
  category: string;
  name: string;
  summary: string;
  mode: WorkflowMode;
  trigger: string;
  needs: string[];
  sample_input: string;
  steps: string[];
  apps?: string[];
};

async function wfJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    credentials: "include",
    ...init,
    headers: init?.body ? { "Content-Type": "application/json", ...(init?.headers || {}) } : init?.headers,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "Something went wrong. Try again."));
  return data as T;
}

export const workflowsApi = {
  list: () => wfJson<{ workflows: Workflow[] }>("/api/workflows").then((d) => d.workflows),
  templates: () => wfJson<{ templates: WorkflowTemplate[]; categories: string[] }>("/api/workflows/templates"),
  get: (id: string) => wfJson<Workflow>(`/api/workflows/${id}`),
  create: (body: Partial<Workflow>) => wfJson<Workflow>("/api/workflows", { method: "POST", body: JSON.stringify(body) }),
  plugins: () => wfJson<StepPlugins>("/api/workflows/plugins"),
  /** A workflow from a sentence: saved as a proposal (off until turned on). */
  draft: (prompt: string) => wfJson<{ workflow: Workflow; summary: string; needs: string[] }>("/api/workflows/draft", { method: "POST", body: JSON.stringify({ prompt }) }),
  /** A change to the open workflow: returned, not saved. */
  redraft: (prompt: string, current: Partial<Workflow>) =>
    wfJson<{ body: Partial<Workflow>; summary: string; needs: string[] }>("/api/workflows/draft", { method: "POST", body: JSON.stringify({ prompt, current }) }),
  enable: (id: string) => wfJson<Workflow>(`/api/workflows/${id}/enable`, { method: "POST" }),
  fromTemplate: (template: string) => wfJson<Workflow>("/api/workflows/from-template", { method: "POST", body: JSON.stringify({ template }) }),
  update: (id: string, body: Partial<Workflow>) => wfJson<Workflow>(`/api/workflows/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  remove: (id: string) => wfJson<{ ok: boolean }>(`/api/workflows/${id}`, { method: "DELETE" }),
  newSecret: (id: string) => wfJson<{ webhook_url: string; webhook_secret: string }>(`/api/workflows/${id}/webhook-secret`, { method: "POST" }),
  run: (id: string, input: string) => wfJson<WorkflowRun>(`/api/workflows/${id}/run`, { method: "POST", body: JSON.stringify({ input }) }),
  runs: (id: string) => wfJson<{ runs: WorkflowRun[] }>(`/api/workflows/${id}/runs`).then((d) => d.runs),
  getRun: (runId: string) => wfJson<WorkflowRun>(`/api/workflows/runs/${runId}`),
  stats: (days = 7) => wfJson<{ days: number; counts: Record<string, Record<string, number>> }>(`/api/workflows/stats?days=${days}`),
  exportJson: (id: string) => wfJson<Record<string, any>>(`/api/workflows/${id}/export`),
  importJson: (workflow: unknown) => wfJson<Workflow>("/api/workflows/import", { method: "POST", body: JSON.stringify({ workflow }) }),
  teams: () => wfJson<{ id: string; name: string; role: string }[]>("/api/teams"),
  share: (teamId: string, workflowId: string) =>
    wfJson<{ ok: boolean; id: string }>(`/api/teams/${teamId}/workflows`, { method: "POST", body: JSON.stringify({ workflow_id: workflowId }) }),
  decide: (runId: string, approve: boolean, action?: string, reviewId?: string) =>
    wfJson<WorkflowRun>(`/api/workflows/runs/${runId}/decision`, { method: "POST", body: JSON.stringify({ approve, api_action: action, review_id: reviewId }) }),
};

// ---------------------------------------------------------------- API connections (docs/AGENT_BUILDER.md)

export type ApiConnection = {
  id: string;
  name: string;
  slug: string;
  description: string;
  base_url: string;
  auth_header: string;
  has_secret: boolean;
  allowed_methods: string[];
  agent_ids: string[];
};
export type ApiConnectionBody = Partial<Omit<ApiConnection, "id" | "slug" | "has_secret">> & { auth_value?: string };

export const apiConnectionsApi = {
  list: () => wfJson<{ connections: ApiConnection[]; methods: string[] }>("/api/api-connections"),
  create: (body: ApiConnectionBody) => wfJson<ApiConnection>("/api/api-connections", { method: "POST", body: JSON.stringify(body) }),
  update: (id: string, body: ApiConnectionBody) => wfJson<ApiConnection>(`/api/api-connections/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  remove: (id: string) => wfJson<{ ok: boolean }>(`/api/api-connections/${id}`, { method: "DELETE" }),
  test: (id: string, path: string) =>
    wfJson<{ ok: boolean; status?: number; content_type?: string; preview?: string; error?: string }>(`/api/api-connections/${id}/test`, {
      method: "POST",
      body: JSON.stringify({ path }),
    }),
};

export type ConnectorSummary = { id: string; name: string; slug: string; kind: string; enabled: boolean };
export async function listConnectorSummaries(): Promise<ConnectorSummary[]> {
  const d = await wfJson<{ connectors: ConnectorSummary[] }>("/api/connectors").catch(() => ({ connectors: [] as ConnectorSummary[] }));
  return (d.connectors || []).filter((c) => c.slug !== "computer");
}

// ---- messaging channels (docs/CHANNELS.md) ----

export type ChannelCapabilities = {
  buttons: boolean;
  media: boolean;
  voice: boolean;
  typing: boolean;
  threads: boolean;
  reactions: boolean;
  window_hours: number;
  text_max: number;
  markup: string;
};

export type ChannelInfo = {
  id: string;
  label: string;
  enabled: boolean;
  default: boolean;
  capabilities: ChannelCapabilities;
  links: WhatsAppLink[];
  install?: boolean; // the platform has an "Add to <app>" install that links you in one step
};

export type ChannelsOverview = { default_channel: string; channels: ChannelInfo[] };

export type ChannelCode = {
  code: string;
  channel: string;
  message: string;
  expires_at: string;
  deep_link: string;
  instructions: string;
};

export async function channelsOverview(): Promise<ChannelsOverview | null> {
  const res = await fetch("/api/channels", { credentials: "include", cache: "no-store" });
  if (!res.ok) return null;
  return res.json() as Promise<ChannelsOverview>;
}

export async function setDefaultChannel(channel: string): Promise<string> {
  const res = await fetch("/api/channels/default", {
    method: "PUT",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ channel }),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "Could not change the default channel"));
  return String(data.default_channel || "");
}

export async function testDefaultChannel(): Promise<string> {
  const res = await fetch("/api/channels/default/test", { method: "POST", credentials: "include" });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "Could not send a test message"));
  return String(data.result || "");
}

export async function channelLinkCode(channel: string): Promise<ChannelCode> {
  const res = await fetch(`/api/channels/${encodeURIComponent(channel)}/link-code`, { method: "POST", credentials: "include" });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "Could not create a link code"));
  return data as ChannelCode;
}

export async function channelUnlink(channel: string, id: string) {
  const res = await fetch(`/api/channels/${encodeURIComponent(channel)}/links/${encodeURIComponent(id)}`, {
    method: "DELETE",
    credentials: "include",
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "Could not disconnect"));
  return true;
}

export async function channelInstallUrl(channel: string): Promise<string> {
  const res = await fetch(`/api/channels/${encodeURIComponent(channel)}/install`, { credentials: "include" });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "Could not start the install"));
  return String(data.url || "");
}

export type DecisionStats = {
  mode: "off" | "shadow" | "workflow" | "optimize" | `watch:${number}`;
  enabled: boolean;
  limit: number;
  counts: Record<string, number>;
  sample?: { answers?: Record<string, { value: string | boolean | number; confidence: number }> } | null;
};
export const decisionStats = (action?: string) =>
  skillCall<DecisionStats>("/api/quality/decisions", action ? {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action }),
  } : {}, "Decision settings are unavailable.");
