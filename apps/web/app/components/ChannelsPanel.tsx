"use client";

import { useCallback, useEffect, useState } from "react";
import {
  channelInstallUrl,
  channelLinkCode,
  channelsOverview,
  channelUnlink,
  setDefaultChannel,
  testDefaultChannel,
  whatsappStatus,
  type ChannelCode,
  type ChannelInfo,
  type ChannelsOverview,
  type WhatsAppStatus,
} from "../lib";
import { Select } from "./Select";
import { WhatsAppConnect } from "./WhatsAppConnect";

const TEST_RESULT: Record<string, string> = {
  sent: "Test message sent.",
  queued: "Held until you next message that channel (its reply window is closed).",
  unlinked: "That channel isn't connected any more.",
  failed: "The test message couldn't be sent.",
};

function minutesLeft(iso: string, now: number) {
  const ms = new Date(iso).getTime() - now;
  return ms > 0 ? Math.ceil(ms / 60000) : 0;
}

/** Messaging channels: the default channel for proactive messages, then one card per channel. */
export function ChannelsPanel({ onChange }: { onChange?: () => void }) {
  const [data, setData] = useState<ChannelsOverview | null>(null);
  const [wa, setWa] = useState<WhatsAppStatus | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");

  const load = useCallback(() => {
    void channelsOverview().then(setData);
    void whatsappStatus().then(setWa);
    onChange?.();
  }, [onChange]);

  useEffect(() => {
    load();
  }, [load]);

  const linked = (data?.channels || []).filter((c) => c.enabled && c.links.length);
  const others = (data?.channels || []).filter((c) => c.id !== "whatsapp");

  async function pickDefault(channel: string) {
    setBusy("default");
    setError("");
    setNotice("");
    try {
      await setDefaultChannel(channel);
      load();
    } catch (err: any) {
      setError(err.message || "Could not change the default channel");
    } finally {
      setBusy("");
    }
  }

  async function test() {
    setBusy("test");
    setError("");
    setNotice("");
    try {
      const result = await testDefaultChannel();
      setNotice(TEST_RESULT[result] || result);
    } catch (err: any) {
      setError(err.message || "Could not send a test message");
    } finally {
      setBusy("");
    }
  }

  return (
    <div className="stack">
      <div className="card stack">
        <strong>Default channel</strong>
        <p className="muted" style={{ margin: 0 }}>
          Where Checkme messages you first: watch alerts, workflow results you ask to be messaged, and briefings.
          Replies to your own messages always go back where you wrote from.
        </p>
        <Select
          label="Default channel"
          value={data?.default_channel || ""}
          disabled={!data || busy === "default"}
          onChange={pickDefault}
          options={[
            { value: "", label: "Off (only in the app)" },
            ...linked.map((c) => ({ value: c.id, label: c.label })),
          ]}
        />
        {data && !linked.length ? (
          <p className="muted" style={{ margin: 0, fontSize: 13 }}>
            Connect a channel below to choose it here.
          </p>
        ) : null}
        {data?.default_channel ? (
          <div className="conn-actions">
            <button className="btn secondary" disabled={busy === "test"} onClick={test}>
              {busy === "test" ? "Sending…" : "Send a test message"}
            </button>
          </div>
        ) : null}
        {notice ? <p className="ok" style={{ margin: 0 }}>{notice}</p> : null}
        {error ? <p className="err" style={{ margin: 0 }}>{error}</p> : null}
      </div>
      <WhatsAppConnect status={wa} onChange={load} />
      {others.map((c) => (
        <ChannelConnect key={c.id} channel={c} onChange={load} />
      ))}
    </div>
  );
}

/** One non-WhatsApp channel: link with a one-time code sent to the Checkme bot, list and disconnect links. */
export function ChannelConnect({ channel, onChange }: { channel: ChannelInfo; onChange: () => void }) {
  const [code, setCode] = useState<ChannelCode | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [now, setNow] = useState(() => Date.now());
  const links = channel.links;

  useEffect(() => {
    if (!code) return;
    const tick = window.setInterval(() => {
      setNow(Date.now());
      onChange();
    }, 5000);
    return () => window.clearInterval(tick);
  }, [code, onChange]);

  useEffect(() => {
    if (code && links.length) setCode(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [links.length]);

  async function connect() {
    setBusy("code");
    setError("");
    try {
      setCode(await channelLinkCode(channel.id));
      setNow(Date.now());
    } catch (err: any) {
      setError(err.message || "Could not create a link code");
    } finally {
      setBusy("");
    }
  }

  async function install() {
    setBusy("install");
    setError("");
    try {
      const url = await channelInstallUrl(channel.id);
      if (url) window.location.href = url;
    } catch (err: any) {
      setError(err.message || "Could not start the install");
      setBusy("");
    }
  }

  async function unlink(id: string) {
    setBusy(id);
    setError("");
    try {
      await channelUnlink(channel.id, id);
      onChange();
    } catch (err: any) {
      setError(err.message || "Could not disconnect");
    } finally {
      setBusy("");
    }
  }

  const left = code ? minutesLeft(code.expires_at, now) : 0;
  return (
    <div className="card stack">
      <header className="row" style={{ justifyContent: "space-between" }}>
        <strong>{channel.label}</strong>
        <span className={`badge ${links.length ? "ok" : "down"}`}>
          {!channel.enabled ? "not set up" : links.length ? (channel.default ? "connected · default" : "connected") : "not connected"}
        </span>
      </header>
      <p className="muted" style={{ margin: 0 }}>
        {channel.id === "discord" ? (
          <>
            Ask your agents from Discord with <code>/ask</code> in a DM with the Checkme app; <code>/use</code>,{" "}
            <code>/agents</code>, <code>/new</code> and <code>/stop</code> work too.
          </>
        ) : (
          <>
            Message your agents from {channel.label}. Same commands as WhatsApp: <code>tony: …</code>,{" "}
            <code>/use tony</code>, <code>/agents</code>, <code>/stop</code>.
          </>
        )}{channel.capabilities.buttons ? " Approvals arrive as buttons." : " Approve with YES / NO."}
      </p>
      {!channel.enabled ? (
        <p className="muted" style={{ margin: 0, fontSize: 13 }}>
          Not set up on this server yet (docs/CHANNELS.md).
        </p>
      ) : null}
      {links.map((link) => (
        <div key={link.id} className="row" style={{ justifyContent: "space-between", gap: 12 }}>
          <div>
            <strong>{link.display_name || link.address}</strong>
            <div className="muted" style={{ fontSize: 13 }}>
              {link.sticky_agent ? `Talking to ${link.sticky_agent}.` : "Default agent."}
            </div>
          </div>
          <button className="btn secondary" disabled={busy === link.id} onClick={() => unlink(link.id)}>
            {busy === link.id ? "Disconnecting…" : "Disconnect"}
          </button>
        </div>
      ))}
      {code && left > 0 ? (
        <div className="stack" style={{ gap: 8 }}>
          <p style={{ margin: 0 }}>{code.instructions}</p>
          <code style={{ fontSize: 22, letterSpacing: 2 }}>{code.message}</code>
          <span className="muted" style={{ fontSize: 13 }}>
            One-time code, expires in {left} min.
          </span>
          {code.deep_link ? (
            <div className="conn-actions">
              <a className="btn" href={code.deep_link} target="_blank" rel="noreferrer">
                Open {channel.label}
              </a>
            </div>
          ) : null}
        </div>
      ) : null}
      {error ? <p className="err" style={{ margin: 0 }}>{error}</p> : null}
      {channel.enabled && !(code && left > 0) ? (
        <div className="conn-actions">
          {channel.install ? (
            <button className="btn" disabled={busy === "install"} onClick={install}>
              {busy === "install" ? "Opening…" : `Add to ${channel.label}`}
            </button>
          ) : null}
          <button className={channel.install ? "btn secondary" : "btn"} disabled={busy === "code"} onClick={connect}>
            {busy === "code" ? "Creating code…" : links.length ? "Connect another account" : channel.install ? "Use a link code" : `Connect ${channel.label}`}
          </button>
        </div>
      ) : null}
    </div>
  );
}
