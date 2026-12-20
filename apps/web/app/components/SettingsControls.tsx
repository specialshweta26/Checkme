"use client";

import { useEffect, useState, type ReactNode } from "react";
import { getMe, type Me } from "../lib";
import { appearanceSaveError, useAppearance } from "../appearance";

// Small building blocks for settings pages (docs/APPEARANCE.md): a titled card, a labelled row, a segmented choice
// and an on/off switch. They draw only with design tokens, so they follow the user's own theme.

export function SettingsCard({ title, hint, children }: { title?: string; hint?: string; children: ReactNode }) {
  return (
    <section className="ap-card">
      {title ? <h2 className="ap-card-title">{title}</h2> : null}
      {hint ? <p className="ap-card-hint">{hint}</p> : null}
      {children}
    </section>
  );
}

export function SettingsRow({ label, hint, children, htmlFor }: { label: string; hint?: string; children: ReactNode; htmlFor?: string }) {
  return (
    <div className="ap-row">
      <div className="ap-row-copy">
        {htmlFor ? <label htmlFor={htmlFor}>{label}</label> : <strong>{label}</strong>}
        {hint ? <span>{hint}</span> : null}
      </div>
      <div className="ap-row-control">{children}</div>
    </div>
  );
}

export function Segmented<T extends string>({ value, options, onChange, label }: { value: T; options: [T, string][]; onChange: (v: T) => void; label: string }) {
  return (
    <div className="ap-seg" role="radiogroup" aria-label={label}>
      {options.map(([v, text]) => (
        <button key={v} type="button" role="radio" aria-checked={value === v} className={value === v ? "on" : ""} onClick={() => onChange(v)}>
          {text}
        </button>
      ))}
    </div>
  );
}

export function Switch({ on, onChange, label }: { on: boolean; onChange: (v: boolean) => void; label: string }) {
  return (
    <button type="button" role="switch" aria-checked={on} aria-label={label} className={`ap-switch${on ? " on" : ""}`} onClick={() => onChange(!on)}>
      <span />
    </button>
  );
}

/** The signed-in user (or a redirect to sign-in), for pages wrapped in AppShell. */
export function useSignedIn(): Me | null {
  const [me, setMe] = useState<Me | null>(null);
  useEffect(() => {
    getMe().then((u) => {
      if (!u) window.location.replace("/login");
      else setMe(u);
    });
  }, []);
  return me;
}

/** A line under the page title when saving to the account failed (the look still applies on this device). */
export function SaveStatus() {
  useAppearance(); // re-render after each save attempt
  const err = appearanceSaveError();
  return err ? (
    <p className="notice warn" role="status">
      {err}
    </p>
  ) : null;
}
