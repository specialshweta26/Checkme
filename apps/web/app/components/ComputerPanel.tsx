"use client";

import { useEffect, useRef, useState, type MouseEvent } from "react";
import { getSkill, isLumioDesktop, rewriteSkill, teachingStatus, uploadNarration, type AgentSkill, type TeachStart } from "../lib";
import { useNarration } from "./useNarration";

export type ComputerSession = {
  live?: boolean;
  url?: string;
  title?: string;
  preview_url?: string;
  download_url?: string;
  handoff?: boolean;
  handoff_reason?: string;
};

export function isScreenAttachment(row: any): boolean {
  if (!row) return false;
  const name = String(row.filename || "").toLowerCase();
  return row.kind === "screen" || name === "page.png" || /^page\.(png|jpe?g|webp)$/i.test(name);
}

export function chatAttachments(items: any[] | undefined | null) {
  return (items || []).filter((row) => !isScreenAttachment(row));
}

function useCredentialedImage(src: string | undefined) {
  const [url, setUrl] = useState("");
  useEffect(() => {
    if (!src) {
      setUrl("");
      return;
    }
    if (/^https?:\/\//i.test(src) && !src.startsWith(window.location.origin)) {
      setUrl(src);
      return;
    }
    const ac = new AbortController();
    let objectUrl = "";
    (async () => {
      const res = await fetch(src, { credentials: "include", cache: "no-store", signal: ac.signal });
      if (!res.ok) throw new Error("preview failed");
      const blob = await res.blob();
      if (!blob.type.startsWith("image/")) throw new Error("not an image");
      objectUrl = URL.createObjectURL(blob);
      if (!ac.signal.aborted) setUrl(objectUrl);
    })().catch(() => undefined);
    return () => {
      ac.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [src]);
  return url;
}

// Matches the API's boot timeout (routes.BOOT_TIMEOUT).
const BOOT_TIMEOUT_S = 90;

function useLiveScreen(active: boolean) {
  const [url, setUrl] = useState("");
  const [error, setError] = useState("");
  const held = useRef("");
  useEffect(() => {
    if (!active) return;
    const ac = new AbortController();
    let timer = 0;
    const tick = async () => {
      const request = new AbortController();
      const abortRequest = () => request.abort();
      const timeout = window.setTimeout(() => request.abort(), 12000);
      ac.signal.addEventListener("abort", abortRequest, { once: true });
      try {
        const res = await fetch("/api/connectors/computer/screen", {
          credentials: "include",
          cache: "no-store",
          signal: request.signal,
        });
        if (!res.ok) {
          const body = await res.json().catch(() => ({}));
          throw new Error(body?.detail || `Screen capture failed (${res.status})`);
        }
        const blob = await res.blob();
        if (blob.size < 32) throw new Error("empty screen frame");
        const head = new Uint8Array(await blob.slice(0, 8).arrayBuffer());
        const png = head[0] === 0x89 && head[1] === 0x50 && head[2] === 0x4e && head[3] === 0x47;
        const jpeg = head[0] === 0xff && head[1] === 0xd8;
        const kind = blob.type || res.headers.get("content-type") || "";
        if (!png && !jpeg && !kind.startsWith("image/")) throw new Error("invalid screen frame");
        if (ac.signal.aborted) return;
        const objectUrl = URL.createObjectURL(blob);
        const previous = held.current;
        held.current = objectUrl;
        setUrl(objectUrl);
        setError("");
        if (previous) URL.revokeObjectURL(previous);
      } catch (err: any) {
        if (!ac.signal.aborted) setError(err?.message || "Waiting for a live screen frame");
      } finally {
        ac.signal.removeEventListener("abort", abortRequest);
        window.clearTimeout(timeout);
        if (!ac.signal.aborted) timer = window.setTimeout(tick, 1200);
      }
    };
    void tick();
    return () => {
      ac.abort();
      window.clearTimeout(timer);
    };
  }, [active]);
  useEffect(
    () => () => {
      if (held.current) URL.revokeObjectURL(held.current);
    },
    [],
  );
  return { url, error };
}

function useComputerTask(active: boolean) {
  const [task, setTask] = useState<{ status: string; front: string; active: string; steps: { action: string; target?: string; status: string }[] }>({
    status: "idle",
    front: "",
    active: "",
    steps: [],
  });
  useEffect(() => {
    if (!active) return;
    let stop = false;
    const tick = async () => {
      try {
        const res = await fetch("/api/desktop/computer-task", { credentials: "include", cache: "no-store" });
        if (!res.ok || stop) return;
        const data = await res.json();
        if (!stop && data && typeof data === "object") setTask(data);
      } catch {
        /* the panel still shows the screen */
      }
    };
    void tick();
    const timer = window.setInterval(tick, 2000);
    return () => {
      stop = true;
      window.clearInterval(timer);
    };
  }, [active]);
  return task;
}

export function computerFromMeta(meta: any): ComputerSession | null {
  const given = meta?.computer && typeof meta.computer === "object" ? meta.computer : {};
  const views = Array.isArray(meta?.browser) ? meta.browser : [];
  const shot = views.find((row: any) => row?.preview_url || row?.url) || {};
  const used = Array.isArray(meta?.used_tools) ? meta.used_tools.join(" ") : "";
  const browsed = /browser_|browse_|computer_observe|computer_act|handoff/.test(used);
  const atts = Array.isArray(meta?.attachments) ? meta.attachments : [];
  const att = atts.find(isScreenAttachment) || atts.find((row: any) => row?.preview_url && (row.kind === "image" || /\.(png|jpe?g|webp)$/i.test(row.filename || "")));
  const url = String(given.url || shot.url || "");
  const preview = String(given.preview_url || shot.preview_url || att?.preview_url || "");
  const download = String(given.download_url || shot.download_url || att?.download_url || "");
  const live = Boolean(given.live || given.handoff || preview || url || browsed);
  if (!live) return null;
  return {
    live,
    url,
    title: String(given.title || shot.title || ""),
    preview_url: preview,
    download_url: download,
    handoff: Boolean(given.handoff),
    handoff_reason: String(given.handoff_reason || ""),
  };
}

function mapClick(e: MouseEvent<HTMLImageElement>, img: HTMLImageElement) {
  const rect = img.getBoundingClientRect();
  const nw = img.naturalWidth || 1280;
  const nh = img.naturalHeight || 800;
  const scale = Math.min(rect.width / nw, rect.height / nh);
  const dw = nw * scale;
  const dh = nh * scale;
  const ox = rect.left + (rect.width - dw) / 2;
  const oy = rect.top + (rect.height - dh) / 2;
  const x = Math.round(((e.clientX - ox) / dw) * nw);
  const y = Math.round(((e.clientY - oy) / dh) * nh);
  return { x: Math.max(0, Math.min(nw - 1, x)), y: Math.max(0, Math.min(nh - 1, y)) };
}

async function sendControl(payload: Record<string, unknown>) {
  const res = await fetch("/api/connectors/computer/control", {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text.slice(0, 180) || "Control failed");
  }
}

async function sendInput(payload: { text?: string; key?: string }) {
  const res = await fetch("/api/connectors/computer/input", {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = (await res.json().catch(() => ({}))) as { detail?: string; error?: string };
  if (!res.ok || data.error) throw new Error(String(data.detail || data.error || `Typing failed (${res.status})`).slice(0, 180));
}

const QUICK_KEYS: Array<{ label: string; key: string; title: string }> = [
  { label: "Enter", key: "Enter", title: "Press Enter" },
  { label: "Tab", key: "Tab", title: "Press Tab" },
  { label: "⌫", key: "Backspace", title: "Backspace" },
  { label: "Esc", key: "Escape", title: "Escape" },
  { label: "←", key: "Left", title: "Left arrow" },
  { label: "↑", key: "Up", title: "Up arrow" },
  { label: "↓", key: "Down", title: "Down arrow" },
  { label: "→", key: "Right", title: "Right arrow" },
  { label: "Ctrl+A", key: "ctrl+a", title: "Select all (Ctrl/Cmd+A)" },
  { label: "Ctrl+C", key: "ctrl+c", title: "Copy (Ctrl/Cmd+C)" },
  { label: "Ctrl+V", key: "ctrl+v", title: "Paste the desktop clipboard (Ctrl/Cmd+V)" },
];

/** Phones cannot raise the keyboard inside the noVNC iframe, so text and keys go through the API instead.
 *  Never autofocuses, so desktop typing straight into the iframe keeps working. */
export function ComputerInputBar({ onError }: { onError?: (message: string) => void }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const run = async (payload: { text?: string; key?: string }) => {
    setBusy(true);
    setError("");
    try {
      await sendInput(payload);
      return true;
    } catch (exc) {
      const message = exc instanceof Error ? exc.message : String(exc);
      setError(message);
      onError?.(message);
      return false;
    } finally {
      setBusy(false);
    }
  };
  const submit = async (e?: { preventDefault: () => void }) => {
    e?.preventDefault();
    if (!text || busy) return;
    if (await run({ text })) setText("");
  };
  return (
    <form
      className="screen-input-bar"
      onSubmit={(e) => void submit(e)}
      style={{
        position: "sticky",
        bottom: 0,
        zIndex: 2,
        display: "flex",
        flexDirection: "column",
        gap: 6,
        padding: "8px 8px calc(8px + env(safe-area-inset-bottom))",
        background: "var(--panel, #fff)",
        borderTop: "1px solid var(--line, rgba(0,0,0,0.1))",
      }}
    >
      <div style={{ display: "flex", gap: 6 }}>
        <input
          type="text"
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="Type on the computer…"
          aria-label="Type on the computer"
          enterKeyHint="send"
          autoCapitalize="off"
          autoCorrect="off"
          autoComplete="off"
          spellCheck={false}
          maxLength={2000}
          style={{ flex: 1, minWidth: 0, fontSize: 16, padding: "8px 10px", borderRadius: 8, border: "1px solid var(--line, #ccc)" }}
        />
        <button type="submit" className="btn" disabled={busy || !text} aria-label="Send text to the computer">
          Send
        </button>
      </div>
      <div style={{ display: "flex", gap: 4, overflowX: "auto", WebkitOverflowScrolling: "touch" }}>
        {QUICK_KEYS.map((k) => (
          <button
            key={k.key}
            type="button"
            className="screen-control-btn"
            title={k.title}
            aria-label={k.title}
            disabled={busy}
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => void run({ key: k.key })}
            style={{ flex: "0 0 auto" }}
          >
            {k.label}
          </button>
        ))}
      </div>
      {error ? <p className="screen-notice" role="alert">{error}</p> : null}
    </form>
  );
}

export function ComputerIcon() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" aria-hidden>
      <rect x="3.5" y="4.5" width="17" height="12" rx="2" stroke="currentColor" strokeWidth="1.8" />
      <path d="M8 20h8M12 16.5V20" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
    </svg>
  );
}

export function ScreenRail({
  session,
  watching = false,
  autoBoot = false,
  controlling = false,
  agentName = "Chief",
  status = "",
  teaching = false,
  docked = false,
  paused = false,
  onDock,
  onTakeControl,
  onRelease,
  onTeachStart,
  onTeachStop,
  onClose,
}: {
  session?: ComputerSession | null;
  watching?: boolean;
  autoBoot?: boolean;
  controlling?: boolean;
  agentName?: string;
  status?: string;
  teaching?: boolean;
  /** Beside the chat instead of over it (wide windows). */
  docked?: boolean;
  /** The agent stopped here and waits for the user's yes. */
  paused?: boolean;
  onDock?: () => void;
  onTakeControl?: () => void;
  onRelease?: () => void;
  onTeachStart?: (page?: { url?: string; title?: string }) => Promise<TeachStart | void>;
  onTeachStop?: (name: string) => Promise<{ id?: string | null; name?: string; writing?: boolean; narrated?: boolean } | void>;
  onClose?: () => void;
}) {
  const still = useCredentialedImage(session?.preview_url || session?.download_url);
  const [machine, setMachine] = useState<"stopped" | "booting" | "running" | "suspended">("stopped");
  const [pageUrl, setPageUrl] = useState(session?.url || "");
  const [pageTitle, setPageTitle] = useState(session?.title || "");
  const [screenAgent, setScreenAgent] = useState("");
  // E2B desktops expose a live noVNC stream (view-only URL + a control URL). Daytona has none: poll PNG frames.
  const [stream, setStream] = useState<{ view: string; control: string }>({ view: "", control: "" });
  // "" until the first status reply; "e2b" streams over noVNC and never serves PNG frames.
  const [provider, setProvider] = useState("");
  const [bootError, setBootError] = useState("");
  const [bootStarted, setBootStarted] = useState(0);
  const [now, setNow] = useState(() => Date.now());
  const autoBooted = useRef(false);
  const liveActive = Boolean(watching || controlling || machine === "running");
  // Teaching: E2B records the cloud desktop; the Lumio app records this computer in the background.
  const streaming = Boolean(stream.view) && machine === "running";
  const localDesktop = provider === "local" || isLumioDesktop();
  const recordingMac = teaching && (localDesktop || isLumioDesktop());
  const computerTask = useComputerTask(true);
  async function setComputerTask(op: "pause" | "resume" | "stop") {
    await fetch("/api/desktop/computer-task", {
      method: "POST",
      credentials: "include",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ op }),
    }).catch(() => undefined);
  }
  const interactive = controlling && !recordingMac;
  const framesSupported = provider !== "" && provider !== "e2b" && provider !== "none";
  const liveScreen = useLiveScreen(liveActive && !streaming && framesSupported && !recordingMac);
  const bootSeconds = machine === "booting" && bootStarted ? Math.max(0, Math.round((now - bootStarted) / 1000)) : 0;
  const bootSlow = bootSeconds >= BOOT_TIMEOUT_S;
  // A saved task preview can be stale or blank; only use it before a live session starts.
  const frame = streaming ? "" : liveScreen.url || (!liveActive ? still : "");
  const href = session?.url || pageUrl || "";
  const asleep = machine !== "running" && machine !== "booting" && !watching && !controlling && !frame;
  const previewRef = useRef<HTMLDivElement>(null);
  const typing = useRef("");
  const typeTimer = useRef(0);
  const actionQueue = useRef<Promise<void>>(Promise.resolve());
  const waking = useRef(false);
  const [teachingBusy, setTeachingBusy] = useState(false);
  const [notice, setNotice] = useState("");
  // The skill just taught: polled until its write-up finishes (never blocks the panel).
  const [taught, setTaught] = useState<{ id: string; prefix: string; skill?: AgentSkill | null; gone?: boolean } | null>(null);
  // Teaching clock: when the session started (ms epoch) and how long it may run.
  const [teachStarted, setTeachStarted] = useState(0);
  const [teachLimit, setTeachLimit] = useState(600);
  const [teachNow, setTeachNow] = useState(() => Date.now());
  const autoStopped = useRef(false);
  const narration = useNarration(teachStarted);
  const teachLeft = teaching && teachStarted ? Math.max(0, Math.ceil(teachLimit - (teachNow - teachStarted) / 1000)) : 0;
  useEffect(() => {
    if (!teaching) {
      autoStopped.current = false;
      setTeachStarted(0);
      narration.reset();
      return;
    }
    // Reopened while a session is running (or the parent started it): pick up the server's clock.
    if (!teachStarted) {
      void teachingStatus().then((data) => {
        if (!data?.teaching) return;
        const limit = Number(data.max_seconds) || 600;
        setTeachLimit(limit);
        setTeachStarted((prev) => prev || Date.now() - Number(data.elapsed || 0) * 1000);
      });
    }
    const timer = window.setInterval(() => setTeachNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [teaching]);
  useEffect(() => {
    if (!teaching || !teachStarted || teachingBusy || autoStopped.current) return;
    if (teachLeft === 60) setNotice("One minute of teaching left. It stops and saves automatically.");
    if (teachLeft <= 0) {
      autoStopped.current = true;
      void finishTeaching(true);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [teachLeft, teaching, teachStarted, teachingBusy]);
  useEffect(() => {
    if (controlling) previewRef.current?.focus();
  }, [controlling]);
  useEffect(() => {
    if (session?.url) setPageUrl(session.url);
    if (session?.title) setPageTitle(session.title);
  }, [session?.url, session?.title]);
  useEffect(() => {
    const ac = new AbortController();
    const apply = (data: any) => {
      if (!data?.state) return;
      if (typeof data.provider === "string") setProvider(data.provider);
      if (!waking.current) {
        setMachine(data.state);
        if (data.state === "booting") {
          const since = Date.now() - Number(data.booting_for || 0) * 1000;
          setBootStarted((prev) => prev || since);
        } else {
          setBootStarted(0);
        }
        setBootError(data.state !== "running" && typeof data.error === "string" ? data.error : "");
      }
      applyStream(data);
      if (data.url) setPageUrl(data.url);
      if (data.title) setPageTitle(data.title);
      if (typeof data.screen_agent === "string") setScreenAgent(data.screen_agent);
    };
    const tick = () => {
      fetch("/api/connectors/computer/status", { credentials: "include", signal: ac.signal })
        .then((res) => (res.ok ? res.json() : null))
        .then(apply)
        .catch(() => undefined);
    };
    tick();
    const timer = window.setInterval(tick, 2500);
    return () => {
      ac.abort();
      window.clearInterval(timer);
    };
  }, []);
  useEffect(() => {
    const keep = controlling || teaching || Boolean(session?.handoff) || streaming;
    if (!keep) return;
    const ac = new AbortController();
    const ping = () => {
      fetch("/api/connectors/computer/touch", { method: "POST", credentials: "include", signal: ac.signal })
        .then((res) => (res.ok ? res.json() : null))
        .then((data) => {
          if (data) applyStream(data);
        })
        .catch(() => undefined);
    };
    ping();
    const timer = window.setInterval(ping, 20000);
    return () => {
      ac.abort();
      window.clearInterval(timer);
    };
  }, [controlling, teaching, session?.handoff, streaming]);
  useEffect(() => {
    if (machine !== "booting") return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [machine]);
  useEffect(() => {
    // The agent is using the computer in this turn but no desktop is up yet: boot it once.
    if (!autoBoot) {
      autoBooted.current = false;
      return;
    }
    if (autoBooted.current || controlling) return;
    if (provider !== "e2b" && provider !== "local") return;
    if (machine !== "stopped" && machine !== "suspended") return;
    autoBooted.current = true;
    void wake();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoBoot, provider, machine, controlling, teaching]);
  let host = "";
  try {
    if (href) host = new URL(href).hostname;
  } catch {
    host = session?.title || pageTitle || "";
  }
  if (/chrome-error/i.test(href)) {
    host = "page failed to load";
  } else if (/chromewebdata/i.test(href) || host === "chromewebdata") {
    host = "loading the page…";
  }
  const label = teaching
    ? teachStarted
      ? `recording task · ${clock(teachLeft)} left`
      : "recording task"
    : controlling
      ? "you have control"
      : machine === "booting"
        ? "Starting computer…"
        : watching && machine === "running"
          ? status || "Operating the computer"
          : watching
            ? status || "working"
          : machine === "running"
            ? host || "live"
            : asleep
              ? "suspended"
              : host || status || "idle";

  function applyStream(data: any) {
    const view = typeof data?.stream_url === "string" && data.stream_url.startsWith("https://") ? data.stream_url : "";
    const control = typeof data?.control_url === "string" && data.control_url.startsWith("https://") ? data.control_url : "";
    if (view) setStream((prev) => (prev.view === view && prev.control === control ? prev : { view, control: control || view }));
    else if (data?.state && data.state !== "running") setStream((prev) => (prev.view ? { view: "", control: "" } : prev));
  }

  async function wake() {
    if (waking.current) return false;
    waking.current = true;
    setNotice("");
    setBootError("");
    setMachine("booting");
    setBootStarted(Date.now());
    setNow(Date.now());
    const ac = new AbortController();
    const timer = window.setTimeout(() => ac.abort(), (BOOT_TIMEOUT_S + 5) * 1000);
    try {
      let res: Response;
      try {
        res = await fetch("/api/connectors/computer/boot", { method: "POST", credentials: "include", signal: ac.signal });
      } catch (err: any) {
        if (ac.signal.aborted) throw new Error(`The computer did not start within ${BOOT_TIMEOUT_S} seconds. Try again.`);
        throw err;
      }
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `Could not wake the computer (${res.status})`);
      if (typeof data.provider === "string") setProvider(data.provider);
      setMachine("running");
      applyStream(data);
      if (data.url) setPageUrl(data.url);
      if (data.title) setPageTitle(data.title);
      return true;
    } catch (err: any) {
      setMachine("suspended");
      setBootError(err?.message || "Could not wake the computer");
      return false;
    } finally {
      window.clearTimeout(timer);
      setBootStarted(0);
      waking.current = false;
    }
  }


  async function act(payload: Record<string, unknown>) {
    setNotice("");
    const queued = actionQueue.current.then(() => sendControl(payload));
    actionQueue.current = queued.catch((err: any) => {
      setNotice(err?.message || "Control failed");
    });
    await actionQueue.current;
  }

  async function beginTeaching() {
    if (!onTeachStart || teachingBusy) return;
    setTeachingBusy(true);
    try {
      const desktop = localDesktop || isLumioDesktop();
      if (!desktop && machine !== "running" && !(await wake())) return;
      const started = await onTeachStart(desktop ? undefined : { url: href, title: pageTitle || session?.title || "" });
      setTeachLimit(Number(started && started.max_seconds) || 600);
      setTeachStarted(Date.now() - Number((started && started.elapsed) || 0) * 1000);
      setTeachNow(Date.now());
      setNotice(
        desktop
          ? "Recording this Mac. Switch to Excel, Finder, a browser, or any other app and do the task there."
          : "Recording. Use the screen as usual; tap Mic to narrate what you are doing.",
      );
    } catch (err: any) {
      setNotice(err?.message || "Could not start teaching");
    } finally {
      setTeachingBusy(false);
    }
  }

  async function finishTeaching(auto = false) {
    if (!onTeachStop || teachingBusy) return;
    // At the time limit there is nobody to answer a prompt: save with the default name (the write-up renames it).
    const name = auto || localDesktop || isLumioDesktop() ? "Taught workflow" : window.prompt("Name this skill", "Taught workflow");
    if (name === null) return;
    setTeachingBusy(true);
    try {
      const clips = await narration.collect();
      let uploaded = 0;
      for (const [index, clip] of clips.entries()) {
        try {
          await uploadNarration(clip.blob, clip.offsetMs, index);
          uploaded += 1;
        } catch (err: any) {
          setNotice(err?.message || "Could not upload the narration");
        }
      }
      const saved = await onTeachStop(name.trim() || "Taught workflow");
      const prefix = auto ? "Time limit reached. " : "";
      if (saved && saved.id) {
        setTaught({ id: saved.id, prefix });
        setNotice(`${prefix}Skill saved with every recorded step. Writing it up${uploaded ? " with your narration" : ""}…`);
      } else {
        setNotice(`${prefix}Teaching stopped.`);
      }
      onRelease?.();
    } catch (err: any) {
      const msg = String(err?.message || "Could not save the skill");
      setNotice(msg.includes("No teaching session") ? "Teaching had already stopped (the server restarted). What was recorded is saved in the agent's Skills." : msg);
    } finally {
      setTeachingBusy(false);
    }
  }

  useEffect(() => {
    if (!taught || taught.gone || (taught.skill && taught.skill.status === "ready")) return;
    let stop = false;
    const started = Date.now();
    const tick = async () => {
      try {
        const row = await getSkill(taught.id);
        if (stop) return;
        if (!row) {
          setTaught((t) => (t && t.id === taught.id ? { ...t, gone: true } : t));
          setNotice(isLumioDesktop() ? "Nothing on this Mac was recorded. Leave Lumio, do the task in the app you want to teach, then save again." : "Nothing was recorded, so no skill was saved.");
          return;
        }
        setTaught((t) => (t && t.id === taught.id ? { ...t, skill: row } : t));
        if (row.status === "ready") {
          setNotice(row.error ? `Saved “${row.name}” with its recorded steps, but the write-up failed.` : `Skill “${row.name}” is ready. Open it from the agent's Skills to view or edit.`);
        } else if (Date.now() - started > 4 * 60_000) {
          setNotice(`“${row.name}” is saved; the write-up is still running. Check the agent's Skills.`);
          stop = true;
        }
      } catch {
        /* keep polling */
      }
    };
    const timer = window.setInterval(() => {
      if (stop) window.clearInterval(timer);
      else void tick();
    }, 3000);
    void tick();
    return () => {
      stop = true;
      window.clearInterval(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [taught?.id, taught?.skill?.status, taught?.gone]);

  async function retryWriteUp() {
    if (!taught) return;
    try {
      const row = await rewriteSkill(taught.id);
      setTaught({ ...taught, skill: row });
      setNotice("Writing the skill up again…");
    } catch (err: any) {
      setNotice(err?.message || "Could not restart the write-up");
    }
  }

  async function toggleMic() {
    if (narration.on) {
      await narration.stop();
      return;
    }
    // Called straight from the tap so iOS Safari treats it as a user gesture.
    await narration.start();
  }

  function flushType() {
    const text = typing.current;
    typing.current = "";
    if (typeTimer.current) window.clearTimeout(typeTimer.current);
    typeTimer.current = 0;
    if (text) void act({ kind: "type", text });
  }

  return (
    <aside className={`screen-rail ${docked ? "docked" : "overlay fullscreen"}`} {...(docked ? { role: "region" } : { role: "dialog", "aria-modal": true })} aria-label={teaching ? "Teaching" : `${screenAgent || agentName}'s screen`}>
      <div className="screen-rail-head">
        <div className="screen-rail-copy">
          <span className="screen-bot">{teaching ? "Recording this computer" : `${screenAgent || agentName}'s screen`}</span>
          <span className={`screen-state${controlling || teaching ? " control" : watching ? " live" : asleep ? " asleep" : ""}`}>{paused && !controlling && !teaching ? "Paused for you" : label}</span>
        </div>
        <div className="screen-rail-actions">
        {onTeachStart && !teaching ? (
          <button type="button" className="screen-control-btn" disabled={teachingBusy} onClick={() => void beginTeaching()}>
            {teachingBusy ? "Starting…" : "Teach a task"}
          </button>
        ) : null}
        {teaching ? (
          <button
            type="button"
            className={`screen-control-btn screen-mic${narration.on ? " on" : ""}`}
            disabled={teachingBusy}
            aria-pressed={narration.on}
            aria-label={narration.on ? "Stop narrating" : "Narrate with microphone"}
            onClick={() => void toggleMic()}
          >
            {narration.on ? `● Mic ${clock(narration.seconds)}` : "Mic"}
          </button>
        ) : null}
        {teaching ? (
          <button type="button" className="screen-control-btn primary" disabled={teachingBusy} onClick={() => void finishTeaching()}>
            {teachingBusy ? "Saving…" : "Stop & save skill"}
          </button>
        ) : null}
        {!controlling && !frame && !streaming && (machine !== "booting" || bootSlow) ? (
          <button type="button" className="screen-control-btn primary" onClick={() => void wake()}>
            {liveScreen.error ? "Reconnect" : "Open"}
          </button>
        ) : null}
        {onTakeControl && !interactive && !teaching && (Boolean(frame) || streaming || machine === "running") ? (
          <button type="button" className="screen-control-btn primary" onClick={onTakeControl}>
            Take over
          </button>
        ) : null}
        {controlling && onRelease && !teaching ? (
          <button type="button" className="screen-control-btn primary" onClick={onRelease}>
            Hand it back
          </button>
        ) : null}
        {onDock && !teaching ? (
          <button type="button" className="screen-control-btn" onClick={onDock}>
            {docked ? "Full screen" : "Beside the chat"}
          </button>
        ) : null}
        {onClose && !teaching ? (
          <button type="button" className="screen-control-btn" onClick={onClose} aria-label="Close computer">
            Close
          </button>
        ) : null}
        </div>
      </div>
      {computerTask.status !== "idle" ? (
        <div className="screen-caption">
          <p>
            {computerTask.front ? `Active: ${computerTask.front}. ` : ""}
            {computerTask.active ? `Last step: ${computerTask.active}. ` : ""}
            Status: {computerTask.status}.
          </p>
          {computerTask.steps.slice(-4).map((step, index) => (
            <p key={`${step.action}-${index}`}>
              {step.status}: {step.action}
              {step.target ? ` ${step.target}` : ""}
            </p>
          ))}
          <p>
            {computerTask.status === "paused" ? (
              <button type="button" className="screen-control-btn" onClick={() => void setComputerTask("resume")}>
                Resume
              </button>
            ) : (
              <button type="button" className="screen-control-btn" onClick={() => void setComputerTask("pause")}>
                Pause
              </button>
            )}{" "}
            <button type="button" className="screen-control-btn" onClick={() => void setComputerTask("stop")}>
              Stop
            </button>
          </p>
        </div>
      ) : null}
      {recordingMac ? (
        <p className="screen-caption">
          Recording this Mac, not the panel. Leave Lumio and do the task in the app you actually use — Excel, Word, Finder, Mail, a browser, or anything else. Lumio writes down each app you open and the document or sheet you work in. Come back and tap Stop & save skill.
        </p>
      ) : <div
        ref={previewRef}
        className={`screen-preview${docked ? "" : " fullscreen"}${asleep ? " asleep" : ""}${controlling ? " controlling" : ""}${streaming ? " streaming" : ""}`}
        tabIndex={controlling && !streaming ? 0 : -1}
        onWheel={
          controlling && !streaming
            ? (e) => {
                e.preventDefault();
                void act({ kind: "scroll", dx: Math.round(e.deltaX), dy: Math.round(e.deltaY) });
              }
            : undefined
        }
        onKeyDown={
          controlling && !streaming
            ? (e) => {
                if (e.metaKey || e.ctrlKey) {
                  if (e.key === "a" || e.key === "A") {
                    e.preventDefault();
                    flushType();
                    void act({ kind: "key", key: e.metaKey ? "Meta+A" : "Control+A" });
                    return;
                  }
                  if (e.key === "v" || e.key === "V") return;
                }
                if (e.key === "Tab" || e.key === "Enter" || e.key === "Escape" || e.key === "Backspace") {
                  e.preventDefault();
                  flushType();
                  void act({ kind: "key", key: e.key });
                  return;
                }
                if (e.key.length === 1 && !e.metaKey && !e.ctrlKey) {
                  e.preventDefault();
                  typing.current += e.key;
                  if (typeTimer.current) window.clearTimeout(typeTimer.current);
                  typeTimer.current = window.setTimeout(flushType, 280);
                }
              }
            : undefined
        }
      >
        {streaming ? (
          <iframe
            // View-only until the user takes control; noVNC then forwards mouse and keyboard to the desktop.
            key={interactive ? "control" : "view"}
            src={interactive ? stream.control : stream.view}
            title={`${agentName}'s live desktop`}
            className="screen-stream"
            allow="clipboard-read; clipboard-write; fullscreen"
            referrerPolicy="no-referrer"
            style={{ width: "100%", height: "100%", border: 0, display: "block", background: "#111", pointerEvents: interactive ? "auto" : "none" }}
          />
        ) : frame ? (
          <img
            src={frame}
            alt={`${agentName}'s screen`}
            onClick={
              controlling
                ? (e) => {
                    flushType();
                    const point = mapClick(e, e.currentTarget);
                    void act({ kind: "click", x: point.x, y: point.y });
                    previewRef.current?.focus();
                  }
                : undefined
            }
          />
        ) : (
          <p className="screen-placeholder">
            {bootError && machine !== "running" && machine !== "booting"
              ? `Computer failed to start: ${bootError}`
              : machine === "booting"
                ? bootSlow
                  ? `Still starting after ${bootSeconds}s. The desktop provider is slow or stuck; it may still come up, or click Open to retry.`
                  : `Starting computer… ${bootSeconds ? `${bootSeconds}s` : ""} The screen appears as soon as the desktop is up.`
                : machine === "running"
                  ? liveScreen.error && !watching
                    ? `Live screen unavailable. Retrying… ${liveScreen.error}`
                    : "Connecting to the live desktop…"
                  : controlling
                    ? "Connecting to the live desktop…"
                    : watching
                      ? `${agentName} has not opened the computer in this task. Click Open to start it.`
                      : "Computer is asleep. Open it to wake."}
          </p>
        )}
      </div>}
      {!recordingMac ? <p className="screen-caption">
        {teaching
          ? narration.on
            ? "Recording your clicks, typing, scrolling, and your voice. Explain what you are doing as you go."
            : "Recording your clicks, typing, and scrolling. Tap Mic to add spoken instructions (optional)."
          : controlling
            ? session?.handoff_reason || "Click, type, and scroll on this screen."
            : streaming
              ? `${agentName}'s screen (live, view only). Take over to use it yourself.`
            : `${agentName}'s screen`}
      </p> : null}
      {teaching && narration.error ? <p className="screen-notice">{narration.error}</p> : null}
      {notice ? (
        <p className="screen-notice">
          {notice}
          {taught?.skill?.status === "ready" && taught.skill.error ? (
            <>
              {" "}
              <button type="button" className="btn secondary" onClick={retryWriteUp}>
                Retry write-up
              </button>
            </>
          ) : null}
        </p>
      ) : null}
      {!recordingMac && (interactive || teaching || streaming || machine === "running") ? <ComputerInputBar /> : null}
    </aside>
  );
}

function clock(seconds: number) {
  const total = Math.max(0, Math.floor(seconds));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}
