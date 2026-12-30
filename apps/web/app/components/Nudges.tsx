"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { isLumioDesktop, relativeTime } from "../lib";
import { pushState } from "../push";
import { NotifyButton } from "./NotifyButton";

// Nudges (docs/NUDGES.md): reminders Lumio sends by itself, shown in the notification bell and on the Daily Digest. While the
// app is open in a browser that hasn't turned on Web Push, a new one also shows as a browser notification (the desktop
// app and Web Push get theirs from the server).

export type Nudge = {
  id: number;
  kind: string;
  kind_label: string;
  title: string;
  body: string;
  href: string;
  action: string;
  status: string;
  seen: boolean;
  due_at: string | null;
  notify_at: string | null;
  sent_at: string | null;
  snoozes: number;
};

export type NudgeSettings = {
  on: boolean;
  kinds: Record<string, boolean>;
  quiet: boolean;
  quiet_start: string;
  quiet_end: string;
  desktop: boolean;
  channel: boolean;
  web: boolean;
  meeting_lead: number;
  brief_lead: number;
};

export type NudgeData = {
  nudges: Nudge[];
  upcoming: Nudge[];
  unseen: number;
  settings?: NudgeSettings;
  kinds?: Record<string, string>;
  timezone?: string;
  default_channel?: string;
  desktop_online?: boolean;
};

const REFRESH_MS = 60_000;
const SHOWN_KEY = "lumio.nudges.shown";

function browserNotify(n: Nudge) {
  if (typeof window === "undefined" || !("Notification" in window) || isLumioDesktop()) return;
  if (Notification.permission !== "granted") return;
  try {
    const note = new Notification(`Lumio: ${n.title}`, { body: n.body, tag: `nudge-${n.id}` });
    note.onclick = () => {
      window.focus();
      if (n.href) window.location.href = n.href;
    };
  } catch {
    /* some browsers only allow notifications from a service worker */
  }
}

/** The user's nudges, refreshed every minute and on focus. New unseen ones show a browser notification once. */
export function useNudges() {
  const [data, setData] = useState<NudgeData>({ nudges: [], upcoming: [], unseen: 0 });
  const first = useRef(true);

  const load = useCallback(async () => {
    const res = await fetch("/api/nudges", { credentials: "include" }).catch(() => null);
    if (!res || !res.ok) return;
    const next: NudgeData = await res.json().catch(() => null);
    if (!next) return;
    setData(next);
    let shown: number[] = [];
    try {
      shown = JSON.parse(window.localStorage.getItem(SHOWN_KEY) || "[]");
    } catch {
      shown = [];
    }
    const fresh = (next.nudges || []).filter((n) => !n.seen && !shown.includes(n.id));
    // On the first load only remember them: a page load shouldn't replay old notifications.
    if (!first.current && fresh.length && (await pushState()) !== "on") fresh.slice(0, 3).forEach(browserNotify);
    first.current = false;
    if (fresh.length) {
      try {
        window.localStorage.setItem(SHOWN_KEY, JSON.stringify([...fresh.map((n) => n.id), ...shown].slice(0, 200)));
      } catch {
        /* private mode */
      }
    }
  }, []);

  useEffect(() => {
    load();
    const id = window.setInterval(load, REFRESH_MS);
    const onFocus = () => load();
    const onChange = () => load();
    window.addEventListener("focus", onFocus);
    window.addEventListener("nudges-changed", onChange);
    return () => {
      window.clearInterval(id);
      window.removeEventListener("focus", onFocus);
      window.removeEventListener("nudges-changed", onChange);
    };
  }, [load]);

  return { data, reload: load };
}

export async function nudgeAction(id: number, action: "snooze" | "dismiss" | "done", until?: string) {
  const res = await fetch(`/api/nudges/${id}/${action}`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: action === "snooze" ? JSON.stringify({ until: until || "1h" }) : "{}",
  });
  const out = await res.json().catch(() => ({}));
  window.dispatchEvent(new CustomEvent("nudges-changed"));
  if (!res.ok) throw new Error(typeof out.detail === "string" ? out.detail : "That didn't work.");
  return out;
}

export async function markNudgesSeen() {
  await fetch("/api/nudges/seen", { method: "POST", credentials: "include" }).catch(() => null);
}

/** "Comes today, 6:30 pm" for a reminder still ahead. */
export function comesAt(iso: string | null, lead = "Comes") {
  if (!iso) return "";
  const at = new Date(iso);
  const days = Math.round((new Date(at).setHours(0, 0, 0, 0) - new Date().setHours(0, 0, 0, 0)) / 86400000);
  const day = days === 0 ? "today" : days === 1 ? "tomorrow" : at.toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" });
  return `${lead} ${day}, ${at.toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" })}`.trim();
}

function isExternal(href: string) {
  return /^https:\/\//.test(href);
}

/** One nudge with its link and Snooze / Done / Dismiss. */
export function NudgeRow({ n, compact = false }: { n: Nudge; compact?: boolean }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const closable = n.kind === "commitment" || n.kind === "bill" || n.kind === "reminder";

  async function act(action: "snooze" | "dismiss" | "done", until?: string) {
    setBusy(true);
    setError("");
    try {
      await nudgeAction(n.id, action, until);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className={`nudge-row kind-${n.kind}${n.seen ? "" : " unseen"}${compact ? " compact" : ""}`}>
      <span className="nudge-kind">{n.kind_label}</span>
      <strong className="nudge-title">{n.title}</strong>
      {n.body && !compact ? <span className="nudge-body">{n.body}</span> : null}
      <span className="nudge-meta">
        {n.status === "pending" ? comesAt(n.notify_at) : relativeTime(n.sent_at || "")}
      </span>
      <span className="nudge-actions">
        {n.href ? (
          <a className="nudge-go" href={n.href} target={isExternal(n.href) ? "_blank" : undefined} rel={isExternal(n.href) ? "noreferrer" : undefined}>
            {n.action || "Open"}
          </a>
        ) : null}
        {n.status === "sent" ? (
          <>
            <button type="button" disabled={busy} onClick={() => act("snooze", "1h")} title="Remind me again in an hour">
              Snooze 1h
            </button>
            <button type="button" disabled={busy} onClick={() => act("snooze", "tomorrow")} title="Remind me tomorrow morning">
              Tomorrow
            </button>
          </>
        ) : null}
        {closable ? (
          <button type="button" disabled={busy} onClick={() => act("done")}>
            Done
          </button>
        ) : null}
        <button type="button" disabled={busy} onClick={() => act("dismiss")} aria-label={`Dismiss: ${n.title}`}>
          Dismiss
        </button>
      </span>
      {error ? <span className="nudge-error">{error}</span> : null}
    </div>
  );
}

/** The reminders part of the notification bell. */
export function BellNudges({ nudges }: { nudges: Nudge[] }) {
  const open = nudges.slice(0, 6);
  return (
    <div className="notify-nudges">
      <div className="notify-panel-head">
        <strong>Reminders</strong>
        <a href="/digest#nudges">All reminders</a>
      </div>
      {open.length === 0 ? (
        <p className="muted notify-empty">Nothing to remind you about right now.</p>
      ) : (
        <div className="notify-list">
          {open.map((n) => (
            <NudgeRow key={n.id} n={n} compact />
          ))}
        </div>
      )}
      <NotifyButton quiet lead="Get these even when Lumio is closed." />
    </div>
  );
}

const RECENT_MS = 15 * 60_000;

/** What the notification the user just opened was about, on whichever page it opened (docs/NUDGES.md "Opening one").
 *  Links carry ?nudge=<id>. A system notification from the desktop app can't carry a link, so there the newest unseen one
 *  from the last minutes shows instead. */
export function NudgeContext({ latest }: { latest?: Nudge }) {
  const [opened, setOpened] = useState<Nudge | null>(null);
  const [closed, setClosed] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const id = new URLSearchParams(window.location.search).get("nudge");
    if (!id || !/^\d+$/.test(id)) return;
    fetch(`/api/nudges/${id}`, { credentials: "include" })
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (d?.nudge?.status !== "sent") return; // already dealt with
        setOpened(d.nudge);
        window.dispatchEvent(new CustomEvent("nudges-changed"));
      })
      .catch(() => undefined);
  }, []);

  const recent = latest && !latest.seen && isLumioDesktop() && Date.now() - new Date(latest.sent_at || 0).getTime() < RECENT_MS ? latest : null;
  const n = opened || recent;
  if (!n || n.id === closed) return null;
  const closable = n.kind === "commitment" || n.kind === "bill" || n.kind === "reminder";

  async function act(action: "snooze" | "done") {
    setBusy(true);
    setError("");
    try {
      await nudgeAction(n!.id, action, "1h");
      setClosed(n!.id);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="nudge-context" role="status" aria-label="The notification you opened">
      <div className="nudge-context-text">
        <span className="nudge-kind">{n.kind_label} · {relativeTime(n.sent_at || "")}</span>
        <strong className="nudge-title">{n.title}</strong>
        {n.body ? <span className="nudge-body">{n.body}</span> : null}
        {error ? <span className="nudge-error">{error}</span> : null}
      </div>
      <span className="nudge-actions">
        {!opened && n.href ? <a className="nudge-go" href={n.href}>{n.action || "Open"}</a> : null}
        {closable ? <button type="button" disabled={busy} onClick={() => act("done")}>Done</button> : null}
        {n.kind === "reminder" ? <button type="button" disabled={busy} onClick={() => act("snooze")}>Snooze 1h</button> : null}
        <button type="button" onClick={() => setClosed(n.id)} aria-label="Close this note">Close</button>
      </span>
    </section>
  );
}
