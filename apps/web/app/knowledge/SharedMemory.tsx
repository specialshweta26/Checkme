"use client";

import { useCallback, useEffect, useState } from "react";
import { apiError } from "../lib";
import { SelectBox } from "../components/SelectBox";

// What people share on purpose in a linked Memoryx project (docs/ORG_KNOWLEDGE.md "Shared memory"): notes the team
// reads at once, and company facts a Memoryx administrator approves first.

type Note = { id: string; text: string; added_at: string; by: string; can_remove: boolean };
type Shared = { team: { name: string; notes: Note[] } | null; company: { id: string; text: string; added_at: string }[]; errors: string[]; can_add: boolean };

async function call<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const res = await fetch(`/api/knowledge-bases/${path}`, {
    method,
    credentials: "include",
    cache: "no-store",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(apiError(data, "Couldn't reach shared memory"));
  return data as T;
}

function day(value: string) {
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleDateString();
}

export function SharedMemory({ kbId }: { kbId: string }) {
  const [data, setData] = useState<Shared | null>(null);
  const [text, setText] = useState("");
  const [level, setLevel] = useState<"team" | "company">("team");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try {
      const d = await call<Shared>(`${kbId}/shared`);
      setData(d);
      if (!d.team) setLevel("company");
    } catch (e: any) {
      setError(e.message);
    }
  }, [kbId]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  async function change(run: () => Promise<unknown>, done: string) {
    setBusy(true);
    setMsg("");
    setError("");
    try {
      await run();
      setMsg(done);
      await refresh();
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  function add() {
    if (!text.trim()) return;
    change(
      async () => {
        await call(`${kbId}/shared`, "POST", { text, level });
        setText("");
      },
      level === "team" ? "Shared with the team." : "Sent for approval. It appears here once a Memoryx administrator approves it.",
    );
  }

  if (!data) return error ? <p className="err">{error}</p> : <p className="muted">Loading…</p>;
  return (
    <section aria-label="Shared memory">
      {data.team ? (
        <>
          <h3 className="kb-h2">Notes shared with {data.team.name || "the team"}</h3>
          {data.team.notes.length ? (
            <div className="kb-results">
              {data.team.notes.map((n) => (
                <p key={n.id}>
                  {n.text}
                  <br />
                  <span className="faint">
                    {n.by}
                    {day(n.added_at) ? ` · ${day(n.added_at)}` : ""}
                  </span>{" "}
                  {n.can_remove ? (
                    <button
                      className="btn small secondary"
                      type="button"
                      disabled={busy}
                      aria-label={`Remove note: ${n.text.slice(0, 60)}`}
                      onClick={() => window.confirm("Remove this note for the whole team?") && change(() => call(`${kbId}/shared/${n.id}`, "DELETE"), "Removed.")}
                    >
                      Remove
                    </button>
                  ) : null}
                </p>
              ))}
            </div>
          ) : (
            <p className="muted">Nothing shared yet. Add a note, or tell an agent “share this with the team”.</p>
          )}
        </>
      ) : null}
      <h3 className="kb-h2">Company facts</h3>
      {data.company.length ? (
        <div className="kb-results">
          {data.company.map((f) => (
            <p key={f.id}>{f.text}</p>
          ))}
        </div>
      ) : (
        <p className="muted">None approved yet. Anyone can propose one; a Memoryx administrator approves it.</p>
      )}
      {data.can_add ? (
        <div className="wf-run-row kb-share">
          <input
            aria-label="Fact to share"
            className="api-test-path"
            placeholder="One fact, e.g. Refunds over ₹5,000 need Priya's approval"
            maxLength={900}
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && !busy && add()}
          />
          <SelectBox aria-label="Who to share with" value={level} onChange={(e) => setLevel(e.target.value as "team" | "company")}>
            {data.team ? <option value="team">Share with {data.team.name || "the team"}</option> : null}
            <option value="company">Propose for the company</option>
          </SelectBox>
          <button className="btn small" type="button" onClick={add} disabled={busy || !text.trim()}>
            {busy ? "Saving…" : level === "team" ? "Share" : "Propose"}
          </button>
        </div>
      ) : null}
      {msg ? <p className="muted" role="status">{msg}</p> : null}
      {error ? <p className="err">{error}</p> : null}
      {data.errors.length ? <p className="faint">Partly unavailable: {data.errors.join("; ")}</p> : null}
    </section>
  );
}
