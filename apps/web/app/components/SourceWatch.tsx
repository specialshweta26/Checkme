"use client";
import { useState } from "react";
import { Select } from "./Select";
import type { Watch } from "../lib";

export const names = {
  sheets: "Google Sheets",
  gmail: "Gmail",
  shopify: "Shopify orders",
  sales: "Sales",
  database: "Database",
  drive: "Google Drive",
  api: "API",
  multi: "Multiple conditions",
};
type Kind = keyof typeof names;
type Rule = { field: string; op: string; value: string };
export type Config = {
  kind: Kind;
  semantic: string;
  account: string;
  target: string;
  token: string;
  signing_key: string;
  key: string;
  mode: string;
  path: string;
  rules: Rule[];
};
const operators = {
  eq: "equals",
  ne: "does not equal",
  contains: "contains",
  gt: "above",
  gte: "at least",
  lt: "below",
  lte: "at most",
  drop_pct: "drops by %",
  changed: "changes",
};
const examples: Record<Kind, Rule[]> = {
  sheets: [{ field: "stock", op: "lt", value: "100" }],
  gmail: [],
  shopify: [{ field: "total_price", op: "gte", value: "1000" }],
  sales: [{ field: "revenue", op: "drop_pct", value: "20" }],
  database: [],
  drive: [{ field: "name", op: "contains", value: "invoice" }],
  api: [],
  multi: [
    { field: "stock", op: "lt", value: "20" },
    { field: "velocity", op: "gt", value: "5" },
  ],
};
export const initial = (kind: Kind): Config => ({
  kind,
  target: kind === "gmail" ? "in:inbox" : "",
  semantic: "",
  account: "",
  token: "",
  signing_key: "",
  key: "id",
  mode: "all",
  path: kind === "sheets" ? "Sheet1!A1:Z101" : "",
  rules: examples[kind],
});
const choices = (items: Record<string, string>) =>
  Object.entries(items).map(([value, label]) => ({ value, label }));
export function SourceFields({
  cfg,
  set,
}: {
  cfg: Config;
  set: (c: Config) => void;
}) {
  const { kind, rules } = cfg;
  const google = ["drive", "gmail", "sheets"].includes(kind);
  const feed = !google && kind !== "shopify";
  const update = (n: number, patch: Partial<Rule>) =>
    set({
      ...cfg,
      rules: rules.map((r, i) => (i === n ? { ...r, ...patch } : r)),
    });
  const input = (
    key: keyof Omit<Config, "rules" | "kind" | "mode">,
    label: string,
    hint: string,
    required = true,
    secret = false,
  ) => (
    <label className="vault-field">
      <span>{label}</span>
      <input
        required={required}
        type={secret ? "password" : "text"}
        autoComplete="off"
        value={cfg[key]}
        placeholder={hint}
        onChange={(e) => set({ ...cfg, [key]: e.target.value })}
      />
    </label>
  );
  return (
    <>
      {google && (
        <>
          {input("account", "Linked Google email", "you@example.com")}
          <a
            href={"/api/auth/google/login?mode=link&watch=" + kind}
            target="_blank"
            rel="noreferrer"
          >
            Link Google or refresh permissions ↗
          </a>
        </>
      )}
      {kind === "sheets" && (
        <>
          {input("target", "Spreadsheet ID", "ID between /d/ and /edit")}
          {input("path", "Range with headers", "Sheet1!A1:F101")}
        </>
      )}
      {kind === "gmail" &&
        input("target", "Gmail search", "in:inbox subject:complaint")}
      {kind === "drive" && input("target", "Folder ID", "ID after /folders/")}
      {kind === "shopify" && (
        <>
          {input("target", "Shop domain", "store.myshopify.com")}
          {input(
            "token",
            "Admin API access token",
            "Requires read_orders",
            true,
            true,
          )}
          {input(
            "signing_key",
            "Webhook signing secret",
            "For orders/create deliveries",
            false,
            true,
          )}
        </>
      )}
      {feed && (
        <>
          {input(
            "target",
            kind === "database"
              ? "Read-only database REST endpoint"
              : "Fallback JSON endpoint",
            "https://example.com/data",
          )}
          {input(
            "token",
            "Bearer token (optional)",
            "Stored encrypted",
            false,
            true,
          )}
          {input("path", "Records path (optional)", "data.items", false)}
          <small className="muted">
            Return one object or up to 100 records. Keep credentials out of the
            address.
          </small>
        </>
      )}
      {input("semantic", "Relevance condition (optional)", "e.g. The customer intends to cancel", false)}
      <small className="muted">The agent checks this after a record matches. Enable Decisions in Quality to compare classifications.</small>
      {(feed || kind === "sheets") && input("key", "Stable record key", "id")}
      <div className="row">
        <strong>Conditions</strong>
        {rules.length > 1 && (
          <Select
            label="Match conditions"
            value={cfg.mode}
            options={choices({ all: "Match all", any: "Match any" })}
            onChange={(mode) => set({ ...cfg, mode })}
          />
        )}
      </div>
      {rules.length === 0 && (
        <small className="muted">
          {feed || kind === "sheets"
            ? "Wake on any new or changed record."
            : "Wake on each new matching item."}
        </small>
      )}
      {rules.map((r, i) => (
        <fieldset
          key={i}
          style={{
            display: "grid",
            gap: 8,
            border: "1px solid currentColor",
            borderRadius: 10,
            padding: 10,
            minWidth: 0,
          }}
        >
          <legend>Rule {i + 1}</legend>
          <label className="vault-field">
            <span>Field</span>
            <input
              required
              placeholder="e.g. shipment.status"
              value={r.field}
              onChange={(e) => update(i, { field: e.target.value })}
            />
          </label>
          <Select
            label={"Operator " + (i + 1)}
            value={r.op}
            options={choices(operators)}
            onChange={(op) => update(i, { op })}
          />
          {r.op !== "changed" && (
            <label className="vault-field">
              <span>
                {r.op === "drop_pct"
                  ? "Percent since previous reading"
                  : "Value"}
              </span>
              <input
                required
                value={r.value}
                onChange={(e) => update(i, { value: e.target.value })}
              />
            </label>
          )}
          <button
            className="btn secondary small"
            type="button"
            onClick={() =>
              set({ ...cfg, rules: rules.filter((_, j) => i !== j) })
            }
          >
            Remove rule
          </button>
        </fieldset>
      ))}
      {rules.length < 8 && (
        <button
          className="btn secondary small"
          type="button"
          onClick={() =>
            set({
              ...cfg,
              rules: [...rules, { field: "", op: "eq", value: "" }],
            })
          }
        >
          Add condition
        </button>
      )}
      <small className="muted">
        Webhooks first. The first poll sets a baseline without running the
        agent. Thresholds rearm when the condition clears.
      </small>
    </>
  );
}

export function WatchSetup({
  watch,
  close,
  refresh,
}: {
  watch: Watch;
  close: () => void;
  refresh: () => Promise<void>;
}) {
  const [status, setStatus] = useState("");
  const [record, setRecord] = useState(
    '{"id":"sample-1","stock":12,"velocity":8,"revenue":100,"status":"shipped"}',
  );
  const [busy, setBusy] = useState(false);
  const [reveal, setReveal] = useState(false);
  const [delivery, setDelivery] = useState("");
  async function send(replay: boolean) {
    setBusy(true);
    try {
      const obj = JSON.parse(record);
      const id = replay ? delivery : crypto.randomUUID();
      setDelivery(id);
      const r = await fetch("/api/webhooks/watches/" + watch.id, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Checkme-Secret": watch.secret!,
          "Idempotency-Key": id,
        },
        body: JSON.stringify({ record: obj }),
      });
      const data = await r.json();
      setStatus(
        !r.ok
          ? "Check the record and credentials."
          : data.duplicate
            ? "Duplicate ignored"
            : data.ignored
              ? "No matching change"
              : "Queued job " + data.job_id,
      );
      await refresh();
    } catch {
      setStatus("Check JSON and connection.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="watch-form">
      <strong>Webhook setup · {watch.name}</strong>
      <small>
        POST a JSON object with a stable record key. Use a unique
        Idempotency-Key for each delivery. Save the secret before closing.
      </small>
      <label className="vault-field">
        <span>Webhook URL</span>
        <input readOnly value={watch.url || ""} />
      </label>
      <label className="vault-field">
        <span>X-Checkme-Secret</span>
        <input
          type={reveal ? "text" : "password"}
          readOnly
          value={watch.secret}
        />
      </label>
      <button
        className="btn secondary small"
        type="button"
        onClick={() => setReveal(!reveal)}
      >
        {reveal ? "Hide secret" : "Show secret"}
      </button>
      {watch.trigger === "shopify" && (
        <small>
          Choose the order creation webhook in Shopify, JSON format. Use the
          configured signing secret for Shopify deliveries.
        </small>
      )}
      <details>
        <summary>Test a delivery</summary>
        <label className="vault-field">
          <span>Sample record</span>
          <textarea
            value={record}
            rows={4}
            onChange={(e) => {
              setRecord(e.target.value);
              setDelivery("");
            }}
          />
        </label>
        <small>
          A matching record starts a real job and updates this watch.
        </small>
        <div className="row">
          <button
            type="button"
            className="btn small"
            disabled={busy}
            onClick={() => send(false)}
          >
            Send test event
          </button>
          {delivery && (
            <button
              type="button"
              className="btn secondary small"
              disabled={busy}
              onClick={() => send(true)}
            >
              Replay delivery
            </button>
          )}
        </div>
        <p role="status">{status}</p>
      </details>
      <button type="button" className="btn secondary small" onClick={close}>
        Finish setup
      </button>
    </div>
  );
}
