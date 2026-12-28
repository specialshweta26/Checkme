"use client";

import { useEffect, useState } from "react";
import { apiError } from "../lib";

type Setup = { email: string; admin: boolean; can_claim: boolean };

/** What /admin shows someone who isn't an admin (docs/ADMIN.md "The first admin"): the first account on this server can
 * make itself the admin; anyone else sees how to be added. */
export function AdminSetup() {
  const [setup, setSetup] = useState<Setup | null>(null);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    fetch("/api/admin/setup", { credentials: "include", cache: "no-store" })
      .then((r) => (r.ok ? r.json() : Promise.reject()))
      .then(setSetup)
      .catch(() => setError("Couldn't check your admin access. Reload the page to try again."));
  }, []);

  async function claim() {
    setBusy(true);
    setError("");
    try {
      const res = await fetch("/api/admin/setup", { method: "POST", credentials: "include" });
      if (res.ok) {
        window.location.reload();
        return;
      }
      setError(apiError(await res.json().catch(() => ({})), "That didn't work. Try again."));
    } catch {
      setError("Couldn't reach the server. Try again.");
    }
    setBusy(false);
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(setup!.email);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setError("Couldn't copy it. Select the email and copy it yourself.");
    }
  }

  return (
    <div className="admin-setup stack">
      {error ? <p className="err" role="alert">{error}</p> : null}
      {!setup ? (error ? null : <p className="muted">Checking your access…</p>) : setup.can_claim ? (
        <div className="task-card stack">
          <strong>Set up the admin console</strong>
          <span className="muted">
            Nobody is an admin yet. Yours is the first account on this Lumio, so you can take the role. You&apos;ll be able to see
            people and their use, send invites, suspend accounts and add other admins.
          </span>
          <span className="who">Signed in as <strong>{setup.email}</strong></span>
          <div><button className="btn" type="button" disabled={busy} onClick={() => void claim()}>{busy ? "Setting up…" : "Make me the admin"}</button></div>
        </div>
      ) : (
        <>
          <div className="task-card stack">
            <strong>You&apos;re not an admin</strong>
            <span className="who">Signed in as <strong>{setup.email}</strong></span>
            <span className="muted">An admin can add you: Admin console → People → Make admin.</span>
            <div><button className="btn secondary" type="button" onClick={() => void copy()}>{copied ? "Copied" : "Copy my email"}</button></div>
          </div>
          <details className="task-card">
            <summary>I run this server</summary>
            <ol className="muted" style={{ marginTop: 12 }}>
              <li>Open <a href="https://dashboard.render.com" target="_blank" rel="noreferrer">Render</a> and choose the service <strong>checkme-api</strong>.</li>
              <li>Go to <strong>Environment</strong> and add <strong>ADMIN_EMAILS</strong> with your email. Separate several with commas.</li>
              <li>Save. When the restart finishes, reload this page.</li>
            </ol>
          </details>
        </>
      )}
    </div>
  );
}
