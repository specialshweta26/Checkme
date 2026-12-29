# Low-level design

Module-level design of Checkme: request paths, data model, agent loop, connectors, inbox, and files. Pair with [HLD](HLD.md) and [diagrams](diagrams.md).

## 1. Process and package map

```
apps/web
  app/page.tsx                 Sign-in
  app/chat/page.tsx            Chat + EmailThreadButton
  app/inbox/page.tsx           Triage UI
  app/connectors/page.tsx      Connector management
  app/tasks/page.tsx           Scheduled tasks
  app/components/AppShell.tsx  Nav, bell, SSE
  app/components/EmailThread.tsx
  app/api/[...path]/route.ts   Catch-all proxy to FastAPI
  lib/proxy.ts, lib/backend.ts Runtime API base URL

apps/api/app
  main.py                      FastAPI app, lifespan workers
  auth/                        OAuth + session
  chat/routes.py               Chat + GET /thread
  agent/deep.py                Harness agent (only chat path)
  agent/invoke.py              Named tool dispatch + confirms + files
  agent/attachments.py         Store blobs, extract, summarize
  inbox/                       Ingest, classify, SSE, batch, full thread
  tasks/                       CRUD + scheduler
  connectors/                  Registry, MCP client, runtime
  files.py, storage.py         Upload/download/PDF render
  models.py                    SQLAlchemy

packages/connector_core        ToolSpec, MAIL_CALENDAR_TOOLS, clean_body
packages/gmail_mcp             Gmail REST + Calendar
packages/outlook_mcp           Microsoft Graph
```

Startup (`apps/api/app/main.py` lifespan): `init_db` (create tables + `vector` extension) → `ensure_bucket` → sync builtin connector catalogs → `start_scheduler` + `start_inbox_worker`.

## 2. Web ↔ API

The browser only calls same-origin `/api/*`. Next forwards method, body, and Cookie; it strips hop-by-hop headers.

| Web route | Upstream |
| --- | --- |
| `POST /api/chat` | Dedicated `app/api/chat/route.ts` (120s) |
| `GET /api/inbox/events` | Dedicated SSE proxy, `maxDuration` 300, `X-Accel-Buffering: no` |
| Everything else `/api/*` | `app/api/[...path]/route.ts` → `proxyApi` |

API base: `API_INTERNAL_URL` in Compose (`http://api:8000`), `API_HOSTPORT` on Render. Never bake `localhost:8000` into a production image.

Session cookie is set by FastAPI on OAuth callback (`SESSION_COOKIE`, HttpOnly, Lax, Secure when `PUBLIC_WEB_URL` is https).

## 3. Authentication (LLD)

```mermaid
sequenceDiagram
  participant B as Browser
  participant W as Next
  participant A as FastAPI
  participant IdP as Google/Microsoft
  B->>W: GET /api/auth/google/login
  W->>A: proxy
  A->>B: 302 + oauth state cookie (PKCE)
  B->>IdP: authorize
  IdP->>B: redirect /api/auth/google/callback?code
  B->>A: callback
  A->>IdP: token + PKCE verifier
  A->>A: upsert User, Account, encrypt refresh
  A->>A: ensure_builtin_connector + sync catalog
  A->>B: session JWT cookie, 302 /chat
```

`current_user` (`deps.py`):

1. Read JWT → `sid`, `sub`.
2. If Redis `revoked:{sid}` → 401.
3. If Redis `sess:{sid}` miss, load `auth_sessions` and cache 300s.
4. Load `users` row.

Linking a second mailbox: `mode=link` + existing session; `link_user` in signed state. Duplicate provider subject on another user → `account_linked_elsewhere`.

Access tokens are not stored long-term. `account_access_token(account_id)` refreshes from the encrypted refresh token (`auth/tokens.py`).

## 4. Data model

```mermaid
erDiagram
  User ||--o{ Account : has
  User ||--o{ AuthSession : has
  User ||--o{ Connector : has
  User ||--o{ ChatSession : has
  User ||--o{ InboxItem : has
  User ||--o{ ScheduledTask : has
  User ||--o{ WorkspaceAgent : has
  WorkspaceAgent ||--o{ ScheduledTask : owns
  WorkspaceAgent ||--o{ MemoryBlock : owns
  Account ||--o| Connector : builtin
  Connector }o--o| ServerCard : server_key
  ServerCard ||--o{ ToolIndex : catalogs
  ChatSession ||--o{ ChatMessage : contains
  User ||--o{ AgentJob : has
  AgentJob ||--o{ AgentJob : delegates
  AgentJob ||--o{ JobEvent : timeline
```

| Table | Keys / notes |
| --- | --- |
| `users` | `id`, email, timezone default `Asia/Kolkata`, optional `letta_agent_id` (mirror of Chief’s Letta id) |
| `accounts` | Unique `(provider, subject)`. `refresh_token_enc` |
| `auth_sessions` | `expires_at`, `revoked` |
| `connectors` | Unique `(user_id, slug)`. `kind` builtin\|mcp, `provider` gmail\|outlook\|mcp, `health` |
| `server_cards` | PK `server_key` (`builtin:gmail`, `mcp:<hash>`). `core_tools`, `groups` JSON |
| `tool_index` | Unique `(server_key, tool_name)`. `search_tsv` generated, HNSW on `embedding` |
| `workspace_agents` | Named bot. `kind` `default` (Chief) or `custom`. Optional `letta_agent_id` — one Letta agent per workspace agent |
| `chat_sessions` | `state` JSON. `agent_id` / `group_id` file the thread under one agent or one group |
| `chat_messages` | `meta`: attachments, used_tools, pending_confirms, mail_threads, source |
| `inbox_items` | Unique `(user_id, message_id)`. `to_header`, `cc_header`, `recipient_role` (`to`\|`cc`\|`bcc`). `classification` reply\|respond\|discard, `status` pending\|sent\|discarded |
| `scheduled_tasks` | Index `(status, next_run_at)`. `agent_id` is the workspace agent that owns and runs the routine |
| `thread_summaries` | Cache for `summarize_thread` until `last_message_id` changes |
| `memory_blocks` | PK `(user_id, agent_id, label)`. Core notes: the user's (`voice`, `prefs`) on their default agent, `coding` per agent (§11) |
| `memory_passages` | One row per fact. `scope` `user` (all the user's agents) or `agent` (one agent), `pinned` when the user asked for it (§11) |
| `automations` | Staff routines. `agent_id` is the agent that created the automation |
| `commitments` / `admin_items` | Staff extractions. Still per user (not per agent) |
| `tool_usage` / `tool_edges` | Routing feedback |
| `agent_jobs` | Background runs (§10.1). `role` planner\|coder\|reviewer, `kind` chat\|delegate\|scheduled, `status` queued\|running\|waiting_approval\|waiting_children\|done\|failed\|cancelled, `parent_id` / `root_id` / `depth` (≤ 3), `meta` (history, next_query, confirmations, pending cards, children), `attempts`, `heartbeat_at` |
| `job_events` | Timeline rows for a job tree (`root_id`, id order): step, plan, diff, test, pr, message, approval, result, error, status, question, deploy |
| `deploy_credentials` | Unique `(user_id, platform)`. `credentials_enc` = Fernet JSON of the platform's env vars ([DEPLOY.md](DEPLOY.md)). Never returned by the API, never shown to the model |

`init_db` uses `create_all` plus `ALTER TABLE … ADD COLUMN IF NOT EXISTS` patches (inbox headers, chat `agent_id` / `group_id`, and per-agent memory/routine columns). No separate migration tool.

Startup backfill (`app/agents/scope.py`, applied from `db.py`): promote an existing agent named Chief to `kind=default` when the user has no default; insert Chief for users who still have unscoped memory, tasks, automations, or a legacy `users.letta_agent_id`; set `agent_id` on those rows to that user’s Chief and copy `users.letta_agent_id` onto Chief. Rows that already have an `agent_id` are left alone. Memory rows that still cannot be assigned are dropped. `memory_blocks` primary key becomes `(user_id, agent_id, label)`.

## 5. HTTP API (FastAPI, prefix `/api`)

### Auth / me

- `GET /auth/status` — which IdPs are configured
- `GET /auth/{google|microsoft}/login?mode=signin|link`
- `GET /auth/{provider}/callback`
- `GET /me`, `PATCH /me` (timezone)

### Chat

- `GET /chat/sessions`, `GET /chat/sessions/{id}`, `DELETE /chat/sessions/{id}`
- `POST /chat` — `{ message, session_id, confirmations, attachments, agent_id?, group_id?, progress_id? }`
- `GET /chat/progress/{progress_id}` — live status lines for an in-flight turn: `{ steps: [{ text, kind, tool, at }], done }` (see 6.5)
- `GET /chat/thread?slug&thread_id&message_id` — full bodies
- `POST /chat/attachments/summarize`

### Inbox

- `GET /inbox?live=1` — optional ingest, no mark_seen
- `GET /inbox/badge`, `POST /inbox/seen`
- `GET /inbox/events` — SSE every 2s; live ingest every 5 ticks
- `PATCH /inbox/{id}` draft, `POST .../rephrase|send|delete` (`send` body: `draft`, `attachment_keys`, `cc`, `bcc`, `reply_all`)
- `GET /inbox/{id}/thread`
- `POST /inbox/batch` — `empty_spam` / `empty_drafts` / `empty_trash` / clear discard / delete ids (`confirm`)

### Connectors / tasks / files

- `GET/POST /connectors`, `PATCH/DELETE /connectors/{id}`, `POST .../sync`, MCP OAuth start/callback
- `POST /connectors/{id}/credentials` `{token, header?}` — stores an API key for a user MCP connector (bearer, or a custom header with no prefix) and syncs its tools at once; 400 when the server refuses the key. Used by the key field on a chat connect card (§7 "Connect an MCP server from chat")
- `GET /connectors/marketplace`, `POST /connectors/marketplace/connect` — Composio app catalog + OAuth link
- Builtin platform connectors (when keys are set): `@computer` (E2B Desktop or Daytona sandbox, §7.2) and `@composio` (marketplace `find_tools` / `execute`)
- `GET /connectors/computer/status` → `{state, screenAvailable, url, title, screen_agent, provider, stream_url?, control_url?}` (never resumes a paused sandbox); `POST /connectors/computer/boot` wakes it and returns the same stream fields; `GET /connectors/computer/screen` is a PNG (E2B: real desktop screenshot; Daytona: the Chromium frame); `POST /connectors/computer/control` is the click/type takeover used by Daytona and by teaching
- `GET/POST /tasks`, `PATCH/DELETE /tasks/{id}`, `POST .../run`. `GET` accepts `agent_id` and `status`. `POST` body is `{ prompt, agent_id? }` — omitted `agent_id` uses Chief
- `POST /files/upload`, `GET /files?t=&render=`
- `GET /jobs?active=1` (root jobs), `GET /jobs/{id}`, `GET /jobs/{id}/events?after=` (whole tree: `{ root, jobs, events, waiting, done }`), `POST /jobs/{id}/approve|decline` `{ token }`, `POST /jobs/{id}/cancel` (cancels the subtree) — §10.1

Health: FastAPI `GET /health`, web `GET /up`.

## 6. Deep agent

File: `apps/api/app/agent/deep.py`. This is the **only** chat execution path.

### 6.1 Harness tools (what the model sees)

| Tool | Behavior |
| --- | --- |
| `list_connectors` | Enabled connectors for **this user**; mail connectors advertise mail+calendar core tools (never truncated) |
| `search_tools` | Capability query over `tool_index` (embed “Find a connector tool for: …”, OR prefix lexical). If the connector is a gateway, `search_tools` also runs `gateway__tool_search` and returns nested data tools. Catalog tools are scored down. Mail still injects `get_thread` / `empty_folder` / Meet/Teams. |
| `get_tool_schema` | JSON schema from the index, or `gateway__resolve` / a generic object schema for nested tools |
| `call_tool` | `invoke_named` / MCP / builtin. Nested names run through `gateway__execute`. |
| `inspect_result` | Slice stored `ctx.results` by path/search/offset |
| `schedule_task` | Staff persist on the speaking agent’s routines |
| `staff` | Briefing, inbox Q&A, commitments, voice |
| `list_agents_and_groups` | This user's Checkme agents and groups (ids, titles, members, 2–10 limit). Built in, not a connector |
| `create_agent` / `update_agent` | Create, rename, retitle, re-instruct, archive/restore a workspace agent via `agents/service.py` |
| `create_agent_group` | New group from member names/ids, or `all_agents=true` (all non-archived agents). Clear error under 2 or over 10 |
| `add_group_members` / `remove_group_members` / `rename_agent_group` | Edit an existing group; size rule re-checked |
| `delete_agent` / `delete_agent_group` | Never delete directly: return a confirmation card (see 6.4). Refused for Chief and for unattended (`auto_confirm`) runs |

System prompt rules that matter in production:

- Discover, then `call_tool`. Search with a capability phrase, not the user sentence. `search_tools` expands gateway catalogs; nested data tools are the answer, not `gateway__tool_search`. A dated snapshot is still an answer.
- Gmail/Outlook **are** calendar. Meet = `create_google_meet`, Teams = `create_teams_meeting`.
- After search, open/summarize mail with **`get_thread` + message_id**, never an empty `thread_id`. Cover CC’d mail (`recipient_role`). When sending, pass `cc` / `bcc` if the user named other people.
- Large results → `inspect_result`, do not stop at “truncated”.
- Future work → `schedule_task`. Clock-time meetings → `create_event` now.
- Connector answers are a **detailed analyst briefing**, not a short brief.
- Destructive tools still `call_tool`; the app confirms.
- Checkme's own agents/groups use the workspace tools above, never `search_tools`/`call_tool` or a third-party "group" (LiveChat, Slack…). After a change the reply says it is in the left sidebar under **Personal**. There is no group lead setting (the first member answers).

Recursion: `max_agent_steps * 8` (floor 80). If LangGraph hits the limit, the run continues from its in-memory checkpoint, up to twice with a limit of up to 200, so finished tool calls don't repeat. A chat turn's checkpoint lasts only for the turn, so an API restart still loses that turn. A top-level job's checkpoints go to `run_checkpoints` (`agent/run_store.py`), one thread per job, so a job requeued after a restart continues instead of starting over, and a job resumed after an approval, reply or children finishing keeps everything it did and saw. Approved actions still run server-side from the signed payload, and a job records one before running it, so a restart can't run it twice. Tool calls cut off by the restart are answered with a note to check before repeating, not rerun. Rows are deleted when the job ends, or after a day idle, after which the job falls back to the text history. They include tool arguments, so a password passed in `values` is stored until then.

Finish check (`agent/finish_check.py`, `AGENT_FINISH_CHECK`, default on): a finished top-level turn with at least 2 tool calls that isn't waiting on the user goes to the small model, which lists asked-for work the reply doesn't show as done. If it lists anything, the same run continues once with that list; whatever is still open after that is added to the reply as "Not finished yet". A failed check changes nothing.

### 6.2 `call_tool` internals

```mermaid
flowchart TD
  A[call_tool slug, name, args] --> B{get_thread?}
  B -->|yes| C[_complete_thread_args from prior search]
  B -->|no| D[invoke_named]
  C --> D
  D --> E{destructive and not confirmed?}
  E -->|yes| F[sign_confirm, pending UI]
  E -->|no| G[RuntimeConnector.call]
  G --> H[_hydrate_opened_mail]
  H --> I[store ctx.results, compact_payload]
  I --> J[sources + used_tools]
```

`invoke_named` (`agent/invoke.py`):

- `send_message` / `reply` / `forward` / `create_draft` load `attachment_keys` from storage into `files`. Confirm preview includes `to`, `cc`, `bcc`, `reply_all`.
- Virtual tools: `summarize_thread`, `summarize_attachments`, `read_attachment_text`.
- `get_message` / `get_thread`: hydrate attachment cards (preview URLs), do not dump bytes into the model.
- `empty_folder` / `bulk_delete`: first call may be preview `dry_run` for the confirm card; execution sets `dry_run=False`.

Payload size: default compact at 24k chars; `get_thread` / `get_message` at 60k. Over limit → `{ too_large, map, result_id }`.

### 6.3 Mail hydration

Triggers: user text contains open / summarize / thread / conversation / email / mail / inbox / briefing / read / pdf / attachment / …

On `search_messages`, `list_messages`, `list_threads`, `get_message`:

1. Take first hit’s `thread_id` + `message_id`.
2. `get_thread({ thread_id, message_id, max_messages: 50 })`.
3. If last message has files, `summarize_attachments`.
4. Attach `opened_thread`, set `thread_id` / `message_id` on the payload, record `slug__get_thread` in `used_tools`.

If the model later calls `get_thread` with an empty id, `_complete_thread_args` copies ids from the previous result.

Chat response meta includes `mail_threads: [{ connector_slug, thread_id, message_id, subject, from, date, has_attachments }]` (docs/CHAT.md "Emails in an answer").

### 6.4 Workspace (agents and groups) tools

File: `apps/api/app/agents/chat_tools.py`, wired in `harness_tools`. Agents and groups are referenced by id or name (case-insensitive, unique partial match), so the model can pass what the user said. Every mutation goes through `app/agents/service.py`, so the sidebar's rules apply (unique names, 20-agent cap, 2–10 members, Chief protected).

Deletes reuse the connector confirmation flow: `request_delete` signs `sign_confirm("tool", {slug: "__checkme_workspace__", tool: "delete_agent"|"delete_group", args: {id, name}})` and appends to `ctx.pending`. When the user presses Confirm, chat posts the token back; `run_deep_agent` sees the workspace slug in `confirmations` and runs `chat_tools.run_confirmed` (not `call_user_tool`). A teammate's pending cards are passed up to the lead's response.

Any successful mutation sets `ctx.workspace_changed`; `run_deep_agent` returns `workspace_changed: true`, the chat page fires `checkme:workspace-changed` on `window`, and `AgentsNav` refetches `GET /api/agents` so new agents/groups appear without a reload.

### 6.5 Live status narration

File: `apps/api/app/agent/progress.py`. The chat bubble no longer cycles canned phrases ("Thinking", "Checking connected sources", "Writing a reply"). Status text is derived from the agent's real events, with no extra LLM calls:

- The web app makes a `progress_id` per send (`turn_…`, `[A-Za-z0-9_-]{8,64}`) and posts it with `POST /chat`.
- The route builds a `ProgressReporter(user.id, progress_id)` and passes it to `run_deep_agent(progress=…)`, which puts it on `RunContext.progress` and adds a `ProgressCallback` to the graph's `ainvoke` config `callbacks`. LangGraph forwards callbacks to every model and tool call (harness tools and deepagents built-ins such as `write_todos`, `read_file`, `task`).
- `on_tool_start` → `describe_tool(name, args, connector_names)`: e.g. `call_tool(gmail, GMAIL_SEARCH_MESSAGES, {query})` → "Gmail: search messages for “invoice”", gateway `tool_search` → "Finding the right GitHub tool for “…”", `browser_navigate` → "Opening example.com in the browser", `create_agent_group` → "Creating the group “Crew” with all your agents", `ask_teammate` → "Asking Dev: …", `write_todos` → "Next: <in-progress todo>". Unknown tools fall back to the humanized tool name plus its key argument.
- Model events: first model call → "Working out how to handle “<request>”"; a model call after tools → "Going over what <connector> returned"; an AI message with tool calls and text → its first sentence (the model's own narration); a final AI message → "Writing the reply". Tool errors → "<tool> hit an error, trying another way". Confirmed actions → "Running what you confirmed: …".
- Teammate runs get `progress.child(name)`, which prefixes lines ("Dev: GitHub: create pull request") and passes them explicit callbacks, so the parent's handler does not double-report.
- Lines are de-duplicated, clipped to 140 chars, and `RPUSH`ed to Redis `chatprog:{user_id}:{progress_id}` (TTL 900s, max 60). Redis failures are swallowed; the turn still completes. The route's `finally` appends a `done` step. The step texts are also saved on the assistant message as `meta.steps`.
- `GET /chat/progress/{id}` reads only the caller's own key. The chat page polls it every 1.2s while that scope is busy (`pollProgress` in `app/chat/page.tsx`) and `Thinking.tsx` shows the latest line with the previous three as a ✓ trail. Before the first line arrives it shows "Starting on “<your message>”".

### 6.6 Agent focus (new-agent onboarding)

Files: `apps/api/app/agents/focus.py`, `apps/api/app/agent/coding.py`, `apps/web/app/components/FocusCard.tsx`.

- `workspace_agents.focus` (`VARCHAR(40)`, ad-hoc `ALTER` in `db.py`) is one of `email_calendar | coding | research | errands`, or `""` when it isn't set. `POST /agents` and `PATCH /agents/{id}` accept `focus`. Labels and aliases are normalized ("Coding and deployments", "dev" → `coding`), and unknown values return 400. Setting a focus on an agent with no title also gives it a default title (e.g. `software engineer`). `serialize_agent` returns `focus` and `focus_label`.
- **Card:** a custom agent with no focus, on an empty chat, shows a greeting bubble ("Hi <first name>, I'm <agent>. Happy to be here, and I'd love to get a sense of how I can make your days easier."). Below it is the dismissible card "What would you most like a hand with?" with A Email and calendar, B Coding and deployments, C Research and writing, D Errands and bookings, and the hint "Or answer in the chat below". The existing hero cards stay underneath. Picking an option calls `PATCH /agents/{id} {focus}` and then sends the option's answer as the user's message. Dismissing the card is saved in localStorage per agent. Chief (`kind=default`) and groups never show it.
- **Free answer:** a custom agent with no focus and no instructions gets `UNSET_PROMPT` and the `set_my_focus(focus)` harness tool, so a typed answer also sets the focus (`workspace_changed` refreshes the sidebar).
- **Prompt:** `system_prompt` appends `focus_prompt(agent)` after the agent's instructions. Email/calendar and errands get light defaults. Research gets: browser or web_fetch, at least three sources, inline [n] citations plus a Sources list, then outline and draft.
- **Coding (`focus=coding`), a general-purpose coding agent:** the prompt (`focus.py`) follows the same loop Checkme's own engineer uses:
  1. **Ack, then one result.** The first line names the first step (`coding.first_step`, e.g. "On it: first I'll explore octo/app and write a todo list"); the job ends with one message: PR link, what changed, checks, caveats.
  2. **Todo list first.** `write_todos` before anything else; the timeline shows it as a checklist (`plan` events carry `data.todos`), and progress lines are only for milestones.
  3. **Explore remotely first** with the Composio GitHub reads (`composio-github`: `list_branches`, `get_tree`, `get_file`, `search_code`, `list_commits`, `compare_refs`, `blame_file`, PRs, issues). Without a connection it falls back to `git_checkout` + `git_inspect` on the computer.
  4. **Build on the computer:** `ensure_dev_toolchain` → `git_checkout` (branch `agent/<short-name>`) → `repo_overview` before editing → `find_symbol` / `find_references` / `read_file_range` → edit → `run_checks` until green (≤3 runs) → `git_commit` → `push_branch` (approval card).
  5. **PR, then "Merge it?".** The PR body gets a `## Tests` table from the latest `run_checks`. It does not merge by default: a root chat job ends `waiting_input` with *Merge it?* (Yes / No). Only an explicit yes (or an approved card) leads to `check_merge` → `merge_pull_request(head_sha=<from check_merge>)` (card), and the reply reports the merge commit sha.
  6. **Option cards** (`ask_user(question, options, waiting_for?)`) when something is ambiguous: repo, base branch, merge method.
  7. **Per-agent coding memory** (`coding_memory.py`): a `coding` core block with the default repo, recent repos, recent PRs and conventions (branch, commit style, test and lint commands), updated by `remember_coding` and automatically after a PR or merge.
  8. **Blocked auth:** when GitHub is not connected through Composio and the sandbox has no credentials, `push_branch` saves the work as patches in `~/work/_patches/<repo>-<branch>/` before any card, returns `status=blocked` with what is missing (Connectors → GitHub (Composio) → Connect GitHub), and the agent asks with `waiting_for='github'`. `GET /api/connectors/github/status` resumes those jobs once connected (`github_status.resume_blocked_jobs` → `service.resume_waiting_for`, also for legacy `github_app` waits).
  9. **Follow-ups continue the same job** (§10.1).

  Pushes stay on `agent/*`, except a user-named, verified existing PR branch (`push_branch(..., pr_number=N)`: the PR must be open and not from a fork), still behind the card. Deploys go through a deploy connector (Render MCP, Vercel, …) if there is one, else the platform CLI on the computer (`deploy`, `deploy_rollback`, `deploy_status`, `deploy_logs`, `detect_deploy_targets`; see [DEPLOY.md](DEPLOY.md)). Deploy and rollback always show an approval card, and the credentials are never shown to the model. If something is missing, the agent says exactly what. Extra harness tools exist only for coding agents:
  - `coding_workspace_status`: one sandbox `exec` probe (git, gh, `gh auth`, credential helper, node, python, rg, ctags, the `~/.checkme/toolchain-v1` marker, `~/work`) plus a connector scan (GitHub by slug/provider/name/tags, deploy hints, Composio). It returns `can`, `missing`, `workdir`, `toolchain`, `dev_toolchain`, `github_connectors` and `deploy_connectors`.
  - `sandbox_shell(command, cwd?, timeout=300)`: `call_user_tool(computer, exec)` with a 10–900s timeout. Without a computer it returns the "computer is not available" message (needs `E2B_API_KEY` or `DAYTONA_API_KEY`).
  - Coding agents get `recursion_limit ≥ 200` (retries up to 280; teammate runs up to 120).
  - Permissions are unchanged: sandbox `exec` isn't destructive, so it runs without a card, and destructive connector tools still use the confirmation card.

### 6.7 Coding git tools (safe git on the sandbox)

Files: `apps/api/app/agent/git_tools.py`, `apps/api/app/agent/coding.py`. These are coding agents only, next to `sandbox_shell`. `sandbox_shell` stays available for reading and editing files, but its description steers git work to these tools.

| Tool | What runs on the computer |
| --- | --- |
| `git_checkout(repo, branch?, base?)` | Installs git if it's missing, then clones or fetches into `~/work/<name>` over plain `https://github.com/o/n.git`. The branch is reused locally, tracked from the remote, or created `--no-track` from `origin/<base>`. Without a usable git token, a failed private clone falls back to a Composio snapshot (`auth=composio_snapshot`, tarball through the proxy, no history). |
| `run_tests(repo, command?, timeout=600)` | Auto-detects `npm test`, `uv run pytest` / `python3 -m pytest`, `go test` or `cargo test`. Returns `passed` and the output tail. |
| `git_diff(repo, base?)` | Status, commits not on base, diffstat and diff (clipped). |
| `git_inspect(repo, action, path?, query?, ref?)` | Read-only: `status`, `log`, `branches`, `ls`, `read`, `grep` (fixed-string `rg`), `show`. Arguments are validated; nothing writes. |
| `git_commit(repo, message, paths?)` | Refuses the default branch; otherwise only `agent/*` (or the verified PR branch). Author is the connected GitHub user's name and `<id>+<login>@users.noreply.github.com` (from `GET /user` through Composio), otherwise `Checkme Coder`. |
| `push_branch(repo, branch, open_pr=true, title, body, base?, draft?, pr_number=0)` | Only `agent/*`, or the head branch of open PR `pr_number` in the same repo (verified through Composio GitHub, no forks). A missing-credentials preflight runs first (see blocked auth above). **Always** creates an approval card (slug `coding`, ttl 3 days), even when `auto_confirm` is on. The card preview lists commits and diffstat. On approval, `run_deep_agent` replays the push through `git_tools.run_confirmed`, which pushes (`git push refs/heads/B:refs/heads/B`, never `--force`, when a git token is available; otherwise the git data API through the Composio proxy, non-force and pinned to the base sha) and opens the PR through Composio GitHub. One approval covers the push and the PR, and only for that exact repo and branch. |

**Token handling.** GitHub API calls go through Composio Proxy Execute, so Checkme never holds a token for them. For sandbox git, `github.git_token` reads the connected account's OAuth token and uses it only when Composio returns it unmasked (custom OAuth auth config, "Mask Connected Account Secrets" off). The token goes only in Daytona exec `env` as `CHECKME_GIT_TOKEN`, and git reads it through a one-shot `-c credential.helper= -c 'credential.helper=!f() { echo username=x-access-token; echo "password=${CHECKME_GIT_TOKEN}"; }; f'`. It never appears in the command string or the clone URL. Nothing is written to `.git/config` or a credential store, and checkout also resets `origin` to the plain URL. These tools call `RuntimeConnector.exec` directly, not `call_user_tool`, so the env never reaches `ctx.results`, sources, the DB or debug logs. Output is scrubbed of the token and of any `gh*_`/`github_pat_`/`x-access-token:` pattern before the model sees it.

**API push (masked token).** `push_bundle_script` writes `~/work/_push/<name>-<branch>.json` (changed files as base64 with modes, deletions, the GitHub parent sha from `.git/checkme-map`); the server reads it with the internal Daytona `read_bytes` tool and calls `github.commit_files(parent_sha=…)`: blobs → tree → commit → non-force ref update. The parent pin refuses the push if the remote branch moved. `mark_pushed_script` records the local→GitHub sha mapping. Local commits become one GitHub commit; submodules and symlink-to-directory edits are not supported.

**Fallback without a Composio connection.** Checkout runs anonymously, which works for public repos, or uses whatever `gh auth` / credential helper the sandbox already has. Push then uses the sandbox credentials. If those fail, the result says to connect GitHub in Connectors → GitHub (Composio), or points to the GitHub MCP tools (whose writes are still gated, §7).

### 6.8 Coding IDE tools (`app/agent/dev_tools.py`, `app/agent/sandbox/overview.py`)

| Tool | What it does |
| --- | --- |
| `ensure_dev_toolchain(extras?, force?)` | Idempotent bootstrap on the computer: git, curl, ripgrep, fd, jq, tree, universal-ctags, gh (apt or the release tarball into `~/.local/bin`), node with pnpm/yarn, python3, uv, pytest; `go` / `java` / `rust` on demand. Sets the git identity only if unset. Writes `~/.checkme/toolchain-v1` (present / failed / extras) so later calls return `cached=1`; asking for a new extra re-runs it. |
| `repo_overview(repo)` | Runs the stdlib-only `overview.py` on `~/work/<repo>`: languages, frameworks, entry points, manifests, CI files, README head and the check commands by kind (setup, lint, typecheck, unit, integration, build). CI `run:` steps come first (with `working-directory` and `run: \|` blocks), and manifest commands fill gaps for the same kind and directory. Cached on the run as `ctx.overviews`. |
| `find_symbol(repo, symbol, kind?)`, `find_references(repo, symbol, path?)`, `read_file_range(repo, path, start, end)` | ctags + an `rg` definition regex; `rg -w -F` with a match count; a numbered line range. Symbols and paths are validated. |
| `run_checks(repo, kinds?, commands?)` | Plans setup for the involved directories, then each check with `CI=1`; returns a pass/fail table and, on failure, "attempt k of 3" guidance. Results are a `test` timeline event (`data.table`) and go into the PR body (`pr_body_with_tests`). |
| `review_pull_request(repo, number, verdict, summary, findings[])` | Reads the PR files through the App, posts findings on changed lines as inline comments (others go in the body with `path:line`) and submits APPROVE / REQUEST_CHANGES / COMMENT with `create_review`. The reviewer role uses it. |

**Readiness.** `coding_workspace_status` adds `github {via, configured, connected, login, git_transport}`. When GitHub is not connected and no other GitHub route exists, `missing` says to connect it in Connectors → GitHub (Composio). The coding prompt asks a new coding agent's first reply to report GitHub, computer and deploy status.

**Coder seed.** `users.coder_seeded` (ad-hoc `ALTER`) is checked once per user by `agents.service.ensure_coder_agent`, called from `list_workspace`. It creates `Coder` (focus `coding`, title `software engineer`). If an agent named Coder, or any agent with a coding focus, already exists, it only sets the flag. Deleting the Coder later is respected.

**Daytona image (checked against `daytonaio/daytona` `images/sandbox*/Dockerfile`, not in a live sandbox).** The cloud default snapshots (`daytona-small/medium/large`) are built from `mcr.microsoft.com/devcontainers/python:3.14`, which is based on the full `python:3` / buildpack-deps image and includes **git**, Python 3.14, and Node 25 through nvm (`/usr/local/share/nvm`), plus `uv` and `ripgrep`. `gh` is **not** included. The self-hosted `*-slim` image is `python:3.14-slim` with Node 22 through nvm, and has **no git** (daytona#4437). Commands run as the non-root `daytona` user with passwordless sudo, and Daytona `exec` uses **zsh** in the default snapshots. So every git tool wraps its script in `bash -c` with `set -o pipefail`, sources nvm itself (non-interactive shells don't), and `git_checkout` runs `sudo -n apt-get install -y git` when git is missing. There is one sandbox per user, so jobs that touch it are serialized per user (§10.1).

### 6.9 Deploys (`app/agent/deploy.py`)

`detect_deploy_targets` probes the deploy configs (render.yaml, vercel.json, fly.toml, netlify.toml, railway, serverless / SAM / CDK, app.yaml, azure.yaml, Dockerfile) and returns a route per platform (`connector` / `cli` / `connect`). `deploy` and `deploy_rollback` validate the params (allow-list and regex) and `cwd`, prefer a connector (`use_connector`), and otherwise return `blocked` with `/connectors?deploy=<key>` (then `ask_user(waiting_for='deploy_<key>')`) or create a `kind=deploy` card (`slug=coding, tool=deploy_action`, exact args). The card is replayed through `git_tools.run_confirmed` → `deploy.run_action`, which loads the `deploy_credentials` row (Fernet), passes it as exec env only (`sandbox_exec(env=…)`, scrubbed with `secrets_of`), installs the CLI if needed, and records a `deploy` event with the URL. `deploy_status` / `deploy_logs` are read-only, with no card. Connector deploy writes are gated by `git_write_gate` → `is_deploy_write`. Credentials API: `/api/connectors/deploy` (GET names, PUT, DELETE; PUT resumes waiting jobs). Details: [DEPLOY.md](DEPLOY.md).

### 6.10 Agent profile, skills and teach-by-demonstration (`app/skills/`)

**Profile + skill index (every turn, every agent, 1:1 and group).** `run_deep_agent` loads all of the agent's skills (`list_skills`: the agent's own plus unassigned ones) and `system_prompt` injects `profile.capabilities_block`:
- identity: name, title, focus (plus the agent's instructions and focus prompt above it);
- a complete skill index, one line per skill: `name [taught|saved, id]: when to use` (first sentence of the instruction). Skills still `recording` are left out; `writing` ones are marked. Capped at 40 lines;
- for questions *about* the agent ("what skills do you have", "what can you do", "who are you", `profile.is_meta_question`) an explicit "answer from this profile, do not run a skill or continue an earlier task";
- the full body (≤2400 chars) only of the skills routed to this request.

The block is rebuilt from the database on each turn; nothing caches the prompt, so a skill created, renamed, edited or finished by the background write-up is visible on the next turn. Embeddings for routing are cached in Redis by text hash (`llm.embed_texts`), so a changed skill text gets a new vector automatically.

**Routing (`profile.route_skills`).** Keyword prefilter that ignores generic words (`skill`, `what`, `you`, …) plus cosine similarity of `text-embedding` vectors (query vs `name: instruction`), threshold 0.42; keyword-only when embeddings are unavailable; never for meta questions. Up to 2 skills, each tagged `match: {score, by}`. The turn emits "Skill for this task: …" to live progress and returns `skills_used` (stored in the assistant message meta). Tools: `list_my_skills` (index with ids) and `get_skill` (full instructions, steps, transcript; emits "Using skill: …"). The prompt tells the agent to say which skill it is using and to ignore a routed skill that does not fit. A bare go-ahead ("go ahead", "ok", "do it") is routed on the user's previous message (`deep.skill_query`), so the request the role check or a question paused still gets its skill.

*Bug this fixes (Oct 28):* the old `match_skills` scored any word ≥3 letters, so "What skill you have" matched "Yc skill" on the word "skill", and the prompt said "when a request matches one, follow its instructions"; with the Anjuna bike-rental task in the recent history the agent re-ran that research instead of answering.

**Teaching is saved while it happens.** `POST /skills/teach/start` creates the `agent_skills` row at once (`kind=taught`, `status=recording`, `name="Taught workflow"`, `auto_named=true`). A flush loop (every 5 s) writes the merged, narration-aligned timeline (rail input + capture via `recorder.peek` + transcribed narration), the transcript, key screenshots (base64 JPEG in `frames`, only when changed), notes and duration into that row. Capture is xinput inside the E2B sandbox on the website, or Chrome listeners posted by the Lumio desktop sidecar (`POST /api/desktop/teach-events`) on this computer. Typed text that looks secret (password/OTP/PIN/card context, 6–8 or 13–19 digit numbers, password-shaped tokens) is replaced by `•••• (hidden, N characters)` before it is stored or sent to the LLM.

**Stop returns immediately.** `POST /skills/teach/stop` marks the row `writing` (and applies a user-chosen name) and returns `{id, status:"writing"}`. A background job stops the recorder, waits ≤90 s for transcripts, stores the final recording (or deletes the row if nothing at all was recorded), then `write_up`: the LLM (screenshots + timeline, 75 s timeout, 2 attempts, then text-only; "JSON" is in the *input* because the Responses API rejects `json_object` otherwise). On success it sets the instruction and, if still auto-named, the generated name. On failure it writes a deterministic numbered step list, an auto name (first spoken sentence or main window title), `status=ready` and `error` with the reason. `POST /skills/{id}/rewrite` re-runs it (Retry).

**Restarts.** The in-memory session is lost on deploy, but the row is not: stop with no in-memory session finalizes the user's latest `recording` row; `list_skills` housekeeping finalizes orphaned `recording` rows (>60 s without a flush), turns stale `writing` rows (>3 min, no job) into `ready` + error, and deletes empty default-named taught rows.

**Recorder fix.** The in-desktop capture was never starting because `pkill -f /tmp/checkme_teach.py` matched the `bash -c` that ran it and killed it (exit 143 → `CommandExitException`). Patterns are now bracketed (`/tmp/[c]heckme_teach.py`) and start is retried 3×.

**API.** `GET /skills?agent_id=` (list, adds `status`, `error`, `step_count`, `frame_count`), `GET /skills/{id}` (full: steps, transcript, notes, frame indexes), `GET /skills/{id}/frames/{i}` (JPEG), `PATCH /skills/{id}` (name, instruction), `DELETE /skills/{id}`, `POST /skills/{id}/rewrite`.

**UI.** Agent settings → Skills: each skill is a button with status chips (recording…, writing skill…, write-up failed) and refreshes every 3 s while any is busy. Tapping opens `SkillDetail` (full-screen sheet on phones): rename, edit instructions, Save, Re-run write-up, Delete (confirm), recorded steps, narration, screenshots. The screen panel polls the taught skill after Stop and updates its notice (ready / failed + Retry write-up / nothing recorded); a stop that finds no session leaves teaching mode instead of sticking.

### 6.11 Per-task skill state and handover (`app/skills/task_state.py`)

Each task records which skill it is following and how far it has got. The state is saved after every change, so a restart or a handover never loses progress.

- **What a task is.** The `task_key` keeps concurrent work separate:
  - `job:<job id>` is a background job. Each attempt and each resume after a restart reuses the same key.
  - `chat:<session>:<agent>` is one agent's thread in a chat. Group chats get one key per agent.
  - `peer:<state id>:<agent>` is a teammate working on a handed-over part.
- **Row.** Each task has one row in `task_skill_states`:
  - task: `task_key`, `session_id`, `job_id`, `agent_id` and `parent_id`;
  - skill: `skill_id`, `skill_name` and `skill_version` (the skill's `updated_at` when it was chosen);
  - progress: `status` (active | handed_off | done | failed | dropped), `step_index` and `step_count` (numbered lines in the instruction, or the number of recorded steps);
  - output: `notes`, `artifacts` and `result`.

  Every write runs in its own short session through `STORE`, so each write is a checkpoint. Tests swap in an in-memory store.
- **Choosing the skill.**
  - `route_skills` (6.10) proposes candidates using keywords and embeddings.
  - `confirm_skills` then asks the LLM, in JSON mode with "JSON" in the input, which of them the request actually asks to perform. If no API key is set or the call fails or times out (12 s), the routed list is kept as it is.
  - Meta questions never get here.
- **Opening or resuming state** (`begin`).
  - Jobs and peer tasks keep their state for life, even if a later attempt routes to a different skill.
  - In a chat, a newly routed skill replaces the old state, which is marked `dropped`.
  - A chat follow-up that routes no skill resumes the active state if it is under 6 h old. Meta questions never resume.
  - When the agent loads a skill itself with `get_skill`, that also opens the state.
- **Prompt.**
  - `prompt_block` adds a "Task state" section: the skill and its version, how many steps are done and which is next, recent notes and artifacts, and "do not redo finished steps" when resuming.
  - The agent calls `skill_progress(step, note, artifact_label, artifact_value, done)` after each step.
- **Narration and timeline.**
  - Chat: the status line shows "Using skill: X · step 2/5" or "Resuming skill…". The reply's meta holds `task_state`, and the web UI shows "Skill: X · 2/5 steps" under it.
  - Jobs: the timeline gets a `status` event with `data.skill_state`. `JobTimeline` shows a chip per agent with the skill and current step, including "handed over" and "done".
  - `GET /skills/tasks/states?session_id=|job_id=` lists the states.
- **Handover.**
  - `delegate` (in background jobs) and `ask_teammate` (in groups) call `handover`. It creates a child state for the receiving agent with the same skill, step, notes and artifacts plus a "handed over by" note. The parent is marked `handed_off`. A delegated job's id goes into `meta.skill_state_id`.
  - The receiver's run resumes that state, and the prompt tells it the task was handed over.
  - When the receiver finishes, `finish` writes the result back to the originating task: a "Result from X" note, the furthest step reached and the merged artifacts. The parent becomes `active` again.
    - `ask_teammate`: the result comes back at the end of the nested run.
    - Delegated jobs: `jobs.service.after_terminal` calls `finish_job`, and then the parent job resumes as usual with the result in its state.

### 6.12 WhatsApp channel (`app/channels/`)

- `provider.py`: `ChannelProvider` protocol with two implementations, chosen by `choose()` (`WHATSAPP_PROVIDER`,
  else Twilio when `TWILIO_ACCOUNT_SID` is set, else Meta):
  - `TwilioWhatsApp`: REST `Accounts/{sid}/Messages.json` (API key or SID + auth token basic auth), form-encoded
    inbound `parse` (Body, ButtonPayload, MediaUrl0), `twilio_signature` / `validate` (HMAC-SHA1 of the public
    URL + sorted fields), 1600-char split, quick-reply Content template or text fallback for buttons, Content
    template for the out-of-window notice, media download from `api.twilio.com` only;
  - `MetaWhatsApp`: Graph `/{phone_number_id}/messages` and `/{media_id}`, `check_signature` (HMAC-SHA256 of the
    raw body against `X-Hub-Signature-256`), `parse` (text / interactive / button / media).
  - Both expose `kind`, `text_max`, `business_number()` and `notify_template()`; plus `e164`.
- `routes.py`:
  - Twilio webhook: `POST /api/channels/whatsapp/twilio` (signature over `WHATSAPP_PUBLIC_BASE_URL` + path, claim
    `MessageSid`, BackgroundTask, empty TwiML) and `POST /twilio/status` (optional delivery status);
  - Meta webhook: `GET /api/channels/whatsapp/webhook` (hub verify) and
    `POST /api/channels/whatsapp/webhook` (signature, then claim the message ID in `channel_inbound`, then a
    BackgroundTask);
  - signed-in endpoints: `GET /api/channels/whatsapp`, `POST /link-code`, `DELETE /links/{id}`.
- `service.py`:
  - linking: `ChannelLinkCode` (6 chars, 15 minutes, single use) becomes a `ChannelLink`, with the address unique
    per channel;
  - commands: `parse`, plus fuzzy `match_name`;
  - `route_message`:
    - agent order: target, then sticky, then room lead, then default;
    - thread: a `ChatSession` with `state.channel="whatsapp"`;
    - job handling: `followup` / `answer` on the latest chat job when it is queued, running or waiting; otherwise
      a new `kind=chat role=worker` job whose history comes from the previous job;
    - `job.meta.channel = {link_id, address, inbound_at, show_name}`.
  - approvals: buttons `wa:ap|dn|op:<job>:<i>` call `jobs.approve` / `decline` / `answer` after
    `job.user_id == link.user_id`.
- Runner hooks:
  - `run_job` calls `_notify_channel` after it commits, which calls `after_run`. That uses `outcome_parts`
    (answer chunks, approval buttons, question options, attachments as media) and `deliver`: send inside the 24h
    window, otherwise outbox plus the optional template.
  - `JobProgress._write` calls `progress` (plan/status only, rate-limited per job).
- Formatting: `formatting.to_whatsapp` and `chunk(provider.text_max)` (4096 Meta, 1600 Twilio), which closes and reopens code fences across a split.
- Tests: `tests/test_whatsapp.py`, `tests/test_whatsapp_twilio.py` (pure) and `tests/test_whatsapp_db.py` (Postgres).

## 7. Connector runtime

`RuntimeConnector.call(name, args)`:

- **builtin** `gmail` / `outlook`: instantiate package connector with `account_access_token`, `BaseConnector.call` → `tool_{name}(**accepted args)`. Extra keys (e.g. `full`, `message_id`) are passed if the method signature has them.
- **mcp**: decrypt creds, refresh OAuth if needed, `call_mcp_tool(server_url, creds, name, args)`.

Gmail and Outlook share `MAIL_CALENDAR_TOOLS` in `connector_core/mail_tools.py` (identical names). API-side extras in `connectors/virtual.py`: `summarize_thread`, `summarize_attachments`, `read_attachment_text`.

- **builtin** `composio_github` (`connectors/github.py`, slug `composio-github`): GitHub through the user's Composio connected account. `account_for(user)` lists `GET /api/v3.1/connected_accounts?toolkit_slugs=github&statuses=ACTIVE` (newest first, or the one on `COMPOSIO_GITHUB_AUTH_CONFIG_ID`; cached 60s). Every GitHub call is `POST /api/v3.1/tools/execute/proxy` with that account (GitHub `Accept` / API-version headers as header parameters); inner status ≥400 raises `GitHubError(status)`. Reads: `list_repos` (`/user/repos`), `list_branches`, `get_tree`, `get_file`, `search_code`, `list_commits`, `get_commit`, `compare_refs`, `blame_file`, `list_prs`, `get_pull_request` (files with patches), `get_pr_comments`, `list_issues`, `get_issue`, `check_merge` (mergeable state, conflicts, checks, statuses, `head_sha`). Writes: `comment_pull_request`, `create_review`, `request_reviewers`, plus the destructive `create_pull_request`, `update_pull_request`, `push_files` (`agent/*` only, git data API, text or base64 content, modes, never forced) and `merge_pull_request(repo, number, head_sha, method=merge|squash|rebase, delete_branch?, allow_failing_checks?)`. A merge requires the reviewed `head_sha`, refuses if the branch moved, re-checks mergeability (conflicts refused with the state spelled out, failing checks refused unless `allow_failing_checks`) and sends `sha=head_sha` to GitHub. The merge card shows a live preview (`preview_live`: ready / conflicts / checks / moved head). An approval covers only the exact repo, number, method, `delete_branch` and `head_sha` (`deep._approved`). `create_pull_request` / `merge_pull_request` results are tracked on the run (`ctx.prs`, `ctx.merged`). Routes `/api/connectors/github/{status,connect}`. The row is created by `ensure_platform_connectors` when `COMPOSIO_API_KEY` is set; legacy `github_app` rows route here and the built-in `github-app` row is disabled (the `github_installations` table is kept, unused). Setup: `docs/GITHUB.md`.
- **Git-write gate** (`deep.git_write_gate` → `github.is_git_write`): Composio GitHub write tools, generic Composio `GITHUB_*` write slugs, and any GitHub/GitLab connector tool named like merge/push/create PR/commit/update file, need a confirm card even when `auto_confirm` is true.

### Connect an MCP server from chat

`connect_mcp_server(url, name?)` (harness tool, `connectors/chat_connect.py`) adds a remote MCP server as the user's connector from chat ("connect to https://host/mcp"), on the same rows, tool index and OAuth routes as the Connectors page. Nothing in it knows any particular server.

1. The URL (`https://` added when missing) must pass `validate_public_url`. A server the user already has with `health=ok` returns `already_connected` with its tool count.
2. Adding a connector is an account change: it needs an approval card (slug `__checkme_connectors__`, args `{url, name}`, run by `chat_connect.run_confirmed` from `run_deep_agent`'s confirmed-actions loop) unless the user's own message this turn names the same URL (host, port and path compared, scheme and trailing slash ignored) and nothing read this turn tried to give instructions (`ctx.injections`). Unattended runs (`auto_confirm`, jobs) never add one.
3. Lumio connects and lists tools (`mcp_session`, 45 s cap). On success the row is saved with `auth_type=none`, the tools are indexed (`service.index_mcp_tools`, shared with `sync_mcp`), the row joins `ctx.connectors` for the rest of the turn, and the result names the connector and its tool count. An existing row that already holds a key or finished OAuth is re-synced with it first (`sync_connector`); only a refusal asks again.
4. When the server refuses (or advertises OAuth): with OAuth metadata and a client from dynamic registration, the row is saved pending (`{pending, client_id, client_secret, meta}`, as `POST /connectors` does) and a connect card links to `/api/connectors/{id}/oauth/start`; the callback stores tokens and syncs. Otherwise a 401/403-style refusal gives a pending `bearer` row and a card with a key field that posts to `POST /connectors/{id}/credentials`. Cards are `ctx.results` rows with `connector_id` (read by `deep._connect_cards`; the web `ConnectCard` uses `connector_id` instead of a Composio toolkit). Keys go into the card, never into chat. Any other failure saves nothing and reports the error.

### Saved notes that are always in the prompt

Style notes, the standing blocks and pinned facts are read in every turn. `memory_engine/always_on.py` judges each new or changed note once with the small model: lines that are one task's instruction (a lesson, a routine, a report) are left out, because agents carried them out in replies to unrelated messages. The verdict is by meaning, cached in Redis by the note's text; with no verdict within 5 s the notes are used as they are and judged on the next turn. Nothing is deleted, and a pinned fact left out is still found by search when a message is about it. Scheduled runs can't write style notes at all (`memory_extract`, `instructed`).

### Connect an app from chat

`connect_app(app)` (harness tool, `connectors/app_connect.py`) puts a connect card for a marketplace app under the reply. Every agent has it in every chat, also when the user's `composio` connector is switched off or not assigned: the model decides from the user's meaning that an app is wanted (no word matching on the message).

1. The app is matched to the catalog by its exact name or slug, ignoring case and punctuation. Anything else returns `choose` with the closest apps, and the model picks or asks.
2. A signed-in app returns `already_connected` (or `switched_off` when the marketplace connector that carries it is off).
3. Otherwise `start_connect` gives a sign-in link or the key fields, kept as a `ctx.results` row that `deep._connect_cards` turns into the card. Nothing on the account changes until the user presses Connect: `POST /connectors/marketplace/connect` then also switches the marketplace connector on, since the app's tools come through it.
4. Scheduled and background runs get no card; the agent names the app and links to Connectors.

### 7.1 Outlook `get_thread`

Problem: Graph `$search` often omits `conversationId`, so the agent used to call `get_thread` with an empty id and return **one** message (the latest reply). Quoted history was also stripped (`clean_body` default).

Resolution (`packages/outlook_mcp/.../connector.py`):

1. `_ensure_conversation_ids` on list/search: GET missing `conversationId`.
2. `_summary.thread_id` = conversationId or message id (never null).
3. `_resolve_conversation(thread_id, message_id)`:
   - GET message if `message_id` or Graph message-shaped id (`AAMk…`)
   - Subject-like strings → search, then GET
   - Else use `thread_id` as `conversationId` (`AAQk…`)
4. `_messages_by_conversation`:
   - `$filter=conversationId eq '…'` + `ConsistencyLevel: eventual` + `$count`, **paginate**
   - If ≤1 row: KQL `conversationid:`, then per-folder filter (inbox, sentitems, deleted, archive, junk, drafts)
   - If still ≤1: `$search` subject core, match conversation or normalized subject
   - Merge seed message
5. `full=true` or single message → `keep_quoted=True`, body limit 20k; else 2500.

Gmail: `GET /threads/{id}` after resolving `threadId` from `messages/{id}` or from a subject search. Same `full` / quoted rules.

`reply` extra recipients: Gmail composes To from Reply-To/From, merges Reply-all To/Cc plus extra `cc`, and sets `Bcc`. Outlook uses `reply` / `replyAll` when there are no extras or files; otherwise `createReply` / `createReplyAll`, PATCH merged `ccRecipients` / `bccRecipients`, attach, then send. `send_message` already takes `cc` and `bcc` on both providers.

`GET /api/inbox/{id}/thread` and `GET /api/chat/thread` always pass `full=True`, `max_messages=100`.

### 7.2 The computer: E2B Desktop (default) or Daytona

Files: `app/connectors/daytona_box.py` (all computer tools, `call_daytona`), `app/connectors/e2b_box.py` (E2B backend), `app/connectors/computer_daemon.py` (Chromium daemon inside the sandbox).

- **Backend choice.** `Settings.computer_backend`: `COMPUTER_PROVIDER=e2b|daytona` when that provider's key is set, else E2B whenever `E2B_API_KEY` is set, else Daytona. The connector keeps provider id `daytona` (slug `computer`) for both, so agents, prompts and tests see one computer; `call_daytona` picks the backend.
- **Adapter.** `e2b_box.E2BComputer` mimics Daytona's sandbox: `process.exec(cmd, cwd, env, timeout)` → `{exit_code, result}` (stdout+stderr; non-zero exits and timeouts become exit codes), `fs.download_file / upload_file / list_files`. Default cwd is `/home/daytona` (created and chowned on the E2B desktop) so paths in tools and prompts are unchanged. The E2B SDK is sync; every call runs in `asyncio.to_thread`.
- **Per-user persistence.** The sandbox id and the noVNC password are stored encrypted in the computer connector's credentials (`e2b_sandbox_id`, `e2b_stream_key`) and written to the DB immediately; E2B metadata `checkme_user=<id>` is a backup lookup. `ensure_sandbox`: in-process handle → `Sandbox.connect(id)` (resumes a paused sandbox with memory, so background processes come back) → create. A missing sandbox (`NotFound`) is recreated. Sandboxes are created with `lifecycle.on_timeout=pause`, timeout `E2B_SANDBOX_TIMEOUT` (default 3600 s), and each tool call extends it (keepalive, throttled to once a minute).
- **Background processes.** `exec` rewrites `nohup` to `setsid nohup` so jobs (browser daemon, `launch_app`, dev servers) leave the command's process group and survive between tool calls; pause/resume keeps them.
- **Desktop and stream.** Xvfb `:0` 1280×900 + XFCE. The stream is x11vnc + noVNC on port 6080 with a random password; `stream_url` is view-only, `control_url` accepts input. The browser daemon runs Chromium **headed** on `:0` (`CHECKME_BROWSER_HEADED=1`) so the agent's browsing is visible in the stream; on Daytona it stays headless and the UI polls PNG frames.
- **Daemon version.** `_daemon_up` compares the health JSON with `computer_daemon.VERSION`; a stale daemon is restarted once, a current one is reused (a hard-coded `"9"` after the bump to `"10"` restarted Chromium on every call and lost the page).
- **UI.** `ScreenRail` embeds `stream_url` in an iframe (pointer events off) and switches to `control_url` on Take control; it falls back to polled PNG frames for Daytona and while teaching (teaching records clicks through `/computer/control`). While the computer starts it shows "Starting computer…". The chat opens the rail automatically once per turn when a computer tool (`browser_*`, `browse_*`, `computer_*`, `launch_app`, `open_path`, `request_takeover`, `web_fetch`) shows up in the live progress. No CSP is set; if one is added, `frame-src` must allow `https://*.e2b.app` / `https://*.e2b.dev`.

Shell and toolchain (details in [COMPUTER.md](COMPUTER.md)):
- **Routing.** The website always uses the cloud computer (`computer_harness.cloud_exec`). The Lumio desktop app (`X-Lumio-Client: desktop`) runs `shell`, files and `run_code` on the paired laptop (`trusted_local`, limited to the folders the user granted) and never falls back to E2B for them: with the sidecar offline they return `computer_unavailable` ("The Lumio desktop app is not connected"). A background job keeps the client it was started from (`jobs.service.new_job` stores `meta.client`; `jobs.runner.client_args` passes `client_kind="desktop"` to `run_deep_agent`), so a skill or task the desktop app hands to a job, and the jobs it delegates, stay on the laptop instead of running as website turns on the cloud computer. Browser and `ensure_toolchain` stay on the cloud computer. `user_computer_shell` is only in the tool list when a local computer connector (`LOCAL_PROVIDERS`) is connected; if it is called without one, it runs on the cloud computer (`LOCAL_SHELL_FALLBACK_TO_CLOUD`) and says so. The prompt (`deep.shell_routing_hint`) follows the client. `fast_path` classifies install / npm / pip / terminal / "set up requirements" turns as `computer`.
- **Laptop shell asks first.** On the desktop app Terminal is always available, but every `exec` and `run_code` shows a native dialog (`apps/desktop/src-tauri/src/approval.rs`, rfd `AsyncMessageDialog`, so the web page can't answer it) with the command and folder: **Run**, **Don't run**, or on Mac **Allow until Lumio quits** (in memory only). Dialogs are shown one at a time; no answer in 120 s is a no. A no returns `{ok: false, need: "shell_approval", denied: true}` and nothing runs; the prompt tells the agent not to retry or work around it. The app sends `X-Lumio-Features: shell-approval`, and `desktop.agent.call_local` then waits `SHELL_APPROVAL_WAIT_S` (120 s) longer for `exec`/`run_code`, so a slow answer isn't mistaken for an offline app (which would move the command to the cloud computer). Older apps without the feature still answer `need: terminal_grant` when their Terminal switch is off. The old `terminal` setting in `grants.json` is still read but no longer gates anything.
- **Editing files on the computer.** `edit_file(path, old_string, new_string, replace_all)` (`computer_harness.edit_file`) reads the file with `read_file`, replaces the exact text (once, unless `replace_all`) and writes it back with `overwrite=true`. It writes nothing when the text is missing or repeated, or when the read was partial (clipped, a table summary, an office document's text; the returned `bytes` must match the text). It replaces deepagents' built-in `edit_file`, which edited the agent's scratch notepad and answered "File not found" for files on the user's Mac. `write_file` takes `overwrite` for replacing a whole file the user asked to change.
- **New folders on write.** `write_file`, `copy_file` and `move_file` on the laptop create missing parent folders. `grants::resolve_writable` walks up to the nearest folder that exists, canonicalizes it and checks it is inside a grant; the missing part may not contain `.` or `..`. A path whose nearest existing folder is outside every grant returns `need: folder_grant` and creates nothing.
- **Self-healing.** `cloud_exec` runs each command in bash with the toolchain PATH (`~/.local/bin`, `~/.npm-global/bin`, `~/.checkme/node/bin`). On exit 127 for a known tool it runs `toolchain.ensure_tools` once and retries once; an install failure or an unknown missing command comes back with a note, never a loop. `ensure_toolchain(tools)` (every agent) installs `web`/`python`/`deploy`/`dev` groups or single tools (node, pnpm, yarn, python3, pip, uv, git, gh, vercel, render, netlify, wrangler, firebase, tsc, jq, rg, ...) non-interactively: `sudo -n apt-get` else user space, idempotent (`command -v` first, markers in `~/.checkme/tools/`), cached in-process for 30 min, capped by `COMPUTER_INSTALL_TIMEOUT_S`.
- **Template.** `deploy/e2b/` builds an E2B template on top of `desktop` with the toolchain preinstalled; set `E2B_TEMPLATE` to its alias. Runtime install stays the fallback.

Boot and diagnostics:
- `/computer/status` returns `provider`, `state` (`stopped`/`booting`/`running`/`suspended`), `booting_for`, the stream URLs when running, and `error` (the last boot failure, e.g. "E2B: invalid API key", "E2B: quota exceeded") instead of failing silently. With no backend configured it says so.
- `/computer/boot` waits at most 90 s (504 with a clear message after that; a slow boot still finishes in the background). On E2B it returns as soon as the desktop and stream are up and starts the browser in the background.
- The rail only shows "Operating the computer" while a turn is running. It boots the desktop itself once the agent calls a computer tool in that turn, counts boot seconds, shows the real error, and never polls `/computer/screen` (PNG) on E2B.
- Every E2B lifecycle step logs an `e2b:` line (boot requested, create/connect, desktop ready, stream ready, failures), and startup logs the selected computer backend.
- `python scripts/e2b_smoke.py` (in `apps/api`, or in a Render shell where E2B_API_KEY is set) runs the production boot path against real E2B and kills the sandbox after; `--mock [--fail auth|quota|stream]` runs it offline.

### 7.4 Long turns, dropped clients and the computer loop

Why: mobile Safari fails a `fetch` with "Load failed" after about 60 s without a byte, while computer turns often run longer. The turn kept running and was stored, but the client never saw it.

- **Heartbeat stream (`POST /chat`).** The turn runs in its own task (`finish_turn`). If it ends within `HEARTBEAT_AFTER_S` (8 s) the route returns plain JSON with normal status codes. Otherwise it returns a `StreamingResponse` (`application/json`, `Cache-Control: no-store, no-transform`) that writes one space every `HEARTBEAT_EVERY_S` (10 s) and then the JSON body (leading whitespace is valid JSON). Errors after streaming start come back as `{detail, status_code, stream_error: true}` with HTTP 200. If the client goes away, the generator waits for the task in a shielded cancel scope so the DB session lives until the reply is stored: closing the panel or the tab never aborts the turn.
- **Resume by id.** `ProgressReporter.set_session` stores the session id next to the progress list; `GET /chat/progress/{id}` returns `session_id`. Progress is marked done only after the reply is stored.
- **Client recovery (`app/chat/page.tsx`).** A transport failure (`TypeError`, non-JSON 5xx, empty body) no longer shows the raw error. `recoverTurn` follows the progress id (up to 15 min), then loads the session until the last assistant message is no longer `in_progress`, and shows it as if the POST had returned. Only if that fails does it show a friendly "connection dropped" note. Real server errors still show their detail.
- **Background tasks.** Every agent (not only coding agents) gets `start_background_task(task, title)` in chat turns. It creates a root `kind=chat`, `role=worker` job (§10.1): same worker, heartbeats, requeue after restarts, JobTimeline in the chat. The worker brief says: plan with write_todos, cheap paths first, browser loop for interactive pages, per-page notes in files for large tasks, then synthesize.
- **Computer calls are bounded.** `call_daytona` wraps each tool in `tool_time_cap` (exec/run_code: own timeout + 90 s; files 300 s; browser 600 s, which allows the first Playwright install), then returns a ToolError telling the agent to observe. E2B file reads, writes and lists pass `request_timeout`, and screenshots are capped at 30 s. Every E2B SDK call runs in `asyncio.to_thread`.
- **Browser RPC.** Each command writes its own `/tmp/checkme_cmd_<token>.json` (it used to be one shared file, so parallel calls swapped commands), and the file is removed after curl. Commands are serialized per user, and the whole RPC is capped at timeout + 30 s. A command that provably never reached the daemon (upload failed, curl exit 7 or 26) is retried once after re-checking the daemon. Anything that may have run is not retried, so clicks never double.
- **Exact targets (daemon v12).** A snapshot tags each visible interactive element with `data-checkme-ref="eN"`, in-view elements first, up to 150. A ref resolves only to that attribute, then to an exact role and name, and never to fuzzy text. Fuzzy text once turned Google's "Search" box into the footer link "How Search works". A ref from an older page is rejected with "take a new browser_snapshot". A failed step returns `ok=false`, the error, the completed steps and a fresh snapshot, so the agent can keep its observe-act loop going.

### 7.5 Research crawl and browser tabs

**Research crawl (`app/agent/research.py`; tools `research_crawl`, `research_notes`, `browser_rank_links`).** This is for tasks that read many pages, such as research or building a wiki, without blowing up the context.
- **Seeds and dedupe.** Start from URLs or up to 5 `web_search` queries. URLs are deduped by canonical form: https, no `www.`, no fragment, tracking params stripped, sorted query, no trailing slash.
- **Fetching.** Pages are fetched over plain HTTP in parallel (`concurrency` 6, at most 2 per host, 30 s each). Private-network URLs are refused (`safe_http_url`).
- **Best-first.** Links are extracted from each page (honouring `<base>`, skipping assets) and scored against the goal. The score combines goal-term overlap in the anchor text and URL path, a bit of the parent page's relevance, and a penalty for login, legal or share areas. Links go into a priority queue.
- **Budgets and stop.** `max_pages` (≤300), `max_depth` (≤5), a time budget per call, the follow threshold, and an optional "enough relevant pages" condition.
- **Map step.** Every page becomes a note: an extractive summary of the sentences with the most goal terms (about 900 chars) and a relevance score. The tool returns the best notes, and `research_notes` re-ranks them for a narrower question. The model synthesizes from these notes (the reduce step).
- **Checkpoints.** State (frontier, seen, notes) is saved in Redis (`research:{user}:{crawl_id}`, 7-day TTL) after every batch. `crawl_id` plus `more_pages` resumes the crawl after a timeout, a restart or a new turn.
- **Browser fallback.** Thin JS shells, bot walls and failed fetches are listed under `needs_browser` for the computer tools. In the browser, `browser_rank_links(goal)` scores the current page's link refs, so the agent clicks the best ones or opens several in background tabs.
- **Long runs.** These belong in `start_background_task` (worker brief, §7.4), and the deliverable is written as linked markdown pages with sources.

**Semantic relevance (`app/agent/relevance.py`).** Link and page scores are hybrid, and the same `Scorer` serves the crawl queue and `browser_rank_links`.
- **Keyword prefilter.** The keyword score above is always computed. The top 80 candidates per page go on to embeddings, and zero-overlap links are kept, because those are what embeddings rescue (e.g. "semaphore" → "Synchronization Primitives").
- **Embeddings.** The app's configured provider (`app.llm.embed_texts`, OpenAI `text-embedding-3-small`, Redis-cached 7 days) embeds the goal and each link's "anchor | host path words". A link's score is `max(kw, (0.3·kw + 0.7·sem) · low-value penalty)`. Here `sem` mixes a within-page calibration (median link → 0, best → 1) with an absolute cosine scale (0.15 → 0, 0.55 → 1). Page scores are `0.4·kw + 0.6·abs-cosine(goal, title+text)`.
- **LLM rerank.** With `rerank="llm"`, one batched cheap `chat_complete` JSON call rescores the top 20 links.
- **Fallback.** With no `OPENAI_API_KEY`, `rerank="keywords"`, or three provider errors, scoring stays keyword-only and the crawl never fails on scoring. The digest and `browser_rank_links` report `scoring`.
- **Anchors.** Duplicate links to one canonical URL merge their anchors ("synchronize / Synchronization Primitives").

**Contradictions (`app/agent/contradictions.py`).** The digest carries `conflicts: [{about, kind, claims:[{value, url, quote}]}]`.
- **Heuristic pass (always on).** Extracts `<subject words> <number><unit>` claims from each note (scales thousand/million/lakh/crore, units, years). It flags the same subject (≥2 shared words) and unit when values differ by more than 5% on different pages.
- **LLM pass (when a chat provider is configured).** Covers the best 12 notes and catches non-numeric conflicts. It is kept only when it cites ≥2 URLs that are really in the notes.
- **Synthesis.** The tool's `next` and the worker brief tell the agent to state conflicts with both sources instead of silently picking one.

**Research memory (`app/agent/research_store.py`; tables `research_pages`, `research_summaries`; tools `research_memory_search`, `research_save_summary`).**
- **What is stored.** `research_pages` holds one row per `(user_id, canonical_url)` (unique, upserted). Each row has the url, title, clipped text (12k), note, the extracted links, the goal, the embedding (`Vector(DIMS)`, NULL when the provider's dimension differs) and `fetched_at`. `research_summaries` holds a crawl or job's conclusion with sources, its embedding and `job_id`.
- **Reuse.** Before fetching a batch, the crawl asks for rows of this user fetched within `max_age_hours` (default 72; 0 = always refetch). Fresh rows are used as the page, including their stored links, so deeper crawling works without a fetch. Notes say `from_memory` and `fetched_at`, and the digest says `reused_from_memory`. Newly fetched pages are upserted after each batch.
- **Summaries.** A finished crawl saves a summary automatically. Agents can save their own conclusion with `research_save_summary`.
- **Search.** `research_memory_search(query)` uses pgvector cosine when a query embedding is available, else keyword `ILIKE`. It covers both tables.
- **Isolation.** Every query filters `user_id`, and rows cascade-delete with the user. Memory is used only for real user ids (UUID). Store errors are logged and the crawl just fetches.
- **Tables.** They are created by `Base.metadata.create_all` in `_migrate`.

**Tabs (daemon v13).**
- **Tracking.** The daemon keeps `t1, t2, …` for the pages of its one persistent context, up to 12. Pages opened by `target=_blank` or `window.open` are registered automatically.
- **Tools.** `browser_tabs`, `browser_new_tab(url, background)`, `browser_switch_tab(tab)` and `browser_close_tab(tab)`. `browser_navigate`, `browser_snapshot`, `browser_act` and `computer_observe` accept `tab=` to work on a tab without switching the screen.
- **Per-tab state.** Each tab keeps its own refs. The active tab is the one brought to the front and shown on the live screen (and in `/screen`).
- **Concurrency.** Commands are serialized by the daemon lock (Playwright sync), so concurrent work across tabs interleaves per command. Truly parallel page reading belongs on the HTTP crawl path.
- **Last tab.** The last tab is cleared instead of closed.

### 7.3 Web search (`app/agent/web_tools.py`)

`web_search(query)` runs stages in `SEARCH_ORDER` (default `paid,browser,free`) and returns `{query, results:[{title,url,snippet}], source, fallback_from?, took_s}` from the first that has results, or `{results: [], error, tried, order, search_api_configured, setup?, configure_one_of?}`. It never invents results.

1. **paid** (first, only when keyed): `TAVILY_API_KEY`, `BRAVE_SEARCH_API_KEY`, `SERPER_API_KEY`, `EXA_API_KEY`, in that order (Tavily first), within `SEARCH_PAID_TIMEOUT_S` (20 s). Tavily is asked for each result's page text (`include_raw_content`, `TAVILY_RAW_CONTENT=1`); the text is cached in memory for 15 minutes so `web_fetch` on a result answers instantly without touching the site (§7.6).
2. **browser**: when a cloud computer is connected, `browser_search` runs the query in its real browser (Bing, DuckDuckGo, Google; background tab; results read from the DOM; CAPTCHA/verification/error pages are reported, never bypassed). Budget `SEARCH_BROWSER_TIMEOUT_S` (45 s) when the computer is running. If it is stopped, `SEARCH_BROWSER_BOOT=auto` skips the stage when a paid key is left (a cold boot is too slow for a search) and otherwise boots it within `SEARCH_BROWSER_COLD_TIMEOUT_S` (120 s); `always` / `never` force it.
3. **free** (keyless, server-side, last): Brave HTML (`search.brave.com`, over HTTP/2), DuckDuckGo html/lite (HTTP 202 "anomaly" pages are a bot check, not "0 results"), Wikipedia (hits must share a word with the query; marked with a `note`). Each engine gets `SEARCH_PROVIDER_TIMEOUT_S` (8 s); all together `SEARCH_FREE_TIMEOUT_S` (15 s).

`SEARCH_ORDER` also accepts single provider names (e.g. `tavily,browser,free` or `brave,browser,tavily`). With no paid key, failures carry `setup` naming the env vars to set. Each HTTP request has a 10 s timeout and one retry on timeouts, connection errors and 5xx. `web_fetch` returns `{ok: false, error}` instead of raising; on the computer, thin/JS/blocked pages load in the real browser (consent prompts dismissed, wait for content) instead of painting static HTML.

### 7.6 Resilient browsing (`block_detect.py`, `browsing.py`, `computer_daemon.py`)

Full design, providers and costs: [BROWSING.md](BROWSING.md).

- **One detector.** `app/connectors/block_detect.py` (stdlib only; also uploaded next to the daemon as `/tmp/checkme_block_detect.py`) classifies a response as `captcha` (needs a person), `challenge` (passive JS check), `denied` (Akamai "Access Denied", 401/403/451), `rate_limited` (429) or `empty_shell`, with the vendor (Cloudflare, Akamai, PerimeterX, DataDome, Imperva, AWS WAF, Kasada, Google /sorry...). Text markers count only on short pages, HTML markers only on error statuses or short pages. `computer_daemon.bot_wall` / `annotate_page`, `web_fetch.needs_real_browser`, `research.needs_browser` and the ladder all use it. Only `captcha` sets `handoff=true`.
- **Human-like computer browser.** The daemon (VERSION 21) runs every Playwright call on one dedicated thread (the sync API breaks when the per-request HTTP threads call it, which made every command after the first fail) and launches Chromium without `--enable-automation`, with its own user agent (UA, `sec-ch-ua` and `navigator.platform` agree), HTTP/2 + QUIC on (`BROWSER_HTTP2`), the user's locale and timezone (`BROWSER_LOCALE`, profile timezone or `BROWSER_TIMEZONE`), the normal window, optional `BROWSER_CHANNEL=chrome` and optional `BROWSER_PROXY_URL`. A passive challenge gets up to `BROWSER_CHALLENGE_WAIT_S` (15 s) with small mouse moves to clear. Settings reach the daemon in `/tmp/checkme_browser_config.json` (read once, deleted); `/health` reports their hash and `daemon_current` restarts a daemon whose settings changed. CAPTCHAs are never solved or clicked automatically.
- **Escalation ladder** (`browsing.fetch_with_ladder`, per-step `BROWSE_STEP_TIMEOUT_S` 20 s, hosted browser `BROWSE_REMOTE_TIMEOUT_S` 60 s, total `BROWSE_TOTAL_TIMEOUT_S` 60 s): `cache` (Tavily text) → `server` (short header set, then a full Chrome header set; HTTP/2) → `proxy` → `tavily` (Tavily Extract) → `remote` (Steel scrape on the server, or a Browserbase session driven over CDP by the computer) → `alternates` (AMP / mobile version) → `reader` (`BROWSE_READER_URL`, r.jina.ai) → `archive` (Internet Archive, labelled with its date). Unconfigured steps are skipped silently. Paths: `web_fetch` / `web_read` = server-side `LADDER_QUICK`, never a cold computer (§7.7); `browser_navigate` on the computer = real browser first, then the ladder without `server` (painted with `load_html`, `read_only=true`, `live_site_blocked`); `research_crawl` = `cache, server, proxy, tavily` within 30 s. All failed: `{ok:false, blocked:true, blocked_source, attempts, hint}` and the prompt tells the agent to name the site and use equivalent sources.
- **Persistent profile.** `browser_profiles` (user_id PK, Fernet-encrypted cookies, ≤ 256 KB): exported at most every 5 minutes after successful navigations, imported when a new daemon starts. Per user only; `BROWSER_PROFILE_PERSIST=0` disables it.

### 7.7 Fast answers (`app/agent/fast_path.py`)

Most questions (news, prices, facts, "what happened") need a web search and a few pages, not the computer. Each chat turn is classified before any model call by `classify_turn(query, has_uploads, confirmations, coding_agent)` (generic regexes over the first paragraph, no topic-specific rules):

| Kind | When | What changes |
| --- | --- | --- |
| `direct` | greetings, thanks, rewrite / translate / summarise this, poems | No hint; the model usually answers in one call |
| `quick_web` | a question or recency word (latest, news, today, price, who won…) and none of the below | Instant status "Looking this up on the web"; no "Recalling" line; the prompt gets a FAST ANSWER hint: one `web_search` (with `recency`), answer from its inline page text, at most one `web_read` of ≤ 3 pages, no browser / computer / `research_crawl` / todos / background job unless the task needs a login or clicking |
| `computer` | login, cart, checkout, buy, book, form, dashboard, click, quote, "open the site", or pending confirmations | Normal agent; the computer is used as before |
| `deep` | report / in-depth / crawl / repo / implement, uploads, coding agents | Normal agent |

The hint is skipped when a skill matched or a job is resuming; `FAST_PATH_ENABLED=0` turns classification off (teammate runs and jobs never use it).

- **The computer starts lazily.** `web_fetch` no longer renders on the computer. It reads server-side with `LADDER_QUICK` (`cache, server, proxy, tavily, alternates, reader`; `WEB_FETCH_QUICK_TOTAL_S` 12 s, `WEB_FETCH_QUICK_STEP_S` 6 s). Only when every step is blocked does it use the computer, and only if it is already running (`WEB_FETCH_BROWSER_FALLBACK=warm`; `always` / `never`). Otherwise it returns a hint to call `browser_navigate` if the page is essential. `WEB_FETCH_ON_SCREEN=1` restores the old "show every page on the computer" behaviour. Root cause of the slow news turn on 2026-10-29: every `web_fetch` rendered on E2B and reinstalled the daemon (E2B file uploads returning 500, 30 s waits), about 36 s per page, run one after another.
- **`web_read(urls)`** reads up to `WEB_READ_MAX_PAGES` (5, hard cap 8) pages in parallel with `asyncio.gather`, each within `WEB_READ_PAGE_TIMEOUT_S` (10 s), 6000 chars per page; it returns `{pages, took_s, skipped?, hint?}` and never touches the computer.
- **Recency-aware Tavily.** `web_search(query, recency="auto")` picks `time_range` (`day`/`week`/`month`/`year`) from the query and `topic: "news"` for news, asks for `include_answer` (`TAVILY_INCLUDE_ANSWER`) and raw content, and times out after `TAVILY_SEARCH_TIMEOUT_S` (10 s). If a dated search returns nothing it retries once without the date. The top `SEARCH_INLINE_PAGES` (3) results carry `text` (`SEARCH_INLINE_CHARS` 2500) and `published`, so most answers need no page reads at all.
- **Search cache.** Identical searches (query, count, recency, news, providers) are served from memory for `SEARCH_CACHE_TTL_S` (120 s), marked `cached: true`.
- **Streaming draft.** With `STREAM_TOKENS=1` the model streams. `ProgressCallback.on_llm_new_token` writes the text so far to Redis `<progress key>:draft` (every 0.25 s, ≤ 20000 chars). A step that ends in tool calls clears it (narration, not the reply). `GET /chat/progress/{id}` returns `draft`. The web client polls every 700 ms (first poll after 300 ms) and `Thinking` shows the draft above the status line. This is the same React page on desktop and mobile. `web_fetch` / `web_read` no longer open the live screen.
- **Setup in parallel.** Skill routing (embeddings plus the confirm call) runs concurrently with `load_memory`.
- **Timing logs.** `TurnTimer` + `TimingCallback` log one `turn timing {json}` line per turn: `kind`, `reason`, stage ms (`setup`, `build`, `agent`), per-tool ms, `first_status_ms`, `first_token_ms`, `llm_calls`, `llm_ms`, `computer_used`. The chat result carries the same dict as `timing`.
- **Bench.** `apps/api/scripts/bench_fast_answers.py` replays the recorded latencies. Before: about 182 s for the slow news turn. After, with mocks: status at 0 s, search done at about 5.5 s, first token at about 7.7 s, answer done at about 9.4 s; a parallel 3-page read including a blocked page takes about 1.3 s.

### 7.8 Fast browser (`app/agent/fast_browser.py`, `computer_daemon.py`, `daytona_box.py`)

User-facing summary and switches: [BROWSING.md](BROWSING.md#fast-browser). Every path is behind its own setting and returns to the existing `browser_snapshot` / `browser_act` / `computer_act` loop on any error.

- **Daemon (VERSION 21).** Snapshot nodes carry stable attributes (`id`, `name_attr`, `placeholder`, `aria_label`, `testid`, `label`, `autocomplete`, `download`; a password field's value is never used as its name). `descriptor(node)` is the ref-free target; `locate_target(page, target)` tries test id → non-generated id → name → aria-label → label → placeholder → role+name → href → text in every frame and takes the first unique match (else the first match, marked `*`). `_act_page(page, actions, verify)` returns `trace` (`{i, kind, target, secret, how}`) and `timing` (`steps[{kind, act_ms, wait_ms}]`, `total_ms`); with `verify` (command `replay`) steps use stored targets and `_verify_step` checks typed values (secret fields: non-empty only), a miss returns `mismatch: true`. `wait_ready` (DOMContentLoaded on URL change + `_QUIET_JS` MutationObserver quiet) and `_READY_JS` (text ≥ 180 or a visible form field) replace fixed sleeps when `smart_waits`. `fetch_download` / `_fetch_file` use `context.request` (session cookies); `filename_from_headers`; HTML replies are refused so the caller falls back to clicking. `rec_start` / `rec_drain` / `rec_stop`: `expose_binding("__checkmeRecord")` + init script `_REC_JS`; secret fields send no value.
- **RPC (`daytona_box`).** `_READY[(user, sandbox_id, VERSION, config hash)]` with TTL `BROWSER_READY_TTL_S` skips the import probe and health curl; `forget_daemon_ready` on any ensure failure, undelivered command or transport error. `inline_rpc_command` (`printf %s <base64> | base64 -d | curl --data-binary @-`, ≤ 96 000 base64 chars) replaces the payload upload; larger payloads still use a file. `_browser_rpc` logs `browser.timing`. Internal tools (not in the catalog, called with `RuntimeConnector` / `ctx.call_impl`): `browser_warm` (`only_if_running`), `browser_replay`, `browser_download`, `browser_rec` (`only_if_running` never starts a browser). A successful step on a secret field schedules `browser_profile.save_soon` + `_save_profile` 4 s later.
- **Agent tools (`harness_extra`).** `browser_navigate` / `browser_snapshot` / `browser_act` / `browser_new_tab` output passes through `fast_browser.for_model` (drops `trace`, `timing`→`took_ms`; with `BROWSER_COMPACT_SNAPSHOT` drops `elements`, `viewport`, screenshot fields when `tree` exists; internal callers such as research still get the raw result). New tools, each only when its flag is on: `browser_task(goal, url, values, max_steps, allow_final_action)`, `browser_replay(name, url, skill_id, values)`, `browser_download(url, ref, filename)`. The system prompt adds `fast_browser.prompt_hint()`; `run_deep_agent` calls `fast_browser.prewarm(ctx)` for `computer` turns (once per user per 120 s, background, never in tests with `call_impl`).
- **`browser_task`.** (1) `STORE.candidates(user, host)` + `pick_trace` (exact name, else Jaccard ≥ 0.6 over goal words; traces failing more than successes + 2 are skipped) → `replay` (navigate steps via `browser_navigate`, others in one daemon `replay` per segment; downloads published) → `STORE.mark`. (2) Otherwise the loop: `plan_step` (`chat_complete(model=BROWSER_FAST_MODEL, json_object)`, 45 s) on `page_brief` (URL, title, alerts, 3000 chars text, 7000 chars tree, scrubbed) → `parse_plan` (allowed kinds, ≤ 12 actions) → `final_click` guard → `_run_batch` (`fill_values` substitutes `{{name}}`; a missing value returns `need_user`) → `trace_steps` (targets, params for placeholders, secret fields and anything equal to a caller value). Two failed rounds escalate to `BROWSER_ESCALATE_MODEL`, two more return `fallback`. `done` saves the trace (`_save`). Never raises except `TurnCancelled` (Stop).
- **`browser_traces`** (`BrowserTrace`): `user_id`, `host`, `name`, `goal`, `start_url`, `source` (`task` / `teach`), `skill_id`, `steps` JSONB, `params` JSONB (`{name, secret}`), `uses`, `successes`, `failures`; index `(user_id, host)`. Created by `create_all`; no secret values are ever stored.
- **Teach.** `recorder._dom_tick` starts the DOM recorder once the sandbox is live (≤ 6 attempts; only if the page browser runs) and drains it every tick; `stop()` returns `dom_events`. `service._finalize` → `fast_browser.save_teach_trace` (`dom_events_to_steps`: last edit per field, secret fields → params, address-bar navigations → `navigate`) and appends the `browser_replay(skill_id=…)` line to the instruction after the write-up.
- **Tests.** `tests/test_fast_browser.py` (targets, verification, waits, recorder, ready cache, inline RPC, timing logs without values, placeholders, trace masking, replay, escalation, fallback, final-action guard, Stop, downloads, flags, teach trace, model override); `tests/test_computer_turns.py` covers both RPC transports.
- **Not verified on E2B:** `expose_binding` in the desktop Chromium, `context.request` downloads on real sites, quiet waits on heavy SPAs, and the planner model's quality on real pages. Inline RPC puts the base64 payload (which can include a typed value) in the curl command line inside the user's own single-tenant sandbox for the life of that command; the file transport had it on disk for the same time.

### 7.9 Stop, Continue and interrupt-and-redirect (`app/agent/cancel.py`)

Why: on mobile a long turn blocked the composer with no way to stop it.

- **Registry.** Each chat turn registers a `Run` (key = `request_id`; user, session, agent, progress id, its asyncio task); each running job registers `job:<id>` in the worker. `cancel.current` (a context var) holds the run for the code running inside it.
- **Two ways to stop.** `Run.cancel()` sets a cooperative flag and calls `task.cancel()`. The flag is checked between steps: `call_user_tool` and `run_computer` call `cancel.check()`, and `cancel.callback()` (added to the agent's callbacks) raises `TurnCancelled` at the next model or tool start. `run_deep_agent` turns any error after a stop into `TurnCancelled` instead of a "could not finish" reply. A cloud shell command in flight is tagged (`bash -c … checkme-run-<tag>`) and its process tree is killed on the computer (`toolchain.kill_script`); the sandbox is never killed or paused.
- **`POST /chat/cancel`** `{request_id | progress_id | session_id, agent_id?}` (alias `POST /chat/turns/{request_id}/cancel`). It stops the matching live turns, cancels the chat's live root jobs and their trees (`jobs.stop_chat_jobs` → `cancel_tree`, which clears pending approvals), and waits up to 6 s for the marker. The stopped turn replaces its working message with the partial reply (streamed draft, or the steps done) plus "⏹ Stopped…", with meta `stopped`, `can_continue`, `steps`, `pending_confirms: []`. If nothing runs in this process, a Redis flag `cancel:<user>:<ref>` (10 min) is set, which `cancel.watch` in the owning process polls every 2 s. If the message is still `in_progress` after that (its process died), the endpoint marks it stopped itself, so a chat never stays on "working".
- **Jobs.** `POST /jobs/{id}/cancel` now also stops the running step at once. The worker runs each job in an inner task with `_watch_cancel` (polls the status every 3 s, which also covers cancels from other processes). `run_job` treats a cancel as `cancelled`, never `failed`.
- **Continue.** `POST /chat` with `resume_request_id` (the stopped message's `request_id`) starts a fresh turn whose prompt has the stopped request, its steps and partial reply ("do not redo finished work"). The session's task and skill state is loaded as for any turn.
- **Interrupt and redirect.** A new message in a chat whose turn is still running stops that turn (`mode: "interrupt"`, the default; `CHAT_INTERRUPT_ON_NEW_MESSAGE=1`) and the new turn gets what was already done plus the new message. `mode: "queue"` (or the flag off) waits for the running turn instead (up to 15 min). Coding-agent jobs keep their existing follow-up behaviour (the follow-up is picked up at the next step).
- **WhatsApp.** `stop`, `/stop`, `/cancel`, `stop it` cancel the routed agent's running job tree and any live turn in that thread, post "⏹ Stopped" to the thread and reply there. `continue` after a stop starts a job with the stopped job's request as context.
- **Web (`app/chat/page.tsx`, `Thinking.tsx`).** The composer stays enabled while a turn runs. With an empty box the Send button becomes Stop; the status row has its own Stop button. Typing and sending redirects (the old request is aborted on the client, the server interrupts it). Stop aborts the fetch, calls `/api/chat/cancel` and reloads the chat. The last stopped or failed reply shows Continue and Retry. If no status line or draft arrives for 2 min, the status row says so and points at Stop or redirect. A dropped connection ends in a reply with Continue/Retry, not a stuck spinner.

## 8. Inbox pipeline

```mermaid
flowchart TD
  Worker["worker every 8s"] --> List["list_messages limit 40 + cc:me merge"]
  List --> Upsert["upsert inbox_items by message_id (to, cc, role)"]
  Upsert --> Trim["_trim_pending newest 40"]
  Trim --> Drop["overflow: status=discarded, seen=true"]
  Trim --> Class["classify_pending max 6, sem 3"]
  Class --> Thread["get_thread thread_id + message_id"]
  Thread --> LLM["JSON classification, summary, key_points, draft"]
```

Constants (`inbox/service.py`): `KEEP_PENDING=40`, `MAX_CLASSIFY=6`, classes `reply | respond | discard`.

`list_messages` (Gmail INBOX / Outlook inbox, no `page_token`) merges a second query (`cc:me` / Graph `cc:{mailbox}`) via `merge_message_lists` so CC hits are not truncated off the folder page. `_summary` sets `recipient_role` with `connector_core.mail_tools.recipient_role(my_email, to, cc)`: listed on To → `to`; listed on Cc only → `cc`; in inbox but listed on neither → `bcc`.

`_classify_one` always prefers `get_thread`. If that fails, `get_message` then retry thread with the returned `thread_id`. Prompt includes to/cc/`recipient_role` and up to 40 messages (bodies clipped, JSON clipped to 30k). Do not discard only because the user is not primary To.

Serialize and `_alert` include `to`, `cc`, `recipient_role`, and `connector_slug` (so the UI can fetch the full thread). `send_reply` parses address lists and calls connector `reply` with `cc`, `bcc`, `reply_all`.

Staff `today_briefing` lists unread (limit 20) with role fields and a **CC’d to you** section. `ask_inbox` cites `recipient_role`.

Batch mailbox actions call connector `empty_folder` per mail runtime (`spam|drafts|trash`).

SSE payload: `{ count, pending, items, inbox, connected }`. Web `readBadge` must keep `inbox` (otherwise the bell updates and the list does not).

## 9. Files and previews

`storage.py`: S3-compatible storage (R2 on Render, MinIO locally), or disk with `FILE_STORAGE=disk`, which only a rollback needs. Keys `{user_id}/{uuid}/{filename}`.

Upload returns `{ key, filename, download_url, preview_url, previewable, extracted_text? }`. Chat user bubble and inbox chips show these. Send paths pass keys; `invoke_named` reads bytes only at send time.

`GET /files?t=` validates a signed token (1h). `render=1` on PDF → PNG via pypdfium2, max 12 pages. `AttachmentWidget` uses that PNG and CSS pan/zoom so Safari does not iframe-fail.

## 10. Scheduler

`tasks/scheduler.py`: every 20s, up to 6 due `active` rows → `running` → `execute_task` (deep agent, `auto_confirm=True`, **as the task’s workspace agent**) → store `last_result` / `last_error`, bump `run_count`, set next run or `done`. The run’s chat session is filed under that agent (`ChatSession.agent_id`), and the agent’s persona, memory, and connector limits apply. `auto_confirm=True` still skips ordinary confirmations, but **git writes never auto-confirm** (the `git_write_gate` in `call_user_tool` and `push_branch` always create a card, with a 3-day token in unattended runs). When a run ends with cards pending, `hold_for_approval` parks it as a `kind=scheduled` job in `waiting_approval` (§10.1); the run's chat message carries `meta.job`, so the user approves on the timeline and the worker resumes the run with that confirmation.

Chat `schedule_task(prompt, agent_name?)` can hand the routine to another named agent (e.g. "every morning have Coder check CI"); it parses natural time in `tasks/parse.py` (IST) and stores the speaking agent on the row. Creating a calendar event at a clock time is **not** a scheduled task; that is `create_event` immediately. The Tasks page can filter by agent and the create sheet picks an agent (default: the last agent you chatted with, otherwise Chief).

### 10.1 Background jobs

Package `app/jobs/` (`service.py` transitions, `runner.py` one turn, `worker.py` loop, `routes.py`). The worker is started in the API lifespan next to the scheduler, in the same process.

**Why.** A plan → build → test → push run takes longer than one chat request (the proxy gives up after about 5 minutes). A job runs the same `run_deep_agent` outside the request and streams a timeline instead.

**Follow-ups.** Before starting a new job, `POST /chat` looks up the latest root job in the session (`jobs.latest_chat_job`). `coding.continues_job` decides: a job waiting for an answer takes any reply; a different named repo or a question starts fresh / stays inline; otherwise "also …", "merge it", "fix the tests" etc. continue it. `_continue_job` calls `service.followup`: a running job queues it in `meta.followups` (picked up after the current turn), a finished one is requeued with "same repo, same branch". The reply carries `meta.job` + `meta.job_after` (a fresh timeline after the events already shown) or `meta.job_ref` when the live timeline is already on screen.

**Questions.** `ask_user` (chat or a root job) and the automatic "Merge it?" end a turn as `waiting_input` with `meta.question {question, options, waiting_for?, pr?}` and a `question` event; the chat message gets `meta.choices`. `POST /jobs/{id}/answer` (or typing a reply) requeues it; "Yes, merge it" turns into `check_merge` → `merge_pull_request` (card). Child jobs never ask.

**Start.** A coding agent's chat turn becomes a job in two ways: `POST /chat` short-circuits when `looks_like_coding_task(text)` (a repo / PR / branch reference plus a change verb; questions stay inline) and replies at once with `meta.job`; or the model calls `start_coding_job(task, title)` (chat only, never inside a job). Both create a root `kind=chat` job in the current chat session.

**Worker.** Every 3s (or when woken after approve / enqueue): claim queued jobs with `FOR UPDATE SKIP LOCKED`, oldest first, up to **3 running jobs per user** and at most 4 overall. Jobs that use the computer take turns on it: `jobs/computer_lock.py` takes a per-user lock at a job's first computer call and holds it until that job's turn ends, so connector-only jobs run alongside it. The lock is per process, and chat turns don't take it. A running job writes `heartbeat_at` every 60s and on every event; jobs with a heartbeat older than 5 minutes (process died, redeploy) are requeued, and failed after 3 attempts.

**One turn** (`run_job`): role brief + task on the first run, otherwise `meta.next_query`; history is the job's own last 16 turns; `confirmations` are replayed through the normal `run_deep_agent` path. `JobProgress` is the progress reporter: status lines become `step` events (`write_todos` → `plan`), and `git_tools` adds `test` / `diff` / `pr` events through `progress.record`. Outcome (`apply_outcome`):

- approval cards pending → `waiting_approval` + one `approval` event per card (tokens signed with a 3-day TTL inside jobs). `POST /jobs/{id}/approve` validates the token is one of the job's pending cards, puts its payload in `meta.confirmations` and requeues; `decline` requeues with "do not retry, wrap up".
- delegated children (§10.2) → `waiting_children`; when every child is terminal the parent is requeued with their results.
- otherwise → `done` with `result`. A root job posts its result to the chat session as an assistant message (`meta.job`, `job_result`) and marks the agent unread; failures post a short failure note.

**Web.** `components/JobTimeline.tsx` renders under the assistant message that has `meta.job`: polls `/api/jobs/{id}/events?after=` every 2.5s (6s while waiting for approval), shows status chips per job in the tree, the latest plan as a checklist, steps, collapsible diff / test output and check tables, PR links, Approve / Decline on pending approval events and option buttons on an open question (`waiting_input`); Cancel cancels the tree. When it sees the job finish it reloads the session so the final reply appears.

### 10.2 Delegation (planner → coder → reviewer)

Inside a job (never in chat) the agent gets `delegate(role, task, agent_name?, title?)`: it creates a child `kind=delegate` job under the current one (same chat session and root), up to `MAX_CHILDREN=4` per turn and **depth ≤ 3** (the tool is not offered at depth 3; `new_job` refuses deeper). The parent goes to `waiting_children` and is requeued with the children's results when all are finished (§10.1). Chat-started coding jobs start as a **planner**: plan (write_todos) → delegate a coder (branch `agent/<name>`, opens the PR through `push_branch`, which waits for approval) → delegate a reviewer (`get_pull_request`, `review_pull_request` with inline comments; never pushes or merges) → optionally one fix round → finish with the PR and ask "Merge it?". Only after an explicit yes does the planner run `check_merge` and `merge_pull_request`, which still creates the user's approval card. Only the root job posts its final reply to the chat. Group chats keep the inline `ask_teammate`.

## 11. Memory

Memory belongs to the **user**. All of a user's agents read the same memory, and it never crosses to another user: every
query filters on `user_id`. The design is in [MEMORY.md](MEMORY.md).

| Level | Holds | Read by | Stored |
| --- | --- | --- | --- |
| User (`scope = 'user'`, the default) | facts, preferences, people, work, meeting notes | all of the user's agents, and meetings | `memory_passages` on the user's default agent, so deleting another agent keeps it |
| Agent only (`scope = 'agent'`) | what the user said is just for one agent, or how that agent should work | that agent | `memory_passages` on that agent, deleted with it |

**"Remember that…"** (`remember_for_me`, `remember`, `save_memory`) saves one row per fact through
`memory_engine/standing.py` `keep`, marked `pinned`: it is in every prompt, light turns included, newest first up to
`PINNED_CHARS`; anything past that is still found by search. What I know lists it with every other user-level fact. One
small model call finds saved facts the new one contradicts. They are kept as history (`superseded`), and a part that
still holds is saved again in the fact's own words. `only_this_agent=true`, when the user says "just for you", saves an
agent-only note instead.

**Levels don't mix.** An agent's own note never replaces a user-level fact, nor the other way round (`_same_claim`,
`remember`). A turn that saved an agent-only note is marked `remember_agent_only` in its `used_tools`. That turn is not
extracted, not kept as an episode, and not found by other agents looking back at earlier chats. The
later turn that repeats the note (the agent is asked about it) is kept back the same way: `standing.gives_away` compares
the turn's words with that agent's private notes, forgotten ones included. It is a word check, so a paraphrase that
shares almost no words can still get through; when unsure it keeps the turn private.

**Notes that are still blocks** (`memory_blocks`): `voice`, `prefs` and the inbox voices are one copy per user, on the
default agent. `coding` is per agent. What I know edits the user's own under "How I like answers".

**What I know** (`/memory`, `memory_engine/routes.py` and `know.py`): `GET /memory/facts?section=about|meetings|agent`,
`POST /memory/facts/{id}/level` (one agent, or all), `GET|PUT /memory/style`, `GET /memory/download` (Markdown) and
`POST /memory/reset` (`{"confirm": "RESET"}`). A meeting's notes are found by the `memory_id` in `meetings.notes`. A person's
card and the meeting prep use shared facts only, because every agent reads them.

**Old notes.** `learned`, `people` and `work` were free-text blocks. At each start `db._notes_to_facts` turns every line
into a pinned fact (the nightly pass adds the embeddings) and moves the note to `<label>_old`, a safety copy no prompt reads. It is safe to run again. Forgetting
or removing a fact also removes its line there.

**Recall** (`load_memory`): the blocks, the pinned facts, the 8 other facts closest to the question, earlier chats with
any agent when the question looks back (`_search_history`), people, episodes and documents, then Memoryx if chosen (`memory_engine/memoryx.py`, which also keeps Memoryx's copy in step: `memory_sync`, `memory_erasures`).

**Meetings** read the user-level facts too (`standing.user_facts`), which include earlier meetings' notes.

**Letta** (optional, `LETTA_BASE_URL`): each workspace agent has its own Letta agent, and Chief reuses the legacy
`users.letta_agent_id`. Postgres is the master copy; Letta gets a copy of what is written.

**Deleting an agent.** Custom agents can be deleted; Chief cannot. Delete removes that agent's own notes, blocks,
scheduled tasks and automations. User-level memory stays. The remote Letta agent is deleted when its id is not Chief's
shared id; a Letta outage does not block the local delete. Chat sessions stay with the old `agent_id`.

## 12. Frontend behavior that matches the API

| UI | Implementation |
| --- | --- |
| Bell | `subscribeInbox` EventSource `/api/inbox/events`; `onerror` → `inboxBadge()` 3s; click `markInboxSeen` |
| Inbox refresh | `GET /api/inbox?live=1`; listen `inbox-live` only if `detail.inbox` is an array |
| Inbox send copy | Cc / Bcc inputs + Reply all; `POST /send` with parsed address lists |
| Bell CC label | `recipient_role` `cc`/`bcc` → Cc / Bcc tag on the notify row |
| See full email | `EmailThread.tsx` — inbox uses `item_id`; chat uses `mailRefsFromMeta(meta)` |
| Confirm | `pending_confirms[]` with `token`; POST chat `{ confirmations: [{ token }] }` |
| Attach | `uploadFiles` then state update (**await outside setState** — Next build requirement) |
| Chat meta | Assistant bubble stores whole POST body (`used_tools`, `attachments`, `mail_threads`) |
| Tasks | Filter by agent; create sheet sends `agent_id` (last chat agent, else Chief) |
| Live status | `send()` makes a `progress_id`, polls `GET /api/chat/progress/{id}` (through `[...path]`) until the POST returns; `Thinking` renders the latest step + trail |
| Agent focus card | Empty chat of a custom agent with no `focus` → `FocusOnboarding` (A–D). Pick → `updateAgent(id, {focus})` then `send(answer)`; × saves `checkme.focusCard.dismissed.<id>` |
| Sidebar refresh | Chat response `workspace_changed` → `announceWorkspaceChanged()` → `AgentsNav` listens for `checkme:workspace-changed` and calls `loadWorkspace()` |

### Instant turns

Small talk ("hi", "thanks", "ok", "bye", `fast_path.is_small_talk`) with no uploads, approvals or group is answered
in `app/chat/quick.py` without an agent run: no connectors, computer, memory, skills or model call, and in
milliseconds. It never interrupts a turn that is running in the chat; the reply says that task is still running. If
the chat's last turn was stopped, the reply names it and offers **Continue**. Typing "continue", "go on",
"resume" or similar right after a stopped turn resumes it exactly like the Continue button (`resume_prompt` with
the stopped turn's request, steps and partial reply).

### Stop flags across processes

Stop finds the turn in its own process, or sets a Redis flag (`cancel:{user}:{ref}`) that the owning process's
watcher sees. The flag holds the time Stop was pressed, to the microsecond. A turn honours a chat-wide flag only if it
was set after the turn started, and a new turn clears the chat's flag when it starts. Before this, a Stop with no
running turn left a chat-wide flag that stopped every new message in the chat for 10 minutes.

### Turn status

Every client (web app, desktop app, a second tab) learns that a turn ended from `GET /api/chat/progress/{id}`.
`done` is true when the live feed has its "Done" line, or when the stored reply for that progress id is no longer
`in_progress` (`status`: `running`, `done`, `finished` or `stopped`). The feed lives in Redis per turn and is written by
the process that ran the turn; the stored reply is shared, so a turn stopped from another device or process still
ends everywhere. Every stop path ends the feed, including the clean-up of a dead turn. A stored turn that is still
`in_progress` after 15 minutes with no feed line (its process is gone; a live turn's own no-progress limit stops it
much sooner) is marked stopped. The chat page re-reads the open chat when its window comes back into view and every
15 s while visible, and follows a turn that another device started.

### Turn usage

`app/agent/usage.py` adds up the tokens of every model call in a chat turn: LangChain calls through
`TimingCallback.on_llm_end`, and direct OpenAI calls (fast browser loop, routing, finish check, embeddings) in
`app/llm.py`. Nested runs add to the outer turn. The reply carries
`usage {input, output, cached, cost_usd, unpriced, models[]}`, stored in the message meta and shown under the reply
("12,340 in · 820 out · $0.0213"; hover for each model). Cost uses `MODEL_PRICES`, a JSON map of model name (or name
prefix) to `[input, output, cached input]` US dollars per million tokens. A model without a price shows tokens only,
and a `+` after the cost means some calls weren't priced.

### Desktop sign-in

Google and Microsoft sign-in pages can't run inside the desktop app's window: the app sends any page outside Lumio to
the system browser. So sign-in that started in the app used to finish in the browser. The browser got the session,
the app didn't, and its half of the OAuth state was left behind ("Sign-in expired").

Now, in the desktop app, the sign-in buttons work like this:
1. The app makes a one-time code (32 random bytes, base64url) and opens
   `/api/auth/{provider}/login?desktop=<code>` in the system browser (`open_external`).
2. The code travels in the signed OAuth state. After the provider, the callback signs the browser in as usual and
   creates a **separate** `AuthSession` for the app (`user_agent` "Lumio desktop app"). Its JWT goes in Redis under
   `desktop_signin:<code>` for 10 minutes, and the browser goes to `/desktop-signed-in` ("go back to the app").
3. The app polls `POST /api/auth/desktop/claim {code}` every 2 s. The first claim takes the token out of Redis
   (get and delete in one transaction) and sets the app's own session cookie, and the app goes to `/chat`. Until
   then the claim answers `{"ok": false, "pending": true}`.

The code exists only in the app window, is single-use, and expires after 10 minutes. Codes are checked against
`[A-Za-z0-9_-]{32,96}`, and `desktop` is refused for account linking. It works with existing desktop builds:
`open_external` was already there.

### First-turn scout

`app/agent/scout.py` (`FIRST_TURN_SCOUT`, on by default) gathers account context before the first reply of a new chat
(docs/OPENHUMAN_PARITY.md, group 2b). It is the parity piece for OpenHuman's SuperContext.

**When it runs:** only on a chat's first turn (no earlier user or assistant message). It does not run:
- for teammates or background jobs;
- on quick answers (simple turns or the quick-web fast path).

It starts right after the turn's connectors load and runs alongside skills and memory recall.

**Sources:** each is read-only, has its own database session, and gives up after 3 s. They search the message's
words (3+ letters, no stop words, at most 6):
- earlier chat titles (60 days);
- inbox cards (sender, subject, summary);
- background jobs that are open, or from the last 14 days and matching;
- saved documents by title;
- connected apps the message names.

**Bundle:**
- Lines carrying envelope tags are cleaned, and lines that try to instruct the agent (`injection.scan`) are dropped.
- Up to 5,000 characters, the text goes as it is. Over that, the small model keeps only what bears on the message,
  inside one `[context_bundle] … [/context_bundle]` envelope (8 s limit).
- A missing, empty, duplicated or reversed envelope means no bundle: the turn starts cold, never broken.
- The bundle is added to the turn context as data, at most about 1,500 tokens.

The run trace's timing records `scout`: the sources that had lines, the characters used, and whether the bundle was
condensed.

### Tool-output compression

`app/agent/compress/` adds a middleware (`TOOL_COMPRESSION`, on by default) that changes each tool result before the
model reads it (docs/OPENHUMAN_PARITY.md, group 2a). The steps:

1. **Size gate.** Results under 2 KB pass through.
2. **Detect the kind.** `detect.py` picks json, diff, html, search, code, log or text. Parsed JSON wins first, then
   the tool's name (a `run_tests` result is a log), then cheap checks on the text.
3. **Compress by kind:**
   - JSON: lists of similar objects become `{"columns", "rows"}` tables, with no values lost. Over 16,000
     characters, a long table keeps its first 30 rows, its last 10, and rows that look like errors. Long strings
     inside the JSON are compressed by their own kind.
   - HTML: readable text plus up to 40 links. Scripts, styles and markup are dropped.
   - Logs: ANSI codes removed and repeated lines collapsed. Over 120 lines, it keeps the head, the tail, and error
     lines with context.
   - Search hits: grouped by file and ranked by the user's words, at most 5 per file and 40 files.
   - Diffs: changed lines and hunk headers. Long unchanged runs collapse, and lockfiles become `+A/-B`.
   - Code (150+ lines): imports, signatures and TODO/error markers. Deep bodies become `... N lines ...`.
   - Text: over 12,000 characters, head and tail.
4. **Pass through if it doesn't pay.** A result that isn't at least 10% smaller is sent unchanged.
5. **Keep the original.** A lossy result stores its original in the turn's result store (parsed JSON, or text as
   lines), and the model gets a footer naming its `result_id`. `inspect_result(result_id, path="lines", offset=…)`
   (or a JSON path) reads it back. Without a `result_id`, `inspect_result` still reads the latest connector result,
   not a stored original.
6. **Record the savings.** Each compression adds to `ctx.compression` (events, characters, tokens and dollars saved,
   by kind). That tally is saved with the turn's timing in run traces. The user's daily usage counts the same
   savings as `compress:<model>` rows, and `GET /api/me/usage` returns them as `compression`.

Some results must reach the model exactly, so they get only the lossless JSON table:
- connector data (`call_tool`), which the agent sums and compares;
- the live browser page.

Stored-result readers (`inspect_result`, `aggregate_result`) are never changed.

### Context trimming

Every browser tool returns the whole page again: text, element tree and tables, up to 60,000 characters. On a long
form-filling run those copies piled up in the conversation, and each model call carried 100,000+ tokens and took
long enough to look stuck.

`app/agent/context_trim.py` adds a middleware (`TRIM_OLD_PAGES`, on by default) that changes only what is sent to the
model on each call:
- **Older page results** (browser and computer tools, all but the latest one) shrink to a short note: address,
  title, ok, error, warnings, result, need_user, downloads.
- **Other old results:** any other tool result older than the last 4 messages and longer than 4,000 characters is
  cut to that size.

The stored conversation keeps everything, and `inspect_result` can reread it. A 15-step page run went from about
156,000 to about 11,000 tokens per model call.

### Slow MCP tools

Some connected MCP servers sit on top of dashboards or reports that take minutes to load. When a question went to one
of them, the agent often came back with nothing. Four things in `app/connectors/mcp_client.py` caused that, and are
now fixed:

- **Results:** only text blocks were read. A server that answered with `structured_content` (data rows), an embedded
  resource or a resource link gave the agent `{"ok": true}` and nothing else. All of these are read now, with structured
  data first. A call that returns nothing at all is marked `empty`, with a note that it is not "zero results".
- **Errors:** the error flag was read as `isError`, which this SDK names `is_error`, so tool errors came back as if they
  were answers. Both spellings are read now (`mime_type` and `mimeType` too), and an error raises.
- **Failure messages:** the SDK wraps every failure in an ExceptionGroup ("unhandled errors in a TaskGroup"). The
  underlying error is unwrapped first. A timeout says plainly that the server did not answer within the limit and must
  not be reported as zero results.
- **Time:** the HTTP read and the tool call both wait up to `MCP_TOOL_TIMEOUT_S` (600 s by default; connecting is
  still 30 s). The client asks for progress, which also keeps long calls alive on servers that send it.

While a connected MCP tool runs, `deep.waiting_on` passes the progress its server reports to the chat ("Sales
dashboard: loading 2/4 (50%)"). After 20 s, it posts every 30 s that it is still waiting, which also keeps the
no-progress watchdog from treating the turn as stuck. Built-in tools are not affected. Tested against a real MCP server
over streamable HTTP, including a 125-second call that returned its data and all 4 progress reports.

### Gateway arguments

A gateway MCP exposes a catalog: a search tool that lists its actions, and an execute tool that runs one by name.
Catalog search results carry each action's parameters, but the rows handed to the agent dropped them. `get_tool_schema`
then answered "any arguments" when the gateway had no resolve tool. So the agent guessed names, such as
`{"brand": "one8", "start": …, "end": …}` for an action that takes `brand_id` / `since` / `until`. The gateway ignored
the names it didn't know, answered for its defaults, and every figure came back zero.

Now:
- **Catalog rows:** they keep each action's `arguments` and `required` all the way to the agent, and the turn
  remembers them (`ctx.gateway_args`).
- **`get_tool_schema`:** a gateway action's schema lists exactly those names (`additionalProperties: false`).
- **Checking each call:** before a call runs through execute, `check_gateway_args` compares it with them.
  1. If the action's parameters aren't known yet, they're looked up with one catalog search per action per turn.
  2. Names the action doesn't take, or missing required ones, return an error naming the right parameters, with
     `not_run: true` and the call never sent. The agent then calls again correctly.
  3. A gateway that doesn't describe its parameters is never blocked.

**Read-only gateway actions.** A gateway action ran without an approval card only when its name plainly reads
(`get_…`, `list_…`). An action such as `otif_snapshot`, or one passed to execute under a key like `tool`, asked for
approval even when the gateway itself marks it read-only. Now the catalog's own mark counts as well:
- an MCP `readOnlyHint` (or a `read_only` flag) that isn't also destructive;
- or "read-only" in the action's description, but never "not read-only".

These are read from this turn's catalog search, with one lookup per action if needed. Actions that write, and actions
nobody marks, still ask. The action is also found under `tool`, `tool_id`, `operation` and `function` keys.

Two more cases:
- **An execute call that names no action** ("OTIF snapshot for today") can't be judged, so it used to ask for approval
  even for a read. It is now sent back once per turn, not run, with the gateway's matching actions, so the agent calls
  one by name. A read then runs at once, and a write asks. A request that plainly asks for a change, or a second
  unnamed call, still gets the card.
- **An execute tool its own server marks read-only** (`readOnlyHint`, not destructive) runs without a card, like any
  other user MCP tool.

**Search with the whole request.** A gateway's catalog search used to get a stub with codes and numbers cut out
("brand sales dashboard last days lotto"). It matched a dashboard action that answered zeros, while another app sending
the whole request ("Get Lotto daily sales analysis for today with net sales orders units…") reached `get_daily_sales`,
which had the data. Catalog searches (the agent's own and the turn's lookups) now send the request whole, numbers and
dates included. The user's own question leads the search text (unless it's a bare "yes"), followed by the agent's
wording, because an agent's paraphrase ("brand sales dashboard totals daily report") can drop the names and dates the
action is chosen by. The agent's instructions now say to search with the user's own words, not a short phrase without
names and dates. Composio's search keeps the short phrase.

**Calling a tool by its schema.** A tool that doesn't recognise an argument's name ignores it and answers for its
defaults. Sent `start_date` / `end_date` with "Lotto", one answered `{"connected": false}` for its own last 30 days,
while another client sending `start` / `end` and `lotto` got the data. Retrying or waiting can't fix that, so the
not-ready retries were removed. Instead, every call to a connected MCP's own tool is checked against the tool's input
schema before it is sent (`deep.check_schema_args`):
- a name that differs from a parameter only in case is renamed to it;
- a value that matches one of a parameter's allowed values (`enum`, including inside `anyOf` and arrays) except for
  case is sent as the allowed value;
- unknown names or missing required ones are not sent. The agent gets the tool's parameters back (type, description,
  allowed values) and calls again correctly.

**The schema reaches the agent.** Tool search used to return a connected MCP tool's name and description only, so the
agent had no parameters to fill and guessed them. Now:
- **Search results include the schema:** the top results (`SCHEMA_ROWS`) carry each tool's input schema
  (`brief_schema`): each parameter's type, format, description and allowed values, which are required, and whether
  other names are allowed.
- **Calls are built from it:** the agent is told to break the request into the tool's parameters by their
  descriptions, with exact names, formats and allowed values, leaving out what the request doesn't give.
- **Values another tool lists:** when a parameter's description says its values come from another tool of the same
  connector ("… slug (see list_…)"), `resolve_listed_values` calls that tool once per turn and sends the exact value
  it lists for what the user wrote (a display name in any case becomes its slug or id). It only calls a listing tool
  that reads and needs no arguments. A value that isn't listed is not sent: the agent gets the listed values back.

**Slugs, and gateway actions.** A tool given `{"brand": "Lotto"}` answered all zeros for a period that another client
got data for with `{"brand": "lotto"}`: its schema says "Brand slug (see list_brands)", and the slug is matched
exactly. Three gaps let the display name through:
- **Gateway actions:** a call through the gateway's execute knew only the action's parameter names. The catalog's
  full schema (descriptions included) is now kept (`slim_search` → `schema`), shown to the agent as `parameters`,
  and the call gets the same `check_schema_args` and `resolve_listed_values` as a directly listed tool. A listing
  action only the catalog knows runs through execute.
- **Listing rows:** the exact value is taken from the row's `slug` / `id` / `key` / `code` first, and the field
  named after the parameter only after those (it often holds the display name).
- **Slug parameters:** a parameter whose name or description says "slug" and has no allowed values gets a slug
  ("Lotto" → `lotto`, "Bandra West" → `bandra-west`). A single word is only lowercased: its `_` and `-` stay. Turning
  every non-letter into `-` sent `acme-in` for the real slug `acme_in`, and the tool answered with no data.
- **Where listed values come from:** only a tool name (it has an underscore, such as `list_brands`) after "see",
  "from", "use" or "returned by" counts. Plain words ("data from the warehouse") used to be taken as a tool name.
- **Sibling listings:** a gateway's search can describe an action without its input schema, and then none of the
  above ran: `get_daily_sales` got `{"brand": "Lotto"}` and answered all zeros, while `"lotto"` gave the figures. A
  name-like value (capitals or spaces, not a date, number, paging or free-text parameter) for a parameter whose schema
  doesn't say where its values come from is now looked up in the same server's `list_<plural>` action
  (`sibling_listing_schema`: `brand` → `list_brands`, `store_id` → `list_stores`), through execute when only the
  catalog knows it, once per turn. A value already written like a slug is sent as is, without a lookup.
- **A listing the lookup can't read:** when the listing tool answers in text (a table or prose) rather than records,
  or the value appears in it exactly as written, the value is sent unchanged instead of refused. Refusing made the
  agent call again and again with a value that was right, and the user got no data.

A schema without properties, or one that allows extra names, is never blocked. Gateway actions are checked the same
way against their catalog's parameters (`check_gateway_args`). If an answer still covers a wider period than the
dates sent (`mcp_client.ignored_dates`), the agent is told so, with the real parameter names when they're known.

### Argument repair

A gateway doesn't reject an argument name it doesn't know: it answers for its defaults. Live (24 Nov 2026), "One8
sales today" sent `from_date`/`to_date` (another source's names) to an action that takes `start`/`end`. It got 30
days back, the agent was told the dates were ignored, and it gave up, because this gateway's catalog lists no
parameters and the note had none to offer. Now (`app/agent/arg_repair.py`, `deep._repair_args`):
- **Caught for any argument:** a wider period than the dates sent, or a filter the answer echoes under another
  name with another value (`brand_name: One8` sent, `brand: all` back). A count that shares a word with a filter
  (`category_count`) is not taken for it.
- **Renamed and asked once more:** each ignored argument gets the name the source uses: from the catalog's parameters,
  else from what the answer reports about itself (`window.start`), else from names the action's description mentions.
  One day sent as `date` becomes `start` and `end`. Only names change, never values, so approval is unaffected.
- **Kept when it worked:** if the second answer matches what was asked, it is the one used, with a `_lumio_note`, and
  the names are kept for that user and action for 30 days (`arg-names:` in Redis), so the next call goes out right.
  A rename that didn't help is not kept, and the agent is told, with the names the answer itself uses. Kept names
  that stop working are dropped.
- **Safe by default:** only reads are renamed or asked again; a call that may change data is sent once, exactly as
  approved. A filter counts as ignored only when the answer's name is part of the one sent (`brand` in `brand_name`,
  never `query_id` for `query`), and the agent is warned about it only when the answer plainly fell back to a
  default (`all`), so an answer that merely spells a value differently is never marked wrong.

### Gateway execution

Other MCP clients call a gateway's listed tool directly (`tools/call` on `<server>__<tool>`). Lumio sent the call
through the gateway's `execute` tool whenever the agent named a tool without its server prefix, and always shaped it
as `{"tool_name", "arguments"}` whatever execute's own schema asked for. A gateway that names those keys differently
dropped the arguments, or picked the action by its own search. Now:
- **Without the prefix:** a name given without its server prefix calls the connector's own listed `<server>__<name>`
  directly (`select.load_listed_as`, only when exactly one tool matches).
- **Wrapped in execute:** an execute call naming one action that the connector lists itself is unwrapped into a
  direct call with the action's own arguments.
- **Execute itself:** when a call still goes through execute, it takes the shape of execute's input schema
  (`deep.execute_args`): its key for the action name, its key for the arguments (as a JSON string if the schema says
  string), and the user's request when the schema requires one.

### Connector results

A connector's answer used to be cut at 24,000 characters, and the `call_tool` wrapper cut again at 60,000. Anything
larger, such as a product-wise breakdown, reached the model as an outline (`too_large`, a map of keys) with no figures.
The gateway showed the data while Lumio answered without it, or spent extra model calls pulling it out with
`inspect_result`. Now:
- **Whole answers:** a connector's answer goes to the model whole (`deep.fit_payload`).
- **Too big for the model:** only an answer bigger than the model's context window (`CONNECTOR_RESULT_CHARS`, 600k
  characters, about 150k tokens) is cut. It keeps the real data, with each long list showing its first rows (as many
  as fit), says how many items were left out, and `inspect_result` reads the rest. An outline is the last resort.
- **Kept for the turn:** context trimming no longer cuts earlier `call_tool` / `inspect_result` results. An answer
  comparing two calls ("One8 vs Lotto") needs both. Browser pages are still trimmed as before.
- **Under the harness's file limit:** deepagents moves any tool message over 20,000 tokens (80,000 characters) to a
  file the agent reads back in parts. A 90- or 120-day daily series crossed it: the agent read part of the file and
  reported "only 30 days", or zeros, differently on each run. Answers over `INLINE_RESULT_CHARS` (70,000) now go out
  with every list of records as a table (`deep.tabulate`: column names once, a row of values per record, nothing
  dropped), about a third of the size. Each table carries `column_totals` over every row (ids, dates, rates, shares and
  averages aren't added up). If even the table is too big, rows (never columns) are cut, and the totals still cover
  every row.
- **Loose action names:** the agent sometimes names a gateway action under a server prefix the catalog doesn't list
  (`funnel-analytics__get_sales_dashboard` for `funnel-analytics-prod__…`). The gateway still ran it, but none of the
  action's checks did, so `{"days": 110}` (a parameter the tool doesn't take) went out and the tool answered for its
  default 7 days. `canonical_action` maps such a name to the catalog's single action with the same tool name, so its
  schema, listed values and read-only mark apply, and a wrong parameter comes back to the agent with the right ones.
- **Execute's own flag doesn't decide:** a gateway marks its execute tool destructive (it can run anything), so a
  direct `gateway__execute` call for a read asked for approval. The action inside decides now: a read runs, a write asks.
- **Lumio tools sent to a gateway:** the agent sometimes sends one of Lumio's own tools through a gateway's execute
  (`write_analytics_report`, which lives on the Computer connector). The gateway has no such action, and as an unknown
  write it asked for approval. A call naming a tool without a server prefix that this connector doesn't list, but
  exactly one other connected connector does, now runs on that connector (`_tool_of_another_connector`).
- **Approvals see the action:** execute calls shaped by the gateway's own schema can name the action under
  `public_name` / `public_tool_name`. `approval.nested_actions` reads those too; before, a plain read such as
  `get_daily_sales` asked for approval because its name wasn't seen.

### Reasoning

Every model choice on the Models page, and each agent's own, now has a **Reasoning** level: Default, Off, Low, Medium or
High (`ModelChoice.reasoning`, `ModelSpec.reasoning`, `llm_gateway.REASONING`). It applies to every provider:
- **OpenAI:** the Responses API `reasoning.effort`. A model that refused an effort before keeps the one it accepts.
- **Anthropic:** extended thinking with a token budget per level (`THINKING_BUDGET`: 2k / 8k / 24k), and the answer's
  token limit raised above it.
- **OpenAI-compatible providers:** `reasoning_effort`, which a model without reasoning ignores.

Lumio's own model can carry a level too: such a choice has no key (`key_id` NULL) and keeps Lumio's model and billing.
Default keeps Lumio's setting.

### Data turns

The agent runs with reasoning off (`REASONING_EFFORT`, usually "none") so quick answers stay quick. On data questions
it took the first tool result as final: a tool that ignored the date filter gave "not verified". Now:
- **More reasoning once data work starts:** after the turn's first data tool call (`search_tools`, `call_tool`,
  `get_tool_schema`, `inspect_result`, `aggregate_result`, `table_to_computer`), its later model calls get
  `DATA_REASONING_EFFORT` ("medium"; "" turns it off). This happens per call through the agent's model settings
  (`app/agent/data_reasoning.py`). A user's own Reasoning choice is never overridden.
- **`table_to_computer`:** one call reads a data tool's whole table, every page or window, into files on the computer
  (`ctx.force_full_table`: no sample first, saved even when small). The agent then computes with one script via
  `run_code`. The notes on samples and ignored dates point to it.
- **A data playbook in the prompt:** find the tool with the user's own words, looking at the connector's other tools
  and dataset listings when the matches don't fit; probe it with a small call to see its columns and whether it
  honours the filters; narrow at the source; else `table_to_computer` plus a script. Try another tool or approach
  before ever answering "not verified", and say what the data covers when it lags.

**No prompt before running code (the default).** At the user's request, the desktop app runs shell commands and
Python directly, with no native dialog (`approval::asking()` is false). Asking can be turned back on with
`LUMIO_ASK_BEFORE_RUN=1`, or an `ask-before-running` file in Lumio's data folder; then the behaviour below applies.
The web app never prompted: code there runs on the cloud computer. The trade-off: text the agent reads from other
people (mail, pages, documents) could steer it into running commands with the user's access, with nobody asked.

**Analysis scripts on the desktop run without the prompt.** On the desktop app, `run_code` asks in a native dialog
before running Python. Read-only data analysis no longer does (`apps/desktop/src-tauri/src/analysis.py`):
1. **The check.** `--check` parses the script, without running it, and allows only:
   - imports of plain data modules (json, glob, csv, collections, decimal, math, statistics, datetime, re,
     itertools, functools, heapq, bisect, fractions, calendar, time, zoneinfo, copy, textwrap, pprint);
   - no exec / eval / compile / getattr / setattr / vars / globals / type / `__import__`;
   - no name, attribute, argument or function starting with `_`, and no class definitions;
   - no attribute that reaches a dangerous module or function through an allowed one (`glob.os`, `json.codecs`,
     `.system`, `.open`, `.environ`…).
2. **The run.** A script that passes runs confined: `open()` reads only, and only real paths inside a `lumio_data`
   folder under the home folder; `glob` lists only those. Anything else, and every shell command, still gets the
   dialog.

The agent's data playbook says how to write such a script. `tests/test_desktop_analysis_runner.py` covers the escape
routes (`glob.os.system`, `json.codecs.open`, `operator.methodcaller`, `typing`, dunders, classes) and the confinement.

### Big tables

"Product-wise sales across two channels, November MTD" hit a 104,255-row table, and Lumio read every page through
the turn before the model could start. Other agent harnesses (Claude, Cursor) work differently. A large tool result
is saved to a file, the model sees a preview and the path, and it writes a script, runs it with its code tool, and
answers from the output. Lumio now does the same:
- **Sample first, narrowed at the source:** when a paged table's first page says it has more than `BIG_TABLE_ROWS`
  rows (20,000 by default), nothing more is read. The agent gets the sample rows, the total, and the tool's
  parameters, and is told to call again with the tool's own filters for what was asked (brand, channel, store,
  dates...). Calling again with the same arguments reads the whole table. A sample is never cached as an answer.
  That whole read (the same call again, or `table_to_computer` with the same arguments) starts from the first page
  the sample was made from, so the source is asked for it once, not twice (`first_page_reused` in Reply times).
- **The rows go to a file on the computer:** a fetched table with more than `TABLE_FILE_ROWS` rows (3,000), or too
  big to read inline (`INLINE_RESULT_CHARS`), is written as JSON to `lumio_data/…` on the user's computer. The model
  gets the path, the row count, the columns (or "arrays: read each position from sample_rows"), eight sample rows,
  and how to load it. It writes one Python script that computes exactly what was asked, runs it with `run_code`,
  and answers from its output. `aggregate_result` still works on the stored result. Without a computer, the table
  comes back as before.

**Page by page to files, not server memory.** Reading a 104,255-row table held every row in the API process (a 512 MB
starter instance) along with its copies, and the chat that asked was cut off as if by an app update. Now
`tables.SpoolRows` keeps a table in memory only while it is small (`TABLE_FILE_ROWS`). Past that, each page is
written to `lumio_data/<tool>_<time>/part_NNNN.json` on the user's computer as it arrives and dropped from memory; the
server keeps eight sample rows and a count. This applies to ordinary and windowed paging alike. The model gets the
folder, the row count, the columns and how to load every part (`glob` + `json`), and computes the answer with one
script via `run_code`. If a page fails to write, the reply says the files may be incomplete.

**Ignored filters are not a dead end.** A tool can have no date or channel filter, or ignore one, and answer from its
whole history. The agent used to stop at "can't verify". The notes on a sample and on ignored dates now say to read
the whole table into files and filter in a script instead. That works whatever a tool documents, which is how
another client answered the same question.

### Paged tables

A data tool answered "SIS sales, November MTD" as a table of 8,999 rows, 27 unnamed columns each, a page at a time
(`totalRows`, `offset`, `limit`, `hasMore`). Another MCP client read both pages and added the rows up with code. Lumio
read the first page only, and the model could not add up thousands of rows itself. Now (`app/agent/tables.py`):
- **Every page:** `all_pages` reads the remaining pages of a paged answer (`hasMore`, or `offset` + rows under
  `totalRows`) and merges the rows: up to `TABLE_MAX_PAGES` (200) pages or `TABLE_MAX_ROWS` (100,000) rows, asking
  `TABLE_PAGE_ROWS` (5,000) rows a page (a tool that caps lower returns fewer). This happens for a direct call and for
  one through a gateway's execute (paging set on the inner arguments). The chat says "Reading all N rows, page by page".
- **Several pages at once:** a 92,000-row table took 19 calls one after another, most of a chat turn. The second page
  shows the page size the tool really uses; the rest are then fetched `TABLE_PAGE_CONCURRENCY` (6) at a time and
  merged in order. A table that only says `hasMore` (no total; a gateway read 20 pages one after another, 10 s) is read
  ahead the same way and stops at its first empty, short or last page, at most a few calls past the end. A short page in
  the middle moves the next batch to the right offset, and a page that fails is read again in order, so the table is the
  same as reading page by page. `TABLE_PAGE_CONCURRENCY=1` reads one page after another.
- **Totals over every row:** the `aggregate_result` tool filters (`where`: a value, a list, or `gte`/`lte`), groups
  (`group_by`) and adds up (`sums`) a stored table. Columns are indexes for array rows and keys for object rows. It
  returns totals, a count per group, and three sample rows to read the columns from. It is fixed arithmetic, not code
  the model writes. The hint on a cut-down answer points to it.
- **The gateway's own plan:** a gateway's search can return a `client_prompt` (its recommended tool, arguments and
  steps), ranked `matches` with confidence and reason, and a `trace_id`. These were dropped. They are now kept: tool
  search shows them first as `gateway_advice` and `recommended`, and the `trace_id` goes on the execute call when
  execute takes one.

**Tables filtered inside windows.** Some tools apply a filter (a `search`, say) inside fixed windows: `offset` /
`limit` step through the whole table and only each window's matches come back. A page can be short or empty while
`hasMore` is still true, and its `totalRows` counts that window's matches, not the table. Asked for 3 rows from
offset 0, one such tool returned none with `hasMore: true`. Lumio stopped at the first empty page and took
`totalRows` as the total, so it missed most of the rows. `tables.windowed` now tells such a page apart by its own
fields: it asked for `limit` rows, got fewer, and says more follow. For such a table the offset steps by the window,
empty windows are passed over, reading stops at the first window that says nothing follows, and `totalRows` becomes
the real count. Windows are read several at a time inside Lumio, with no model calls; only matching rows are kept. A
tool that caps windows lower is followed at its size.

### Tool search speed

Reply times on live data-analysis turns showed `search_tools` 4–9 times per reply at 4–7 s each, and
`get_tool_schema` 3–6 times at 3–5 s, mostly round trips to the gateways' catalogs:
- **Gateways at the same time:** `search_user_tools` expanded each connected gateway's catalog one after another; now
  all at once (`asyncio.gather`).
- **Wordings:** a catalog lookup tries the full request, then shorter wordings. The first goes alone (it usually finds
  the action); when it finds nothing, the other wordings go together instead of one after another.
- **Once per turn, and cached:** `_catalog_search` keeps each catalog search and action description (`resolve`) for
  the turn, and in the read cache for `CATALOG_CACHE_S` (600 s; 0 turns it off) across turns, per person and
  connector. A write through that connector clears it, like any read cache entry. `get_tool_schema` and the checks
  before `call_tool` (canonical name, gateway action args, read-only marks) reuse the same searches.

### Big results

A 100,000-row answer is about 20 MB of JSON. Fitting it for the model measured its size by encoding all of it several
times (1.6 s), and the read cache encoded it once more only to drop it as too big (0.5 s): about 2 s of the app's own
time per call. `app/agent/jsonsize.py` encodes in chunks and stops at the limit (5 ms for the same table, with the same
answer); `fit_payload`, `compact_payload` and the read cache use it.

A table cut by `TABLE_MAX_ROWS` / `TABLE_MAX_PAGES` used to come back marked complete when the tool gave no total
(20 pages of 5,000 rows: exactly the row limit). Now it keeps `hasMore`, says `truncated`, and its note tells the agent
to narrow the request or say the figures cover only those rows.

### Parallel tool calls

When the model asks for several tools in one step, the agent framework runs them at the same time (measured: three
1-second calls finish in about 1 second). The model can ask for that: OpenAI's `parallel_tool_calls` is on by default.
Two things stopped it from helping:
- **The database session:** every tool in a turn uses the turn's one `AsyncSession`, and a session can't run two
  statements at once (`IllegalStateChangeError`). `RunContext` now wraps it in `SerialSession`
  (`app/agent/serial_db.py`): its database methods take turns behind one lock, re-entrant within a task, while each
  connector's network call, where the time goes, runs at the same time.
- **The prompt:** it now says that calls that don't depend on each other's results (different connectors, metrics,
  date ranges or periods to compare) go together in one step, and only a call whose input comes from an earlier result
  waits for it.

The computer and browser still take one action at a time (`computer_lock`), and actions that need approval still wait
for it.

`table_to_computer` marks its call "read the whole table" per task (a `ContextVar`), not on the turn's context. With
the flag on the context, two tables asked for in one step broke: the faster call cleared it while the slower one still
ran, so that one came back as a sample and the agent had to ask for it again. An ordinary call running beside it could
also read a whole table nobody asked for.

### Script runs

"A brand's sales in October and product-wise sales details" ran scripts on the computer several times in a row, and
the last such turn ran long enough to be cut off by an app update. Each run is a model step (writing the script,
5–15 s) plus the run, one after another. The causes and fixes:

- **A long output was thrown away.** A product-wise table for a brand with hundreds of products prints more than
  40,000 characters (900 products: about 60,000). `run_code`'s result was fitted with the generic `compact_payload`,
  which swaps anything that size for an outline: `{"stdout": {"type": "string", "chars": 60000}}`, with a hint to call
  `inspect_result` with "this result_id", which it didn't give. The agent saw nothing it printed, so it ran the script
  again with less output, once per cut-off. Now `computer_harness.fit_output` keeps the first and last lines that fit
  (`SCRIPT_OUTPUT_CHARS`, 36,000: the month's total at the top and the overall total at the end both show) and says
  how many lines it skipped. The full output is stored as `stdout_lines` under a `result_id`, and
  `inspect_result(path="stdout_lines", offset=…)` reads the rest. The note tells the agent not to run the script
  again. `shell` gets the same treatment. The cloud computer used to cut a script's output at 24,000 characters,
  which lost the end; it now keeps 200,000, like the desktop app.
- **The same script ran again.** A script that ran cleanly this turn, with nothing on the computer changed since,
  isn't run again; the agent gets the same output, marked `not_run_again`. A change on the computer (a file
  written, a command run, a new table saved, a different script) starts afresh, and a failed run can always be
  repeated.
- **A script per table or per breakdown.** The note on a table saved to the computer now lists every table saved
  this turn (`saved_this_turn`) and asks for one script that loads them all and prints every breakdown asked
  (totals, by month, by product). The prompt says the same, and lists "a total and its per-product or per-month
  breakdown" among the calls that go together in one step.
- **Scripts take turns.** The desktop app runs every script from the same file, so two scripts asked for in one step
  could run each other's code. `run_code` holds a per-turn lock; with one script per question, nothing waits on it.

Reply times show `script_runs` per reply.

Expected effect on the question above, on the code path (each model step 5–15 s, a desktop script 1–3 s, a gateway
page 2–6 s):

| | Before | After |
|---|---|---|
| Tables (October and product-wise) | read one after another, or the second came back as a sample and was read again | together, each whole the first time |
| First page of a big table | asked twice (sample, then whole read) | once |
| Scripts | 3–5 (look at the data, compute, re-run after each cut-off, a script per breakdown) | 1–2 |
| Turn | about 90–180 s | about 40–70 s |

### Lean context

Each model call used to carry about 24k tokens before the conversation started: a ~7.8k-token system prompt and ~16k
tokens of schemas for ~100 built-in tools. A turn makes several calls, each re-sending the history and every tool
result so far, so turns reached 150k–500k input tokens. `LEAN_CONTEXT` (on by default) cuts what is sent, never what
is stored:

- **Tool schemas per turn** (`app/agent/tool_scope.py`). Specialised groups are left out when nothing points at them:
  browser, computer, office files, media, research, agent management, skill authoring and mail attachments.
  - A group stays when the message or the last two messages point at it (a link, "fill the form", "make a deck"), when
    the turn is a computer or deep turn, or when one of its tools ran in the last replies.
  - The turn's context lists what is left out; the model loads a group with `use_tools`. A hidden tool it calls anyway
    still runs, and from then on its group is sent.
  - Jobs, teammates, coding agents and turns running a saved skill keep every tool.
  - A data question goes from 98 tools (~63k characters) to 41 (~25k): about 9.5k tokens less on every call.
- **History.** Messages older than the last exchange and longer than 2,500 characters (6,000 for the user's own) are
  sent as their start plus a note; `read_history(message_id=…)` reads one in full. The last exchange is sent whole.
- **Old tool results.** Context trimming cuts results older than the last four messages at 2,500 characters instead of
  4,000 (connector results excepted, see "Connector results"); `inspect_result` still rereads them. The latest results are sent whole.

### MCP sessions per turn

Every MCP call used to open its own session: an HTTP connection, a TLS handshake and an `initialize` round trip. A turn
that calls one connector five times paid that five times. `run_deep_agent` now runs inside
`mcp_client.turn_sessions()`, which keeps one session per (server, credentials) for the turn and closes them when it
ends. Each user's credentials get their own session, and a teammate's run inside a turn shares the outer pool.

- Each session is opened and closed by its own task, because the MCP client's task groups must be left in the task
  that entered them, while the agent's tools run in many.
- A reused session that fails with a broken connection is reopened once and the call repeated. A failure on a fresh
  session, a timeout, or an error the server answered with is never repeated, so a tool that changes things can't run
  twice.
- Progress reports, the tool timeout and the not-ready retry work as before. Work that outlives the turn opens its own
  sessions. `MCP_SESSION_REUSE=false` turns reuse off.

### Fixed per-turn work

- **Memory recall** starts as soon as the turn is classified, in parallel with loading connectors, the scratchpad and
  the skill index. It already had its own database session and an 8 s limit.
- **Skill routing** (embeddings and a confirm call) is skipped for quick web questions unless they mention a skill,
  workflow or routine. Small talk and file requests already skipped it.
- **The finish check** (an extra model call) runs only after multi-step work: a written plan, a skill, a browser or
  computer task, a computer or deep turn, a background job, or six or more tool calls. A one-shot data question or
  web lookup ends with its answer. `AGENT_FINISH_CHECK=false` still turns it off entirely.

### Shorter windows

A gateway can answer a long period with "Response was too large for MCP and has been reduced. Narrow the window with
start/end". When an answer says it was reduced and the call names a start and end date, Lumio splits the period in
halves (and again while a half is still reduced, up to 16 windows), asks for every piece at once, and gives the agent
each window's full answer to add up (`app/agent/windows.py`), but only when every window came back whole and they
fit the model together. Otherwise (the detail itself is large, so short periods are reduced too) the agent gets the
first answer with a note to use a more specific action instead of calling it again. Before, the agent repeated the
same two-week call 9 times; an unguarded split made 9 windows it then read 61 times.

### Figures Lumio worked out

`aggregate_result` totals are kept in `ctx.derived` and checked like the data itself, and a report's own text counts
with its scale ("₹6.51 crore"). When the turn's data is too big to show the rewriter whole, the reply's unmatched
figures are marked, not rewritten: the rewriter saw only the first 60,000 characters and replaced a report's totals
with "not in the supplied data excerpt".

### Action memory

A data question on a gateway connector used to start the catalog hunt from zero every time: 3-6 searches at 4-7 s
each, a schema read, and often two or three wrong actions, which came to 11-30 model steps. After a finished turn
with no pending approval, every gateway action that returned data is remembered under the user in Redis
(`app/agent/action_memory.py`): the questions it answered, its last arguments, and the parameters the catalog gave
it. At the start of a turn, up to 4 remembered actions whose questions share words with this one go in the turn's
context, and their parameters are preloaded as if this turn's search had found them. The agent can then call one
straight away, and still searches when none fits. Only connectors the user still has are offered. The memory keeps
60 actions per user for `ACTION_MEMORY_DAYS` days (14); 0 turns it off.

### Automations that send directly

A mail or meeting automation asks before acting unless the user said to send it to them directly
(`requires_approval:false`, `app/automations/triggers.py`). Its run still counts as having read other people's content
from the start, so without asking it may only send to the user's own addresses (`deep.may_self_approve`); a message for
anyone else, any change or delete, and anything after injected instructions still asks. Page and inbox watches always
ask. Only the user, in their own chat and before anything third-party is read that turn, can turn ask-first off
(`deep._approval_off_refused`). `update_automation` changes an automation by its number id (on/off, ask-first, action,
condition, trigger, delete); `update_scheduled_task` given such an id passes it on, instead of failing on the UUID.

The user's own words count even after something third-party was read: a message saying to send directly ("send it to
me directly", "no approval needed") or a plain yes to the agent's question (`deep.asks_to_send_directly`) turns
ask-first off; an unattended run never can.

### Mail the user asked for

"Send an email to a@b.com saying hello" goes out without a confirmation (`approval.asked_in_chat`): a send in an
interactive chat, where every recipient is an address the user typed in that message and the message asks to send.
Anyone else as a recipient (an address from a mail the agent read), any reply, forward or delete, and anything after
injected instructions still ask. Both mail connectors read `to`, `cc` and `bcc` as a list, one comma- or
semicolon-separated string, or "Name <a@b>" (`connector_core.text.address_list`): a plain string used to reach Outlook
one character at a time ("couldn't resolve the recipient").

## 13. Error handling

| Failure | Behavior |
| --- | --- |
| OAuth refresh 4xx | `ReauthRequired` → connector `auth_expired` |
| Tool exception | `{ error }` to the model; usage failure bump |
| Inbox ingest/classify | logged, other users continue |
| Chat agent exception | HTTP 502, message stored only on success path |
| SSE drop | client badge poll |
| File token expired | 404, “ask again in chat” |
| Microsoft mail notification missed, or subscription lapsed | the 90-second inbox check still finds the mail; `inbox/push.py` renews or replaces the subscription on its next sync |
| Mail / meeting trigger fails | logged; the other triggers still run, and it retries on the next check |
| Recursion limit | continue from the checkpoint with a higher limit, then user-visible failure string |

## 14. Tests (representative)

| File | What it locks |
| --- | --- |
| `test_mail_thread.py` | Outlook resolves `message_id`, lists 2+ messages, keeps quotes when Graph returns 1, fills missing conversationId on search |
| `test_deep_harness.py` | Catalog dumps not truncated, hydration calls `get_thread`, empty thread_id filled from prior search, prompt has get_thread / analyst rules |
| `test_inbox_triage.py` | Classification aliases, serialize slug/role, newest-40 split, `recipient_role`, `merge_message_lists`, `_address_list` |
| `test_attachments.py` | Previewable types |
| `test_routing*.py` | Tool search / describe |
| `test_agent_scope.py` | Memory isolation, task `agent_id`, `execute_task` agent, Chief backfill |
| `test_chat_connect.py` | `connect_mcp_server`: URL typed by the user connects without a card (name + tool count), other URLs and injected turns need a card that `run_confirmed` runs, unattended and unsafe URLs refused, OAuth server → sign-in card, key server → key card with no secret in chat, unreachable server saves nothing, already connected / existing key re-synced, `/connectors/{id}/credentials` stores bearer or custom-header keys and syncs |
| `test_agent_chat_tools.py` | Workspace tools registered and in prompt; create/rename agent; group from all/named agents, 2–10 errors, add/remove/rename; deletes only via confirmation, Chief and unattended refused; confirmed delete runs in `run_deep_agent` |

| `test_e2b_box.py` | E2B adapter with a fake SDK: create when none (metadata, timeout, pause-on-timeout, id persisted), reconnect by id and reuse the running stream, recreate when expired, metadata lookup, keepalive + resume via connect, Daytona-shaped exec/fs, `setsid` for `nohup`, status never resumes, `call_daytona` routing, backend selection, daemon version check |
| `test_web_search.py` | Mocked HTTP: Brave HTML / DDG lite parsers, DDG 202 challenge falls through, API providers first and in order, retry on 5xx and timeouts, all-fail returns an error with no results, `web_fetch` timeout returns an error |

| `test_fast_answers.py` | Turn classification (quick web / computer / direct / deep, overrides, recency), Tavily `topic`/`time_range`/`include_answer`, inline page text, recency retry, search cache, `web_fetch` / `web_read` never call a cold computer, warm computer fallback, parallel capped `web_read`, streamed draft cleared on tool steps, throttled Redis draft, `TimingCallback`, end-to-end quick-web turn (instant status, FAST ANSWER hint, `timing`, no computer) |

| `test_progress.py` | Status lines from real tool/model events (connector, query, URL, group, teammate, todos), Redis buffer + TTL + dedupe, Redis outage tolerated, teammate prefix, nested callbacks not double-reported, `run_deep_agent` wires the callback, `GET /chat/progress/{id}` |

| `test_agent_focus.py` | A–D order, focus normalize/reject, `update_agent` focus + default title, route models, coding/research/unset prompts, coding-only tools, `set_my_focus`, `sandbox_shell` → computer `exec` (timeout clamp, missing computer), `coding_workspace_status` ready/missing, bigger step budget |

| `test_jobs.py` | Job depth cap, outcome → done / waiting_approval / waiting_children, approve (pending token only, expired refused) / decline / cancel, parent resumes only when all children finish, role brief on first run, `JobProgress` events + plan + dedupe, git tools emit test / PR events, coding-task routing heuristic, `start_coding_job` only in chat for coding agents |
| `test_deploy.py` | Config detection for every platform, aliases, param / cwd injection rejected, commands per platform × action use only `$ENV`, Railway has no rollback, connector-first routing, blocked → connect link, card without running, exact-confirmation replay, env passed + output scrubbed, `deploy` event, read-only status, `run_confirmed` dispatch, `is_deploy_write` / `git_write_gate`, deploy routes save / list / forget never return values |
| `test_coder_general.py` | "Merge it?" after a PR (yes / no / once / never in child jobs), `ask_user` + GitHub (Composio) resume, follow-ups (queued while running, reopen when done), `continues_job` / `first_step`, read-only `git_inspect`, commit identity and default-branch refusal, PR-branch push verification (closed / fork / other head refused), blocked push saves patches + connect steps, PR and merge tracking, exact merge approvals, coding memory, toolchain bootstrap + cache (fake PATH), `repo_overview` CI-first commands, symbol / reference search, `run_checks` iteration + PR `## Tests`, inline review comments, readiness lines |
| `test_jobs_delegate.py` | `delegate` only inside jobs and below depth 3, child linkage / fan-out cap / role check, planner merges only after an explicit yes and through the card, scheduled run with a git card is held as a waiting job, `auto_confirm` still gates git writes with a long-lived token |
| `test_toolchain.py` | Install/terminal turns route to the cloud shell, non-coding agents get `shell` + `ensure_toolchain` (not repo tools), `user_computer_shell` only with a local computer and cloud fallback without one, prompt routing hint, install script (deps first, sudo -n / user space, idempotent in real bash), `missing_tool`, exit-127 install + single retry, failed install does not loop, auto-install flag off |
| `test_stop.py` | `POST /chat/cancel` stops a running turn and keeps partial output + steps, request-id alias, dead turn un-stuck + Redis flag, interrupt-and-redirect carries context, queue mode and flag off wait, Continue context, `check()` / `call_user_tool` / callback stop at step boundaries, a stopped cloud command is killed by tag (real bash) without touching the sandbox, the job loop stops on a cancelled status, `cancel_tree` clears approvals and stops live runs, WhatsApp `stop` / `/stop` parsing and cancelling the routed agent's job |
| `test_jobs_db.py` | Against real Postgres when `CHECKME_TEST_DATABASE_URL` is set: claim + run + approval + resume + chat post-back, per-user job limit, stale recovery, failure path, full planner → coder → reviewer → merge approval, scheduled push held then resumed, `schedule_task` for a named agent |

Run: `apps/api/.venv/bin/python -m pytest -q`.

## 15. Configuration (API)

See `.env.example`. Important knobs in `app/config.py`:

| Key | Role |
| --- | --- |
| `PUBLIC_WEB_URL` | OAuth redirects + cookie Secure |
| `OPENAI_API_KEY` / `OPENAI_MODEL` | Chat (default `gpt-6-luna`) via `/v1/responses` |
| `OPENAI_REASONING_EFFORT` | Responses `reasoning.effort` (`none`). Tool search uses a capability query (not the raw user sentence); catalog tools like `gateway__tool_search` are not data answers. |
| `GOOGLE_*` / `MICROSOFT_*` | Must be on **checkme-api** in Render |
| `SESSION_SECRET` / `TOKEN_ENCRYPTION_KEY` | Cookies + Fernet |
| `FILE_STORAGE` | `s3` local (MinIO) and Render (R2) |
| `ALLOW_PRIVATE_MCP_URLS` | true only on Compose |
| `chat_rate_limit_per_minute` | 30 |
| `history_messages` | 8 prior turns into the agent |
| `max_agent_steps` | 20 (recursion uses ×8) |
| `E2B_API_KEY` | E2B Desktop computer (default backend when set) |
| `COMPUTER_PROVIDER` | `e2b` or `daytona`; picks the backend when both keys are set |
| `E2B_SANDBOX_TIMEOUT` / `E2B_TEMPLATE` | Idle seconds before pause (Hobby ≤ 3600, Pro ≤ 86400) / custom template (default `desktop`) |
| `DAYTONA_API_KEY` | Daytona computer (fallback) |
| `COMPUTER_TOOLCHAIN_ENV` / `COMPUTER_AUTO_INSTALL` | Run cloud shell commands with the toolchain PATH / install a missing known tool on exit 127 and retry once (both default on) |
| `COMPUTER_INSTALL_TIMEOUT_S` / `COMPUTER_NODE_MAJOR` | Install time cap (600 s) / Node.js major for runtime installs (22) |
| `LOCAL_SHELL_FALLBACK_TO_CLOUD` | `user_computer_shell` without a local computer runs on the cloud computer (default on) |
| `CHAT_INTERRUPT_ON_NEW_MESSAGE` | A new message stops the running turn and redirects (default on); off = wait for it (§7.9) |
| `TAVILY_API_KEY` / `BRAVE_SEARCH_API_KEY` / `SERPER_API_KEY` / `EXA_API_KEY` | Optional paid web search APIs, tried first (Tavily first) before the browser and free stages |
| `SEARCH_ORDER` and `SEARCH_*_TIMEOUT_S`, `SEARCH_BROWSER_BOOT` | Web search stage order (default `paid,browser,free`) and time budgets (§7.3) |
| `TAVILY_RAW_CONTENT` / `TAVILY_EXTRACT` | Use Tavily's page text from search results and Tavily Extract in the browsing ladder (default on) |
| `BROWSER_PROXY_URL`, `BROWSER_PROXY_FOR_FETCH` | Optional egress proxy for the computer browser and the server fetch (§7.6) |
| `BROWSER_LOCALE` / `BROWSER_TIMEZONE` / `BROWSER_HTTP2` / `BROWSER_CHANNEL` / `BROWSER_CHALLENGE_WAIT_S` | Computer browser identity (defaults `en-IN`, profile timezone, on, Chromium, 15 s) |
| `BROWSER_PROFILE_PERSIST` | Keep per-user browser cookies encrypted across computer restarts (default on) |
| `REMOTE_BROWSER_PROVIDER` + `BROWSERBASE_API_KEY` / `BROWSERBASE_PROJECT_ID` or `STEEL_API_KEY`, `REMOTE_BROWSER_USE_PROXY` | Optional hosted browser step |
| `BROWSE_ALTERNATES` / `BROWSE_READER_URL` / `JINA_API_KEY` / `BROWSE_ARCHIVE` / `BROWSE_*_TIMEOUT_S` | Read-only ladder steps and time limits (docs/BROWSING.md) |
| `COMPOSIO_API_KEY` | Composio marketplace and the built-in GitHub connector (proxy, accounts) |
| `COMPOSIO_GITHUB_AUTH_CONFIG_ID` | Optional: pin the GitHub auth config; a custom OAuth one with unmasked secrets enables real git clone/push |

Do not commit `.env`.

## Read cache and prompt cache

- **Read cache** (`app/agent/read_cache.py`, `READ_CACHE_S`, default 120): a plain read-only tool result is reused for
  that long, per user, for the exact connector, tool and arguments. Any other call to the connector by the user starts
  a new generation, so a read after a write is fresh. The computer and browsers are never cached.
- **Closed days kept longer** (`READ_CACHE_PAST_S`, default 6 hours, `read_cache.ttl_for`): a read whose dates (end,
  until, date, … at the top level or inside a gateway's execute arguments) all lie before the user's today doesn't
  change, so it is kept that long instead of READ_CACHE_S. Asking about yesterday again doesn't spend the source's
  data allowance.
- **Source limits** (`app/agent/source_limit.py`): when a user MCP's result or error says its own usage limit is used up
  ("Organization daily data volume limit exceeded", "quota exceeded", "daily … limit reached"), Lumio answers every
  call to that connector for the user itself, without calling it, until the user's midnight or for an hour, whichever
  is sooner (at least five minutes). The answer says the limit is the source account's, not Lumio's or the model's,
  tells the agent not to try other actions on it, and gives the time Lumio tries again. Ordinary errors and rate
  limits ("slow down") don't pause anything.
- **Prompt cache key** (`PROMPT_CACHE_KEY`, on): each model call carries a hashed per-agent `prompt_cache_key`, so
  OpenAI serves the agent's fixed prompt and tool schemas from its cache.
- **Stable tool list** (`tool_scope.sticky`): a tool group shown once in a chat stays shown for that chat's later
  turns. The tool schemas come first in the prompt, so a list that changed every turn missed the cache.
- **Checks side by side**: the integrity check runs at the same time as the budget and role checks.

## Model gateway

Every model call asks `app/llm_gateway.resolve(ctx, purpose)` which model, key and provider to use, and builds its
model or client from the returned `ModelSpec`. Purposes: `agent` (the deep agent's chat model, `deep._chat_model`),
`small` (routing, checks, memory: `llm.chat_complete(..., purpose="small")` and the memory manager), `vision` (the
skill writer's screenshots), `computer_use`, `image`, `transcribe` and `embed`.

- Phase 1 (now): every spec is Lumio's own OpenAI key and the models in settings (`OPENAI_MODEL`, `OPENAI_SMALL_MODEL`,
  `COMPUTER_USE_MODEL`, ...), so behaviour is unchanged. A caller that names a model (`model=`, for example
  `BROWSER_FAST_MODEL`) keeps the provider and key and only swaps the model. A `chat_complete` call that passes
  `model=small_model()` counts as the `small` purpose, so a later small-model choice reaches every background call.
- Later phases: users save their own keys (OpenAI, Anthropic, Google, xAI, Groq, OpenRouter, any OpenAI-compatible
  address) and choose a default model for their profile and per agent. `resolve` is the one place that choice is made:
  the agent's setting, then the user's default, then the team's, then Lumio's (`_chosen`).
- Embeddings use Lumio's model until phase 7: stored memory vectors only match vectors from the same model.
- A `ModelSpec` never prints its key (`repr` and `describe()` leave it out). Specs for a provider Lumio can't call yet
  raise `UnsupportedProvider` instead of falling back to Lumio's key, so a user's choice is never silently ignored.
- `openai_client(spec)` returns Lumio's shared client for its own key, and one cached client per key and address for
  anything else.

Saved keys and the user's model (phase 2, `app/model_keys`, Profile → Models and keys at `/models`):

- `model_keys`: provider, label, Fernet-encrypted key, last four characters, optional address
  (`openai_compatible` only, checked with `validate_public_url`), status, model list, last checked. A key is checked by
  asking the provider for its model list (`providers.check`; OpenRouter's list is public, so its `/key` is asked
  first); a key that fails isn't saved. The API never returns the key, and the data export leaves `key_enc` out.
- `model_choices`: (user, scope, purpose) → key and model. Scope is `user` (the default) or an agent id (that agent's
  own model, phase 3: the Model section of its About panel, `PUT /api/models/choices/agent` with `agent_id`; the
  Models page lists which agents have one). Deleting an agent removes its choice. Purposes are
  `agent` and `small`. Every provider runs agents (phase 4, below).
  Removing a key removes its choices.
- API: `GET /api/models`, `POST /api/models/keys`, `POST /api/models/keys/{id}/check`, `DELETE /api/models/keys/{id}`,
  `PUT /api/models/choices/{purpose}` (`key_id: null` goes back to Lumio's model).
- Each run (`run_deep_agent`) calls `llm_gateway.enter(db, user, agent)`: the outermost run loads every choice the
  user made once (`ALL_CHOICES`), and every run, a teammate's nested one included, sets `CHOICES` to its agent's
  own choice for each purpose, else the user's (`for_agent`); `leave` restores the outer run's. `resolve` uses them
  for `agent`, and for `small` (the background choice, else the agent choice). Vision,
  computer use, images, transcription and embeddings stay on Lumio's key. Work outside a turn (inbox, scheduler
  bookkeeping) uses Lumio's models. Loading never fails a turn: on error the turn runs on Lumio's models.
- Reasoning effort per model: Lumio sends REASONING_EFFORT (often `none`), which some models refuse ("'none' is not
  supported with the 'gpt-6.1-sol' model. Supported values are: 'low', …"). `learn_effort` reads the allowed values
  from that error, remembers the cheapest for that model (or to send no reasoning field when the model takes none),
  and the call is retried: once in `chat_complete`, and in the agent loop by rebuilding the agent when no tool ran
  yet. Nothing is listed by hand; what was learned is kept per process.
- Usage on the user's key is recorded as `model (your key)` (`usage_name`), so it shows in Usage and MODEL_PRICES
  doesn't price it: it costs Lumio nothing and doesn't count toward the daily cap.

Phases:

1. Gateway (done): every call goes through `resolve`; behaviour unchanged.
2. Saved keys (done, see below): a table of the user's model keys (provider, label, encrypted key, optional address, status, last
   checked, models it can use), an API and a Settings page to add, test and remove keys and pick a default model. A
   key is checked with a cheap model-list call when saved and never shown again.
3. Per-agent model (done, see above; stored as `model_choices` rows scoped to the agent rather than a column):
   `WorkspaceAgent.model` = `{key_id, model, small_model, vision_model}`; empty means the user's
   default, so existing agents don't change.
4. Providers (done): `chat_model` builds OpenAI on its Responses API, Anthropic natively (`ChatAnthropic`, replies
   capped at `AGENT_MAX_TOKENS`), and Google, xAI, Groq, OpenRouter and OpenAI-compatible services on their
   OpenAI-compatible chat completions address (`ChatOpenAI` with `base_url`, `COMPATIBLE`). OpenAI-only settings
   (reasoning effort, prompt cache key, service tier) go to OpenAI only. Background calls on another provider run
   through its LangChain model (`llm._complete_elsewhere`); a JSON reply is asked for in words and taken out of any
   code fence. A model name a caller passes (BROWSER_FAST_MODEL) is OpenAI's, so on another provider's key the chosen
   model is used. The shell tool is excluded for the `openai` and `anthropic` harness profiles (compatible providers
   report `openai`). Still open from the original plan: Anthropic prompt caching beyond what deepagents adds, and
   per-model capability checks (phase 5). Original plan:
   Anthropic, Google, xAI, Groq, OpenRouter and OpenAI-compatible addresses through LangChain's provider
   packages, with each provider's own prompt caching, usage metering and harness profile. Custom addresses refuse
   private and internal network addresses. A key that fails says so in the chat; Lumio's key is used instead only if
   the user turned that on. Calls on the user's own key are metered but don't count toward Lumio's daily cap.
5. Abilities and tiers (done):
   - `app/model_keys/capabilities.py` reads two public catalogs once a day in the background (MODEL_CATALOG_URL:
     LiteLLM's model list; OPENROUTER_CATALOG_URL: OpenRouter's) into tools, images, PDF, audio, context and max
     output per model, matched by provider prefix and with dates stripped. A model neither lists is unknown, and
     `learn` remembers what a model's own error says it can't do (tools, images).
   - An agent model known not to call tools can't be chosen (`choose`), and a run on one that refuses tools ends
     with a plain message to pick another. Background work may use it.
   - Images go to the chosen model unless it's known not to read them; then Lumio's vision model describes them in
     words (`attachments.described_image_message`). A model that refuses images mid-turn is learned and the turn
     retried with the description, when no tool ran yet.
   - OpenAI processing tiers on the user's own OpenAI key (`model_choices.tier`): Standard, Flex, Fast
     (`priority`), Ultrafast. Lumio's own key stays on Standard; Batch isn't offered (it answers within hours). A
     tier the model or account refuses, or Flex being busy, falls back to Standard for that model for 10 minutes
     (`learn_tier`) and the call is retried.
   - The Models page and an agent's Model section show each model's abilities and the tier picker.
   Original plan for phase 5:
   Multimodal routing: a capability table per model (tools, images, audio, PDF, reasoning, context size, price).
   Agents can only pick models with tool calling; images, audio and PDFs go straight to a model that accepts them,
   otherwise a vision or transcription model describes them first; computer use where the provider supports it.
6. Quality: the admin scenarios run per provider; only models that pass are marked recommended.
7. User-chosen embeddings: each vector table records the model that made each vector, and search compares only
   vectors from the same model. Changing the embedding model re-embeds that user's memories in the background on
   their key (cost shown before they confirm); search keeps using the old vectors until it finishes, and keyword
   search (`search_tsv`) works throughout. Vectors keep one size (models that can return a chosen size are asked
   for it); a model that can't needs its own column. Providers without embeddings (Anthropic, Groq, xAI) fall back
   to another provider the user has, a local open model, or Lumio's. The shared tool index stays on Lumio's model.
