import type { MailThreadRef } from "./EmailThread";

// Splits an answer about several emails so that each email's button and files can sit right under the part that is about
// it (docs/CHAT.md "Emails in an answer"). Matching is on the email's own subject and sender, so it works however the
// answer is laid out: numbered items, bullets, headings or bold titles. What can't be placed goes under the answer.

export type MailSection = { text: string; refs: MailThreadRef[] };

const squash = (s: string) => s.replace(/[*_`#[\]]/g, "").replace(/[“”]/g, '"').replace(/[‘’]/g, "'").toLowerCase().replace(/\s+/g, " ").trim();
const subjectOf = (r: MailThreadRef) => squash(r.subject || "").replace(/^((re|fwd?|aw)\s*:\s*)+/, "");
const senderOf = (r: MailThreadRef) => squash((r.from || "").split("<")[0].replace(/"/g, "")) || squash((r.from || "").replace(/[<>]/g, ""));

const COMMON = new Set("this that with from your have been will about were they their email emails mail message update updates daily weekly notice alert".split(" "));
const words = (s: string) => (squash(s).match(/[a-z0-9]{4,}/g) || []).map((w) => w.replace(/s$/, "")).filter((w) => !COMMON.has(w));

/** How high a line stands: 1 heading, 2 bold title, 3 numbered item, 4 bullet, 0 anything else. */
function level(lines: string[], i: number): number {
  const line = lines[i];
  if (/^#{1,6}\s/.test(line)) return 1;
  if (/^\*\*[^*]+\*\*/.test(line) && (i === 0 || !lines[i - 1].trim())) return 2;
  if (/^\s?\d+[.)]\s/.test(line)) return 3;
  if (/^\s?[-*•]\s/.test(line)) return 4;
  return 0;
}

export function mailSections(text: string, refs: MailThreadRef[]): { sections: MailSection[]; rest: MailThreadRef[] } {
  const lines = (text || "").replace(/\r\n/g, "\n").split("\n");
  const plain = lines.map(squash);
  const levels = lines.map((_, i) => level(lines, i));
  const inTable = lines.map((l) => l.trim().startsWith("|"));

  /** The line that starts the part about this text, preferring a line that is itself a title or item. */
  const startOf = (needle: string, taken: Set<number>) => {
    if (needle.length < 4) return -1;
    const at = plain.map((l, i) => (l.includes(needle) && !inTable[i] ? i : -1)).filter((i) => i >= 0);
    const heads = [...new Set(at.map((i) => {
      let h = i;
      while (h >= 0 && !levels[h]) {
        if (h < i && !plain[h] && !/^\s/.test(lines[h + 1] || "") && !levels[h + 1]) return -1; // plain prose, not an item
        h -= 1;
      }
      // "- From: Priya" under a numbered item belongs to that item.
      while (h > 0 && levels[h] === 4 && parentOf(h) >= 0) h = parentOf(h);
      return h;
    }))].filter((h) => h >= 0);
    return heads.find((h) => !taken.has(h)) ?? heads[0] ?? -1;
  };
  const parentOf = (i: number) => {
    for (let h = i - 1; h >= 0; h -= 1) {
      if (!plain[h] && !levels[h + 1]) return -1;
      if (levels[h] === 3 || levels[h] === 2) return h;
      if (levels[h] === 1) return /^#+\s*\d+[.)]/.test(lines[h]) ? h : -1; // "### 1. Signed lease", not a title over the whole list
    }
    return -1;
  };
  const endOf = (start: number) => {
    for (let i = start + 1; i < lines.length; i += 1) {
      if (levels[i] && levels[i] <= levels[start]) return i;
      // A new paragraph after a list has left the item; the last one of an answer is its closing line.
      const paragraph = !levels[i] && plain[i] && !plain[i - 1] && !/^\s/.test(lines[i]);
      if (paragraph && (levels[start] >= 3 || (i > start + 2 && lines.slice(i).every((l, n) => !n || !l.trim())))) return i;
    }
    return lines.length;
  };

  const taken = new Set<number>();
  const cuts = new Map<number, MailThreadRef[]>();
  const rest: MailThreadRef[] = [];
  const place = (ref: MailThreadRef, needle: string) => {
    const start = startOf(needle, taken);
    if (start < 0) return false;
    taken.add(start);
    const end = endOf(start);
    cuts.set(end, [...(cuts.get(end) || []), ref]);
    return true;
  };
  const left = refs.filter((r) => !(r.group && place(r, squash(r.group))) && !place(r, subjectOf(r)));
  const unnamed = left.filter((r) => !place(r, senderOf(r)));

  // Neither its subject nor its sender in full ("Aditya's sales dashboard"): the part that shares the most words with it.
  const starts = levels.map((l, i) => (l > 1 && !(l === 4 && parentOf(i) >= 0) ? i : -1)).filter((i) => i >= 0);
  // A part that already has its own email is about that one, not about a similar one.
  const own = new Set(cuts.keys());
  const parts = starts.map((i) => new Set(own.has(endOf(i)) ? [] : words(lines.slice(i, endOf(i)).join(" "))));
  for (const r of unnamed) {
    const said = [...new Set(words(`${r.subject || ""} ${senderOf(r)}`))];
    // A word that only one part has says more than one they share.
    const scores = parts.map((p) => said.reduce((n, w) => n + (p.has(w) ? (parts.filter((x) => x.has(w)).length === 1 ? 2 : 1) : 0), 0));
    const best = Math.max(0, ...scores);
    if (best < 3 || scores.filter((n) => n === best).length > 1) {
      rest.push(r);
      continue;
    }
    const end = endOf(starts[scores.indexOf(best)]);
    cuts.set(end, [...(cuts.get(end) || []), r]);
  }

  const sections: MailSection[] = [];
  let from = 0;
  for (const end of [...cuts.keys()].sort((a, b) => a - b)) {
    sections.push({ text: lines.slice(from, end).join("\n").trim(), refs: cuts.get(end) || [] });
    from = end;
  }
  const tail = lines.slice(from).join("\n").trim();
  if (tail || !sections.length) sections.push({ text: tail, refs: [] });
  return { sections, rest };
}
