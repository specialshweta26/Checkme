"use client";

import { useEffect, useState } from "react";
import css from "./ComposerMenu.module.css";

const url = "/api/goals/preferences/chat";
const STYLES = [
  ["conversational", "Conversational"],
  ["brief", "Brief"],
  ["detailed", "Detailed"],
] as const;

/** How every reply is written, until changed. Shown in the message box's + menu. */
export function ReplyStyle() {
  const [style, setStyle] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    fetch(url, { cache: "no-store", credentials: "include" })
      .then((r) => (r.ok ? r.json() : Promise.reject()))
      .then((p) => live && setStyle(p.style))
      .catch(() => live && setError("Couldn't load your reply style."));
    return () => {
      live = false;
    };
  }, []);

  async function change(next: string) {
    const before = style;
    setBusy(true);
    setError("");
    setStyle(next);
    try {
      const r = await fetch(url, { method: "PATCH", credentials: "include", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ style: next }) });
      if (!r.ok) throw new Error();
      setStyle((await r.json()).style);
    } catch {
      setStyle(before);
      setError("That didn't save. Try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className={css.style}>
      <span id="reply-style">Reply style</span>
      <div role="radiogroup" aria-labelledby="reply-style">
        {STYLES.map(([id, name]) => (
          <button key={id} type="button" role="radio" aria-checked={style === id} disabled={busy} onClick={() => void change(id)}>{name}</button>
        ))}
      </div>
      {error ? <small role="alert">{error}</small> : null}
    </div>
  );
}
