"use client";

import { useEffect, useState } from "react";
import { Modal } from "./Modal";
import { AppShell } from "./AppShell";
import { chatHref, getMe, loadWorkspace, type Me } from "../lib";
import type { Goal } from "../digest/GoalsPanel";
import s from "./Discovery.module.css";

type Step = { text: string; done: boolean };
type Plan = { category: string; steps: Step[] };
type Item = Goal & { plan?: Partial<Plan> };
type Idea = { id: string; topic: string; title: string; prompt: string };
type Prefs = { style: string; favorites: string[]; hidden: string[] };
const starters = [
  [
    "Work",
    "Find the story behind a number",
    "Help me understand a change in a business metric. Ask which metric, period and source to compare, then check coverage before explaining the change.",
  ],
  [
    "Work",
    "Turn a meeting into a plan",
    "Ask me for notes, then extract decisions, owners and due dates. Highlight anything that still needs a decision.",
  ],
  [
    "Productivity",
    "Make room for deep work",
    "Help me design a focused week. Ask about my deadlines, then propose two uninterrupted work blocks. Leave my calendar unchanged.",
  ],
  [
    "Health",
    "Design a routine that fits",
    "Ask about my schedule and preferences, then suggest a simple weekly routine with a low-effort alternative for busy days.",
  ],
  [
    "Finance",
    "Review recurring costs",
    "Help me review subscriptions from a list I provide. Group them by use, show monthly totals and flag possible duplicates.",
  ],
  [
    "Career",
    "Get ready for a one-on-one",
    "Ask about my recent work and help me draft a short update covering progress, blockers and one request.",
  ],
  [
    "Relationships",
    "Plan a thoughtful catch-up",
    "Help me plan a low-key catch-up. Ask who it's for and what we enjoy doing together.",
  ],
  [
    "Interests",
    "Try a weekend project",
    "Ask what I’m curious about and what I have at home. Suggest three projects I can finish in a weekend.",
  ],
  [
    "Travel",
    "Plan a day away",
    "Ask for my starting point and dates, then compare three day trips by travel time and cost. Do not book anything.",
  ],
  [
    "Work",
    "Check a dataset before analysis",
    "Ask for the dataset, then inspect its columns, missing values, date range and duplicate records. Explain what it can reliably answer.",
  ],
];
const path = "/api/goals";
async function request<T>(url: string, body?: object, method = "PATCH"): Promise<T> {
  const res = await fetch(
    url,
    body
      ? { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
      : { cache: "no-store" },
  );
  const data = await res.json();
  if (!res.ok) throw Error(typeof data.detail === "string" ? data.detail : "Could not save changes. Try again.");
  return data;
}
function makeIdeas(goals: Item[], me: Me): Idea[] {
  const rows: Idea[] = [];
  for (const g of goals.filter((g) => g.status === "active")) {
    const next = g.plan?.steps?.find((st) => !st.done);
    rows.push({
      id: "goal-" + g.id,
      topic: g.plan?.category || "Goals",
      title: next?.text || g.text,
      prompt:
        "Help me take the next step toward this goal: " +
        g.text +
        (next ? "\nMy next subgoal is " + next.text : "") +
        "\nSuggest a concrete action I can finish today. Ask before making changes.",
    });
  }
  for (const c of me.connectors.filter((c) => c.enabled && c.health === "ok").slice(0, 5)) {
    rows.push({
      id: "source-" + c.id,
      topic: "Connected apps",
      title: "Explore " + c.name,
      prompt:
        "What can you help me do with " +
        c.name +
        "? Check the available tools and suggest three useful tasks. Don't modify any data.",
    });
  }
  return [...rows, ...starters.map(([topic, title, prompt]) => ({ id: "idea-" + title, topic, title, prompt }))];
}
/** Ideas to try, some drawn from the user's goals and connected apps. Goals have their own page (Goals.tsx). */
export function Discovery() {
  const [me, setMe] = useState<Me | null>(null),
    [goals, setGoals] = useState<Item[]>([]),
    [prefs, setPrefs] = useState<Prefs>({ style: "conversational", hidden: [], favorites: [] });
  const [busy, setBusy] = useState(false),
    [ready, setReady] = useState(false),
    [error, setError] = useState(""),
    [agent, setAgent] = useState("");
  const [idea, setIdea] = useState<Idea | null>(null),
    [filter, setFilter] = useState("All"),
    [search, setSearch] = useState("");
  const close = () => {
    if (!busy) {
      setIdea(null);
      setError("");
    }
  };
  async function run(fn: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Please try again.");
    } finally {
      setBusy(false);
    }
  }
  async function load() {
    const u = await getMe();
    if (!u) {
      location.assign("/login");
      return;
    }
    const [r, p, w] = await Promise.all([
      request<{ goals: Item[] }>(path + "?all=true"),
      request<Prefs>(path + "/preferences/chat"),
      loadWorkspace(),
    ]);
    setMe(u);
    setPrefs(p);
    setGoals(r.goals);
    setAgent(w.default_agent_id || w.agents[0]?.id || "");
    setReady(true);
  }
  useEffect(() => {
    void run(load);
  }, []);
  const updatePrefs = (delta: Partial<Prefs>) =>
    run(async () => setPrefs(await request<Prefs>(path + "/preferences/chat", delta)));
  const saved = (id: string) => prefs.favorites.includes(id);
  const ideas = me ? makeIdeas(goals, me) : [];
  const topics = Array.from(new Set(ideas.map((i) => i.topic)));
  const showIdeas = ideas.filter(
    (i) =>
      (filter === "Hidden"
        ? prefs.hidden.includes(i.id)
        : !prefs.hidden.includes(i.id) &&
          (filter === "All" || filter === i.topic || (filter === "Saved" && saved(i.id)))) &&
      [i.title, i.topic, i.prompt].join(" ").toLowerCase().includes(search.trim().toLowerCase()),
  );
  function prepare(text: string) {
    if (!agent || !me) return;
    try {
      sessionStorage.setItem("checkme.draft." + me.user_id, JSON.stringify({ text, agent }));
      location.assign(chatHref({ agent, fresh: true }));
    } catch {
      setError("Couldn’t open chat. Copy your draft to continue.");
    }
  }
  function ideaCard(i: Idea) {
    const hidden = prefs.hidden.includes(i.id);
    return (
      <article key={i.id} className={s.idea}>
        <div className={s.row}>
          <span className={s.label}>{i.topic}</span>
          <button
            aria-pressed={saved(i.id)}
            disabled={busy}
            onClick={() =>
              updatePrefs({
                favorites: saved(i.id)
                  ? prefs.favorites.filter((v) => v !== i.id)
                  : [i.id, ...prefs.favorites].slice(0, 100),
              })
            }
          >
            {saved(i.id) ? "★ Saved" : "☆ Save"}
          </button>
        </div>
        <button className={s.preview} onClick={() => setIdea(i)}>
          <strong>{i.title}</strong>
          <span>{i.prompt}</span>
        </button>
        <div className={s.actions}>
          <button onClick={() => setIdea(i)}>Try it ↗</button>
          <button
            onClick={() => {
              setFilter(i.topic);
              setSearch("");
            }}
          >
            View topic
          </button>
          <button
            disabled={busy}
            onClick={() =>
              updatePrefs({
                hidden: hidden ? prefs.hidden.filter((v) => v !== i.id) : [i.id, ...prefs.hidden].slice(0, 100),
              })
            }
          >
            {hidden ? "Restore" : "Hide"}
          </button>
        </div>
      </article>
    );
  }
  const feedback = error ? (
    <p role="alert" className={s.error}>
      {error}
    </p>
  ) : null;
  return (
    <AppShell current="ideas" me={me}>
      <main className={s.page}>
        <header className={s.hero}>
          <div>
            <div className={s.label}>Start a conversation</div>
            <h1>Ideas</h1>
            <p>Explore a suggestion, make it your own, then take it to chat.</p>
          </div>
          <a href="/goals">View goals →</a>
        </header>
        {!idea && feedback}
        {!ready ? (
          error ? (
            <button onClick={() => run(load)}>Try again</button>
          ) : (
            <p role="status">Loading…</p>
          )
        ) : (
          <>
            <input
              type="search"
              aria-label="Search ideas"
              placeholder="Search ideas"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
            <div className={s.filters}>
              {["All", "Saved", ...topics, "Hidden"].map((t) => (
                <button key={t} aria-pressed={filter === t} onClick={() => setFilter(t)}>
                  {t}
                </button>
              ))}
            </div>
            {!showIdeas.length ? (
              <p>No matching ideas. Try another category or clear your search.</p>
            ) : filter === "All" && !search ? (
              <>
                <section>
                  <h2>For you</h2>
                  <div className={s.grid}>{showIdeas.slice(0, 3).map(ideaCard)}</div>
                </section>
                {topics.map((topic) => {
                  const group = showIdeas.slice(3).filter((i) => i.topic === topic);
                  return group.length ? (
                    <section key={topic}>
                      <h2>{topic}</h2>
                      <div className={s.grid}>{group.map(ideaCard)}</div>
                    </section>
                  ) : null;
                })}
              </>
            ) : (
              <div className={s.grid}>{showIdeas.map(ideaCard)}</div>
            )}
          </>
        )}
        {idea && (
          <Modal title={idea.title} close={close}>
            <label>
              Message to Chief
              <textarea
                autoFocus
                rows={7}
                value={idea.prompt}
                onChange={(e) => setIdea({ ...idea, prompt: e.target.value })}
              />
            </label>
            <p>You can edit this again before sending.</p>
            {feedback}
            <button
              className={s.primary}
              disabled={!agent || !idea.prompt.trim()}
              onClick={() => prepare(idea.prompt)}
            >
              Open in chat →
            </button>
          </Modal>
        )}
      </main>
    </AppShell>
  );
}
