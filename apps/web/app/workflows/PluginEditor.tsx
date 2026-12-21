"use client";

// What one agent step plugs in (docs/AGENT_BUILDER.md "Agent plug-ins"): its model, memory, knowledge, databases, apps,
// APIs and skills, and the agents it may hand work to. Everything listed is the signed-in user's own.

import { useContext, createContext, useEffect, useRef, useState, type ReactNode } from "react";
import { Select } from "../components/Select";
import { WfIcon } from "../components/WorkflowIcons";
import { listSkills, type AgentSkill, type StepPlugins, type StepScope, type WorkflowStep } from "../lib";
import type { PlugKey } from "./Canvas";

export const PluginsContext = createContext<{ plugins: StepPlugins | null; memory: boolean; setMemory: (on: boolean) => void }>({ plugins: null, memory: false, setMemory: () => undefined });
const MAX_HANDOFF = 4;

function Section({ id, title, icon, focus, children }: { id: PlugKey; title: string; icon: string; focus?: string; children: ReactNode }) {
  const ref = useRef<HTMLElement>(null);
  useEffect(() => {
    if (focus === id) ref.current?.scrollIntoView({ block: "center", behavior: "smooth" });
  }, [focus, id]);
  return (
    <section ref={ref} className={`wfp${focus === id ? " on" : ""}`} aria-label={title}>
      <h4>
        <WfIcon name={icon} size={16} /> {title}
      </h4>
      {children}
    </section>
  );
}

function Choices({ label, all, value, items, onChange, empty }: { label: string; all: string; value: string[] | undefined; items: { id: string; name: string }[]; onChange: (v: string[] | undefined) => void; empty: ReactNode }) {
  if (!items.length && value === undefined) return <p className="faint">{empty}</p>;
  return (
    <div className="wfp-choices" role="group" aria-label={label}>
      <label className="wf-check">
        <input type="checkbox" checked={value === undefined} onChange={(e) => onChange(e.target.checked ? undefined : [])} />
        {all}
      </label>
      {value !== undefined
        ? items.map((it) => (
            <label key={it.id} className="wf-check wfp-item">
              <input type="checkbox" checked={value.includes(it.id)} onChange={() => onChange(value.includes(it.id) ? value.filter((x) => x !== it.id) : [...value, it.id])} />
              {it.name}
            </label>
          ))
        : null}
    </div>
  );
}

export function PluginEditor({ step, agentId, lead, focus, onChange }: { step: WorkflowStep; agentId: string; lead?: boolean; focus?: string; onChange: (p: Partial<WorkflowStep>) => void }) {
  const { plugins, memory, setMemory } = useContext(PluginsContext);
  const [skills, setSkills] = useState<AgentSkill[]>([]);
  useEffect(() => {
    if (!agentId) return;
    let live = true;
    listSkills(agentId)
      .then((d) => live && setSkills(d.skills || []))
      .catch(() => live && setSkills([]));
    return () => {
      live = false;
    };
  }, [agentId]);
  const scope = step.scope || {};
  const set = (patch: Partial<StepScope>) => {
    const next: StepScope = { ...scope, ...patch };
    for (const k of Object.keys(next) as (keyof StepScope)[]) if (next[k] === undefined) delete next[k];
    onChange({ scope: Object.keys(next).length ? next : undefined });
  };
  const model = step.model || {};
  const key = plugins?.models.find((k) => k.id === model.key_id);
  const own = plugins?.agent_models[agentId] || plugins?.default_model;
  const helpers = step.handoff || [];
  const others = (plugins?.agents || []).filter((a) => a.id !== agentId);

  // Apps, databases and APIs are one choice for the user; they are saved as two lists.
  const tools = plugins?.tools || [];
  const apis = plugins?.apis || [];
  const limited = scope.connectors !== undefined || scope.apis !== undefined;
  const conns = scope.connectors ?? tools.map((t) => t.id);
  const apiIds = scope.apis ?? apis.map((a) => a.id);
  const rows = [
    ...tools.map((t) => ({ ...t, api: false, group: t.database ? "Databases" : "Apps" })),
    ...apis.map((a) => ({ ...a, api: true, group: a.database ? "Databases" : "APIs" })),
  ];
  const flip = (r: { id: string; api: boolean }) => {
    const list = r.api ? apiIds : conns;
    const next = list.includes(r.id) ? list.filter((x) => x !== r.id) : [...list, r.id];
    set(r.api ? { apis: next, connectors: conns } : { connectors: next, apis: apiIds });
  };

  return (
    <div className="wfp-all">
      <Section id="model" title="Model" icon="model" focus={focus}>
        <Select
          label="Model"
          value={model.use === "fast" ? "fast" : model.key_id || ""}
          onChange={(v) => onChange({ model: v === "fast" ? { use: "fast" } : v ? { key_id: v, model: plugins?.models.find((k) => k.id === v)?.models[0] || "" } : null })}
          options={[
            { value: "", label: `The agent's own${own ? ` (${own})` : ""}` },
            { value: "fast", label: "Fast: cheaper, for simple steps" },
            ...(plugins?.models || []).map((k) => ({ value: k.id, label: `${k.label} ••••${k.hint}` })),
          ]}
        />
        {model.key_id ? (
          <>
            <input
              list={`wfp-models-${step.id || "lead"}`}
              aria-label="Model name"
              placeholder="Pick or type a model"
              value={model.model || ""}
              onChange={(e) => onChange({ model: { key_id: model.key_id, model: e.target.value } })}
            />
            <datalist id={`wfp-models-${step.id || "lead"}`}>
              {(key?.models || []).map((m) => (
                <option key={m} value={m} />
              ))}
            </datalist>
          </>
        ) : null}
        {plugins && !plugins.models.length ? (
          <p className="faint">
            To use OpenAI, Claude, Gemini or another provider here, <a href="/models">add your key</a>.
          </p>
        ) : null}
      </Section>

      <Section id="memory" title="Memory" icon="memory" focus={focus}>
        <p className="faint">
          The agent uses what it knows about you. Lumio picks the embedding model, so every agent can search the same memory. <a href="/knowledge">Where memory is kept</a>
        </p>
        <label className="wf-check">
          <input type="checkbox" checked={memory} onChange={(e) => setMemory(e.target.checked)} />
          This workflow remembers its earlier runs
        </label>
      </Section>

      <Section id="knowledge" title="Knowledge and knowledge graph" icon="knowledge" focus={focus}>
        <Choices
          label="Knowledge"
          all="Everything the agent can search"
          value={scope.knowledge}
          items={plugins?.knowledge || []}
          onChange={(v) => set({ knowledge: v })}
          empty="No knowledge base is linked yet. Link one to search your documents, wiki and knowledge graph."
        />
        <a href="/knowledge">Link a knowledge base</a>
      </Section>

      <Section id={focus === "database" ? "database" : "tools"} title="Tools, databases and APIs" icon="tools" focus={focus}>
        <label className="wf-check">
          <input type="checkbox" checked={!limited} onChange={(e) => set(e.target.checked ? { connectors: undefined, apis: undefined } : { connectors: [], apis: [] })} />
          Everything the agent can use
        </label>
        {["Databases", "Apps", "APIs"].map((g) => {
          const list = rows.filter((r) => r.group === g);
          if (!list.length) return null;
          return (
            <div key={g} className="wfp-group">
              <span className="wfp-label">{g}</span>
              {limited ? (
                list.map((r) => (
                  <label key={r.id} className="wf-check wfp-item">
                    <input type="checkbox" checked={(r.api ? apiIds : conns).includes(r.id)} onChange={() => flip(r)} />
                    {r.name}
                  </label>
                ))
              ) : (
                <span className="faint">{list.map((r) => r.name).join(", ")}</span>
              )}
            </div>
          );
        })}
        <p className="faint">
          <a href="/connectors">Connect an app or database</a> · <a href="/api-connections">Add an API</a>
        </p>
        <Choices label="Skills" all="All of the agent's skills" value={scope.skills} items={skills.map((s) => ({ id: s.id, name: s.name }))} onChange={(v) => set({ skills: v })} empty="This agent has no skills yet." />
      </Section>

      {lead ? null : (
        <Section id="handoff" title="Hand over to other agents" icon="handoff" focus={focus}>
          {others.length ? (
            <>
              <p className="faint">The step may pass parts of its work to these agents, who use their own tools and memory. Up to {MAX_HANDOFF}.</p>
              {others.map((a) => (
                <label key={a.id} className="wf-check wfp-item">
                  <input
                    type="checkbox"
                    checked={helpers.includes(a.id)}
                    disabled={!helpers.includes(a.id) && helpers.length >= MAX_HANDOFF}
                    onChange={() => {
                      const next = helpers.includes(a.id) ? helpers.filter((x) => x !== a.id) : [...helpers, a.id];
                      onChange({ handoff: next.length ? next : undefined });
                    }}
                  />
                  <span>
                    {a.name}
                    {a.title ? <span className="faint"> · {a.title}</span> : null}
                  </span>
                </label>
              ))}
            </>
          ) : (
            <p className="faint">You have one agent. Create another in the sidebar to hand work over.</p>
          )}
        </Section>
      )}
    </div>
  );
}
