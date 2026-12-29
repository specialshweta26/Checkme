"use client";

import s from "./Followups.module.css";

// What to do after an answer (apps/api/app/agent/followups.py). A report or slides are offered only when the model judged
// the question analytical; either one starts a new, deeper analysis in this chat (docs/REPORTS.md).
export function Followups({
  data,
  draft,
  make,
}: {
  data?: { report?: string | null; drafts?: string[] };
  draft: (text: string) => void;
  make: (tool: "report" | "slides", ask: string) => void;
}) {
  const title = typeof data?.report === "string" ? data.report : "";
  const options = Array.isArray(data?.drafts)
    ? data.drafts.filter((v) => typeof v === "string" && v.trim()).slice(0, 3)
    : [];
  if (!title && !options.length) return null;
  return (
    <div aria-label="Suggested follow-ups" className={s.options}>
      {title && (
        <div className={s.make}>
          <span>
            <strong>Take this to a meeting</strong>
            <small>{title}</small>
          </span>
          <span className={s.pair}>
            <button type="button" onClick={() => make("report", `Prepare a business report: ${title}`)}>
              Report
            </button>
            <button type="button" onClick={() => make("slides", `Prepare a slide deck: ${title}`)}>
              Slides
            </button>
          </span>
        </div>
      )}
      {options.map((label) => (
        <button type="button" key={label} onClick={() => draft(label)}>
          {label} <span aria-hidden>↗</span>
        </button>
      ))}
    </div>
  );
}
