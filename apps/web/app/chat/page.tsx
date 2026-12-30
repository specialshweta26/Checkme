"use client";

import { ReadableValue, jsonOf } from "../components/ReadableValue";
import { WorkflowStepMessage } from "../components/WorkflowStepMessage";
import { WorkflowProposalCard, isWorkflowProposal } from "../components/WorkflowProposalCard";
import { FormEvent, Fragment, useEffect, useRef, useState, type CSSProperties } from "react";
import { dayLabel, msgFull, msgTime, replyDelay, startsNewDay } from "./time";
import { AttachmentWidget } from "../AttachmentWidget";
import { AppShell } from "../components/AppShell";
import { chatAttachments, ComputerIcon, computerFromMeta, ScreenRail } from "../components/ComputerPanel";
import { cardsFromMeta, ConnectCards } from "../components/ConnectCard";
import { mailRefsFromMeta } from "../components/EmailThread";
import { MailAnswer, ownFiles } from "../components/MailAnswer";
import { Followups } from "../components/Followups";
import { dismissFocusCard, focusCardDismissed, FocusOnboarding } from "../components/FocusCard";
import { AgentAvatar } from "../components/AgentAvatar";
import { AboutButton, RoutinesButton } from "../components/Routines";
import { ComposerMenu, PickChips, hint as pickHint, type Pick } from "../components/ComposerMenu";
import { ConversationGoal } from "../components/ConversationGoal";
import { BoardIcon, TaskBoard, useBoard } from "../components/TaskBoard";
import { ReplyFeedback } from "../components/ReplyFeedback";
import { JobTimeline } from "../components/JobTimeline";
import SkillFlow from "../components/SkillFlow";
import { Thinking } from "../components/Thinking";
import { ModelPicker } from "../components/ModelPicker";
import { VoiceButton } from "../components/VoiceButton";
import { performanceLabel, usageLabel, usageTitle } from "../usageLine";
import { TalkMode, allowSpeech, canTalk } from "../talk/TalkMode";
import { GetStarted, hasMailbox } from "../components/GetStarted";
import { PAGES } from "../components/pages";
import { announceWorkspaceChanged, chatHref, deleteSession, getMe, isLumioDesktop, listSessions, loadSession, MAIN_CHAT, rememberScope, saveDownload, uploadFiles, startTeaching, stopTeaching, type ChatSessionRow, type Me, type UploadedFile, type WorkspaceRoster, sessionRatings, windowOf } from "../lib";
import { BrandMark } from "../components/BrandMark";
import { ChatWindowActions } from "../components/ChatWindow";
import { ApprovalCard } from "../components/ApprovalCard";
import { ChatHome, STARTERS } from "../components/ChatHome";

const STORE = "assistant.session";

/** An answer's files that don't belong to one of its emails (those are shown under their email). */
function looseFiles(meta: any) {
  const files = chatAttachments(meta?.attachments);
  const own = ownFiles(files, mailRefsFromMeta(meta));
  return files.filter((f) => !own.includes(f));
}

function scopeKey(agentId?: string | null, groupId?: string | null) {
  if (groupId) return `g.${groupId}`;
  if (agentId) return `a.${agentId}`;
  return "";
}

function scopeStore(agentId?: string | null, groupId?: string | null) {
  const key = scopeKey(agentId, groupId);
  return key ? `${STORE}.${key}` : STORE;
}

// The conversation last opened for an agent or group on this device, and when. Stored as "<id>@<ms>"; older values
// are a bare id. When another conversation in that scope has had activity since (a scheduled run's result, or a
// message sent from another device), that one opens instead, so web and desktop land on the same conversation.
function rememberSession(agentId: string | null | undefined, groupId: string | null | undefined, id: string) {
  window.localStorage.setItem(scopeStore(agentId, groupId), `${id}@${Date.now()}`);
}

function rememberedSession(agentId?: string | null, groupId?: string | null): { id: string; at: number } | null {
  const raw = typeof window !== "undefined" ? window.localStorage.getItem(scopeStore(agentId, groupId)) : null;
  if (!raw) return null;
  const [id, at] = raw.split("@");
  return { id, at: Number(at) || 0 };
}

/** Which conversation to open: the remembered one, unless a newer one in the scope has had activity since. */
function chooseSession(scoped: ChatSessionRow[], stored: { id: string; at: number } | null, hinted?: string | null) {
  const newest = scoped[0];
  const kept = stored ? scoped.find((s) => s.id === stored.id) : undefined;
  if (stored && kept && newest && newest.id !== kept.id && Date.parse(newest.updated_at) > stored.at) return newest.id;
  return kept?.id || newest?.id || hinted || null;
}

/** A task typed on the Daily Digest. Cleared once, so opening that agent's chat sends it into the current thread. */
function takePendingTask(agentId?: string | null) {
  if (!agentId || typeof window === "undefined") return "";
  const raw = window.sessionStorage.getItem("lumio.pendingTask") || "";
  if (!raw) return "";
  try {
    const task = JSON.parse(raw) as { agentId?: string; text?: string };
    if (task.agentId !== agentId) return "";
    window.sessionStorage.removeItem("lumio.pendingTask");
    return (task.text || "").trim();
  } catch {
    window.sessionStorage.removeItem("lumio.pendingTask");
    return "";
  }
}

function newProgressId() {
  const rand = Math.random().toString(36).slice(2, 12);
  return `turn_${Date.now().toString(36)}${rand}`;
}

/**
 * Tools that drive the computer: when one runs, the live screen opens so the user can watch. web_fetch and
 * web_read read pages server-side, so they no longer open the screen.
 */
const COMPUTER_TOOL = /^(browser_|browse_|computer_|launch_app$|open_path$|request_takeover$)/;

function usesComputer(tools: string[]) {
  return tools.some((name) => COMPUTER_TOOL.test(name));
}

/**
 * Poll the API for live status lines (and the streaming reply draft) of one in-flight chat turn.
 * Returns a stop function.
 */
function pollProgress(
  progressId: string,
  onSteps: (steps: string[]) => void,
  everyMs = 700,
  onDone?: () => void,
  onTools?: (tools: string[]) => void,
  onDraft?: (draft: string) => void,
) {
  let stopped = false;
  let last = 0;
  let lastDraft = "";
  let timer: number | undefined;
  const tick = async () => {
    if (stopped) return;
    try {
      const res = await fetch(`/api/chat/progress/${progressId}`, { credentials: "include", cache: "no-store" });
      if (res.ok) {
        const data = await res.json();
        const steps: string[] = (data.steps || []).map((s: any) => String(s?.text || "")).filter(Boolean);
        if (!stopped && steps.length !== last) {
          last = steps.length;
          onSteps(steps);
          const tools: string[] = (data.steps || []).map((s: any) => String(s?.tool || "")).filter(Boolean);
          if (tools.length) onTools?.(tools);
        }
        const draft = typeof data.draft === "string" ? data.draft : "";
        if (!stopped && draft !== lastDraft) {
          lastDraft = draft;
          onDraft?.(draft);
        }
        if (data.done) {
          onDone?.();
          return;
        }
      }
    } catch {
      // Status is best effort; the chat reply still arrives on the POST.
    }
    if (!stopped) timer = window.setTimeout(tick, everyMs);
  };
  timer = window.setTimeout(tick, 300);
  return () => {
    stopped = true;
    if (timer) window.clearTimeout(timer);
  };
}

/** True when the chat POST died in transit (Safari "Load failed", proxy 502/504, cut stream), not on the server. */
function lostInTransit(err: any) {
  return err instanceof TypeError || err?.lostInTransit === true;
}

function transitError(message: string) {
  const err: any = new Error(message);
  err.lostInTransit = true;
  return err;
}

/**
 * The POST for a turn was lost, but the turn keeps running on the server. Follow its progress id until it is
 * done, then load the stored session (retrying while the reply is still being saved). Returns null if the turn
 * could not be found in time.
 */
async function recoverTurn(progressId: string, knownSessionId: string | null, maxMs = 15 * 60 * 1000) {
  const started = Date.now();
  let sessionId = knownSessionId;
  let done = false;
  while (Date.now() - started < maxMs) {
    try {
      const res = await fetch(`/api/chat/progress/${progressId}`, { credentials: "include", cache: "no-store" });
      if (res.ok) {
        const data = await res.json();
        if (data.session_id) sessionId = String(data.session_id);
        if (data.done) done = true;
      }
    } catch {
      // Still offline; keep waiting.
    }
    if (done && sessionId) {
      const loaded = await loadSession(sessionId).catch(() => null);
      const last = loaded?.messages?.filter((m: any) => m.role === "assistant").slice(-1)[0];
      if (loaded?.messages && !last?.meta?.in_progress) return { sessionId, loaded };
    }
    await new Promise((r) => window.setTimeout(r, done ? 1500 : 3000));
  }
  return null;
}

function sessionInScopeRow(row: ChatSessionRow | undefined, agentId?: string | null, groupId?: string | null) {
  if (!row) return false;
  return !!(agentId || groupId) && scopeKey(windowOf(row).agent, windowOf(row).group) === scopeKey(agentId, groupId);
}

type Msg = { role: "user" | "assistant"; content: string; meta?: any };
type RunningTurn = { gen: number; abort?: AbortController; progressId?: string; sessionId?: string | null; agentId?: string | null };

/** The Chat page carries on with its last chat for this long; after that it opens on its home. */
const HOME_AFTER_MS = 30 * 60_000;
/** No status line or draft for this long: the status row says so and points at Stop / redirect. */
const STALL_MS = 120_000;

function lastUserText(messages: Msg[], before: number): string {
  for (let j = before - 1; j >= 0; j -= 1) {
    if (messages[j].role === "user") {
      const t = (messages[j].content || "").trim();
      return t && t !== "Continue" ? t : "";
    }
  }
  return "";
}
/** What was picked for the last user message before ``before``, so Retry repeats it. */
function lastUserPick(messages: Msg[], before: number): Pick | undefined {
  for (let j = before - 1; j >= 0; j -= 1) if (messages[j].role === "user") return messages[j].meta?.pick;
  return undefined;
}
type Confirm = { token: string; title: string; preview: any; kind?: string };
type AgentView = { sessionId: string | null; messages: Msg[]; pending: Confirm[] };

function pendingFor(messages: Msg[]): Confirm[] {
  const latest = [...messages].reverse().find((m) => m.role === "assistant" && Array.isArray(m.meta?.pending_confirms));
  return (latest?.meta?.pending_confirms || []) as Confirm[];
}

export default function ChatPage() {
  const [me, setMe] = useState<Me | null>(null);
  const [messages, setMessages] = useState<Msg[]>([]);
  const [text, setText] = useState("");
  const [sessionId, setSessionId] = useState<string | null>(null);
  // Thumbs up / down already given in this conversation: "<request_id>:<agent_id>" -> 1 | -1 (docs/QUALITY.md).
  const [ratings, setRatings] = useState<Record<string, number>>({});
  useEffect(() => {
    setRatings({});
    if (!sessionId) return;
    let live = true;
    sessionRatings(sessionId)
      .then((d) => live && setRatings(d.ratings || {}))
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [sessionId]);
  const [sessions, setSessions] = useState<ChatSessionRow[]>([]);
  const [pending, setPending] = useState<Confirm[]>([]);
  const [busyScopes, setBusyScopes] = useState<string[]>([]);
  const [progress, setProgress] = useState<Record<string, { steps: string[]; hint: string; draft?: string }>>({});
  const viewsRef = useRef<Record<string, AgentView>>({});
  const scopeRef = useRef("");
  const inflightRef = useRef<Set<string>>(new Set());
  const progressStopsRef = useRef<Record<string, () => void>>({});
  // The running turn per scope: lets Stop cancel it on the server, and a newer turn supersede an older one.
  const turnsRef = useRef<Record<string, RunningTurn>>({});
  const [stopping, setStopping] = useState<string[]>([]);
  const [stalled, setStalled] = useState<Record<string, boolean>>({});
  const [notice, setNotice] = useState("");
  const [reconnecting, setReconnecting] = useState(false);
  useEffect(() => {
    const retry = () => setReconnecting(true);
    const ready = () => setReconnecting(false);
    window.addEventListener("checkme-auth-retry", retry);
    window.addEventListener("checkme-auth-ready", ready);
    return () => {
      window.removeEventListener("checkme-auth-retry", retry);
      window.removeEventListener("checkme-auth-ready", ready);
    };
  }, []);
  const end = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLTextAreaElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const [uploads, setUploads] = useState<UploadedFile[]>([]);
  const [uploading, setUploading] = useState(0);
  const [pick, setPick] = useState<Pick>({}); // chosen in the + menu for the next message (components/ComposerMenu.tsx)
  const [uploadError, setUploadError] = useState("");
  const [watching, setWatching] = useState(false);
  // True once the running turn has called a computer tool (so the screen rail may boot the desktop).
  const [computerTurn, setComputerTurn] = useState(false);
  const [controlling, setControlling] = useState(false);
  const [teaching, setTeaching] = useState(false);
  const [screenOpen, setScreenOpen] = useState(false);
  const [screenFull, setScreenFull] = useState(false);
  const [wide, setWide] = useState(false); // room for the live screen beside the chat
  useEffect(() => {
    const at = window.matchMedia("(min-width: 1180px)");
    const read = () => setWide(at.matches && !isLumioDesktop());
    read();
    at.addEventListener("change", read);
    return () => at.removeEventListener("change", read);
  }, []);
  const [boardOpen, setBoardOpen] = useState(false);
  const [talking, setTalking] = useState(false);
  const [talkable, setTalkable] = useState(false);
  useEffect(() => setTalkable(canTalk()), []);
  const [agentId, setAgentId] = useState<string | null>(null);
  const [groupId, setGroupId] = useState<string | null>(null);
  const [roster, setRoster] = useState<WorkspaceRoster>({ agents: [], groups: [] });
  const [hello, setHello] = useState("Hello");
  const [focusHidden, setFocusHidden] = useState<Record<string, boolean>>({});

  async function refreshSessions() {
    setSessions(await listSessions());
  }

  function persistView(key: string, extra?: Partial<AgentView>) {
    if (!key) return;
    const prev = viewsRef.current[key];
    if (inflightRef.current.has(key) && prev && !extra) return;
    viewsRef.current[key] = {
      sessionId,
      messages,
      pending,
      ...extra,
    };
  }

  function showView(view: AgentView) {
    setSessionId(view.sessionId);
    setMessages(view.messages);
    setPending(view.pending);
  }

  async function openSession(id: string) {
    freshRef.current = "";
    const data = await loadSession(id);
    if (!data) return false;
    if (freshRef.current) return true; // New chat was pressed while this one loaded
    const sess = data.session || {};
    const nextGroup = windowOf(sess).group;
    const nextAgent = nextGroup ? null : windowOf(sess).agent || roster.default_agent_id || null;
    const nextMessages = (data.messages || [])
      .filter((m: Msg) => m.role === "user" || m.role === "assistant")
      .map((m: Msg) => ({ role: m.role, content: m.content || "", meta: m.meta }));
    const view = { sessionId: id, messages: nextMessages, pending: pendingFor(nextMessages) };
    viewsRef.current[scopeKey(nextAgent, nextGroup)] = view;
    showView(view);
    setGroupId(nextGroup);
    setAgentId(nextAgent);
    rememberScope(nextAgent, nextGroup);
    rememberSession(nextAgent, nextGroup, id);
    if (typeof window !== "undefined") {
      window.history.replaceState(null, "", chatHref({ agent: nextAgent, group: nextGroup, conversation: id }));
    }
    resumeProgress(scopeKey(nextAgent, nextGroup), id, nextMessages);
    return true;
  }

  // The conversation a link asked for (?c=…), while and after it opens: the agent's newest chat must not replace it
  // when the list loads. Resolves to false when that chat no longer exists.
  const linkedRef = useRef<Promise<boolean> | null>(null);

  // A new chat (?new=1, or the open chat was just deleted): the scope whose last chat must not be reopened when its list loads.
  // ?new=1 stays in the address until the user sends something or opens another chat, so a reload (or a browser
  // waking a sleeping tab) stays on the new chat too.
  const freshRef = useRef("");
  // The first roster has chosen what to show; later ones only refresh the list and must not reopen a chat.
  const startedRef = useRef(false);

  function newChat() {
    const key = scopeKey(agentId, groupId);
    setSessionId(null);
    setMessages([]);
    setPending([]);
    setNotice("");
    setUploads([]);
    setWatching(false);
    setComputerTurn(false);
    setControlling(false);
    setScreenOpen(false);
    if (key && !inflightRef.current.has(key)) {
      viewsRef.current[key] = { sessionId: null, messages: [], pending: [] };
    }
    window.localStorage.removeItem(scopeStore(agentId, groupId));
    linkedRef.current = null;
    freshRef.current = key;
    window.history.replaceState(null, "", chatHref({ agent: agentId, group: groupId, fresh: true }));
    box.current?.focus();
  }

  useEffect(() => {
    setHello(greeting(me));
  }, [me]);

  // Web and desktop show the same chats. When this window comes back, and every 15 s while it is visible, re-read the
  // open chat, so a turn started, finished or stopped on the other device shows here too (docs/LLD.md "Turn status").
  const openSessionRef = useRef<string | null>(null);
  openSessionRef.current = sessionId;
  const reloadRef = useRef<(id: string | null) => Promise<void>>(async () => undefined);
  useEffect(() => {
    const sync = () => {
      if (document.visibilityState !== "visible") return;
      const id = openSessionRef.current;
      const key = scopeRef.current;
      if (!id || inflightRef.current.has(key)) return; // a turn this window is following updates itself
      void reloadRef.current(id).catch(() => undefined);
    };
    document.addEventListener("visibilitychange", sync);
    window.addEventListener("focus", sync);
    const timer = window.setInterval(sync, 15000);
    return () => {
      document.removeEventListener("visibilitychange", sync);
      window.removeEventListener("focus", sync);
      window.clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    getMe().then(async (u) => {
      if (!u) {
        window.location.replace("/login");
        return;
      }
      if (!u.timezone || u.timezone === "UTC") {
        await fetch("/api/me", {
          method: "PATCH",
          credentials: "include",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ timezone: "Asia/Kolkata" }),
        }).catch(() => undefined);
        u = { ...u, timezone: "Asia/Kolkata" };
      }
      setMe(u);
      const draftKey = "checkme.draft." + u.user_id;
      const rawDraft = window.sessionStorage.getItem(draftKey);
      if (rawDraft) {
        window.sessionStorage.removeItem(draftKey);
        try {
          const draft = JSON.parse(rawDraft);
          if (draft.agent === (new URLSearchParams(location.search).get("agent") || MAIN_CHAT) && typeof draft.text === "string") {
            if (draft.send) setAutoSend({ text: draft.text, agent: draft.agent });
            else {
              setText(draft.text);
              box.current?.focus();
            }
          }
        } catch { /* A stale draft should never interrupt chat. */ }
      }
      setSessions(await listSessions());
    });
    const q = new URLSearchParams(window.location.search);
    if (q.get("mcp") === "connected") setNotice("MCP connected. You can use it in this chat.");
    if (q.get("error")) setNotice(q.get("error")?.replaceAll("_", " ") || "");
    if (q.get("agent")) setAgentId(q.get("agent"));
    if (q.get("group")) {
      setGroupId(q.get("group"));
      setAgentId(null);
    }
    if (q.get("new") === "1") {
      freshRef.current = scopeKey(q.get("agent") || MAIN_CHAT, q.get("group"));
      setSessionId(null);
      setMessages([]);
      setPending([]);
      window.history.replaceState(null, "", chatHref({ agent: q.get("agent"), group: q.get("group"), fresh: true }));
    }
    // A link to one conversation (chatHref({ conversation }), e.g. from the admin test scenarios) opens it.
    const conversation = q.get("c") || q.get("conversation"); // notifications already on a phone may carry the older name
    if (conversation && /^[0-9a-f-]{36}$/i.test(conversation)) {
      const nudge = Number(q.get("nudge")) || null;
      linkedRef.current = (async () => {
        if (await openSession(conversation).catch(() => false)) return true;
        // That chat was deleted. A notification still opens on what it said; anything else on a new chat, never on another one.
        const res = await fetch("/api/nudges/open-chat", {
          method: "POST", credentials: "include", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ nudge_id: nudge, conversation }),
        }).catch(() => null);
        const next = res?.ok ? (await res.json().catch(() => null))?.session_id : null;
        if (next && (await openSession(next).catch(() => false))) return true;
        freshRef.current = scopeKey(q.get("agent") || MAIN_CHAT, q.get("group"));
        window.history.replaceState(null, "", chatHref({ agent: q.get("agent"), group: q.get("group"), fresh: true }));
        setNotice("That conversation was deleted, so this is a new chat.");
        return false;
      })();
    }
  }, []);

  useEffect(() => {
    if (!messages.length) return; // the home starts at its top
    const cards = document.querySelectorAll(".connect-card");
    const card = cards[cards.length - 1];
    if (card) {
      card.scrollIntoView({ behavior: "smooth", block: "center" });
      return;
    }
    end.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, pending, busyScopes]);

  // A page that already has the user's words (Goals: "Plan it with me") starts the new chat with them.
  const [autoSend, setAutoSend] = useState<{ text: string; agent: string } | null>(null);
  useEffect(() => {
    if (!autoSend || !me || agentId !== autoSend.agent || !roster.agents.some((a) => autoSend.agent === MAIN_CHAT || a.id === autoSend.agent)) return;
    setAutoSend(null);
    void send(autoSend.text, [], { agentId: autoSend.agent, sessionId: null, messages: [] });
  }, [autoSend, me, agentId, roster]);

  async function send(
    message: string,
    confirmations: any[] = [],
    opts: { resumeRequestId?: string; agentId?: string | null; sessionId?: string | null; messages?: Msg[]; spoken?: boolean; pick?: Pick } = {},
  ) {
    const sendAgent = opts.agentId !== undefined ? opts.agentId : agentId;
    const sendGroup = opts.agentId !== undefined ? null : groupId;
    const key = scopeKey(sendAgent, sendGroup);
    if ((!message.trim() && !uploads.length) || !key) return;
    if (freshRef.current) {
      freshRef.current = "";
      window.history.replaceState(null, "", chatHref({ agent: sendAgent, group: sendGroup }));
    }
    // A message while a turn runs interrupts and redirects it (the server stops the old turn and hands its
    // progress to the new one). Drop the old request here so only the newest turn updates this chat.
    const previous = turnsRef.current[key];
    if (busyScopes.includes(key) || previous?.abort) {
      previous?.abort?.abort();
      progressStopsRef.current[key]?.();
      delete progressStopsRef.current[key];
    }
    const gen = (previous?.gen || 0) + 1;
    const controller = new AbortController();
    let scopedSession =
      opts.sessionId !== undefined
        ? opts.sessionId
        : sessionInScopeRow(sessions.find((s) => s.id === sessionId), sendAgent, sendGroup)
          ? sessionId
          : null;
    if (!scopedSession && previous?.sessionId) scopedSession = previous.sessionId;
    if (!scopedSession && previous?.progressId) {
      // The first turn of a new chat is still running: redirect within its session, not a new one.
      try {
        const res = await fetch(`/api/chat/progress/${previous.progressId}`, { credentials: "include", cache: "no-store" });
        const data = res.ok ? await res.json() : {};
        if (data?.session_id) scopedSession = String(data.session_id);
      } catch {
        // Best effort.
      }
    }
    const pendingFiles = uploads;
    const userTurn: Msg = { role: "user", content: message || "Attached files", meta: { at: new Date().toISOString(), ...(pendingFiles.length ? { uploads: pendingFiles } : {}), ...(opts.pick ? { pick: opts.pick } : {}) } };
    const nextMessages = [...(opts.messages ?? messages), userTurn];
    setWatching(true);
    inflightRef.current.add(key);
    setBusyScopes((keys) => (keys.includes(key) ? keys : [...keys, key]));
    setMessages(nextMessages);
    persistView(key, { messages: nextMessages, pending: [] });
    setText("");
    setUploads([]);
    setUploadError("");
    const progressId = newProgressId();
    turnsRef.current[key] = { gen, abort: controller, progressId, sessionId: scopedSession, agentId: sendGroup ? null : sendAgent };
    setProgress((all) => ({ ...all, [key]: { steps: [], hint: message || "your files" } }));
    setStalled((all) => ({ ...all, [key]: false }));
    let screenShown = false;
    let lastChange = Date.now();
    const touched = () => {
      lastChange = Date.now();
      setStalled((all) => (all[key] ? { ...all, [key]: false } : all));
    };
    const stallTimer = window.setInterval(() => {
      if (Date.now() - lastChange > STALL_MS) setStalled((all) => (all[key] ? all : { ...all, [key]: true }));
    }, 10_000);
    const stopProgress = pollProgress(
      progressId,
      (steps) => {
        touched();
        setProgress((all) => (all[key] ? { ...all, [key]: { ...all[key], steps } } : all));
      },
      700,
      undefined,
      (tools) => {
        // Open the live computer once per turn when the agent starts using it (the user can close it again).
        if (screenShown || scopeRef.current !== key || !usesComputer(tools)) return;
        screenShown = true;
        setComputerTurn(true);
        setScreenOpen(true);
      },
      (draft) => {
        touched();
        setProgress((all) => (all[key] ? { ...all, [key]: { ...all[key], draft } } : all));
      },
    );
    progressStopsRef.current[key] = stopProgress;
    const superseded = () => turnsRef.current[key]?.gen !== gen;
    try {
      const res = await fetch("/api/chat", {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        signal: controller.signal,
        body: JSON.stringify({
          message,
          mode: "interrupt",
          resume_request_id: opts.resumeRequestId || null,
          session_id: scopedSession,
          confirmations,
          attachments: pendingFiles,
          agent_id: sendGroup || sendAgent === MAIN_CHAT ? null : sendAgent,
          channel: !sendGroup && sendAgent === MAIN_CHAT ? MAIN_CHAT : "",
          group_id: sendGroup,
          progress_id: progressId,
          spoken: opts.spoken || false,
          tool: opts.pick?.tool || "",
          app: opts.pick?.app || "",
          think: opts.pick?.think || false,
        }),
      });
      // Long turns stream whitespace heartbeats before the JSON reply; JSON.parse ignores leading spaces.
      const raw = (await res.text()).trim();
      let data: any = {};
      try {
        data = raw ? JSON.parse(raw) : {};
      } catch {
        if (res.status >= 500 || !raw) throw transitError(raw.slice(0, 280) || "Chat failed");
        throw new Error(raw.slice(0, 280) || "Chat failed");
      }
      if (!raw) throw transitError("Empty reply");
      if (!res.ok || data.stream_error) {
        const detail = typeof data.detail === "string" ? data.detail : data.detail?.[0]?.msg;
        throw new Error(detail || raw.slice(0, 280) || "Chat failed");
      }
      if (superseded()) return;
      if (data.workspace_changed) announceWorkspaceChanged();
      const loaded = data.session_id ? await loadSession(data.session_id).catch(() => null) : null;
      const peerTurns: Msg[] = (data.thread || [])
        .filter((item: any) => (item?.text || "").trim())
        .map((item: any) => ({
          role: "assistant" as const,
          content: item.text || "",
          meta: {
            at: new Date().toISOString(),
            agent_id: item.agent_id,
            agent_name: item.agent_name,
            agent_color: item.agent_color,
            agent_avatar: item.agent_avatar,
            peer: true,
            used_tools: item.used_tools,
            computer: item.computer,
            attachments: item.attachments,
          },
        }));
      const ownerTurn: Msg = {
        role: "assistant",
        content: data.text || "",
        meta: { ...data, at: new Date().toISOString(), connect_cards: cardsFromMeta(data) },
      };
      const doneMessages: Msg[] = loaded?.messages?.length
        ? loaded.messages
            .filter((m: Msg) => m.role === "user" || m.role === "assistant")
            .map((m: Msg) => ({ role: m.role, content: m.content || "", meta: m.meta }))
        : [...nextMessages, ownerTurn, ...peerTurns];
      const nextPending: Confirm[] = data.pending_confirms || [];
      const doneView: AgentView = { sessionId: data.session_id || sessionId, messages: doneMessages, pending: nextPending };
      viewsRef.current[key] = doneView;
      if (data.session_id) rememberSession(sendAgent, sendGroup, data.session_id);
      if (scopeRef.current === key) {
        showView(doneView);
        if (nextPending.some((p) => p.kind === "handoff" || p.preview?.kind === "handoff")) {
          setControlling(true);
          setScreenOpen(true);
        }
      }
      await refreshSessions();
    } catch (err: any) {
      // Stopped by the user or replaced by a newer message: whoever did that updates the chat.
      if (controller.signal.aborted || superseded()) return;
      // The connection dropped (e.g. mobile Safari's "Load failed"), but the server keeps working on the turn.
      // Follow it by progress id and show the stored reply instead of the raw network error.
      const inScope = sessionInScopeRow(sessions.find((s) => s.id === sessionId), sendAgent, sendGroup) ? sessionId : null;
      const recovered = lostInTransit(err) ? await recoverTurn(progressId, inScope) : null;
      if (superseded()) return;
      if (recovered) {
        const msgs: Msg[] = recovered.loaded.messages
          .filter((m: Msg) => m.role === "user" || m.role === "assistant")
          .map((m: Msg) => ({ role: m.role, content: m.content || "", meta: m.meta }));
        const view: AgentView = { sessionId: recovered.sessionId, messages: msgs, pending: pendingFor(msgs) };
        viewsRef.current[key] = view;
        rememberSession(sendAgent, sendGroup, recovered.sessionId);
        if (scopeRef.current === key) showView(view);
        await refreshSessions().catch(() => null);
      } else {
        const content = lostInTransit(err)
          ? "The connection dropped before the reply arrived. The task may still finish; reopen this chat in a moment to see it."
          : err.message || "Something went wrong";
        const failView: AgentView = {
          sessionId,
          messages: [...nextMessages, { role: "assistant", content, meta: { failed: true, can_continue: lostInTransit(err), at: new Date().toISOString() } }],
          pending: [],
        };
        viewsRef.current[key] = failView;
        if (scopeRef.current === key) showView(failView);
      }
    } finally {
      stopProgress();
      window.clearInterval(stallTimer);
      if (progressStopsRef.current[key] === stopProgress) delete progressStopsRef.current[key];
      // A newer turn in this chat (redirect) or the Stop button owns the busy state now.
      if (!superseded()) {
        delete turnsRef.current[key];
        setStalled((all) => ({ ...all, [key]: false }));
        setProgress((all) => {
          const next = { ...all };
          delete next[key];
          return next;
        });
        inflightRef.current.delete(key);
        setBusyScopes((keys) => keys.filter((k) => k !== key));
        if (scopeRef.current === key) {
          setWatching(false);
          setComputerTurn(false);
        }
      }
    }
  }

  async function reloadSession(id: string | null) {
    // A background job finished: pull its final reply into the open chat.
    if (!id) return;
    const loaded = await loadSession(id).catch(() => null);
    if (!loaded?.messages) return;
    const next: Msg[] = loaded.messages
      .filter((m: Msg) => m.role === "user" || m.role === "assistant")
      .map((m: Msg) => ({ role: m.role, content: m.content || "", meta: m.meta }));
    const at = windowOf(loaded.session || {});
    const key = scopeKey(at.agent, at.group);
    const view = { sessionId: id, messages: next, pending: pendingFor(next) };
    // This window may have gone to a new chat, or another one, while this one loaded: leave what it shows alone.
    const open = openSessionRef.current;
    const turn = inflightRef.current.has(key) ? turnsRef.current[key] : undefined;
    const left = scopeRef.current === key && (freshRef.current === key || (open ? open !== id : Boolean(turn) && turn?.sessionId !== id));
    if (!left) viewsRef.current[key] = view;
    const latestReply = [...next].reverse().find((m) => m.role === "assistant");
    if (!latestReply?.meta?.in_progress && progressStopsRef.current[key]) {
      progressStopsRef.current[key]();
      delete progressStopsRef.current[key];
      inflightRef.current.delete(key);
      setBusyScopes((keys) => keys.filter((item) => item !== key));
      if (scopeRef.current === key) {
        setWatching(false);
        setComputerTurn(false);
      }
    }
    if (left) return;
    if (scopeRef.current === key) showView(view);
    // A turn running elsewhere (the other device): follow it here too.
    if (!progressStopsRef.current[key]) resumeProgress(key, id, next);
  }
  reloadRef.current = reloadSession;

  /** Stop button: cancel the running turn (and its jobs) on the server, keep its partial output, free the composer. */
  async function stopTurn(key: string) {
    const turn = turnsRef.current[key];
    if (stopping.includes(key)) return;
    setStopping((keys) => [...keys, key]);
    const sid = turn?.sessionId || (scopeRef.current === key ? sessionId : null);
    let stoppedSession: string | null = sid;
    try {
      const res = await fetch("/api/chat/cancel", {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ progress_id: turn?.progressId || null, session_id: sid, agent_id: turn?.agentId && turn.agentId !== MAIN_CHAT ? turn.agentId : null }),
      });
      const data = await res.json().catch(() => ({}));
      if (data?.session_id) stoppedSession = String(data.session_id);
    } catch {
      // Offline: still free the composer; the server turn stops when it sees the next message or the flag.
    } finally {
      turn?.abort?.abort();
      progressStopsRef.current[key]?.();
      delete progressStopsRef.current[key];
      delete turnsRef.current[key];
      inflightRef.current.delete(key);
      setBusyScopes((keys) => keys.filter((k) => k !== key));
      setProgress((all) => {
        const next = { ...all };
        delete next[key];
        return next;
      });
      setStalled((all) => ({ ...all, [key]: false }));
      if (scopeRef.current === key) {
        setWatching(false);
        setComputerTurn(false);
      }
      setStopping((keys) => keys.filter((k) => k !== key));
    }
    if (stoppedSession) {
      const [agentPart, groupPart] = [turn?.agentId ?? agentId, groupId];
      rememberSession(agentPart, groupPart, stoppedSession);
      await reloadSession(stoppedSession);
      await refreshSessions().catch(() => null);
    }
  }

  function resumeProgress(key: string, id: string, loadedMessages: Msg[]) {
    // Only the chat's latest reply can still be running: an older one marked working is a dead turn (the server
    // settles it when the chat loads), and following it would show "working" forever.
    const latest = [...loadedMessages].reverse().find((m) => m.role === "assistant");
    const active = latest?.meta?.in_progress && latest?.meta?.progress_id ? latest : undefined;
    if (!active || progressStopsRef.current[key]) return;
    const progressId = String(active.meta.progress_id);
    turnsRef.current[key] = { gen: (turnsRef.current[key]?.gen || 0) + 1, progressId, sessionId: id, agentId: key === scopeKey(MAIN_CHAT) ? MAIN_CHAT : active.meta?.agent_id || null };
    const hint = [...loadedMessages].reverse().find((m) => m.role === "user")?.content || "your request";
    inflightRef.current.add(key);
    setBusyScopes((keys) => (keys.includes(key) ? keys : [...keys, key]));
    setProgress((all) => ({ ...all, [key]: { steps: [], hint } }));
    if (scopeRef.current === key) setWatching(true);
    const stop = pollProgress(
      progressId,
      (steps) => setProgress((all) => (all[key] ? { ...all, [key]: { ...all[key], steps } } : all)),
      700,
      () => {
        window.setTimeout(() => void reloadSession(id), 350);
      },
      undefined,
      (draft) => setProgress((all) => (all[key] ? { ...all, [key]: { ...all[key], draft } } : all)),
    );
    progressStopsRef.current[key] = stop;
  }

  async function removeChat(id: string) {
    await deleteSession(id);
    if (sessionId === id) newChat();
    await refreshSessions();
  }

  /** Something said in a voice conversation: a normal message in this chat, answered to be heard. */
  function say(words: string) {
    void send(words, approves(words) ? pending : [], { spoken: true });
  }

  function approves(words: string) {
    const reply = words.trim().toLowerCase().replace(/’/g, "'").replace(/\s+/g, " ").replace(/[.!]+$/g, "").trim();
    return pending.length > 0 && APPROVE_REPLIES.has(reply);
  }

  function sendComposerMessage() {
    // Only a plain yes on its own approves the prepared action. "ok, what would this change?" is a question, so it
    // is sent as a message and the card stays. The API applies the same rule (app/agent/approval.py).
    void send(text, approves(text) ? pending : [], { pick: activeGroup || !Object.keys(pick).length ? undefined : pick });
    setPick({});
  }

  async function addFiles(files: File[]) {
    if (!files.length) return;
    setUploadError("");
    setUploading((n) => n + files.length);
    try {
      const uploaded = await uploadFiles(files);
      setUploads((rows) => [...rows, ...uploaded]);
      box.current?.focus();
    } catch (err: any) {
      setUploadError(err.message || "Upload failed");
    } finally {
      setUploading((n) => n - files.length);
    }
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    sendComposerMessage();
  }

  const currentKey = scopeKey(agentId, groupId);
  scopeRef.current = currentKey;
  const busyHere = busyScopes.includes(currentKey);

  // The Chat page is its own window: the main agent answers in it, or, in a workflow step's chat, that step's agent.
  const onChatPage = !groupId && agentId === MAIN_CHAT;
  const answering = onChatPage ? sessions.find((s) => s.id === sessionId)?.agent_id || roster.default_agent_id : agentId;
  const activeAgent = roster.agents.find((a) => a.id === answering) || roster.agents.find((a) => a.id === roster.default_agent_id) || roster.agents[0];
  const nameOf = (id?: string | null, name?: string) => (onChatPage && (!id || id === roster.default_agent_id) ? "Lumio" : name || "");
  const activeGroup = roster.groups.find((g) => g.id === groupId) || null;
  const home = onChatPage && messages.length === 0 && !busyHere;
  const docked = screenOpen && wide && !screenFull && !teaching;
  const approvals = pending.filter((p) => !isWorkflowProposal(p));
  const board = useBoard(activeGroup ? null : sessionId, messages.length + (busyHere ? 0.5 : 0));
  const boardOpenCount = board.cards.filter((c) => c.status !== "done" && c.status !== "rejected").length;
  const boardLabel = `Task board${board.cards.length ? `, ${boardOpenCount} open` : ""}`;
  const boardAlert = board.cards.some((c) => c.status === "awaiting_approval");
  const screenName = onChatPage ? "Chat" : activeGroup?.name || activeAgent?.name || "Chat";
  const screenColor = activeGroup?.members[0]?.color || activeAgent?.color || "#f97316";
  const screenAvatar = activeGroup?.members[0]?.avatar || activeAgent?.avatar || "";
  const ownerName = activeGroup?.owner_id
    ? activeGroup.members.find((m) => m.id === activeGroup.owner_id)?.name
    : activeGroup?.members[0]?.name;
  const screenMeta = activeGroup
    ? [activeGroup.outcome, activeGroup.members.map((m) => m.name).join(" · "), ownerName ? `Owner: ${ownerName}` : ""]
        .filter(Boolean)
        .join(" · ")
    : onChatPage
      ? activeAgent && activeAgent.id !== roster.default_agent_id
        ? `With ${activeAgent.name}`
        : "Your goals, workflow runs and anything else"
      : activeAgent?.title || "";
  const showFocusCard = Boolean(
    !activeGroup &&
      !onChatPage &&
      activeAgent &&
      (activeAgent.kind || "custom") !== "default" &&
      !focusHidden[activeAgent.id] &&
      !focusCardDismissed(activeAgent.id),
  );

  function hideFocusCard(id: string) {
    dismissFocusCard(id);
    setFocusHidden((all) => ({ ...all, [id]: true }));
  }

  const scopedSessions = sessions.filter((s) => sessionInScopeRow(s, agentId, groupId));
  const computer = [...messages].reverse().map((m) => computerFromMeta(m.meta)).find(Boolean) || null;

  const windowActions = (
    <ChatWindowActions name={screenName} chats={scopedSessions} activeId={sessionId} onNew={newChat} onOpen={(id) => void openSession(id)} onDelete={(id) => void removeChat(id)} />
  );

  function selectAgent(id: string) {
    linkedRef.current = null;
    freshRef.current = "";
    persistView(scopeKey(agentId, groupId));
    setControlling(false);
    setWatching(false);
    setComputerTurn(false);
    setAgentId(id);
    setGroupId(null);
    rememberScope(id, null);
    if (typeof window !== "undefined") window.history.replaceState(null, "", chatHref({ agent: id }));
    const next = scopeKey(id, null);
    scopeRef.current = next;
    const cached = viewsRef.current[next];
    if (cached) {
      showView(cached);
      return;
    }
    showView({ sessionId: null, messages: [], pending: [] });
    void restoreScope(id, null, sessions, roster);
  }

  function selectGroup(id: string) {
    linkedRef.current = null;
    freshRef.current = "";
    persistView(scopeKey(agentId, groupId));
    setControlling(false);
    setWatching(false);
    setComputerTurn(false);
    setGroupId(id);
    setAgentId(null);
    rememberScope(null, id);
    if (typeof window !== "undefined") window.history.replaceState(null, "", chatHref({ group: id }));
    const next = scopeKey(null, id);
    scopeRef.current = next;
    const cached = viewsRef.current[next];
    if (cached) {
      showView(cached);
      return;
    }
    showView({ sessionId: null, messages: [], pending: [] });
    void restoreScope(null, id, sessions, roster);
  }

  async function restoreScope(nextAgent: string | null, nextGroup: string | null, rows: ChatSessionRow[], nextRoster: WorkspaceRoster) {
    const wanted = scopeKey(nextAgent, nextGroup);
    const linked = linkedRef.current;
    if (linked && (await linked) && linkedRef.current === linked) return;
    if (inflightRef.current.has(wanted) && viewsRef.current[wanted]) {
      if (scopeRef.current === wanted) showView(viewsRef.current[wanted]);
      return;
    }
    const scoped = rows.filter((s) => sessionInScopeRow(s, nextAgent, nextGroup));
    const hinted = nextGroup
      ? nextRoster.groups.find((g) => g.id === nextGroup)?.session_id
      : nextAgent === MAIN_CHAT
        ? nextRoster.chat_session_id
        : nextRoster.agents.find((a) => a.id === nextAgent)?.session_id;
    let pick = freshRef.current === wanted ? null : chooseSession(scoped, rememberedSession(nextAgent, nextGroup), hinted);
    // Coming back to the Chat page after a while opens its home, not the end of an old chat; that chat is under Past chats.
    const chosen = scoped.find((s) => s.id === pick);
    if (nextAgent === MAIN_CHAT && chosen && Date.now() - Date.parse(chosen.updated_at) > HOME_AFTER_MS && !window.sessionStorage.getItem("lumio.pendingTask")) pick = null;
    const apply = (view: AgentView) => {
      viewsRef.current[wanted] = view;
      if (scopeRef.current === wanted) showView(view);
    };
    let opened: Msg[] = [];
    let openedSession: string | null = null;
    if (pick) {
      const data = await loadSession(pick);
      if (freshRef.current === wanted) return; // New chat was pressed while the last one loaded
      if (data) {
        opened = (data.messages || [])
          .filter((m: Msg) => m.role === "user" || m.role === "assistant")
          .map((m: Msg) => ({ role: m.role, content: m.content || "", meta: m.meta }));
        openedSession = pick;
        apply({ sessionId: pick, messages: opened, pending: pendingFor(opened) });
        resumeProgress(wanted, pick, opened);
      } else {
        apply({ sessionId: null, messages: [], pending: [] });
      }
    } else {
      apply({ sessionId: null, messages: [], pending: [] });
    }
    const pendingTask = takePendingTask(nextAgent);
    if (pendingTask) {
      void send(pendingTask, [], { agentId: nextAgent, sessionId: openedSession, messages: opened });
    }
  }

  return (
    <AppShell
      me={me}
      current="chat"
      conversations={scopedSessions}
      threads={sessions}
      activeId={sessionId}
      activeAgentId={agentId}
      activeGroupId={groupId}
      busyScopes={busyScopes}
      headline={screenName}
      headlineMeta={screenMeta}
      headlineColor={onChatPage ? undefined : screenColor}
      headlineAvatar={screenAvatar}
      computerOpen={screenOpen}
      computerLive={Boolean(watching || controlling || computer?.live)}
      onToggleComputer={() => setScreenOpen((open) => !open)}
      board={activeGroup ? null : { open: boardOpen, label: boardLabel, alert: boardAlert, onToggle: () => setBoardOpen((v) => !v) }}
      onNewChat={newChat}
      onOpenChat={openSession}
      onDeleteChat={removeChat}
      onSelectAgent={selectAgent}
      onSelectGroup={selectGroup}
      onConversationCleared={(id) => {
        const key = scopeKey(id, null);
        viewsRef.current[key] = { sessionId: null, messages: [], pending: [] };
        window.localStorage.removeItem(scopeStore(id, null));
        if (scopeRef.current === key) {
          setSessionId(null);
          setMessages([]);
          setPending([]);
        }
        void refreshSessions();
      }}
      onRoster={(next) => {
        setRoster(next);
        const q = typeof window !== "undefined" ? new URLSearchParams(window.location.search) : null;
        const wantGroup = q?.get("group");
        const wantAgent = q?.get("agent");
        // AgentsNav calls the first render's copy of this function, so what is open now is read from the refs.
        const open = scopeRef.current;
        const stillThere = open === scopeKey(MAIN_CHAT) || next.agents.some((a) => scopeKey(a.id, null) === open) || next.groups.some((g) => scopeKey(null, g.id) === open);
        if (startedRef.current && stillThere && !window.sessionStorage.getItem("lumio.pendingTask")) return;
        startedRef.current = true;
        if (wantGroup && next.groups.some((g) => g.id === wantGroup)) {
          if (groupId !== wantGroup) {
            setGroupId(wantGroup);
            setAgentId(null);
            rememberScope(null, wantGroup);
            void restoreScope(null, wantGroup, sessions, next);
          }
          return;
        }
        if (wantAgent && next.agents.some((a) => a.id === wantAgent)) {
          const pending = typeof window !== "undefined" && window.sessionStorage.getItem("lumio.pendingTask");
          if (agentId !== wantAgent || groupId || pending) {
            setGroupId(null);
            setAgentId(wantAgent);
            rememberScope(wantAgent, null);
            void restoreScope(wantAgent, null, sessions, next);
          }
          return;
        }
        if (agentId || groupId) return;
        setAgentId(MAIN_CHAT);
        rememberScope(MAIN_CHAT, null);
        void restoreScope(MAIN_CHAT, null, sessions, next);
      }}
    >
      <div className={`workspace${docked ? " with-screen" : ""}`}>
      <div className={`chat${home ? " at-home" : ""}`}>
        <div className="chat-head">
          {activeGroup ? (
            <span className="group-stack chat-head-face" aria-hidden>
              {activeGroup.members.slice(0, 3).map((m) => (
                <AgentAvatar key={m.id} name={m.name} color={m.color} avatar={m.avatar} className="agent-avatar tiny" />
              ))}
            </span>
          ) : onChatPage ? (
            <BrandMark size={28} />
          ) : (
            <AgentAvatar name={screenName} color={screenColor} avatar={screenAvatar} className="agent-avatar chat-head-face" />
          )}
          <div className="chat-head-copy">
            <strong>{screenName}</strong>
            {screenMeta ? <span className="muted">{screenMeta}</span> : null}
          </div>
          {windowActions}
          <RoutinesButton className="chat-task-btn" agentId={activeGroup || onChatPage ? null : agentId} agentName={screenName} />
          <AboutButton className="chat-task-btn" agentId={activeGroup || onChatPage ? null : agentId} agentName={screenName} />
          {activeGroup ? null : (
            <button
              type="button"
              className={`chat-task-btn chat-board-btn${boardOpen ? " on" : ""}`}
              aria-label={boardLabel}
              aria-pressed={boardOpen}
              title="Task board"
              onClick={() => setBoardOpen((v) => !v)}
            >
              <BoardIcon />
              {boardAlert ? <span className="chat-board-dot" aria-hidden /> : null}
            </button>
          )}
          <button
            type="button"
            className={`chat-computer-btn${screenOpen ? " on" : ""}${watching || controlling || computer?.live ? " live" : ""}`}
            aria-label={screenOpen ? "Hide computer" : "Open computer"}
            aria-pressed={screenOpen}
            onClick={() => setScreenOpen((open) => !open)}
          >
            <ComputerIcon />
          </button>
        </div>
        <div className="chat-goal-slot">
          <div className="chat-window-bar">{windowActions}</div>
          {activeGroup ? null : <ConversationGoal sessionId={sessionId} refreshKey={messages.length + (busyHere ? 0.5 : 0)} />}
        </div>
        <div className="transcript">
          <div className="thread">
            {reconnecting && <p role="status">Reconnecting to Checkme…</p>}
            {notice ? <p className="notice">{notice}</p> : null}
            {home ? <ChatHome hello={hello} connected={hasMailbox(me)} /> : null}
            {messages.length === 0 && !busyHere && !activeGroup ? <GetStarted me={me} onPick={(p) => setText(p)} /> : null}
            {messages.length === 0 && !busyHere && showFocusCard && activeAgent ? (
              <FocusOnboarding
                agentId={activeAgent.id}
                userName={firstName(me)}
                agentName={activeAgent.name}
                agentTitle={activeAgent.title}
                agentColor={activeAgent.color}
                agentAvatar={activeAgent.avatar}
                disabled={busyHere}
                onPick={(prompt) => send(prompt)}
                onDismiss={() => hideFocusCard(activeAgent.id)}
              />
            ) : null}
            {messages.length === 0 && !busyHere && !showFocusCard && !onChatPage ? (
              <div className="welcome">
                <div className="welcome-head">
                  {activeGroup ? null : (
                    <span className="welcome-face">
                      <AgentAvatar name={activeAgent?.name || "Chief"} color={activeAgent?.color} avatar={activeAgent?.avatar} />
                    </span>
                  )}
                  <div>
                    <h1>{hello}</h1>
                    <p>
                      {activeGroup
                        ? `${firstName(me)} set this group up. The kickoff owner introduces proposed roles, then each bot replies as itself. @ one bot, or @everyone, and they talk to each other in this thread.`
                        : activeAgent?.suggested_tasks?.length
                          ? `${activeAgent.name} is ready to work. Pick a useful first task, or describe a different one below.`
                          : activeAgent?.kind !== "default" && activeAgent
                            ? `${activeAgent.name} is ready to help. Tell it what outcome you want, or choose an idea below.`
                            : "Hand something over, or start with one of these. I'll ask before anything is sent, booked or paid."}
                    </p>
                  </div>
                </div>
                <div className="hero-cards">
                  {activeGroup ? (
                    <>
                      {activeGroup.outcome ? (
                        <button className="hero-card" onClick={() => send(activeGroup.outcome || "")}>
                          <span className="mark" aria-hidden>{PAGES.goals.Icon({ size: 20 })}</span>
                          <strong>Start the group’s outcome</strong>
                          <span>{activeGroup.outcome} The kickoff owner can hand work to teammates and coordinate their replies here.</span>
                        </button>
                      ) : null}
                      <button
                        className="hero-card"
                        onClick={() =>
                          send("Hi team — please each reply with a one-line hello and what you're best at, so we know the group works.")
                        }
                      >
                        <span className="mark" aria-hidden>{PAGES.teams.Icon({ size: 20 })}</span>
                        <strong>Introduce the team</strong>
                        <span>Kickoff owner names who created the group and proposed roles. Each bot then says hello as itself.</span>
                      </button>
                      <button
                        className="hero-card"
                        onClick={() => send("@everyone Status from each of you — what you own and what's next.")}
                      >
                        <span className="mark" aria-hidden>{PAGES.chat.Icon({ size: 20 })}</span>
                        <strong>Ask everyone</strong>
                        <span>Each responsible bot replies in its own bubble. They can hand work to each other.</span>
                      </button>
                    </>
                  ) : activeAgent?.suggested_tasks?.length ? (
                    activeAgent.suggested_tasks.map((task) => (
                      <button key={task.title} className="hero-card" onClick={() => send(task.prompt)}>
                        <span className="mark" aria-hidden>{PAGES.ideas.Icon({ size: 20 })}</span>
                        <strong>{task.title}</strong>
                        <span>{task.prompt}</span>
                      </button>
                    ))
                  ) : activeAgent?.kind !== "default" && activeAgent ? (
                    <button className="hero-card" onClick={() => send(`Help me choose a useful first task for you as ${activeAgent.title || activeAgent.name}. Ask one or two questions to understand the outcome I want.`)}>
                      <span className="mark" aria-hidden>{PAGES.ideas.Icon({ size: 20 })}</span>
                      <strong>Choose a useful first task</strong>
                      <span>Start a conversation about the outcomes you want this agent to own.</span>
                    </button>
                  ) : (
                    <>
                      <button className="hero-card" onClick={() => send(STARTERS[0][1])}>
                        <span className="mark" aria-hidden>{PAGES.inbox.Icon({ size: 20 })}</span>
                        <strong>Brief me on today</strong>
                        <span>Mail, calendar and the decisions that can't wait.</span>
                      </button>
                      <button className="hero-card" onClick={() => send(STARTERS[1][1])}>
                        <span className="mark" aria-hidden>{PAGES.needs.Icon({ size: 20 })}</span>
                        <strong>What did I promise?</strong>
                        <span>Promises you made, and replies you're owed.</span>
                      </button>
                      <a className="hero-card" href={agentId && !activeGroup ? `/routines?agent=${agentId}` : "/routines"}>
                        <span className="mark" aria-hidden>{PAGES.routines.Icon({ size: 20 })}</span>
                        <strong>Do something later</strong>
                        <span>Pick a time, once or every week, and it runs by itself.</span>
                      </a>
                    </>
                  )}
                </div>
              </div>
            ) : null}
            {messages.map((m, i) => (
              <Fragment key={i}>
              {startsNewDay(messages, i) ? (
                <div className="day-divider" role="separator">
                  <span>{dayLabel(m.meta?.at)}</span>
                </div>
              ) : null}
              {m.role === "user" && m.meta?.workflow_step ? (
                <div className="turn">
                  <WorkflowStepMessage brief={m.meta.workflow_step} />
                </div>
              ) : m.role === "user" ? (
                <div className="turn user">
                  {m.meta?.uploads?.length ? (
                    <div className="user-files">
                      {m.meta.uploads.map((file: UploadedFile) => (
                        <button
                          key={file.key || file.filename}
                          type="button"
                          className="user-file"
                          onClick={() => file.download_url && void saveDownload(file.download_url, file.filename)}
                        >
                          <span className="user-file-mark" aria-hidden />
                          <span className="user-file-name">{file.filename}</span>
                        </button>
                      ))}
                    </div>
                  ) : null}
                  {m.content && m.content !== "Attached files" ? <div className="bubble">{m.content}</div> : null}
                  {m.meta?.pick ? <PickChips pick={m.meta.pick} /> : null}
                  {msgTime(m.meta?.at) ? (
                    <time className="turn-time" dateTime={String(m.meta.at)} title={msgFull(m.meta.at)}>
                      {msgTime(m.meta.at)}
                    </time>
                  ) : null}
                </div>
              ) : (
                <div className={`turn assistant${m.meta?.agent_name || !activeGroup ? " speaker" : ""}`}>
                  {(() => {
                    const responseColor = String(m.meta?.agent_color || activeAgent?.color || screenColor || "#f97316");
                    const responseName = nameOf(m.meta?.agent_id || answering, m.meta?.agent_name || (activeGroup ? "" : activeAgent?.name));
                    const responseAvatar = String(m.meta?.agent_avatar || (activeGroup ? "" : screenAvatar));
                    const tileStyle = { "--agent-response-color": responseColor } as CSSProperties;
                    return (
                      <>
                  {responseName ? (
                    <div className="agent-chip">
                      <AgentAvatar name={responseName} color={responseColor} avatar={responseAvatar} className="agent-avatar tiny" />
                      {responseName}
                    </div>
                  ) : null}
                    <div className="group-bubble" style={tileStyle}>
                      {m.meta?.workflow && jsonOf(m.content) !== undefined ? <ReadableValue value={jsonOf(m.content)} /> : <MailAnswer text={m.content} refs={mailRefsFromMeta(m.meta)} files={chatAttachments(m.meta?.attachments)} />}
                    </div>
                      </>
                    );
                  })()}
                  <ConnectCards
                    meta={m.meta}
                    agentId={m.meta?.agent_id || answering}
                    agentName={m.meta?.agent_name}
                  />
                  {m.meta?.task_state?.skill_name ? (
                    <div className="skill-used" title={(m.meta.task_state.notes || []).map((n: any) => n.text).join("\n")}>
                      Skill: {m.meta.task_state.skill_name}
                      {m.meta.task_state.step_count
                        ? ` · ${Math.min(m.meta.task_state.step_index || 0, m.meta.task_state.step_count)}/${m.meta.task_state.step_count} steps`
                        : ""}
                      {m.meta.task_state.status === "handed_off" ? " · handed over" : m.meta.task_state.status === "done" ? " · done" : ""}
                    </div>
                  ) : null}
                  {m.meta?.task_state?.flow?.nodes?.length ? (
                    <details className="skill-flow-turn">
                      <summary className="muted">Skill steps</summary>
                      <SkillFlow flow={m.meta.task_state.flow} compact />
                    </details>
                  ) : null}
                  {m.meta?.job?.id && !m.meta?.job_result ? (
                    <JobTimeline
                      jobId={String(m.meta.job.id)}
                      after={Number(m.meta.job_after) || 0}
                      onSettled={() => reloadSession(sessionId)}
                    />
                  ) : null}
                  {msgTime(m.meta?.at) && !m.meta?.in_progress ? (
                    <time className="turn-time" dateTime={String(m.meta.at)} title={msgFull(m.meta.at)}>
                      {msgTime(m.meta.at)}
                      {replyDelay(messages, i) ? ` · replied in ${replyDelay(messages, i)}` : ""}
                    </time>
                  ) : null}
                  {sourceLabel(m.meta) ? <div className="source-chip">{sourceLabel(m.meta)}</div> : null}
                  {usageLabel(m.meta?.usage) ? (
                    <div className="turn-usage" title={usageTitle(m.meta?.usage)}>
                      {m.meta?.usage?.partial && "Partial usage · "}{usageLabel(m.meta?.usage)}
                      {m.meta?.performance ? <span title="Database checkout includes connection setup. Connector time sums completed calls. Times may overlap."> · {performanceLabel(m.meta.performance)}</span> : null}
                    </div>
                  ) : null}
                  {i===messages.length-1 && m.role==="assistant" && !busyHere && !pending.length && !m.meta?.question && !m.meta?.failed && !m.meta?.stopped && !m.meta?.in_progress && !text && (
                    <Followups key={m.meta?.request_id || i} data={m.meta?.followups}
                      draft={value=>{setText(value);box.current?.focus()}}
                      make={(tool, ask) => void send(ask, [], { pick: activeGroup ? undefined : { tool } })} />)}
                  {sessionId && m.meta?.request_id && !m.meta?.in_progress && !(i === messages.length - 1 && busyHere) ? (
                    <ReplyFeedback
                      key={`${m.meta.request_id}:${m.meta.agent_id || ""}`}
                      sessionId={sessionId}
                      requestId={String(m.meta.request_id)}
                      agentId={m.meta.agent_id || null}
                      rating={ratings[`${m.meta.request_id}:${m.meta.agent_id || answering || ""}`] || 0}
                      onRated={(r) => setRatings((cur) => ({ ...cur, [`${m.meta.request_id}:${m.meta.agent_id || answering || ""}`]: r }))}
                    />
                  ) : null}
                  {looseFiles(m.meta).length ? <AttachmentWidget items={looseFiles(m.meta)} /> : null}
                  {i === messages.length - 1 && !busyHere && (m.meta?.can_continue || m.meta?.failed) ? (
                    <div className="turn-actions">
                      {m.meta?.can_continue ? (
                        <button
                          className="btn secondary small"
                          type="button"
                          onClick={() => send("Continue", [], m.meta?.request_id ? { resumeRequestId: String(m.meta.request_id) } : {})}
                        >
                          Continue
                        </button>
                      ) : null}
                      {lastUserText(messages, i) ? (
                        <button className="btn secondary small" type="button" onClick={() => send(lastUserText(messages, i), [], { pick: lastUserPick(messages, i) })}>
                          Retry
                        </button>
                      ) : null}
                    </div>
                  ) : null}
                  {m.meta?.clarify?.length ? (
                    <div className="chips" style={{ marginTop: 8 }}>
                      {m.meta.clarify.map((c: any) => (
                        <button key={c.id} className="chip" onClick={() => send(`Use @${c.slug || c.name} for that.`)}>
                          {c.name}
                        </button>
                      ))}
                    </div>
                  ) : null}
                </div>
              )}
              </Fragment>
            ))}
            {busyHere ? <Thinking
                steps={progress[currentKey]?.steps}
                draft={progress[currentKey]?.draft}
                stopping={stopping.includes(currentKey)}
                stalled={Boolean(stalled[currentKey])}
                listed={screenOpen && computerTurn}
              /> : null}
            <div ref={end} />
          </div>
        </div>
        <div className="chat-footer">
        {pending.filter(isWorkflowProposal).filter((p, i, all) => !all.slice(i + 1).some((q) => q.preview.id === p.preview.id)).map((p) => (
          <WorkflowProposalCard
            key={p.token}
            proposal={p.preview}
            onSave={() => {
              setPending((rows) => rows.filter((r) => r.token !== p.token));
              send("Go ahead", [p]);
            }}
            onDismiss={() => {
              setPending((rows) => rows.filter((r) => r.token !== p.token));
              send("Leave it");
            }}
          />
        ))}
        {approvals.length ? (
          <ApprovalCard
            items={approvals}
            busy={busyHere}
            onApprove={() => { setPending((rows) => rows.filter(isWorkflowProposal)); void send("Yes", approvals); }}
            onDecline={() => { setPending((rows) => rows.filter(isWorkflowProposal)); void send("Leave it"); }}
            onScreen={() => { setControlling(true); setScreenOpen(true); }}
          />
        ) : null}
        <div className="composer-wrap">
          {uploadError ? <p className="err">{uploadError}</p> : null}
          {activeGroup ? (
            <div className="composer-hint">
              <button type="button" onClick={() => setText((v) => (v ? `${v} @everyone` : "@everyone "))}>
                @everyone
              </button>
              {activeGroup.members.map((m) => (
                <button key={m.id} type="button" onClick={() => setText((v) => (v ? `${v} @${m.name}` : `@${m.name} `))}>
                  @{m.name}
                </button>
              ))}
            </div>
          ) : null}
          <form
            className="composer"
            onSubmit={onSubmit}
            onDragOver={(e) => e.dataTransfer.types.includes("Files") && e.preventDefault()}
            onDrop={(e) => {
              if (!e.dataTransfer.files.length) return;
              e.preventDefault();
              void addFiles(Array.from(e.dataTransfer.files));
            }}
          >
            {uploads.length || uploading || (!activeGroup && Object.keys(pick).length) ? (
              <div className="attach-chips">
                {activeGroup ? null : <PickChips pick={pick} onChange={setPick} />}
                {uploads.map((file) => (
                  <span key={file.key} className="attach-chip">
                    {file.kind === "image" && file.preview_url ? <img className="attach-chip-shot" src={file.preview_url} alt="" /> : <span className="user-file-mark" aria-hidden />}
                    <span className="attach-chip-name">{file.filename}</span>
                    <button type="button" aria-label={`Remove ${file.filename}`} onClick={() => setUploads((rows) => rows.filter((f) => f.key !== file.key))}>
                      ×
                    </button>
                  </span>
                ))}
                {uploading ? <span className="attach-chip" role="status">Uploading{uploading > 1 ? ` ${uploading} files` : ""}…</span> : null}
              </div>
            ) : null}
            <input
              ref={fileRef}
              type="file"
              multiple
              hidden
              onChange={(e) => {
                const picked = Array.from(e.target.files || []);
                e.target.value = "";
                void addFiles(picked);
              }}
            />
            <textarea
              ref={box}
              value={text}
              onChange={(e) => setText(e.target.value)}
              onPaste={(e) => {
                // A copied screenshot or file; copied text (which can carry a picture of itself) pastes as text.
                const files = Array.from(e.clipboardData.files);
                if (!files.length || e.clipboardData.getData("text/plain")) return;
                e.preventDefault();
                void addFiles(files);
              }}
              aria-label="Message"
              placeholder={
                activeGroup
                  ? "Write, @ a bot or @everyone…"
                  : busyHere
                    ? "Type to redirect…"
                    : pending.length
                    ? "Reply to your agent…"
                    : pickHint(pick) || (uploads.length ? "Ask about this file…" : "Ask anything…")
              }
              rows={1}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  if (!uploading) sendComposerMessage();
                }
              }}
            />
            <div className="composer-row">
            <ComposerMenu
              pick={pick}
              onPick={(next) => {
                setPick(next);
                box.current?.focus();
              }}
              tools={!activeGroup}
              onUpload={() => fileRef.current?.click()}
              onFiles={(files) => void addFiles(files)}
              onAttach={(file) => setUploads((rows) => (rows.some((f) => f.key === file.key) ? rows : [...rows, file]))}
              onError={setUploadError}
            />
            <span className="composer-gap" />
            {!activeGroup && activeAgent ? <ModelPicker agent={activeAgent} /> : null}
            <VoiceButton onText={(t) => setText((cur) => (cur.trim() ? `${cur.trim()} ${t}` : t))} />
            {busyHere && !text.trim() ? (
              <button
                className="send stop"
                type="button"
                onClick={() => void stopTurn(currentKey)}
                disabled={stopping.includes(currentKey)}
                aria-label="Stop the agent"
                title="Stop"
              >
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" aria-hidden>
                  <rect x="5" y="5" width="14" height="14" rx="2.5" fill="currentColor" />
                </svg>
              </button>
            ) : talkable && !activeGroup && activeAgent && !text.trim() && !uploads.length && !uploading ? (
              <button className="send" type="button" onClick={() => { allowSpeech(); setTalking(true); }} aria-label={`Talk to ${activeAgent.name}`} title={`Talk to ${activeAgent.name}`}>
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden>
                  <path d="M4 10v4M8 6.5v11M12 4v16M16 7.5v9M20 10v4" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" />
                </svg>
              </button>
            ) : (
              <button
                className="send"
                type="submit"
                disabled={(!text.trim() && !uploads.length) || uploading > 0}
                aria-label={busyHere ? "Send and redirect the agent" : "Send"}
              >
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none">
                  <path d="M12 19V5M12 5 6 11M12 5l6 6" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
              </button>
            )}
            </div>
          </form>
          {home ? (
            <div className="home-ideas">
              {STARTERS.map(([label, prompt]) => <button key={label} type="button" onClick={() => void send(prompt)}>{label}</button>)}
              <a href="/routines">Do something later</a>
              <a className="home-more" href="/ideas">More ideas</a>
            </div>
          ) : null}
        </div>
        </div>
      </div>
      {talking && !activeGroup && activeAgent ? (
        <TalkMode
          key={activeAgent.id}
          agent={activeAgent}
          sessionId={sessionId}
          messages={messages}
          busy={busyHere}
          asking={pending.length > 0}
          onSay={say}
          onStop={() => void stopTurn(currentKey)}
          onClose={() => setTalking(false)}
        />
      ) : null}
      {boardOpen && !activeGroup ? (
        <TaskBoard sessionId={sessionId} cards={board.cards} reload={board.reload} onClose={() => setBoardOpen(false)} />
      ) : null}
      {screenOpen ? (
        <>
          {!docked && !(teaching && isLumioDesktop()) ? (
          <button type="button" className="screen-scrim" aria-label="Close computer" onClick={() => setScreenOpen(false)} />
          ) : null}
          <ScreenRail
            session={computer}
            // Only a running turn counts as "operating": an old message that once used the browser must not
            // leave the rail stuck on "Starting computer…" with nothing booting.
            watching={Boolean(busyHere && watching)}
            autoBoot={Boolean(busyHere && watching && computerTurn)}
            controlling={controlling}
            agentName={screenName}
            status={busyHere ? "working" : controlling ? "you have control" : ""}
            docked={docked}
            paused={approvals.length > 0 && !busyHere}
            onDock={wide ? () => setScreenFull((v) => !v) : undefined}
            onClose={() => setScreenOpen(false)}
            onTakeControl={() => setControlling(true)}
            teaching={teaching}
            onTeachStart={async (page) => {
              const group = roster.groups.find((row) => row.id === groupId);
              const skillAgentId = answering || group?.owner_id || group?.members[0]?.id;
              const started = await startTeaching(skillAgentId || undefined, page);
              setTeaching(true);
              if (!isLumioDesktop()) setControlling(true);
              return started;
            }}
            onTeachStop={async (name) => {
              try {
                const saved = await stopTeaching(name);
                setTeaching(false);
                return saved;
              } catch (err: any) {
                // The session was lost (e.g. a deploy restarted the API): leave teaching mode instead of sticking.
                if (String(err?.message || "").includes("No teaching session")) setTeaching(false);
                throw err;
              }
            }}
            onRelease={() => {
              const handoff = pending.filter((p) => p.kind === "handoff" || p.preview?.kind === "handoff");
              setControlling(false);
              if (handoff.length) {
                setPending([]);
                send("I finished on the computer. Continue.", handoff);
              }
            }}
          />
        </>
      ) : null}
      </div>
    </AppShell>
  );
}

// Replies that approve a prepared action. Keep in step with APPROVE_REPLIES in apps/api/app/agent/approval.py.
const APPROVE_REPLIES = new Set([
  "yes", "y", "yeah", "yep", "yup", "sure", "ok", "okay", "approve", "approved", "i approve", "confirm",
  "confirmed", "go ahead", "go for it", "do it", "proceed", "please proceed", "please go ahead", "please do",
  "please do it", "yes please", "yes, please", "yes go ahead", "yes, go ahead", "yes do it", "yes, do it",
  "sounds good", "that's fine", "that is fine", "send it", "ship it", "merge it", "deploy it", "lgtm",
  "absolutely", "of course", "continue", "yes, proceed", "yes proceed", "ok go ahead", "ok, go ahead",
  "okay go ahead", "okay, go ahead",
]);

function firstName(me: Me | null) {
  const raw = (me?.name || me?.email || "").trim().split(/[\s@]+/)[0];
  return raw ? raw[0].toUpperCase() + raw.slice(1) : "there";
}

function greeting(me: Me | null) {
  const first = firstName(me);
  const hour = new Date().getHours(); // where the user is
  const when = hour < 12 ? "Good morning" : hour < 17 ? "Good afternoon" : "Good evening";
  return first === "there" ? when : `${when}, ${first}`;
}

function prettyTool(raw: string) {
  const last = raw.split(/--|__/).pop() || raw;
  return last.replace(/^get_/, "").replace(/_/g, " ");
}

function sourceLabel(meta?: any): string | null {
  if (!meta) return null;
  const names: string[] = [];
  const tools = meta.used_tools;
  if (Array.isArray(tools)) {
    for (const t of tools) {
      const raw = typeof t === "string" ? t : t?.name || t?.tool || t?.slug || "";
      if (raw) names.push(prettyTool(String(raw)));
    }
  }
  if (!names.length && typeof meta.source === "string" && meta.source.trim()) names.push(prettyTool(meta.source));
  if (!names.length && meta.source?.name) names.push(prettyTool(String(meta.source.name)));
  const unique = [...new Set(names.filter(Boolean))];
  return unique.length ? unique.slice(0, 2).join(" · ") : null;
}

