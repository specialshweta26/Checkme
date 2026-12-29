"use client";

import { useEffect, useState } from "react";
import { loadWorking, type WorkingRow } from "../lib";
import { AgentAvatar } from "./AgentAvatar";
import { Facts, homeActions, needHref, needWhen, useNeeds } from "./Needs";

// The chat's first screen (docs/CHAT.md "Home"): the one thing that needs the user most, ready to decide; what comes
// after it; and what the agents are doing right now. A new chat starts from the same box below.

const NUMBERS = ["", "One thing needs", "Two things need", "Three things need", "Four things need", "Five things need", "Six things need", "Seven things need", "Eight things need", "Nine things need"];
const NEXT = 4;

export const STARTERS: [string, string][] = [
  ["Brief me on today", "What matters today? Give me my chief of staff briefing."],
  ["What did I promise?", "What am I waiting for, and what did I promise?"],
];

export function ChatHome({ hello, connected }: { hello: string; connected: boolean }) {
  const { items: all, ready, error, notice, busy, act } = useNeeds();
  const items = all.filter((i) => !i.expired); // what has run out is on the Needs you page
  const [chosen, setChosen] = useState("");
  const [working, setWorking] = useState<WorkingRow[]>([]);
  useEffect(() => {
    const load = () => document.visibilityState === "visible" && void loadWorking().then(setWorking).catch(() => undefined);
    load();
    const tick = window.setInterval(load, 30_000);
    return () => window.clearInterval(tick);
  }, []);

  const now = items.find((i) => i.id === chosen) || items[0];
  const rest = items.filter((i) => i !== now);
  const count = items.length;
  const line = !ready ? "" : count ? `${NUMBERS[count] || `${count} things need`} you.${count > 1 ? " This one first." : ""}` : "Ask for anything. I'll check with you before anything is sent, booked or paid.";
  const { main, second } = now ? homeActions(now) : { main: null, second: null };

  return (
    <div className="home">
      <header className="home-hello">
        <img src="/agents/01-wave.png" alt="" width={104} height={104} />
        <div>
          <h1>{hello}</h1>
          <p>{line}</p>
        </div>
      </header>
      {error ? <p className="err" role="alert">{error}</p> : null}
      {notice ? <p className="notice" role="status">{notice}</p> : null}
      {now && main ? (
        <div className="home-now">
          <article className="home-card">
            <p className="home-who">{now.who}{needWhen(now) ? <span>{needWhen(now)}</span> : null}</p>
            <h2>{now.title}</h2>
            {now.kind === "plan" || now.kind === "request" ? null : <Facts lines={now.lines.slice(0, 4)} />}
            <p>{(now.kind === "mail" || !now.text ? now.quote?.text || now.why : now.text.length > 280 ? now.why : now.text).replace(/\n\s*\n+/g, "\n")}</p>
            <div className="home-acts">
              {main.href ? <a className="btn large home-main" href={main.href}>{main.label}</a> : (
                <button type="button" className="btn large home-main" disabled={busy === now.id} onClick={() => void act(now, main)}>{busy === now.id ? "One moment…" : main.label}</button>
              )}
              {second ? (second.href ? <a className="btn large home-second" href={second.href}>{second.label}</a> : (
                <button type="button" className="btn large home-second" disabled={busy === now.id} onClick={() => void act(now, second)}>{second.label}</button>
              )) : null}
              {main.href === needHref(now) ? null : <a className="home-link" href={needHref(now)}>See everything</a>}
            </div>
          </article>
          {rest.length ? (
            <section className="home-next" aria-label="Then these">
              <div><h2>Then these</h2><a href="/needs">Open all</a></div>
              {rest.slice(0, NEXT).map((i) => (
                <button key={i.id} type="button" onClick={() => setChosen(i.id)}>
                  <strong>{i.title}</strong>
                  <small>{[i.who, needWhen(i)].filter(Boolean).join(" · ")}</small>
                </button>
              ))}
            </section>
          ) : null}
        </div>
      ) : null}
      {ready && !count && connected && !error ? (
        <div className="all-clear">
          <img src="/agents/04-cheer.png" alt="" width={120} height={120} />
          <div>
            <h2>All clear</h2>
            <p>Nothing needs you right now.{working.length ? " I'm carrying on with the work below." : ""}</p>
          </div>
        </div>
      ) : null}
      {working.length ? (
        <section className="home-working">
          <h2>Working now</h2>
          <ul>
            {working.slice(0, 4).map((w) => (
              <li key={w.id}>
                <AgentAvatar name={w.agent_name} color={w.agent_color} avatar={w.agent_avatar} working />
                <span><strong>{w.agent_name}</strong><small>{w.detail}</small></span>
                <a className="btn secondary" href={w.href} aria-label={`Watch ${w.agent_name}`}>Watch</a>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </div>
  );
}
