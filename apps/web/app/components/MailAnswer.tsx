"use client";

import { Fragment, useMemo, useState } from "react";
import type { Attachment } from "../AttachmentWidget";
import { EmailThreadButton, fileOf, type MailThreadRef } from "./EmailThread";
import { Markdown } from "./Markdown";
import { mailSections } from "./mailSections";

const SHOW = 3;

/** The emails of one part. A few are shown, those with files first; the rest (repeated notices) unfold. */
function MailRows({ refs, files }: { refs: MailThreadRef[]; files: Attachment[] }) {
  const [all, setAll] = useState(false);
  const more = refs.length - SHOW;
  const has = (r: MailThreadRef) => Number(files.some((f) => fileOf(f, r)));
  const rows = more > 1 ? [...refs].sort((a, b) => has(b) - has(a)) : refs;
  return (
    <>
      <EmailThreadButton refs={more > 1 && !all ? rows.slice(0, SHOW) : rows} files={files} />
      {more > 1 ? (
        <button type="button" className="btn secondary small mail-more" aria-expanded={all} onClick={() => setAll(!all)}>
          {all ? "Show fewer" : `Show ${more} more emails`}
        </button>
      ) : null}
    </>
  );
}

/** An answer, with each email it talks about openable right under the words about it, and that email's files with it. */
export function MailAnswer({ text, refs, files }: { text: string; refs: MailThreadRef[]; files: Attachment[] }) {
  const { sections, rest } = useMemo(() => mailSections(text, refs), [text, refs]);
  if (!refs.length) return <Markdown text={text} />;
  return (
    <>
      {sections.map((s, i) => (
        <Fragment key={i}>
          {s.text ? <Markdown text={s.text} /> : null}
          <MailRows refs={s.refs} files={files} />
        </Fragment>
      ))}
      <MailRows refs={rest} files={files} />
    </>
  );
}

/** The files that are shown under one of these emails, so the answer doesn't list them again at its end. */
export function ownFiles(files: Attachment[], refs: MailThreadRef[]) {
  return files.filter((f) => refs.some((r) => fileOf(f, r)));
}
