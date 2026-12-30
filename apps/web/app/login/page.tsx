"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { AuthProviders } from "../components/AuthProviders";
import { EmailSignIn } from "../components/EmailSignIn";
import { TwoStepEntry } from "../components/TwoStep";
import { AuthVisual, LegalLinks, authStatus, type AuthStatus } from "../components/AuthShell";
import { applySavedTheme, errorFromQuery, getMe } from "../lib";

export default function Login() {
  const [error, setError] = useState("");
  const [deleted, setDeleted] = useState(false);
  const [status, setStatus] = useState<AuthStatus | null>(null);
  const [needsCode, setNeedsCode] = useState(false);
  const devLogin = Boolean(status?.dev_login);

  useEffect(() => applySavedTheme(), []);

  useEffect(() => {
    setError(errorFromQuery(window.location.search));
    setDeleted(new URLSearchParams(window.location.search).get("deleted") === "1");
    getMe().then((me) => {
      if (me) window.location.replace("/chat");
      else
        fetch("/api/auth/two-step", { credentials: "include", cache: "no-store" })
          .then((r) => (r.ok ? r.json() : null))
          .then((d) => setNeedsCode(Boolean(d?.pending)))
          .catch(() => undefined);
    });
    authStatus().then(setStatus);
  }, []);

  return (
    <div className="auth">
      <main className="auth-shell">
        <AuthVisual />
        <section className="auth-action">
          {needsCode ? <TwoStepEntry /> : <div className="auth-form">
            <h2>Sign in to Lumio</h2>
            <p className="auth-intro">Use your work or personal account, your company's single sign-on, or your email and password.</p>
            {deleted ? <p className="notice">Your account and all its data were deleted.</p> : null}
            <AuthProviders error={error} sso={Boolean(status?.sso)} />
            {status?.email ? (
              <>
                <div className="auth-divider" role="separator">
                  or with email
                </div>
                <EmailSignIn />
              </>
            ) : null}
            {devLogin ? (
              <>
                <div className="auth-divider" role="separator">
                  Local development
                </div>
                <form className="dev-login" method="post" action="/api/auth/dev/login">
                  <button className="btn secondary large block" type="submit">
                    Continue with local demo account
                  </button>
                  <p>Shown only when this server runs on your machine with DEV_LOGIN on. It never appears in production.</p>
                </form>
              </>
            ) : null}
            <p className="auth-alt">
              <Link href="/download">Download Lumio for Mac or Windows</Link>
            </p>
            <details className="trouble">
              <summary>Having trouble signing in?</summary>
              <p>
                Google: if the Cloud app is in Testing, add your account under Auth Platform → Audience → Test users.
                Outlook: the Azure Application (client) ID must be a full GUID, and supported account types must include
                personal Microsoft accounts.
              </p>
            </details>
            <p className="trust">By signing in, you agree this is a private workspace for your accounts.</p>
            <LegalLinks />
          </div>}
        </section>
      </main>
    </div>
  );
}
