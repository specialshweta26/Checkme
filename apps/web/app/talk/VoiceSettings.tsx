"use client";

import { useEffect, useRef, useState } from "react";
import css from "./talk.module.css";
import { SelectBox } from "../components/SelectBox";

export type Choice = { id: string; name: string; detail: string };
export type VoiceOptions = {
  settings: { mode: string; listen: string; speak: string; voice: string; live_key: string; live_voice: string; speed: number };
  listen: Choice[];
  speak: Choice[];
  live: Choice[];
  live_voices: Choice[];
  piece: number; // the longest text the chosen service takes at once
};

export const HELLO = "Hi, this is how I'll sound when we talk.";

export function label(c: Choice) {
  return c.detail ? `${c.name} · ${c.detail}` : c.name;
}

/** The voices of this device, once the browser has loaded them. */
export function useDeviceVoices() {
  const [voices, setVoices] = useState<Choice[]>([]);
  useEffect(() => {
    const synth = window.speechSynthesis;
    if (!synth) return;
    const home = (navigator.language || "en").slice(0, 2);
    const load = () =>
      setVoices(
        synth
          .getVoices()
          .map((v) => ({ id: v.voiceURI, name: v.name, detail: v.lang }))
          .sort((a, b) => Number(b.detail.startsWith(home)) - Number(a.detail.startsWith(home)) || a.name.localeCompare(b.name)),
      );
    load();
    synth.addEventListener("voiceschanged", load);
    return () => synth.removeEventListener("voiceschanged", load);
  }, []);
  return voices;
}

/** Who listens, who speaks and with which voice. Saved as it changes. */
export function VoiceSettings({ options, onChange, onDone }: { options: VoiceOptions; onChange: (o: VoiceOptions) => void; onDone: () => void }) {
  const s = options.settings;
  const device = useDeviceVoices();
  const [cloud, setCloud] = useState<Choice[]>([]);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const audio = useRef<HTMLAudioElement | null>(null);
  const latest = useRef(options);
  latest.current = options;

  useEffect(() => () => {
    audio.current?.pause();
    window.speechSynthesis?.cancel();
  }, []);

  useEffect(() => {
    if (s.speak === "device") return setCloud([]);
    let gone = false;
    setCloud([]);
    setBusy("voices");
    fetch(`/api/voice/voices?speak=${encodeURIComponent(s.speak)}`, { credentials: "include" })
      .then(async (r) => {
        const d = await r.json().catch(() => ({}));
        if (gone) return;
        if (!r.ok) return setError(typeof d.detail === "string" ? d.detail : "Couldn't load the voices.");
        setCloud(d.voices || []);
      })
      .catch(() => !gone && setError("Couldn't load the voices."))
      .finally(() => !gone && setBusy(""));
    return () => {
      gone = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [s.speak]);

  async function save(patch: Partial<VoiceOptions["settings"]>) {
    setError("");
    const before = latest.current;
    onChange({ ...before, settings: { ...before.settings, ...patch } });
    const res = await fetch("/api/voice/settings", {
      method: "PUT",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    }).catch(() => null);
    const data = res ? await res.json().catch(() => ({})) : {};
    if (res?.ok) return onChange(data);
    onChange(before);
    setError(typeof data.detail === "string" ? data.detail : "That didn't save. Try again.");
  }

  async function hear() {
    setError("");
    if (s.speak === "device") {
      window.speechSynthesis?.cancel();
      const u = new SpeechSynthesisUtterance(HELLO);
      const v = window.speechSynthesis?.getVoices().find((x) => x.voiceURI === s.voice);
      if (v) u.voice = v;
      u.rate = s.speed;
      window.speechSynthesis?.speak(u);
      return;
    }
    setBusy("hear");
    const res = await fetch("/api/voice/speak", {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: HELLO, speak: s.speak, voice: s.voice || cloud[0]?.id || "" }),
    }).catch(() => null);
    setBusy("");
    if (!res?.ok) {
      const d = res ? await res.json().catch(() => ({})) : {};
      return setError(typeof d.detail === "string" ? d.detail : "Couldn't play the voice.");
    }
    audio.current?.pause();
    audio.current = new Audio(URL.createObjectURL(await res.blob()));
    audio.current.playbackRate = s.speed;
    void audio.current.play().catch(() => setError("The browser didn't allow the sound. Press Hear it again."));
  }

  const isLive = s.mode === "live";
  const voices = s.speak === "device" ? device : cloud;
  return (
    <div className={css.settings}>
      <div className={css.modes} role="radiogroup" aria-label="Kind of conversation">
        <button type="button" role="radio" aria-checked={!isLive} onClick={() => save({ mode: "turns" })}>
          <strong>Turn by turn</strong>
          <small>You talk, your agent answers aloud. Works with any model and voice.</small>
        </button>
        <button type="button" role="radio" aria-checked={isLive} disabled={!options.live.length} onClick={() => save({ mode: "live" })}>
          <strong>Live</strong>
          <small>{options.live.length ? "A natural, running conversation. You can cut in any time." : "Needs your own OpenAI key."}</small>
        </button>
      </div>
      {isLive ? (
        <>
          {options.live.length > 1 ? <Pick name="OpenAI key" value={s.live_key} rows={options.live} onPick={(live_key) => save({ live_key })} /> : null}
          <Pick name="Voice" value={s.live_voice} rows={options.live_voices} onPick={(live_voice) => save({ live_voice })} />
          <p className={css.note}>OpenAI bills live time to your key by the minute, on top of your agent&apos;s own model. It goes on standby when you are quiet, and ends when you pause or close.</p>
        </>
      ) : (
        <>
          <Pick name="Listens" value={s.listen} rows={options.listen} onPick={(listen) => save({ listen })} />
          <Pick name="Speaks" value={s.speak} rows={options.speak} onPick={(speak) => save({ speak, voice: "" })} />
          <Pick name="Voice" value={s.voice} rows={[{ id: "", name: busy === "voices" ? "Loading…" : "Default", detail: "" }, ...voices]} onPick={(voice) => save({ voice })} />
          <label className={css.field}>
            <span>Speed</span>
            <input type="range" min={0.7} max={1.5} step={0.1} value={s.speed} aria-valuetext={`${s.speed}×`} onChange={(e) => save({ speed: Number(e.target.value) })} />
            <em>{s.speed.toFixed(1)}×</em>
          </label>
          <button type="button" className={css.wide} disabled={!!busy} onClick={() => void hear()}>{busy === "hear" ? "Loading…" : "Hear it"}</button>
        </>
      )}
      {error ? <p className={css.error} role="alert">{error}</p> : null}
      <p className={css.note}>
        Add an ElevenLabs, Deepgram, Groq or OpenAI key in <a href="/models">Models and keys</a> for more voices. Recordings aren&apos;t kept.
      </p>
      <button type="button" className={`${css.wide} ${css.main}`} onClick={onDone}>Done</button>
    </div>
  );
}

function Pick({ name, value, rows, onPick }: { name: string; value: string; rows: Choice[]; onPick: (id: string) => void }) {
  return (
    <label className={css.field}>
      <span>{name}</span>
      <SelectBox aria-label={`${name}`} value={value} onChange={(e) => onPick(e.target.value)}>
        {rows.map((r) => (
          <option key={r.id} value={r.id}>{label(r)}</option>
        ))}
      </SelectBox>
    </label>
  );
}
