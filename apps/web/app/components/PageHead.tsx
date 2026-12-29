"use client";

import { useEffect, useRef, type KeyboardEvent, type ReactNode } from "react";
import { AUTOMATIONS, PAGES, type Nav } from "./pages";

/** The top of every page: its icon and name, one or two lines on what it is for, and its actions. */
export function PageHead({ page, lead, children }: { page: Nav; lead: ReactNode; children?: ReactNode }) {
  const { title, Icon } = PAGES[page];
  return (
    <>
    {AUTOMATIONS.includes(page) ? (
      <nav className="tabs-row page-pair" aria-label="Automations">
        {AUTOMATIONS.map((p) => <a key={p} className={`pill${p === page ? " on" : ""}`} href={PAGES[p].href} aria-current={p === page ? "page" : undefined}>{PAGES[p].title}</a>)}
      </nav>
    ) : null}
    <header className="page-head">
      <span className="page-icon" aria-hidden><Icon size={24} /></span>
      <h1>{title}</h1>
      <p>{lead}</p>
      {children ? <div className="page-actions">{children}</div> : null}
    </header>
    </>
  );
}

export type Tab<T extends string> = { id: T; label: string; count?: number; bad?: boolean; icon?: ReactNode };

/** Tabs switch what the page shows; with ``filter`` they narrow one list. They look the same everywhere: one row of
 * pills (it scrolls sideways on phones), and a count only when there is something to count. */
export function Tabs<T extends string>({ label, value, onChange, options, filter = false }: { label: string; value: T; onChange: (id: T) => void; options: Tab<T>[]; filter?: boolean }) {
  const row = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = row.current;
    const on = el?.querySelector<HTMLElement>(".on");
    if (el && on) el.scrollLeft = Math.max(0, on.offsetLeft - el.offsetLeft - 48); // keep the chosen one in sight
  }, [value]);

  function keys(e: KeyboardEvent) {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (!step) return;
    e.preventDefault();
    const i = (options.findIndex((o) => o.id === value) + step + options.length) % options.length;
    onChange(options[i].id);
    row.current?.querySelectorAll<HTMLElement>("button")[i]?.focus();
  }

  return (
    <div className="tabs-row" ref={row} role={filter ? "group" : "tablist"} aria-label={label} onKeyDown={filter ? undefined : keys}>
      {options.map((o) => {
        const on = o.id === value;
        return (
          <button key={o.id || "all"} type="button" className={`pill${on ? " on" : ""}${o.bad ? " pill-bad" : ""}`} onClick={() => onChange(o.id)}
            {...(filter ? { "aria-pressed": on } : { role: "tab", "aria-selected": on, tabIndex: on ? 0 : -1 })}>
            {o.icon}
            {o.label}
            {o.count ? <span className="pill-count">{o.count}</span> : null}
          </button>
        );
      })}
    </div>
  );
}
