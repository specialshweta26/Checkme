"use client";

import { useEffect, useState } from "react";
import { relativeTime } from "../lib";

type Line = { text: string; href: string };
type Bucket = "highlights" | "actions" | "mentions" | "fyi";
type Briefing = {
  id: number;
  date: string;
  greeting: string;
  quiet: boolean;
  buckets: Record<Bucket, Line[]>;
  titles: Record<Bucket, string>;
  sent: string;
  created_at: string | null;
};
type Settings = { on: boolean; time: string; channel: boolean; briefed_on: string };

const ORDER: Bucket[] = ["highlights", "actions", "mentions", "fyi"];

/** The morning briefing on the Daily Digest (docs/GOALS.md): four buckets built from the user's own records, never invented.
 * A quiet day is one line. Settings: on/off, the local time, and sending it to WhatsApp. */
export function BriefingPanel() {
  const [briefing, setBriefing] = useState<Briefing | null>(null);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [hasChannel, setHasChannel] = useState(false);
  const [tz, setTz] = useState("");
  const [showSettings, setShowSettings] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function load() {
    const res = await fetch("/api/goals/briefing", { credentials: "include" }).catch(() => null);
    if (!res || !res.ok) return;
    const data = await res.json().catch(() => ({}));
    setBriefing(data.briefing || null);
    setSettings(data.settings || null);
    setHasChannel(Boolean(data.has_channel));
    setTz(data.timezone || "");
  }

  useEffect(() => {
    load();
    const timer = window.setInterval(load, 5 * 60000);
    return () => window.clearInterval(timer);
  }, []);

  async function save(patch: Partial<Settings>) {
    setBusy(true);
    setError("");
    try {
      const res = await fetch("/api/goals/briefing/settings", {
        method: "PATCH",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) setError(typeof data.detail === "string" ? data.detail : "That didn't save.");
      else setSettings(data.settings);
    } finally {
      setBusy(false);
    }
  }

  async function now() {
    setBusy(true);
    setError("");
    try {
      const res = await fetch("/api/goals/briefing/run", { method: "POST", credentials: "include" });
      const data = await res.json().catch(() => ({}));
      if (res.ok) setBriefing(data.briefing || null);
      else setError("Couldn't make a briefing now.");
    } finally {
      setBusy(false);
    }
  }

  const today = briefing && briefing.created_at && new Date(briefing.created_at).toDateString() === new Date().toDateString();

  return (
    <section className="today-card brief-card" aria-labelledby="brief-title">
      <header>
        <svg className="today-mark brief" width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden>
          <circle cx="12" cy="12" r="4" stroke="currentColor" strokeWidth="1.8" />
          <path d="M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6l1.4 1.4M17 17l1.4 1.4M5.6 18.4 7 17M17 7l1.4-1.4" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
        </svg>
        <h2 id="brief-title">Morning briefing</h2>
        <span className="brief-when">
          {briefing?.created_at ? (today ? `Today, ${relativeTime(briefing.created_at)}` : relativeTime(briefing.created_at)) : settings?.on ? `Daily at ${settings.time}` : "Off"}
        </span>
        <span className="brief-actions">
          <button type="button" disabled={busy} onClick={now}>
            Brief me now
          </button>
          <button type="button" aria-expanded={showSettings} aria-label="Briefing settings" className="brief-gear" onClick={() => setShowSettings((v) => !v)}>
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden>
              <path d="M4 7h10M18 7h2M4 17h4M12 17h8" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
              <circle cx="16" cy="7" r="2" stroke="currentColor" strokeWidth="1.8" />
              <circle cx="10" cy="17" r="2" stroke="currentColor" strokeWidth="1.8" />
            </svg>
          </button>
        </span>
      </header>
      {showSettings && settings ? (
        <div className="brief-settings">
          <label className="brief-check">
            <input type="checkbox" checked={settings.on} disabled={busy} onChange={(e) => save({ on: e.target.checked })} />
            Make a briefing every morning
          </label>
          <label className="brief-time">
            At
            <input type="time" value={settings.time} disabled={busy || !settings.on} onChange={(e) => e.target.value && save({ time: e.target.value })} />
            <small>{tz}</small>
          </label>
          <label className="brief-check">
            <input type="checkbox" checked={settings.channel} disabled={busy || !hasChannel || !settings.on} onChange={(e) => save({ channel: e.target.checked })} />
            Also send it to WhatsApp
            {!hasChannel ? <small><a href="/connectors">Link WhatsApp</a> first.</small> : null}
          </label>
        </div>
      ) : null}
      {error ? <p className="today-error">{error}</p> : null}
      {!briefing ? (
        <p className="today-empty brief-empty">{settings?.on === false ? "The morning briefing is off." : `Your first briefing comes tomorrow at ${settings?.time || "07:30"}. Or make one now.`}</p>
      ) : briefing.quiet ? (
        <p className="brief-quiet">{briefing.greeting}</p>
      ) : (
        <div className="brief-grid">
          {ORDER.filter((b) => briefing.buckets[b]?.length).map((b) => (
            <div key={b} className={`brief-bucket ${b}`}>
              <h3>{briefing.titles[b]}</h3>
              <ul>
                {briefing.buckets[b].map((line, i) => (
                  <li key={i}>{line.href ? <a href={line.href}>{line.text}</a> : <span>{line.text}</span>}</li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
