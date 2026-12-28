"use client";

import { useCallback, useEffect, useState } from "react";
import { AppShell } from "../../components/AppShell";
import { apiError, getMe, type Me } from "../../lib";
import { performanceLabel, usageLabel, usageTitle, type TurnPerformance, type TurnUsage } from "../../usageLine";
import css from "./person.module.css";
import { SelectBox } from "../../components/SelectBox";

// One person for an admin (apps/api/app/admin/observe.py, docs/ADMIN.md "One person"): agents, connectors, use, and what
// ran for each reply and background job. No message text, tool inputs or results are sent here.

type Use = { calls: number; input: number; cached: number; output: number };
type Person = {
  user: { id: string; email: string; name: string; provider: string; timezone: string; created_at: string | null; suspended: boolean };
  days: number;
  agents: { id: string; name: string; title: string; default: boolean; archived: boolean; model: string; replies: number; failed: number; tokens: number; cost_usd: number | null; jobs: number; last_reply: string | null }[];
  default_model: string;
  connectors: { name: string; provider: string; kind: string; enabled: boolean; health: string; problem: string; synced_at: string | null }[];
  model_keys: { provider: string; status: string }[];
  by_day: ({ day: string } & Use)[];
  by_model: ({ feature: string; model: string } & Use)[];
  routines: number;
  workflows: number;
};
type Tool = { tool: string; ms: number | null; status: string; error: string };
type Item = {
  type: "reply" | "job";
  id: string;
  at: string;
  chat: string;
  agent: string;
  status: string;
  ms: number;
  usage: TurnUsage | null;
  performance?: TurnPerformance | null;
  model_ms?: number;
  model_calls?: number;
  connector_ms?: number;
  stages?: Record<string, number>;
  tools?: Tool[];
  calls?: { connector?: string; tool?: string; ms?: number; pages?: number; cached?: boolean }[];
  kind?: string;
  role?: string;
  error?: string;
  attempts?: number;
  helper?: boolean;
  computer?: string;
  steps?: number;
};
type Step = { tool: string; ms: number; ok: boolean; error: string; at: string; attempt: number };

const compact = (n: number) => (n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1e3 ? `${Math.round(n / 1e3)}k` : String(n));
const secs = (ms?: number | null) => (ms == null ? "" : ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(ms < 10000 ? 1 : 0)} s`);
const when = (s: string | null) => (s ? new Date(s).toLocaleString(undefined, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" }) : "never");
const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;
const words = (s: string) => s.replace(/_/g, " ");

async function get(path: string) {
  const res = await fetch(path, { credentials: "include" }).catch(() => null);
  return { ok: !!res?.ok, status: res?.status || 0, data: res ? await res.json().catch(() => ({})) : {} };
}

export default function PersonPage() {
  const [me, setMe] = useState<Me | null>(null);
  const [id, setId] = useState("");
  const [days, setDays] = useState(30);
  const [person, setPerson] = useState<Person | null>(null);
  const [items, setItems] = useState<Item[] | null>(null);
  const [next, setNext] = useState<string | null>(null);
  const [agent, setAgent] = useState("");
  const [problems, setProblems] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    getMe().then((u) => (u ? setMe(u) : window.location.replace("/login")));
    setId(new URLSearchParams(window.location.search).get("id") || "");
  }, []);

  useEffect(() => {
    if (!me || !id) return;
    let gone = false;
    get(`/api/admin/users/${encodeURIComponent(id)}?days=${days}`).then((r) => {
      if (gone) return;
      if (r.ok) setPerson(r.data);
      else setError(r.status === 404 ? "There's nothing here. This page is for Lumio admins." : apiError(r.data, "Couldn't load this person."));
    });
    return () => {
      gone = true;
    };
  }, [me, id, days]);

  const load = useCallback(
    async (before: string | null) => {
      setLoading(true);
      const q = new URLSearchParams({ agent, problems: String(problems), ...(before ? { before } : {}) });
      const r = await get(`/api/admin/users/${encodeURIComponent(id)}/activity?${q}`);
      setLoading(false);
      if (!r.ok) return r.status === 404 ? undefined : setError(apiError(r.data, "Couldn't load the activity."));
      setItems((cur) => (before && cur ? [...cur, ...r.data.items] : r.data.items));
      setNext(r.data.next);
    },
    [id, agent, problems],
  );

  useEffect(() => {
    if (me && id) void load(null);
  }, [me, id, load]);

  const top = Math.max(1, ...(person?.by_day || []).map((d) => d.input + d.output));
  const total = (person?.by_day || []).reduce((n, d) => n + d.input + d.output, 0);
  const cachedShare = person ? person.by_day.reduce((n, d) => n + d.cached, 0) / Math.max(1, person.by_day.reduce((n, d) => n + d.input, 0)) : 0;
  return (
    <AppShell me={me} current="admin">
      <div className="page">
        <div className={`tasks-page ${css.page}`}>
          <a className={css.back} href="/admin">Admin console</a>
          {error ? <p className="err" role="alert">{error}</p> : null}
          {person ? (
            <>
              <div className={css.head}>
                <div>
                  <h1>{person.user.name || person.user.email}</h1>
                  <p className="muted">{person.user.email} · {person.user.provider} · {person.user.timezone} · joined {when(person.user.created_at)}{person.user.suspended ? " · suspended" : ""}</p>
                </div>
                <SelectBox className="field" value={days} onChange={(e) => setDays(Number(e.target.value))} aria-label="Period">
                  <option value={1}>Last 24 hours</option>
                  <option value={7}>Last 7 days</option>
                  <option value={30}>Last 30 days</option>
                  <option value={90}>Last 90 days</option>
                </SelectBox>
              </div>

              <section className="task-card stack">
                <strong>Agents</strong>
                <ul className={css.rows}>
                  {person.agents.map((a) => (
                    <li key={a.id}>
                      <button type="button" className={css.agent} aria-pressed={agent === a.id} onClick={() => setAgent(agent === a.id ? "" : a.id)}>
                        <span><b>{a.name}</b> <span className="faint">{[a.default ? "main agent" : "", a.archived ? "archived" : "", a.model || (person.default_model ? `${person.default_model} (their default)` : "Lumio's model")].filter(Boolean).join(" · ")}</span></span>
                        <span className="muted">
                          {a.replies ? plural(a.replies, "reply", "replies") : "No replies"}{a.jobs ? ` · ${plural(a.jobs, "job", "jobs")}` : ""} · {compact(a.tokens)} tokens{a.cost_usd != null ? ` · $${a.cost_usd.toFixed(2)}` : ""}
                          {a.failed ? <span className="err"> · {a.failed} failed</span> : null}
                        </span>
                        <span className="faint">{a.last_reply ? `last reply ${when(a.last_reply)}` : "no replies in this period"}</span>
                      </button>
                    </li>
                  ))}
                </ul>
              </section>

              <div className={css.pair}>
                <section className="task-card stack">
                  <strong>Tokens per day</strong>
                  <span className="muted">{compact(total)} in all · {Math.round(cachedShare * 100)}% of the input came from the cache</span>
                  {person.by_day.length ? (
                    <div className={css.bars} role="img" aria-label={person.by_day.map((d) => `${d.day}: ${compact(d.input + d.output)}`).join(", ")}>
                      {person.by_day.map((d) => (
                        <span key={d.day} title={`${d.day}: ${compact(d.input)} in (${compact(d.cached)} cached), ${compact(d.output)} out, ${d.calls} calls`} style={{ height: `${Math.max(3, (100 * (d.input + d.output)) / top)}%` }} />
                      ))}
                    </div>
                  ) : <span className="faint">Nothing used in this period.</span>}
                  <ul className={css.rows}>
                    {person.by_model.slice(0, 8).map((m) => (
                      <li key={m.feature + m.model} className={css.line}><span>{m.model} <span className="faint">{m.feature}</span></span><span className="muted">{m.input + m.output ? `${compact(m.input + m.output)} tokens · ` : ""}{plural(m.calls, "call", "calls")}</span></li>
                    ))}
                  </ul>
                </section>
                <section className="task-card stack">
                  <strong>Connectors</strong>
                  <span className="muted">{plural(person.routines, "active routine", "active routines")} · {plural(person.workflows, "workflow", "workflows")} · own keys: {person.model_keys.map((k) => k.provider + (k.status === "ok" ? "" : " (not working)")).join(", ") || "none"}</span>
                  <ul className={css.rows}>
                    {person.connectors.map((c, n) => (
                      <li key={n} className={css.line}>
                        <span>{c.name} <span className="faint">{c.provider}</span>{c.problem ? <span className={css.why}>{c.problem}</span> : null}</span>
                        <span className={c.enabled && c.health !== "ok" && c.health !== "pending" ? "err" : "muted"}>{!c.enabled ? "off" : c.health === "ok" ? "working" : words(c.health)}</span>
                      </li>
                    ))}
                    {!person.connectors.length ? <li className="faint">None connected.</li> : null}
                  </ul>
                </section>
              </div>

              <section className="task-card stack">
                <div className={css.head}>
                  <strong>What ran</strong>
                  <div className={css.filters}>
                    <SelectBox className="field" value={agent} onChange={(e) => setAgent(e.target.value)} aria-label="Agent">
                      <option value="">All agents</option>
                      {person.agents.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
                    </SelectBox>
                    <label className={css.check}><input type="checkbox" checked={problems} onChange={(e) => setProblems(e.target.checked)} /> Failed only</label>
                  </div>
                </div>
                <span className="faint">Every reply and background job, latest first. What was written, and what tools were given or returned, isn&apos;t shown.</span>
                <ul className={css.rows}>
                  {(items || []).map((i) => <Run key={i.type + i.id} item={i} userId={id} />)}
                  {items && !items.length ? <li className="faint">Nothing to show.</li> : null}
                </ul>
                {next ? <button type="button" className="btn secondary" disabled={loading} onClick={() => void load(next)}>{loading ? "Loading…" : "Show earlier"}</button> : null}
              </section>
            </>
          ) : !error ? <p className="muted">Loading…</p> : null}
        </div>
      </div>
    </AppShell>
  );
}

function Run({ item: i, userId }: { item: Item; userId: string }) {
  const [steps, setSteps] = useState<Step[] | null>(null);
  const [failed, setFailed] = useState(false);
  const count = i.type === "job" ? i.steps || 0 : i.tools?.length || 0;
  const bad = i.status === "failed" || !!i.tools?.some((t) => t.status === "error");

  async function open(isOpen: boolean) {
    if (!isOpen || i.type !== "job" || steps || !count) return;
    const r = await get(`/api/admin/users/${encodeURIComponent(userId)}/jobs/${i.id}`);
    setFailed(!r.ok);
    if (r.ok) setSteps(r.data.steps);
  }

  const usage = usageLabel(i.usage);
  const speed = performanceLabel(i.performance) || (i.model_calls ? `${secs(i.model_ms)} model · ${secs(i.ms)} elapsed · ${i.model_calls} model calls · ${i.calls?.length || 0} connector calls (${secs(i.connector_ms)} total)` : "");
  return (
    <li>
      <details className={css.run} onToggle={(e) => void open(e.currentTarget.open)}>
        <summary>
          <span><b>{i.agent || "Lumio"}</b> <span className="muted">{i.type === "reply" ? "replied" : `${i.helper ? "helper" : words(i.kind || "")} job`}{i.ms ? ` in ${secs(i.ms)}` : ""}</span> <span className={bad ? "err" : "faint"}>{i.status !== "done" ? words(i.status) : bad ? "a tool failed" : ""}</span></span>
          <span className="faint">{plural(count, "tool call", "tool calls")} · {when(i.at)}</span>
          {usage || speed ? <span className={css.usage} title={usageTitle(i.usage)}>{[usage, speed].filter(Boolean).join(" · ")}</span> : null}
        </summary>
        {i.error ? <p className="err">{i.error}</p> : null}
        {i.type === "job" ? (
          <p className="faint">{[words(i.role || ""), i.computer ? `ran on ${i.computer}` : "", (i.attempts || 0) > 1 ? `${i.attempts} attempts` : ""].filter(Boolean).join(" · ")}</p>
        ) : null}
        <ol className={css.steps}>
          {(i.tools || []).map((t, n) => <ToolRow key={n} name={t.tool} ms={t.ms} error={t.error} note={t.status === "ran" ? "" : t.status} bad={t.status === "error"} />)}
          {(steps || []).map((s, n) => <ToolRow key={n} name={s.tool} ms={s.ms} error={s.error} note={s.ok ? "" : "error"} bad={!s.ok} />)}
        </ol>
        {failed ? <p className="err">Couldn&apos;t load the steps. Close and open this again.</p> : null}
        {!count ? <p className="faint">No tools were used.</p> : null}
        {i.calls?.length ? (
          <>
            <p className={css.sub}>Connector calls</p>
            <ol className={css.steps}>
              {i.calls.map((c, n) => <ToolRow key={n} name={[c.connector, c.tool].filter(Boolean).join(" · ")} ms={c.cached ? null : c.ms ?? null} note={[c.cached ? "cached" : "", (c.pages || 0) > 1 ? `${c.pages} pages` : ""].filter(Boolean).join(" · ")} />)}
            </ol>
          </>
        ) : null}
        {i.stages && Object.keys(i.stages).length ? <p className="faint">Time by stage: {Object.entries(i.stages).map(([k, v]) => `${words(k)} ${secs(v)}`).join(" · ")}</p> : null}
        <p className="faint">{i.type === "job" ? "Job" : "Reply"} {i.id}{i.chat ? ` · chat ${i.chat}` : ""}</p>
      </details>
    </li>
  );
}

function ToolRow({ name, ms, note, error, bad }: { name: string; ms: number | null; note?: string; error?: string; bad?: boolean }) {
  return (
    <li>
      <span className={css.tool}>{name}</span>
      <span className={bad ? "err" : "faint"}>{[note, secs(ms)].filter(Boolean).join(" · ")}</span>
      {error ? <span className={css.why}>{error}</span> : null}
    </li>
  );
}
