import { apiError, audioExtension } from "../lib";

// The meeting assistant's API (apps/api/app/meetings/routes.py, docs/MEETINGS.md).

export type Segment = { seq: number; at: number; text: string };
export type Asked = { q: string; a: string; at: number; spoken: boolean };
export type Notes = {
  summary?: string;
  decisions?: string[];
  action_items?: { task: string; owner: string; due: string }[];
  open_questions?: string[];
  topics?: string[];
};
export type CalendarEvent = {
  event_id?: string;
  title: string;
  start?: string;
  end?: string;
  timezone?: string;
  location?: string;
  organizer?: string;
  attendees?: string[];
  attendee_count?: number;
  connector_id?: string;
  calendar?: string;
  meeting_id?: string | null;
  join_url?: string | null;
  start_iso?: string;
  end_iso?: string | null;
  key?: string; // the calendar meeting, as auto-join knows it
  skipped?: boolean; // auto-join leaves it out
  bot?: Bot | null; // its scheduled or live bot
  bot_meeting_id?: string | null;
};
export type CalendarSource = { name: string; ok: boolean; count?: number; error?: string };
export type Bot = {
  state: "scheduled" | "starting" | "joining" | "waiting_admission" | "in_call" | "ended" | "failed" | "stopped" | string;
  platform: string;
  platform_name: string;
  join_url: string;
  at: string | null;
  note: string;
  started_at: string | null;
  ended_at: string | null;
  minutes?: number;
  auto?: boolean; // sent by auto-join
};
export const BOT_LIVE = ["starting", "joining", "waiting_admission", "in_call"];
/** A word or two for a list row; botLabel says it in full. */
export function botBadge(b: Bot): string {
  const words: Record<string, string> = { scheduled: "Bot will join", starting: "Bot starting", joining: "Bot joining", waiting_admission: "Waiting to be let in", in_call: "Bot in call", failed: "Bot couldn't join", needs_signin: "Bot needs sign-in" };
  return words[b.state] || "";
}
export function botLabel(b: Bot | null | undefined): string {
  if (!b) return "";
  const where = b.platform_name || "the call";
  switch (b.state) {
    case "scheduled":
      return `Bot will join ${where} when it starts`;
    case "starting":
      return "Bot is starting (about a minute)";
    case "joining":
      return `Bot is joining ${where}`;
    case "waiting_admission":
      return `Bot is waiting to be let in: admit “Lumio notetaker” in ${where}`;
    case "in_call":
      return `Bot is in ${where}, taking notes`;
    case "ended":
      return "Bot left the call";
    case "stopped":
      return "Bot stopped";
    case "failed":
      return "Bot couldn't join";
    case "needs_signin":
      return "Bot needs a new Google sign-in";
    default:
      return "";
  }
}
export type MeetingRow = {
  id: string;
  title: string;
  source: "mic" | "tab" | "desktop" | string;
  status: "planned" | "recording" | "done" | string;
  seconds: number;
  event: CalendarEvent | Record<string, never>;
  started_at: string | null;
  ended_at: string | null;
  created_at: string | null;
  has_notes: boolean;
  summary: string;
  bot?: Bot | null;
};
export type Meeting = MeetingRow & { brief: string; transcript: Segment[]; questions: Asked[]; notes: Notes; notes_error?: string };

async function call<T>(path: string, method = "GET", body?: unknown, fallback = "Something went wrong"): Promise<T> {
  const res = await fetch(`/api/meetings${path}`, {
    method,
    credentials: "include",
    cache: "no-store",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, fallback));
  return data as T;
}

export const meetingsStatus = () => call<{ enabled: boolean; bot?: boolean }>("/status").catch(() => ({ enabled: false, bot: false }));
export const sendBot = (body: { join_url: string; consent: boolean; title?: string; meeting_id?: string; at?: string; end_at?: string; event_key?: string }) =>
  call<Meeting>("/bot", "POST", body, "Couldn't send the bot");
export const stopBot = (id: string) => call<Meeting>(`/${encodeURIComponent(id)}/bot/stop`, "POST", undefined, "Couldn't stop the bot");
export const listMeetings = () => call<{ meetings: MeetingRow[] }>("");
export const getMeeting = (id: string) => call<Meeting>(`/${encodeURIComponent(id)}`, "GET", undefined, "Couldn't load the meeting");
export const upcomingMeetings = () =>
  call<{ events: CalendarEvent[]; calendar_connected: boolean; sources?: CalendarSource[]; auto_join?: boolean }>("/upcoming");
export const setAutoJoin = (on: boolean) => call<{ on: boolean }>("/bot/auto", "PUT", { on }, "Couldn't change auto-join");
export type BotGoogle = {
  signed_in: boolean;
  at?: string | null;
  signing_in: boolean;
  control_url?: string;
  account?: string;
  needs_signin?: boolean;
};
export const botGoogle = () => call<BotGoogle>("/bot/google");
export const botGoogleStart = () => call<BotGoogle>("/bot/google/start", "POST", undefined, "Couldn't open the sign-in browser");
export const botGoogleFinish = () => call<BotGoogle>("/bot/google/finish", "POST", undefined, "Couldn't save the sign-in");
export const botGoogleAutoFinish = () =>
  call<BotGoogle & { waiting?: boolean }>("/bot/google/finish?auto=true", "POST", undefined, "Couldn't check the sign-in");
export const botGoogleCancel = () => call<BotGoogle>("/bot/google/cancel", "POST", undefined, "Couldn't cancel");
export const botGoogleType = (text: string, enter: boolean) =>
  call<{ ok: boolean }>("/bot/google/type", "POST", { text, enter }, "Couldn't type into the sign-in browser");
export const botGoogleForget = () => call<BotGoogle>("/bot/google", "DELETE", undefined, "Couldn't remove the sign-in");
export const skipAutoJoin = (key: string, skip: boolean) => call<{ ok: boolean }>("/bot/skip", "POST", { key, skip }, "Couldn't change that meeting");
export const prepareBrief = (event: CalendarEvent) => call<Meeting>("/prepare", "POST", { event }, "Couldn't prepare the brief");
export const startMeeting = (body: { title: string; source: string; consent: boolean; meeting_id?: string }) =>
  call<Meeting>("", "POST", body, "Couldn't start the meeting");
export const askMeeting = (id: string, question: string) => call<Asked>(`/${id}/ask`, "POST", { question }, "Couldn't answer that");
export const endMeeting = (id: string) => call<Meeting>(`/${id}/end`, "POST", undefined, "Couldn't end the meeting");
export const rewriteNotes = (id: string) => call<Meeting>(`/${id}/notes`, "POST", undefined, "Couldn't write the notes");
export const renameMeeting = (id: string, title: string) => call<MeetingRow>(`/${id}`, "PATCH", { title }, "Couldn't rename it");
export const deleteMeeting = (id: string) => call<{ ok: boolean }>(`/${id}`, "DELETE", undefined, "Couldn't delete it");

export type ClipResult = { segment: Segment | null; asked: Asked | null; seconds: number };

/** Upload one clip. Throws with `.retry = false` when retrying can't help (the meeting ended, a size limit). */
export async function uploadClip(id: string, blob: Blob, seq: number, at: number, seconds: number): Promise<ClipResult> {
  const form = new FormData();
  form.append("audio", blob, `clip-${seq}.${audioExtension(blob.type)}`);
  form.append("seq", String(seq));
  form.append("at", String(Math.round(at * 10) / 10));
  form.append("seconds", String(Math.round(seconds * 10) / 10));
  form.append("language", navigator.language || "");
  const res = await fetch(`/api/meetings/${id}/audio`, { method: "POST", credentials: "include", body: form });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(apiError(data, "Couldn't upload a clip")) as Error & { retry?: boolean };
    err.retry = res.status >= 500 || res.status === 429 || res.status === 0;
    throw err;
  }
  return data as ClipResult;
}

export function notesMarkdown(m: Meeting): string {
  const n = m.notes || {};
  const out = [`# ${m.title}`];
  if (m.started_at) out.push(`_${new Date(m.started_at).toLocaleString()}_`);
  if (n.summary) out.push("## Summary", n.summary);
  if (n.decisions?.length) out.push("## Decisions", ...n.decisions.map((d) => `- ${d}`));
  if (n.action_items?.length)
    out.push("## Action items", ...n.action_items.map((a) => `- [ ] ${a.task}${a.owner ? ` — ${a.owner}` : ""}${a.due ? ` (due ${a.due})` : ""}`));
  if (n.open_questions?.length) out.push("## Open questions", ...n.open_questions.map((q) => `- ${q}`));
  return out.join("\n\n");
}
