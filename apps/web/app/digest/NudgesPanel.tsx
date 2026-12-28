"use client";

import { useState } from "react";
import { NotifyButton } from "../components/NotifyButton";
import { NudgeRow, useNudges, type NudgeSettings } from "../components/Nudges";
import { SelectBox } from "../components/SelectBox";

/** Reminders on the Daily Digest (docs/NUDGES.md): what Lumio told you, what's coming, a reminder of your own, and settings
 * (which kinds, quiet hours, desktop and channel notifications). */
export function NudgesPanel() {
  const { data, reload } = useNudges();
  const [showSettings, setShowSettings] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [text, setText] = useState("");
  const [when, setWhen] = useState("");
  const settings = data.settings;

  async function save(patch: Partial<NudgeSettings>) {
    setBusy(true);
    setError("");
    try {
      const res = await fetch("/api/nudges/settings", {
        method: "PATCH",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      const out = await res.json().catch(() => ({}));
      if (!res.ok) setError(typeof out.detail === "string" ? out.detail : "That didn't save.");
      await reload();
    } finally {
      setBusy(false);
    }
  }

  async function addReminder(e: React.FormEvent) {
    e.preventDefault();
    if (!text.trim() || !when) return;
    setBusy(true);
    setError("");
    setNote("");
    try {
      const res = await fetch("/api/nudges/reminders", {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, when }),
      });
      const out = await res.json().catch(() => ({}));
      if (!res.ok) setError(typeof out.detail === "string" ? out.detail : "Couldn't set the reminder.");
      else {
        setText("");
        setWhen("");
        setNote("Reminder set.");
        await reload();
      }
    } finally {
      setBusy(false);
    }
  }

  async function checkNow() {
    setBusy(true);
    setError("");
    setNote("");
    try {
      const res = await fetch("/api/nudges/check", { method: "POST", credentials: "include" });
      const out = await res.json().catch(() => ({}));
      if (!res.ok) setError(typeof out.detail === "string" ? out.detail : "Couldn't check now.");
      else setNote(out.made ? `${out.made} new reminder${out.made === 1 ? "" : "s"}.` : "Nothing new to remind you about.");
      await reload();
    } finally {
      setBusy(false);
    }
  }

  const recent = data.nudges.slice(0, 8);
  const coming = data.upcoming.slice(0, 5);

  return (
    <section className="today-card nudges-card" id="nudges" aria-labelledby="nudges-title">
      <header>
        <svg className="today-mark" width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden>
          <path d="M6 16V11a6 6 0 1 1 12 0v5l1.5 2h-15L6 16Z" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" />
          <path d="M10 20a2 2 0 0 0 4 0" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
        </svg>
        <h2 id="nudges-title">Reminders</h2>
        <span className="brief-when">{settings && !settings.on ? "Off" : data.unseen ? `${data.unseen} new` : ""}</span>
        <span className="brief-actions">
          <button type="button" disabled={busy} onClick={checkNow}>
            Check now
          </button>
          <button type="button" aria-expanded={showSettings} aria-label="Reminder settings" className="brief-gear" onClick={() => setShowSettings((v) => !v)}>
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden>
              <path d="M4 7h10M18 7h2M4 17h4M12 17h8" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
              <circle cx="16" cy="7" r="2" stroke="currentColor" strokeWidth="1.8" />
              <circle cx="10" cy="17" r="2" stroke="currentColor" strokeWidth="1.8" />
            </svg>
          </button>
        </span>
      </header>
      {showSettings && settings ? (
        <div className="brief-settings nudge-settings">
          <label className="brief-check">
            <input type="checkbox" checked={settings.on} disabled={busy} onChange={(e) => save({ on: e.target.checked })} />
            Lumio reminds me by itself
          </label>
          <fieldset disabled={busy || !settings.on}>
            <legend>Remind me about</legend>
            {Object.entries(data.kinds || {}).map(([kind, label]) => (
              <label key={kind} className="brief-check">
                <input type="checkbox" checked={settings.kinds[kind] !== false} onChange={(e) => save({ kinds: { [kind]: e.target.checked } })} />
                {label}
              </label>
            ))}
          </fieldset>
          <fieldset disabled={busy || !settings.on}>
            <legend>Notify me</legend>
            <label className="brief-check">
              <input type="checkbox" checked={settings.desktop} onChange={(e) => save({ desktop: e.target.checked })} />
              On my computer (Lumio desktop app){data.desktop_online ? "" : <small> · not connected now</small>}
            </label>
            <label className="brief-check">
              <input type="checkbox" checked={settings.web} onChange={(e) => save({ web: e.target.checked })} />
              In my browsers and on my phone, even with Lumio closed
            </label>
            {settings.web ? <NotifyButton /> : null}
            <label className="brief-check">
              <input type="checkbox" checked={settings.channel} onChange={(e) => save({ channel: e.target.checked })} />
              On my default messaging channel{data.default_channel ? <small> · {data.default_channel}</small> : <small> · <a href="/connectors">pick one</a></small>}
            </label>
            <label className="brief-check">
              <input type="checkbox" checked={settings.quiet} onChange={(e) => save({ quiet: e.target.checked })} />
              Quiet hours (reminders wait in the app; ones you set still come)
            </label>
            <label className="brief-time">
              From
              <input type="time" value={settings.quiet_start} disabled={!settings.quiet} onChange={(e) => e.target.value && save({ quiet_start: e.target.value })} />
              to
              <input type="time" value={settings.quiet_end} disabled={!settings.quiet} onChange={(e) => e.target.value && save({ quiet_end: e.target.value })} />
              <small>{data.timezone}</small>
            </label>
            <label className="brief-time">
              Meetings
              <SelectBox aria-label="Before meetings" value={settings.meeting_lead} onChange={(e) => save({ meeting_lead: Number(e.target.value) })}>
                {[5, 10, 15, 30].map((m) => (
                  <option key={m} value={m}>{m} min</option>
                ))}
              </SelectBox>
              before; brief
              <SelectBox aria-label="Before briefs" value={settings.brief_lead} onChange={(e) => save({ brief_lead: Number(e.target.value) })}>
                {[30, 60, 120, 240, 1440].map((m) => (
                  <option key={m} value={m}>{m < 60 ? `${m} min` : m === 1440 ? "1 day" : `${m / 60} h`}</option>
                ))}
              </SelectBox>
              before
            </label>
          </fieldset>
        </div>
      ) : null}
      <form className="nudge-add" onSubmit={addReminder}>
        <input aria-label="Remind me about" placeholder="Remind me to…" value={text} maxLength={280} onChange={(e) => setText(e.target.value)} />
        <input aria-label="When" type="datetime-local" value={when} onChange={(e) => setWhen(e.target.value)} />
        <button type="submit" disabled={busy || !text.trim() || !when}>
          Add
        </button>
      </form>
      {error ? <p className="today-error">{error}</p> : null}
      {note ? <p className="nudge-note">{note}</p> : null}
      {recent.length === 0 && coming.length === 0 ? (
        <p className="today-empty">Nothing to remind you about. Lumio will nudge you about commitments, bills, meetings, goals and work waiting for you.</p>
      ) : (
        <div className="nudge-list">
          {recent.map((n) => (
            <NudgeRow key={n.id} n={n} />
          ))}
          {coming.length ? <h3 className="nudge-sub">Coming up</h3> : null}
          {coming.map((n) => (
            <NudgeRow key={n.id} n={n} />
          ))}
        </div>
      )}
    </section>
  );
}
