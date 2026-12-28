// The sound side of a voice conversation (docs/VOICE.md): hearing when someone starts and stops talking, and saying an
// answer piece by piece. No UI here.

const TICK = 50;
const QUIET_MS = 1100; // a pause this long ends what the user was saying
const MAX_MS = 90_000;
const RESTART_MS = 15_000; // nothing said: start the recording again so it doesn't grow

function recorderType(): string {
  const types = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg"];
  return types.find((t) => typeof MediaRecorder !== "undefined" && MediaRecorder.isTypeSupported(t)) || "";
}

export type Heard = { blob: Blob; seconds: number };

/** The microphone. ``listen`` records one thing the user says; ``watch`` only notices that they started talking. */
export class Ear {
  stream: MediaStream | null = null;
  ctx: AudioContext;
  private analyser: AnalyserNode | null = null;
  private samples = new Float32Array(1024);
  private timer = 0;
  private recorder: MediaRecorder | null = null;
  private floor = 0.008;

  /** Call from a click: phones only allow sound that starts with a tap. */
  constructor(private onLevel: (level: number) => void) {
    const Ctx = window.AudioContext || (window as any).webkitAudioContext;
    this.ctx = new Ctx();
    void this.ctx.resume();
  }

  async open() {
    this.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    this.analyser = this.ctx.createAnalyser();
    this.analyser.fftSize = 1024;
    this.ctx.createMediaStreamSource(this.stream).connect(this.analyser);
  }

  private level() {
    if (!this.analyser) return 0;
    this.analyser.getFloatTimeDomainData(this.samples);
    let sum = 0;
    for (const s of this.samples) sum += s * s;
    return Math.sqrt(sum / this.samples.length);
  }

  /** Follow the room: the quiet level falls fast and rises slowly, so a fan doesn't count as speech. */
  private loud(level: number, least: number, times: number) {
    this.floor += (level - this.floor) * (level < this.floor ? 0.2 : 0.004);
    return level > Math.max(least, this.floor * times);
  }

  listen(onStart: () => void, onDone: (heard: Heard) => void) {
    this.stop();
    if (!this.stream) return;
    const type = recorderType();
    let chunks: Blob[] = [];
    let began = Date.now();
    let loudTicks = 0;
    let speaking = false;
    let lastLoud = 0;
    const record = () => {
      chunks = [];
      began = Date.now();
      const r = new MediaRecorder(this.stream!, type ? { mimeType: type } : undefined);
      r.ondataavailable = (e) => e.data.size && this.recorder === r && chunks.push(e.data);
      r.start();
      this.recorder = r;
    };
    record();
    this.timer = window.setInterval(() => {
      const level = this.level();
      this.onLevel(level);
      const now = Date.now();
      if (this.loud(level, 0.012, 2.6)) {
        loudTicks += 1;
        lastLoud = now;
        if (!speaking && loudTicks >= 3) {
          speaking = true;
          onStart();
        }
      } else if (!speaking) loudTicks = 0;
      if (speaking ? now - lastLoud > QUIET_MS || now - began > MAX_MS : false) {
        window.clearInterval(this.timer);
        const r = this.recorder!;
        r.onstop = () => {
          if (this.recorder !== r) return; // stopped by the user meanwhile
          this.recorder = null;
          onDone({ blob: new Blob(chunks, { type: (r.mimeType || type || "audio/webm").split(";")[0] }), seconds: (now - began) / 1000 });
        };
        r.stop();
      } else if (!speaking && now - began > RESTART_MS) {
        const old = this.recorder;
        record();
        old?.stop();
      }
    }, TICK);
  }

  /** While Lumio talks: a clear voice near the microphone interrupts it. */
  watch(onVoice: () => void) {
    this.stop();
    let ticks = 0;
    this.timer = window.setInterval(() => {
      const level = this.level();
      this.onLevel(level);
      ticks = this.loud(level, 0.05, 5) ? ticks + 1 : 0;
      if (ticks >= 6) onVoice();
    }, TICK);
  }

  stop() {
    window.clearInterval(this.timer);
    const r = this.recorder;
    this.recorder = null;
    if (r && r.state !== "inactive") r.stop();
    this.onLevel(0);
  }

  close() {
    this.stop();
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
    void this.ctx.close().catch(() => undefined);
  }
}

const MOST = 1400;

/** An answer as someone would say it: no markdown, links, tables or code; a long one ends by pointing at the screen. */
export function speakable(markdown: string): string {
  let seen = "";
  const text = markdown
    .replace(/```[\s\S]*?(```|$)/g, () => ((seen = "The code is on your screen."), "\n"))
    .replace(/^\s*\|.*$/gm, () => ((seen = "The table is on your screen."), ""))
    .replace(/!\[[^\]]*\]\([^)]*\)/g, "")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/https?:\/\/\S+/g, "")
    .replace(/<[^>\n]+>/g, "")
    .replace(/^\s*#{1,6}\s*(.+?)[.:]?\s*$/gm, "$1.")
    .replace(/^\s*(?:[-*+•]|\d+[.)])\s+(.+?)([.!?:;,]?)\s*$/gm, (_, line, end) => `${line}${end || "."}`)
    .replace(/[*_`~>]+/g, (m) => (m.includes("_") && m.length === 1 ? " " : ""))
    .replace(/\p{Extended_Pictographic}|\uFE0F/gu, "")
    .replace(/\s+/g, " ")
    .trim();
  if (text.length <= MOST) return [text, seen].filter(Boolean).join(" ");
  const cut = text.slice(0, MOST);
  const end = Math.max(cut.lastIndexOf(". "), cut.lastIndexOf("? "), cut.lastIndexOf("! "), cut.lastIndexOf("। "));
  return `${end > 200 ? cut.slice(0, end + 1) : cut} The rest is on your screen.`;
}

/** Whole sentences grouped up to ``size`` characters. With ``quick`` the first piece is one sentence, so the voice starts sooner. */
export function pieces(text: string, size: number, quick = true): string[] {
  const out: string[] = [];
  let now = "";
  for (const sentence of text.match(/[^.!?।。！？]+[.!?।。！？]*\s*|[.!?।。！？]+\s*/g) || []) {
    for (let rest = sentence; rest; ) {
      let part = rest;
      if (part.length > size) {
        const space = rest.lastIndexOf(" ", size);
        part = rest.slice(0, space > 40 ? space + 1 : size);
      }
      rest = rest.slice(part.length);
      if (now && (now.length + part.length > size || (quick && !out.length))) {
        out.push(now.trim());
        now = "";
      }
      now += part;
    }
  }
  if (now.trim()) out.push(now.trim());
  return out.filter(Boolean);
}

export type Speaker = { source: string; voice: string; speed: number; piece: number };

/** Says one answer at a time. ``say`` resolves true when it finished and false when it was stopped. */
export class Mouth {
  private run = 0;
  private node: AudioBufferSourceNode | null = null;
  private wake: (() => void) | null = null;
  private fetching: AbortController | null = null;

  constructor(private ctx: AudioContext) {}

  async say(text: string, how: Speaker): Promise<boolean> {
    this.stop();
    const run = this.run;
    const parts = pieces(text, how.source === "device" ? 220 : how.piece);
    if (how.source === "device") {
      for (const part of parts) {
        await this.device(part, how);
        if (run !== this.run) return false;
      }
      return true;
    }
    const abort = new AbortController();
    this.fetching = abort;
    let next = this.load(parts[0], abort.signal);
    for (let i = 0; i < parts.length; i += 1) {
      const buffer = await next;
      if (run !== this.run) return false;
      if (i + 1 < parts.length) {
        next = this.load(parts[i + 1], abort.signal);
        next.catch(() => undefined); // read on the next turn of the loop
      }
      await this.play(buffer, how.speed);
      if (run !== this.run) return false;
    }
    return true;
  }

  private async load(text: string, signal: AbortSignal): Promise<AudioBuffer> {
    const res = await fetch("/api/voice/speak", {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
      signal,
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(typeof data.detail === "string" ? data.detail : "Couldn't speak the answer.");
    }
    return this.ctx.decodeAudioData(await res.arrayBuffer());
  }

  private play(buffer: AudioBuffer, speed: number) {
    return new Promise<void>((done) => {
      const node = this.ctx.createBufferSource();
      node.buffer = buffer;
      node.playbackRate.value = speed;
      node.connect(this.ctx.destination);
      node.onended = () => done();
      this.node = node;
      this.wake = done;
      void this.ctx.resume();
      node.start();
    });
  }

  private device(text: string, how: Speaker) {
    return new Promise<void>((done) => {
      const synth = window.speechSynthesis;
      if (!synth) return done();
      const u = new SpeechSynthesisUtterance(text);
      const voice = synth.getVoices().find((v) => v.voiceURI === how.voice);
      if (voice) {
        u.voice = voice;
        u.lang = voice.lang;
      }
      u.rate = how.speed;
      u.onend = () => done();
      u.onerror = () => done();
      this.wake = done;
      synth.speak(u);
    });
  }

  stop() {
    this.run += 1;
    this.fetching?.abort();
    this.fetching = null;
    try {
      this.node?.stop();
    } catch {
      /* already ended */
    }
    this.node = null;
    window.speechSynthesis?.cancel();
    this.wake?.();
    this.wake = null;
  }
}

type LiveHooks = {
  onReady: () => void;
  onHeard: (text: string) => void;
  onSaid: (text: string) => void;
  onAsk: (id: string, words: string) => void;
  onEnd: (error?: string) => void;
};

/** A live conversation over WebRTC (OpenAI GPT-Live). It hands work over with ``onAsk``; ``answer`` gives it the result. */
export class Live {
  private pc = new RTCPeerConnection();
  private channel: RTCDataChannel | null = null;
  private audio = new Audio();
  private heard = ""; // since the last hand-over
  private ended = false;
  private n = 0;

  constructor(private hooks: LiveHooks) {}

  async start(stream: MediaStream, agentId: string, sessionId: string | null) {
    this.audio.autoplay = true;
    this.pc.ontrack = (e) => {
      this.audio.srcObject = new MediaStream([e.track]);
      void this.audio.play().catch(() => undefined);
    };
    stream.getAudioTracks().forEach((t) => this.pc.addTrack(t, stream));
    const channel = this.pc.createDataChannel("oai-events");
    this.channel = channel;
    channel.onmessage = ({ data }) => this.event(JSON.parse(data));
    channel.onclose = () => this.finish("The live conversation was disconnected.");
    await this.pc.setLocalDescription(await this.pc.createOffer());
    await this.gathered();
    const res = await fetch("/api/voice/live", {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sdp: this.pc.localDescription?.sdp, agent_id: agentId, session_id: sessionId }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Couldn't start the live conversation.");
    if (this.ended) return;
    await this.pc.setRemoteDescription({ type: "answer", sdp: data.sdp });
  }

  private gathered() {
    if (this.pc.iceGatheringState === "complete") return Promise.resolve();
    return new Promise<void>((done) => {
      const timer = window.setTimeout(done, 4000); // enough addresses by then; don't hold the user up
      this.pc.addEventListener("icegatheringstatechange", () => {
        if (this.pc.iceGatheringState !== "complete") return;
        window.clearTimeout(timer);
        done();
      });
    });
  }

  private event(e: any) {
    if (e.type === "session.started") this.hooks.onReady();
    else if (e.type === "session.input_transcript.delta") {
      this.heard += e.delta || "";
      this.hooks.onHeard(e.delta || "");
    } else if (e.type === "session.output_transcript.delta") this.hooks.onSaid(e.delta || "");
    else if (e.type === "session.delegation.created") void this.handOver(e.delegation?.id);
    else if (e.type === "error") {
      if (!this.ended && e.error?.type !== "invalid_request_error") this.finish("The live conversation stopped. Start it again.");
    } else if (e.type === "session.closed") this.finish();
  }

  /** The hand-over can arrive before the last words of the transcript: give them a moment. */
  private async handOver(id?: string) {
    if (!id) return;
    for (let last = "", i = 0; i < 8 && (!this.heard.trim() || last !== this.heard); i += 1) {
      last = this.heard;
      await new Promise((r) => window.setTimeout(r, 250));
    }
    const words = this.heard.replace(/\s+/g, " ").trim();
    this.heard = "";
    if (words && !this.ended) this.hooks.onAsk(id, words);
  }

  /** What the agent answered. Each message holds at most 500 tokens, so a long answer goes in a few. */
  answer(id: string | null, text: string) {
    for (const part of pieces(text, 900, false).slice(0, 4)) {
      this.n += 1;
      this.send({ type: "session.commentary.append", event_id: `answer_${this.n}`, delegation_id: id, content: part });
    }
  }

  private send(event: object) {
    if (this.channel?.readyState === "open") this.channel.send(JSON.stringify(event));
  }

  private finish(error?: string) {
    if (this.ended) return;
    this.ended = true;
    this.audio.srcObject = null;
    this.channel?.close();
    this.pc.close();
    this.hooks.onEnd(error);
  }

  /** Close politely, so the session stops being billed at once. */
  close() {
    if (this.ended) return;
    this.audio.muted = true;
    this.send({ type: "session.close" });
    window.setTimeout(() => this.finish(), this.channel?.readyState === "open" ? 3000 : 0);
  }
}
