"use client";

import { Fragment, useEffect, useRef, useState, type ReactElement, type ReactNode } from "react";
import {
  chatHref,
  deleteSession,
  initials,
  isLumioDesktop,
  listSessions,
  loadWorkspace,
  markInboxSeen,
  approvalsCount,
  rememberScope,
  rememberedScope,
  MAIN_CHAT,
  windowOf,
  relativeTime,
  subscribeInbox,
  type ChatSessionRow,
  type InboxAlert,
  type Me,
  type WorkspaceRoster,
  savedTheme,
} from "../lib";
import { setThemeMode, syncAppearance, THEME_EVENT } from "../appearance";
import { AgentsNav } from "./AgentsNav";
import { AgentRoutinesPanel, PanelContext, type PanelKind } from "./Routines";
import { AgentAboutPanel } from "./AgentAbout";
import { BrandMark } from "./BrandMark";
import { syncPush } from "../push";
import { PAGES, PROFILE_GROUPS, type Nav } from "./pages";
import { BoardIcon } from "./TaskBoard";
import { AgentAvatar } from "./AgentAvatar";
import { BellNudges, markNudgesSeen, useNudges, type Nudge } from "./Nudges";

// Pages in the Profile menu, so Profile is lit while one is open.
const PROFILE_PAGES: Nav[] = ["profile", "admin", ...PROFILE_GROUPS.flatMap(([, pages]) => pages)];

function IconSidebar() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" aria-hidden>
      <rect x="3.5" y="4.5" width="17" height="15" rx="2.5" />
      <path d="M9.5 4.5v15" />
    </svg>
  );
}

function IconBell() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden>
      <path d="M6 9.5a6 6 0 0 1 12 0c0 5 1.5 6.5 1.5 6.5H4.5S6 14.5 6 9.5Z" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" />
      <path d="M10 18.5a2 2 0 0 0 4 0" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
    </svg>
  );
}

function IconClock() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden>
      <circle cx="12" cy="12" r="8" stroke="currentColor" strokeWidth="1.8" />
      <path d="M12 8v4.5l3 2" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
    </svg>
  );
}

function IconPlug() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden>
      <path d="M9 7v4M15 7v4M8 11h8v3a4 4 0 0 1-8 0v-3Z" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M12 18v2" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
    </svg>
  );
}

function IconComputer() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" aria-hidden>
      <rect x="3.5" y="4.5" width="17" height="12" rx="2" stroke="currentColor" strokeWidth="1.8" />
      <path d="M8 20h8M12 16.5V20" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
    </svg>
  );
}

function IconSun() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden>
      <circle cx="12" cy="12" r="4" stroke="currentColor" strokeWidth="1.8" />
      <path d="M12 3v2.2M12 18.8V21M3 12h2.2M18.8 12H21M5.6 5.6l1.6 1.6M16.8 16.8l1.6 1.6M18.4 5.6l-1.6 1.6M7.2 16.8l-1.6 1.6" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
    </svg>
  );
}

function IconMoon() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden>
      <path d="M16.5 13.5A6.5 6.5 0 0 1 10 4.2 7 7 0 1 0 19.8 14a6.5 6.5 0 0 1-3.3-.5Z" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" />
    </svg>
  );
}


function ThemeToggle({ theme, onToggle }: { theme: "dark" | "light"; onToggle: () => void }) {
  const bright = theme === "light";
  return (
    <button
      className="theme-toggle"
      type="button"
      aria-label={bright ? "Switch to dark mode" : "Switch to bright mode"}
      title={bright ? "Dark mode" : "Bright mode"}
      onClick={onToggle}
    >
      {bright ? <IconMoon /> : <IconSun />}
    </button>
  );
}

function NotifyBell({
  count,
  items,
  toast,
  open,
  onToggle,
  nudges,
  unseenNudges,
}: {
  count: number;
  items: InboxAlert[];
  toast: string;
  open: boolean;
  onToggle: () => void;
  nudges: Nudge[];
  unseenNudges: number;
}) {
  const total = count + unseenNudges;
  const label = [count ? `${count} emails need action` : "", unseenNudges ? `${unseenNudges} new reminders` : ""].filter(Boolean).join(", ");
  return (
    <div className="notify-wrap">
      <button
        className={`notify-bell${total > 0 ? " live" : ""}${open ? " open" : ""}`}
        type="button"
        aria-label={label || "Notifications"}
        aria-expanded={open}
        onClick={onToggle}
      >
        <IconBell />
        {total > 0 ? <span className="notify-dot">{total > 9 ? "9+" : total}</span> : null}
      </button>
      {toast && !open ? <span className="notify-toast">{toast}</span> : null}
      {open ? (
        <div className="notify-panel">
          <BellNudges nudges={nudges} />
          <div className="notify-panel-head">
            <strong>{count > 0 ? "New mail" : "Notifications"}</strong>
            <a href="/inbox">Open inbox</a>
          </div>
          {items.length === 0 ? (
            <p className="muted notify-empty">No new emails.</p>
          ) : (
            <div className="notify-list">
              {items.map((mail) => (
                <a key={mail.id} className="notify-item" href={`/inbox?mail=${mail.id}`}>
                  <span className={`triage-tag ${mail.classification || "pending"}`}>
                    {mail.classification || "reviewing"}
                  </span>
                  <strong>
                    {mail.recipient_role === "cc" || mail.recipient_role === "bcc" ? (
                      <span className="role-tag">{mail.recipient_role === "bcc" ? "Bcc" : "Cc"} </span>
                    ) : null}
                    {mail.subject || "(no subject)"}
                  </strong>
                  <small>{mail.from || "Unknown sender"}{mail.date ? ` · ${mail.date}` : ""}</small>
                </a>
              ))}
            </div>
          )}
        </div>
      ) : null}
    </div>
  );
}

export function AppShell({
  me,
  current,
  conversations,
  threads,
  activeId,
  activeAgentId,
  activeGroupId,
  onOpenChat,
  onDeleteChat,
  onSelectAgent,
  onSelectGroup,
  onRoster,
  onConversationCleared,
  onNewChat,
  busyScopes,
  headline,
  headlineMeta,
  headlineColor,
  headlineAvatar,
  onToggleComputer,
  computerOpen,
  computerLive,
  board,
  children,
}: {
  me?: Me | null;
  current: Nav;
  conversations?: ChatSessionRow[];
  threads?: ChatSessionRow[];
  activeId?: string | null;
  activeAgentId?: string | null;
  activeGroupId?: string | null;
  busyScopes?: string[];
  onNewChat?: () => void;
  onOpenChat?: (id: string) => void;
  onDeleteChat?: (id: string) => void;
  onSelectAgent?: (id: string) => void;
  onSelectGroup?: (id: string) => void;
  onRoster?: (roster: WorkspaceRoster) => void;
  onConversationCleared?: (agentId: string) => void;
  headline?: string;
  headlineMeta?: string;
  headlineColor?: string;
  headlineAvatar?: string;
  onToggleComputer?: () => void;
  computerOpen?: boolean;
  computerLive?: boolean;
  /** The chat's task board button, shown in the phone top bar (the chat header with its own button is hidden there). */
  board?: { open: boolean; label: string; alert: boolean; onToggle: () => void } | null;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!isLumioDesktop()) return;
    document.body.classList.add("lumio-desktop");
  }, []);
  const [scope, setScope] = useState({ agent: "", group: "" });
  const [own, setOwn] = useState<ChatSessionRow[]>([]);
  const [badge, setBadge] = useState(0);
  const [pending, setPending] = useState(0);
  const [waitingOnYou, setWaitingOnYou] = useState(0);
  useEffect(() => {
    // Approvals waiting across all agents (docs/APPROVALS.md): a light count, refreshed every 30s and on focus.
    let stopped = false;
    const load = () => approvalsCount().then((r) => !stopped && setWaitingOnYou(r.count || 0)).catch(() => {});
    load();
    const t = window.setInterval(load, 30000);
    window.addEventListener("focus", load);
    return () => {
      stopped = true;
      window.clearInterval(t);
      window.removeEventListener("focus", load);
    };
  }, [current]);
  const [alerts, setAlerts] = useState<InboxAlert[]>([]);
  const { data: nudgeData, reload: reloadNudges } = useNudges();
  useEffect(() => {
    if (me?.user_id) void syncPush(me.user_id);
  }, [me?.user_id]);
  const [alertsOpen, setAlertsOpen] = useState(false);
  const [profileOpen, setProfileOpen] = useState(false);
  // The right-hand panel (docs/DESIGN.md "Side panel"): an agent's Routines (the clock) or About (ⓘ, or right-click
  // an agent on desktop). On desktop it is a column of its own, so the chat narrows instead of being covered.
  const [roster, setRoster] = useState<WorkspaceRoster>({ agents: [], groups: [] });
  const [panel, setPanel] = useState<{ kind: PanelKind | "edit" | "connectors"; agentId: string } | null>(null);
  // Desktop: the sidebar can shrink to a rail of icons (remembered on this device).
  const [collapsed, setCollapsed] = useState(false);
  useEffect(() => {
    try {
      setCollapsed(window.localStorage.getItem("lumio.sidebar") === "rail");
    } catch {
      /* private mode: start expanded */
    }
  }, []);
  function toggleSidebar() {
    setCollapsed((v) => {
      try {
        window.localStorage.setItem("lumio.sidebar", v ? "full" : "rail");
      } catch {
        /* ignore */
      }
      return !v;
    });
  }
  useEffect(() => {
    loadWorkspace().then(setRoster).catch(() => undefined);
    // ?about=<agent id> opens that agent's About panel (the Models page's "Change" links here).
    const about = new URLSearchParams(window.location.search).get("about");
    if (about) setPanel({ kind: "about", agentId: about });
  }, []);
  useEffect(() => {
    if (!panel) return;
    const close = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !document.querySelector(".select-menu, .sheet")) setPanel(null);
    };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [panel]);
  // The panel is about the agent on screen: switching agent moves it along (a group has no About, so it closes).
  useEffect(() => {
    setPanel((cur) => {
      if (!cur) return cur;
      if (activeGroupId) return null;
      if (activeAgentId && cur.agentId !== activeAgentId) return { kind: cur.kind === "edit" || cur.kind === "connectors" ? "about" : cur.kind, agentId: activeAgentId };
      return cur;
    });
  }, [activeAgentId, activeGroupId]);
  function openPanel(kind: PanelKind, agentId: string) {
    setOpen(false);
    setPanel((cur) => (cur && cur.kind === kind && cur.agentId === agentId ? null : { kind, agentId }));
  }
  const agentNames: Record<string, string> = Object.fromEntries(roster.agents.map((a) => [a.id, a.name]));
  const panelAgent = panel ? roster.agents.find((a) => a.id === panel.agentId) : undefined;
  const [theme, setTheme] = useState<"dark" | "light">("dark");
  const [toast, setToast] = useState("");
  const last = useRef(-1);
  const seenGen = useRef(0);
  const alertsOpenRef = useRef(false);

  useEffect(() => {
    setScope(rememberedScope());
  }, []);

  useEffect(() => {
    // The mode lives in "lumio.theme" (light, dark or auto); Theme Studio and other tabs change it too.
    const read = () => setTheme(savedTheme());
    read();
    void syncAppearance();
    const media = window.matchMedia?.("(prefers-color-scheme: dark)");
    const onStorage = (e: StorageEvent) => {
      if (!e.key || e.key === "lumio.theme") read();
    };
    window.addEventListener(THEME_EVENT, read);
    window.addEventListener("storage", onStorage);
    media?.addEventListener?.("change", read);
    return () => {
      window.removeEventListener(THEME_EVENT, read);
      window.removeEventListener("storage", onStorage);
      media?.removeEventListener?.("change", read);
    };
  }, []);

  useEffect(() => {
    document.body.classList.toggle("app-dark", theme === "dark");
    return () => document.body.classList.remove("app-dark");
  }, [theme]);

  function toggleTheme() {
    setThemeMode(theme === "dark" ? "light" : "dark");
  }

  useEffect(() => {
    if (conversations) return;
    listSessions().then(setOwn);
  }, [conversations]);

  useEffect(() => {
    let on = true;
    const stop = subscribeInbox((next) => {
      if (!on) return;
      const gen = seenGen.current;
      if (gen !== seenGen.current) return;
      if (next.count > last.current && last.current >= 0 && next.count > 0) {
        setToast(next.count === 1 ? "New email arrived" : `${next.count} new emails arrived`);
        window.setTimeout(() => {
          if (on) setToast("");
        }, 4200);
      }
      last.current = next.count;
      setBadge(next.count);
      setPending(next.pending);
      if (next.items.length || !alertsOpenRef.current) setAlerts(next.items);
      window.dispatchEvent(new CustomEvent("inbox-live", { detail: next }));
    });
    return () => {
      on = false;
      stop();
    };
  }, []);

  useEffect(() => {
    function onSeen() {
      seenGen.current += 1;
      last.current = 0;
      setBadge(0);
      setToast("");
    }
    window.addEventListener("inbox-seen", onSeen);
    return () => window.removeEventListener("inbox-seen", onSeen);
  }, []);

  useEffect(() => {
    if (!alertsOpen) return;
    function close(ev: MouseEvent) {
      const target = ev.target as HTMLElement | null;
      if (target?.closest(".notify-wrap")) return;
      alertsOpenRef.current = false;
      setAlertsOpen(false);
    }
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [alertsOpen]);

  useEffect(() => {
    if (!profileOpen) return;
    function close(ev: MouseEvent) {
      const target = ev.target as HTMLElement | null;
      if (!target?.closest(".profile-wrap")) setProfileOpen(false);
    }
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [profileOpen]);

  function toggleAlerts() {
    setAlertsOpen((open) => {
      const nextOpen = !open;
      alertsOpenRef.current = nextOpen;
      if (nextOpen) {
        if (nudgeData.unseen) markNudgesSeen().then(reloadNudges);
        seenGen.current += 1;
        last.current = 0;
        setBadge(0);
        setToast("");
        const gen = seenGen.current;
        markInboxSeen().then((next) => {
          if (gen !== seenGen.current) return;
          setBadge(next.count);
          setPending(next.pending);
          if (next.items.length) setAlerts(next.items);
        });
      }
      return nextOpen;
    });
  }

  const rows = conversations || own;
  const agentId = activeAgentId || scope.agent || null;
  const groupId = activeGroupId || scope.group || null;

  function closeMenu() {
    setOpen(false);
  }

  const onChatPage = current === "chat" && !activeGroupId && activeAgentId === MAIN_CHAT;

  /** The Chat page: its own window, not an agent's (docs/CHAT.md). */
  function goChat(e: { preventDefault: () => void }) {
    e.preventDefault();
    setPanel(null);
    rememberScope(MAIN_CHAT, null);
    setScope({ agent: MAIN_CHAT, group: "" });
    if (onSelectAgent && current === "chat") {
      onSelectAgent(MAIN_CHAT);
      closeMenu();
      return;
    }
    visit(chatHref());
  }

  function visit(href: string) {
    closeMenu();
    if (typeof window !== "undefined") window.location.assign(href);
  }

  function goAgent(id: string) {
    setPanel((cur) => (cur && cur.agentId !== id ? { kind: cur.kind === "edit" || cur.kind === "connectors" ? "about" : cur.kind, agentId: id } : cur));
    rememberScope(id, null);
    setScope({ agent: id, group: "" });
    if (onSelectAgent && current === "chat") {
      onSelectAgent(id);
      closeMenu();
      return;
    }
    visit(chatHref({ agent: id }));
  }

  function goGroup(id: string) {
    rememberScope(null, id);
    setScope({ agent: "", group: id });
    if (onSelectGroup && current === "chat") {
      onSelectGroup(id);
      closeMenu();
      return;
    }
    visit(chatHref({ group: id }));
  }

  function goOpen(e: { preventDefault: () => void }, id: string) {
    e.preventDefault();
    if (onOpenChat && current === "chat") {
      onOpenChat(id);
      closeMenu();
      return;
    }
    const row = rows.find((s) => s.id === id);
    visit(chatHref({ ...(row ? windowOf(row) : {}), conversation: id }));
  }

  async function goDelete(id: string) {
    if (onDeleteChat) {
      onDeleteChat(id);
      return;
    }
    await deleteSession(id);
    setOwn((rows) => rows.filter((r) => r.id !== id));
  }

  return (
    <div className={`shell today-mode${panel ? " with-panel" : ""}${collapsed ? " collapsed" : ""}`}>
      {collapsed ? (
        <nav className="side-rail" aria-label="Workspace">
          <button type="button" className="rail-btn" aria-label="Expand sidebar" title="Expand sidebar" onClick={toggleSidebar}>
            <IconSidebar />
          </button>
          <a className={`rail-btn${current === "digest" ? " on" : ""}`} href="/digest" aria-label="Daily Digest" title="Daily Digest">
            {PAGES.digest.Icon({ size: 16 })}
          </a>
          <a className={`rail-btn${onChatPage ? " on" : ""}`} href="/chat" aria-label="Chat" title="Chat" onClick={goChat}>
            {PAGES.chat.Icon({ size: 16 })}
          </a>
          {(["ideas","goals"] as const).map(k=><a key={k} className={`rail-btn${current===k?" on":""}`} href={"/"+k} aria-label={PAGES[k].title} title={PAGES[k].title}>{PAGES[k].Icon({ size: 16 })}</a>)}
          <a className={`rail-btn${current === "inbox" ? " on" : ""}`} href="/inbox" aria-label="Inbox" title="Inbox">
            {PAGES.inbox.Icon({ size: 16 })}
            {pending > 0 ? <span className="rail-dot" aria-hidden /> : null}
          </a>
          <a className={`rail-btn${current === "approvals" ? " on" : ""}`} href="/approvals" aria-label={waitingOnYou ? `Approvals, ${waitingOnYou} waiting` : "Approvals"} title="Approvals">
            {PAGES.approvals.Icon({ size: 16 })}
            {waitingOnYou > 0 ? <span className="rail-dot" aria-hidden /> : null}
          </a>
          <a className={`rail-btn${current === "meetings" ? " on" : ""}`} href="/meetings" aria-label="Meetings" title="Meetings">
            {PAGES.meetings.Icon({ size: 16 })}
          </a>
          <span className="rail-sep" aria-hidden />
          <div className="rail-agents">
            {roster.agents.filter((a) => !a.archived).map((a) => (
              <button
                key={a.id}
                type="button"
                className={`rail-agent${agentId === a.id && !groupId && current === "chat" ? " on" : ""}${a.unread ? " unread" : ""}`}
                aria-label={a.name}
                title={a.name}
                onClick={() => goAgent(a.id)}
                onContextMenu={(e) => {
                  e.preventDefault();
                  openPanel("about", a.id);
                }}
              >
                <AgentAvatar name={a.name} color={a.color} avatar={a.avatar} className="agent-avatar tiny" />
              </button>
            ))}
          </div>
          <a className={`rail-btn rail-profile${PROFILE_PAGES.includes(current) ? " on" : ""}`} href="/profile" aria-label="Profile" title="Profile">
            <span className="avatar">{me ? initials(me.name, me.email) : "…"}</span>
          </a>
        </nav>
      ) : null}
      <div className={`scrim${open ? " show" : ""}`} onClick={() => setOpen(false)} />
      <aside className={`sidebar${open ? " open" : ""}`}>
        <div className="side-brand-row">
          <a className="side-brand" href="/chat" onClick={goChat}>
            <BrandMark size={28} />
            <div>
              <strong>Lumio</strong>
              <small>Workspace</small>
            </div>
          </a>
          <div className="side-brand-actions">
            <button type="button" className="sidebar-collapse" aria-label="Collapse sidebar" title="Collapse sidebar" onClick={toggleSidebar}>
              <IconSidebar />
            </button>
            <ThemeToggle theme={theme} onToggle={toggleTheme} />
            <NotifyBell count={badge} items={alerts} toast={toast} open={alertsOpen} onToggle={toggleAlerts} nudges={nudgeData.nudges} unseenNudges={nudgeData.unseen} />
          </div>
        </div>
        <nav className="side-nav">
          <a className={`side-link${current === "digest" ? " on" : ""}`} href="/digest" onClick={(e) => { e.preventDefault(); visit("/digest"); }}>
            {PAGES.digest.Icon({ size: 16 })} Daily Digest
          </a>
          <a className={`side-link${onChatPage ? " on" : ""}`} href="/chat" aria-current={onChatPage ? "page" : undefined} onClick={goChat}>
            {PAGES.chat.Icon({ size: 16 })} Chat
          </a>
          {(["ideas","goals"] as const).map(k=><a key={k} className={`side-link${current===k?" on":""}`} href={"/"+k} aria-current={current===k?"page":undefined} onClick={e=>{e.preventDefault();visit("/"+k)}}>{PAGES[k].Icon({ size: 16 })} {PAGES[k].title}</a>)}
          <a className={`side-link${current === "inbox" ? " on" : ""}`} href="/inbox" onClick={(e) => { e.preventDefault(); visit("/inbox"); }}>
            {PAGES.inbox.Icon({ size: 16 })} Inbox
            {pending > 0 ? <span className="nav-count">{pending > 9 ? "9+" : pending}</span> : null}
          </a>
          <a className={`side-link${current === "approvals" ? " on" : ""}`} href="/approvals" onClick={(e) => { e.preventDefault(); visit("/approvals"); }}>
            {PAGES.approvals.Icon({ size: 16 })} Approvals
            {waitingOnYou > 0 ? <span className="nav-count">{waitingOnYou > 9 ? "9+" : waitingOnYou}</span> : null}
          </a>
          <a className={`side-link${current === "meetings" ? " on" : ""}`} href="/meetings" onClick={(e) => { e.preventDefault(); visit("/meetings"); }}>
            {PAGES.meetings.Icon({ size: 16 })} Meetings
          </a>
        </nav>
        <AgentsNav
          activeAgentId={agentId}
          activeGroupId={groupId}
          threads={threads || conversations}
          busyScopes={busyScopes}
          onSelectAgent={goAgent}
          onSelectGroup={goGroup}
          onRoster={(next) => {
            setRoster(next);
            onRoster?.(next);
          }}
          onAbout={(id) => openPanel("about", id)}
          panel={panel}
          onFormPanel={(kind, id) => setPanel(kind ? { kind, agentId: id } : (cur) => (cur ? { ...cur, kind: "about" } : cur))}
          onConversationCleared={onConversationCleared}
        />
        <div className="side-label-row">
          <div className="side-label">{conversations && headline ? `Past chats · ${headline}` : "Recent chats"}</div>
          {onNewChat && current === "chat" ? (
            <button type="button" className="agents-plus" aria-label={`New chat${headline ? ` in ${headline}` : ""}`} title="New chat" onClick={() => { onNewChat(); closeMenu(); }}>
              +
            </button>
          ) : null}
        </div>
        <div className="convo-list">
          {rows.length === 0 ? <div className="muted" style={{ padding: "8px 10px", fontSize: 13 }}>No conversations yet</div> : null}
          {rows.slice(0, 40).map((s) => (
            <div key={s.id} className={`convo${activeId === s.id ? " on" : ""}`}>
              <a
                className="convo-open"
                href={chatHref({ ...windowOf(s), conversation: s.id })}
                onClick={(e) => goOpen(e, s.id)}
              >
                <div className="convo-title">{s.title || "Untitled"}</div>
                <div className="convo-meta">{relativeTime(s.updated_at)}</div>
              </a>
              <button className="convo-x" type="button" title="Delete conversation" onClick={() => goDelete(s.id)}>
                ×
              </button>
            </div>
          ))}
        </div>
        <div className="side-user">
          <a className={`side-bottom-link${current === "connectors" ? " on" : ""}`} href="/connectors" onClick={(e) => { e.preventDefault(); visit("/connectors"); }}>
            <IconPlug /> Connectors
          </a>
          <div className="profile-wrap">
            <button
              className={`profile-button${profileOpen || PROFILE_PAGES.includes(current) ? " on" : ""}`}
              type="button"
              aria-label="Profile"
              aria-haspopup="menu"
              aria-expanded={profileOpen}
              onClick={() => setProfileOpen((value) => !value)}
            >
              <span className="avatar">{me ? initials(me.name, me.email) : "…"}</span>
              <span>Profile</span>
            </button>
            {profileOpen ? (
              <div className="profile-menu" role="menu">
                <a className="pm-head" role="menuitem" href="/profile" onClick={(e) => { e.preventDefault(); visit("/profile"); }}>
                  <span className="avatar">{me ? initials(me.name, me.email) : "…"}</span>
                  <span className="pm-who">
                    <strong>{me?.name || "Workspace"}</strong>
                    <span>{me?.email || "Loading…"}</span>
                  </span>
                </a>
                {PROFILE_GROUPS.map(([group, pages]) => (
                  <Fragment key={group}>
                    <div className="pm-label">{group}</div>
                    {pages.map((nav) => {
                      const { href, title, Icon } = PAGES[nav];
                      return (
                        <a key={href} role="menuitem" className={`pm-item${current === nav ? " on" : ""}`} href={href} onClick={(e) => { e.preventDefault(); visit(href); }}>
                          <Icon size={16} /> {title}
                        </a>
                      );
                    })}
                  </Fragment>
                ))}
                {me?.admin || me?.admin_setup ? (
                  <a role="menuitem" className={`pm-item${current === "admin" ? " on" : ""}`} href="/admin" onClick={(e) => { e.preventDefault(); visit("/admin"); }}>
                    {PAGES.admin.Icon({ size: 16 })} {me.admin ? "Admin console" : "Set up admin console"}
                  </a>
                ) : null}
                <form action="/api/auth/logout" method="post">
                  <button className="logout" type="submit" role="menuitem">Sign out</button>
                </form>
              </div>
            ) : null}
          </div>
        </div>
      </aside>
      <div className="main">
        <header className="topbar">
          <button className="ghost topbar-who" type="button" onClick={() => setOpen(true)} aria-label="Open menu">
            {headlineColor ? (
              <AgentAvatar
                name={headline || "?"}
                color={headlineColor}
                avatar={headlineAvatar}
                className="agent-avatar tiny"
              />
            ) : (
              <BrandMark size={22} />
            )}
            <span className="topbar-copy">
              <strong>{headline || PAGES[current].title}</strong>
              {headlineMeta ? <small>{headlineMeta}</small> : null}
            </span>
          </button>
          <div className="topbar-actions">
            <ThemeToggle theme={theme} onToggle={toggleTheme} />
            {onToggleComputer ? (
              <button
                type="button"
                className={`topbar-icon${computerOpen ? " on" : ""}${computerLive ? " live" : ""}`}
                aria-label={computerOpen ? "Hide computer" : "Open computer"}
                aria-pressed={Boolean(computerOpen)}
                onClick={onToggleComputer}
              >
                <IconComputer />
              </button>
            ) : null}
            {board ? (
              <button type="button" className={`topbar-icon${board.open ? " on" : ""}`} aria-label={board.label} aria-pressed={board.open} title="Task board" onClick={board.onToggle}>
                <BoardIcon />
                {board.alert ? <span className="chat-board-dot" aria-hidden /> : null}
              </button>
            ) : null}
            {activeAgentId && activeAgentId !== MAIN_CHAT && !activeGroupId ? (
              <button
                type="button"
                className={`topbar-icon${panel?.kind === "routines" && panel.agentId === activeAgentId ? " on" : ""}`}
                aria-label={`${agentNames[activeAgentId] || "This agent"}'s routines`}
                title={`${agentNames[activeAgentId] || "This agent"}'s routines`}
                onClick={() => openPanel("routines", activeAgentId)}
              >
                <IconClock />
              </button>
            ) : (
              <a className={`topbar-icon${current === "routines" ? " on" : ""}`} href="/routines" aria-label="Routines" title="Routines" aria-current={current === "routines" ? "page" : undefined}>
                <IconClock />
              </a>
            )}
            <NotifyBell count={badge} items={alerts} toast={toast} open={alertsOpen} onToggle={toggleAlerts} nudges={nudgeData.nudges} unseenNudges={nudgeData.unseen} />
          </div>
        </header>
        <PanelContext.Provider value={{ open: openPanel, current: panel }}>{children}</PanelContext.Provider>
      </div>
      {panel ? (
        <>
          <div className="side-panel-scrim" onClick={() => setPanel(null)} />
          <aside className="side-panel" aria-label={`${panel.kind === "routines" ? "Routines" : panel.kind === "edit" ? "Edit profile" : panel.kind === "connectors" ? "Connectors" : "About"}: ${agentNames[panel.agentId] || "agent"}`}>
            <header className="side-panel-head">
              {panel.kind === "edit" || panel.kind === "connectors" ? (
                <div className="side-panel-back">
                  <button type="button" className="icon-btn" aria-label="Back to About" onClick={() => setPanel({ ...panel, kind: "about" })}>
                    ‹
                  </button>
                  <strong>{panel.kind === "edit" ? "Edit profile" : "Connectors"}</strong>
                  <span className="faint">{agentNames[panel.agentId] || ""}</span>
                </div>
              ) : (
              <div className="side-panel-tabs" role="tablist" aria-label="Panel">
                <button type="button" role="tab" aria-selected={panel.kind === "about"} className={panel.kind === "about" ? "on" : ""} onClick={() => setPanel({ ...panel, kind: "about" })}>
                  About
                </button>
                <button type="button" role="tab" aria-selected={panel.kind === "routines"} className={panel.kind === "routines" ? "on" : ""} onClick={() => setPanel({ ...panel, kind: "routines" })}>
                  Routines
                </button>
              </div>
              )}
              <button className="icon-btn" type="button" aria-label="Close panel" onClick={() => setPanel(null)}>
                ×
              </button>
            </header>
            <div className="side-panel-body">
              {panel.kind === "edit" || panel.kind === "connectors" ? (
                // AgentsNav renders its edit and connectors forms here (components/AgentsNav.tsx).
                <div id="side-panel-slot" className="side-panel-slot" />
              ) : panel.kind === "routines" ? (
                <>
                  <h2 className="side-panel-title">{agentNames[panel.agentId] || (panel.agentId === activeAgentId ? headline : "") || "This agent"}</h2>
                  <AgentRoutinesPanel agentId={panel.agentId} agentName={agentNames[panel.agentId] || "This agent"} />
                </>
              ) : panelAgent ? (
                <AgentAboutPanel agent={panelAgent} agents={roster.agents} groups={roster.groups} onRoutines={() => setPanel({ ...panel, kind: "routines" })} />
              ) : (
                <p className="muted">Loading…</p>
              )}
            </div>
          </aside>
        </>
      ) : null}
    </div>
  );
}
