// The line under a finished reply, and the same line in the admin console (docs/ADMIN.md "One person").

export type TurnUsage = {
  processing?: {llm?:number; decisions:number; e2b:number; missing:boolean; tool_plan?:{status:string;semantic?:{match:string;used:number;steps?:number;saved?:boolean;invalidated?:boolean;direct_read?:boolean;period_reused?:boolean;period_status?:string;compact?:boolean;history_omitted?:number}}};
  input: number;
  output: number;
  cached?: number;
  cost_usd: number | null;
  unpriced?: string[];
  models?: { model: string; input: number; output: number; cached?: number; calls?: number; cost_usd?: number }[];
};

/** "12,340 in · 11,900 cached · 820 out · $0.0213" under a finished turn (docs/LLD.md "Turn usage"). */
export function usageLabel(u?: TurnUsage | null) {
  if (!u || !(u.input || u.output)) return "";
  const n = (x: number) => x.toLocaleString("en-US");
  // "16,828 in · 16,554 cached · 12 out". Cached is the part of the input served from the provider's prompt cache,
  // billed at a fraction of the price. Output is always generated fresh, so it has no cached part.
  const parts = [`${n(u.input)} in`, `${n(u.cached || 0)} cached`, `${n(u.output)} out`];
  const p = u.processing;
  if (p && p.llm != null) {
    const plan = p.tool_plan?.semantic;
    if (plan) parts.push(`Read plan · ${plan.match} · ${plan.used}/${plan.steps ?? 0} actions matched${plan.invalidated ? " · invalidated" : ""}${plan.saved ? " · learned" : ""}${plan.direct_read ? " · direct read" : ""}${plan.period_reused ? " · period plan reused" : plan.period_status ? " · " + plan.period_status : ""}${plan.compact ? " · compact instructions" : ""}${plan.history_omitted ? " · " + plan.history_omitted + " older messages omitted" : ""}`);
    parts.push(`Est. LLM $${p.llm.toFixed(6)} · Decisions $${p.decisions.toFixed(6)} (${p.tool_plan?.status || "no comparison"}) · E2B $${p.e2b.toFixed(6)}${p.missing ? " · partial" : ""}`);
  } else if (u.cost_usd !== null && u.cost_usd !== undefined) {
    parts.push(`$${u.cost_usd < 0.01 ? u.cost_usd.toFixed(4) : u.cost_usd.toFixed(3)}${u.unpriced?.length ? "+" : ""}`);
  }
  return parts.join(" · ");
}

export function usageTitle(u?: TurnUsage | null) {
  if (!u?.models?.length) return "";
  return u.models
    .map((m) => {
      const cached = m.cached ? ` (${m.cached.toLocaleString("en-US")} cached)` : "";
      const cost = m.cost_usd !== undefined ? `, $${m.cost_usd.toFixed(4)}` : ", no price set";
      return `${m.model}: ${m.input.toLocaleString("en-US")} in${cached}, ${m.output.toLocaleString("en-US")} out${cost}`;
    })
    .join("\n");
}

export type TurnPerformance = { db_wait_ms?: number | null; model_ms?: number; elapsed: number; model_calls: number; calls: number; connector: number; cached: number };

export function performanceLabel(p?: TurnPerformance | null) {
  if (!p) return "";
  const s = (ms?: number) => `${((ms || 0) / 1000).toFixed(1)}s`;
  const parts = p.db_wait_ms != null ? [`${p.db_wait_ms} ms DB checkout`, `${s(p.model_ms)} model`] : [];
  return [...parts, `${s(p.elapsed)} elapsed`, `${p.model_calls} model calls`, `${p.calls} connector calls (${s(p.connector)} total, ${p.cached} cached)`].join(" · ");
}
