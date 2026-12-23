"use client";
import { useState, useEffect } from "react";
import s from "./Discovery.module.css";
const url = "/api/goals/preferences/chat";
export function ReplyStyle() {
  const [style, setStyle] = useState(""),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(false);
  useEffect(() => {
    let live = true;
    fetch(url, { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : Promise.reject()))
      .then((p) => {
        if (live) setStyle(p.style);
      })
      .catch(() => {
        if (live) setError(true);
      });
    return () => {
      live = false;
    };
  }, []);
  async function change(next: string) {
    setBusy(true);
    setError(false);
    try {
      const r = await fetch(url, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ style: next }),
      });
      if (!r.ok) throw Error();
      setStyle((await r.json()).style);
    } catch {
      setError(true);
    } finally {
      setBusy(false);
    }
  }
  return (
    <label className={s.style}>
      <span>Reply style</span>
      <select
        aria-label="Reply style"
        title="Reply style for new chat responses"
        value={style}
        disabled={busy || !style}
        onChange={(e) => change(e.target.value)}
      >
        {!style && <option value="">Reply style</option>}
        <option value="conversational">Conversational</option>
        <option value="brief">Brief</option>
        <option value="detailed">Detailed</option>
      </select>
      {error && <small role="alert">{style ? "Not saved" : "Unavailable"}</small>}
    </label>
  );
}
