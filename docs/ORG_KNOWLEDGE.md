# Organisation knowledge (Memoryx)

Lumio keeps each user's own memory (`app/memory_engine`, docs/HLD.md). What the **company** knows (policies, SOPs,
handbooks, manuals, help articles) comes from a linked [Memoryx](https://github.com/specialshweta26/Wiki_memory)
project: documents compiled into a wiki, source passages with file and page citations, and a knowledge graph with
evidence.

Memoryx runs as its own service. Lumio only calls its agent API (`/api/v1/agent`) over HTTPS with a service key, so no
Memoryx code (GPLv3) is part of Lumio.

Setting it up, step by step: [MEMORYX_SETUP.md](MEMORYX_SETUP.md).

## Linking one

**Profile → Memory and knowledge → Link documents** (to use Memoryx as memory, see *Memory provider* below):

1. In Memoryx, open **Projects** and copy the project id (`ws_…`).
2. In Memoryx, go to **Settings → API + MCP → Manage keys** and create a **service key** with *Read knowledge* (and
   *Read memory*).
3. In Lumio, enter a name, the Memoryx address (e.g. `https://memoryx.onrender.com`), the project id and the key.
   Choose **Only me**, or one of your teams if you are its owner or admin.

Lumio checks the link at once: the key must open that project. **Check connection** repeats the check, and the search
box shows exactly what agents would get.

| Who | Personal knowledge base | Team knowledge base |
| --- | --- | --- |
| The person who linked it | searches, edits, unlinks | — |
| Team owner / admin | — | searches, edits, turns off, unlinks |
| Team member / viewer | — | their agents search it |
| Anyone else | nothing (404) | nothing (404) |

**Team links need a service key.** A personal Memoryx key always acts as the person who made it, whatever user is named,
so every member would read, change and erase that person's memories. Lumio asks Memoryx what kind of key it is
(`GET /api/v1/auth/me`): it refuses a personal key on a team link, and one linked before this check stops working until
it is replaced. On an *Only me* link a personal key is fine: it is your own Memoryx account.

**One Memoryx organisation per company.** Organisation memory in Memoryx is read by the users of every key of that
Memoryx organisation. Never link two companies' teams with keys from the same one.

The key is encrypted (`app.security.encrypt`) and never sent back to the page. Unlinking deletes nothing in Memoryx.

## How agents use it

When at least one enabled knowledge base is visible to the user, every agent turn (chat, routines, workflow steps)
gets the **`org_knowledge`** tool (`app/org_knowledge/tool.py`):

- It searches source passages, wiki pages and graph facts in parallel, in up to 5 knowledge bases at once (or the one
  named in `source`).
- It returns titles, file paths and pages to cite. If nothing matches, it tells the agent to say so rather than guess.
- It is a read. Results are third-party content: the turn is marked untrusted, and text that tries to instruct the
  agent is flagged (docs/GUARDRAILS.md). Sending or changing anything still asks the user.
- A part that fails (e.g. the graph) is left out and named. Only a total failure is an error, and it is recorded as the
  knowledge base's *Last problem*.
- The same question within 60 s is answered from a cache. Searches are metered as `knowledge:searches`.

The **HR policy answers** and **Reply from knowledge base** workflow templates search `org_knowledge` first.

## API

| Method | Path | What |
| --- | --- | --- |
| GET | `/api/knowledge-bases` | the knowledge bases you can use, and the teams you may link one for |
| POST | `/api/knowledge-bases` | link one (`name`, `base_url`, `project_id`, `api_key`, optional `team_id`, `description`); returns the check |
| PATCH / DELETE | `/api/knowledge-bases/{id}` | edit (`name`, `description`, `base_url`, `project_id`, `api_key`, `enabled`) or unlink |
| POST | `/api/knowledge-bases/{id}/test` | check the address, key and project |
| POST | `/api/knowledge-bases/{id}/search` | try a question (`{"query": "…"}`) |
| GET | `/api/knowledge-bases/{id}/brain?q=` | the Brain view: your memories, graph facts and wiki pages (see *Brain*) |
| DELETE | `/api/knowledge-bases/{id}/memories/{memory id}` | delete one of your own memories in that project |

## Memory provider

**Profile → Memory and knowledge → Memory** chooses where agents' own memory is kept: a **default for all
agents**, and an override per agent (*Same as above*, *Lumio only*, or *Lumio + Memoryx: <knowledge base>*).
Turning it on asks for the address and a key (`POST /api/memory-providers/connect`, `agent_memory.connect`): Memoryx reports
the key's kind, permissions and projects (`GET /api/v1/auth/me`, `GET /projects`), so a key that can't read and write memory
is refused before anything is stored, and the project is only asked for when the key opens several.
**Signing in** (`org_knowledge/sign_in.py`) is what the form offers first: OAuth 2.1 with PKCE against the Memoryx the user
named (`POST /api/memory-providers/sign-in`, then `GET …/sign-in/callback`). Lumio registers a client for each connection and
asks for `users memory:read memory:write knowledge:read`; the person picks one project on Memoryx's page, and the answer is a
service key for that project only, which then goes through the same `connect`. The sign-in is kept encrypted in Redis for 15
minutes and works once. A browser that isn't signed in to Lumio as the person who started (the desktop app uses the normal
browser) has to confirm which account it connects. A key that is replaced or unlinked is given back
(`POST {memoryx}/oauth/revoke`, which ends only keys that came from signing in), after the last queued erasure that needs it.

**Every key is added in the app, by the person or team it belongs to; Lumio has no key of its own.** With `team_id`, a team owner or admin
connects it for the team: members' agents read the team notes and company facts at once, and nobody's own memory moves. Each member can then
choose to keep their own memory there. A team needs a service key.
Stored in `memory_providers` (a row with no agent is the default); `app/org_knowledge/agent_memory.py`.

Lumio's own memory is **always** kept as well, so nothing depends on Memoryx being up. An agent on Memoryx also:

| When | What goes to Memoryx | Where in Lumio |
| --- | --- | --- |
| Before each reply | `POST /context` for the memories and messages that match the question, for this agent's own notes if it has any there, and separately for the user's profile and graph facts, so facts never take the room of a matching memory; what was forgotten in Lumio is dropped, and the lines Lumio's memory doesn't already have are added under *From <name> (Memoryx)*. At most 2.5 s, otherwise the reply uses Lumio's memory alone. | `memory_engine/memoryx.py` `recall` |
| When the agent looks something up mid-task (`recall_memory` with a query) | `POST /context` again, for memories and earlier messages only, with the same limit and the same filtering. Shown to the agent as `long_term`, next to what Lumio found. | `memory_engine/memoryx.py` `search` |
| Within a minute of being saved | saved facts, meeting notes and short summaries of past work, stored as said (`infer: false`), including those from before Memoryx was turned on. | `memory_engine/memoryx.py` |
| Within a minute of a finished turn | the user's message and the reply (`messages`, `infer`, `assistant`, `async`), with the agent's name, the conversation id and an id of ours per message. Left out: private ("just for you") turns, ones that forget something, contain a password or key, or wait for approval. | `agent/memory_extract.py`, `memory_engine/memoryx.py` |
| Chat deleted, or something it says forgotten | `POST …/memories/forget-messages` with those ids: the messages and what Memoryx drew from them | `memory_engine/memoryx.py` |
| Corrected, merged or forgotten in Lumio | the copy is deleted by its id, and the new wording sent. Retried until Memoryx answers. | `memory_engine/memoryx.py` |
| "Forget …" (chat or *What I know*) | as above; also any memory containing that text, for what Memoryx extracted itself | `forget_memory`, `DELETE /api/memory/facts/{id}`, forgetting a person |
| Agent deleted | `DELETE …/memories?userId=<user>:agent:<agent>` | `agents/service.py` |
| Account deleted | `DELETE …/memories?userId=` for the user and each of their agents, in every project that holds their memory. Only through a service key; queued in `memory_erasures` with the encrypted key and retried until confirmed, for up to 30 days | `account/routes.py` |

- What the user keeps for one agent only ("just for you") is stored under a separate `userId`, `<user>:agent:<agent>`,
  because Memoryx returns `agentId` memories to any search for their user. It needs a service key; with a personal key
  those notes stay in Lumio. The What I know page (`GET /api/memory/sync`) says how much is saved, how much waits, and why.
- Memories are the user's: `userId` is the Lumio user id, and agents that use the same knowledge base share them, as
  in Lumio. A team's knowledge base keeps members apart only with a Memoryx **service key** (a personal key stores
  everything as its owner), so link team knowledge bases with a service key that has *Write memory*.
- If Memoryx can't say what kind of key it is, that user's memory there is left alone and the reply uses Lumio's.
- Writes run in the background and never delay or fail a reply. A knowledge base that is turned off, unlinked or no
  longer readable falls back to Lumio only.

API: `GET /api/memory-providers` (default, per-agent choices, agents, options) and `PUT /api/memory-providers` with
`{"default": "lumio" | <kb id>}` and/or `{"agents": {<agent id>: "" | "lumio" | <kb id>}}`.

A key without *Write memory* is reported as such in the API log ("Memoryx refused to change memory with this key").

## Shared memory

**Shared memory** on a knowledge base holds what people chose to share (`app/org_knowledge/shared.py`,
`apps/web/app/knowledge/SharedMemory.tsx`). Nothing gets there by itself.

| | Team notes | Company facts |
| --- | --- | --- |
| Read by | the team's members and their agents | everyone whose key belongs to that Memoryx organisation |
| Added by | owner, admin or member (a viewer only reads) | the same people propose; a **Memoryx administrator approves** (Admin console) |
| Removed by | whoever added it, or a team owner or admin | a Memoryx administrator |
| Where in Memoryx | `userId = team:<team id>` in the linked project | organisation memory (`/org/memories`) |

- **From the page or the chat.** In chat the agent's `share_memory` tool shows a card with the exact text and who will
  see it; only approving it shares anything. It isn't available in routines, workflows or background jobs, nor once
  content in the turn tried to give instructions. The person's role is checked again when they approve.
- **Read before each reply in a chat** (`shared.start_for_turn`), while the rest of the turn loads: up to 4 matching company facts and
  4 team notes from each knowledge base, 12 in all, at most 2.5 s. Slow or down means a reply without them. They come after the user's memory under
  their own heading, with their source and date. Lines that read as instructions are left out.
- **When sources differ:** on how the company works, an approved company fact counts first, then a team note, then the user's memory. On the
  user themselves, their own memory counts. If it matters to the answer, the agent says so and names both.
- **Not learned as the user's own:** what the organisation shares isn't saved to a user's Lumio memory, so a withdrawn fact doesn't live on there. The chat's
  copy in Memoryx still holds the reply as it was written.
- **Scheduled and background runs** don't get them by themselves. They look them up with `org_knowledge`, which marks the run as holding other people's
  words, so it can't approve its own actions afterwards.
- **Looking something up.** `org_knowledge` returns `team_notes` and `company_facts` beside the documents, as data other people wrote.
- **Leaving a team ends access at once.** Lumio's member list is asked on every request. Memoryx's own teams are not
  used: only a Memoryx administrator can create one, so a second member list would drift from Lumio's.
- **Refused:** passwords and keys, text over 900 characters, and anything that reads as instructions to an assistant.
- **Deleting a team** erases its notes from every project linked at that moment (queued in `memory_erasures`). Unlinking
  first leaves them in Memoryx. Notes stay when their author leaves or deletes their account.
- It needs a **service key** with *Read memory* and *Write memory*. The team's activity log records who added or removed
  a note, not what it said.

API: `GET /api/knowledge-bases/{id}/shared`, `POST` the same with `{"text", "level": "team" | "company"}`, and
`DELETE /api/knowledge-bases/{id}/shared/{memory id}`.

## Brain

**Open brain** on a knowledge base shows, like an Obsidian vault, what it holds for you (`app/org_knowledge/brain.py`,
`apps/web/app/knowledge/Brain.tsx`):

- **Graph:** your Memoryx memories (orange), the entities they mention and the knowledge-graph facts between them
  (blue, links labelled with the relation), and wiki pages about them (green). Click a node to see its facts and
  neighbours; *Focus on this* redraws around it. Drag to pan, scroll to zoom.
- **Memories:** what Memoryx remembers about you (`GET …/memories?userId=`), newest first, each with *Forget*.
- **Wiki:** the wiki pages about the topics shown.

Memoryx searches its graph by topic and has no "whole graph" call, so the view starts from the five names that come
up most in your memories (else the knowledge base's description), or from the topic you type. Up to 100 memories and
100 facts are drawn. Each person sees only their own memories, also in a team knowledge base.

## Next

- **Commitments:** support workflows record what they promised a customer, and agents see open promises.
