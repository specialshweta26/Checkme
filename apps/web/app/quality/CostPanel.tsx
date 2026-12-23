"use client";

import {useEffect,useState} from "react";
import styles from "./costs.module.css";

type Row = {feature:string; runs:number; calls:number; llm:number; decisions:number; e2b:number; tokens:number; seconds:number; requests:number; model_tokens:number; missing:number; optimized:number; matched:number; baseline:number; compared:number; paths:Record<string,number>};
type Run = {request_id?:string;tool_plan?:{status:string;compared:string[];suggested:string[];used:string[];reused:number;tables?:number;profiles?:number;coverage_checks?:number;semantic_reads?:number;coverage_issues?:string[];unresolved?:string[];local?:string[]};route_llm?:number|null;route_decisions?:number|null;compact_draft?:boolean;id:string;at:string;feature:string;mode:string;path:string;models:Record<string,number[]>;llm:number;decisions:number;e2b:number;seconds:number;tokens:number;missing:boolean;failed:boolean};
type Report = {connector_spend?:Record<string,Record<string,number>>;connectors?:Record<string,Record<string,number>>|null;rows:Row[];recent:Run[];capped:boolean};
const labels:Record<string,string>={chat:"Chat", scheduled:"Scheduled jobs", event:"Events & watches", inbox:"Inbox", workflow:"Workflows"};
const dollars=(v:number)=>v===0?"$0":(v<0?"−":"")+"$"+Math.abs(v).toFixed(7).replace(/0+$/,"").replace(/\.$/,"");
const total=(r:Row|Run)=>r.llm+r.decisions+r.e2b;

export function CostPanel({days}:{days:number}){
 const [data,setData]=useState<Report>();
 const [refresh,setRefresh]=useState(0);
 const [error,setError]=useState(false);
 useEffect(()=>{
   const abort=new AbortController();
   setError(false);
   setData(undefined);
   fetch("/api/quality/costs?days="+days,{credentials:"include",cache:"no-store",signal:abort.signal})
    .then(r=>{if(!r.ok)throw Error();return r.json()})
    .then(v=>{if(!abort.signal.aborted)setData(v)})
    .catch(()=>{if(!abort.signal.aborted)setError(true)});
   return ()=>abort.abort();
 },[days,refresh]);
 const rows=data?.rows||[];
 const sum=(fn:(r:Row)=>number)=>rows.reduce((a,r)=>a+fn(r),0);
 const baseline=sum(r=>r.baseline), net=baseline-sum(r=>r.compared),matched=sum(r=>r.matched);
 const spend=sum(total);
 const catalog=data?.connectors?.catalog||{};
 const mcpRows=Object.entries(data?.connectors||{}).filter(([key])=>key.startsWith("mcp:"));
 const ratio=(n:number,d:number)=>d?((n||0)/d*100).toFixed(1)+"%":"—";
 return <section aria-label="Cost savings" className={styles.panel}>
   <div className={styles.head}><div><h2>Cost savings</h2><small>Account-wide · {days} days through today UTC · USD</small></div>
   <button className="btn secondary small" onClick={()=>setRefresh(n=>n+1)}>Refresh costs</button></div>
   {error?<p role="alert">Cost data unavailable. Try refreshing.</p>:!data?<p>Loading costs…</p>:<>
   <div className={styles.tiles}>
   <div><small>Metered spend</small><strong>{dollars(spend)}</strong><small>{sum(r=>r.runs)} execution attempts</small></div>
   <div><small>Model calls</small><strong>{sum(r=>r.calls).toLocaleString()}</strong><small>{sum(r=>r.model_tokens).toLocaleString()} LLM tokens</small></div>
   <div><small>Decisions</small><strong>{sum(r=>r.requests).toLocaleString()}</strong><small>{sum(r=>r.tokens).toLocaleString()} input tokens</small></div>
   <div><small>Estimated net savings</small><strong>{matched?dollars(net):"No match"}</strong><small>{matched} matched of {sum(r=>r.optimized)} optimized attempts{baseline>0?" · "+(net/baseline*100).toFixed(1)+"%":""}</small></div>
   </div>
   {sum(r=>r.missing)>0&&<p role="status">Partial total. {sum(r=>r.missing)} attempts lack pricing or usage data.</p>}
   {data.capped&&<p>Showing the latest 5,000 attempts in this period.</p>}
   <div className={styles.scroll}><table><thead><tr>{["Activity","Runs","LLM","Decisions","E2B","Total","Baseline","Optimized","Net savings"].map(h=><th key={h}>{h}</th>)}</tr></thead>
   <tbody>{rows.map(r=><tr key={r.feature}><th scope="row">{labels[r.feature]}<div className={styles.bar} style={{width:(spend?total(r)/spend*100:0)+"%"}}/></th><td>{r.runs}</td><td>{dollars(r.llm)}<small>{r.calls} calls</small></td><td>{dollars(r.decisions)}<small>{r.requests} calls</small></td><td>{dollars(r.e2b)}<small>{r.seconds.toFixed(2)} s</small></td><td>{dollars(total(r))}{r.missing?"*":""}</td><td>{r.matched?dollars(r.baseline):"—"}</td><td>{r.matched?dollars(r.compared):"—"}</td><td className={r.matched && r.baseline>r.compared?styles.gain:styles.extra}>{r.matched?dollars(r.baseline-r.compared):"—"}<small>{r.matched} matched</small></td></tr>)}</tbody></table></div>
   <p>Total includes all attempts. Baseline and Optimized cover matched work only. Estimates use recorded tokens and E2B time, including usage on your own keys. Provider invoices can include idle time, cache writes, discounts and fees. Tracking starts at deployment.</p>
   <h3>Connector search and tool calls</h3>
   {data.connectors==null?<p>Connector metrics unavailable.</p>:<>
   <div className={styles.tiles}>
    <div><small>Catalog searches</small><strong>{catalog.searches||0}</strong><small>{catalog.hits||0} ranking cache hits · {catalog.expanded||0} expanded</small></div>
    <div><small>Catalog text reduction</small><strong>{ratio(catalog.baseline_chars-catalog.shown_chars,catalog.baseline_chars)}</strong><small>Compared with full search results in characters</small></div>
    <div><small>First choice used</small><strong>{ratio(catalog.first,catalog.matched)}</strong><small>{catalog.first||0} of {catalog.matched||0} matched reads · {catalog.direct||0} direct requests</small></div>
    <div><small>Decisions comparison cost</small><strong>{dollars((catalog.nano_usd||0)/1e9)}{catalog.unpriced?"*":""}</strong><small>{catalog.input_tokens||0} input tokens · {catalog.agreed||0} of {catalog.compared||0} agreed</small></div>
   </div>
   <p>Catalog-only predictions agreed with local ranking on {catalog.catalog_agreed||0} of {catalog.catalog_compared||0} comparisons.</p>
   <p>Agreement compares the prediction with a successful tool selection. It does not measure answer correctness. Comparison costs may already appear in execution totals. * Some usage was unavailable.</p>
   <div className={styles.scroll}><table><thead><tr><th>Provider</th><th>Completed calls</th><th>Invalid results</th><th>Read retries</th></tr></thead>
   <tbody>{Object.entries(data.connectors).filter(([name])=>name!=="catalog"&&!name.startsWith("mcp:")).map(([name,r])=><tr key={name}><th>{name}</th><td>{r.calls||0}</td><td>{r.invalid||0}</td><td>{r.retries||0}</td></tr>)}</tbody></table></div></>}
   {mcpRows.length>0&&<>
     <h3>MCP performance</h3>
     <p>Elapsed time includes queueing and recovery. Slow calls took at least 20 seconds. Cache hits are excluded from calls. Failed calls include circuit breaker rejections.</p>
     <div className={styles.scroll}><table><thead><tr>
       <th>Connector</th><th>Calls</th><th>Mean</th><th>Mean wait in queue</th><th>Slow</th><th>Failures</th><th>Timeouts</th><th>Reconnects</th><th>Blocked</th><th>Discovery</th><th>Catalog hits</th><th>Data hits</th>
     </tr></thead><tbody>{mcpRows.map(([name,r])=><tr key={name}>
       <th>{name.slice(4)}</th><td>{r.requests||0}</td><td>{r.requests?((r.elapsed_ms||0)/r.requests/1000).toFixed(2)+" s":"—"}</td>
       <td>{r.requests?Math.round((r.queue_ms||0)/r.requests)+" ms":"—"}</td>
       <td>{r.slow||0}</td><td>{r.errors||0}</td><td>{r.timeouts||0}</td><td>{r.reconnects||0}</td><td>{r.blocked||0}</td>
       <td>{r.discovery||0}</td><td>{r.catalog_hits||0}</td><td>{r.data_hits||0}</td>
     </tr>)}</tbody></table></div>
   </>}
   {Object.keys(data.connector_spend||{}).length>0&&<>
    <h3>Spend on runs using connectors</h3>
    <div className={styles.scroll}><table><thead><tr><th>Provider</th><th>Runs</th><th>LLM</th><th>Decisions</th><th>E2B</th><th>Total</th></tr></thead>
    <tbody>{Object.entries(data.connector_spend||{}).map(([name,r])=><tr key={name}><th>{name}</th><td>{r.runs}</td><td>{dollars(r.llm)}</td><td>{dollars(r.decisions)}</td><td>{dollars(r.e2b)}</td><td>{dollars(r.llm+r.decisions+r.e2b)}{r.missing?"*":""}</td></tr>)}</tbody></table></div>
    <p>Whole execution costs already included above. Multiple providers count once under mixed. Chat tracking starts at deployment. * Incomplete pricing.</p>
   </>}
   <details><summary>How savings are calculated</summary><p>Each optimized attempt is compared with the average LLM and E2B cost of earlier standard or comparison attempts for the same routine, trigger, workflow or inbox group in this period. Savings subtract all three optimized costs. Negative means higher spend. Compare-only Decisions charges are excluded from the baseline. Unmatched attempts have no savings estimate.</p></details>
   <details><summary>Recent executions · {data.recent.length}</summary>
   {data.recent.map(r=><div className={styles.entry} key={r.id}>
     <b>{labels[r.feature]} · {r.path}</b> · {r.mode} · {new Date(r.at).toLocaleString()} · {dollars(total(r))}{r.missing?" (partial)":""}{r.failed?" · failed":""}
     {r.request_id && <small>Request {r.request_id}</small>}
     {r.tool_plan && <details style={{overflowWrap:"anywhere"}}>
       <summary>Decisions · {r.tool_plan.status} · {r.tool_plan.reused} reused reads · {r.tool_plan.tables||0} tables processed · {r.tool_plan.profiles||0} profiles</summary>
       {!!r.tool_plan.coverage_checks && <small>Scope checks · {r.tool_plan.coverage_checks} · {r.tool_plan.semantic_reads||0} reads mapped by the model · {r.tool_plan.unresolved?.length ? "Incomplete" : r.tool_plan.coverage_issues?.length ? "Alternative data found" : "No gaps detected"}{r.tool_plan.coverage_issues?.length ? " · "+r.tool_plan.coverage_issues.join(", ") : ""}</small>}
       {r.tool_plan.local?.length && <small>Local shortlist · {r.tool_plan.local.join(", ")}</small>}
       <small>Compared · {r.tool_plan.compared.join(", ")||"None"}</small>
       <small>Suggested · {r.tool_plan.suggested.join(", ")||"None"}</small>
       <small>Successful tools · {r.tool_plan.used.join(", ")||"None recorded"}</small>
     </details>}
     {r.route_llm!=null && r.route_decisions!=null && <small>Routing included above · LLM {dollars(r.route_llm)} · Decisions {dollars(r.route_decisions)}{r.compact_draft?" · Drafted without tools":""}</small>}
     <small>{Object.entries(r.models).map(([m,[i,o,c]])=>m+" · "+i+" in / "+o+" out / "+c+" cached").join(" · ")||"No LLM tokens recorded"} · Models {dollars(r.llm)} · Decisions {r.tokens} tokens ({dollars(r.decisions)}) · E2B {r.seconds.toFixed(2)} s ({dollars(r.e2b)})</small>
   </div>)}</details>
   </>}
 </section>
}
