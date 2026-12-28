"use client";

import { useMemo, useState, type ReactNode } from "react";
import s from "./connectors.module.css";

// The connector directory: what can be connected and what already is. Groups, order and "featured" come from the catalog
// itself (each app's own category and the catalog's popularity order), so nothing here lists apps or categories by name.

export type Entry = {
  key: string;
  title: string;
  note?: string; // one line about the app
  logo?: ReactNode;
  connected: boolean;
  attention?: string; // why a connected app needs the user (sign-in expired…)
  category?: string;
  action?: string; // label of the right-hand button when it isn't Connect / View
};

const FEATURED = 3;
const PER_GROUP = 5;
const GROUPS = 8;
const PAGE = 60;

export function categoryName(slug: string) {
  const words = slug.replace(/[-_]+/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function Chevron({ back = false }: { back?: boolean }) {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden>
      <path d={back ? "m14.5 5-7 7 7 7" : "m9.5 5 7 7-7 7"} stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export function BackButton({ onClick, label }: { onClick: () => void; label: string }) {
  return (
    <button type="button" className={s.back} onClick={onClick} aria-label={label}>
      <Chevron back />
    </button>
  );
}

export function Directory({
  own,
  apps,
  loading,
  busy,
  onOpen,
  onConnect,
}: {
  /** The user's own systems and Lumio's built-in options. */
  own: Entry[];
  /** The app catalog, most popular first. */
  apps: Entry[];
  loading: boolean;
  busy: string;
  onOpen: (key: string) => void;
  onConnect: (key: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [tab, setTab] = useState<"available" | "connected">("available");
  const [category, setCategory] = useState("");
  const [shown, setShown] = useState(PAGE);

  const connected = useMemo(() => [...own, ...apps].filter((e) => e.connected || e.attention).sort((a, b) => Number(Boolean(b.attention)) - Number(Boolean(a.attention))), [own, apps]);
  const free = useMemo(() => apps.filter((e) => !e.connected && !e.attention), [apps]);
  const setup = useMemo(() => own.filter((e) => !e.connected && !e.attention), [own]);
  const groups = useMemo(() => {
    const map = new Map<string, Entry[]>();
    for (const e of free) {
      const c = e.category || "";
      if (!c) continue;
      const rows = map.get(c);
      if (rows) rows.push(e);
      else map.set(c, [e]);
    }
    return [...map.entries()];
  }, [free]);

  const q = query.trim().toLowerCase();
  const found = useMemo(() => {
    if (!q) return [];
    const rank = (e: Entry) => (e.title.toLowerCase().startsWith(q) ? 0 : e.title.toLowerCase().includes(q) ? 1 : `${e.note || ""} ${e.category || ""}`.toLowerCase().includes(q) ? 2 : 3);
    return [...own, ...apps]
      .map((e) => ({ e, r: rank(e) }))
      .filter((x) => x.r < 3)
      .sort((a, b) => a.r - b.r)
      .map((x) => x.e);
  }, [q, own, apps]);

  const list = (rows: Entry[], notes = false) => (
    <ul className={s.list}>
      {rows.map((e) => (
        <Row key={e.key} e={e} note={notes} busy={busy === e.key} onOpen={onOpen} onConnect={onConnect} />
      ))}
    </ul>
  );
  const paged = (rows: Entry[]) => (
    <>
      {list(rows.slice(0, shown), true)}
      {rows.length > shown ? (
        <button type="button" className="btn secondary" onClick={() => setShown((n) => n + PAGE)}>
          Show more
        </button>
      ) : null}
    </>
  );

  if (category) {
    return (
      <div className={s.page}>
        <div className={s.top}>
          <BackButton onClick={() => setCategory("")} label="Back to all connectors" />
          <h1 className={s.title}>{categoryName(category)}</h1>
        </div>
        {paged(free.filter((e) => e.category === category))}
      </div>
    );
  }

  return (
    <>
      <label className={s.search}>
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden>
          <circle cx="11" cy="11" r="6.5" stroke="currentColor" strokeWidth="1.8" />
          <path d="m16 16 4 4" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
        </svg>
        <input
          type="search"
          placeholder="Search"
          aria-label="Search connectors"
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            setShown(PAGE);
          }}
        />
      </label>
      {q ? (
        found.length ? paged(found) : <p className={s.empty}>{loading ? "Loading apps…" : `Nothing matches “${query.trim()}”. You can add any MCP server under “Your own systems”.`}</p>
      ) : (
        <>
          <div className={s.tabs} role="tablist" aria-label="Connectors">
            <button type="button" role="tab" aria-selected={tab === "available"} onClick={() => setTab("available")}>
              Available
            </button>
            <button type="button" role="tab" aria-selected={tab === "connected"} onClick={() => setTab("connected")}>
              Connected{connected.length ? <span>{connected.length}</span> : null}
            </button>
          </div>
          {tab === "connected" ? (
            connected.length ? list(connected, true) : <p className={s.empty}>{loading ? "Loading…" : "Nothing connected yet. Pick an app under Available."}</p>
          ) : (
            <>
              {free.length ? (
                <section className={s.group}>
                  <div className={s.head}>
                    <h2>Featured</h2>
                  </div>
                  <div className={s.cards}>
                    {free.slice(0, FEATURED).map((e) => (
                      <button key={e.key} type="button" className={s.card} onClick={() => onOpen(e.key)}>
                        <span className={`${s.logo} ${s.big}`}>{e.logo || e.title.slice(0, 1).toUpperCase()}</span>
                        <strong>{e.title}</strong>
                        {e.note ? <small>{e.note}</small> : null}
                      </button>
                    ))}
                  </div>
                </section>
              ) : loading ? (
                <p className={s.empty}>Loading apps…</p>
              ) : null}
              {setup.length ? (
                <section className={s.group}>
                  <div className={s.head}>
                    <h2>Your own systems</h2>
                  </div>
                  {list(setup, true)}
                </section>
              ) : null}
              {groups.slice(0, GROUPS).map(([c, rows]) => (
                <section key={c} className={s.group}>
                  <div className={s.head}>
                    <h2>{categoryName(c)}</h2>
                    {rows.length > PER_GROUP ? (
                      <button
                        type="button"
                        className={s.more}
                        aria-label={`See all ${categoryName(c)}`}
                        onClick={() => {
                          setShown(PAGE);
                          setCategory(c);
                        }}
                      >
                        See all <Chevron />
                      </button>
                    ) : null}
                  </div>
                  {list(rows.slice(0, PER_GROUP))}
                </section>
              ))}
              {groups.length > GROUPS ? (
                <section className={s.group}>
                  <div className={s.head}>
                    <h2>More categories</h2>
                  </div>
                  <div className={s.chips}>
                    {groups.slice(GROUPS).map(([c]) => (
                      <button
                        key={c}
                        type="button"
                        onClick={() => {
                          setShown(PAGE);
                          setCategory(c);
                        }}
                      >
                        {categoryName(c)}
                      </button>
                    ))}
                  </div>
                </section>
              ) : null}
            </>
          )}
        </>
      )}
    </>
  );
}

function Row({ e, note, busy, onOpen, onConnect }: { e: Entry; note: boolean; busy: boolean; onOpen: (key: string) => void; onConnect: (key: string) => void }) {
  const on = e.connected || Boolean(e.attention);
  const sub = e.attention || (note ? e.note : "");
  return (
    <li className={s.row}>
      <button type="button" className={s.open} onClick={() => onOpen(e.key)}>
        <span className={s.logo} aria-hidden>
          {e.logo || e.title.slice(0, 1).toUpperCase()}
        </span>
        <span className={s.copy}>
          <span>{e.title}</span>
          {sub ? <small className={e.attention ? s.warn : undefined}>{sub}</small> : null}
        </span>
      </button>
      <button type="button" className={s.act} disabled={busy} aria-label={`${on ? "View" : e.action || "Connect"} ${e.title}`} onClick={() => (on ? onOpen(e.key) : onConnect(e.key))}>
        {busy ? "Opening…" : on ? "View" : e.action || "Connect"}
      </button>
    </li>
  );
}
