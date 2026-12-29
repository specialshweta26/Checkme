"use client";

import { Fragment, useMemo, useState } from "react";
import type { Attachment } from "../AttachmentWidget";
import { EmailThreadButton, type MailThreadRef } from "./EmailThread";
import { Markdown } from "./Markdown";
import { mailSections } from "./mailSections";

const SHOW = 4;

/** An answer, with each email it talks about openable right under the words about it, and that email's files with it. */
export function MailAnswer({ text, refs, files }: { text: string; refs: MailThreadRef[]; files: Attachment[] }) {
  const { sections, rest } = useMemo(() => mailSections(text, refs), [text, refs]);
  const [all, setAll] = useState(false);
  if (!refs.length) return <Markdown text={text} />;
  return (
    <>
      {sections.map((s, i) => (
        <Fragment key={i}>
          {s.text ? <Markdown text={s.text} /> : null}
          <EmailThreadButton refs={s.refs} files={files} />
        </Fragment>
      ))}
      <EmailThreadButton refs={all ? rest : rest.slice(0, SHOW)} files={files} />
      {rest.length > SHOW && !all ? (
        <button type="button" className="btn secondary small" onClick={() => setAll(true)}>
          Show {rest.length - SHOW} more emails
        </button>
      ) : null}
    </>
  );
}

/** The files that are shown under one of these emails, so the answer doesn't list them again at its end. */
export function ownFiles(files: Attachment[], refs: MailThreadRef[]) {
  const ids = new Set(refs.map((r) => r.message_id).filter(Boolean));
  return files.filter((f) => f.message_id && ids.has(f.message_id));
}
