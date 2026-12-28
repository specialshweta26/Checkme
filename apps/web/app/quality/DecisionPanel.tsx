"use client";

import { useEffect, useState } from "react";
import { listWatches, type Watch, decisionStats, type DecisionStats } from "../lib";
import { SelectBox } from "../components/SelectBox";

export function DecisionPanel() {
  const [watches, setWatches] = useState<Watch[]>([]);
  const [watch, setWatch] = useState("");
  const [stats, setStats] = useState<DecisionStats>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function refresh(action?: string) {
    setBusy(true);
    setError("");
    try {
      setStats(await decisionStats(action));
    } catch {
      setError("Couldn’t load Decisions. Existing automations will continue.");
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => { void refresh(); void listWatches().then(setWatches).catch(()=>{}); }, []);
  const c = stats?.counts || {};
  const sample = stats?.sample;
  const modes: Record<string,string> = { off: "Off", shadow: "Compare only", workflow: "Use in workflows", optimize: "Optimize" };
  const errors = Object.keys(c).filter(k => k.startsWith("http_")).map(k => k.replace("http_", "HTTP ")).join(", ");
  return (
    <section className="routine-tile" style={{marginBottom: 20, padding: 18}} aria-label="OpenAI Decisions">
      <div style={{display:"flex",gap:10,alignItems:"center",flexWrap:"wrap"}}>
        <h2 style={{margin:0}}>OpenAI Decisions</h2>
        {stats && <span className="muted">{stats.enabled ? (modes[stats.mode] || "Comparing only " + (watches.find(w=>"watch:"+w.id===stats.mode)?.name || "one watch") + " for up to 30 minutes") : "Unavailable"}</span>}
        <button className="btn secondary small" disabled={busy} onClick={()=>void refresh()}>Refresh usage</button>
      </div>
      <p className="muted">Account-wide · Today in UTC. Compare sends excerpts from jobs, inbox and workflows to OpenAI for classification. Workflow mode also uses confident answers for AI conditions and branch selection. Optimize can skip unmatched conditional events, check scheduled JSON conditions, calculate locally and streamline inbox triage. Existing approvals still apply.</p>
      {stats && <>
        <div style={{display:"flex",gap:8,flexWrap:"wrap"}}>
          {Object.entries(modes).map(([key,label])=><button key={key} className="btn secondary small" aria-pressed={key===stats.mode} disabled={busy || key===stats.mode || (!stats.enabled && key!=="off")} onClick={()=>void refresh(key)}>{label}</button>)}
          <button className="btn secondary small" disabled={!stats.enabled || busy} onClick={()=>void refresh("test")}>Test sample invoice</button>
        </div>
        {stats.enabled && stats.mode==="off" && watches.length>0 && <div style={{display:"flex",gap:8,marginTop:10,flexWrap:"wrap"}}>
          <SelectBox className="btn secondary small" aria-label="Watch to compare" value={watch} onChange={e=>setWatch(e.target.value)}>
            <option value="">Choose a watch</option>
            {watches.filter(w=>w.enabled).map(w=><option key={w.id} value={w.id}>{w.name}</option>)}
          </SelectBox>
          <button className="btn secondary small" disabled={busy || !watch} onClick={()=>void refresh("watch:"+watch)}>Compare only this watch for 30 minutes</button>
        </div>}
        <p className="muted">Uses your OpenAI background key when configured. API charges may apply, including for the synthetic sample.</p>
        <p>{c.requests||0} / {stats.limit} requests · {c.success||0} successful · {c.cached||0} cached · {c.tokens||0} input tokens · ${((c.tokens||0)/10000000).toFixed(6)} estimated at standard uncached rates</p>
        <p>{c.success?Math.round(c.ms/c.success)+" ms average":"No latency data"} · {c.agreed||0} / {c.compared||0} agreed · {c.uncertain||0} uncertain answers · {c.errors||0} errors {errors} · {(c.limited||0)+(c.circuit||0)+(c.unsupported||0)} skipped</p>
        <details><summary>Activity by task</summary>
          <p>Events {c.event||0} · Watches {c.watch||0} · Scheduled {c.scheduled||0} · Inbox {c.inbox||0} · Conditions {c.judge||0} · Routing {c.route||0} · Quality reviews {c.review||0}</p>
          <p>Predicted execution · API {c.capability_api||0} · Built-in {c.capability_builtin||0} · Computer {c.capability_computer||0} · Unknown {c.capability_unknown||0}</p>
          <p>Documents · Invoices {c.document_invoice||0} · Contracts {c.document_contract||0} · Reports {c.document_report||0} · Other {c.document_other||0}</p>
          {c.quality_samples>0 && <p>Average completion score {(c.quality_hundredths/100/c.quality_samples).toFixed(2)} / 2</p>}
        </details>
        {sample && <p role="status">{sample.answers ? Object.entries(sample.answers).map(([key,a])=>key+" "+a.value+" ("+Math.round(a.confidence*100)+"%)").join(" · ") : "No sample result. Check API access, usage limits and errors above."}</p>}
      </>}
      {error && <p className="err">{error}</p>}
    </section>
  );
}
