"use client";

import { useEffect, useRef, useState } from "react";
import { apiError } from "../lib";
import { HELLO, label, useDeviceVoices, type Choice, type VoiceOptions } from "../talk/VoiceSettings";
import { SelectBox } from "../components/SelectBox";

// Images, video, voice input and spoken replies on the Models page (docs/MEDIA.md, docs/VOICE.md): whose key does each,
// with which model, and a button that tries it.

type Kind = "image" | "video";
type Source = { id: string; name: string; provider: string; models: string[]; model: string };
type Media = { choice: { key: string; model: string }; sources: Source[]; providers: string[] };
type Tried = { image: { preview_url?: string }; model: string; cost_usd: number; paid_by: string; fix?: string };
type Provider = { key: string; name: string; voice?: boolean };

async function call(path: string, init?: RequestInit) {
  const res = await fetch(path, { credentials: "include", headers: { "Content-Type": "application/json" }, ...init });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "That didn't work. Try again."));
  return data;
}

export function MediaKeys({ providers, keysVersion, onAdd }: { providers: Provider[]; keysVersion: string; onAdd: (provider: string) => void }) {
  const [media, setMedia] = useState<Record<Kind, Media> | null>(null);
  const [voice, setVoice] = useState<VoiceOptions | null>(null);
  const [cloud, setCloud] = useState<Choice[]>([]);
  const [busy, setBusy] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [tried, setTried] = useState<Tried | null>(null);
  const audio = useRef<HTMLAudioElement | null>(null);
  const device = useDeviceVoices();
  const speak = voice?.settings.speak || "device";

  async function run(name: string, work: () => Promise<void>) {
    setBusy(name);
    setErrors((e) => ({ ...e, [name]: "" }));
    try {
      await work();
    } catch (e: any) {
      setErrors((all) => ({ ...all, [name]: e.message }));
    } finally {
      setBusy("");
    }
  }

  useEffect(() => {
    void run("load", async () => {
      const [m, v] = await Promise.all([call("/api/models/media"), call("/api/voice/options")]);
      setMedia(m);
      setVoice(v);
    });
  }, [keysVersion]);

  useEffect(() => {
    if (window.location.hash === "#media" && media) document.getElementById("media")?.scrollIntoView();
  }, [media === null]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    let live = true;
    setCloud([]);
    if (speak === "device") return;
    call(`/api/voice/voices?speak=${encodeURIComponent(speak)}`)
      .then((d) => live && setCloud(d.voices || []))
      .catch((e) => live && setErrors((all) => ({ ...all, speak: e.message })));
    return () => {
      live = false;
    };
  }, [speak]);

  useEffect(() => () => {
    audio.current?.pause();
    window.speechSynthesis?.cancel();
  }, []);

  const choose = (kind: Kind, key: string, model = "") =>
    run(kind, async () => {
      setTried(null);
      const next = await call("/api/models/media", { method: "PUT", body: JSON.stringify({ kind, key, model }) });
      setMedia((m) => (m ? { ...m, ...next } : m));
    });
  const saveVoice = (name: string, patch: Partial<VoiceOptions["settings"]>) =>
    run(name, async () => setVoice(await call("/api/voice/settings", { method: "PUT", body: JSON.stringify(patch) })));
  const tryImage = () =>
    run("image", async () => {
      setTried(null);
      setTried(await call("/api/models/media/try", { method: "POST" }));
    });
  const hear = () =>
    run("speak", async () => {
      if (!voice) return;
      const s = voice.settings;
      if (s.speak === "device") {
        window.speechSynthesis?.cancel();
        const u = new SpeechSynthesisUtterance(HELLO);
        const v = window.speechSynthesis?.getVoices().find((x) => x.voiceURI === s.voice);
        if (v) u.voice = v;
        window.speechSynthesis?.speak(u);
        return;
      }
      const res = await fetch("/api/voice/speak", { method: "POST", credentials: "include", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: HELLO, speak: s.speak, voice: s.voice || cloud[0]?.id || "" }) });
      if (!res.ok) throw new Error(apiError(await res.json().catch(() => ({})), "Couldn't play the voice."));
      audio.current?.pause();
      audio.current = new Audio(URL.createObjectURL(await res.blob()));
      await audio.current.play();
    });

  const adds = (list: string[]) => (
    <div className="models-adds">
      {list.map((key) => (
        <button key={key} className="btn secondary small" type="button" onClick={() => onAdd(key)}>Add {providers.find((p) => p.key === key)?.name || key} key</button>
      ))}
    </div>
  );
  const problem = (name: string) => (errors[name] ? <div className="models-tried"><span className="err-inline" role="alert">{errors[name]}</span></div> : null);
  const main = (title: string, body: string) => (
    <div className="vault-item-main">
      <strong>{title}</strong>
      <span className="vault-item-meta">{body}</span>
    </div>
  );

  function mediaRow(kind: Kind) {
    const m = media![kind];
    const title = kind === "image" ? "Images" : "Video";
    if (!m.sources.length)
      return (
        <div className="models-choice models-media" key={kind}>
          {main(title, kind === "image" ? "Needs a key." : "Short clips with sound. Needs your own key; you approve the cost of each video.")}
          {adds(m.providers)}
        </div>
      );
    const now = m.sources.find((s) => s.id === m.choice.key) || m.sources[0];
    return (
      <div className="models-choice models-media" key={kind}>
        {main(title, kind === "image" ? "Ask for a picture in any chat, or pick Create image under +. Try it makes one small picture, for a few cents." : "Ask for a short clip in any chat. You approve the cost first.")}
        <label className="vault-field">
          <span>Key</span>
          <SelectBox aria-label="Key" value={m.choice.key} disabled={!!busy} onChange={(e) => void choose(kind, e.target.value)}>
            <option value="">Automatic ({m.sources[0].name})</option>
            {m.sources.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </SelectBox>
        </label>
        <label className="vault-field">
          <span>Model</span>
          <SelectBox aria-label="Model" value={m.choice.model} disabled={!!busy || !m.choice.key || !now.models.length} onChange={(e) => void choose(kind, m.choice.key, e.target.value)}>
            <option value="">Newest ({now.model})</option>
            {now.models.map((x) => <option key={x} value={x}>{x}</option>)}
          </SelectBox>
        </label>
        {kind === "image" ? <button className="btn secondary small" type="button" disabled={!!busy} onClick={() => void tryImage()}>{busy === "image" ? "Making it…" : "Try it"}</button> : <span />}
        {problem(kind)}
        {kind === "image" && tried ? (
          <div className="models-tried">
            {tried.image.preview_url ? <img src={tried.image.preview_url} alt="The test picture: a paper boat on a lake" /> : null}
            <span className="muted">Works with {tried.model}. This picture cost about ${tried.cost_usd.toFixed(3)}, paid by {tried.paid_by.replace("the user's own", "your")}.</span>
            {tried.fix ? <span className="err-inline">Another key was tried first and refused. {tried.fix}</span> : null}
          </div>
        ) : null}
      </div>
    );
  }

  const voices = speak === "device" ? device : cloud;
  return (
    <section id="media" style={{ scrollMarginTop: 72 }}>
      <div className="vault-list-head">
        <h2>Images, video and voice</h2>
        <button className="btn secondary small" type="button" onClick={() => onAdd("openai")}>Add a key</button>
      </div>
      {errors.load ? <p className="err">{errors.load}</p> : null}
      {media && voice && providers.length ? (
        <>
          <div className="vault-list models-choices">
            {mediaRow("image")}
            {mediaRow("video")}
            <div className="models-choice models-media">
              {main("Voice to text", "The microphone in the message box, and what you say when you talk with an agent.")}
              {voice.listen.length ? (
                <label className="vault-field">
                  <span>Key</span>
                  <SelectBox aria-label="Key" value={voice.settings.listen} disabled={!!busy} onChange={(e) => void saveVoice("listen", { listen: e.target.value })}>
                    {voice.listen.map((c) => <option key={c.id} value={c.id}>{label(c)}</option>)}
                  </SelectBox>
                </label>
              ) : adds(["openai"])}
              {problem("listen")}
            </div>
            <div className="models-choice models-media">
              {main("Text to voice", "How agents sound when they answer aloud. This device's voices are free.")}
              <label className="vault-field">
                <span>Key</span>
                <SelectBox aria-label="Key" value={speak} disabled={!!busy} onChange={(e) => void saveVoice("speak", { speak: e.target.value, voice: "" })}>
                  {voice.speak.map((c) => <option key={c.id} value={c.id}>{label(c)}</option>)}
                </SelectBox>
              </label>
              <label className="vault-field">
                <span>Voice</span>
                <SelectBox aria-label="Voice" value={voice.settings.voice} disabled={!!busy} onChange={(e) => void saveVoice("speak", { voice: e.target.value })}>
                  <option value="">Default</option>
                  {voices.map((c) => <option key={c.id} value={c.id}>{label(c)}</option>)}
                </SelectBox>
              </label>
              <button className="btn secondary small" type="button" disabled={!!busy} onClick={() => void hear()}>{busy === "speak" ? "Wait…" : "Hear it"}</button>
              {problem("speak")}
            </div>
            <div className="models-choice models-media">
              {main("Live conversation", voice.live.length ? "Ready: open a chat, press the talk button, then choose Live in its settings." : "Talk naturally and interrupt at any time. Needs your own OpenAI key.")}
              {voice.live.length ? null : adds(["openai"])}
            </div>
          </div>
          <p className="faint models-note">
            One key can do several of these: Gemini and xAI make images, videos and speech. ElevenLabs and Deepgram are for voice only. Your provider bills
            what your key does. Lumio uses the newest model each key has.
          </p>
        </>
      ) : errors.load ? null : <p className="muted">Loading…</p>}
    </section>
  );
}
