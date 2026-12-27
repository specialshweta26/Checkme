# Connect Memoryx to Lumio

Memoryx is an optional long-term memory for your agents, and the place your company's documents are searched. Lumio's own
memory always stays on, and replies fall back to it if Memoryx is slow or down.

How it works inside: [MEMORY.md](MEMORY.md) (design) and [ORG_KNOWLEDGE.md](ORG_KNOWLEDGE.md) (reference).

## Which setup is yours

| You are | Do | Key |
| --- | --- | --- |
| One person, for your own agents | Steps 1 to 4, **Only me** | Service key (recommended) |
| A team owner or admin | Steps 1 to 3, **Team: …**. Each member then does step 4 for themselves | Service key (required) |
| A team member | Step 4 only | None: you never see the key |
| Building another agent, not in Lumio | "Any other agent framework" below | Service key |

Each company needs its own Memoryx organisation. Never link two companies with keys from the same one.

## Step 1. In Memoryx: copy the project id

Open **Projects** and click the id under the project's name (`ws_…` or `prj_…`).

## Step 2. In Memoryx: create the key

**Settings → API + MCP → Manage keys**, then:

- Kind: **Service key**
- Permissions: **Read memory**, **Write memory** and **Read knowledge**
- Limit it to the project from step 1 if you like. If you set an expiry, note it: memory stops being copied that day.
- **Create key**, then copy it. It is shown only once. Don't put it in chat, code or an `.env` file: Lumio's form is the
  only place it goes.

| | Service key | Personal key |
| --- | --- | --- |
| Whose memory | Each Lumio user has their own | Everything goes to the Memoryx account of whoever made the key |
| "Just for you" notes | Kept apart for each agent | Stay in Lumio only |
| Team link | Yes | Refused |

Start with a service key. If you replace a personal key later, what was already copied stays under that person's own
Memoryx account and is not moved.

## Step 3. In Lumio: link it

Open **Memory and knowledge** (`/knowledge`) → **Link a knowledge base**:

| Field | Enter |
| --- | --- |
| Name | What your agents should call it, e.g. *Company handbook* |
| Memoryx address | `https://memoryx.onrender.com`, or your own server. It must be public https, not localhost |
| Project id | From step 1 |
| Service key | From step 2. It is stored encrypted and never shown again |
| What's in it | One line. Agents read it to decide when to search it |
| Who uses it | **Only me**, or a team you own or administer |

Choose **Link and check**. From now on agents can search its documents. **Nothing is saved to it as memory until step 4.**

## Step 4. In Lumio: choose who remembers there

On the same page, under **Memory provider**:

- **Default for all agents**: *Lumio only*, or *Lumio + Memoryx: <name>*.
- Below it, each agent can use the default or its own choice.

To try it, leave the default on *Lumio only* and turn on one agent.

**Choosing Memoryx copies what those agents already saved**, not only new things. As the default it copies all your shared
memories.

## What is sent

| Sent | Not sent |
| --- | --- |
| Saved facts and preferences | Anything learned by an agent set to *Lumio only* |
| Meeting notes and summaries of past work | Chats in which you said or repeated something "just for you" |
| Finished chats, from the day this was added | Chats that mention a password or key, ask to forget something, or wait for your approval |
| "Just for you" notes, under that agent's own identity (service key only) | People learned from mail and calendar, how you write, and chats from before |

- Facts saved before 27 Dec 2026 don't record which agent learned them, so they follow the default.
- **Admins of the Memoryx organisation can read chats and memories** in its Agent activity. Tell your team before you
  link it for them.
- Memoryx uses its own model key: about one model call for each chat turn and one embedding for each memory.

## Check that it works

1. Tell an agent that uses Memoryx: *Remember that my test colour is teal.*
2. Within a minute, open Memoryx → **Admin console → Agent activity**. You should see the memory and the chat, with the
   user, the agent's name and the conversation. Click any of them to filter.
3. In Lumio, open **Profile → What I know**. The line under the title is the state of the copy, for example *Long-term copy
   in Memoryx: up to date, 12 memories and 30 chat replies there.*

| It says | Meaning |
| --- | --- |
| *up to date* | Everything that should be in Memoryx is there |
| *3 waiting to be sent or removed* | Lumio is still working on them. Reload in a minute or two; it should reach *up to date* |
| A reason after it | Why they wait. See "When something is wrong" |
| No line at all | None of your agents uses Memoryx: do step 4 |

For developers, `GET /api/memory/sync` returns the same as data.

4. Say *Forget my test colour.* The memory and the chat turn disappear from Memoryx within a few minutes. The activity log
   keeps its own entry until it expires (90 days unless the server changes it).

## When something is wrong

| You see | Do |
| --- | --- |
| "Memoryx refused the key" | It expired or was revoked. Make a new one, then **Edit** the link and paste it |
| "Give the key Write memory access" | Make a key with *Write memory* |
| "The key works, but it can't open that project" | Check the project id, or the key's project limits |
| "Memoryx needs a service key to keep this apart…" | The link has a personal key. Only "just for you" notes wait; the rest is sent |
| "Couldn't check the Memoryx key: …" | The rest of the line is what Memoryx answered. Lumio tries again by itself; if it stays, make a new key |
| "Memoryx didn't say what kind of key this is…" | That server is too old to say, or the key is of a new kind. Update Memoryx, or make a service key |
| The number waiting doesn't fall | Read the reason on What I know, fix it, then **Check connection** on the link, which also ends long waits |

## Stopping, and deleting

| You do | What happens in Memoryx |
| --- | --- |
| Set an agent to *Lumio only* | Nothing new is sent. What is there stays, and "forget" still reaches it |
| Forget a memory, or delete a chat | Its copy is deleted, retried until Memoryx confirms |
| Delete an agent | Its own notes and its chats are deleted. What it learned for you stays |
| Unlink the knowledge base | Nothing is deleted, and Lumio can no longer delete it either. Forget first, then unlink |
| Delete your Lumio account | With a service key, everything of yours is erased. With a personal key it stays: it is your own Memoryx account |

## Any other agent framework

Memoryx is a separate service, so an agent outside Lumio connects to it directly. Its guide is `sdk/AGENT-INTEGRATION.md`
in the Memoryx repo: REST, an MCP server at `/mcp`, and adapters for LangChain, LangGraph, CrewAI, OpenAI Agents, Claude
Agent, Vercel AI and Mastra. On 27 Dec 2026 the Python and npm packages it names were not on PyPI or npm, so install them
from that repo.

Every agent needs the same two calls, with a service key:

```bash
# Before a reply: what to know about this user for this question
curl -s "$MEMORYX_URL/api/v1/agent/projects/$PROJECT/context" -H "Authorization: Bearer $MEMORYX_KEY" \
  -H "Content-Type: application/json" -d '{"userId": "user-42", "query": "plan my week", "maxTokens": 700}'

# After a reply: keep the turn
curl -s "$MEMORYX_URL/api/v1/agent/projects/$PROJECT/memories" -H "Authorization: Bearer $MEMORYX_KEY" \
  -H "Content-Type: application/json" -d '{"userId": "user-42", "conversationId": "c1", "sessionId": "c1",
  "messages": [{"role": "user", "content": "I moved to Pune", "id": "m1"}, {"role": "assistant", "content": "Noted.", "id": "m2"}],
  "infer": true, "assistant": true, "async": true, "metadata": {"agentId": "Planner"}}'
```

Rules worth copying from Lumio:

- **Always send your own user id** as `userId`, and use a service key. Otherwise everyone shares one memory.
- **Don't rely on `agentId` to keep something private.** A search for a user also returns their agents' memories. Give a
  private level its own `userId`, as Lumio does: `<user>:agent:<agent>`.
- **Put the agent's name in `metadata.agentId`** to see it in Agent activity while all the user's agents share the memory.
- **Give each message an `id`**, so `POST …/memories/forget-messages` can remove it later.
- **Set a short time limit on `/context`** (Lumio uses 2.5 s) and answer without it when it is slow.

## For whoever changes this code

| What | Where |
| --- | --- |
| What is sent, deleted, recalled and retried | `apps/api/app/memory_engine/memoryx.py` |
| Which chat turns may be sent | `apps/api/app/agent/memory_extract.py` |
| Links, keys and the provider choice | `apps/api/app/org_knowledge/` |
| Tests | `apps/api/tests/test_memoryx_sync_db.py`. They need Postgres, which CI does not have: run them locally |
