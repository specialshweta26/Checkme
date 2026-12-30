"use client";

import { useEffect, useState, type FormEvent } from "react";
import { postJSON } from "./AuthShell";
import { copyText } from "./Privacy";

// Two-step sign-in with an authenticator app (apps/api/app/auth/two_step.py, docs/PRIVACY.md).

/** The second step on /login: the code from the person's app, or a recovery code. */
export function TwoStepEntry() {
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    const r = await postJSON("/api/auth/two-step/verify", { code });
    if (r.ok) window.location.replace(r.data.redirect || "/chat");
    else {
      setBusy(false);
      setError(r.error);
    }
  }

  async function cancel() {
    await postJSON("/api/auth/two-step/cancel", {});
    window.location.replace("/login");
  }

  return (
    <div className="auth-form">
      <h2>Enter your code</h2>
      <p className="auth-intro">Open your authenticator app and type the 6-digit code for Lumio. No phone with you? Use one of your recovery codes.</p>
      <form className="auth-fields" onSubmit={submit}>
        {error ? <p className="err" role="alert">{error}</p> : null}
        <label>
          <span>Code</span>
          <input autoFocus autoComplete="one-time-code" autoCapitalize="characters" spellCheck={false} required value={code} onChange={(e) => setCode(e.target.value)} />
        </label>
        <button className="btn large block" type="submit" disabled={busy || !code.trim()}>{busy ? "Checking…" : "Continue"}</button>
      </form>
      <p className="auth-alt"><button className="link-btn" type="button" onClick={cancel}>Sign in as someone else</button></p>
    </div>
  );
}

type Status = { on: boolean; recovery_left: number };
type Setup = { key: string; link: string; qr: string };

/** Turn it on, get new recovery codes, or turn it off (Your data). */
export function TwoStepCard({ needed }: { needed?: boolean }) {
  const [status, setStatus] = useState<Status | null>(null);
  const [setup, setSetup] = useState<Setup | null>(null);
  const [codes, setCodes] = useState<string[]>([]);
  const [ask, setAsk] = useState<"" | "codes" | "off">("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(false);

  const load = () =>
    fetch("/api/auth/two-step", { credentials: "include", cache: "no-store" })
      .then((r) => (r.ok ? r.json() : null))
      .then(setStatus)
      .catch(() => undefined);
  useEffect(() => void load(), []);

  async function run(path: string, done: (data: Record<string, unknown>) => void) {
    setBusy(true);
    setError("");
    const r = await postJSON(`/api/auth/two-step/${path}`, { code });
    setBusy(false);
    if (!r.ok) return setError(r.error);
    setCode("");
    done(r.data as Record<string, unknown>);
    void load();
  }

  const start = () => run("start", (d) => setSetup(d as unknown as Setup));
  function submit(e: FormEvent) {
    e.preventDefault();
    if (setup) void run("confirm", (d) => { setSetup(null); setCodes(d.recovery_codes as string[]); });
    else if (ask === "codes") void run("codes", (d) => { setAsk(""); setCodes(d.recovery_codes as string[]); });
    else if (ask === "off") void run("off", () => { setAsk(""); setCodes([]); });
  }

  if (!status) return null;
  const entry = (label: string, button: string) => (
    <>
      <label className="faint" htmlFor="two-step-code">{label}</label>
      <input id="two-step-code" className="field" autoComplete="one-time-code" spellCheck={false} value={code} onChange={(e) => setCode(e.target.value)} />
      <div className="row">
        <button className={`btn${ask === "off" ? " danger" : ""}`} type="submit" disabled={busy || !code.trim()}>{busy ? "Checking…" : button}</button>
        <button className="btn secondary" type="button" onClick={() => { setSetup(null); setAsk(""); setCode(""); setError(""); }}>Cancel</button>
      </div>
    </>
  );

  return (
    <div className="task-card">
      <form className="task-main stack" onSubmit={submit}>
        <strong>Two-step sign-in{status.on ? " is on" : ""}</strong>
        <span className="muted">
          {status.on
            ? `Signing in asks for a code from your authenticator app. You have ${status.recovery_left} recovery codes left.`
            : "After your usual sign-in, Lumio also asks for a code from an app on your phone, so a stolen password isn't enough."}
        </span>
        {needed && !status.on ? <p className="notice">Admins need this here. Turn it on to open the admin console.</p> : null}
        {codes.length ? (
          <div className="stack">
            <p className="notice">Save these recovery codes somewhere safe. Each works once if you lose your phone, and they won&apos;t be shown again.</p>
            <pre className="recovery-codes">{codes.join("\n")}</pre>
            <div className="row">
              <button className="btn secondary" type="button" onClick={async () => setCopied(await copyText(codes.join("\n")))}>{copied ? "Copied" : "Copy codes"}</button>
              <button className="btn" type="button" onClick={() => { setCodes([]); setCopied(false); }}>I&apos;ve saved them</button>
            </div>
          </div>
        ) : setup ? (
          <>
            <span>Scan this with an authenticator app, such as Google Authenticator, Microsoft Authenticator or 1Password.</span>
            <img className="two-step-qr" src={setup.qr} alt="QR code to add Lumio to your authenticator app" />
            <span>On this phone? <a className="auth-link" href={setup.link}>Open it in your authenticator app</a>, or type this key:</span>
            <code className="two-step-key">{setup.key}</code>
            {entry("Then type the 6-digit code it shows", "Turn on")}
          </>
        ) : ask ? (
          entry(ask === "off" ? "To turn it off, type a code from your app or a recovery code" : "Type a code from your app. Your old recovery codes stop working.", ask === "off" ? "Turn off" : "Get new codes")
        ) : (
          <div className="row">
            {status.on ? (
              <>
                <button className="btn secondary" type="button" onClick={() => setAsk("codes")}>New recovery codes</button>
                <button className="btn secondary" type="button" onClick={() => setAsk("off")}>Turn off</button>
              </>
            ) : (
              <button className="btn" type="button" disabled={busy} onClick={start}>Set up</button>
            )}
          </div>
        )}
        {error ? <p className="err" role="alert">{error}</p> : null}
      </form>
    </div>
  );
}
