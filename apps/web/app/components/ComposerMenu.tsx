"use client";

import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { isLumioDesktop, listConnectorSummaries, recentFiles, relativeTime, reuseFile, type ConnectorSummary, type RecentFile, type UploadedFile } from "../lib";
import { ReplyStyle } from "./ReplyStyle";
import css from "./ComposerMenu.module.css";

// The + in the message box (docs/COMPOSER.md): things to add, and what this one message should do. What is picked shows
// as a chip above the text and is sent with the message (apps/api/app/chat/picks.py). A sheet on phones.

export type Pick = { tool?: "search" | "research" | "image" | "report" | "slides"; app?: string; appName?: string; think?: boolean };

const TOOLS = {
  search: { name: "Web search", detail: "Current news and facts", ask: "What should I look up?", color: "#3b9eff", icon: <><circle cx="12" cy="12" r="8.5" /><path d="M3.5 12h17M12 3.5c5 5.2 5 11.8 0 17M12 3.5c-5 5.2-5 11.8 0 17" /></> },
  research: { name: "Deep research", detail: "A detailed report with sources", ask: "What should I research?", color: "#8b7cff", icon: <><circle cx="10.5" cy="10.5" r="6.5" /><path d="m15.5 15.5 5 5M8 10.5h5M10.5 8v5" /></> },
  image: { name: "Create image", detail: "Describe a picture", ask: "Describe the image…", color: "#f59e0b", icon: <><rect x="3.5" y="4.5" width="17" height="15" rx="3" /><circle cx="9" cy="10" r="1.7" /><path d="m4 17 5-4 3.5 2.8L16 12l4.5 4.5" /></> },
  report: { name: "Business report", detail: "Charts, insights, risks and actions", ask: "What should the report cover?", color: "#12a594", icon: <><path d="M6 3.5h8.5L19 8v12.5H6z" /><path d="M14 3.5V8.5h5M9.5 17v-3M12.5 17v-5.5M15.5 17v-2" /></> },
  slides: { name: "Slide deck", detail: "Ready to present, editable in PowerPoint", ask: "What is the presentation about?", color: "#e2683c", icon: <><rect x="3.5" y="4.5" width="17" height="11.5" rx="2" /><path d="M12 16v4M8.5 20h7M8 12.5l2.5-3 2 2L16 8" /></> },
} as const;
const THINK = { name: "Think longer", detail: "More reasoning for hard questions", color: "#ec6ea8", icon: <path d="M12 5.5A3 3 0 0 0 6.5 7 3.3 3.3 0 0 0 5 12.5 3.3 3.3 0 0 0 7.5 18 2.9 2.9 0 0 0 12 18.5m0-13A3 3 0 0 1 17.5 7 3.3 3.3 0 0 1 19 12.5 3.3 3.3 0 0 1 16.5 18a2.9 2.9 0 0 1-4.5.5m0-13v13" /> };
const APPS = <><path d="M9 3.5V8M15 3.5V8M6.5 8h11v3.5a5.5 5.5 0 0 1-11 0zM12 17v3.5" /></>;

export function hint(pick: Pick): string {
  return pick.tool ? TOOLS[pick.tool].ask : pick.app ? `Ask with ${pick.appName || pick.app}…` : "";
}

function Glyph({ children, color }: { children: ReactNode; color?: string }) {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke={color || "currentColor"} strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden>{children}</svg>
  );
}

/** What is picked for a message. With ``onChange`` each chip can be removed. */
export function PickChips({ pick, onChange }: { pick: Pick; onChange?: (next: Pick) => void }) {
  const chips = [
    pick.tool && TOOLS[pick.tool] ? { key: "tool", ...TOOLS[pick.tool] } : null,
    pick.app ? { key: "app", name: pick.appName || pick.app, color: undefined, icon: APPS } : null,
    pick.think ? { key: "think", ...THINK } : null,
  ].filter((c) => c !== null);
  if (!chips.length) return null;
  const row = chips.map((c) => (
    <span className={css.chip} key={c.key}>
      <Glyph color={c.color}>{c.icon}</Glyph>
      <span>{c.name}</span>
      {onChange ? (
        <button
          type="button"
          aria-label={`Remove ${c.name}`}
          onClick={() => {
            const next = { ...pick };
            if (c.key === "tool") delete next.tool;
            else if (c.key === "think") delete next.think;
            else {
              delete next.app;
              delete next.appName;
            }
            onChange(next);
          }}
        >
          ×
        </button>
      ) : null}
    </span>
  ));
  return onChange ? <>{row}</> : <div className={css.sent}>{row}</div>;
}

/** One picture of a screen, window or tab the user chooses in the browser's own dialog. Null when they cancel. */
async function captureScreen(): Promise<File | null> {
  let stream: MediaStream;
  try {
    stream = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false });
  } catch (e) {
    if ((e as Error).name === "NotAllowedError" || (e as Error).name === "AbortError") return null;
    throw e;
  }
  try {
    const video = document.createElement("video");
    video.muted = true;
    video.srcObject = stream;
    await video.play();
    await new Promise((r) => window.setTimeout(r, 350)); // the browser's dialog has to leave the screen first
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    canvas.getContext("2d")!.drawImage(video, 0, 0);
    const blob = await new Promise<Blob | null>((r) => canvas.toBlob(r, "image/png"));
    if (!blob) throw new Error("empty");
    return new File([blob], `Screenshot ${new Date().toLocaleString().replace(/[/:,]+/g, "-")}.png`, { type: "image/png" });
  } finally {
    stream.getTracks().forEach((t) => t.stop());
  }
}

export function ComposerMenu({
  pick,
  onPick,
  tools,
  onUpload,
  onFiles,
  onAttach,
  onError,
}: {
  pick: Pick;
  onPick: (next: Pick) => void;
  tools: boolean; // not in a group chat: its agents share the work out themselves
  onUpload: () => void;
  onFiles: (files: File[]) => void;
  onAttach: (file: UploadedFile) => void;
  onError: (message: string) => void;
}) {
  const [view, setView] = useState<"" | "main" | "library" | "apps">("");
  const [pos, setPos] = useState<{ left: number; bottom: number; maxHeight: number } | null>(null);
  const [canCapture, setCanCapture] = useState(false);
  const trigger = useRef<HTMLButtonElement | null>(null);
  const panel = useRef<HTMLDivElement | null>(null);
  const open = view !== "";

  useEffect(() => setCanCapture(!isLumioDesktop() && !!navigator.mediaDevices?.getDisplayMedia && window.matchMedia("(pointer: fine)").matches), []);

  function place() {
    const box = trigger.current?.getBoundingClientRect();
    if (!box) return;
    setPos(window.innerWidth < 640 ? null : { left: Math.max(8, box.left - 8), bottom: window.innerHeight - box.top + 12, maxHeight: Math.min(560, box.top - 24) });
  }

  function close(refocus = true) {
    setView("");
    if (refocus) trigger.current?.focus();
  }

  useLayoutEffect(() => {
    if (open) panel.current?.querySelector<HTMLElement>("input, [data-item]")?.focus({ preventScroll: true });
  }, [view, open]);

  useEffect(() => {
    if (!open) return;
    const away = (e: Event) => {
      const t = e.target as Node;
      if (!panel.current?.contains(t) && !trigger.current?.contains(t)) close(false);
    };
    document.addEventListener("pointerdown", away, true);
    window.addEventListener("resize", place);
    return () => {
      document.removeEventListener("pointerdown", away, true);
      window.removeEventListener("resize", place);
    };
  }, [open]);

  function onKey(e: React.KeyboardEvent) {
    if (e.key === "Escape") {
      e.preventDefault();
      return view === "main" ? close() : setView("main");
    }
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    const items = Array.from(panel.current?.querySelectorAll<HTMLElement>("[data-item]") || []);
    if (!items.length) return;
    e.preventDefault();
    const at = items.indexOf(document.activeElement as HTMLElement);
    items[(at + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length].focus();
  }

  async function screenshot() {
    close(false);
    try {
      const shot = await captureScreen();
      if (shot) onFiles([shot]);
    } catch {
      onError("Couldn't take the screenshot. You can paste one into the message box instead.");
    }
  }

  const choose = (next: Pick) => {
    close(false);
    onPick(next);
  };

  const menu = open ? (
    <>
      {pos ? null : <div className="select-scrim" />}
      <div ref={panel} className={`${css.panel} ${pos ? "" : css.sheet}`} style={pos || undefined} role="dialog" aria-label={view === "main" ? "Add to your message" : view === "library" ? "Your files" : "Connected apps"} onKeyDown={onKey}>
        {view === "main" ? (
          <>
            <Row icon={<path d="M16 7v8.5a4 4 0 0 1-8 0V7.8A2.8 2.8 0 0 1 13.6 7v7.2" />} name="Photos and files" detail="Or paste and drop them here" onClick={() => { close(false); onUpload(); }} />
            {canCapture ? <Row icon={<><path d="M4 8.5V6a2 2 0 0 1 2-2h2.5M15.5 4H18a2 2 0 0 1 2 2v2.5M20 15.5V18a2 2 0 0 1-2 2h-2.5M8.5 20H6a2 2 0 0 1-2-2v-2.5" /><circle cx="12" cy="12" r="3" /></>} name="Take a screenshot" detail="Of a tab, window or screen" onClick={() => void screenshot()} /> : null}
            <Row icon={<><path d="M8 7V5.5A1.5 1.5 0 0 1 9.5 4H18a2 2 0 0 1 2 2v8.5a1.5 1.5 0 0 1-1.5 1.5H17" /><rect x="4" y="8" width="12" height="12" rx="2" /></>} name="Add from library" detail="Files from your chats" more onClick={() => setView("library")} />
            {tools ? (
              <>
                <Row icon={APPS} name="Use a connected app" detail="Mail, calendar, data and more" more on={!!pick.app} onClick={() => setView("apps")} />
                <hr />
                {(Object.keys(TOOLS) as (keyof typeof TOOLS)[]).map((id) => (
                  <Row key={id} icon={TOOLS[id].icon} color={TOOLS[id].color} name={TOOLS[id].name} detail={TOOLS[id].detail} on={pick.tool === id} onClick={() => choose(pick.tool === id ? { ...pick, tool: undefined } : { ...pick, tool: id })} />
                ))}
                <Row icon={THINK.icon} color={THINK.color} name={THINK.name} detail={THINK.detail} on={!!pick.think} onClick={() => choose({ ...pick, think: pick.think ? undefined : true })} />
              </>
            ) : null}
            <hr />
            <ReplyStyle />
          </>
        ) : view === "library" ? (
          <Library onBack={() => setView("main")} onAttach={(f) => { close(false); onAttach(f); }} />
        ) : (
          <Apps chosen={pick.app} onBack={() => setView("main")} onChoose={(c) => choose({ ...pick, app: c.slug, appName: c.name })} />
        )}
      </div>
    </>
  ) : null;

  return (
    <>
      <button
        ref={trigger}
        type="button"
        className={`attach-icon ${css.plus}`}
        aria-label="Add files and tools"
        title="Add files and tools"
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => {
          place();
          setView(open ? "" : "main");
        }}
      >
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" aria-hidden><path d="M12 5v14M5 12h14" stroke="currentColor" strokeWidth="2" strokeLinecap="round" /></svg>
      </button>
      {menu ? createPortal(menu, document.body) : null}
    </>
  );
}

function Row({ icon, color, name, detail, on, more, disabled, onClick }: { icon: ReactNode; color?: string; name: string; detail?: string; on?: boolean; more?: boolean; disabled?: boolean; onClick: () => void }) {
  return (
    <button type="button" data-item className={css.row} aria-pressed={on} disabled={disabled} onClick={onClick}>
      <Glyph color={color}>{icon}</Glyph>
      <span className={css.text}><span>{name}</span>{detail ? <small>{detail}</small> : null}</span>
      {on ? <Glyph><path d="m5 12.5 4.5 4.5L19 7" /></Glyph> : more ? <Glyph><path d="m9.5 6 6 6-6 6" /></Glyph> : null}
    </button>
  );
}

function Head({ title, onBack }: { title: string; onBack: () => void }) {
  return (
    <div className={css.head}>
      <button type="button" aria-label="Back" onClick={onBack}><Glyph><path d="M14.5 6 8.5 12l6 6" /></Glyph></button>
      <strong>{title}</strong>
    </div>
  );
}

function Library({ onBack, onAttach }: { onBack: () => void; onAttach: (file: UploadedFile) => void }) {
  const [q, setQ] = useState("");
  const [files, setFiles] = useState<RecentFile[] | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    const timer = window.setTimeout(() => {
      recentFiles(q)
        .then((rows) => live && (setFiles(rows), setError("")))
        .catch((e) => live && setError(e.message));
    }, q ? 250 : 0);
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [q]);

  async function add(file: RecentFile) {
    setBusy(file.key);
    setError("");
    try {
      onAttach(await reuseFile(file));
    } catch (e: any) {
      setError(e.message);
      setBusy("");
    }
  }

  return (
    <>
      <Head title="Your files" onBack={onBack} />
      <input className={css.search} type="search" placeholder="Search files" aria-label="Search files" value={q} onChange={(e) => setQ(e.target.value)} />
      {error ? <p className={css.note} role="alert">{error}</p> : null}
      {(files || []).map((f) => (
        <Row key={f.key} icon={<><path d="M13.5 3.5H7A1.5 1.5 0 0 0 5.5 5v14A1.5 1.5 0 0 0 7 20.5h10a1.5 1.5 0 0 0 1.5-1.5V8.5z" /><path d="M13.5 3.5v5h5" /></>} name={f.filename} detail={busy === f.key ? "Adding…" : `${f.mine ? "You added this" : "Made by an agent"} · ${relativeTime(f.at)}`} disabled={!!busy} onClick={() => void add(f)} />
      ))}
      {!files && !error ? <p className={css.note}>Loading…</p> : null}
      {files && !files.length ? <p className={css.note}>{q ? "No file has that name." : "Files you attach and files your agents make show up here."}</p> : null}
    </>
  );
}

function Apps({ chosen, onBack, onChoose }: { chosen?: string; onBack: () => void; onChoose: (c: ConnectorSummary) => void }) {
  const [apps, setApps] = useState<ConnectorSummary[] | null>(null);
  useEffect(() => {
    let live = true;
    listConnectorSummaries().then((rows) => live && setApps(rows.filter((c) => c.enabled)));
    return () => {
      live = false;
    };
  }, []);
  return (
    <>
      <Head title="Connected apps" onBack={onBack} />
      {(apps || []).map((c) => <Row key={c.id} icon={APPS} name={c.name} on={chosen === c.slug} onClick={() => onChoose(c)} />)}
      {!apps ? <p className={css.note}>Loading…</p> : null}
      {apps && !apps.length ? <p className={css.note}>Nothing is connected yet.</p> : null}
      <Row icon={<path d="M12 5v14M5 12h14" />} name="Connect an app" onClick={() => window.location.assign("/connectors")} />
    </>
  );
}
