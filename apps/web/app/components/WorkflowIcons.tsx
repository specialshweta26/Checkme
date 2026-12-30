import type { ReactNode } from "react";

// Icons for the workflow canvas, its chat diagram and run messages. 24px grid, 1.8 stroke, currentColor.

const PATHS: Record<string, ReactNode> = {
  flow: (
    <>
      <rect x="3" y="4" width="6" height="6" rx="1.8" />
      <rect x="15" y="14" width="6" height="6" rx="1.8" />
      <path d="M9 7h3.5A2.5 2.5 0 0 1 15 9.5V12a5 5 0 0 0 0 5" />
    </>
  ),
  manual: <path d="M8 5.5v13l10.5-6.5L8 5.5Z" />,
  schedule: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M12 7.5V12l3 2" />
    </>
  ),
  webhook: (
    <>
      <path d="M12 3v6M12 15v6M4.5 7.5l5 3M14.5 13.5l5 3M19.5 7.5l-5 3M9.5 13.5l-5 3" />
      <circle cx="12" cy="12" r="3" />
    </>
  ),
  mail: (
    <>
      <rect x="3.5" y="5.5" width="17" height="13" rx="2.5" />
      <path d="m4.5 7.5 7.5 6 7.5-6" />
    </>
  ),
  meeting: (
    <>
      <rect x="4" y="5" width="16" height="15" rx="2.5" />
      <path d="M4 10h16M8.5 3v4M15.5 3v4" />
    </>
  ),
  page: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M3.5 12h17M12 3.5c3 3 3 14 0 17M12 3.5c-3 3-3 14 0 17" />
    </>
  ),
  agent: (
    <>
      <rect x="5" y="8" width="14" height="11" rx="3.5" />
      <path d="M12 8V4.5M9.5 13v1M14.5 13v1M2.5 12.5v3M21.5 12.5v3" />
    </>
  ),
  api: <path d="M9.5 14.5 14.5 9.5M8 11 6 13a3.5 3.5 0 0 0 5 5l2-2M16 13l2-2a3.5 3.5 0 0 0-5-5l-2 2" />,
  code: <path d="m8.5 7-5 5 5 5M15.5 7l5 5-5 5" />,
  transform: <path d="M4 8h14M15 5l3.5 3L15 11M20 16H6M9 13l-3.5 3L9 19" />,
  dedup: <path d="M4 6h16l-6 7v5.5l-4-2V13L4 6Z" />,
  sub_workflow: (
    <>
      <rect x="3.5" y="4" width="7" height="6" rx="1.8" />
      <rect x="13.5" y="14" width="7" height="6" rx="1.8" />
      <path d="M7 10v4a3 3 0 0 0 3 3h3.5" />
    </>
  ),
  merge: <path d="M4 6h3c4 0 4 6 8 6h5M4 18h3c4 0 4-6 8-6M17 9l3 3-3 3" />,
  router: <path d="M4 12h5c4 0 4-6 8-6h3M9 12c4 0 4 6 8 6h3M17.5 3.5 20 6l-2.5 2.5M17.5 15.5 20 18l-2.5 2.5" />,
  if: <path d="M12 3.5 20.5 12 12 20.5 3.5 12 12 3.5ZM10.3 10.2a1.8 1.8 0 1 1 2.6 1.6c-.6.3-.9.7-.9 1.3M12 15.6v.1" />,
  switch: <path d="M4 12h4M8 12c4 0 3-7 8-7h4M8 12h12M8 12c4 0 3 7 8 7h4" />,
  trash: <path d="M5 7h14M10 7V4.5h4V7M7 7l.8 12h8.4L17 7M10.3 10.5v5M13.7 10.5v5" />,
  copy: (
    <>
      <rect x="8.5" y="8.5" width="11" height="11" rx="2.2" />
      <path d="M15.5 5.5v-1h-11v11h1" />
    </>
  ),
  undo: <path d="M8 5 4 9l4 4M4 9h10a5.5 5.5 0 0 1 0 11h-3" />,
  redo: <path d="m16 5 4 4-4 4M20 9H10a5.5 5.5 0 0 0 0 11h3" />,
  supervisor: <path d="m12 4 2.3 4.9 5.2.7-3.8 3.7 1 5.3L12 16l-4.7 2.6 1-5.3L4.5 9.6l5.2-.7L12 4Z" />,
  result: <path d="M5 12.5 10 17.5 19.5 7" />,
  model: (
    <>
      <rect x="6.5" y="6.5" width="11" height="11" rx="2.5" />
      <path d="M10 3.5v3M14 3.5v3M10 17.5v3M14 17.5v3M3.5 10h3M3.5 14h3M17.5 10h3M17.5 14h3" />
    </>
  ),
  memory: (
    <>
      <path d="M12 5.5A3 3 0 0 0 6.5 7 3.2 3.2 0 0 0 5 12.5 3.2 3.2 0 0 0 7 18a3 3 0 0 0 5 .5V5.5ZM12 5.5A3 3 0 0 1 17.5 7a3.2 3.2 0 0 1 1.5 5.5A3.2 3.2 0 0 1 17 18a3 3 0 0 1-5 .5" />
    </>
  ),
  knowledge: (
    <>
      <circle cx="6" cy="7" r="2.3" />
      <circle cx="18" cy="6" r="2.3" />
      <circle cx="12" cy="17.5" r="2.3" />
      <path d="M8.3 6.8 15.7 6.2M7.2 9l3.7 6.5M17 8.2l-4 7.3" />
    </>
  ),
  database: (
    <>
      <ellipse cx="12" cy="6" rx="7" ry="2.8" />
      <path d="M5 6v12c0 1.5 3.1 2.8 7 2.8s7-1.3 7-2.8V6M5 12c0 1.5 3.1 2.8 7 2.8s7-1.3 7-2.8" />
    </>
  ),
  tools: <path d="M14.5 6.5a4 4 0 0 1 5-1.5l-2.7 2.7 1.5 1.5L21 6.5a4 4 0 0 1-5.5 5L8 19a2 2 0 0 1-3-3l7.5-7.5a4 4 0 0 1 2-2Z" />,
  handoff: (
    <>
      <circle cx="7" cy="8" r="3" />
      <path d="M2.5 18.5a4.5 4.5 0 0 1 9 0M13.5 9h7M17.5 6l3 3-3 3" />
    </>
  ),
  prompt: <path d="M5 5.5h14a1.5 1.5 0 0 1 1.5 1.5v8.5A1.5 1.5 0 0 1 19 17h-7l-4.5 3.5V17H5a1.5 1.5 0 0 1-1.5-1.5V7A1.5 1.5 0 0 1 5 5.5ZM8 9.5h8M8 13h5" />,
  filter: <path d="M4 7h16M7 12h10M10 17h4" />,
  app: (
    <>
      <rect x="4" y="4" width="6.5" height="6.5" rx="1.8" />
      <rect x="13.5" y="4" width="6.5" height="6.5" rx="1.8" />
      <rect x="4" y="13.5" width="6.5" height="6.5" rx="1.8" />
      <path d="M16.75 13.5v6.5M13.5 16.75H20" />
    </>
  ),
  plus: <path d="M12 5.5v13M5.5 12h13" />,
  spark: <path d="M12 3.5 13.8 9 19.5 11 13.8 13 12 18.5 10.2 13 4.5 11 10.2 9 12 3.5ZM18.5 16v4M16.5 18h4" />,
};

/** An app's mark: its initials on a colour of its own, the same everywhere. Works for any app a user names. */
function AppMark({ app, size }: { app: string; size: number }) {
  const words = app.trim().split(/[^\p{L}\p{N}]+/u).filter(Boolean);
  const text = (words.length > 1 ? words[0][0] + words[1][0] : (words[0] || "?").slice(0, 2)).toUpperCase();
  const hue = Array.from(app.toLowerCase()).reduce((h, c) => (h * 31 + c.codePointAt(0)!) % 360, 7);
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden>
      <rect x="1" y="1" width="22" height="22" rx="6" fill={`hsl(${hue} 52% 38%)`} />
      <text x="12" y="16" textAnchor="middle" fontSize="10.5" fontWeight="700" fill="#fff">
        {text}
      </text>
    </svg>
  );
}

export function WfIcon({ name, size = 20 }: { name: string; size?: number }) {
  if (name.startsWith("app:") && name.length > 4) return <AppMark app={name.slice(4)} size={size} />;
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      {PATHS[name] || PATHS.agent}
    </svg>
  );
}
