"use client";

import { useCallback, useEffect, useState, type CSSProperties, type FormEvent } from "react";
import { AppShell } from "./AppShell";
import { AREAS, IconBellSmall, IconCalendarSmall, IconCheck, IconFlame, IconPulse, IconRepeat, IconTalk, IconTarget, look } from "./GoalIcons";
import { Modal } from "./Modal";
import { NotifyButton } from "./NotifyButton";
import { comesAt } from "./Nudges";
import { chatHref, getMe, loadWorkspace, MAIN_CHAT, type Me } from "../lib";
import { PageHead } from "./PageHead";
import base from "./Discovery.module.css";
import s from "./Goals.module.css";

// Goals (docs/GOALS.md "The Goals page"): the user says what they want in words, the assistant plans it with them in chat,
// follows it and writes first. This page shows where each goal stands; nothing here has to be filled in by hand.

type Step = { text: string; done: boolean };
type Goal = {
  id: string;
  text: string;
  status: "active" | "proposed" | "done" | "retired";
  note?: string;
  plan?: { category?: string; steps?: Step[] };
  about: string;
  headline: string;
  rhythm: string;
  next_check_in: string | null;
  check_ins: "on" | "off" | "resting";
  session_id: string | null;
  on_chat_page?: boolean;
  agent_id: string | null;
  icon: string;
  uses_health: boolean;
  active_days?: string[];
};
type Running = { kind: "routine" | "reminder" | "event"; id: string; title: string; status: string; href: string; when: string; next: string | null };
type Detail = Goal & { running: Running[]; activity: { id: number; title: string; detail: string; at: string }[] };

const KIND = { routine: "Routine", reminder: "Reminder", event: "Calendar event" };
const KIND_ICON = { routine: IconRepeat, reminder: IconBellSmall, event: IconCalendarSmall };
const EXAMPLES = ["Run a 5k by March", "Read one book a month", "Save for a family trip", "Learn to play the guitar", "Sleep before 11", "Launch my side project"];
const ELSE = "Something else";

async function call<T>(path: string, method = "GET", body?: object): Promise<T> {
  const res = await fetch("/api/goals" + path, {
    method,
    cache: "no-store",
    credentials: "include",
    ...(body ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "That didn't work. Try again.");
  return data as T;
}

function standing(g: Goal) {
  if (g.headline) return g.headline;
  if (g.check_ins === "on" && g.next_check_in && !g.about && !g.plan?.steps?.length) return "I'm writing to you to plan this together.";
  const steps = g.plan?.steps || [];
  if (steps.length) return `${steps.filter((x) => x.done).length} of ${steps.length} steps done`;
  return "No plan yet. Open it and talk it through with me.";
}

const hue = (h: number) => ({ "--hue": h }) as CSSProperties;

/** The goal's icon inside a ring that fills as its plan's steps are done. */
function Badge({ goal, size = 52 }: { goal: Pick<Goal, "text" | "icon" | "plan">; size?: number }) {
  const { Icon } = look(goal.text, goal.plan?.category);
  const steps = goal.plan?.steps || [];
  const share = steps.length ? steps.filter((x) => x.done).length / steps.length : 0;
  return (
    <span className={s.badge} style={{ width: size, height: size }} aria-hidden>
      <svg viewBox="0 0 52 52">
        <circle cx="26" cy="26" r="24" />
        {share ? <circle cx="26" cy="26" r="24" pathLength={100} strokeDasharray={`${share * 100} 100`} className={s.ring} /> : null}
      </svg>
      {goal.icon ? <b>{goal.icon}</b> : <Icon size={size * 0.42} />}
    </span>
  );
}

/** The last seven days, today last: filled where something happened for the goal. */
function Week({ days }: { days: string[] }) {
  const week = Array.from({ length: 7 }, (_, i) => {
    const d = new Date();
    d.setDate(d.getDate() - 6 + i);
    return { key: d.toLocaleDateString("en-CA"), letter: d.toLocaleDateString("en-IN", { weekday: "narrow" }) };
  });
  const n = week.filter((d) => days.includes(d.key)).length;
  return (
    <span className={s.week} role="img" aria-label={`Progress on ${n} of the last 7 days`}>
      {week.map((d) => <i key={d.key} className={days.includes(d.key) ? s.hit : ""}>{d.letter}</i>)}
    </span>
  );
}

export function Goals() {
  const [me, setMe] = useState<Me | null>(null);
  const [agent, setAgent] = useState("");
  const [goals, setGoals] = useState<Goal[] | null>(null);
  const [text, setText] = useState("");
  const [area, setArea] = useState("");
  const [open, setOpen] = useState<Detail | null>(null);
  const [renaming, setRenaming] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [example, setExample] = useState(0);
  const [cheer, setCheer] = useState("");

  useEffect(() => {
    const timer = window.setInterval(() => setExample((n) => (n + 1) % EXAMPLES.length), 3500);
    return () => window.clearInterval(timer);
  }, []);
  useEffect(() => {
    if (!cheer) return;
    const timer = window.setTimeout(() => setCheer(""), 5000);
    return () => window.clearTimeout(timer);
  }, [cheer]);

  const load = useCallback(async () => setGoals((await call<{ goals: Goal[] }>("?all=true")).goals), []);
  const show = useCallback(async (id: string) => {
    setOpen(await call<Detail>(`/${id}/detail`));
    window.history.replaceState(null, "", `/goals?g=${id}`);
  }, []);

  const run = useCallback(async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : "That didn't work. Try again.");
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    void run(async () => {
      const user = await getMe();
      if (!user) return location.assign("/login");
      const [workspace] = await Promise.all([loadWorkspace(), load()]);
      setMe(user);
      setAgent(workspace.default_agent_id || workspace.agents[0]?.id || "");
      const id = new URLSearchParams(location.search).get("g");
      if (id) await show(id);
    });
    const again = () => {
      if (document.visibilityState === "visible") void load().catch(() => undefined);
    };
    const timer = window.setInterval(again, 30000);
    window.addEventListener("focus", again);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("focus", again);
    };
  }, [load, run, show]);

  /** Start a new chat on the Chat page with the user's words already sent, so planning begins at once. */
  function begin(message: string) {
    if (!me) return;
    sessionStorage.setItem("checkme.draft." + me.user_id, JSON.stringify({ text: message, agent: MAIN_CHAT, send: true }));
    location.assign(chatHref({ fresh: true }));
  }

  function plan(e: FormEvent) {
    e.preventDefault();
    if (text.trim()) begin(`I have a new goal: ${text.trim()}. Plan it with me and follow it up.`);
  }

  function talk(g: Goal) {
    if (g.session_id && g.on_chat_page) location.assign(chatHref({ conversation: g.session_id }));
    else begin(`Let's work on my goal: ${g.text}. Plan it with me and follow it up.`);
  }

  const change = (g: Goal, body: object, close = false) =>
    run(async () => {
      await call(`/${g.id}`, "PATCH", body);
      if ("status" in body && body.status === "done") setCheer(g.text);
      await load();
      if (close) shut();
      else if (open?.id === g.id) await show(g.id);
    });

  const shut = () => {
    setOpen(null);
    setArea("");
    setRenaming(null);
    setError("");
    window.history.replaceState(null, "", "/goals");
  };

  const of = (...status: Goal["status"][]) => (goals || []).filter((g) => status.includes(g.status));
  const steps = open?.plan?.steps || [];
  const active = of("active");
  const allSteps = active.flatMap((g) => g.plan?.steps || []);
  const next = active.map((g) => g.next_check_in).filter((x): x is string => Boolean(x)).sort()[0];
  const busyDays = new Set(active.flatMap((g) => g.active_days || [])).size;
  const problem = error ? <p role="alert" className={base.error}>{error}</p> : null;

  return (
    <AppShell current="goals" me={me}>
      <main className={`page ${base.page}`}>
        <PageHead page="goals" lead={<>Tell me what you want to achieve. I&apos;ll plan it with you, set up what helps, and check in without being asked.</>} />
        <form className={s.ask} onSubmit={plan}>
          <input value={text} maxLength={300} onChange={(e) => setText(e.target.value)} placeholder={EXAMPLES[example]} aria-label="Your goal" />
          <button className="btn" disabled={!agent || !text.trim()}>Plan it with me</button>
        </form>
        <div className={s.notify}><NotifyButton quiet lead="Let me reach you for check-ins, even with Lumio closed." /></div>
        {cheer ? (
          <div className={s.cheer} role="status">
            <span className={s.confetti} aria-hidden>{Array.from({ length: 14 }, (_, n) => <i key={n} style={{ "--n": n } as CSSProperties} />)}</span>
            <IconCheck size={22} />
            <p><strong>Well done.</strong> You finished “{cheer}”.</p>
          </div>
        ) : null}
        {active.length ? (
          <ul className={s.stats} aria-label="This week">
            <li><IconTarget size={18} /><strong>{active.length}</strong><span>{active.length === 1 ? "active goal" : "active goals"}</span></li>
            {allSteps.length ? <li><IconCheck size={18} /><strong>{allSteps.filter((x) => x.done).length}/{allSteps.length}</strong><span>steps done</span></li> : null}
            <li><IconFlame size={18} /><strong>{busyDays}/7</strong><span>days with progress</span></li>
            {next ? <li><IconBellSmall size={18} /><strong>{comesAt(next, "")}</strong><span>next check-in</span></li> : null}
          </ul>
        ) : null}
        {!open && !area ? problem : null}
        {goals === null ? (
          error ? <button onClick={() => run(load)}>Try again</button> : <p role="status">Loading…</p>
        ) : (
          <>
            {active.length ? (
              <section aria-label="Your goals">
                <h2>Your goals</h2>
                <ul className={s.cards}>
                  {active.map((g, n) => (
                    <li key={g.id} className={s.card} style={{ ...hue(look(g.text, g.plan?.category).hue), animationDelay: `${n * 60}ms` }}>
                      <button className={s.open} onClick={() => run(() => show(g.id))}>
                        <Badge goal={g} />
                        <span className={s.words}>
                          <strong>{g.text}</strong>
                          <span>{standing(g)}</span>
                        </span>
                      </button>
                      <div className={s.under}>
                        <Week days={g.active_days || []} />
                        {g.next_check_in && (g.headline || g.about) ? <small><IconBellSmall size={14} />{comesAt(g.next_check_in, "")}</small> : null}
                      </div>
                      <div className={s.acts}>
                        <button onClick={() => talk(g)}><IconTalk size={16} />Talk about it</button>
                        <button disabled={busy} aria-label={`Mark done: ${g.text}`} onClick={() => change(g, { status: "done" })}><IconCheck size={16} />Done</button>
                      </div>
                    </li>
                  ))}
                </ul>
              </section>
            ) : null}
            {of("proposed").length ? (
              <section aria-label="Suggested">
                <h2>Suggested</h2>
                <ul className={s.list}>
                  {of("proposed").map((g) => (
                    <li key={g.id}>
                      <div className={s.goal}>
                        <strong>{g.text}</strong>
                        {g.note ? <span>{g.note}</span> : null}
                      </div>
                      <button disabled={busy} onClick={() => change(g, { status: "active" })}>Accept</button>
                      <button disabled={busy} onClick={() => change(g, { status: "retired" })}>Dismiss</button>
                    </li>
                  ))}
                </ul>
              </section>
            ) : null}
            <section aria-label="Create a goal">
              <h2>Create a goal</h2>
              <div className={s.areas}>
                {AREAS.map((a, n) => (
                  <button key={a.name} style={{ ...hue(a.hue), animationDelay: `${n * 45}ms` }} onClick={() => setArea(a.name)}>
                    <span className={s.areaIcon} aria-hidden><a.Icon size={22} /></span>
                    <strong>{a.name}</strong>
                    <small>{a.hint}</small>
                  </button>
                ))}
              </div>
            </section>
            <a className={s.health} href="/health">
              <span className={s.areaIcon} aria-hidden><IconPulse size={22} /></span>
              <span><strong>Apple Health and fitness trackers</strong><small>Link your phone, and I can follow health goals from your real steps, sleep and workouts.</small></span>
            </a>
            {of("done", "retired").length ? (
              <details className={s.past}>
                <summary>Finished and paused · {of("done", "retired").length}</summary>
                <ul className={s.list}>
                  {of("done", "retired").map((g) => (
                    <li key={g.id}>
                      <button className={s.goal} onClick={() => run(() => show(g.id))}>
                        <strong>{g.text}</strong>
                        <span>{g.status === "done" ? "Finished" : "Paused"}</span>
                      </button>
                    </li>
                  ))}
                </ul>
              </details>
            ) : null}
          </>
        )}
        {area ? (
          <Modal title={(area !== ELSE) ? `Create a ${area.toLowerCase()} goal` : "Create a goal"} close={shut}>
            <p>First we&apos;ll work out the goal together in chat. I&apos;ll ask a few questions to see what you&apos;re after. Once it&apos;s set, I&apos;ll follow it here and check in with you.</p>
            <button
              className="btn"
              disabled={!agent}
              onClick={() => begin((area !== ELSE) ? `Help me set a ${area.toLowerCase()} goal, plan it with me and follow it up.` : "Help me set a goal, plan it with me and follow it up.")}
            >
              Let&apos;s do it
            </button>
          </Modal>
        ) : null}
        {open ? (
          <Modal title={open.text} close={shut}>
            <div className={s.sheetTop} style={hue(look(open.text, open.plan?.category).hue)}>
              <Badge goal={open} size={64} />
              <div>{open.about ? <p>{open.about}</p> : <p>{standing(open)}</p>}</div>
            </div>
            {open.headline ? <p className={s.now}>{open.headline}</p> : null}
            {steps.length ? (
              <section>
                <h3>Plan</h3>
                {steps.map((st, i) => (
                  <label className={s.step} key={i}>
                    <input
                      type="checkbox"
                      checked={st.done}
                      disabled={busy || open.status !== "active"}
                      onChange={() => change(open, { plan: { category: open.plan?.category || "Other", steps: steps.map((v, j) => (j === i ? { ...v, done: !v.done } : v)) } })}
                    />
                    <span>{st.done ? <s>{st.text}</s> : st.text}</span>
                  </label>
                ))}
              </section>
            ) : null}
            {open.status === "active" || open.running.length ? (
              <section>
                <h3>Running for this goal</h3>
                <ul className={s.running}>
                  {open.status === "active" ? (
                    <li>
                      <span className={s.kind} aria-hidden><IconTalk size={18} /></span>
                      <div>
                        <strong>Check-ins</strong>
                        <small>
                          {open.check_ins === "off"
                            ? "Off. I won't write first."
                            : open.check_ins === "resting"
                              ? "Resting, as my last messages went unanswered."
                              : [open.rhythm, comesAt(open.next_check_in, "Next")].filter(Boolean).join(" · ")}
                        </small>
                      </div>
                      <button disabled={busy} onClick={() => run(async () => {
                        await call(`/${open.id}/check-ins`, "POST", { on: open.check_ins !== "on" });
                        await Promise.all([show(open.id), load()]);
                      })}>
                        {open.check_ins === "on" ? "Turn off" : "Turn on"}
                      </button>
                    </li>
                  ) : null}
                  {open.running.map((r) => (
                    <li key={r.kind + r.id}>
                      <span className={s.kind} aria-hidden>{KIND_ICON[r.kind]({ size: 18 })}</span>
                      <div>
                        <strong>{r.title}</strong>
                        <small>{[KIND[r.kind], r.kind !== "routine" && r.next ? comesAt(r.next, "") : r.when, r.status === "paused" ? "paused" : ""].filter(Boolean).join(" · ")}</small>
                      </div>
                      <a href={r.href}>Open</a>
                    </li>
                  ))}
                </ul>
              </section>
            ) : null}
            {open.activity.length ? (
              <section>
                <h3>Activity</h3>
                <ol className={s.activity}>
                  {open.activity.map((a) => (
                    <li key={a.id}>
                      <small>{new Date(a.at).toLocaleDateString("en-IN", { day: "numeric", month: "short" })}</small>
                      <div>
                        <strong>{a.title}</strong>
                        {a.detail ? <span>{a.detail}</span> : null}
                      </div>
                    </li>
                  ))}
                </ol>
              </section>
            ) : null}
            {problem}
            {renaming !== null ? (
              <form className={s.ask} onSubmit={(e) => {
                e.preventDefault();
                void change(open, { text: renaming }).then(() => setRenaming(null));
              }}>
                <input autoFocus value={renaming} maxLength={300} aria-label="Goal" onChange={(e) => setRenaming(e.target.value)} />
                <button className="btn" disabled={busy || !renaming.trim()}>Save</button>
              </form>
            ) : (
              <div className={s.foot}>
                {open.status === "active" ? <button className="btn" onClick={() => talk(open)}>Talk about it</button> : null}
                {open.status === "active" ? <button disabled={busy} onClick={() => change(open, { status: "done" }, true)}>Done</button> : null}
                <button disabled={busy} onClick={() => change(open, { status: open.status === "active" ? "retired" : "active" }, true)}>
                  {open.status === "active" ? "Pause" : "Start again"}
                </button>
                <button onClick={() => setRenaming(open.text)}>Rename</button>
                <button
                  className={base.error}
                  disabled={busy}
                  onClick={() => {
                    if (confirm("Delete this goal and its log? Its routines are paused, not deleted."))
                      void run(async () => {
                        await call(`/${open.id}`, "DELETE");
                        shut();
                        await load();
                      });
                  }}
                >
                  Delete
                </button>
              </div>
            )}
          </Modal>
        ) : null}
      </main>
    </AppShell>
  );
}
