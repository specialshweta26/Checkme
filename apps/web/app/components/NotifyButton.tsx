"use client";

import { useEffect, useState } from "react";
import { disablePush, enablePush, pushState, testPush, type PushState } from "../push";

export function usePush() {
  const [state, setState] = useState<PushState | "">("");
  useEffect(() => {
    const read = () => void pushState().then(setState).catch(() => setState("unsupported"));
    read();
    window.addEventListener("push-changed", read);
    return () => window.removeEventListener("push-changed", read);
  }, []);
  return state;
}

const HELP: Partial<Record<PushState, string>> = {
  install: "On an iPhone or iPad: tap Share, then Add to Home Screen, open Lumio from there and turn notifications on.",
  blocked: "This browser blocks notifications from Lumio. Allow them in the browser's site settings, then reload.",
  unsupported: "This browser can't show notifications.",
};

/** Turns notifications on for this browser. ``quiet`` shows nothing once they are on (or can't be). */
export function NotifyButton({ quiet = false, lead = "" }: { quiet?: boolean; lead?: string }) {
  const state = usePush();
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  if (!state || state === "desktop" || (quiet && ["on", "unsupported"].includes(state) && !note)) return null;

  async function run(fn: () => Promise<unknown>, done = "") {
    setBusy(true);
    setNote("");
    try {
      await fn();
      setNote(done);
    } catch (e) {
      setNote(e instanceof Error ? e.message : "That didn't work. Try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="notify-on">
      {lead && state === "off" ? <span className="notify-on-lead">{lead}</span> : null}
      {state === "off" ? (
        <button type="button" className="notify-on-btn" disabled={busy} onClick={() => run(async () => {
          if ((await enablePush()) === "on") {
            setNote("Notifications are on.");
            await testPush();
          }
        }, "")}>
          Turn on notifications
        </button>
      ) : state === "on" && !quiet ? (
        <>
          <span className="notify-on-lead">On in this browser</span>
          <button type="button" disabled={busy} onClick={() => run(async () => {
            if ((await testPush()).result !== "sent") throw new Error("The test couldn't be sent. Turn notifications off and on again.");
          }, "Test sent.")}>
            Send a test
          </button>
          <button type="button" disabled={busy} onClick={() => run(disablePush)}>
            Turn off
          </button>
        </>
      ) : null}
      {HELP[state] ? <span className="notify-on-lead">{HELP[state]}</span> : null}
      {note ? <span role="status" className="notify-on-lead">{note}</span> : null}
    </div>
  );
}
