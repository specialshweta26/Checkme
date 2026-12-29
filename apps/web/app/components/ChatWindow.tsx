"use client";

import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { relativeTime, type ChatSessionRow } from "../lib";
import { IconPlus } from "./ProfileIcons";

/**
 * "New chat" and "Past chats" for the open window: the Chat page, one agent or one group (docs/CHAT.md). The list only
 * holds that window's chats. A popover under the button on computers, a sheet on phones.
 */
export function ChatWindowActions({
  name,
  chats,
  activeId,
  onNew,
  onOpen,
  onDelete,
  className = "",
}: {
  name: string;
  chats: ChatSessionRow[];
  activeId?: string | null;
  onNew: () => void;
  onOpen: (id: string) => void;
  onDelete: (id: string) => void;
  className?: string;
}) {
  const [at, setAt] = useState<{ top: number; right: number } | null>(null);
  const [sheet, setSheet] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const open = at !== null;

  function toggle() {
    const box = button.current?.getBoundingClientRect();
    if (open || !box) return setAt(null);
    setSheet(window.innerWidth <= 860);
    setAt({ top: box.bottom + 6, right: Math.max(8, window.innerWidth - box.right) });
  }

  useEffect(() => {
    if (!open) return;
    panel.current?.focus();
    const away = (e: Event) => {
      const t = e.target as Node;
      if (!panel.current?.contains(t) && !button.current?.contains(t)) setAt(null);
    };
    const key = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      setAt(null);
      button.current?.focus();
    };
    const close = () => setAt(null);
    document.addEventListener("pointerdown", away, true);
    document.addEventListener("keydown", key);
    window.addEventListener("resize", close);
    return () => {
      document.removeEventListener("pointerdown", away, true);
      document.removeEventListener("keydown", key);
      window.removeEventListener("resize", close);
    };
  }, [open]);

  return (
    <div className={`chat-window-actions ${className}`}>
      <button type="button" className="chat-window-btn" onClick={() => { setAt(null); onNew(); }}>
        <IconPlus size={16} /> New chat
      </button>
      <button ref={button} type="button" className={`chat-window-btn${open ? " on" : ""}`} aria-haspopup="dialog" aria-expanded={open} onClick={toggle}>
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
          <path d="M4 5v4h4M4.6 9A8 8 0 1 1 4 12.5M12 8v4.5l3 1.8" />
        </svg>
        Past chats
      </button>
      {open
        ? createPortal(
            <>
              {sheet ? <div className="select-scrim" onClick={() => setAt(null)} /> : null}
              <div
                ref={panel}
                role="dialog"
                tabIndex={-1}
                aria-label={`Past chats in ${name}`}
                className={`select-menu past-chats${sheet ? " select-sheet" : ""}`}
                style={sheet ? undefined : at || undefined}
              >
                <div className={sheet ? "select-sheet-title" : "past-chats-title"}>Past chats · {name}</div>
                <div className="past-chats-list">
                  {chats.length === 0 ? <p className="muted past-chats-none">No chats here yet. What you send starts one.</p> : null}
                  {chats.map((s) => (
                    <div key={s.id} className={`convo${activeId === s.id ? " on" : ""}`}>
                      <button type="button" className="convo-open" aria-current={activeId === s.id ? "true" : undefined} onClick={() => { setAt(null); onOpen(s.id); }}>
                        <div className="convo-title">{s.title || "Untitled"}</div>
                        <div className="convo-meta">{relativeTime(s.updated_at)}</div>
                      </button>
                      <button type="button" className="convo-x" aria-label={`Delete “${s.title || "Untitled"}”`} title="Delete chat" onClick={() => onDelete(s.id)}>
                        ×
                      </button>
                    </div>
                  ))}
                </div>
              </div>
            </>,
            document.body,
          )
        : null}
    </div>
  );
}
