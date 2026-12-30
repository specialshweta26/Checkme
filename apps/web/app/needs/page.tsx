"use client";

import { Fragment, useEffect, useRef, useState } from "react";
import { AppShell } from "../components/AppShell";
import { EmailThreadButton } from "../components/EmailThread";
import { batchable, decideMany, Facts, later, needActions, needHref, needWhen, useNeeds, type NeedAction } from "../components/Needs";
import { PageHead, Tabs } from "../components/PageHead";
import { NEED_TOPIC, Topic, Waiting, type TopicName } from "../components/Topic";
import { getMe, mailAct, uploadFiles, type Me, type NeedGroup, type NeedItem, type UploadedFile } from "../lib";

// Needs you (docs/NEEDS_YOU.md): approvals, replies, bills and check-ins in one list, the most urgent first. The list is
// on the left and the chosen item on the right; on a phone the item takes the whole page.

type Show = "all" | NeedGroup;
const FILTERS: [Show, string][] = [["all", "All"], ["approvals", "Approvals"], ["replies", "Replies"], ["bills", "Bills"], ["goals", "Goals"]];
const GROUP_TOPIC: Record<NeedGroup, TopicName> = { approvals: "approval", replies: "mail", bills: "bill", goals: "goal" };

export default function NeedsPage() {
  const [me, setMe] = useState<Me | null>(null);
  const { items, ready, error, notice, busy, act, reload, setError, setNotice } = useNeeds();
  const [show, setShow] = useState<Show>("all");
  const [chosen, setChosen] = useState("");
  const [job, setJob] = useState(""); // a notification about background work names the job, not the item
  const [open, setOpen] = useState(false); // phones: the item is on screen, not the list
  const [several, setSeveral] = useState(false);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [deciding, setDeciding] = useState(false);

  useEffect(() => {
    getMe().then((u) => (u ? setMe(u) : window.location.replace("/login")));
    const q = new URLSearchParams(window.location.search);
    const wanted = q.get("show") as Show;
    if (FILTERS.some(([id]) => id === wanted)) setShow(wanted);
    if (q.get("item")) {
      setChosen(q.get("item") || "");
      setOpen(true);
    }
    if (q.get("job")) {
      setJob(q.get("job") || "");
      setOpen(true);
    }
    const back = () => setOpen(false);
    window.addEventListener("popstate", back);
    return () => window.removeEventListener("popstate", back);
  }, []);

  const answered = ready && Boolean(job) && !items.some((i) => i.job_id === job);
  useEffect(() => {
    if (!answered) return; // the notification's item was already dealt with: show the list, not another item
    setJob("");
    setOpen(false);
    if (!chosen) setNotice("That one has already been dealt with.");
  }, [answered, chosen, setNotice]);

  const shown = items.filter((i) => show === "all" || i.group === show);
  const index = Math.max(0, shown.findIndex((i) => (chosen ? i.id === chosen : Boolean(job) && i.job_id === job)));
  const current = shown[index] as NeedItem | undefined;
  const pickable = shown.filter(batchable);
  const ticked = pickable.filter((i) => picked.has(i.id));

  function choose(item: NeedItem) {
    setChosen(item.id);
    setNotice("");
    setError("");
    if (!open) window.history.pushState(null, "", needHref(item)); // the phone's Back button returns to the list
    else window.history.replaceState(null, "", needHref(item));
    setOpen(true);
  }

  function list() {
    setOpen(false);
    window.history.replaceState(null, "", "/needs");
  }

  async function run(item: NeedItem, action: NeedAction) {
    const next = shown[index + 1] || shown[index - 1];
    if (!(await act(item, action))) return;
    if (next) {
      setChosen(next.id);
      window.history.replaceState(null, "", needHref(next));
    } else list();
  }

  async function decide(approve: boolean) {
    setDeciding(true);
    setError("");
    try {
      setNotice(await decideMany(ticked, approve));
      setPicked(new Set());
      setSeveral(false);
      await reload();
    } catch (e: any) {
      setError(e.message);
    } finally {
      setDeciding(false);
    }
  }

  return (
    <AppShell me={me} current="needs">
      <div className="page">
        <div className={`needs-page${open && current ? " one" : ""}`}>
          <PageHead page="needs" lead="Approvals, replies, bills and check-ins, most urgent first.">
            <a className="btn secondary" href="/inbox">Open inbox</a>
          </PageHead>
          <div className="needs-bar">
            <Tabs filter label="Show" value={show} onChange={(id) => { setShow(id); setSeveral(false); }} options={FILTERS.map(([id, label]) => ({ id, label, icon: id === "all" ? null : <Topic name={GROUP_TOPIC[id]} size="xs" />, count: items.filter((i) => !i.expired && (id === "all" || i.group === id)).length }))} />
            {pickable.length > 1 ? (
              <button type="button" className="btn secondary small" aria-pressed={several} onClick={() => { setSeveral((v) => !v); setPicked(new Set()); }}>
                {several ? "Cancel" : "Decide several"}
              </button>
            ) : null}
          </div>
          {several ? (
            <div className="needs-batch">
              <button type="button" className="btn secondary small" onClick={() => setPicked(ticked.length === pickable.length ? new Set() : new Set(pickable.map((i) => i.id)))}>
                {ticked.length === pickable.length ? "Clear" : `Select all ${pickable.length}`}
              </button>
              <button type="button" className="btn small" disabled={!ticked.length || deciding} onClick={() => void decide(true)}>Approve {ticked.length || ""}</button>
              <button type="button" className="btn secondary small" disabled={!ticked.length || deciding} onClick={() => void decide(false)}>Decline {ticked.length || ""}</button>
            </div>
          ) : null}
          {error ? <p className="err" role="alert">{error}</p> : null}
          {notice ? <p className="notice" role="status">{notice}</p> : null}
          {!ready ? <Waiting rows={4} /> : null}
          {ready && !shown.length && !error ? (
            <div className="all-clear">
              <img src="/agents/04-cheer.png" alt="" width={120} height={120} />
              <div>
                <h2>{items.length ? "Nothing here" : "All clear"}</h2>
                <p>{items.length ? "The other filters still have things for you." : "Nothing needs you right now. New approvals, emails to answer and bills show up here."}</p>
              </div>
            </div>
          ) : null}
          {current ? (
            <div className="needs-split">
              <ul className="needs-list">
                {shown.map((i, n) => (
                  <Fragment key={i.id}>
                  {i.expired && !shown[n - 1]?.expired ? <li className="needs-sub">Ran out</li> : null}
                  <li>
                    {several ? (
                      <input type="checkbox" aria-label={`Select ${i.title}`} disabled={!batchable(i)} checked={picked.has(i.id)}
                        onChange={() => setPicked((p) => { const n = new Set(p); if (!n.delete(i.id)) n.add(i.id); return n; })} />
                    ) : null}
                    <button type="button" className={`need-row${i === current ? " on" : ""}${i.expired ? " past" : ""}`} aria-current={i === current ? "true" : undefined} onClick={() => choose(i)}>
                      <Topic name={NEED_TOPIC[i.kind][0]} />
                      <span className="need-row-copy"><strong>{i.title}</strong><small>{[NEED_TOPIC[i.kind][1], i.who].filter((x, k, all) => x && all.indexOf(x) === k).join(" · ")}</small></span>
                      <em className={/late|left|out/.test(needWhen(i)) ? "soon" : ""}>{needWhen(i)}</em>
                    </button>
                  </li>
                  </Fragment>
                ))}
              </ul>
              <div className="need-side">
                <div className="need-back">
                  <button type="button" onClick={list} aria-label="Back to the list">
                    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="M15 5l-7 7 7 7" /></svg>
                  </button>
                  <strong>{index + 1} of {shown.length}</strong>
                </div>
                <Detail key={current.id} item={current} busy={busy === current.id} run={(a) => void run(current, a)} onError={setError} />
              </div>
            </div>
          ) : null}
        </div>
      </div>
    </AppShell>
  );
}

function Detail({ item, busy, run, onError }: { item: NeedItem; busy: boolean; run: (a: NeedAction) => void; onError: (text: string) => void }) {
  const mail = item.kind === "mail";
  const writes = mail || item.kind === "checkin" || item.kind === "question";
  const [typed, setTyped] = useState(item.draft || "");
  const [more, setMore] = useState(false);
  const [asking, setAsking] = useState(false);
  const [change, setChange] = useState("");
  const [writing, setWriting] = useState("");
  const [copy, setCopy] = useState({ cc: "", bcc: "", all: false });
  const [files, setFiles] = useState<UploadedFile[]>([]);
  const [sure, setSure] = useState(false);
  const pick = useRef<HTMLInputElement>(null);
  const { main, second } = needActions(item, typed);

  async function rewrite(label: string, tone: string, instruction: string) {
    setWriting(label);
    onError("");
    try {
      const out = await mailAct<{ draft?: string; item?: { draft?: string } }>(item.mail_id as string, "rephrase", { tone, instruction, draft: typed });
      setTyped(out.draft || out.item?.draft || typed);
      setAsking(false);
      setChange("");
    } catch (e: any) {
      onError(e.message);
    } finally {
      setWriting("");
    }
  }

  async function attach(list: File[]) {
    if (!list.length) return;
    setWriting("attach");
    try {
      const up = await uploadFiles(list);
      setFiles((cur) => [...cur, ...up]);
    } catch (e: any) {
      onError(e.message);
    } finally {
      setWriting("");
    }
  }

  const send: NeedAction = mail
    ? { label: "Send reply", run: async () => { await mailAct(item.mail_id as string, "send", { draft: typed, cc: copy.cc, bcc: copy.bcc, reply_all: copy.all, attachment_keys: files.map((f) => f.key) }); return `Sent to ${item.who}.`; } }
    : main;
  const waits = busy || Boolean(writing) || (writes && Boolean(send.run) && !typed.trim());

  return (
    <article className="need-detail">
      <header>
        <Topic name={NEED_TOPIC[item.kind][0]} size="lg" />
        <div>
          <p className="need-kind">{NEED_TOPIC[item.kind][1]}{needWhen(item) ? <span>{needWhen(item)}</span> : null}</p>
          <h2>{item.title}</h2>
          <p>{item.why}</p>
        </div>
      </header>
      <Facts lines={item.lines} steps={item.kind === "plan"} />
      {item.quote ? (
        <div className="need-quote">
          <strong>{[item.quote.from, item.quote.at].filter(Boolean).join(", ")}</strong>
          <p>{item.quote.text}</p>
        </div>
      ) : null}
      {item.text ? <div className="need-quote need-text"><p>{item.text}</p></div> : null}
      {mail ? <EmailThreadButton refs={[{ item_id: item.mail_id, subject: item.title, from: item.quote?.from, date: item.quote?.at, has_attachments: false }]} /> : null}
      {item.kind === "question" && item.options?.length ? (
        <div className="need-tools">
          {item.options.map((o) => <button key={o} type="button" className="btn secondary" disabled={busy} onClick={() => { const a = needActions(item, o).main; run(a); }}>{o}</button>)}
        </div>
      ) : null}
      {writes ? (
        <div className="need-write">
          <label htmlFor="need-reply">{mail ? (item.draft ? "Lumio's reply" : "Your reply") : "Your answer"}</label>
          <textarea id="need-reply" className="field" rows={mail ? 8 : 3} value={typed} onChange={(e) => setTyped(e.target.value)} placeholder={mail ? "Write your reply" : "Write your answer"} />
          {mail ? (
            <div className="need-tools">
              <button type="button" className="pill" disabled={Boolean(writing) || !typed.trim()} onClick={() => void rewrite("short", "professional", "Make it shorter.")}>{writing === "short" ? "Shortening…" : "Shorter"}</button>
              <button type="button" className="pill" disabled={Boolean(writing) || !typed.trim()} onClick={() => void rewrite("warm", "warm", "Make it warmer.")}>{writing === "warm" ? "Rewriting…" : "Warmer"}</button>
              <button type="button" className={`pill${asking ? " on" : ""}`} aria-expanded={asking} onClick={() => setAsking((v) => !v)}>Tell Lumio what to change</button>
            </div>
          ) : null}
          {asking ? (
            <form className="need-ask" onSubmit={(e) => { e.preventDefault(); if (change.trim()) void rewrite("ask", "professional", change); }}>
              <input className="field" aria-label="What to change" placeholder="Say we can meet on Friday instead" value={change} autoFocus onChange={(e) => setChange(e.target.value)} />
              <button className="btn secondary" disabled={!change.trim() || Boolean(writing)}>{writing === "ask" ? "Rewriting…" : "Change it"}</button>
            </form>
          ) : null}
        </div>
      ) : null}
      {files.length ? (
        <div className="attach-chips">
          {files.map((f) => (
            <span key={f.key} className="attach-chip"><span className="attach-chip-name">{f.filename}</span>
              <button type="button" aria-label={`Remove ${f.filename}`} onClick={() => setFiles((all) => all.filter((x) => x.key !== f.key))}>×</button></span>
          ))}
        </div>
      ) : null}
      {more ? (
        <div className="need-more">
          {mail ? (
            <>
              <label>Cc<input className="field" type="text" inputMode="email" value={copy.cc} onChange={(e) => setCopy({ ...copy, cc: e.target.value })} /></label>
              <label>Bcc<input className="field" type="text" inputMode="email" value={copy.bcc} onChange={(e) => setCopy({ ...copy, bcc: e.target.value })} /></label>
              <label className="need-check"><input type="checkbox" checked={copy.all} onChange={(e) => setCopy({ ...copy, all: e.target.checked })} /> Reply to everyone on the email</label>
              <input ref={pick} type="file" multiple hidden onChange={(e) => { const list = Array.from(e.target.files || []); e.target.value = ""; void attach(list); }} />
            </>
          ) : null}
          <div className="need-tools">
            {mail ? <button type="button" className="btn secondary small" disabled={Boolean(writing)} onClick={() => pick.current?.click()}>{writing === "attach" ? "Uploading…" : "Attach a file"}</button> : null}
            {mail ? <button type="button" className="btn secondary small" disabled={busy} onClick={() => run({ label: "", run: async () => { await mailAct(item.mail_id as string, "alert", { state: "dismissed" }); return "Taken off the list. The email stays in your inbox."; } })}>No reply needed</button> : null}
            {mail ? <button type="button" className="btn danger small" disabled={busy} onClick={() => (sure ? run({ label: "", run: async () => { await mailAct(item.mail_id as string, "delete"); return "Deleted."; } }) : setSure(true))}>{sure ? "Yes, delete the email" : "Delete the email"}</button> : null}
            {second?.label !== "Remind me tomorrow" && !item.expires_at ? <button type="button" className="btn secondary small" disabled={busy} onClick={() => run(later(item))}>Remind me tomorrow</button> : null}
            {item.href && main.href !== item.href && second?.href !== item.href ? <a className="btn secondary small" href={item.href}>{item.href.startsWith("/chat") ? "Open the chat" : item.href.startsWith("/inbox") ? "Open in the inbox" : item.href.startsWith("/workflows") ? "Open the workflow" : "Open"}</a> : null}
          </div>
        </div>
      ) : null}
      <footer>
        {[send, second].map((a, i) => a ? (
          a.href ? <a key={i} className={`btn large${i ? " secondary" : ""}`} href={a.href}>{a.label}</a>
            : <button key={i} type="button" className={`btn large${i ? " secondary" : ""}`} disabled={i ? busy : waits} onClick={() => run(a)}>{busy && !i ? "One moment…" : a.label}</button>
        ) : null)}
        <button type="button" className="need-more-btn" aria-expanded={more} onClick={() => setMore((v) => !v)}>{more ? "Less" : "More"}</button>
      </footer>
    </article>
  );
}
