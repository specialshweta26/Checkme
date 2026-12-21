"use client";

import { useEffect, useRef, useState } from "react";
import { AppShell } from "../components/AppShell";
import { SettingsCard, SettingsRow, Switch, useSignedIn } from "../components/SettingsControls";
import { apiError } from "../lib";

// Sandbox and "use my computer" (docs/SANDBOX.md). Saved per user on the server; the desktop app enforces the
// sandbox on every terminal and Python command the agent runs there.

type Backend = "auto" | "os" | "docker" | "none";
type Sandbox = {
  enabled: boolean;
  backend: Backend;
  network: boolean;
  memory_mb: number | null;
  cpu_cores: number | null;
  cpu_seconds: number | null;
  image: string;
  env: string[];
};
type Settings = { use_my_computer: boolean; sandbox: Sandbox };
type Desktop = { paired: boolean; online: boolean; hostname: string; prefer: string; sandbox: boolean; docker: boolean; os_backend: string };
type Reply = { settings: Settings; defaults: Settings; desktop: Desktop; website_uses_computer: boolean };

const BACKENDS: [Backend, string, string, string?][] = [
  ["auto", "Auto", "The best one this computer has"],
  ["os", "This computer's sandbox", "Built into macOS: no Docker needed", "Mac"],
  ["docker", "Docker", "A throwaway container per command"],
  ["none", "None", "Run commands directly, unisolated"],
];
const SECRET = /(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|SESSION|COOKIE|^AWS_|^GH_|^GITHUB_|^LD_|^DYLD_)/i;

export default function SandboxPage() {
  const me = useSignedIn();
  const [data, setData] = useState<Reply | null>(null);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [envDraft, setEnvDraft] = useState("");
  const pending = useRef<Settings | null>(null);

  async function load() {
    const res = await fetch("/api/me/computer", { credentials: "include" });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(apiError(body, "Could not load sandbox settings"));
    setData(body as Reply);
  }

  useEffect(() => {
    if (!me) return;
    load().catch((e) => setError(String(e.message || e)));
    const t = window.setInterval(() => load().catch(() => {}), 15000); // the desktop app's state changes on its own
    return () => window.clearInterval(t);
  }, [me]);

  async function save(next: Settings) {
    if (!data) return;
    setData({ ...data, settings: next });
    pending.current = next;
    setSaving(true);
    setError("");
    try {
      const res = await fetch("/api/me/computer", {
        method: "PUT",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ settings: next }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(apiError(body, "Could not save"));
      if (pending.current === next) setData(body as Reply);
    } catch (e) {
      setError(String((e as Error).message || e));
    } finally {
      setSaving(false);
    }
  }

  const s = data?.settings;
  const d = data?.desktop;
  const sb = s?.sandbox;
  const setSandbox = (patch: Partial<Sandbox>) => s && sb && save({ ...s, sandbox: { ...sb, ...patch } });
  const num = (raw: string) => (raw.trim() === "" ? null : Math.round(Number(raw)));

  function addEnv() {
    const names = envDraft
      .split(/[\s,]+/)
      .map((n) => n.trim())
      .filter(Boolean);
    if (!sb || !names.length) return;
    const bad = names.filter((n) => SECRET.test(n) || !/^[A-Za-z_][A-Za-z0-9_]*$/.test(n));
    if (bad.length) {
      setError(`Not added: ${bad.join(", ")}. Names that look like keys or tokens are never passed to commands.`);
    }
    const ok = names.filter((n) => !bad.includes(n) && !sb.env.includes(n));
    setEnvDraft("");
    if (ok.length) setSandbox({ env: [...sb.env, ...ok] });
  }

  const where = !d?.paired
    ? "The Lumio desktop app isn't set up on a computer yet."
    : !d.online
      ? `${d.hostname || "Your computer"} is offline: website chats use the cloud computer.`
      : data?.website_uses_computer
        ? `Website chats run on ${d.hostname || "your computer"} now.`
        : s?.use_my_computer && sb?.enabled && !d.sandbox
          ? `${d.hostname || "Your computer"} is online, but its desktop app can't sandbox commands yet: update it (it updates itself on restart) or start Docker. Until then website chats use the cloud computer.`
          : `${d.hostname || "Your computer"} is online. Website chats use the cloud computer.`;

  return (
    <AppShell me={me} current="sandbox">
      <div className="page ap-page sbx-page">
        <div className="page-hero">
          <div>
            <h1>Sandbox and your computer</h1>
            <p className="muted">Where the agent runs code, and how commands on your computer are isolated.</p>
          </div>
        </div>
        {error ? (
          <p className="notice warn" role="status">
            {error}
          </p>
        ) : null}
        {!s || !sb ? (
          <p className="muted">Loading…</p>
        ) : (
          <>
            <SettingsCard title="Use my computer">
              <SettingsRow
                label="Run website chats on my computer when it's online"
                hint="While the Lumio desktop app is open, chats on the website use your computer instead of the cloud computer. Background tasks stay in the cloud, since your computer can close."
              >
                <Switch on={s.use_my_computer} onChange={(v) => save({ ...s, use_my_computer: v })} label="Use my computer when online" />
              </SettingsRow>
              <div className="sbx-status">
                <span className={`sbx-dot${d?.online ? " on" : ""}`} aria-hidden />
                <span>{where}</span>
              </div>
              <div className="sbx-chips">
                <span className="sbx-chip-label">Docker</span>
                <span className="sbx-chip">{d?.online ? (d.docker ? "Running" : "Unavailable") : "—"}</span>
                <span className="sbx-chip-label">Built-in sandbox</span>
                <span className="sbx-chip mono">{d?.online ? d.os_backend || "none" : "—"}</span>
              </div>
            </SettingsCard>

            <SettingsCard title="Sandbox">
              <SettingsRow label="Isolate commands on my computer" hint="Terminal and Python commands the agent runs there get only what they need.">
                <Switch on={sb.enabled} onChange={(v) => setSandbox({ enabled: v, backend: v ? (sb.backend === "none" ? "auto" : sb.backend) : "none" })} label="Sandbox commands" />
              </SettingsRow>
              <div className="sbx-backends" role="radiogroup" aria-label="Sandbox backend">
                {BACKENDS.map(([value, label, hint, tag]) => (
                  <button
                    key={value}
                    type="button"
                    role="radio"
                    aria-checked={sb.backend === value}
                    className={`sbx-backend${sb.backend === value ? " on" : ""}`}
                    onClick={() => setSandbox({ backend: value, enabled: value !== "none" })}
                  >
                    <span className="sbx-backend-name">
                      {label}
                      {tag ? <span className="sbx-tag">{tag}</span> : null}
                    </span>
                    <span className="sbx-backend-hint">{hint}</span>
                  </button>
                ))}
              </div>
              {sb.enabled ? (
                <ul className="sbx-rules">
                  <li>Writes only in folders you granted, temp and package caches</li>
                  <li>Can't read SSH and cloud keys, keychains, browser or mail data, or Lumio's own sign-in</li>
                  <li>Gets only the environment variables listed below</li>
                </ul>
              ) : (
                <p className="notice warn">Commands run with your full access: they can read and change anything you can.</p>
              )}
              <SettingsRow label="Network access" hint="Off: commands can't reach the internet (package installs and downloads fail).">
                <Switch on={sb.network} onChange={(v) => setSandbox({ network: v })} label="Network access" />
              </SettingsRow>
              <SettingsRow label="CPU time limit" hint="Stops a runaway command. Leave blank for no limit." htmlFor="sbx-cpu-s">
                <span className="sbx-num">
                  <input id="sbx-cpu-s" className="field" type="number" min={1} max={3600} placeholder="none" defaultValue={sb.cpu_seconds ?? ""} key={`cpu-${sb.cpu_seconds}`} onBlur={(e) => setSandbox({ cpu_seconds: num(e.target.value) })} />
                  <span>seconds</span>
                </span>
              </SettingsRow>
            </SettingsCard>

            <SettingsCard title="Docker settings" hint="Used when the sandbox is Docker, or Auto on a computer without a built-in sandbox.">
              <SettingsRow label="Image" hint="Container image commands run in" htmlFor="sbx-image">
                <input id="sbx-image" className="field mono sbx-image" defaultValue={sb.image} key={`img-${sb.image}`} onBlur={(e) => e.target.value.trim() && e.target.value.trim() !== sb.image && setSandbox({ image: e.target.value.trim() })} />
              </SettingsRow>
              <SettingsRow label="Memory limit" hint="Leave blank for no limit" htmlFor="sbx-mem">
                <span className="sbx-num">
                  <input id="sbx-mem" className="field" type="number" min={64} max={65536} placeholder="none" defaultValue={sb.memory_mb ?? ""} key={`mem-${sb.memory_mb}`} onBlur={(e) => setSandbox({ memory_mb: num(e.target.value) })} />
                  <span>MB</span>
                </span>
              </SettingsRow>
              <SettingsRow label="CPU limit" hint="Leave blank for no limit" htmlFor="sbx-cpu">
                <span className="sbx-num">
                  <input id="sbx-cpu" className="field" type="number" min={1} max={64} placeholder="none" defaultValue={sb.cpu_cores ?? ""} key={`cores-${sb.cpu_cores}`} onBlur={(e) => setSandbox({ cpu_cores: num(e.target.value) })} />
                  <span>cores</span>
                </span>
              </SettingsRow>
            </SettingsCard>

            <SettingsCard title="Environment passthrough" hint="Environment variables passed into the sandbox. Names that look like keys or tokens are never passed.">
              <div className="sbx-env">
                {sb.env.map((name) => (
                  <span key={name} className="sbx-env-chip mono">
                    {name}
                    <button type="button" aria-label={`Remove ${name}`} onClick={() => setSandbox({ env: sb.env.filter((n) => n !== name) })}>
                      ×
                    </button>
                  </span>
                ))}
              </div>
              <form
                className="sbx-env-add"
                onSubmit={(e) => {
                  e.preventDefault();
                  addEnv();
                }}
              >
                <input className="field mono" value={envDraft} onChange={(e) => setEnvDraft(e.target.value)} placeholder="NODE_ENV" aria-label="Variable name to add" />
                <button className="btn secondary" type="submit" disabled={!envDraft.trim()}>
                  Add
                </button>
                <button className="btn ghost" type="button" onClick={() => data && setSandbox({ env: data.defaults.sandbox.env })}>
                  Reset
                </button>
              </form>
            </SettingsCard>
            {saving ? <p className="muted sbx-saving">Saving…</p> : null}
          </>
        )}
      </div>
    </AppShell>
  );
}
