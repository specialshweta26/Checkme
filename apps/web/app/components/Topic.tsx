import type { ReactElement } from "react";
import type { NeedItem } from "../lib";

// The icon and colour of a subject (a bill, an email, a meeting), the same wherever it appears: the Daily Digest's sections
// and rows, and Needs you. Colours are the three card tints and the accent, so a user's own theme carries through
// (docs/DESIGN.md "Topics").

type Tone = "a" | "b" | "c" | "d";

const TOPICS = {
  todo: ["a", <><path d="m4 6.5 1.5 1.5L8 5.5M4 13l1.5 1.5L8 12M4 19.5 5.5 21 8 18.5" /><path d="M12 7h8M12 13.5h8M12 20h8" /></>],
  mail: ["c", <><rect x="3.5" y="5.5" width="17" height="13" rx="2.5" /><path d="m4.5 7.5 7.5 5.5 7.5-5.5" /></>],
  done: ["b", <><circle cx="12" cy="12" r="8.5" /><path d="m8.3 12.3 2.5 2.5 5-5.3" /></>],
  schedule: ["d", <><rect x="4" y="5.5" width="16" height="14.5" rx="2.5" /><path d="M4 10h16M8.5 3.5v4M15.5 3.5v4M8 14h2M14 14h2" /></>],
  working: ["a", <path d="M13 3 5 13.5h6L10 21l8-10.5h-6L13 3Z" />],
  routine: ["b", <path d="M5 11a7 7 0 0 1 12-4l2 2M19 13a7 7 0 0 1-12 4l-2-2M19 4.5V9h-4.5M5 19.5V15h4.5" />],
  reminder: ["a", <path d="M6 16.5V11a6 6 0 0 1 12 0v5.5l1.5 1.5h-15L6 16.5ZM10 20.5h4" />],
  briefing: ["d", <><circle cx="12" cy="12" r="4" /><path d="M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6 7 7M17 17l1.4 1.4M5.6 18.4 7 17M17 7l1.4-1.4" /></>],
  goal: ["b", <><circle cx="12" cy="12" r="8.5" /><circle cx="12" cy="12" r="4.5" /><path d="M12 12h.01" /></>],
  watch: ["c", <><circle cx="11" cy="11" r="6.5" /><path d="m16 16 4.5 4.5M8.5 11l1.8 1.8 3.2-3.4" /></>],
  approval: ["a", <><path d="M12 3.5 5 6.3v5.2c0 4.3 2.9 7.6 7 9 4.1-1.4 7-4.7 7-9V6.3l-7-2.8Z" /><path d="m8.8 12 2.2 2.2 4.2-4.4" /></>],
  question: ["d", <><path d="M6 16.5 4 20l4.2-1.4A8 8 0 1 0 6 16.5Z" /><path d="M9.8 9.7a2.2 2.2 0 1 1 3.2 2c-.7.4-1 .8-1 1.5M12 15.8h.01" /></>],
  bill: ["a", <><path d="M6 3.5h12v17l-2-1.5-2 1.5-2-1.5-2 1.5-2-1.5-2 1.5v-17Z" /><path d="M9 8.5h6M9 12.5h6" /></>],
  promise: ["c", <><circle cx="12" cy="12" r="8.5" /><path d="M12 7.5V12l3 2" /></>],
} satisfies Record<string, [Tone, ReactElement]>;

export type TopicName = keyof typeof TOPICS;

export function Topic({ name, size = "md" }: { name: TopicName; size?: "xs" | "sm" | "md" | "lg" }) {
  const [tone, body] = TOPICS[name];
  return (
    <span className={`topic topic-${tone} topic-${size}`} aria-hidden>
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">{body}</svg>
    </span>
  );
}

/** What kind of thing needs the user, as an icon and in a word or two. */
export const NEED_TOPIC: Record<NeedItem["kind"], [TopicName, string]> = {
  plan: ["todo", "Plan to check"],
  action: ["approval", "Approval"],
  chat: ["approval", "Approval"],
  question: ["question", "Question"],
  handoff: ["question", "Your turn"],
  run: ["routine", "Workflow"],
  request: ["approval", "Request"],
  mail: ["mail", "Reply"],
  promise: ["promise", "Promise"],
  bill: ["bill", "Bill"],
  checkin: ["goal", "Goal check-in"],
  goal: ["goal", "New goal"],
  proposal: ["goal", "Goal change"],
};

/** A section with nothing in it: its icon, a line on what will show up there, and what to do about it. */
export function Empty({ topic, children, href, action }: { topic: TopicName; children: string; href?: string; action?: string }) {
  return (
    <div className="topic-empty">
      <Topic name={topic} size="lg" />
      <p>{children}</p>
      {href ? <a className="btn secondary small" href={href}>{action}</a> : null}
    </div>
  );
}

/** Placeholder rows while a list loads. */
export function Waiting({ rows = 3 }: { rows?: number }) {
  return (
    <div className="topic-wait" role="status" aria-label="Loading">
      {Array.from({ length: rows }, (_, i) => <span key={i}><i /><b /></span>)}
    </div>
  );
}
