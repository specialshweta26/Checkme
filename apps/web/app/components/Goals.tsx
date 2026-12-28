"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { AppShell } from "./AppShell";
import { Modal } from "./Modal";
import { NotifyButton } from "./NotifyButton";
import { comesAt } from "./Nudges";
import { chatHref, getMe, loadWorkspace, type Me } from "../lib";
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
  agent_id: string | null;
};
type Running = { kind: "routine" | "reminder" | "event"; id: string; title: string; status: string; href: string; when: string; next: string | null };
type Detail = Goal & { running: Running[]; activity: { id: number; title: string; detail: string; at: string }[] };

const AREAS = ["Health", "Relationships", "Finance", "Career", "Interests", "Productivity"];
const KIND = { routine: "Routine", reminder: "Reminder", event: "Calendar event" };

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

  /** Start a new chat with the user's words already sent, so planning begins at once. */
  function begin(message: string) {
    if (!me || !agent) return;
    sessionStorage.setItem("checkme.draft." + me.user_id, JSON.stringify({ text: message, agent, send: true }));
    location.assign(chatHref({ agent, fresh: true }));
  }

  function plan(e: FormEvent) {
    e.preventDefault();
    if (text.trim()) begin(`I have a new goal: ${text.trim()}. Plan it with me and follow it up.`);
  }

  function talk(g: Goal) {
    if (g.session_id) location.assign(chatHref({ agent: g.agent_id, conversation: g.session_id }));
    else begin(`Let's work on my goal: ${g.text}. Plan it with me and follow it up.`);
  }

  const change = (g: Goal, body: object, close = false) =>
    run(async () => {
      await call(`/${g.id}`, "PATCH", body);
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
  const problem = error ? <p role="alert" className={base.error}>{error}</p> : null;

  return (
    <AppShell current="goals" me={me}>
      <main className={`${base.page} ${s.page}`}>
        <h1>Goals</h1>
        <p>Tell me what you want to achieve. I&apos;ll plan it with you, set up what helps, and check in without being asked.</p>
        <form className={s.ask} onSubmit={plan}>
          <input value={text} maxLength={300} onChange={(e) => setText(e.target.value)} placeholder="What are you working toward?" aria-label="Your goal" />
          <button className={base.primary} disabled={!agent || !text.trim()}>Plan it with me</button>
        </form>
        <div className={s.notify}><NotifyButton quiet lead="Let me reach you for check-ins, even with Lumio closed." /></div>
        {!open && !area ? problem : null}
        {goals === null ? (
          error ? <button onClick={() => run(load)}>Try again</button> : <p role="status">Loading…</p>
        ) : (
          <>
            {of("active").length ? (
              <section aria-label="Your goals">
                <h2>Your goals</h2>
                <ul className={s.list}>
                  {of("active").map((g) => (
                    <li key={g.id}>
                      <input type="checkbox" checked={false} disabled={busy} aria-label={`Mark done: ${g.text}`} onChange={() => change(g, { status: "done" })} />
                      <button className={s.goal} onClick={() => run(() => show(g.id))}>
                        <strong>{g.text}</strong>
                        <span>{standing(g)}</span>
                        {g.next_check_in && (g.headline || g.about) ? <small>{comesAt(g.next_check_in, "Next check-in")}</small> : null}
                      </button>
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
                {[...AREAS, "Something else"].map((a) => (
                  <button key={a} onClick={() => setArea(a)}>{a}<span aria-hidden>›</span></button>
                ))}
              </div>
            </section>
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
          <Modal title={AREAS.includes(area) ? `Create a ${area.toLowerCase()} goal` : "Create a goal"} close={shut}>
            <p>First we&apos;ll work out the goal together in chat. I&apos;ll ask a few questions to see what you&apos;re after. Once it&apos;s set, I&apos;ll follow it here and check in with you.</p>
            <button
              className={base.primary}
              disabled={!agent}
              onClick={() => begin(AREAS.includes(area) ? `Help me set a ${area.toLowerCase()} goal, plan it with me and follow it up.` : "Help me set a goal, plan it with me and follow it up.")}
            >
              Let&apos;s do it
            </button>
          </Modal>
        ) : null}
        {open ? (
          <Modal title={open.text} close={shut}>
            {open.about ? <p>{open.about}</p> : null}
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
                <button className={base.primary} disabled={busy || !renaming.trim()}>Save</button>
              </form>
            ) : (
              <div className={s.foot}>
                {open.status === "active" ? <button className={base.primary} onClick={() => talk(open)}>Talk about it</button> : null}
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
