"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { AppShell } from "../components/AppShell";
import { apiError, getMe, type Me } from "../lib";
import { PageHead, Tabs } from "../components/PageHead";
import { SelectBox } from "../components/SelectBox";

// What I know: the user's own memory (apps/api/app/memory_engine/routes.py, docs/MEMORY.md): what all their agents share
// (about them, how they like answers, people, meetings), what only one agent uses, and what changed this week. The user
// can add, correct, move or remove anything, undo changes, download it all and reset it. Never shared with other users.

type Person = {
  id: number;
  name: string;
  org: string;
  emails: string[];
  card: string;
  mail_in: number;
  mail_out: number;
  meetings: number;
  last_contact: string;
  facts: number;
  is_me: boolean;
};
type Fact = {
  id: number;
  text: string;
  status: string;
  source: string;
  unsure: boolean;
  valid_from: string;
  valid_to: string;
  about?: string;
  agent?: { id: string; name: string } | null;
  chat?: { agent_id?: string; group_id?: string; name: string } | null;
};
type Agent = { id: string; name: string };
type FactPage = { facts: Fact[]; total: number; agents: Agent[] };
type StyleNote = { label: string; title: string; hint: string; text: string };
type Sync = { on: boolean; saved: number; conversation_turns: number; waiting: number; problems: { why: string; count: number }[] };
type PersonDetail = Person & { current: Fact[]; history: Fact[]; meets_with: { name: string; count: number }[] };
type Change = {
  id: number;
  op: string;
  label: string;
  before: string;
  after: string;
  reason: string;
  at: string;
  undone: boolean;
  can_undo: boolean;
  undo_label: string;
};
type Reconnect = { id: number; name: string; days_quiet: number; mail_out: number; meetings: number };
type Doc = { id: number; title: string; start: string; at: string };
type Drawn = { on: boolean; memories: { id: string; kb_id: string; content: string; created_at: string }[]; errors: string[] };
type Tab = "about" | "style" | "people" | "meetings" | "agent" | "files" | "drawn" | "week";
type Section = "about" | "meetings" | "agent";
const SECTIONS: Section[] = ["about", "meetings", "agent"];
const NO_FACTS: FactPage = { facts: [], total: 0, agents: [] };

function day(iso: string) {
  return iso ? new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : "";
}

function ago(iso: string) {
  if (!iso) return "no contact yet";
  const days = Math.floor((Date.now() - new Date(iso).getTime()) / 86400000);
  return days <= 0 ? "today" : days === 1 ? "yesterday" : `${days} days ago`;
}

function plural(n: number, word: string) {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

function firstName(name: string) {
  return name.split(/\s+/)[0] || name;
}

function contactLine(p: Person) {
  const bits = [];
  if (p.mail_out) bits.push(`you emailed ${p.mail_out}×`);
  if (p.mail_in) bits.push(`emailed you ${p.mail_in}×`);
  if (p.meetings) bits.push(plural(p.meetings, "meeting"));
  bits.push(p.last_contact ? `last contact ${ago(p.last_contact)}` : "no contact yet");
  return bits.join(" · ");
}

async function call(path: string, init?: RequestInit) {
  const res = await fetch(path, { credentials: "include", headers: { "Content-Type": "application/json" }, ...init });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "Something went wrong."));
  return data;
}

function SyncPanel({ sync, busy, onRefresh }: { sync: Sync; busy: boolean; onRefresh: () => void }) {
  const there = sync.saved + sync.conversation_turns;
  const [dot, state] = sync.problems.length
    ? ["paused", "Needs attention"]
    : sync.waiting
      ? ["active", "Copying"]
      : sync.on
        ? ["ok", "Up to date"]
        : ["", there ? "Off: nothing new is sent" : "Off"];
  return (
    <section className="wf-section stack memory-sync" aria-label="Long-term copy in Memoryx">
      <div className="row memory-sync-head">
        <strong>Long-term copy in Memoryx</strong>
        <span className={`status-dot ${dot}`} role="status">
          {state}
        </span>
      </div>
      {sync.on || there || sync.waiting ? (
        <dl>
          <div>
            <dt>Memories saved</dt>
            <dd>{sync.saved}</dd>
          </div>
          <div>
            <dt>Chat replies saved</dt>
            <dd>{sync.conversation_turns}</dd>
          </div>
          <div>
            <dt>Waiting to be sent or removed</dt>
            <dd>{sync.waiting}</dd>
          </div>
        </dl>
      ) : (
        <p className="muted">
          None of your agents keeps a copy in Memoryx. <a href="/knowledge">Connect it with your own service key</a> to add long-term memory.
        </p>
      )}
      {sync.problems.map((p) => (
        <p key={p.why} className="err">
          {p.count} waiting: {p.why}
        </p>
      ))}
      <div className="row">
        <button className="btn secondary" type="button" disabled={busy} onClick={onRefresh}>
          {busy ? "Checking…" : "Refresh"}
        </button>
        <a className="btn secondary" href="/knowledge">
          Memory settings
        </a>
      </div>
    </section>
  );
}

export default function MemoryPage() {
  const [me, setMe] = useState<Me | null>(null);
  const [tab, setTab] = useState<Tab>("about");
  const [people, setPeople] = useState<Person[]>([]);
  const [mine, setMine] = useState<Person[]>([]);
  const [facts, setFacts] = useState<Record<Section, FactPage>>({ about: NO_FACTS, meetings: NO_FACTS, agent: NO_FACTS });
  const [notes, setNotes] = useState<StyleNote[]>([]);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [sync, setSync] = useState<Sync | null>(null);
  const [docs, setDocs] = useState<{ documents: Doc[]; total: number }>({ documents: [], total: 0 });
  const [drawn, setDrawn] = useState<Drawn | null>(null); // asked for when its tab is opened: Memoryx can be slow
  const [resetting, setResetting] = useState(false);
  const [resetWord, setResetWord] = useState("");
  const [changes, setChanges] = useState<Change[]>([]);
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [quiet, setQuiet] = useState<Reconnect[]>([]);
  const [open, setOpen] = useState<PersonDetail | null>(null);
  const [editing, setEditing] = useState<{ id: number; text: string } | null>(null);
  const [note, setNote] = useState("");
  const [newFact, setNewFact] = useState("");
  const [query, setQuery] = useState("");
  const [asked, setAsked] = useState(""); // the search the lists were loaded with
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [undoId, setUndoId] = useState<number | null>(null);
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    getMe().then((u) => {
      if (!u) {
        window.location.replace("/login");
        return;
      }
      setMe(u);
    });
  }, []);

  useEffect(() => {
    const later = setTimeout(() => setAsked(query.trim()), 300);
    return () => clearTimeout(later);
  }, [query]);

  const load = useCallback(async () => {
    try {
      const [p, c, s, n, y, d, ...f] = await Promise.all([
        call("/api/memory/people"),
        call("/api/memory/changes?days=7"),
        call("/api/memory/suggestions").catch(() => ({ reconnect: [] })),
        call("/api/memory/style"),
        call("/api/memory/sync").catch(() => null),
        call(`/api/memory/documents?q=${encodeURIComponent(asked)}`),
        ...SECTIONS.map((id) => call(`/api/memory/facts?section=${id}&q=${encodeURIComponent(asked)}`)),
      ]);
      setPeople(p.people);
      setMine(p.me);
      setFacts({ about: f[0], meetings: f[1], agent: f[2] });
      setNotes(n.notes);
      setSync(y);
      setDocs(d);
      setChanges(c.changes);
      setCounts(c.counts);
      setQuiet(s.reconnect || []);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoaded(true);
    }
  }, [asked]);

  useEffect(() => {
    if (me) load();
  }, [me, load]);

  const loadDrawn = useCallback(async () => {
    try {
      setDrawn(await call("/api/memory/drawn"));
    } catch (e) {
      setDrawn({ on: true, memories: [], errors: [(e as Error).message] });
    }
  }, []);

  useEffect(() => {
    if (me && tab === "drawn") loadDrawn();
  }, [me, tab, loadDrawn]);

  async function act(key: string, fn: () => Promise<unknown>, done = "") {
    setBusy(key);
    setNotice("");
    setUndoId(null);
    try {
      await fn();
      await load();
      if (open) setOpen(await call(`/api/memory/people/${open.id}`).catch(() => null));
      if (done) setNotice(done);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  }

  async function openPerson(p: Person) {
    if (open?.id === p.id) {
      setOpen(null);
      return;
    }
    setNote("");
    setEditing(null);
    try {
      setOpen(await call(`/api/memory/people/${p.id}`));
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const q = query.trim().toLowerCase();
  const shownPeople = useMemo(
    () => people.filter((p) => !q || p.name.toLowerCase().includes(q) || p.org.toLowerCase().includes(q) || p.emails.some((e) => e.includes(q))),
    [people, q],
  );
  const shownDrawn = (drawn?.memories || []).filter((m) => !q || m.content.toLowerCase().includes(q));
  const learned = counts.add || 0;
  const tidied = (counts.supersede || 0) + (counts.fade || 0) + (counts.merge || 0);

  function factRow(f: Fact, withAbout = true, level = false) {
    const isEditing = editing?.id === f.id;
    return (
      <div key={f.id} className="task-card">
        <div className="task-main">
          {isEditing ? (
            <textarea className="field" rows={2} value={editing.text} onChange={(e) => setEditing({ id: f.id, text: e.target.value })} />
          ) : (
            <strong>{f.text}</strong>
          )}
          <div className="task-meta">
            {withAbout && f.about ? <span className="app-pill">{f.about}</span> : null}
            <span className="muted">{f.source}</span>
            {f.chat ? (
              <a className="muted" href={f.chat.group_id ? `/chat?group=${f.chat.group_id}` : `/chat?agent=${f.chat.agent_id}`}>
                From {f.chat.agent_id ? `your chat with ${f.chat.name}` : f.chat.name}
              </a>
            ) : null}
            {f.unsure ? <span className="status-dot paused">Not sure</span> : null}
            {f.status === "active" ? <span className="faint">since {day(f.valid_from)}</span> : <span className="faint">until {day(f.valid_to)}</span>}
          </div>
          {level && f.status === "active" && !isEditing ? (
            <label className="row faint memory-level">
              Used by
              <SelectBox aria-label="Used by"
                value={f.agent?.id || ""}
                disabled={!!busy}
                onChange={(e) => {
                  const to = e.target.value;
                  const name = facts.about.agents.find((a) => a.id === to)?.name;
                  act(
                    `move${f.id}`,
                    () => call(`/api/memory/facts/${f.id}/level`, { method: "POST", body: JSON.stringify({ agent_id: to || null }) }),
                    name
                      ? `Only ${name} uses it now. You'll find it under "Only for one agent". Chats where you mentioned it stay as they are.`
                      : 'All your agents use it now. You\'ll find it under "About you".',
                  );
                }}
              >
                <option value="">All my agents</option>
                {facts.about.agents.map((a) => (
                  <option key={a.id} value={a.id}>
                    Only {a.name}
                  </option>
                ))}
              </SelectBox>
            </label>
          ) : null}
        </div>
        {f.status === "active" ? (
          <div className="task-actions">
            {isEditing ? (
              <>
                <button
                  className="btn"
                  disabled={!!busy || !editing.text.trim()}
                  onClick={() =>
                    act(`edit${f.id}`, async () => {
                      await call(`/api/memory/facts/${f.id}`, { method: "PATCH", body: JSON.stringify({ text: editing.text }) });
                      setEditing(null);
                    }, "Saved.")
                  }
                >
                  Save
                </button>
                <button className="btn secondary" onClick={() => setEditing(null)}>
                  Cancel
                </button>
              </>
            ) : (
              <>
                <button className="btn secondary" disabled={!!busy} onClick={() => setEditing({ id: f.id, text: f.text })}>
                  Correct
                </button>
                <button className="btn secondary" disabled={!!busy} onClick={() => act(`del${f.id}`, () => call(`/api/memory/facts/${f.id}`, { method: "DELETE" }), "Removed.")}>
                  Remove
                </button>
              </>
            )}
          </div>
        ) : null}
      </div>
    );
  }

  function factList(section: Section, empty: string, level = false) {
    const { facts: rows, total } = facts[section];
    return (
      <>
        {loaded && rows.length === 0 ? (
          <div className="task-empty">
            <p className="muted">{asked ? "Nothing matches your search." : empty}</p>
          </div>
        ) : null}
        {rows.map((f) => factRow(f, true, level))}
        {!asked && total > rows.length ? <p className="muted">Showing the newest {rows.length} of {total}. Search to find the rest, or download everything.</p> : null}
      </>
    );
  }

  const TABS: { id: Tab; label: string; count?: number }[] = [
    { id: "about", label: "About you", count: facts.about.total },
    { id: "style", label: "How I like answers" },
    { id: "people", label: "People", count: people.length },
    { id: "meetings", label: "Meetings", count: facts.meetings.total },
    { id: "agent", label: "Only for one agent", count: facts.agent.total },
    { id: "files", label: "Files", count: docs.total },
    ...(sync?.on || tab === "drawn" ? [{ id: "drawn" as const, label: "Found by Memoryx" }] : []),
    { id: "week", label: "This week" },
  ];

  return (
    <AppShell me={me} current="memory">
      <div className="page">
        <div className="tasks-page">
          <PageHead
            page="memory"
            lead={<>What your assistant uses when it drafts replies, summarises mail and prepares you for meetings. Add what it should know, correct what's wrong, or remove anything. Only you can see this page.</>}
          >
            <a className="btn secondary" href="/api/memory/download" download>
                Download
              </a>
              <button
                className="btn secondary"
                type="button"
                aria-expanded={resetting}
                onClick={() => {
                  setResetWord("");
                  setResetting((on) => !on);
                }}
              >
                Reset
              </button>
          </PageHead>

          {resetting ? (
            <section className="wf-section stack memory-reset" aria-label="Reset memory">
              <strong>Delete everything your assistant remembers?</strong>
              <p className="muted">
                This removes facts, people, how you like answers, meeting notes in memory, each agent's own notes, the text of files and summaries of past work, here and
                in Memoryx. Your chats, meetings, goals, tasks and skills stay. Mail it has already read isn't read again, so people come back as new
                mail and meetings arrive. It can't be undone: download a copy first if you may want it.
              </p>
              <label className="field-group">
                <span>Type RESET to confirm</span>
                <input className="field" value={resetWord} autoComplete="off" onChange={(e) => setResetWord(e.target.value)} />
              </label>
              <div className="row">
                <button
                  className="btn danger"
                  disabled={!!busy || resetWord.trim() !== "RESET"}
                  onClick={() =>
                    act("reset", async () => {
                      await call("/api/memory/reset", { method: "POST", body: JSON.stringify({ confirm: "RESET" }) });
                      setResetting(false);
                      setOpen(null);
                      setDrafts({});
                      setDrawn(null);
                    }, "Your memory is empty. Any copies in Memoryx are being removed.")
                  }
                >
                  {busy === "reset" ? "Deleting…" : "Delete my memory"}
                </button>
                <button className="btn secondary" type="button" onClick={() => setResetting(false)}>
                  Cancel
                </button>
              </div>
            </section>
          ) : null}

          {sync ? (
            <SyncPanel sync={sync} busy={busy === "sync"} onRefresh={() => act("sync", async () => setSync(await call("/api/memory/sync")))} />
          ) : null}

          <div className="tasks-toolbar">
            <Tabs label="Memory" value={tab} onChange={setTab} options={TABS} />
            <div className="tasks-filters">
              <input className="tasks-search" type="search" placeholder="Search" aria-label="Search your memory" value={query} onChange={(e) => setQuery(e.target.value)} />
            </div>
          </div>

          {error ? <p className="err">{error}</p> : null}
          {notice ? (
            <div className="att-summary row">
              <span>{notice}</span>
              {undoId ? (
                <button
                  className="btn secondary"
                  disabled={!!busy}
                  onClick={() => act("undo-notice", () => call(`/api/memory/changes/${undoId}/undo`, { method: "POST" }), "Undone: it's back in your contacts.")}
                >
                  Undo
                </button>
              ) : null}
            </div>
          ) : null}

          {tab === "people" ? (
            <div className="task-list">
              {mine.length ? (
                <details>
                  <summary className="muted">Your own addresses ({mine.length}): not counted as contacts. Marked one by mistake? Open this and choose Not mine.</summary>
                  {mine.map((p) => (
                    <div key={p.id} className="task-card">
                      <div className="task-main">
                        <strong>{p.emails.join(", ") || p.name}</strong>
                      </div>
                      <div className="task-actions">
                        <button
                          className="btn secondary"
                          disabled={!!busy}
                          onClick={() => act(`notme${p.id}`, () => call(`/api/memory/people/${p.id}/me`, { method: "POST", body: JSON.stringify({ is_me: false }) }), "Moved back to your contacts.")}
                        >
                          Not mine
                        </button>
                      </div>
                    </div>
                  ))}
                </details>
              ) : null}
              {loaded && shownPeople.length === 0 ? (
                <div className="task-empty">
                  <p className="muted">No people yet. They appear as your assistant reads your mail and calendar, or as you mention them in chat.</p>
                </div>
              ) : null}
              {shownPeople.map((p) => (
                <div key={p.id} className="task-card">
                  <button className="task-main ghost" onClick={() => openPerson(p)}>
                    <strong>{p.name}</strong>
                    <span className="muted">{p.card || "Nothing noted yet."}</span>
                    <div className="task-meta">
                      {p.org ? <span className="app-pill">{p.org}</span> : null}
                      <span className="faint">{contactLine(p)}</span>
                    </div>
                  </button>
                  {open?.id === p.id ? (
                    <div className="task-detail stack">
                      {open.emails.length ? <p className="faint">{open.emails.join(", ")}</p> : null}

                      <div className="stack">
                        <strong>Add a note about {firstName(p.name)}</strong>
                        <textarea
                          className="field"
                          rows={2}
                          placeholder={`For example: Head of Operations; prefers a call over email; we're working on the Q1 rollout`}
                          value={note}
                          onChange={(e) => setNote(e.target.value)}
                        />
                        <div className="row">
                          <button
                            className="btn"
                            disabled={!!busy || note.trim().length < 2}
                            onClick={() =>
                              act(`note${p.id}`, async () => {
                                await call(`/api/memory/people/${p.id}/notes`, { method: "POST", body: JSON.stringify({ text: note }) });
                                setNote("");
                              }, `Saved. Your assistant will use this whenever ${firstName(p.name)} comes up.`)
                            }
                          >
                            {busy === `note${p.id}` ? "Saving…" : "Save note"}
                          </button>
                          <span className="faint">The summary above is rewritten from your notes and what it has learned.</span>
                        </div>
                      </div>

                      <strong>What it knows ({open.current.length})</strong>
                      {open.current.length ? open.current.map((f) => factRow(f, false)) : <p className="muted">Nothing yet. Add a note above.</p>}
                      {open.history.length ? (
                        <details>
                          <summary className="muted">Earlier, no longer true ({open.history.length})</summary>
                          {open.history.map((f) => factRow(f, false))}
                        </details>
                      ) : null}
                      {open.meets_with.length ? <p className="muted">Often in meetings with {open.meets_with.slice(0, 5).map((m) => m.name).join(", ")}.</p> : null}

                      <details>
                        <summary className="muted">Something wrong with this entry?</summary>
                        <div className="row">
                          <button
                            className="btn secondary"
                            disabled={!!busy}
                            title="Use this if the address is yours (for example your personal email). It stops being counted as a contact."
                            onClick={async () => {
                              let change: number | null = null;
                              await act(`me${p.id}`, async () => {
                                const r = await call(`/api/memory/people/${p.id}/me`, { method: "POST", body: JSON.stringify({ is_me: true }) });
                                change = r.change_id || null;
                                setOpen(null);
                              }, `Got it: ${p.emails[0] || p.name} is now one of your own addresses and not counted as a contact. You'll find it under "Your own addresses" at the top.`);
                              setUndoId(change);
                            }}
                          >
                            This is one of my own addresses
                          </button>
                          <button
                            className="btn secondary"
                            disabled={!!busy}
                            onClick={() => {
                              if (window.confirm(`Remove ${p.name} from memory? Everything your assistant knows about them is deleted.`)) {
                                act(`forget${p.id}`, async () => {
                                  await call(`/api/memory/people/${p.id}`, { method: "DELETE" });
                                  setOpen(null);
                                }, `${p.name} was removed from memory.`);
                              }
                            }}
                          >
                            Remove {firstName(p.name)} from memory
                          </button>
                        </div>
                      </details>
                    </div>
                  ) : null}
                </div>
              ))}
            </div>
          ) : null}

          {tab === "about" ? (
            <div className="task-list">
              <div className="task-card">
                <div className="task-main">
                  <strong>Tell your assistant something to remember</strong>
                  <textarea
                    className="field"
                    rows={2}
                    placeholder="For example: I'm based in Bangalore; I prefer short bullet-point answers; my manager is Priya Nair"
                    value={newFact}
                    onChange={(e) => setNewFact(e.target.value)}
                  />
                </div>
                <div className="task-actions">
                  <button
                    className="btn"
                    disabled={!!busy || newFact.trim().length < 2}
                    onClick={() =>
                      act("newfact", async () => {
                        await call("/api/memory/facts", { method: "POST", body: JSON.stringify({ text: newFact }) });
                        setNewFact("");
                      }, "Saved. All your agents will use it.")
                    }
                  >
                    Save
                  </button>
                </div>
              </div>
              {factList("about", "Nothing yet. Tell your assistant something above, or say “remember that…” in any chat.", true)}
            </div>
          ) : null}

          {tab === "style" ? (
            <div className="task-list">
              {notes.map((n) => {
                const text = drafts[n.label] ?? n.text;
                return (
                  <div key={n.label} className="task-card">
                    <label className="task-main">
                      <strong>{n.title}</strong>
                      <span className="muted">{n.hint}</span>
                      <textarea
                        className="field"
                        rows={4}
                        maxLength={1500}
                        placeholder={n.label === "prefs" ? "For example: short bullet points; lead with the answer; amounts in lakhs" : "Nothing yet."}
                        value={text}
                        onChange={(e) => setDrafts({ ...drafts, [n.label]: e.target.value })}
                      />
                    </label>
                    <div className="task-actions">
                      <button
                        className="btn"
                        disabled={!!busy || text === n.text}
                        onClick={() =>
                          act(`style-${n.label}`, async () => {
                            await call(`/api/memory/style/${n.label}`, { method: "PUT", body: JSON.stringify({ text }) });
                            const { [n.label]: _saved, ...rest } = drafts;
                            setDrafts(rest);
                          }, text.trim() ? "Saved. All your agents will follow it." : "Cleared.")
                        }
                      >
                        Save
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          ) : null}

          {tab === "meetings" ? (
            <div className="task-list">
              {factList("meetings", "No meeting notes yet. They appear after your assistant takes notes in a meeting.")}
            </div>
          ) : null}

          {tab === "agent" ? (
            <div className="task-list">
              <p className="muted">Notes only one of your agents uses. To add one, tell that agent “remember this, just for you”.</p>
              {factList("agent", "No agent has notes of its own.", true)}
            </div>
          ) : null}

          {tab === "files" ? (
            <div className="task-list">
              <p className="muted">Files you attached in a chat. Your agents can find what they say in any later chat. Removing one here leaves it in its chat.</p>
              {loaded && docs.documents.length === 0 ? (
                <div className="task-empty">
                  <p className="muted">{asked ? "Nothing matches your search." : "No files yet. Attach a document in any chat and it appears here."}</p>
                </div>
              ) : null}
              {docs.documents.map((d) => (
                <div key={d.id} className="task-card">
                  <div className="task-main">
                    <strong>{d.title || "Untitled"}</strong>
                    <span className="muted">{d.start}</span>
                    <div className="task-meta">
                      <span className="faint">since {day(d.at)}</span>
                    </div>
                  </div>
                  <div className="task-actions">
                    <button className="btn secondary" disabled={!!busy} onClick={() => act(`doc${d.id}`, () => call(`/api/memory/documents/${d.id}`, { method: "DELETE" }), "Removed. The file is still in its chat.")}>
                      Remove
                    </button>
                  </div>
                </div>
              ))}
              {!asked && docs.total > docs.documents.length ? <p className="muted">Showing the newest {docs.documents.length} of {docs.total}. Search to find the rest.</p> : null}
            </div>
          ) : null}

          {tab === "drawn" ? (
            <div className="task-list">
              <p className="muted">What Memoryx worked out from your chats by itself. Your agents may use it next to everything else on this page.</p>
              {!drawn ? <p className="muted">Loading…</p> : null}
              {drawn?.errors.map((e) => (
                <p key={e} className="err">
                  {e}
                </p>
              ))}
              {drawn && !drawn.errors.length && !shownDrawn.length ? (
                <div className="task-empty">
                  <p className="muted">{q ? "Nothing matches your search." : drawn.on ? "Nothing yet." : "None of your agents keeps a copy in Memoryx."}</p>
                </div>
              ) : null}
              {shownDrawn.slice(0, 200).map((m) => (
                <div key={`${m.kb_id}-${m.id}`} className="task-card">
                  <div className="task-main">
                    <strong>{m.content}</strong>
                    <div className="task-meta">
                      <span className="faint">since {day(m.created_at)}</span>
                    </div>
                  </div>
                  <div className="task-actions">
                    <button
                      className="btn secondary"
                      disabled={!!busy}
                      onClick={() =>
                        act(`drawn${m.id}`, async () => {
                          await call(`/api/knowledge-bases/${m.kb_id}/memories/${m.id}`, { method: "DELETE" });
                          await loadDrawn();
                        }, "Removed from Memoryx.")
                      }
                    >
                      Remove
                    </button>
                  </div>
                </div>
              ))}
              {shownDrawn.length > 200 ? <p className="muted">Showing the newest 200 of {shownDrawn.length}. Search to find the rest.</p> : null}
            </div>
          ) : null}

          {tab === "week" ? (
            <div className="task-list">
              <p className="muted">
                {loaded ? `In the last 7 days your assistant learned ${plural(learned, "thing")} and tidied up ${tidied} (replaced, faded or merged).` : "Loading…"}
              </p>
              {quiet.length ? (
                <div className="task-card">
                  <div className="task-main">
                    <strong>Worth a quick note</strong>
                    <span className="muted">People you work with a lot who have gone quiet.</span>
                    {quiet.map((r) => (
                      <span key={r.id} className="muted">
                        {r.name}: no contact for {r.days_quiet} days
                      </span>
                    ))}
                  </div>
                </div>
              ) : null}
              {loaded && changes.length === 0 ? (
                <div className="task-empty">
                  <p className="muted">Nothing changed this week.</p>
                </div>
              ) : null}
              {changes
                .filter((c) => !q || `${c.before} ${c.after} ${c.reason}`.toLowerCase().includes(q))
                .map((c) => (
                  <div key={c.id} className="task-card">
                    <div className="task-main">
                      <strong>
                        {c.label}
                        {c.undone ? " (undone)" : ""}
                      </strong>
                      {c.op === "supersede" ? (
                        <span className="muted">
                          “{c.after}” replaced “{c.before}”
                        </span>
                      ) : (
                        <span className="muted">{c.after || c.before}</span>
                      )}
                      <div className="task-meta">
                        <span className="faint">{c.reason}</span>
                        <span className="faint">{day(c.at)}</span>
                      </div>
                    </div>
                    {c.can_undo ? (
                      <div className="task-actions">
                        <button className="btn secondary" disabled={!!busy} onClick={() => act(`undo${c.id}`, () => call(`/api/memory/changes/${c.id}/undo`, { method: "POST" }), "Done.")}>
                          {c.undo_label}
                        </button>
                      </div>
                    ) : null}
                  </div>
                ))}
            </div>
          ) : null}
        </div>
      </div>
    </AppShell>
  );
}
