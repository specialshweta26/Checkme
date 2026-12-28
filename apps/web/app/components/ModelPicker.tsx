"use client";

import { useEffect, useState } from "react";
import { apiError, type WorkspaceAgent } from "../lib";
import { Select, type SelectOption } from "./Select";

// The model the open agent answers with, shown and changed right in its chat (docs/LLD.md "Model gateway"). It applies to
// every agent, Chief included. "Your default" follows the Models page; reasoning and speed stay in the agent's About panel.

type Key = { id: string; label: string; hint: string; runs: boolean; status: string; models: string[]; caps?: Record<string, { tools?: boolean }>; provider: string };
type Choice = { key_id: string; model: string; tier?: string; reasoning?: string };
type Overview = { keys: Key[]; choices: { agent?: Choice }; agents: Record<string, { agent?: Choice }>; lumio: { agent: string } };

const ADD = "add-key";
const pack = (keyId: string, model: string) => (keyId ? `${keyId}|${model}` : "");

export function ModelPicker({ agent }: { agent: WorkspaceAgent }) {
  const [data, setData] = useState<Overview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    setError("");
    const load = () =>
      fetch("/api/models", { credentials: "include" })
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => live && d && setData(d))
        .catch(() => undefined);
    void load();
    window.addEventListener("focus", load); // back from the Models page with a new key
    window.addEventListener("lumio:models", load); // changed in the About panel
    return () => {
      live = false;
      window.removeEventListener("focus", load);
      window.removeEventListener("lumio:models", load);
    };
  }, [agent.id]);

  if (!data) return null;
  const keys = data.keys.filter((k) => k.runs && k.status === "ok");
  const own = data.agents?.[agent.id]?.agent;
  const usable = own?.key_id && keys.some((k) => k.id === own.key_id) ? own : undefined;
  const fallback = data.choices?.agent?.model || data.lumio.agent;
  const options: SelectOption[] = [
    { value: "", label: `Default · ${fallback}`, short: fallback, hint: data.choices?.agent?.model ? "Your choice on the Models page" : "Lumio's model" },
    ...keys.flatMap((k) =>
      k.models.filter((m) => k.caps?.[m]?.tools !== false || m === usable?.model).map((m) => ({ value: pack(k.id, m), label: m, hint: `${k.label} ••••${k.hint}` })),
    ),
    { value: ADD, label: keys.length ? "Manage keys…" : "Use your own model…", hint: "Add a key from OpenAI, Anthropic, Google and others" },
  ];

  async function choose(value: string) {
    if (value === ADD) {
      window.location.assign("/models");
      return;
    }
    const [keyId, ...rest] = value.split("|");
    const key = keys.find((k) => k.id === keyId);
    setBusy(true);
    setError("");
    try {
      const res = await fetch("/api/models/choices/agent", {
        method: "PUT",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          key_id: keyId || null,
          model: rest.join("|"),
          agent_id: agent.id,
          tier: key?.provider === "openai" ? own?.tier || "" : "",
          reasoning: own?.reasoning || "",
        }),
      });
      const d = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(apiError(d, "Couldn't change the model."));
      setData(d);
      window.dispatchEvent(new Event("lumio:models"));
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="model-picker">
      <Select value={usable ? pack(usable.key_id, usable.model) : ""} options={options} onChange={choose} label={`Model ${agent.name} uses`} variant="bare" disabled={busy} />
      {error ? <small role="alert">{error}</small> : null}
    </div>
  );
}
