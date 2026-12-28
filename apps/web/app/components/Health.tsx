"use client";

import { useCallback, useEffect, useState } from "react";
import { AppShell } from "./AppShell";
import { IconCheck, IconPhone, IconPulse } from "./GoalIcons";
import { Modal } from "./Modal";
import { getMe, type Me } from "../lib";
import { PageHead, Tabs } from "./PageHead";
import base from "./Discovery.module.css";
import s from "./Health.module.css";

// Health (docs/HEALTH.md): link a phone, see what it sends. Names and units are the phone's own; nothing here is a fixed list.

type Day = { day: string; value: number | null; more?: Record<string, string | number> };
type Data = {
  linked: boolean;
  last_at: string | null;
  address: string;
  days: number;
  today: string;
  measures: Record<string, { unit: string; days: Day[] }>;
  workouts: ({ day: string; at: string; minutes: number | null; name?: string } & Record<string, string | number | null | undefined>)[];
};

async function call<T>(path = "", method = "GET"): Promise<T> {
  const res = await fetch("/api/health-data" + path, { method, cache: "no-store", credentials: "include" });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "That didn't work. Try again.");
  return data as T;
}

const title = (name: string) => name.charAt(0).toUpperCase() + name.slice(1);
const amount = (n: number) => n.toLocaleString("en-IN", { maximumFractionDigits: Math.abs(n) < 100 ? 1 : 0 });
const when = (iso: string) => new Date(iso).toLocaleString("en-IN", { weekday: "short", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });

function Copy({ value, label }: { value: string; label: string }) {
  const [done, setDone] = useState(false);
  return (
    <div className={s.copy}>
      <small>{label}</small>
      <code>{value}</code>
      <button type="button" onClick={async () => {
        await navigator.clipboard.writeText(value);
        setDone(true);
        window.setTimeout(() => setDone(false), 2000);
      }}>{done ? "Copied" : "Copy"}</button>
    </div>
  );
}

/** One measure: its latest figure and a bar for each day. */
function Measure({ name, unit, days, all }: { name: string; unit: string; days: Day[]; all: string[] }) {
  const byDay = new Map(days.map((d) => [d.day, d]));
  const values = days.map((d) => d.value).filter((v): v is number => v !== null);
  const last = days[days.length - 1];
  const top = Math.max(...values, 0);
  // Weight or pulse barely moves from zero's point of view, so bars start just under the lowest day.
  const floor = values.length && Math.min(...values) > top * 0.6 ? Math.min(...values) * 0.98 - top * 0.02 : 0;
  const parts = last.value === null ? Object.entries(last.more || {}).filter(([, v]) => typeof v === "number") : []; // e.g. blood pressure
  return (
    <li className={s.measure}>
      <span>{title(name)}</span>
      <strong>{last.value === null ? parts.map(([, v]) => v).join(" / ") || "–" : amount(last.value)} <small>{unit}</small></strong>
      {parts.length ? <small>{parts.map(([k]) => k).join(" / ")}</small> : null}
      {values.length > 1 ? (
        <span className={s.bars} role="img" aria-label={`${values.length} days, from ${amount(Math.min(...values))} to ${amount(top)} ${unit}`}>
          {all.map((d) => {
            const v = byDay.get(d)?.value;
            return <i key={d} title={v == null ? `${d}: nothing` : `${d}: ${amount(v)} ${unit}`} style={{ height: v == null || top <= floor ? 3 : Math.max(3, ((v - floor) / (top - floor)) * 44) }} className={v == null ? s.none : ""} />;
          })}
        </span>
      ) : null}
      <small>{last.day === all[all.length - 1] ? "Today" : new Date(last.day + "T12:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" })}</small>
    </li>
  );
}

export function Health() {
  const [me, setMe] = useState<Me | null>(null);
  const [data, setData] = useState<Data | null>(null);
  const [key, setKey] = useState("");
  const [way, setWay] = useState<"app" | "shortcut">("shortcut");
  const [leaving, setLeaving] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(async () => setData(await call<Data>()), []);
  const run = useCallback(async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : "That didn't work. Try again.");
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    void run(async () => {
      const user = await getMe();
      if (!user) return location.assign("/login");
      setMe(user);
      await load();
    });
    const again = () => {
      if (document.visibilityState === "visible") void load().catch(() => undefined);
    };
    const timer = window.setInterval(again, 15000); // the first message from the phone shows without a reload
    window.addEventListener("focus", again);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("focus", again);
    };
  }, [load, run]);

  const all = data ? Array.from({ length: data.days }, (_, i) => {
    const d = new Date(data.today + "T12:00");
    d.setDate(d.getDate() - data.days + 1 + i);
    return d.toLocaleDateString("en-CA");
  }) : [];
  const measures = Object.entries(data?.measures || {});
  const connect = () => run(async () => {
    setKey((await call<{ key: string }>("/link", "POST")).key);
    await load();
  });

  return (
    <AppShell current="health" me={me}>
      <main className={`page ${base.page}`}>
        <PageHead page="health" lead={<>Link your phone, and your agents can follow health goals from your real steps, sleep and workouts.</>} />
        {error ? <p role="alert" className={base.error}>{error}</p> : null}
        {!data ? (error ? <button onClick={() => run(load)}>Try again</button> : <p role="status">Loading…</p>) : (
          <>
            <div className={s.state}>
              <span className={data.last_at ? s.on : s.off} aria-hidden>{data.last_at ? <IconCheck size={20} /> : <IconPhone size={20} />}</span>
              <div>
                <strong>{data.last_at ? "Your phone is linked" : data.linked ? "Waiting for your phone" : "No phone linked"}</strong>
                <small>{data.last_at ? `Last received ${when(data.last_at)}` : data.linked ? "This page updates when the first data arrives." : "It takes about five minutes, once."}</small>
              </div>
              {data.linked ? <button disabled={busy} onClick={() => setLeaving(true)}>Unlink</button> : <button className="btn" disabled={busy} onClick={connect}>Link my phone</button>}
            </div>
            {measures.length ? (
              <section aria-label="Your measures">
                <h2>Last {data.days} days</h2>
                <ul className={s.measures}>{measures.map(([name, m]) => <Measure key={name} name={name} unit={m.unit} days={m.days} all={all} />)}</ul>
              </section>
            ) : null}
            {data.workouts.length ? (
              <section aria-label="Workouts">
                <h2>Workouts</h2>
                <ul className={s.workouts}>
                  {data.workouts.map((w) => (
                    <li key={w.at + w.name}><strong>{w.name || "Workout"}</strong><span>{[w.minutes != null ? `${amount(w.minutes)} min` : "", w.distance, w.activeEnergyBurned].filter(Boolean).join(" · ")}</span><small>{when(w.at)}</small></li>
                  ))}
                </ul>
              </section>
            ) : null}
            {data.linked ? (
              <section aria-label="Set up your phone">
                <h2>{data.last_at ? "Phone setup" : "Set up your phone"}</h2>
                <Copy label="Address" value={data.address} />
                {key ? (
                  <>
                    <Copy label="Your key" value={`Bearer ${key}`} />
                    <p>The key is shown once. It can only add health data; it can&apos;t read anything or sign in.</p>
                  </>
                ) : (
                  <div className={s.copy}>
                    <small>Your key</small>
                    <span className={s.hidden}>Shown once, when you linked. A new one replaces it.</span>
                    <button disabled={busy} onClick={connect}>Make a new key</button>
                  </div>
                )}
                <Tabs label="Way to send" value={way} onChange={setWay} options={[{ id: "shortcut", label: "Apple Shortcuts (free)" }, { id: "app", label: "An export app (more data)" }]} />
                {way === "shortcut" ? (
                  <ol className={s.steps}>
                    <li>On your iPhone, open <strong>Shortcuts</strong> and make a new shortcut called Lumio.</li>
                    <li>Add <strong>Find Health Samples</strong>. Set the type to Steps and the start date to today.</li>
                    <li>Add <strong>Calculate Statistics</strong> and choose Sum.</li>
                    <li>Add <strong>Get Contents of URL</strong> with the address above. Set the method to POST. Under Headers add <code>Authorization</code> with your key.</li>
                    <li>Set the request body to JSON. Add a number field called <code>steps</code> and choose the statistic as its value. Repeat steps 2 and 3 for anything else, such as weight, each with its own field.</li>
                    <li>Run it once and allow access. The numbers appear on this page.</li>
                    <li>Under <strong>Automation</strong>, run it every evening with Run Immediately.</li>
                  </ol>
                ) : (
                  <ol className={s.steps}>
                    <li>Install an app that sends Apple Health to a web address. <strong>Health Auto Export</strong> works; its automations are part of its paid Premium plan. It isn&apos;t made by Lumio.</li>
                    <li>In it, add an automation of type <strong>REST API</strong> with the address above and JSON format.</li>
                    <li>Under HTTP Headers add <code>Authorization</code> with your key.</li>
                    <li>Choose the measures to share, turn on Summarize Data, and run it once. The numbers appear on this page.</li>
                  </ol>
                )}
                <p>On Android, any app that sends Health Connect data as JSON to a web address works the same way.</p>
              </section>
            ) : null}
            <section aria-label="Trackers">
              <h2>Fitness trackers</h2>
              <p>Garmin, Oura, Whoop, Withings and most watches can save to Apple Health in their own app&apos;s settings. Turn that on, and they arrive here with your phone&apos;s data.</p>
              <p>For Fitbit and Google, look for Google Health on the <a className={s.inline} href="/connectors">Connectors</a> page. Strava isn&apos;t offered, because its rules don&apos;t allow its data to be used with AI.</p>
            </section>
            <section aria-label="Privacy">
              <h2>Who sees this</h2>
              <p>Only you and your own agents. Agents read it when you ask, and for goals where you agreed to it. It isn&apos;t added to their memory, and it is part of your data download and account deletion.</p>
            </section>
          </>
        )}
        {leaving ? (
          <Modal title="Unlink your phone" close={() => setLeaving(false)}>
            <p>Your phone&apos;s key stops working at once. You can keep the data already here, or delete it for good.</p>
            <div className={s.choice}>
              {([[false, "Keep the data"], [true, "Delete it all"]] as const).map(([erase, label]) => (
                <button key={label} className={erase ? base.error : ""} disabled={busy} onClick={() => run(async () => {
                  await call(`/link?erase=${erase}`, "DELETE");
                  setKey("");
                  setLeaving(false);
                  await load();
                })}>{label}</button>
              ))}
            </div>
          </Modal>
        ) : null}
      </main>
    </AppShell>
  );
}
