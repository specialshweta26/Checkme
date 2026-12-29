"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { AppShell } from "../components/AppShell";
import { chatHref, getMe, relativeTime, rememberScope, type Me } from "../lib";
import { AgentSelect } from "../components/Select";
import { GoalsPanel } from "./GoalsPanel";
import { LoopPanel } from "./LoopPanel";
import { BriefingPanel } from "./BriefingPanel";
import { MailCards } from "./MailCards";
import { NudgesPanel } from "./NudgesPanel";
import css from "./digest.module.css";

// The Daily Digest (docs/DIGEST.md): what's next, what needs the user, what got done, and what runs by itself. The
// calendar loads on its own because reading connected calendars can take seconds.

type Todo = { id: string; kind: string; title: string; detail: string; due_at: string | null; overdue: boolean; href: string; action: string; done: string };
type Done = { id: string; kind: string; title: string; detail: string; ok: boolean; at: string | null; href: string };
type Run = { id: string; kind: string; title: string; detail: string; at: string | null; when?: string; href: string };
type Working = { id: string; title: string; detail: string; at?: string | null; href: string };
type Digest = {
  greeting: string;
  name: string;
  date_label: string;
  timezone?: string;
  default_agent_id?: string | null;
  todo: Todo[];
  working: Working[];
  done: Done[];
  routines: Run[];
};
type Event = { id: string; event_id: string; title: string; start: string; end: string; people: string[]; people_count: number; calendar: string; join_url: string };
type Schedule = { events: Event[]; connected: boolean; problems: string[] };

const REFRESH_MS = 30_000;
const CALENDAR_MS = 5 * 60_000;
const NEXT_WITHIN_MIN = 12 * 60;
const SHOW = 6;

function clock(iso: string, tz?: string) {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return "";
  return at.toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit", timeZone: tz || undefined });
}

function dayKey(at: Date, tz?: string) {
  return at.toLocaleDateString("en-CA", { timeZone: tz || undefined });
}

/** "Today", "Tomorrow" or "Fri 2 Jan", in the user's own time zone. */
function dayName(iso: string, tz?: string) {
  const at = new Date(iso);
  const key = dayKey(at, tz);
  if (key === dayKey(new Date(), tz)) return "Today";
  if (key === dayKey(new Date(Date.now() + 86_400_000), tz)) return "Tomorrow";
  return at.toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short", timeZone: tz || undefined });
}

function dueText(iso: string, tz?: string) {
  const day = dayName(iso, tz);
  return `${day.includes(" ") ? day : day.toLowerCase()}, ${clock(iso, tz)}`;
}

function minutesTo(iso: string, now: number) {
  return Math.ceil((Date.parse(iso) - now) / 60_000);
}

function inText(min: number) {
  if (min <= 0) return "Now";
  if (min < 60) return `in ${min} min`;
  const h = Math.floor(min / 60);
  return min % 60 ? `in ${h} h ${min % 60} m` : `in ${h} h`;
}

export default function DigestPage() {
  const [me, setMe] = useState<Me | null>(null);
  const [digest, setDigest] = useState<Digest | null>(null);
  const [schedule, setSchedule] = useState<Schedule | null>(null);
  const [calendarError, setCalendarError] = useState("");
  const [error, setError] = useState("");
  const [now, setNow] = useState(() => Date.now());
  const [goalCount, setGoalCount] = useState(0);

  useEffect(() => {
    getMe().then((user) => (user ? setMe(user) : window.location.replace("/login")));
  }, []);

  const load = useCallback(async () => {
    const res = await fetch("/api/digest", { credentials: "include" }).catch(() => null);
    if (res?.status === 401) return window.location.replace("/login");
    const data = res ? await res.json().catch(() => ({})) : {};
    if (!res?.ok) return setError("Couldn't refresh your digest. It will try again in a moment.");
    setError("");
    setDigest(data);
  }, []);

  const loadCalendar = useCallback(async () => {
    const res = await fetch("/api/digest/schedule", { credentials: "include" }).catch(() => null);
    const data = res ? await res.json().catch(() => ({})) : {};
    if (!res?.ok) return setCalendarError(typeof data.detail === "string" ? data.detail : "Couldn't read your calendar. It will try again soon.");
    setCalendarError("");
    setSchedule(data);
  }, []);

  useEffect(() => {
    if (!me) return;
    load();
    loadCalendar();
    const seen = () => document.visibilityState === "visible";
    const a = window.setInterval(() => seen() && load(), REFRESH_MS);
    const b = window.setInterval(() => seen() && loadCalendar(), CALENDAR_MS);
    const c = window.setInterval(() => setNow(Date.now()), REFRESH_MS);
    const back = () => {
      if (!seen()) return;
      setNow(Date.now());
      load();
    };
    document.addEventListener("visibilitychange", back);
    return () => {
      [a, b, c].forEach((t) => window.clearInterval(t));
      document.removeEventListener("visibilitychange", back);
    };
  }, [me, load, loadCalendar]);

  // A link to a part of the page (/digest#nudges) arrives before that part is drawn.
  const ready = digest !== null;
  useEffect(() => {
    if (ready && window.location.hash) document.getElementById(window.location.hash.slice(1))?.scrollIntoView();
  }, [ready]);

  const tz = digest?.timezone;
  const events = (schedule?.events || []).filter((e) => !e.end || Date.parse(e.end) > now);
  const next = events.find((e) => Number.isFinite(Date.parse(e.start)) && minutesTo(e.start, now) <= NEXT_WITHIN_MIN);

  return (
    <AppShell me={me} current="digest">
      <div className="today">
        <header className={`today-head${digest ? " ready" : ""}`}>
          <div className="today-hello">
            <p className="today-date">{digest ? digest.date_label : "Daily Digest"}</p>
            {digest ? <Greeting greeting={digest.greeting} name={digest.name} /> : <h1 className="today-greeting-placeholder" aria-hidden>&nbsp;</h1>}
            {digest ? <p className="today-sum">{summary(digest.todo.length, events.length)}</p> : null}
          </div>
          <img className="today-pal" src={digest && digest.todo.length === 0 ? "/agents/04-cheer.png" : "/agents/01-wave.png"} alt="" />
        </header>
        <GiveTask defaultAgent={digest?.default_agent_id || ""} />
        {error ? <p className="today-error" role="status">{error}</p> : null}
        {next ? <NextUp event={next} now={now} tz={tz} /> : null}

        <div className={css.cols}>
          <div className={css.col}>
            <TodoCard items={digest?.todo} tz={tz} onChanged={load} />
            <MailCards order={3} />
            <DoneCard items={digest?.done} />
          </div>
          <div className={css.col}>
            <ScheduleCard events={events} schedule={schedule} error={calendarError} now={now} tz={tz} onRetry={loadCalendar} />
            {digest?.working.length ? <WorkingCard items={digest.working} /> : null}
            <RoutinesCard items={digest?.routines} tz={tz} />
          </div>
        </div>
        <div className={css.lower}>
          <NudgesPanel />
          <BriefingPanel />
          <GoalsPanel onActive={setGoalCount} />
          <LoopPanel hasGoals={goalCount > 0} />
        </div>
      </div>
    </AppShell>
  );
}

/** The day in one line, under the greeting. Meetings are left out when there are none or no calendar is connected. */
function summary(todo: number, meetings: number) {
  const jobs = todo ? `${todo} ${todo === 1 ? "thing needs" : "things need"} you` : "";
  const calls = meetings ? `${meetings} ${meetings === 1 ? "meeting" : "meetings"} coming up` : "";
  if (jobs && calls) return `${jobs}, with ${calls}.`;
  if (jobs || calls) return `${jobs || calls}.`;
  return "Nothing is waiting for you. Hand something over and it's off your list.";
}

function GiveTask({ defaultAgent }: { defaultAgent: string }) {
  const [agentId, setAgentId] = useState("");
  const [text, setText] = useState("");
  const id = agentId || defaultAgent;
  function send(e: FormEvent) {
    e.preventDefault();
    const task = text.trim();
    if (!task || !id) return;
    window.sessionStorage.setItem("lumio.pendingTask", JSON.stringify({ agentId: id, text: task }));
    rememberScope(id, null);
    window.location.assign(chatHref({ agent: id }));
  }
  return (
    <form className="today-composer" onSubmit={send}>
      <div className="today-agent">
        <AgentSelect value={id} onChange={setAgentId} label="Agent" variant="bare" />
      </div>
      <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Give an agent a task…" aria-label="Give an agent a task" />
      <button type="submit" aria-label="Send task" disabled={!text.trim() || !id}>
        <Arrow />
      </button>
    </form>
  );
}

function withPeople(e: Event) {
  if (!e.people.length) return "";
  const more = e.people_count - 2;
  return `with ${e.people.slice(0, 2).join(", ")}${more > 0 ? ` and ${more} more` : ""}`;
}

function NextUp({ event, now, tz }: { event: Event; now: number; tz?: string }) {
  const min = minutesTo(event.start, now);
  return (
    <section className={css.next} aria-label="Next on your calendar">
      <span className={css.when}>{inText(min)}</span>
      <div>
        <strong>{event.title}</strong>
        <small>{[`${dayName(event.start, tz)}, ${clock(event.start, tz)}`, withPeople(event)].filter(Boolean).join(" · ")}</small>
      </div>
      {event.join_url ? <a className={`${css.btn} ${css.main}`} href={event.join_url} target="_blank" rel="noreferrer">Join</a> : null}
      <a className={css.btn} href="/meetings">Prepare</a>
    </section>
  );
}

function Card({ id, title, count, order, link, children }: { id: string; title: string; count?: number; order: number; link?: { href: string; label: string }; children: React.ReactNode }) {
  return (
    <section className={css.card} style={{ ["--at" as string]: order }} aria-labelledby={`digest-${id}`}>
      <header className={css.head}>
        <h2 id={`digest-${id}`}>{title}</h2>
        {count ? <span className={css.count}>{count}</span> : null}
        {link ? <a className={css.link} href={link.href}>{link.label}</a> : null}
      </header>
      {children}
    </section>
  );
}

function More({ total, open, onToggle }: { total: number; open: boolean; onToggle: () => void }) {
  if (total <= SHOW) return null;
  return <button type="button" className={css.btn} onClick={onToggle}>{open ? "Show fewer" : `Show ${total - SHOW} more`}</button>;
}

function TodoCard({ items, tz, onChanged }: { items?: Todo[]; tz?: string; onChanged: () => void }) {
  const [gone, setGone] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [open, setOpen] = useState(false);
  const rows = (items || []).filter((t) => !gone.includes(t.id));

  async function finish(t: Todo) {
    setError("");
    setGone((g) => [...g, t.id]);
    const res = await fetch(`/api/digest/todo/${t.done}/done`, { method: "POST", credentials: "include" }).catch(() => null);
    if (!res?.ok && res?.status !== 404) {
      setGone((g) => g.filter((x) => x !== t.id));
      setError("Couldn't tick that off. Try again.");
    }
    onChanged();
  }

  return (
    <Card id="todo" title="To do" count={rows.length} order={2}>
      {error ? <p className={css.err}>{error}</p> : null}
      {!items ? <p className={css.empty}>Loading…</p> : rows.length === 0 ? <p className={css.empty}>Nothing is waiting for you. Promises and bills from your mail, and questions from your agents, show up here.</p> : null}
      <ul className={css.list}>
        {(open ? rows : rows.slice(0, SHOW)).map((t) => {
          const copy = (
            <>
              <strong>{t.title}</strong>
              <small className={t.overdue ? css.late : undefined}>
                {[t.detail, t.due_at ? `${t.overdue ? "was due" : "due"} ${dueText(t.due_at, tz)}` : ""].filter(Boolean).join(" · ")}
              </small>
            </>
          );
          return (
            <li key={t.id} className={css.row}>
              {t.done ? (
                <button type="button" className={css.tick} aria-label={`Mark done: ${t.title}`} title="Mark done" onClick={() => finish(t)}><span /></button>
              ) : null}
              {t.href ? <a className={css.copy} href={t.href}>{copy}</a> : <div className={css.copy}>{copy}</div>}
              {t.done || !t.href ? null : <a className={css.btn} href={t.href}>{t.action}</a>}
            </li>
          );
        })}
      </ul>
      <More total={rows.length} open={open} onToggle={() => setOpen((v) => !v)} />
    </Card>
  );
}

function DoneCard({ items }: { items?: Done[] }) {
  const [open, setOpen] = useState(false);
  const rows = items || [];
  return (
    <Card id="done" title="Finished today" count={rows.filter((d) => d.ok).length} order={5} link={{ href: "/runs", label: "All runs" }}>
      {!items ? <p className={css.empty}>Loading…</p> : rows.length === 0 ? <p className={css.empty}>Workflows, routines and tasks your agents finish today show up here.</p> : null}
      <ul className={css.list}>
        {(open ? rows : rows.slice(0, SHOW)).map((d) => (
          <li key={d.id} className={css.row}>
            <span className={`${css.dot} ${d.ok ? "" : css.bad}`} aria-label={d.ok ? "Finished" : "Failed"}>{d.ok ? <Check /> : <Bang />}</span>
            <a className={css.copy} href={d.href}>
              <strong>{d.title}</strong>
              <small>{d.ok ? d.detail : `Didn't finish${d.detail ? `: ${d.detail}` : ""}`}</small>
            </a>
            <span className={css.time}>{relativeTime(d.at || undefined)}</span>
          </li>
        ))}
      </ul>
      <More total={rows.length} open={open} onToggle={() => setOpen((v) => !v)} />
    </Card>
  );
}

function ScheduleCard({ events, schedule, error, now, tz, onRetry }: { events: Event[]; schedule: Schedule | null; error: string; now: number; tz?: string; onRetry: () => void }) {
  const days: { name: string; events: Event[] }[] = [];
  for (const e of events) {
    const name = dayName(e.start, tz);
    const last = days[days.length - 1];
    if (last?.name === name) last.events.push(e);
    else days.push({ name, events: [e] });
  }
  return (
    <Card id="schedule" title="Your schedule" count={events.length} order={1} link={{ href: "/meetings", label: "Meetings" }}>
      {error ? (
        <p className={css.err}>{error} <button type="button" className={css.btn} onClick={onRetry}>Try again</button></p>
      ) : !schedule ? (
        <p className={css.empty}>Reading your calendar…</p>
      ) : !schedule.connected ? (
        <p className={css.empty}>Connect your calendar to see meetings here and hear about them before they start. <a className={css.link} href="/connectors">Connect a calendar</a></p>
      ) : events.length === 0 ? (
        <p className={css.empty}>Nothing on your calendar today or tomorrow.</p>
      ) : null}
      {schedule?.problems.length ? <p className={css.err}>{schedule.problems.join(", ")} couldn't be read. <a href="/connectors">Check the connection</a>.</p> : null}
      {days.map((d) => (
        <div key={d.name}>
          <h3 className={css.day}>{d.name}</h3>
          <ul className={css.list}>
            {d.events.map((e) => (
              <li key={e.id} className={`${css.row} ${minutesTo(e.start, now) <= 0 ? css.now : ""}`}>
                <span className={css.clock}>{minutesTo(e.start, now) <= 0 ? "Now" : clock(e.start, tz)}</span>
                <a className={css.copy} href="/meetings">
                  <strong>{e.title}</strong>
                  <small>{withPeople(e) || e.calendar}</small>
                </a>
                {e.join_url ? <a className={css.btn} href={e.join_url} target="_blank" rel="noreferrer">Join</a> : null}
              </li>
            ))}
          </ul>
        </div>
      ))}
    </Card>
  );
}

function WorkingCard({ items }: { items: Working[] }) {
  return (
    <Card id="working" title="Working now" count={items.length} order={4}>
      <ul className={css.list}>
        {items.map((w) => (
          <li key={w.id} className={css.row}>
            <a className={css.copy} href={w.href}>
              <strong>{w.title}</strong>
              <small>{w.detail}</small>
            </a>
            <span className={css.time}>{relativeTime(w.at || undefined)}</span>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function RoutinesCard({ items, tz }: { items?: Run[]; tz?: string }) {
  const [open, setOpen] = useState(false);
  const rows = items || [];
  return (
    <Card id="routines" title="Runs by itself" count={rows.length} order={6} link={{ href: "/routines", label: "Routines" }}>
      {!items ? <p className={css.empty}>Loading…</p> : rows.length === 0 ? <p className={css.empty}>No routines yet. Ask an agent to do something every day, or build a workflow.</p> : null}
      <ul className={css.list}>
        {(open ? rows : rows.slice(0, SHOW)).map((r) => (
          <li key={r.id} className={css.row}>
            <a className={css.copy} href={r.href}>
              <strong>{r.title}</strong>
              <small>{r.at ? `Next ${dueText(r.at, tz)}` : r.when || r.detail}</small>
            </a>
          </li>
        ))}
      </ul>
      <More total={rows.length} open={open} onToggle={() => setOpen((v) => !v)} />
    </Card>
  );
}

function Check() {
  return <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden><path d="m5 12.5 4.5 4.5L19 7.5" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" /></svg>;
}

function Bang() {
  return <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden><path d="M12 6.5v7M12 17.4v.1" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" /></svg>;
}

function Arrow() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden>
      <path d="M12 18V6M6.5 11.5 12 6l5.5 5.5" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

/** "Good morning, Gaurav": the words rise in one after another. It plays
 * once, when the digest opens; its refresh doesn't replay it. Still under prefers-reduced-motion. */
function Greeting({ greeting, name }: { greeting: string; name: string }) {
  const words = greeting.split(" ");
  return (
    <h1 className="today-greeting" aria-label={name ? `${greeting}, ${name}` : greeting}>
      {words.map((w, i) => (
        <span key={i} className="greet-word" style={{ ["--i" as string]: i }} aria-hidden>
          {w}
          {i < words.length - 1 || name ? (i === words.length - 1 ? "," : "") : ""}
          {i < words.length - 1 || name ? " " : ""}
        </span>
      ))}
      {name ? (
        <span className="greet-word greet-name" style={{ ["--i" as string]: words.length }} aria-hidden>
          {name}
        </span>
      ) : null}
    </h1>
  );
}
