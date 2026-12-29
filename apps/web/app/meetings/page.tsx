"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { AppShell } from "../components/AppShell";
import { Markdown } from "../components/Markdown";
import { getMe, isLumioDesktop, relativeTime, type Me } from "../lib";
import {
  BOT_LIVE,
  botGoogle,
  botGoogleCancel,
  botGoogleFinish,
  botGoogleForget,
  botGoogleType,
  botGoogleAutoFinish,
  botGoogleStart,
  botBadge,
  botLabel,
  sendBot,
  stopBot,
  askMeeting,
  deleteMeeting,
  endMeeting,
  getMeeting,
  listMeetings,
  meetingsStatus,
  notesMarkdown,
  prepareBrief,
  renameMeeting,
  rewriteNotes,
  setAutoJoin,
  skipAutoJoin,
  startMeeting,
  upcomingMeetings,
  uploadClip,
  type Asked,
  type BotGoogle,
  type CalendarEvent,
  type CalendarSource,
  type Meeting,
  type MeetingRow,
} from "./api";
import { PageHead } from "../components/PageHead";

// Meetings (docs/MEETINGS.md): Lumio listens through the phone's microphone or, in Chrome on a computer, the call's tab
// audio. It records in ~20-second clips, uploads each, and the transcript grows as they come back. Ask a question in
// the side box or say "Lumio, …?" out loud; answers show only here. Ending writes the notes.

const CLIP_MS = 20_000;

function pickType(): string {
  const types = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg"];
  try {
    return types.find((t) => typeof MediaRecorder !== "undefined" && MediaRecorder.isTypeSupported(t)) || "";
  } catch {
    return "";
  }
}

const isPhone = () => typeof navigator !== "undefined" && /Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent);
const canRecord = () =>
  typeof window !== "undefined" &&
  !!navigator.mediaDevices?.getUserMedia &&
  typeof MediaRecorder !== "undefined" &&
  // The desktop app must declare the microphone first, or macOS stops it when the page asks.
  (!isLumioDesktop() || desktopCaps().includes("microphone"));
/** What the desktop app can capture (set by the app; an older app sets nothing and can't record yet). */
const desktopCaps = (): string[] => (typeof window !== "undefined" ? ((window as any).__lumioDesktopCaps as string[]) || [] : []);
/** The desktop app captures the computer's sound natively; a browser shares a tab or the screen. */
const nativeSound = () => isLumioDesktop() && desktopCaps().includes("system_audio");
const canShareTab = () =>
  typeof window !== "undefined" && (nativeSound() || (!!navigator.mediaDevices?.getDisplayMedia && !isPhone() && !isLumioDesktop()));
const tauriCore = () => (window as any).__TAURI__?.core as { invoke: (cmd: string, args?: object) => Promise<any> } | undefined;

function clock(total: number) {
  const s = Math.max(0, Math.floor(total));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const ss = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${String(m).padStart(2, "0")}:${ss}`;
}

function isNow(e: CalendarEvent) {
  const start = e.start_iso ? Date.parse(e.start_iso) : NaN;
  const end = e.end_iso ? Date.parse(e.end_iso) : NaN;
  const now = Date.now();
  return !Number.isNaN(start) && start - 5 * 60_000 <= now && (Number.isNaN(end) ? now - start < 3_600_000 : now < end);
}

function duration(seconds: number) {
  if (!seconds) return "";
  const m = Math.round(seconds / 60);
  return m < 60 ? `${Math.max(1, m)} min` : `${Math.floor(m / 60)} h ${m % 60} min`;
}

type Upload = { blob: Blob; seq: number; at: number; seconds: number; tries: number };

/** Records a stream in standalone clips (each is a whole file the server can transcribe) and uploads them in order. */
function useClipRecorder(onClip: (r: Awaited<ReturnType<typeof uploadClip>>) => void, onFatal: (msg: string) => void) {
  const state = useRef({ running: false, seq: 0, startedAt: 0, meetingId: "", stream: null as MediaStream | null, cleanup: [] as (() => void)[] });
  const rec = useRef<MediaRecorder | null>(null);
  const queue = useRef<Upload[]>([]);
  const sending = useRef(false);
  const [pending, setPending] = useState(0);
  const [failing, setFailing] = useState("");

  const pump = useCallback(async () => {
    if (sending.current) return;
    sending.current = true;
    while (queue.current.length) {
      const item = queue.current[0];
      try {
        const out = await uploadClip(state.current.meetingId, item.blob, item.seq, item.at, item.seconds);
        queue.current.shift();
        setFailing("");
        onClip(out);
      } catch (e: any) {
        item.tries += 1;
        if (e?.retry === false || item.tries >= 6) {
          queue.current.shift();
          if (e?.retry === false) onFatal(e.message);
          else setFailing("A clip couldn't be uploaded after several tries and was skipped.");
        } else {
          setFailing("Connection trouble. Retrying…");
          await new Promise((r) => setTimeout(r, Math.min(15000, 1500 * 2 ** item.tries)));
        }
      }
      setPending(queue.current.length);
    }
    sending.current = false;
  }, [onClip, onFatal]);

  const nextClip = useCallback(() => {
    const s = state.current;
    if (!s.running || !s.stream) return;
    const type = pickType();
    let r: MediaRecorder;
    try {
      r = new MediaRecorder(s.stream, type ? { mimeType: type, audioBitsPerSecond: 32000 } : undefined);
    } catch {
      onFatal("This browser can't record audio.");
      return;
    }
    const parts: Blob[] = [];
    const began = Date.now();
    const seq = s.seq++;
    const at = (began - s.startedAt) / 1000;
    r.ondataavailable = (e) => e.data.size && parts.push(e.data);
    r.onstop = () => {
      const blob = new Blob(parts, { type: (r.mimeType || type || "audio/webm").split(";")[0] });
      if (blob.size > 0) {
        queue.current.push({ blob, seq, at, seconds: (Date.now() - began) / 1000, tries: 0 });
        setPending(queue.current.length);
        void pump();
      }
      if (state.current.running) nextClip();
    };
    rec.current = r;
    r.start();
    window.setTimeout(() => r.state !== "inactive" && r.stop(), CLIP_MS);
  }, [onFatal, pump]);

  const begin = useCallback(
    (meetingId: string, stream: MediaStream, cleanup: (() => void)[], startOffset = 0, firstSeq = 0) => {
      state.current = { running: true, seq: firstSeq, startedAt: Date.now() - startOffset * 1000, meetingId, stream, cleanup };
      nextClip();
    },
    [nextClip],
  );

  /** Stop recording; resolves once every clip is uploaded (or given up on). */
  const finish = useCallback(async () => {
    const s = state.current;
    s.running = false;
    await new Promise<void>((resolve) => {
      const r = rec.current;
      if (r && r.state !== "inactive") {
        r.addEventListener("stop", () => resolve(), { once: true });
        r.stop();
      } else resolve();
    });
    s.stream?.getTracks().forEach((t) => t.stop());
    s.cleanup.forEach((fn) => fn());
    s.cleanup = [];
    for (let i = 0; i < 240 && (queue.current.length || sending.current); i++) await new Promise((r) => setTimeout(r, 250));
  }, []);

  return { begin, finish, pending, failing, running: () => state.current.running, elapsed: () => (Date.now() - state.current.startedAt) / 1000 };
}

/** Keep the screen on while recording (a locked phone stops the microphone). */
function useWakeLock(active: boolean) {
  useEffect(() => {
    if (!active || !("wakeLock" in navigator)) return;
    let lock: any = null;
    const get = () =>
      (navigator as any).wakeLock
        .request("screen")
        .then((l: any) => (lock = l))
        .catch(() => undefined);
    void get();
    const onVis = () => document.visibilityState === "visible" && void get();
    document.addEventListener("visibilitychange", onVis);
    return () => {
      document.removeEventListener("visibilitychange", onVis);
      lock?.release?.().catch?.(() => undefined);
    };
  }, [active]);
}

/** The desktop app's capture of this computer's sound, mixed with the microphone into one stream to record. */
async function nativeStream(micOpts: MediaStreamConstraints): Promise<{ stream: MediaStream; cleanup: (() => void)[]; note: string }> {
  const core = tauriCore();
  if (!core?.invoke) throw new Error("Update the desktop app to capture this computer's sound.");
  // Made before any await, so the click that started the meeting lets it play.
  const ctx = new AudioContext();
  void ctx.resume().catch(() => undefined);
  const out = ctx.createMediaStreamDestination();
  try {
    await core.invoke("meeting_audio_start");
  } catch (e: any) {
    void ctx.close().catch(() => undefined);
    throw new Error(typeof e === "string" ? e : e?.message || "Couldn't capture this computer's sound.");
  }
  let next = 0;
  let stopped = false;
  const timer = window.setInterval(async () => {
    if (stopped) return;
    try {
      const c = await core.invoke("meeting_audio_take");
      if (stopped || !c?.frames) return;
      const bin = atob(c.pcm);
      const n = bin.length >> 1;
      const buf = ctx.createBuffer(1, n, c.rate);
      const ch = buf.getChannelData(0);
      for (let i = 0; i < n; i++) {
        const v = bin.charCodeAt(2 * i) | (bin.charCodeAt(2 * i + 1) << 8);
        ch[i] = (v >= 32768 ? v - 65536 : v) / 32768;
      }
      const src = ctx.createBufferSource();
      src.buffer = buf;
      src.connect(out);
      const at = Math.max(ctx.currentTime + 0.05, next);
      src.start(at);
      next = at + buf.duration;
    } catch {
      /* the next poll tries again */
    }
  }, 250);
  let mic: MediaStream | null = null;
  let note = "";
  try {
    mic = await navigator.mediaDevices.getUserMedia(micOpts);
    ctx.createMediaStreamSource(mic).connect(out);
  } catch {
    note = "Your microphone isn't included, so only the other side of the call is transcribed.";
  }
  const cleanup = [
    () => {
      stopped = true;
      window.clearInterval(timer);
      void core.invoke("meeting_audio_stop").catch(() => undefined);
    },
    () => mic?.getTracks().forEach((t) => t.stop()),
    () => void ctx.close().catch(() => undefined),
  ];
  return { stream: out.stream, cleanup, note };
}

async function openStream(source: "mic" | "tab"): Promise<{ stream: MediaStream; cleanup: (() => void)[]; note: string }> {
  const micOpts = { audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } };
  if (source === "mic") {
    const stream = await navigator.mediaDevices.getUserMedia(micOpts);
    return { stream, cleanup: [], note: "" };
  }
  if (nativeSound()) return nativeStream(micOpts);
  // A call on this computer: the call's browser tab (tab audio), or the entire screen with system audio for a Zoom or
  // Teams app (Chrome and Edge on Windows, and on recent macOS). Mixed with the microphone when allowed. Video is
  // required by the browser but never recorded, so ask for as little as possible.
  const display = await navigator.mediaDevices.getDisplayMedia({
    video: { frameRate: 1, width: 320, height: 180 },
    audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
    systemAudio: "include",
    selfBrowserSurface: "exclude",
    surfaceSwitching: "include",
    preferCurrentTab: false,
  } as DisplayMediaStreamOptions);
  if (!display.getAudioTracks().length) {
    const surface = (display.getVideoTracks()[0]?.getSettings() as any)?.displaySurface;
    display.getTracks().forEach((t) => t.stop());
    throw new Error(
      surface === "window"
        ? "A single window can't share its sound. Share the call's browser tab, or Entire screen with “Share system audio” ticked."
        : surface === "monitor"
          ? "No sound was shared. Share Entire screen again and tick “Share system audio”. If that box isn't there, your browser can't share this computer's sound: use the call in a browser tab instead, or this device's microphone."
          : "No tab audio was shared. Share the call's tab and tick “Share tab audio”.",
    );
  }
  const ctx = new AudioContext();
  void ctx.resume().catch(() => undefined);
  const out = ctx.createMediaStreamDestination();
  ctx.createMediaStreamSource(new MediaStream(display.getAudioTracks())).connect(out);
  let mic: MediaStream | null = null;
  let note = "";
  try {
    mic = await navigator.mediaDevices.getUserMedia(micOpts);
    ctx.createMediaStreamSource(mic).connect(out);
  } catch {
    note = "Your microphone isn't included, so only the other side of the call is transcribed.";
  }
  const cleanup = [
    () => display.getTracks().forEach((t) => t.stop()),
    () => mic?.getTracks().forEach((t) => t.stop()),
    () => void ctx.close().catch(() => undefined),
  ];
  return { stream: out.stream, cleanup, note };
}

export default function MeetingsPage() {
  const [me, setMe] = useState<Me | null>(null);
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [botOk, setBotOk] = useState(false);
  const [rows, setRows] = useState<MeetingRow[]>([]);
  const [events, setEvents] = useState<CalendarEvent[] | null>(null);
  const [calendar, setCalendar] = useState(true);
  const [autoJoin, setAutoJoinOn] = useState(false);
  const [sources, setSources] = useState<CalendarSource[]>([]);
  const [open, setOpen] = useState<Meeting | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");

  const refresh = useCallback(async () => {
    try {
      setRows((await listMeetings()).meetings);
    } catch (e: any) {
      setError(e.message);
    }
  }, []);

  const loadUpcoming = useCallback(async () => {
    try {
      const out = await upcomingMeetings();
      setEvents(out.events);
      setCalendar(out.calendar_connected);
      setSources(out.sources || []);
      setAutoJoinOn(!!out.auto_join);
    } catch {
      setEvents([]);
    }
  }, []);

  const openMeeting = useCallback(async (id: string) => {
    setError("");
    try {
      setOpen(await getMeeting(id));
      window.history.replaceState(null, "", `/meetings?m=${encodeURIComponent(id)}`);
    } catch (e: any) {
      setError(e.message);
    }
  }, []);

  const close = useCallback(() => {
    setOpen(null);
    window.history.replaceState(null, "", "/meetings");
    void refresh();
  }, [refresh]);

  useEffect(() => {
    getMe()
      .then((user) => {
        if (!user) window.location.replace("/login");
        else setMe(user);
      })
      .catch(() => setMe(null));
    meetingsStatus().then((s) => {
      setEnabled(s.enabled);
      setBotOk(!!s.bot);
    });
    void refresh();
    void loadUpcoming();
    const id = new URLSearchParams(window.location.search).get("m");
    if (id) void openMeeting(id);
  }, [refresh, loadUpcoming, openMeeting]);

  async function prepare(e: CalendarEvent) {
    setBusy(`prep:${e.event_id || e.title}`);
    setError("");
    try {
      const m = await prepareBrief(e);
      setOpen(m);
      window.history.replaceState(null, "", `/meetings?m=${m.id}`);
      void loadUpcoming();
    } catch (err: any) {
      setError(err.message);
    } finally {
      setBusy("");
    }
  }

  async function botToEvent(e: CalendarEvent) {
    setBusy(`bot:${e.event_id || e.title}`);
    setError("");
    try {
      const m = await sendBot({
        join_url: e.join_url as string,
        end_at: e.end_iso || undefined,
        consent: true,
        title: e.title,
        meeting_id: e.meeting_id || undefined,
        at: isNow(e) ? undefined : e.start_iso || undefined,
        event_key: e.key || undefined,
      });
      if (m.bot?.state === "scheduled") {
        setNotice(`Lumio's bot will join “${m.title}” when it starts.`);
        void refresh();
        void loadUpcoming();
      } else {
        setOpen(m);
        window.history.replaceState(null, "", `/meetings?m=${m.id}`);
      }
    } catch (err: any) {
      setError(err.message);
    } finally {
      setBusy("");
    }
  }

  async function changeAutoJoin(on: boolean) {
    setBusy("auto");
    setError("");
    try {
      setAutoJoinOn((await setAutoJoin(on)).on);
      setNotice(on ? "Lumio's bot will join every calendar meeting that has a call link." : "Auto-join is off.");
      void loadUpcoming();
    } catch (err: any) {
      setError(err.message);
    } finally {
      setBusy("");
    }
  }

  async function eventBot(e: CalendarEvent, action: "skip" | "include" | "cancel") {
    setBusy(`auto:${e.key}`);
    setError("");
    try {
      if (action === "cancel" && e.bot_meeting_id) await stopBot(e.bot_meeting_id);
      else await skipAutoJoin(e.key as string, action === "skip");
      void refresh();
      void loadUpcoming();
    } catch (err: any) {
      setError(err.message);
    } finally {
      setBusy("");
    }
  }

  if (open && open.status !== "done") {
    return (
      <AppShell me={me} current="meetings">
        <div className="page">
          <LiveMeeting
            meeting={open}
            enabled={!!enabled}
            onBack={close}
            onDone={(m) => {
              setOpen(m);
              setNotice(m.notes_error || "Notes are ready.");
              void refresh();
            }}
          />
        </div>
      </AppShell>
    );
  }

  return (
    <AppShell me={me} current="meetings">
      <div className="page">
        <div className="tasks-page meetings-page">
          {open ? (
            <MeetingNotes
              meeting={open}
              onBack={close}
              onChange={setOpen}
              onDeleted={() => {
                setNotice("Meeting deleted.");
                close();
              }}
            />
          ) : (
            <>
              <PageHead
                page="meetings"
                lead={<>Lumio listens, keeps a live transcript, answers your questions privately during the meeting, and writes the notes. Lumio can also send a notetaker bot to a Meet, Zoom, Teams or Webex call for you.</>}
              />
              {notice ? <p className="notice">{notice}</p> : null}
              {error ? <p className="error">{error}</p> : null}

              <StartCard enabled={enabled} onStarted={(m) => setOpen(m)} />
              {botOk ? (
                <BotCard
                  onSent={(m) => {
                    setOpen(m);
                    window.history.replaceState(null, "", `/meetings?m=${m.id}`);
                  }}
                />
              ) : null}

              <section className="meet-section" aria-labelledby="meet-upcoming">
                <div className="meet-section-head">
                  <h2 id="meet-upcoming">Coming up</h2>
                  <span className="muted">Next 36 hours</span>
                </div>
                {botOk && calendar ? (
                  <div className="card meet-auto">
                    <div className="meet-auto-row">
                      <span>
                        <strong>Auto-join {autoJoin ? "is on" : "is off"}</strong>
                        <span className="muted">
                          {autoJoin
                            ? " · Lumio's bot joins every meeting below that has a call link, when it starts. Skip any you don't want."
                            : " · Turn it on and Lumio's bot joins every calendar meeting that has a Meet, Zoom, Teams or Webex link."}
                        </span>
                      </span>
                      {autoJoin ? (
                        <button type="button" className="btn secondary small" disabled={!!busy} onClick={() => void changeAutoJoin(false)}>
                          Turn off
                        </button>
                      ) : (
                        <button type="button" className="btn secondary small" disabled={!!busy} onClick={() => void changeAutoJoin(true)}>
                          {busy === "auto" ? "Turning on…" : "Turn on"}
                        </button>
                      )}
                    </div>
                  </div>
                ) : null}
                {sources
                  .filter((x) => !x.ok)
                  .map((x) => (
                    <p key={x.name} className="notice">
                      Couldn't read {x.name}: {x.error || "it didn't answer"}. Reconnect it on <a href="/connectors">Connectors</a> if this keeps happening.
                    </p>
                  ))}
                {events === null ? (
                  <p className="muted">Reading your calendar…</p>
                ) : !calendar ? (
                  <div className="card meet-empty">
                    <p>Connect Google or Outlook to see upcoming meetings and get a brief before each one.</p>
                    <a className="btn secondary small" href="/connectors">
                      Connect a calendar
                    </a>
                  </div>
                ) : events.length === 0 ? (
                  <p className="muted">Nothing on your calendar in the next 36 hours.</p>
                ) : (
                  <ul className="meet-list">
                    {events.map((e) => (
                      <li key={`${e.connector_id}:${e.event_id || e.title}`} className="card meet-row">
                        <div className="meet-row-main">
                          <span className="meet-row-title">
                            {e.title}
                            {isNow(e) ? <span className="meet-badge live">Now</span> : null}
                            {e.bot?.state === "failed" || e.bot?.state === "needs_signin" ? (
                              <span className="meet-badge">{botLabel(e.bot)}</span>
                            ) : e.bot ? (
                              <span className="meet-badge">{e.bot.state === "scheduled" ? "Bot scheduled" : botLabel(e.bot)}</span>
                            ) : autoJoin && e.join_url && botOk ? (
                              <span className="meet-badge">{e.skipped ? "Skipped" : "Bot will join"}</span>
                            ) : null}
                          </span>
                          <span className="muted meet-row-sub">
                            {e.start}
                            {e.attendee_count ? ` · ${e.attendee_count} invited` : ""}
                            {e.calendar ? ` · ${e.calendar}` : ""}
                          </span>
                          {(e.bot?.state === "failed" || e.bot?.state === "needs_signin") && e.bot.note ? <span className="error meet-row-sub">{e.bot.note}</span> : null}
                        </div>
                        <div className="meet-row-actions">
                          {e.join_url ? (
                            <a className="btn secondary small" href={e.join_url} target="_blank" rel="noreferrer">
                              Join call
                            </a>
                          ) : null}
                          {e.join_url && botOk && e.bot?.state === "scheduled" && e.bot_meeting_id ? (
                            <button type="button" className="btn secondary small" disabled={!!busy} onClick={() => void eventBot(e, "cancel")}>
                              Cancel bot
                            </button>
                          ) : e.join_url && botOk && !e.bot && autoJoin && e.key ? (
                            <button
                              type="button"
                              className="btn secondary small"
                              disabled={!!busy}
                              onClick={() => void eventBot(e, e.skipped ? "include" : "skip")}
                            >
                              {e.skipped ? "Include" : "Skip"}
                            </button>
                          ) : e.join_url && botOk && (!e.bot || e.bot.state === "failed" || e.bot.state === "needs_signin") ? (
                            <button
                              type="button"
                              className="btn secondary small"
                              disabled={!!busy}
                              onClick={() => void botToEvent(e)}
                            >
                              {busy === `bot:${e.event_id || e.title}`
                                ? "Sending…"
                                : e.bot?.state === "failed" || e.bot?.state === "needs_signin"
                                  ? "Send bot again"
                                  : isNow(e)
                                    ? "Send Lumio bot"
                                    : "Send bot when it starts"}
                            </button>
                          ) : null}
                          {e.meeting_id ? (
                            <button type="button" className="btn small" onClick={() => void openMeeting(e.meeting_id as string)}>
                              Open brief
                            </button>
                          ) : (
                            <button type="button" className="btn secondary small" disabled={!!busy} onClick={() => void prepare(e)}>
                              {busy === `prep:${e.event_id || e.title}` ? "Preparing…" : "Prepare brief"}
                            </button>
                          )}
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
              </section>

              <section className="meet-section" aria-labelledby="meet-past">
                <div className="meet-section-head">
                  <h2 id="meet-past">Your meetings</h2>
                </div>
                {rows.filter((r) => r.status !== "planned").length === 0 ? (
                  <p className="muted">Meetings you record show up here with their notes.</p>
                ) : (
                  <ul className="meet-list">
                    {rows
                      .filter((r) => r.status !== "planned")
                      .map((r) => (
                        <li key={r.id}>
                          <button type="button" className="card meet-row meet-row-btn" onClick={() => void openMeeting(r.id)}>
                            <div className="meet-row-main">
                              <span className="meet-row-title">
                                {r.title}
                                {r.bot && r.bot.state !== "ended" && r.bot.state !== "stopped" ? (
                                  <span className={`meet-badge${r.bot.state === "in_call" ? " live" : ""}`}>{botBadge(r.bot)}</span>
                                ) : r.status === "recording" && !r.bot ? (
                                  <span className="meet-badge live">Recording</span>
                                ) : null}
                              </span>
                              <span className="muted meet-row-sub">
                                {relativeTime(r.started_at || r.created_at || undefined)}
                                {r.seconds ? ` · ${duration(r.seconds)}` : ""}
                                {r.source === "tab" ? " · call on this computer" : r.source === "mic" ? " · microphone" : r.source === "bot" ? " · Lumio bot" : ""}
                              </span>
                              {r.summary ? <span className="meet-row-summary">{r.summary}</span> : null}
                            </div>
                          </button>
                        </li>
                      ))}
                  </ul>
                )}
              </section>
            </>
          )}
        </div>
      </div>
    </AppShell>
  );
}

function StartCard({ enabled, onStarted }: { enabled: boolean | null; onStarted: (m: Meeting) => void }) {
  const [title, setTitle] = useState("");
  const [source, setSource] = useState<"mic" | "tab">("mic");
  const [tabOk, setTabOk] = useState(false);
  const [recordOk, setRecordOk] = useState(true);
  const [desktop, setDesktop] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    setTabOk(canShareTab());
    setRecordOk(canRecord());
    setDesktop(isLumioDesktop());
  }, []);

  if (enabled === false) {
    return <div className="card meet-empty">Transcription isn't set up on this server yet.</div>;
  }
  if (desktop && !recordOk) {
    return (
      <div className="card meet-empty">
        Update the desktop app to record meetings here (Lumio menu, Check for updates). Until then, open Lumio in Chrome on this computer, or on your phone.
      </div>
    );
  }
  if (!recordOk) {
    return <div className="card meet-empty">This browser can't record audio. Use Chrome, Edge or Safari.</div>;
  }
  return (
    <section className="card meet-start" aria-labelledby="meet-start-title">
      <h2 id="meet-start-title">Start listening</h2>
      <label className="meet-field">
        <span>Meeting name</span>
        <input value={title} placeholder="e.g. Weekly sales review" maxLength={300} onChange={(e) => setTitle(e.target.value)} />
      </label>
      <fieldset className="meet-sources">
        <legend>Listen through</legend>
        <label className={`meet-source${source === "mic" ? " on" : ""}`}>
          <input type="radio" name="source" checked={source === "mic"} onChange={() => setSource("mic")} />
          <span>
            <strong>This device's microphone</strong>
            <span className="muted">For in-person meetings, or a call on another device's speaker. Keep this screen open.</span>
          </span>
        </label>
        {tabOk ? (
          <label className={`meet-source${source === "tab" ? " on" : ""}`}>
            <input type="radio" name="source" checked={source === "tab"} onChange={() => setSource("tab")} />
            <span>
              <strong>A call on this computer</strong>
              <span className="muted">
                {nativeSound()
                  ? "What this computer plays (the Zoom, Teams or Meet call) plus your microphone. Hears both sides, even with headphones. On a Mac, allow Lumio under Screen & System Audio Recording the first time."
                  : "Share the call's browser tab (Meet, Zoom or Teams on the web), or Entire screen with “Share system audio” for the Zoom or Teams app. Hears both sides, even with headphones."}
              </span>
            </span>
          </label>
        ) : null}
      </fieldset>
      {error ? <p className="error">{error}</p> : null}
      <PendingStart title={title} source={source} busy={busy} setBusy={setBusy} setError={setError} onStarted={onStarted} />
    </section>
  );
}

/** Consent for the bot: everyone in the call will see "Lumio notetaker" join and should know it's recording. */
function BotConsent({ busy, label, onSend, onCancel }: { busy: boolean; label: string; onSend: () => void; onCancel?: () => void }) {
  return (
    <div className="meet-bot-consent">
      <p className="muted">It joins as “Lumio notetaker”. The host may need to let it in.</p>
      <div className="meet-start-actions">
        <button type="button" className="btn small" disabled={busy} onClick={onSend}>
          {busy ? "Sending…" : label}
        </button>
        {onCancel ? (
          <button type="button" className="btn secondary small" onClick={onCancel} disabled={busy}>
            Cancel
          </button>
        ) : null}
      </div>
    </div>
  );
}

/** Send the bot to any meeting link: for a call the user isn't in, or one not on their calendar. */
function BotCard({ onSent }: { onSent: (m: Meeting) => void }) {
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return (
    <section className="card meet-start" aria-labelledby="meet-bot-title">
      <h2 id="meet-bot-title">Send a bot to a call</h2>
      <p className="muted">
        Lumio's notetaker joins as a guest (microphone and camera off), reads the call's captions, and writes the notes. You don't need to be there.
      </p>
      <label className="meet-field">
        <span>Meeting link</span>
        <input
          value={url}
          inputMode="url"
          placeholder="https://meet.google.com/abc-defg-hij, or a Zoom, Teams or Webex link"
          maxLength={1000}
          onChange={(e) => setUrl(e.target.value)}
        />
      </label>
      {error ? <p className="error">{error}</p> : null}
      {url.trim() ? (
        <BotConsent
          busy={busy}
          label="Send bot"
          onSend={async () => {
            setBusy(true);
            setError("");
            try {
              onSent(await sendBot({ join_url: url.trim(), consent: true }));
            } catch (e: any) {
              setError(e.message);
            } finally {
              setBusy(false);
            }
          }}
        />
      ) : null}
      <BotGoogleSignin />
    </section>
  );
}

/** The bot's own Google account: meetings made by personal Google accounts admit only signed-in guests. The user signs
 * in on a live screen of a short-lived browser; Lumio keeps only the Google sign-in cookies, encrypted. */
function BotGoogleSignin() {
  const [g, setG] = useState<BotGoogle | null>(null);
  const [screen, setScreen] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    botGoogle()
      .then(setG)
      .catch(() => setG(null));
  }, []);
  async function act(name: string, fn: () => Promise<BotGoogle>) {
    setBusy(name);
    setError("");
    try {
      const out = await fn();
      setG(out);
      setScreen(name === "start" ? out.control_url || "" : "");
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy("");
    }
  }
  // While the sign-in screen is open, check every few seconds and save the sign-in as soon as Google has signed the bot
  // in, so a forgotten Done can't lose it.
  useEffect(() => {
    if (!screen) return;
    let stop = false;
    const timer = window.setInterval(async () => {
      if (stop || busy) return;
      try {
        const out = await botGoogleAutoFinish();
        if (!stop && !out.waiting && out.signed_in) {
          setG(out);
          setScreen("");
        }
      } catch {
        /* a failed check: the next one tries again, and Done still works */
      }
    }, 8000);
    return () => {
      stop = true;
      window.clearInterval(timer);
    };
  }, [screen, busy]);
  if (!g) return null;
  return (
    <div className="meet-google">
      <div className="meet-auto-row">
        <span>
          <strong>Google Meet sign-in</strong>
          <span className="muted">
            {g.signed_in && g.needs_signin
              ? " · Google signed the bot out, so it can't join Meet calls. Sign it in again."
              : g.signed_in
              ? ` · Bot signed in as ${g.account || "its own Google account"}. It stays signed in for every Meet call.`
              : " · Meet calls from personal Google accounts only let signed-in guests in. Sign the bot in to a Google account of its own (not yours)."}
          </span>
        </span>
        {screen ? null : g.signed_in && !g.needs_signin ? (
          <span className="meet-start-actions">
            <button type="button" className="btn secondary small" disabled={!!busy} onClick={() => void act("start", botGoogleStart)}>
              Sign in again
            </button>
            <button type="button" className="btn secondary small" disabled={!!busy} onClick={() => void act("forget", botGoogleForget)}>
              Remove
            </button>
          </span>
        ) : (
          <button type="button" className="btn secondary small" disabled={!!busy} onClick={() => void act("start", botGoogleStart)}>
            {busy === "start" ? "Opening a browser… (about a minute)" : "Sign in the bot's Google account"}
          </button>
        )}
      </div>
      {screen ? (
        <>
          <p className="muted">
            Sign in to the bot's Google account below. Lumio saves the sign-in by itself as soon as Google accepts it (or press
            Done), and keeps only the sign-in, encrypted, for every meeting.
          </p>
          <iframe className="meet-google-screen" src={screen} title="Sign-in browser" allow="clipboard-read; clipboard-write" />
          <SigninTyper />
          <div className="meet-start-actions">
            <button type="button" className="btn small" disabled={!!busy} onClick={() => void act("finish", botGoogleFinish)}>
              {busy === "finish" ? "Saving…" : "Done"}
            </button>
            <button type="button" className="btn secondary small" disabled={!!busy} onClick={() => void act("cancel", botGoogleCancel)}>
              Cancel
            </button>
          </div>
        </>
      ) : null}
      {error ? <p className="error">{error}</p> : null}
    </div>
  );
}

/** Capitals and symbols can get lost on the live screen, so text typed here is typed into the sign-in browser exactly
 * as written. Hidden like a password field; nothing is kept. */
function SigninTyper() {
  const [text, setText] = useState("");
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  async function send(enter: boolean) {
    setBusy(true);
    setNote("");
    try {
      await botGoogleType(text, enter);
      setText("");
      setNote(enter ? "Typed and pressed Enter." : "Typed.");
    } catch (e: any) {
      setNote(e.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <form
      className="meet-google-type"
      onSubmit={(e) => {
        e.preventDefault();
        void send(true);
      }}
    >
      <span className="muted">
        Capitals or symbols not coming through? Click the box in the screen above, type here, and Lumio types it there exactly.
      </span>
      <span className="meet-start-actions">
        <input
          type={show ? "text" : "password"}
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="Text to type into the screen"
          autoComplete="off"
          maxLength={500}
          aria-label="Text to type into the sign-in screen"
        />
        <label className="muted">
          <input type="checkbox" checked={show} onChange={(e) => setShow(e.target.checked)} /> Show
        </label>
        <button type="button" className="btn secondary small" disabled={busy || !text} onClick={() => void send(false)}>
          Type
        </button>
        <button type="submit" className="btn secondary small" disabled={busy}>
          {text ? "Type + Enter" : "Press Enter"}
        </button>
      </span>
      {note ? <span className="muted">{note}</span> : null}
    </form>
  );
}

/** The consent check and the Start button. Recording only starts after the user confirms everyone knows. */
function PendingStart({
  title,
  source,
  meetingId,
  busy,
  setBusy,
  setError,
  onStarted,
}: {
  title: string;
  source: "mic" | "tab";
  meetingId?: string;
  busy: boolean;
  setBusy: (b: boolean) => void;
  setError: (s: string) => void;
  onStarted: (m: Meeting) => void;
}) {
  const [consent, setConsent] = useState(false);
  return (
    <>
      <label className="meet-consent">
        <input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
        <span>Everyone in this meeting knows it's being transcribed.</span>
      </label>
      <div className="meet-start-actions">
        <button
          type="button"
          className="btn"
          disabled={!consent || busy}
          onClick={async () => {
            setBusy(true);
            setError("");
            try {
              const m = await startMeeting({ title, source, consent: true, meeting_id: meetingId });
              onStarted({ ...m, source } as Meeting);
            } catch (e: any) {
              setError(e.message);
            } finally {
              setBusy(false);
            }
          }}
        >
          {busy ? "Starting…" : "Start listening"}
        </button>
      </div>
    </>
  );
}

function LiveMeeting({ meeting, enabled, onBack, onDone }: { meeting: Meeting; enabled: boolean; onBack: () => void; onDone: (m: Meeting) => void }) {
  const [m, setM] = useState<Meeting>(meeting);
  const [live, setLive] = useState(false);
  const [elapsed, setElapsed] = useState(meeting.seconds || 0);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [ending, setEnding] = useState(false);
  const [question, setQuestion] = useState("");
  const [asking, setAsking] = useState(false);
  const [source, setSource] = useState<"mic" | "tab">(meeting.source === "tab" ? "tab" : "mic");
  const [tabOk, setTabOk] = useState(false);
  const [hidden, setHidden] = useState(false);
  const transcriptEnd = useRef<HTMLDivElement>(null);
  const answersEnd = useRef<HTMLDivElement>(null);
  const isBot = m.source === "bot" && !!m.bot;
  const botLive = isBot && (BOT_LIVE.includes(m.bot?.state || "") || m.bot?.state === "scheduled");
  const planned = m.status === "planned" && !isBot;

  // A bot meeting: the transcript arrives on the server, so poll it. Once the bot has left, wait for the notes.
  useEffect(() => {
    if (!isBot) return;
    let stop = false;
    const tick = async () => {
      try {
        const next = await getMeeting(m.id);
        if (stop) return;
        if (next.status === "done") {
          onDone(next);
          return;
        }
        setM(next);
      } catch {
        /* try again on the next tick */
      }
    };
    const t = window.setInterval(() => void tick(), 4000);
    return () => {
      stop = true;
      window.clearInterval(t);
    };
  }, [isBot, m.id, onDone]);

  async function stopTheBot() {
    setEnding(true);
    setError("");
    try {
      const next = await stopBot(m.id);
      if (!next.bot) onBack();
      else setM(next);
    } catch (e: any) {
      setError(e.message);
      setEnding(false);
    }
  }

  const onClip = useCallback((r: { segment: any; asked: Asked | null; seconds: number }) => {
    setM((cur) => ({
      ...cur,
      transcript: r.segment ? [...cur.transcript.filter((s) => s.seq !== r.segment.seq), r.segment].sort((a, b) => a.seq - b.seq) : cur.transcript,
      questions: r.asked ? [...cur.questions, r.asked] : cur.questions,
    }));
  }, []);
  const onFatal = useCallback((msg: string) => setError(msg), []);
  const rec = useClipRecorder(onClip, onFatal);
  useWakeLock(live);

  useEffect(() => setTabOk(canShareTab()), []);
  useEffect(() => {
    if (!live) return;
    const t = window.setInterval(() => setElapsed(rec.elapsed()), 1000);
    return () => window.clearInterval(t);
  }, [live, rec]);
  useEffect(() => {
    // A block body: newer browsers return a Promise from scrollIntoView, and React would call it as the cleanup.
    transcriptEnd.current?.scrollIntoView({ block: "nearest" });
  }, [m.transcript.length]);
  useEffect(() => {
    // A block body: newer browsers return a Promise from scrollIntoView, and React would call it as the cleanup.
    answersEnd.current?.scrollIntoView({ block: "nearest" });
  }, [m.questions.length]);
  useEffect(() => {
    const onVis = () => setHidden(document.visibilityState === "hidden");
    document.addEventListener("visibilitychange", onVis);
    const warn = (e: BeforeUnloadEvent) => {
      if (rec.running()) {
        e.preventDefault();
        e.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", warn);
    return () => {
      document.removeEventListener("visibilitychange", onVis);
      window.removeEventListener("beforeunload", warn);
    };
  }, [rec]);

  async function listen(current: Meeting) {
    setError("");
    setNote("");
    try {
      const { stream, cleanup, note } = await openStream(current.source === "tab" ? "tab" : "mic");
      setNote(note);
      stream.getAudioTracks().forEach((t) => t.addEventListener("ended", () => rec.running() && void stop()));
      const nextSeq = current.transcript.reduce((n, s) => Math.max(n, s.seq + 1), 0);
      rec.begin(current.id, stream, cleanup, current.seconds || 0, nextSeq);
      setLive(true);
    } catch (e: any) {
      const name = e?.name || "";
      setError(
        name === "NotAllowedError"
          ? current.source === "tab"
            ? "Sharing was cancelled. Pick the call's tab (tick “Share tab audio”) or Entire screen (tick “Share system audio”)."
            : "Allow the microphone to start listening."
          : e?.message || "Couldn't start recording.",
      );
    }
  }

  async function stop() {
    setEnding(true);
    setLive(false);
    await rec.finish();
    try {
      onDone(await endMeeting(m.id));
    } catch (e: any) {
      setError(e.message);
      setEnding(false);
    }
  }

  async function ask(e: React.FormEvent) {
    e.preventDefault();
    const q = question.trim();
    if (!q) return;
    setAsking(true);
    setQuestion("");
    try {
      const a = await askMeeting(m.id, q);
      setM((cur) => ({ ...cur, questions: [...cur.questions, a] }));
    } catch (err: any) {
      setError(err.message);
      setQuestion(q);
    } finally {
      setAsking(false);
    }
  }

  // A meeting that was recording when the page was left: offer to continue or end it.
  const stale = m.status === "recording" && !live && !ending && !isBot;

  return (
    <div className="meet-live">
      <div className="meet-live-head">
        <button type="button" className="btn secondary small" onClick={onBack} disabled={live || ending}>
          ← Meetings
        </button>
        <div className="meet-live-title">
          <h1>{m.title}</h1>
          <span className="muted">
            {isBot ? (
              <>
                {m.bot?.state === "in_call" ? <span className="meet-dot" aria-hidden /> : null} {botLabel(m.bot)}
                {m.bot?.state === "scheduled" && m.bot.at ? ` (${new Date(m.bot.at).toLocaleString()})` : ""}
                {ending && !botLive ? " · writing notes…" : ""}
              </>
            ) : live ? (
              <>
                <span className="meet-dot" aria-hidden /> Listening · {clock(elapsed)}
                {rec.pending ? ` · ${rec.pending} clip${rec.pending > 1 ? "s" : ""} uploading` : ""}
              </>
            ) : planned ? (
              "Prepared from your calendar"
            ) : ending ? (
              "Writing notes…"
            ) : (
              `Paused · ${clock(m.seconds || 0)}`
            )}
          </span>
        </div>
        {live ? (
          <button type="button" className="btn danger" onClick={() => void stop()} disabled={ending}>
            End and write notes
          </button>
        ) : null}
        {botLive ? (
          <button type="button" className="btn danger" onClick={() => void stopTheBot()} disabled={ending}>
            {m.bot?.state === "scheduled" ? "Cancel the bot" : "Stop bot and write notes"}
          </button>
        ) : null}
      </div>

      {error ? <p className="error">{error}</p> : null}
      {isBot && m.bot?.note ? <p className={m.bot.state === "failed" || m.bot.state === "needs_signin" ? "error" : "notice"}>{m.bot.note}</p> : null}
      {isBot && (m.bot?.state === "failed" || m.bot?.state === "needs_signin") ? (
        <div className="meet-start-actions">
          <button
            type="button"
            className="btn secondary small"
            onClick={async () => {
              try {
                setM(await endMeeting(m.id));
              } catch (e: any) {
                setError(e.message);
              }
            }}
          >
            {m.transcript.length ? "End and write notes" : "Close this meeting"}
          </button>
        </div>
      ) : null}
      {rec.failing ? <p className="notice">{rec.failing}</p> : null}
      {note ? <p className="notice">{note}</p> : null}
      {live && hidden ? <p className="notice">Keep Lumio open: recording may stop while it's in the background.</p> : null}

      {planned || stale ? (
        <div className="card meet-start">
          {planned ? (
            <>
              <h2>Start listening when the meeting begins</h2>
              {!enabled ? <p className="muted">Transcription isn't set up on this server yet.</p> : null}
              <fieldset className="meet-sources">
                <legend>Listen through</legend>
                <label className={`meet-source${source === "mic" ? " on" : ""}`}>
                  <input type="radio" name="src" checked={source === "mic"} onChange={() => setSource("mic")} />
                  <span>
                    <strong>This device's microphone</strong>
                  </span>
                </label>
                {tabOk ? (
                  <label className={`meet-source${source === "tab" ? " on" : ""}`}>
                    <input type="radio" name="src" checked={source === "tab"} onChange={() => setSource("tab")} />
                    <span>
                      <strong>A call on this computer</strong>
                    </span>
                  </label>
                ) : null}
              </fieldset>
              <PendingStart
                title={m.title}
                source={source}
                meetingId={m.id}
                busy={ending}
                setBusy={setEnding}
                setError={setError}
                onStarted={(started) => {
                  const next = { ...m, ...started, transcript: m.transcript, questions: m.questions, brief: m.brief };
                  setM(next);
                  setEnding(false);
                  void listen(next);
                }}
              />
            </>
          ) : (
            <>
              <h2>This meeting stopped listening</h2>
              <p className="muted">The page was closed or reloaded. Continue where it left off, or end it and write the notes.</p>
              <div className="meet-start-actions">
                <button type="button" className="btn" onClick={() => void listen(m)}>
                  Continue listening
                </button>
                <button type="button" className="btn secondary" onClick={() => void stop()}>
                  End and write notes
                </button>
              </div>
            </>
          )}
        </div>
      ) : null}

      <div className="meet-live-grid">
        <section className="card meet-transcript" aria-label="Live transcript" aria-live="polite">
          <h2>Transcript</h2>
          {m.transcript.length === 0 ? (
            <p className="muted">{live ? "Listening… the first lines appear about 20 seconds in." : "Nothing recorded yet."}</p>
          ) : (
            <ol className="meet-lines">
              {m.transcript.map((s) => (
                <li key={s.seq}>
                  <time className="muted">{clock(s.at)}</time>
                  <span>{s.text}</span>
                </li>
              ))}
            </ol>
          )}
          <div ref={transcriptEnd} />
        </section>

        <aside className="meet-side">
          {m.brief ? (
            <details className="card meet-brief" open={planned}>
              <summary>Brief</summary>
              <Markdown text={m.brief} />
            </details>
          ) : null}
          <section className="card meet-ask" aria-label="Ask Lumio">
            <h2>Ask Lumio</h2>
            <p className="muted meet-hint">Only you see the answers. You can also say “Lumio, …?” out loud.</p>
            <ol className="meet-answers">
              {m.questions.map((x, i) => (
                <li key={i}>
                  <span className="meet-q">
                    {x.spoken ? <span className="meet-badge">Said</span> : null}
                    {x.q}
                  </span>
                  <span className="meet-a">{x.a}</span>
                </li>
              ))}
            </ol>
            <div ref={answersEnd} />
            <form className="meet-ask-form" onSubmit={ask}>
              <input
                value={question}
                placeholder={planned ? "Ask about this meeting…" : "e.g. What did they say about pricing?"}
                aria-label="Question for Lumio"
                maxLength={600}
                onChange={(e) => setQuestion(e.target.value)}
              />
              <button type="submit" className="btn small" disabled={asking || !question.trim()}>
                {asking ? "…" : "Ask"}
              </button>
            </form>
          </section>
        </aside>
      </div>
    </div>
  );
}

function MeetingNotes({ meeting, onBack, onChange, onDeleted }: { meeting: Meeting; onBack: () => void; onChange: (m: Meeting) => void; onDeleted: () => void }) {
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(false);
  const [title, setTitle] = useState(meeting.title);
  const [renaming, setRenaming] = useState(false);
  const n = meeting.notes || {};

  async function run(key: string, fn: () => Promise<void>) {
    setBusy(key);
    setError("");
    try {
      await fn();
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy("");
    }
  }

  return (
    <div className="meet-notes">
      <div className="meet-live-head">
        <button type="button" className="btn secondary small" onClick={onBack}>
          ← Meetings
        </button>
        <div className="meet-live-title">
          {renaming ? (
            <form
              className="meet-rename"
              onSubmit={(e) => {
                e.preventDefault();
                void run("rename", async () => {
                  await renameMeeting(meeting.id, title.trim() || meeting.title);
                  onChange({ ...meeting, title: title.trim() || meeting.title });
                  setRenaming(false);
                });
              }}
            >
              <input value={title} aria-label="Meeting name" maxLength={300} autoFocus onChange={(e) => setTitle(e.target.value)} />
              <button type="submit" className="btn small" disabled={busy === "rename"}>
                Save
              </button>
            </form>
          ) : (
            <h1>
              {meeting.title}{" "}
              <button type="button" className="link-btn" onClick={() => setRenaming(true)}>
                Rename
              </button>
            </h1>
          )}
          <span className="muted">
            {meeting.started_at ? new Date(meeting.started_at).toLocaleString() : ""}
            {meeting.seconds ? ` · ${duration(meeting.seconds)}` : ""}
            {meeting.bot ? ` · ${botLabel(meeting.bot)}${meeting.bot.note ? `: ${meeting.bot.note}` : ""}` : ""}
          </span>
        </div>
        <div className="meet-row-actions">
          <button
            type="button"
            className="btn secondary small"
            onClick={() =>
              void navigator.clipboard.writeText(notesMarkdown(meeting)).then(() => {
                setCopied(true);
                window.setTimeout(() => setCopied(false), 1600);
              })
            }
          >
            {copied ? "Copied" : "Copy notes"}
          </button>
          <button
            type="button"
            className="btn secondary small"
            disabled={!!busy}
            onClick={() => void run("notes", async () => onChange(await rewriteNotes(meeting.id)))}
          >
            {busy === "notes" ? "Writing…" : "Rewrite notes"}
          </button>
          <button
            type="button"
            className="btn secondary small danger-text"
            disabled={!!busy}
            onClick={() => {
              if (window.confirm("Delete this meeting, its transcript and notes? This can't be undone."))
                void run("delete", async () => {
                  await deleteMeeting(meeting.id);
                  onDeleted();
                });
            }}
          >
            Delete
          </button>
        </div>
      </div>
      {error ? <p className="error">{error}</p> : null}

      <div className="meet-live-grid">
        <div className="meet-notes-main">
          <section className="card">
            <h2>Summary</h2>
            {n.summary ? <p>{n.summary}</p> : <p className="muted">{meeting.transcript.length ? "No notes yet. Use Rewrite notes." : "Nothing was recorded."}</p>}
          </section>
          {n.action_items?.length ? (
            <section className="card">
              <h2>Action items</h2>
              <ul className="meet-actions">
                {n.action_items.map((a, i) => (
                  <li key={i}>
                    <span>{a.task}</span>
                    <span className="muted">
                      {a.owner || "No owner"}
                      {a.due ? ` · ${a.due}` : ""}
                    </span>
                  </li>
                ))}
              </ul>
            </section>
          ) : null}
          {n.decisions?.length ? (
            <section className="card">
              <h2>Decisions</h2>
              <ul>{n.decisions.map((d, i) => <li key={i}>{d}</li>)}</ul>
            </section>
          ) : null}
          {n.open_questions?.length ? (
            <section className="card">
              <h2>Open questions</h2>
              <ul>{n.open_questions.map((d, i) => <li key={i}>{d}</li>)}</ul>
            </section>
          ) : null}
          <details className="card meet-transcript">
            <summary>Transcript ({meeting.transcript.length} parts)</summary>
            <ol className="meet-lines">
              {meeting.transcript.map((s) => (
                <li key={s.seq}>
                  <time className="muted">{clock(s.at)}</time>
                  <span>{s.text}</span>
                </li>
              ))}
            </ol>
          </details>
        </div>
        <aside className="meet-side">
          {meeting.brief ? (
            <details className="card meet-brief">
              <summary>Brief</summary>
              <Markdown text={meeting.brief} />
            </details>
          ) : null}
          {meeting.questions.length ? (
            <section className="card meet-ask">
              <h2>Asked during the meeting</h2>
              <ol className="meet-answers">
                {meeting.questions.map((x, i) => (
                  <li key={i}>
                    <span className="meet-q">
                      {x.spoken ? <span className="meet-badge">Said</span> : null}
                      {x.q}
                    </span>
                    <span className="meet-a">{x.a}</span>
                  </li>
                ))}
              </ol>
            </section>
          ) : null}
        </aside>
      </div>
    </div>
  );
}
