# Organisation knowledge (Memoryx)

Lumio keeps each user's own memory (`app/memory_engine`, docs/HLD.md). What the **company** knows (policies, SOPs,
handbooks, manuals, help articles) comes from a linked [Memoryx](https://github.com/specialshweta26/Wiki_memory)
project: documents compiled into a wiki, source passages with file and page citations, and a knowledge graph with
evidence.

Memoryx runs as its own service. Lumio only calls its agent API (`/api/v1/agent`) over HTTPS with a service key, so no
Memoryx code (GPLv3) is part of Lumio.

## Linking one

**Profile → Memory and knowledge → Link a knowledge base**:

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

**Profile → Memory and knowledge → Memory provider** chooses where agents' own memory is kept: a **default for all
agents**, and an override per agent (*Use the default*, *Lumio only*, or *Lumio + Memoryx: <knowledge base>*).
Stored in `memory_providers` (a row with no agent is the default); `app/org_knowledge/agent_memory.py`.

Lumio's own memory is **always** kept as well, so nothing depends on Memoryx being up. An agent on Memoryx also:

| When | What goes to Memoryx | Where in Lumio |
| --- | --- | --- |
| Before each reply | `POST /context` for the user and question; the lines Lumio's memory doesn't already have are added under *From <name> (Memoryx)*. At most 2.5 s, otherwise the reply uses Lumio's memory alone. | `agent/memory.py` `load_memory` |
| After each finished turn | the user's message and the reply (`messages`, `infer`, `async`), so Memoryx extracts facts, preferences and commitments. Sent before Lumio's own extraction and only once per turn, so a failed or retried extraction never keeps it from Memoryx. | `agent/memory_extract.py` `process_job` |
| "Remember …" (chat or *What I know*) | the text, stored as said (`infer: false`) | `learn_for_agent` (the chat's `remember_for_me`), `remember_fact`, `POST /api/memory/facts` |
| "Forget …" (chat or *What I know*) | memories containing that text are found and deleted, even when Lumio had no copy | `forget_memory`, `DELETE /api/memory/facts/{id}` |
| Account deleted | `DELETE …/memories?userId=` in every Memoryx project used as a provider, only through a service key | `account/routes.py` |

- Not sent: what the user keeps for one agent only ("just for you"), and the turn they said it in. Memoryx has no agent
  level in Lumio yet (docs/MEMORY.md).
- Memories are the user's: `userId` is the Lumio user id, and agents that use the same knowledge base share them, as
  in Lumio. A team's knowledge base keeps members apart only with a Memoryx **service key** (a personal key stores
  everything as its owner), so link team knowledge bases with a service key that has *Write memory*.
- If Memoryx can't say what kind of key it is, that user's memory there is left alone and the reply uses Lumio's.
- Writes run in the background and never delay or fail a reply. A knowledge base that is turned off, unlinked or no
  longer readable falls back to Lumio only.

API: `GET /api/memory-providers` (default, per-agent choices, agents, options) and `PUT /api/memory-providers` with
`{"default": "lumio" | <kb id>}` and/or `{"agents": {<agent id>: "" | "lumio" | <kb id>}}`.

A key without *Write memory* is reported as such in the API log ("Memoryx refused to change memory with this key").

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
- **Writing team knowledge:** proposals go to Memoryx's admin approval queue.
