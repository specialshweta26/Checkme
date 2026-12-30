"use client";

import { useEffect, useState } from "react";
import { AuthShell, postJSON } from "./AuthShell";
import { Markdown } from "./Markdown";
import { loadNotice, type Notice } from "./Privacy";

/** Shown instead of the app until the person accepts the current privacy notice (docs/PRIVACY.md). */
export function ConsentGate() {
  const [notice, setNotice] = useState<Notice | null>(null);
  const [agree, setAgree] = useState(false);
  const [adult, setAdult] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    loadNotice().then((n) => (n?.published ? setNotice(n) : setError("Couldn't load the privacy notice. Reload the page to try again.")));
  }, []);

  async function accept() {
    setBusy(true);
    setError("");
    const r = await postJSON("/api/privacy/accept", { version: notice?.version, adult });
    if (r.ok) return window.location.reload();
    setBusy(false);
    setError(r.error);
    if (r.status === 409) loadNotice().then((n) => { setNotice(n); setAgree(false); });
  }

  return (
    <AuthShell title="How Lumio uses your data" intro="Please read this before you go on. You can change your mind at any time under Your data.">
      <div className="consent-text" tabIndex={0} role="region" aria-label="Privacy notice">
        {notice?.privacy ? <Markdown text={notice.privacy} /> : <p className="muted">Loading…</p>}
      </div>
      <label className="consent-check">
        <input type="checkbox" checked={agree} onChange={(e) => setAgree(e.target.checked)} />
        <span>I agree to my data being used as this notice says, and to the <a className="auth-link" href="/terms" target="_blank" rel="noreferrer">terms of use</a>.</span>
      </label>
      <label className="consent-check">
        <input type="checkbox" checked={adult} onChange={(e) => setAdult(e.target.checked)} />
        <span>I am 18 or older.</span>
      </label>
      {error ? <p className="err" role="alert">{error}</p> : null}
      <button className="btn large block" type="button" disabled={!notice || !agree || !adult || busy} onClick={accept}>{busy ? "Saving…" : "Accept and continue"}</button>
      <div className="consent-out">
        <a className="auth-link" href="/account">Download or delete my data</a>
        <form action="/api/auth/logout" method="post"><button className="link-btn" type="submit">Sign out</button></form>
      </div>
    </AuthShell>
  );
}
