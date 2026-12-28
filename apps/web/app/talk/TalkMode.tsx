"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { isLumioDesktop } from "../lib";
import { Ear, Live, Mouth, speakable, type Heard } from "./engine";
import { VoiceSettings, type VoiceOptions } from "./VoiceSettings";
import css from "./talk.module.css";

// Talking with an agent (docs/VOICE.md). What the user says goes into the open chat as a normal message, so the agent,
// its model, memory, tools and approvals are the ones the chat has; the answer is read aloud. "Turn by turn" records,
// sends and speaks; "Live" is a running conversation with GPT-Live, which hands the work to the same chat.

type Msg = { role: string; content: string; meta?: any };
type Phase = "starting" | "listening" | "hearing" | "reading" | "working" | "speaking" | "paused" | "stopped";

const STATUS: Record<Phase, string> = {
  starting: "Connecting…",
  listening: "Listening",
  hearing: "I'm hearing you",
  reading: "Got it…",
  working: "Working on it…",
  speaking: "Speaking",
  paused: "Paused",
  stopped: "",
};

/** Whether this browser or app can hold a conversation. An older desktop app has no microphone access. */
export function canTalk() {
  return (
    typeof window !== "undefined" &&
    (!isLumioDesktop() || ((window as any).__lumioDesktopCaps || []).includes("microphone")) &&
    !!navigator.mediaDevices?.getUserMedia &&
    typeof MediaRecorder !== "undefined"
  );
}

/** Phones only let a page speak after a tap: call this in the tap that opens the conversation. */
export function allowSpeech() {
  window.speechSynthesis?.speak(new SpeechSynthesisUtterance(""));
}

function lastReply(messages: Msg[]) {
  const last = messages[messages.length - 1];
  if (!last || last.role !== "assistant" || last.meta?.in_progress) return null;
  return { key: `${messages.length}:${last.content}`, text: last.content };
}

export function TalkMode({
  agent,
  sessionId,
  messages,
  busy,
  asking,
  onSay,
  onStop,
  onClose,
}: {
  agent: { id: string; name: string };
  sessionId: string | null;
  messages: Msg[];
  busy: boolean;
  asking: boolean; // an action waits for the user's yes
  onSay: (text: string) => void;
  onStop: () => void;
  onClose: () => void;
}) {
  const [phase, setPhaseState] = useState<Phase>("starting");
  const [options, setOptions] = useState<VoiceOptions | null>(null);
  const [error, setError] = useState("");
  const [heard, setHeard] = useState("");
  const [said, setSaid] = useState("");
  const [settingsOpen, setSettingsOpen] = useState(false);
  const orb = useRef<HTMLDivElement | null>(null);
  const panel = useRef<HTMLDivElement | null>(null);
  const phaseRef = useRef<Phase>("starting");
  const ear = useRef<Ear | null>(null);
  const mouth = useRef<Mouth | null>(null);
  const live = useRef<Live | null>(null);
  const liveAsk = useRef<string | null>(null);
  const liveTurn = useRef<"" | "user" | "agent">("");
  const liveQuiet = useRef(0);
  const handled = useRef(lastReply(messages)?.key || "");
  const opts = useRef<VoiceOptions | null>(null);
  const props = useRef({ onSay, sessionId, busy });
  props.current = { onSay, sessionId, busy };

  const setPhase = useCallback((p: Phase) => {
    phaseRef.current = p;
    setPhaseState(p);
  }, []);

  const listen = useCallback(() => {
    setPhase("listening");
    ear.current?.listen(() => setPhase("hearing"), (h) => void read(h));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function read(h: Heard) {
    setPhase("reading");
    const form = new FormData();
    form.append("audio", h.blob, "voice");
    form.append("seconds", String(Math.round(h.seconds)));
    form.append("language", navigator.language || "");
    const res = await fetch("/api/voice/transcribe", { method: "POST", credentials: "include", body: form }).catch(() => null);
    const data = res ? await res.json().catch(() => ({})) : {};
    if (phaseRef.current !== "reading") return; // paused or closed meanwhile
    if (!res?.ok) {
      setError(typeof data.detail === "string" ? data.detail : "Couldn't hear that. Check your connection and say it again.");
      return listen();
    }
    const text = String(data.text || "").trim();
    if (!text) return listen();
    setError("");
    setHeard(text);
    setSaid("");
    setPhase("working");
    props.current.onSay(text);
  }

  const speak = useCallback(
    async (text: string) => {
      const o = opts.current;
      if (!o || !mouth.current) return;
      setSaid(text);
      setPhase("speaking");
      // The device's own voice isn't filtered out of the microphone, so only a tap interrupts it.
      if (o.settings.speak === "device") ear.current?.stop();
      else ear.current?.watch(() => { mouth.current?.stop(); });
      try {
        await mouth.current.say(text, { source: o.settings.speak, voice: o.settings.voice, speed: o.settings.speed, piece: o.piece });
      } catch (e) {
        if ((e as Error).name !== "AbortError") setError((e as Error).message);
      }
      if (phaseRef.current === "speaking") listen();
    },
    [listen, setPhase],
  );

  const begin = useCallback(
    async (o: VoiceOptions) => {
      setError("");
      setPhase("starting");
      if (!ear.current) {
        ear.current = new Ear((level) => orb.current?.style.setProperty("--level", String(Math.min(1, level * 9))));
        mouth.current = new Mouth(ear.current.ctx);
      }
      const mine = ear.current;
      try {
        if (!mine.stream) await mine.open();
      } catch {
        setPhase("stopped");
        return setError("Lumio needs your microphone to talk. Allow it for this site, then press Start.");
      }
      if (ear.current !== mine) return mine.close(); // closed while the permission question was up
      if (o.settings.mode !== "live") return listen();
      const l = new Live({
        onReady: () => setPhase("listening"),
        onHeard: (t) => {
          setPhase("hearing");
          const same = liveTurn.current === "user"; // read now: React runs the update later
          setHeard((h) => (same ? h + t : t));
          liveTurn.current = "user";
        },
        onSaid: (t) => {
          setPhase("speaking");
          const same = liveTurn.current === "agent";
          setSaid((s) => (same ? s + t : t));
          liveTurn.current = "agent";
          window.clearTimeout(liveQuiet.current);
          liveQuiet.current = window.setTimeout(() => {
            if (live.current && phaseRef.current === "speaking") setPhase(props.current.busy ? "working" : "listening");
          }, 1500);
        },
        onAsk: (id, words) => {
          liveAsk.current = id;
          setPhase("working");
          props.current.onSay(words);
        },
        onEnd: (why) => {
          if (live.current !== l) return;
          live.current = null;
          setPhase("stopped");
          if (why) setError(why);
        },
      });
      live.current = l;
      try {
        await l.start(mine.stream!, agent.id, props.current.sessionId);
      } catch (e) {
        live.current = null;
        l.close();
        setPhase("stopped");
        setError((e as Error).message);
      }
    },
    [agent.id, listen, setPhase],
  );

  // Open: read the settings and start. Close: let go of the microphone, the voice and the live session.
  useEffect(() => {
    let gone = false;
    fetch("/api/voice/options", { credentials: "include" })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error())))
      .then((o: VoiceOptions) => {
        if (gone) return;
        opts.current = o;
        setOptions(o);
        if (!o.listen.length && !o.live.length) {
          setPhase("stopped");
          setSettingsOpen(true);
          return;
        }
        void begin(o);
      })
      .catch(() => {
        if (gone) return;
        setPhase("stopped");
        setError("Couldn't load voice settings. Try again.");
      });
    return () => {
      gone = true;
      window.clearTimeout(liveQuiet.current);
      phaseRef.current = "stopped";
      mouth.current?.stop();
      live.current?.close();
      live.current = null;
      ear.current?.close();
      ear.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // The agent's answer: from this turn, or later from background work it started.
  useEffect(() => {
    if (busy) {
      if (["listening", "speaking", "reading"].includes(phaseRef.current) && !live.current) {
        ear.current?.stop();
        setPhase("working");
      }
      return;
    }
    const reply = lastReply(messages);
    if (!reply || reply.key === handled.current) return;
    if (["paused", "stopped", "starting"].includes(phaseRef.current) || settingsOpen) {
      handled.current = reply.key;
      return;
    }
    if (["hearing", "reading"].includes(phaseRef.current) && !live.current) return; // let the user finish; it is read after
    handled.current = reply.key;
    const text = speakable(reply.text) || "Done. The details are on your screen.";
    if (live.current) {
      live.current.answer(liveAsk.current, text);
      liveAsk.current = null;
      liveTurn.current = "";
      setSaid(text);
    } else void speak(text);
  }, [busy, messages, phase, settingsOpen, speak, setPhase]);

  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") (settingsOpen ? closeSettings : onClose)();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  });
  useEffect(() => panel.current?.focus(), []);

  function pause() {
    mouth.current?.stop();
    ear.current?.stop();
    if (live.current) {
      const l = live.current;
      live.current = null;
      l.close();
    }
    setPhase("paused");
  }

  function interrupt() {
    if (phase === "working") onStop();
    mouth.current?.stop();
    if (!live.current) listen();
  }

  function openSettings() {
    pause();
    setSettingsOpen(true);
  }

  function closeSettings() {
    setSettingsOpen(false);
    if (opts.current && (opts.current.listen.length || opts.current.live.length)) void begin(opts.current);
  }

  const resting = phase === "paused" || phase === "stopped";
  const canInterrupt = !options || options.settings.mode !== "live" ? phase === "speaking" || phase === "working" : phase === "working" && busy;
  return createPortal(
    <div className={css.screen} role="dialog" aria-modal="true" aria-label={`Talk to ${agent.name}`} ref={panel} tabIndex={-1}>
      <header className={css.top}>
        <button type="button" className={css.round} aria-label={settingsOpen ? "Back to the conversation" : "Voice settings"} onClick={settingsOpen ? closeSettings : openSettings}>
          {settingsOpen ? <Icon d="M14.5 5.5 8 12l6.5 6.5" /> : <Icon d="M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4" />}
        </button>
        <strong>{settingsOpen ? "Voice settings" : agent.name}</strong>
        <button type="button" className={css.round} aria-label="End the conversation" onClick={onClose}>
          <Icon d="m6 6 12 12M18 6 6 18" />
        </button>
      </header>
      {settingsOpen && options ? (
        <VoiceSettings
          options={options}
          onChange={(o) => {
            opts.current = o;
            setOptions(o);
          }}
          onDone={closeSettings}
        />
      ) : (
        <>
          <div className={css.middle}>
            <div className={`${css.orb} ${css[phase] || ""}`} ref={orb} aria-hidden>
              <span />
            </div>
            <p className={css.status} role="status">{asking && phase === "listening" ? "Say yes to go ahead, or no" : STATUS[phase]}</p>
            {error ? <p className={css.error} role="alert">{error}</p> : null}
            <div className={css.words}>
              {heard ? <p className={css.heard}>{heard}</p> : null}
              {said ? <p className={css.said}>{said}</p> : null}
              {!heard && !said && !error && phase === "listening" ? <p className={css.heard}>Just start talking.</p> : null}
            </div>
          </div>
          <footer className={css.bottom}>
            {canInterrupt ? (
              <button type="button" className={css.wide} onClick={interrupt}>{phase === "working" ? "Stop" : "Interrupt"}</button>
            ) : null}
            <button type="button" className={`${css.wide} ${resting ? css.main : ""}`} disabled={phase === "starting" || !options} onClick={() => (resting && options ? void begin(options) : pause())}>
              {phase === "stopped" ? "Start" : phase === "paused" ? "Resume" : "Pause"}
            </button>
          </footer>
        </>
      )}
    </div>,
    document.body,
  );
}

function Icon({ d }: { d: string }) {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" aria-hidden>
      <path d={d} stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
