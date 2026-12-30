"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { applySavedTheme } from "../lib";
import { BrandMark } from "./BrandMark";
import { Markdown } from "./Markdown";
import { day, loadNotice, type Notice } from "./Privacy";

/** /privacy and /terms: the published text, open to everyone. */
export function LegalPage({ which }: { which: "privacy" | "terms" }) {
  const [notice, setNotice] = useState<Notice | null | undefined>(undefined);
  useEffect(() => applySavedTheme(), []);
  useEffect(() => void loadNotice().then(setNotice), []);
  return (
    <main className="legal">
      <header className="legal-head">
        <Link className="auth-brand" href="/"><span className="auth-mark"><BrandMark size={40} /></span>lumio</Link>
        <nav>
          <Link className="auth-link" href={which === "privacy" ? "/terms" : "/privacy"}>{which === "privacy" ? "Terms of use" : "Privacy notice"}</Link>
        </nav>
      </header>
      {notice === undefined ? (
        <p className="muted">Loading…</p>
      ) : notice === null ? (
        <p className="err">This page couldn&apos;t be loaded. Reload to try again.</p>
      ) : !notice.published ? (
        <p className="muted">This text isn&apos;t published yet.</p>
      ) : (
        <article>
          <Markdown text={notice[which] || ""} />
          <p className="faint">Version {notice.version}, published {day(notice.published_at)}</p>
        </article>
      )}
    </main>
  );
}
