"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { AppShell } from "../../components/AppShell";
import { Markdown } from "../../components/Markdown";
import { Tabs } from "../../components/PageHead";
import { day } from "../../components/Privacy";
import { apiError, getMe, type Me } from "../../lib";
import css from "./privacy.module.css";

// Privacy and security for admins (apps/api/app/privacy/routes.py, docs/PRIVACY.md).

type Settings = {
  company: string; address: string; contact_name: string; contact_email: string; contact_phone: string; regions: string;
  log_days: number; answer_days: number; admins_need_two_step: boolean;
};
type Ask = { id: string; email: string; kind: string; message: string; status: string; answer: string; created_at: string; due_at: string };
type Text = "what" | "happened" | "cause" | "data_kinds" | "consequences" | "measures" | "prevention" | "advice";
type Incident = Record<Text, string> & {
  id: string; title: string; everyone: boolean; emails: string[]; affected: number; told: number; failed: number;
  found_at: string; report_due: string; board_told_at: string | null; board_reported_at: string | null; telling_at: string | null; people_told_at: string | null; closed_at: string | null;
};
type Data = {
  settings: Settings;
  draft: { privacy: string; terms: string; edited: boolean };
  published: { version: number; at: string } | null;
  consent: { people: number; accepted: number; withdrawn: number };
  processors: { name: string; does: string; receives: string }[];
  my_two_step: boolean;
  mail: boolean;
  requests: Ask[];
  incidents: Incident[];
};
type View = "notice" | "requests" | "breaches" | "services" | "rules";
type Say = { ok?: string; error?: string };

const at = (s: string | null) => (s ? new Date(s).toLocaleString(undefined, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" }) : "");

async function call(path: string, body?: unknown) {
  const res = await fetch(`/api/admin/privacy${path}`, {
    method: body === undefined ? "GET" : "POST", credentials: "include", cache: "no-store",
    headers: { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body),
  }).catch(() => null);
  return { ok: !!res?.ok, status: res?.status || 0, data: res ? await res.json().catch(() => ({})) : {} };
}

export default function PrivacyAdmin() {
  const [me, setMe] = useState<Me | null>(null);
  const [data, setData] = useState<Data | null>(null);
  const [view, setView] = useState<View>("notice");
  const [say, setSay] = useState<Say>({});
  const [blocked, setBlocked] = useState("");

  const load = useCallback(async () => {
    const r = await call("");
    if (r.ok) setData(r.data);
    else setBlocked(r.status === 404 ? "This page is for Lumio admins." : apiError(r.data, "Couldn't load this page. Reload it to try again."));
  }, []);

  useEffect(() => {
    getMe().then((u) => {
      if (!u) return window.location.replace("/login");
      setMe(u);
      void load();
    });
  }, [load]);

  /** Send, say how it went, and load the page's data again. */
  const send = useCallback(
    async (path: string, body: unknown, done: string) => {
      setSay({});
      const r = await call(path, body);
      setSay(r.ok ? { ok: done } : { error: apiError(r.data, "That didn't work. Try again.") });
      if (r.ok) await load();
      return r.ok;
    },
    [load],
  );

  const open = data?.requests.filter((r) => r.status === "open").length || 0;
  const live = data?.incidents.filter((i) => !i.closed_at).length || 0;
  return (
    <AppShell me={me} current="admin">
      <div className="page">
        <div className={`tasks-page ${css.page}`}>
          <a className={css.back} href="/admin">Admin console</a>
          <h1>Privacy and security</h1>
          <p className="muted">The privacy notice people accept, their requests, the breach register, and the companies that receive data.</p>
          {blocked ? <p className="err" role="alert">{blocked}</p> : null}
          {data ? (
            <>
              <Tabs<View> label="Privacy and security" value={view} onChange={(v) => { setSay({}); setView(v); }}
                options={[{ id: "notice", label: "Notice" }, { id: "requests", label: "Requests", count: open }, { id: "breaches", label: "Breaches", count: live, bad: live > 0 }, { id: "services", label: "Who gets data" }, { id: "rules", label: "Rules" }]} />
              <div aria-live="polite">
                {say.error ? <p className="err" role="alert">{say.error}</p> : null}
                {say.ok ? <p className="notice">{say.ok}</p> : null}
              </div>
              {view === "notice" ? <NoticeView data={data} send={send} /> : null}
              {view === "requests" ? <Requests rows={data.requests} send={send} /> : null}
              {view === "breaches" ? <Breaches data={data} send={send} /> : null}
              {view === "services" ? <Services data={data} /> : null}
              {view === "rules" ? <Rules data={data} send={send} /> : null}
            </>
          ) : null}
        </div>
      </div>
    </AppShell>
  );
}

type Send = (path: string, body: unknown, done: string) => Promise<boolean>;

const COMPANY: [keyof Settings, string, string][] = [
  ["company", "Legal name of the company", "Acme Private Limited"],
  ["address", "Postal address", ""],
  ["contact_name", "Who answers privacy questions", "Name or role"],
  ["contact_email", "Privacy contact email", "privacy@yourcompany.com"],
  ["contact_phone", "Phone (optional)", ""],
  ["regions", "Countries where data is processed", "Singapore, United States"],
];

function NoticeView({ data, send }: { data: Data; send: Send }) {
  const [form, setForm] = useState<Settings>(data.settings);
  const [which, setWhich] = useState<"privacy" | "terms">("privacy");
  const [text, setText] = useState({ privacy: data.draft.privacy, terms: data.draft.terms });
  const [show, setShow] = useState(false);
  const [again, setAgain] = useState(true);
  useEffect(() => {
    setForm(data.settings);
    setText({ privacy: data.draft.privacy, terms: data.draft.terms });
  }, [data]);
  const dirty = text.privacy !== data.draft.privacy || text.terms !== data.draft.terms;
  const todo = (text[which].match(/\[TO COMPLETE[^\]]*\]/g) || []).length;

  function saveCompany(e: FormEvent) {
    e.preventDefault();
    void send("/settings", Object.fromEntries(COMPANY.map(([k]) => [k, form[k]])), data.draft.edited ? "Saved. Your edited texts weren't changed; update them if they name the old details." : "Saved, and the draft uses it.");
  }
  function publish() {
    const first = !data.published;
    if (window.confirm(first || again ? `Publish this? All ${data.consent.people} people must accept it before they can go on using Lumio.` : "Publish this? People aren't asked to accept it again.")) void send("/publish", { ask_again: first || again }, "Published.");
  }

  return (
    <>
      <div className="task-card stack">
        <strong>{data.published ? `Version ${data.published.version}, published ${day(data.published.at)}` : "Nothing is published yet"}</strong>
        <span className="muted">
          {data.published
            ? `${data.consent.accepted} of ${data.consent.people} people accepted it. ${data.consent.withdrawn} withdrew.`
            : "People aren't asked anything until you publish. Fill in your company, have a lawyer check both texts, then publish."}
        </span>
      </div>
      <form className="task-card stack" onSubmit={saveCompany}>
        <strong>Your company</strong>
        <div className={css.fields}>
          {COMPANY.map(([key, label, hint]) => (
            <label key={key}>
              <span>{label}</span>
              <input className="field" type={key === "contact_email" ? "email" : "text"} placeholder={hint} value={String(form[key] ?? "")} onChange={(e) => setForm({ ...form, [key]: e.target.value })} />
            </label>
          ))}
        </div>
        <div className="row"><button className="btn" type="submit" disabled={dirty}>Save details</button>{dirty ? <span className="faint">Save the texts below first.</span> : null}</div>
      </form>
      <div className="task-card stack">
        <strong>The texts</strong>
        <span className="muted">A first draft that describes what Lumio does. It isn&apos;t legal advice: have a lawyer review it before you publish.</span>
        <Tabs label="Text" value={which} onChange={setWhich} options={[{ id: "privacy", label: "Privacy notice" }, { id: "terms", label: "Terms of use" }]} />
        {todo ? <p className="notice">{todo === 1 ? "One part is" : `${todo} parts are`} marked [TO COMPLETE…]. It can&apos;t be published until that&apos;s filled in.</p> : null}
        {show ? <div className={css.preview}><Markdown text={text[which]} /></div> : (
          <textarea className={`field ${css.text}`} aria-label={which === "privacy" ? "Privacy notice" : "Terms of use"} value={text[which]} onChange={(e) => setText({ ...text, [which]: e.target.value })} />
        )}
        <div className="row">
          <button className="btn" type="button" disabled={!dirty} onClick={() => send("/settings", { draft_privacy: text.privacy, draft_terms: text.terms }, "Draft saved.")}>Save draft</button>
          <button className="btn secondary" type="button" onClick={() => setShow(!show)}>{show ? "Edit" : "Preview"}</button>
          {data.draft.edited ? <button className="btn secondary" type="button" onClick={() => window.confirm("Replace your edited texts with a new first draft?") && send("/settings", { draft_privacy: "", draft_terms: "" }, "Started again from the first draft.")}>Start again</button> : null}
        </div>
        {data.published ? <label className={css.check}><input type="checkbox" checked={again} onChange={(e) => setAgain(e.target.checked)} /> Ask everyone to accept again (needed when the use of data changes)</label> : null}
        <div className="row"><button className="btn" type="button" disabled={dirty} onClick={publish}>Publish both texts</button></div>
      </div>
    </>
  );
}

function Requests({ rows, send }: { rows: Ask[]; send: Send }) {
  const [text, setText] = useState<Record<string, string>>({});
  if (!rows.length) return <p className="muted">No requests yet. People send them from Your data.</p>;
  return (
    <div className="task-list">
      {rows.map((r) => (
        <div className="task-card stack" key={r.id}>
          <strong>{r.kind}</strong>
          <span className="faint">{r.email} · {day(r.created_at)} · {r.status === "open" ? (new Date(r.due_at) < new Date() ? <span className="err">overdue since {day(r.due_at)}</span> : `answer by ${day(r.due_at)}`) : "answered"}</span>
          <span className={css.words}>{r.message}</span>
          {r.status === "open" ? (
            <>
              <textarea className="field" rows={3} aria-label={`Answer to ${r.email}`} placeholder="Your answer. They get it by email and on their page." value={text[r.id] || ""} onChange={(e) => setText({ ...text, [r.id]: e.target.value })} />
              <div className="row"><button className="btn" type="button" disabled={!text[r.id]?.trim()} onClick={() => send(`/requests/${r.id}/answer`, { answer: text[r.id] }, `Answer sent to ${r.email}.`)}>Send answer</button></div>
            </>
          ) : <span className={`muted ${css.words}`}>{r.answer}</span>}
        </div>
      ))}
    </div>
  );
}

const PARTS: [Text, string, string][] = [
  ["what", "What happened", "Plain words. People affected read this."],
  ["happened", "When it happened", "For example: on 3 March, between 2 and 4 pm"],
  ["data_kinds", "Which personal data", "For example: names, email addresses, chat messages"],
  ["consequences", "What it can mean for people", ""],
  ["measures", "What you are doing about it", ""],
  ["advice", "What people can do to stay safe", ""],
  ["cause", "Cause, and who caused it if known", "Only in the Board's report"],
  ["prevention", "How you'll prevent it happening again", "Only in the Board's report"],
];

function Breaches({ data, send }: { data: Data; send: Send }) {
  const [title, setTitle] = useState("");
  async function add(e: FormEvent) {
    e.preventDefault();
    if (await send("/incidents", { title }, "Opened. The 72-hour clock runs from now; change the time below if you found it earlier.")) setTitle("");
  }
  return (
    <>
      <form className="task-card stack" onSubmit={add}>
        <strong>Something went wrong?</strong>
        <span className="muted">Open an entry as soon as you know personal data was lost, seen or changed by someone who shouldn&apos;t have. The people affected and the Data Protection Board must be told without delay, and the Board needs a full report within 72 hours.</span>
        <input className="field" aria-label="Short title" placeholder="Short title" maxLength={200} value={title} onChange={(e) => setTitle(e.target.value)} />
        <div className="row"><button className="btn" type="submit" disabled={!title.trim()}>Open an entry</button></div>
      </form>
      {data.incidents.map((i) => <BreachCard key={i.id} row={i} mail={data.mail} send={send} />)}
      {data.incidents.length ? null : <p className="muted">The register is empty.</p>}
    </>
  );
}

const local = (s: string) => {
  const d = new Date(s);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
};

function BreachCard({ row, mail, send }: { row: Incident; mail: boolean; send: Send }) {
  const [form, setForm] = useState(row);
  const [emails, setEmails] = useState(row.emails.join("\n"));
  const [open, setOpen] = useState(!row.closed_at);
  const left = Math.round((new Date(row.report_due).getTime() - Date.now()) / 3600000);
  const path = `/incidents/${row.id}`;
  const people = row.affected === 1 ? "the 1 person" : `the ${row.affected} people`;
  // What goes out is what was saved, so the emails wait until nothing is unsaved.
  const dirty = form.everyone !== row.everyone || emails.trim() !== row.emails.join("\n") || PARTS.some(([k]) => form[k].trim() !== row[k]);

  useEffect(() => {
    setForm(row);
    setEmails(row.emails.join("\n"));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only when what is saved changed
  }, [JSON.stringify([PARTS.map(([k]) => row[k]), row.everyone, row.emails, row.found_at])]);

  function save(e: FormEvent) {
    e.preventDefault();
    const who = row.telling_at ? {} : { everyone: form.everyone, emails: emails.split(/[\s,;]+/).filter(Boolean) };
    void send(path, { ...Object.fromEntries(PARTS.map(([k]) => [k, form[k]])), found_at: new Date(form.found_at).toISOString(), ...who }, "Saved.");
  }
  function tell() {
    if (window.confirm(`Email ${people} affected now? They get what happened, the data involved, what it can mean, what you're doing and what they can do. This can't be taken back.`)) void send(`${path}/tell`, {}, "The emails are going out. Reload to see the count.");
  }
  const mark = (step: string, done: string) => send(`${path}/mark`, { step }, done);

  return (
    <div className="task-card stack">
      <div className="row spread">
        <strong className={css.words}>{row.title}</strong>
        <button className="btn secondary small" type="button" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? "Hide" : "Open"}</button>
      </div>
      <span className="faint">
        Found {at(row.found_at)} · {row.board_reported_at ? `full report filed ${at(row.board_reported_at)}` : left < 0 ? <span className="err">the Board&apos;s report was due {at(row.report_due)}</span> : `${left} hours left for the Board's report`}
        {row.closed_at ? ` · closed ${at(row.closed_at)}` : ""}
      </span>
      {open ? (
        <>
          <form className="stack" onSubmit={save}>
            <div className={css.fields}>
              <label><span>When you found out</span><input className="field" type="datetime-local" value={local(form.found_at)} onChange={(e) => e.target.value && setForm({ ...form, found_at: new Date(e.target.value).toISOString() })} /></label>
              {PARTS.map(([key, label, hint]) => (
                <label key={key} className={css.wide}><span>{label}</span><textarea className="field" rows={2} placeholder={hint} value={form[key]} onChange={(e) => setForm({ ...form, [key]: e.target.value })} /></label>
              ))}
            </div>
            <label className={css.check}><input type="checkbox" disabled={!!row.telling_at} checked={form.everyone} onChange={(e) => setForm({ ...form, everyone: e.target.checked })} /> Everyone with an account is affected</label>
            {form.everyone ? null : <label className={css.solo}><span>Emails of the people affected, one per line</span><textarea className="field" rows={3} disabled={!!row.telling_at} value={emails} onChange={(e) => setEmails(e.target.value)} /></label>}
            <div className="row"><button className="btn" type="submit">Save</button></div>
          </form>
          <ol className={css.steps}>
            <li>
              <span>Tell the Data Protection Board what you know{row.board_told_at ? ` · done ${at(row.board_told_at)}` : ""}</span>
              {row.board_told_at ? null : <button className="btn secondary small" type="button" onClick={() => mark("board_told", "Noted.")}>I&apos;ve told them</button>}
            </li>
            <li>
              <span>Tell {people} affected{row.telling_at ? ` · ${row.told} told${row.failed ? `, ${row.failed} emails failed` : ""}` : ""}{mail ? "" : " · this server can't send email yet"}</span>
              {!mail || (row.telling_at && !(row.people_told_at && row.failed)) ? null : <button className="btn secondary small" type="button" disabled={!row.affected || dirty} onClick={tell}>{row.telling_at ? "Try the failed ones again" : dirty ? "Save first" : "Email them"}</button>}
            </li>
            <li>
              <span>File the full report with the Board{row.board_reported_at ? ` · done ${at(row.board_reported_at)}` : ""}</span>
              <span className="row">
                <a className="btn secondary small" href={`/api/admin/privacy${path}/report`}>Download a draft</a>
                {row.board_reported_at ? null : <button className="btn secondary small" type="button" onClick={() => mark("board_reported", "Noted.")}>I&apos;ve filed it</button>}
              </span>
            </li>
            {row.closed_at ? null : <li><span>Close the entry when everything is done</span><button className="btn secondary small" type="button" onClick={() => mark("closed", "Closed.")}>Close</button></li>}
          </ol>
        </>
      ) : null}
    </div>
  );
}

function Services({ data }: { data: Data }) {
  return (
    <div className="task-card stack">
      <strong>Companies that receive personal data from this server</strong>
      <span className="muted">From the services set up here. You need a data processing contract with each one. Apps and model keys that people add themselves aren&apos;t in this list.</span>
      <ul className={css.steps}>
        {data.processors.map((p) => <li key={p.name}><span><b>{p.name}</b><br />{p.does}</span><span className="faint">{p.receives}</span></li>)}
      </ul>
    </div>
  );
}

function Rules({ data, send }: { data: Data; send: Send }) {
  const s = data.settings;
  const [logs, setLogs] = useState(String(s.log_days));
  const [answer, setAnswer] = useState(String(s.answer_days));
  return (
    <>
      <div className="task-card stack">
        <strong>Two-step sign-in for admins {s.admins_need_two_step ? "is on" : "is off"}</strong>
        <span className="muted">When on, an admin without two-step sign-in can&apos;t open the admin console until they set it up.</span>
        <div className="row">
          {!s.admins_need_two_step && !data.my_two_step ? <a className="btn" href="/account">Set it up for yourself first</a> : (
            <button className={`btn${s.admins_need_two_step ? " secondary" : ""}`} type="button" onClick={() => send("/settings", { admins_need_two_step: !s.admins_need_two_step }, "Saved.")}>{s.admins_need_two_step ? "Stop asking for it" : "Ask every admin for it"}</button>
          )}
        </div>
      </div>
      <form className="task-card stack" onSubmit={(e) => { e.preventDefault(); void send("/settings", { log_days: Number(logs), answer_days: Number(answer) }, "Saved."); }}>
        <strong>How long</strong>
        <div className={css.fields}>
          <label><span>Days to keep security logs (at least 365)</span><input className="field" type="number" min={365} max={3650} required value={logs} onChange={(e) => setLogs(e.target.value)} /></label>
          <label><span>Days to answer a privacy request (at most 90)</span><input className="field" type="number" min={1} max={90} required value={answer} onChange={(e) => setAnswer(e.target.value)} /></label>
        </div>
        <div className="row"><button className="btn" type="submit">Save</button></div>
      </form>
    </>
  );
}
