"use client";

import { useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { BrandMark } from "./BrandMark";
import { mascotFilter } from "./mascots";
import { applySavedTheme } from "../lib";

/** The bright half of every sign-in page. */
export function AuthVisual() {
  return (
    <section className="auth-visual" aria-label="Lumio">
      <Link className="auth-brand" href="/">
        <span className="auth-mark">
          <BrandMark size={40} />
        </span>
        lumio
      </Link>
      <div className="auth-hero-copy">
        <h1>Hand it to Lumio.</h1>
        <p>It reads your inbox, runs your routines and works across the apps you connect. Nothing goes out without your yes.</p>
      </div>
      <div className="auth-pals" aria-hidden>
        <img src="/agents/02-support.png" alt="" style={{ filter: mascotFilter("#10b981") }} />
        <img src="/agents/01-wave.png" alt="" />
        <img src="/agents/03-thinker.png" alt="" style={{ filter: mascotFilter("#8b5cf6") }} />
      </div>
    </section>
  );
}

/** The two-panel layout shared by sign-in, sign-up and the password pages. */
export function AuthShell({ title, intro, children }: { title: string; intro?: string; children: ReactNode }) {
  useEffect(() => applySavedTheme(), []);
  return (
    <div className="auth">
      <main className="auth-shell">
        <AuthVisual />
        <section className="auth-action">
          <div className="auth-form">
            <h2>{title}</h2>
            {intro ? <p className="auth-intro">{intro}</p> : null}
            {children}
          </div>
        </section>
      </main>
    </div>
  );
}

export type AuthStatus = { google: boolean; microsoft: boolean; email: boolean; sso: boolean; dev_login: boolean; signup?: "open" | "invite" | "closed" };

export async function authStatus(): Promise<AuthStatus> {
  try {
    const res = await fetch("/api/auth/status", { credentials: "include" });
    if (res.ok) return await res.json();
  } catch {
    // fall through
  }
  return { google: true, microsoft: true, email: false, sso: false, dev_login: false };
}

export type ApiData = { redirect?: string; message?: string; detail?: unknown; sso?: boolean; id?: string; name?: string; enforce?: boolean };

/** POST JSON to the API; the error text is the API's ``detail``. */
export async function postJSON(path: string, body: unknown): Promise<{ ok: boolean; status: number; data: ApiData; error: string }> {
  try {
    const res = await fetch(path, {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data: ApiData = await res.json().catch(() => ({}));
    const detail = typeof data?.detail === "string" ? data.detail : res.ok ? "" : "Something went wrong. Try again.";
    return { ok: res.ok, status: res.status, data, error: detail };
  } catch {
    return { ok: false, status: 0, data: {}, error: "Can't reach Lumio right now. Check your connection and try again." };
  }
}

export function tokenFromQuery(): string {
  if (typeof window === "undefined") return "";
  return new URLSearchParams(window.location.search).get("token") || "";
}

/** Links to the published privacy notice and terms; nothing before there are any. */
export function LegalLinks() {
  const [show, setShow] = useState(false);
  useEffect(() => {
    fetch("/api/privacy/notice")
      .then((r) => (r.ok ? r.json() : null))
      .then((n) => setShow(Boolean(n?.published)))
      .catch(() => undefined);
  }, []);
  if (!show) return null;
  return (
    <p className="trust">
      <Link href="/privacy">Privacy notice</Link> · <Link href="/terms">Terms of use</Link>
    </p>
  );
}
