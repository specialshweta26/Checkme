"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  answerApproval,
  answerGoalProposal,
  approveChatApproval,
  decideApprovals,
  decideRun,
  dismissChatApproval,
  finishTodo,
  listNeeds,
  mailAct,
  needLater,
  NEEDS_EVENT,
  relativeTime,
  sayInChat,
  setGoalStatus,
  type ApprovalKind,
  type NeedItem,
  type Needs,
} from "../lib";

// Needs you (docs/NEEDS_YOU.md): the one list of everything waiting for the user, and what can be done with each item.
// The page and the chat home both use this, so an item always offers the same thing in the same words.

const REFRESH_MS = 30_000;

export type NeedAction = { label: string; doing?: string; href?: string; run?: () => Promise<string>; /** Goes on after the click: don't wait for it. */ slow?: boolean };

export function useNeeds() {
  const [needs, setNeeds] = useState<Needs | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  // Decided here, but the server may still list it until the work behind it has started.
  const gone = useRef<Set<string>>(new Set());

  const load = useCallback(async () => {
    try {
      const next = await listNeeds();
      setNeeds(next);
      setError("");
    } catch (e: any) {
      setNeeds((cur) => cur || { items: [], count: 0, counts: { approvals: 0, replies: 0, bills: 0, goals: 0 } });
      setError(e.message);
    }
  }, []);

  useEffect(() => {
    void load();
    const tick = window.setInterval(() => document.visibilityState === "visible" && void load(), REFRESH_MS);
    window.addEventListener("focus", load);
    return () => {
      window.clearInterval(tick);
      window.removeEventListener("focus", load);
    };
  }, [load]);

  const changed = useCallback(async () => {
    await load();
    window.dispatchEvent(new Event(NEEDS_EVENT)); // the count in the menu
  }, [load]);

  async function act(item: NeedItem, action: NeedAction): Promise<boolean> {
    if (!action.run || busy) return false;
    setError("");
    setNotice("");
    if (action.slow) {
      gone.current.add(item.id);
      setNotice(action.doing || "On it.");
      action.run().then((said) => said && setNotice(said)).catch((e) => {
        gone.current.delete(item.id);
        setNotice("");
        setError(e.message);
      }).finally(() => void changed());
      setNeeds((cur) => cur && { ...cur });
      return true;
    }
    setBusy(item.id);
    try {
      setNotice(await action.run());
      gone.current.add(item.id);
      await changed();
      return true;
    } catch (e: any) {
      setError(e.message);
      void load();
      return false;
    } finally {
      setBusy("");
    }
  }

  const items = (needs?.items || []).filter((i) => !gone.current.has(i.id)).map((i) => ({ ...i, title: plainTitle(i.title) }));
  return { items, ready: needs !== null, error, notice, busy, act, reload: changed, setError, setNotice };
}

/** An action's name as words: "Outlook: send_message" is "Outlook: send message", "Local_mcp: gateway__execute" is "Local mcp: execute". */
export function plainTitle(title: string) {
  const m = /^([\w -]{1,40}): (\w*_\w*)(?=$| “)/.exec(title);
  return m ? `${m[1].replace(/_+/g, " ")}: ${(m[2].split("__").pop() || m[2]).replace(/_+/g, " ").trim()}${title.slice(m[0].length)}` : title;
}

/** When it matters, in as few words as possible: "12 min left", "Today", "2 days late". */
export function needWhen(item: NeedItem): string {
  if (item.expired) return "Ran out";
  if (item.expires_at) {
    const mins = Math.round((item.expires_at * 1000 - Date.now()) / 60_000);
    return mins <= 0 ? "Running out" : mins < 60 ? `${mins} min left` : "";
  }
  if (item.due_at) {
    const due = new Date(item.due_at);
    const day = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
    const days = Math.round((day(due) - day(new Date())) / 86_400_000);
    if (days < 0) return days === -1 ? "1 day late" : `${-days} days late`;
    if (days === 0) return "Today";
    if (days === 1) return "Tomorrow";
    return days < 7 ? due.toLocaleDateString(undefined, { weekday: "long" }) : due.toLocaleDateString(undefined, { day: "numeric", month: "short" });
  }
  return relativeTime(item.since || undefined);
}

export const needHref = (item: NeedItem) => `/needs?item=${encodeURIComponent(item.id)}`;

export const later = (item: NeedItem): NeedAction => ({
  label: "Remind me tomorrow",
  run: async () => {
    await needLater(item.id);
    return "Put off. You'll get a reminder tomorrow morning.";
  },
});

export const batchable = (i: NeedItem) => (i.kind === "plan" || (i.kind === "action" && !i.expired)) && Boolean(i.job_id);

export async function decideMany(items: NeedItem[], approve: boolean): Promise<string> {
  const out = await decideApprovals(items.map((i) => ({ id: i.id, kind: i.kind as ApprovalKind, job_id: i.job_id as string, token: i.token, approve })));
  const failed = out.results.filter((r) => !r.ok);
  if (failed.length && !out.done) throw new Error(failed[0].error || "Couldn't apply that");
  const done = items.length === 1 ? (approve ? "Approved." : "Declined.") : `${out.done} ${approve ? "approved" : "declined"}.`;
  return done + (failed.length ? ` ${failed.length} couldn't be: ${failed[0].error}` : approve ? " It carries on in the background." : "");
}

const decide = (item: NeedItem, approve: boolean, label: string): NeedAction => ({ label, run: () => decideMany([item], approve) });
const say = (text: string, work: () => Promise<unknown>) => async () => {
  await work();
  return text;
};

/** The two things to do about an item. ``typed`` is what the user wrote for it: a reply, or an answer. */
export function needActions(item: NeedItem, typed = ""): { main: NeedAction; second?: NeedAction } {
  const name = item.agent_name || "Your agent";
  const chat: NeedAction = { label: "Open the chat", href: item.href || "/chat" };
  switch (item.kind) {
    case "plan":
      return { main: decide(item, true, "Start it"), second: decide(item, false, "Don't run it") };
    case "action":
      return item.expired ? { main: chat, second: decide(item, false, "Decline") } : { main: decide(item, true, "Approve"), second: decide(item, false, "Decline") };
    case "chat":
      return {
        main: { label: "Approve", slow: true, doing: `Approved. ${name} is doing it now, and the result will be in the chat.`, run: say(`Done. ${name} wrote the result in the chat.`, () => approveChatApproval(item)) },
        second: { label: "Decline", run: say("Declined. It won't run.", () => dismissChatApproval(item.message_id as number, item.token as string)) },
      };
    case "question":
      return {
        main: typed.trim() ? { label: "Send answer", run: say("Answered. Your agent carries on.", () => answerApproval(item.job_id as string, typed)) } : { label: "Answer in the chat", href: item.href },
      };
    case "handoff":
      return { main: { label: "Take your turn", href: item.href || "/chat" } };
    case "run":
      return {
        main: { label: "Run it", run: say("Started. The result will be in your Daily Digest.", () => decideRun(item.run_id as string, true)) },
        second: { label: "Don't run it", run: say("Declined. It won't run.", () => decideRun(item.run_id as string, false)) },
      };
    case "request":
      return { main: { label: "Read it and decide", href: item.href } };
    case "mail":
      return { main: { label: "Send reply", run: say("Sent.", () => mailAct(item.mail_id as string, "send", { draft: typed })) }, second: later(item) };
    case "promise":
    case "bill": {
      const bill = item.kind === "bill";
      const done: NeedAction = {
        label: bill ? "Mark as paid" : "Mark as done",
        run: say(bill ? "Marked as paid." : "Marked as done.", () => finishTodo(bill ? "bill" : "commitment", item.record_id as number)),
      };
      return item.href && bill ? { main: { label: "Open the bill", href: item.href }, second: done } : { main: done, second: item.href ? { label: "Open the email", href: item.href } : later(item) };
    }
    case "goal":
      return {
        main: { label: "Add this goal", run: say("Added to your goals.", () => setGoalStatus(item.goal_id as string, "active")) },
        second: { label: "Not a goal", run: say("Removed.", () => setGoalStatus(item.goal_id as string, "retired")) },
      };
    case "proposal":
      return {
        main: { label: "Yes, change it", run: say("Changed.", () => answerGoalProposal(item.record_id as number, true)) },
        second: { label: "Keep it as it is", run: say("Kept as it is.", () => answerGoalProposal(item.record_id as number, false)) },
      };
    case "checkin":
      return {
        main: { label: "Send answer", slow: true, doing: "Sent. The reply will be in the goal's chat.", run: say("", () => sayInChat(typed, item.session_id as string, item.agent_id)) },
        second: later(item),
      };
  }
}

/** On the chat home an item gets its action only when everything it would do is in sight there; else it opens. */
export function homeActions(item: NeedItem): { main: NeedAction; second?: NeedAction } {
  const read = (label: string, second?: NeedAction) => ({ main: { label, href: needHref(item) }, second });
  if (item.kind === "mail") return read(item.draft ? "Read the reply" : "Write a reply", later(item));
  if (item.kind === "checkin" || item.kind === "question") return read("Answer", item.kind === "checkin" ? later(item) : undefined);
  if (item.text.length > 280 || item.lines.length > 4) return read("Read and decide");
  return needActions(item);
}

/** "To: ana@acme.com" as a label and a value. */
export function fact(line: string): [string, string] {
  const at = line.indexOf(": ");
  return at > 0 && at < 24 ? [line.slice(0, at), line.slice(at + 2)] : ["", line];
}

export function Facts({ lines, steps = false }: { lines: string[]; steps?: boolean }) {
  if (!lines.length) return null;
  if (steps || lines.some((l) => !fact(l)[0])) {
    const List = steps ? "ol" : "ul";
    return <List className="need-steps">{lines.map((l, i) => <li key={i}>{l}</li>)}</List>;
  }
  return (
    <dl className="need-facts">
      {lines.map((l, i) => (
        <div key={i}>
          <dt>{fact(l)[0]}</dt>
          <dd>{fact(l)[1]}</dd>
        </div>
      ))}
    </dl>
  );
}
