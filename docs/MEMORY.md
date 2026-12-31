# Lumio memory: one memory per user, with MemoryX for the long term

Status: approved 27 Dec 2026 with the recommended choice for both decisions. **All three phases are built** (docs/LLD.md
section 11). "Where Lumio is today" describes the state before phase 1.

## The two names

- **Muse** is taken to be Meta's personal AI agent (muse.ai). It has one editable memory about the user.
- **MemoryX** is the separate Memoryx service Lumio already links to (docs/ORG_KNOWLEDGE.md), read at version 0.6.13.

## What Muse does that we want

| Muse | Source | In Lumio |
| --- | --- | --- |
| One memory of the user, used in every conversation | Press, citing Meta's help pages | One user memory that every agent reads |
| A readable memory document the user can open and edit | Press, citing Meta's help pages | "About you" on the What I know page |
| Its own identity kept apart from what it knows about the user | Press, citing Meta's help pages | Agent-only notes, kept apart |
| Pages about the people in the user's life, backed by evidence | Press only | Exists as people cards; show the source chat |
| "Forget…" by asking | Meta newsroom | Exists; must also reach every MemoryX copy |
| Download and reset | Press, citing Meta's help pages | Download exists for the whole account; add both for memory |

Meta's own help page did not load, so its wording was not checked directly.

## Where Lumio is today

Most facts are already shared by all of a user's agents and kept apart between users. These parts still are not right:

1. **"Remember that…" is missing from What I know.** `remember_for_me` writes to the `learned` note
   (`agent/memory.py` `learn_for_agent`). The page lists only `memory_passages`. The user sees that note only inside
   an agent's settings, under "What this agent remembers".
2. **The agent page says the opposite of what happens.** `AgentsNav.tsx`: "This memory belongs to {agent}; teammates
   keep separate memories." `docs/LLD.md` section 11 also says "Memory is per workspace agent, not per user."
3. **An agent's own note can replace a user fact.** `_same_claim` looks for the same kind of fact without comparing
   scope, so an agent-only "prefers…" can retire the user-level one for every agent. Reproduced by a test on the old code.
4. **Looking back at earlier chats covers one agent only** (`_search_agent_history`).
5. **Meetings do not read saved facts.** `meetings/service.py` `_recall` uses `recall_block`, which returns episodes
   and documents, not `memory_passages`. Saved meeting notes are in `memory_passages`, so meetings miss those too.
6. **The user cannot ask for an agent-only memory.** Only the background extractor can create one.
7. **MemoryX has no agent level in Lumio.** All writes go under the user. Whole turns are sent, so something meant for
   one agent can become a user memory there and reach the others.
8. **MemoryX copies drift.** Correcting a fact, forgetting a person and saving meeting notes do not reach MemoryX.
   Failed writes are logged and dropped. Account deletion covers only the projects currently chosen as provider, and
   goes ahead even if MemoryX's erase fails. The account export leaves out what MemoryX holds.

## Design

### Two levels

| Level | Holds | Read by |
| --- | --- | --- |
| **User** (default) | Facts, preferences, people, work, meeting notes, what happened in past chats | All of the user's agents |
| **Agent only** | How one agent should work, or anything the user says is only for that agent | That agent |

Every saved memory becomes one row with an id, a source and a history. The lines in the `learned` note become such
rows, marked "always include", so they stay in every prompt up to a size limit and can be seen, edited and undone.

### What is stored where

- **Postgres stays the master copy.** It is what the page shows and what recall falls back to.
- **MemoryX is the long-term copy**: every active user fact, agent-only note, meeting note and episode summary.
- **Stays in Postgres only:** people learned from mail and calendar, mail counts, voice samples, the current task and
  the change log. Passwords, keys and codes are never saved in either.
- **Files attached in a web chat** are Postgres only, at the user level: their text (up to 30,000 characters a file) in
  `semantic_documents`, cut into overlapping passages in `semantic_chunks`. The worker reads them from storage after the
  reply. Images, unreadable files, lines with a password or key, and files from a turn that is private, about health or
  asks to forget are left out. The same file is kept once. Files sent through WhatsApp and other channels are not kept yet.

### Keeping the levels apart in MemoryX

MemoryX's `agentId` is not enough. A search with a user but no agent returns that user's agent memories as well
(`read_filter` in `memory.rs` skips an empty agent). So each agent gets its own separate identity:

- user memory: `userId = <user id>` (as now, so existing MemoryX memories stay valid)
- agent-only memory: `userId = <user id>:agent:<agent id>`

A reply asks MemoryX for the user's memory and that agent's, and nothing else.

This separation needs a MemoryX **service key**. A personal key ignores `userId` and puts everyone in one pile. Lumio
asks MemoryX which kind a key is (`service.key_kind`). Team links refuse a personal key. On a person's own link a personal
key still works for the user level; agent-only notes then stay in Lumio, because that key cannot keep them apart.

### Saving

1. Save to Postgres. Nothing else happens in the request.
2. Every 15 seconds a worker (`memory_engine/memoryx.py`) compares each opted-in user's active memories with
   `memory_sync`, which records what is in MemoryX and under which id. What is missing there is sent; what is no longer
   active here is deleted there. Failures are retried with growing waits, up to 6 hours apart.
3. Because it compares, every way of saving, correcting, merging or forgetting is covered, and so are the memories a user
   had before turning MemoryX on. (The first design had each of those places queue its own change.)
4. Deletions go before additions: MemoryX folds a memory that says nearly the same as an existing one into it, which
   would keep the wording that was just corrected.
5. MemoryX cuts a memory at 1,000 characters, so long ones (meeting notes) are sent in pieces.

An agent set to "Lumio only" sends nothing it learned. A shared fact records who learned it (`written_by`); facts older
than that column follow the user's default. Turning MemoryX off leaves what is there, and forgetting still reaches it.

### Recall

1. Postgres and MemoryX are asked at the same time. MemoryX still gets at most 2.5 s.
   Matching memories and the user's profile and graph facts are asked for separately: in one answer MemoryX puts facts
   first, and a few long ones left no room for the memory that answers the question.
2. Results are merged by id, then by near-identical text. The Postgres version wins, and anything deleted or replaced
   there is dropped.
3. Quick turns that skip memory search today still skip it. Other turns are told where the computer's browser was, if that
   was in the same chat within six hours: the site and path only, not the rest of the address or the page's title.
4. While it works, an agent can look again with `recall_memory`. A query (not a label) also asks MemoryX, for its memories
   and earlier messages, under the same two levels, time limit and rules about forgotten things. If MemoryX doesn't
   answer, the result says so, so the agent doesn't claim something was never mentioned.
5. **Files** give the few passages that match the question by meaning, or by words when there is no vector; never the whole
   file. They are labelled as data, and a passage that tries to give the agent instructions is left out.

### Why there is no vector index

Every memory search filters by user first, and that is fast on its own. Measured on 29 Dec 2026 with 18,000 rows of 1,536
numbers (pgvector 0.8.7):

| Search | User with 300 facts | 2,000 | 10,000 |
|---|---|---|---|
| Exact, as now | 0.4 ms, all 16 right | 2.8 ms, all 16 | 13.4 ms, all 16 |
| Forced HNSW index | 0.35 of 16 found | 4.9 of 16 | 14.85 of 16 |

An index covers all users at once and filters afterwards, so users with little memory would lose most of theirs. Look
again when one user has about 100,000 facts, and then split the table by user before adding one.

### When MemoryX is down

Replies use Postgres. Writes wait in `memory_sync` and go out when it is back. The page shows "Long-term copy: up to
date" or how many are waiting.

### Seeing, editing, deleting, exporting

- **What I know** becomes the one place for memory: About you, How I like answers, People, Meetings, and Only for one
  agent. Each item shows where it came from and can be edited, deleted or moved between the levels.
- **Moving** saves the memory again at the other level and deletes the old copy, so MemoryX follows. Making something
  private also takes it out of people's cards and removes the chats that said it from MemoryX. Those chats stay in Lumio, where
  other agents can still find them when they look back. Meeting notes can't be made private: meetings use them.
- **How I like answers** edits the `prefs` and `voice` notes. A note learned from a chat may only remove a line it
  contradicts, and every change is in the history with Undo. They stay in Postgres. The two mail styles are learned again
  from sent mail about once a week, which can replace an edit.
- **Files** lists the attached files agents can search. Removing one leaves it in its chat.
- The agent page keeps a short "Only for this agent" list and links to What I know.
- **Found by Memoryx** lists what Memoryx worked out from chats by itself, without the copies Lumio sent, asked for when
  the tab is opened. It can be removed there, and Memoryx deletes it.
- **Forget** removes the Postgres copy at once and queues the MemoryX one. Chats that say it leave MemoryX too: word for word, or, among
  chats that share words with it, the ones the model finds really tell it.
- **Deleting an agent** removes its agent-only memory in both places. User memory stays.
- **Deleting the account** erases every MemoryX identity the user ever had, retried until MemoryX confirms.
- **Download** gives one readable file. **Reset** clears one user's memory in both places after they type RESET, with the
  same deleted and kept lists as "Reset" below. In MemoryX it removes what Lumio sent and what was drawn from those chats.

### Moving existing data

- `learned` lines become user facts. The old note is kept until the new rows are checked. Running it twice is safe.
- Existing facts are sent to MemoryX in small batches, only for users who have it on.
- Notes on how to answer (`voice`, `prefs`) are not rows and are not sent. The page edits them in Postgres.
- Promises Lumio found in sent mail are saved as facts about the user, so they are sent too.
- Memories MemoryX extracted from earlier chats stay there. The Memory and knowledge page lists them ("Open brain").

### Cost

- No new service or subscription: MemoryX is already running.
- Each saved memory costs one embedding on MemoryX's model key.
- Each full reply makes two short MemoryX calls instead of one, at the same time.
- Sending conversations costs one MemoryX extraction model call per turn (see decision B).

## Decisions (both recommended choices were approved)

**A. Who gets MemoryX?**
- *Recommended:* only users who link and choose it, as now. Nobody's data moves without their action.
- *Alternative:* everyone, through one Lumio-wide project. Memory then works the same for all, but every user's
  personal facts go to the MemoryX server, so the privacy text has to say so. It needs one service key, added in
  Render by the owner.

**B. What is sent?**
- *Recommended:* saved memories and episode summaries, not whole chats. This keeps the page and MemoryX in agreement
  and keeps agent-only notes private. It changes PR 370, which sends every finished turn.
- *Alternative:* keep sending whole turns. MemoryX then also finds its own memories and tracks promises, but it can
  hold things Lumio does not show, and points 7 and 8 above are only partly solved.

**B was changed on 27 Dec 2026, by the user: conversations are sent as well.** They want to see conversations per user
and agent in Memoryx, and Memoryx's own test (its `evals/README.md`) scores 0.57 on extracted memories alone and 0.79 when
the original messages are kept too. How it is done, and how it stays safe:

- Each finished turn is sent once, with the user, the agent's name and the conversation id, so Memoryx's **Admin console →
  Agent activity** shows it. Chats from before this change are not sent.
- "Don't save any of this" holds for the rest of the chat, not for one message. The extractor notices the request and marks the message
  that made it (`meta.keep_out`). From then on nothing is learned from that chat by itself: no facts, people, episodes, files or Memoryx copy.
  Judging turn by turn which ones belong to the request let some through. What the user asks to remember is still saved (the agent's own
  tool), and learning starts again when they say saving is fine.
- Not sent: turns that told or repeated a "just for you" note, asked to forget something, mention a password or key, or
  still wait for an approval; and anything an agent set to "Lumio only" said or heard.
- Deleting a chat or its agent also deletes the episodes retold from it, and a chat deleted before it was learned from teaches nothing.
  Facts learned from it stay on the Memory page until the user deletes them. In a chat, what was said there comes before memory.
- Forgetting something, or deleting a chat or its agent, takes the messages and what Memoryx drew from them out again, by
  message id. For "forget", turns are matched by words, leaning towards removing one too many.
- Memoryx keeps messages only when it also extracts memories from them: one model call per turn on its model key, as before
  phase 2. Those memories can differ from Lumio's; Memoryx's own page shows them.
- The agent's name is sent inside `metadata`. As the `agentId` field it would file the memory under that agent.

## Reset

On 27 Dec 2026 the user had every user's memory deleted, to start fresh while Lumio is still being built. The code that did
it ran once and was removed (PR 428 has it). It can't be undone.

- **Deleted:** facts, notes, the text of attached files, writing style and preferences, people and how they relate, past experiences, the change log,
  and copies in Memoryx.
- **Kept:** chats, goals, commitments, tasks, skills, meetings and settings.
- Agents don't search chats from before `users.memory_reset_at`. A chat that is still open keeps its own recent messages.
- Mail and calendar already learned from are not read again. Writing style is learned anew from sent mail.

## Phases, one PR each

1. **User-level memory in Lumio.** Points 1 to 6, the `learned` migration, corrected docs. Nothing new leaves Lumio.
2. **MemoryX at both levels.** `memory_sync`, separate agent identities, the service-key check, edits, forgetting and
   deletion, sending existing facts.
3. **The What I know page.** Sections, moving between levels, sync status, download and reset.

`app/org_knowledge` is not edited. The new code goes in `app/memory_engine` and calls its existing client; the callers
in `agent/memory.py`, `agent/memory_extract.py`, `memory_engine/routes.py` and `account/routes.py` switch to it.

## How it will be checked

- Tests against a real Postgres: shared between agents, agent-only stays put, nothing crosses users, MemoryX down,
  forget and delete reach both.
- On production, with two test accounts: tell agent A a fact and ask agent B; give A an agent-only note and ask B;
  ask from the second account.
- `/api/health` on production currently returns an empty `commit`, so the deployed version has to be confirmed
  another way until that is fixed.
