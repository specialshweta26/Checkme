# Agent builder and workflows

Lumio already lets each user keep up to 20 agents. Each agent has its own instructions, connectors, skills, memory and
routines. The agent builder adds **workflows**: one agent or a team of agents that runs a piece of repetitive work end
to end. A workflow can be started by hand, on a schedule or by a webhook, and every run keeps each step's output.

Step-by-step instructions for users are in [WORKFLOWS_GUIDE.md](WORKFLOWS_GUIDE.md).

## Gap review (December 2026)

| Need | What exists | What was missing |
| --- | --- | --- |
| **Single agent** | `WorkspaceAgent` (`app/agents`): name, instructions, focus, lessons, limits, its own browser. Runs through `run_deep_agent` (`app/agent/deep.py`). | Nothing structural. A single agent couldn't be packaged with a fixed task, input and trigger as one reusable unit. |
| **Memory** | User-scoped memory shared by a user's agents (`recall_block`, `app/memory_engine`) and kept apart between users. | Nothing. Steps run as a real agent, so they recall and learn like a chat does. |
| **Tools** | Per-agent connector and Composio toolkit assignments (`AgentConnector`, `AgentToolkit`), the MCP gateway, built-in Gmail and Outlook, and `web_search` / `web_fetch`. | **Plain HTTP APIs** (a saved base URL, auth header and allowed methods) were missing. Added in phase 3 as API connections. |
| **Skills** | Recorded and written skills per agent (`AgentSkill`, `app/skills`), shared through Teams. | Nothing. A step picks an agent and gets that agent's skills. Choosing named skills per step is planned for phase 3. |
| **Multi-agent** | Group chats (`AgentGroup`), handoffs between agents with receipts (`app/handoffs`), delegated background jobs (`app/jobs`). These are all conversational and ad hoc. | **Defined teams.** There was no saved structure for a sequential pipeline, a parallel fan-out with a merge step, a supervisor or a router. |
| **Triggers** | Routines (`ScheduledTask`, natural-language schedules), automations for webhooks, mail, meetings and page or inbox watches (`app/automations`). Each runs **one** agent with one instruction. | **Triggers for a multi-step workflow**, and a run history that shows each step's own input, output, timing and failure. |
| **Run history** | `ScheduledRun` (one row per routine run), job timelines and traces (`app/jobs`). | **Per-step output** for a team run. |
| **Templates** | Agent "ideas" and focus presets (`agents/focus.py`, `onboarding.py`). | Ready-made **workflows** for real repetitive work in marketing, HR, operations and support. |
| **Builder UI** | Agent profile editor, routines dashboard, skill flow editor. | A workflow editor with visual steps, a template gallery, run now, and run history. |
| **Desktop** | The Tauri app loads the web app, so new pages work there with no desktop build. | Nothing. |

## Design

- **A workflow** (`workflows` table) has a name, a **mode**, ordered **steps**, an optional **merge** step and a
  **trigger**.
- **A step** names an agent (empty means the user's Chief), a **role** (who this agent is for this step) and an
  **instruction** (what to do).
  - A step runs as that agent, so it uses that agent's memory, connectors, Composio toolkits, MCP servers and skills.
  - Templates use the Chief with a role per step, so a template never uses up the 20-agent limit. Point a step at a
    specialised agent to give it narrower tools.
- **Modes:**

  | Mode | How it runs |
  | --- | --- |
  | `single` | One step. |
  | `sequential` | Steps run in order. Each step gets the run's input and the previous step's output. A failed step stops the run. |
  | `parallel` | All steps run at once on the same input. The merge step then gets every branch's output and writes the result. A failed branch is reported to the merge step and the run still finishes. |
  | `router` | A quick small-model decision picks the one step that fits the input; only that step runs. The choice and its reason are kept on the run. If the router can't decide, the first step runs and the run says why. |
  | `supervisor` | A supervisor hands tasks to the worker steps in rounds (tasks in one round run at the same time), sees their outputs, and decides when the work is done: at most 4 rounds and 6 tasks per run. Its own agent then writes the final answer. Every decision is kept on the run. Without a model it gives each worker its own step once. |

  The lead of a parallel, router or supervisor workflow (the merge step, the router or the supervisor) is stored in
  the workflow's `merge` field. Router and supervisor decisions use the user's own model choice (Models page) and are
  metered as `workflow:decisions`. Workers that get a task written by the supervisor run with `untrusted_input`.

- **Triggers:**
  - **manual:** Run now, with optional input.
  - **mail / meeting / page:** see *Mail, meeting and page triggers* below.
  - **schedule:** every N minutes (at least 15), daily, weekdays or weekly at a time, in the user's timezone.
  - **webhook:** `POST /api/workflow-hooks/{id}` with header `X-Lumio-Secret: <secret>`. The JSON body becomes the
    run's input. An `X-Event-Id` header makes repeated deliveries of the same event run only once.
- **Safety:**
  - Input from a webhook and output from earlier steps reach the next step wrapped in tags and labelled as data, not
    instructions (docs/GUARDRAILS.md).
  - Steps that read them run with `untrusted_input`, so sending or changing anything for other people still asks.
  - An action that needs approval parks a background job on the step's conversation, and the run ends as **Waiting for
    approval**. Nothing outbound happens without the user.
- **Run history** (`workflow_runs` table) keeps each step's status, input, output, tools used, timing, error and
  conversation. A run that a restart interrupted is marked failed when the server starts again.
- **Limits:**
  - 20 steps per workflow and 30 workflows per user.
  - 3 runs at once per user.
  - 64 KB of webhook payload.
  - 20 runs per workflow per hour from webhooks.
- **Metering:** each run counts `workflow:runs` and each step counts `workflow:steps` (`meter.count`). Model use is
  metered as for any agent turn.

## API

| Method | Path | What |
| --- | --- | --- |
| GET | `/api/workflows` | the user's workflows |
| GET | `/api/workflows/templates` | the template catalogue |
| POST | `/api/workflows` | create (body: `name`, `mode`, `steps`, `merge`, `trigger`, …) |
| POST | `/api/workflows/from-template` | create from a template (`{"template": key}`) |
| GET / PATCH / DELETE | `/api/workflows/{id}` | read, edit, delete |
| POST | `/api/workflows/{id}/webhook-secret` | make a new webhook secret, shown once |
| POST | `/api/workflows/{id}/run` | start a run (`{"input": "…"}`), returns the run at once |
| GET | `/api/workflows/{id}/runs` | run history |
| GET | `/api/workflows/runs/{run_id}` | one run with each step's output |
| GET | `/api/workflows/stats?days=7` | run counts per workflow and status |
| GET | `/api/workflows/{id}/export` | portable JSON |
| POST | `/api/workflows/import` | create from exported JSON (`{"workflow": {…}}`) |
| POST / DELETE | `/api/teams/{team}/workflows[/{shared}]` | share a copy with a team, or remove it |
| POST | `/api/teams/{team}/workflows/{shared}/add` | add your own copy of a shared workflow |
| POST | `/api/workflows/runs/{run_id}/decision` | approve or decline a run waiting to start (`{"approve": true}`) |
| GET / POST / PATCH / DELETE | `/api/api-connections[/{id}]` | saved HTTP APIs; `POST /{id}/test` tries a GET |
| POST | `/api/workflow-hooks/{id}` | webhook trigger (no session, needs the secret) |

## Templates

The gallery has eight categories and a search. The templates in `template_library.py` are built from exact steps (app,
filter, code, ask the model, if per row) for sales, support, operations, finance, marketing, HR, IT and security. Each
is run from start to end with stand-in data in `tests/test_workflow_apps.py`. One that starts by itself and works in the
user's apps is created switched off, so nothing runs before those are connected.

The older ones, mostly agent steps:

| Area | Template | Mode | Trigger |
| --- | --- | --- | --- |
| Marketing | Content calendar | sequential: research → plan → review | weekly |
| Marketing | Social post drafting | parallel: LinkedIn, X and Instagram writers → editor | manual |
| Marketing | Competitor watch | parallel: product, pricing and news scouts → analyst | weekly |
| Marketing | Lead enrichment | sequential: research → qualify → CRM note | webhook |
| HR | Résumé screening | sequential: requirements → score → shortlist note | manual |
| HR | Onboarding checklist | sequential: plan → checklist → welcome note | webhook |
| HR | Policy questions | single: policy answerer | manual |
| Operations | Daily KPI digest | parallel: sales, support and finance → digest | weekdays |
| Operations | Invoice and PO reconciliation | sequential: extract → match → exceptions | manual |
| Operations | Vendor follow-ups | sequential: find overdue → draft follow-ups | weekdays |
| Support | Ticket triage | sequential: classify → route | webhook |
| Support | Reply from knowledge base | sequential: retrieve → draft → check | webhook |
| Support | Escalation routing | parallel: severity, account value and history → escalation decision | webhook |
| Support | Support request router | router: billing, technical or sales | webhook |
| Marketing | Research brief | supervisor: researcher, analyst and writer | manual |

The catalogue is in `apps/api/app/workflows/templates.py`. Templates only draft and report. Anything they send or
change goes through approval.

## API connections

Profile → **API connections** (`/api/api-connections`, table `api_connections`) saves an HTTP API for agents:

- **Fields:** name (its slug is what agents use), base URL, a description agents read to pick it, an auth header and
  value (the value is encrypted with `app.security.encrypt` and never sent back to the browser), the allowed methods,
  and which agents may use it (none ticked means every agent).
- **Tool:** `http_request(connection, method, path, query, body, headers)` is added to an agent's tools when it has
  at least one connection it may use. Auth is added by Lumio, never by the model.
- **Safety:**
  - Requests stay on the base URL's scheme, host, port and path. Full URLs, `..` segments and fragments are refused.
  - Redirects are not followed.
  - Every request resolves to a public address (`app/connectors/urlsafety.py`) and has a 30 s timeout. Responses are
    cut at 1 MB.
  - GET and HEAD run at once; their responses are third-party content (the turn becomes untrusted and the response is
    checked for injected instructions).
  - Any other method asks for approval with a card that shows the exact request, unless an unattended run may approve
    its own action (no third-party content yet in the turn). The approval covers that exact request once.
- **Test:** the page's *Test with GET* button calls one path, so the user can check the URL and auth.

## Step tools and workflow memory

- **Step scope:** `step.scope = {"connectors": [ids], "apis": [slugs], "skills": [ids]}`. A missing key means
  everything the agent has; an empty list means none. The runner sets `app/workflows/scope.STEP_SCOPE` around the
  step's agent turn and `run_deep_agent` filters connectors, API connections and skills with it. The shared computer
  always stays.
- **Memory:** `workflows.options.memory` turns it on and `workflows.notes` holds the notes. After a successful run a
  small-model call rewrites the notes from the run's result (at most 12, 300 characters each). Steps get them in a
  `<workflow_notes>` data block and, because the notes summarise earlier outputs, run with `untrusted_input`. The
  user can forget a note, clear them or turn memory off in the editor. Competitor watch, KPI digest, Vendor
  follow-ups and Content calendar start with memory on.

## Conditions, structured output, loops and retries

Each step can have, in single, sequential and parallel workflows:

- **`condition`:** run the step only if a check on the previous step's output passes (on the run's input for a first
  step or a parallel branch).
  - `contains` / `not_contains` look for text.
  - `field` reads a JSON path (`overdue`, `totals.count`, `rows[0].id`) and compares it with `==`, `!=`, `>`,
    `>=`, `<`, `<=`, `exists`, `empty` or `not_empty`.
  - `judge` asks a quick model question. If it can't be asked, the step runs and says so.
  - A skipped step records why. The next step gets the last step that ran.
- **`output_schema`:** a JSON Schema. The step must reply with matching JSON (type, required, properties, items,
  enum, minItems are checked). A mismatch counts as a failure, so retries ask again with what was wrong. The JSON
  is kept on the run (`data`) and passed to the next step.
- **`for_each`:** run the step once per item, from a JSON list at `path` in the previous step's output or the run's
  input, or one item per line when there is no JSON. At most 20 items, up to 5 at a time (3 by default). Each item
  gets its own record with output and conversation. The step fails only if every item fails.
- **`retry`:** up to 3 attempts with exponential backoff (5 s by default).

A step that fails now keeps its conversation, so run history links to it even then. Vendor follow-ups uses all four:
*Find overdue* returns JSON (retried once), and *Draft follow-ups* runs only if `overdue` isn't empty, once per vendor.

## Canvas

The editor opens on a canvas (`apps/web/app/workflows/Canvas.tsx`, no graph library); **List** shows the same workflow
as a list.

- **Left to right:** the trigger, blocks, router and result are icon tiles; an agent step is a wider node. Branches and
  router paths stack; a supervisor's workers sit in a row under it.
- **Plug-ins under each agent:** Model, Memory, Knowledge, Database, Tools and Hand over. A dashed "+" is an empty slot.
  Clicking one opens that setting.
- **Settings beside the board:** a node, a plug-in or a "+" opens a panel on the right (a sheet from the bottom on
  phones). "+" on a line inserts a step there and offers every step type.
- **Moving around:** drag the board or scroll; the buttons, or ctrl and wheel, zoom; the percentage fits the board;
  **Full screen** fills the window (Esc leaves). With a mouse, nodes drag. **Tidy up** returns to the automatic layout.
- **Positions** are in `options.layout` with a marker key `_h`. Layouts without it were made for the older top-to-bottom
  canvas and are ignored.
- **Runs:** each node shows the latest run's status, and finished lines turn green.

- **Connections:** every arrangement but the supervisor's can be rewired here (`flow.ts`). The first such change turns
  the workflow into mode `flow` with the same connections. Lines lead to the result by themselves from each last step.

## Connections

Mode `flow` (`apps/api/app/workflows/flow.py`) runs steps along connections the user drew. Each step keeps
`after: [{"from": step id or "trigger", "port"?}]`; `port` is the way out of a step that branches.

- **Order:** a step runs once every connection into it is settled and at least one was taken. Up to 6 steps run at once.
- **What a step gets:** the output of every step connected to it. A block reads one as it is, and several joined.
- **`if`:** `config: {"condition"}` (the same checks as a step's own condition), ways out `yes` and `no`.
- **`switch`** (Choose a path): `config: {"instruction", "cases": [{"id", "name", "when"}]}`, 2 to 8 cases; a quick model
  decision picks one. If it can't be asked, the first is used and the run says so.
- Both pass on what they got. Steps only reachable by a way not taken are skipped, and so are unconnected ones.
- **`merge`** joins what is connected to it. Other blocks can still name any step before them in `from`.
- **`on_error: "continue"`:** the run goes on when the step fails, and the next steps are told. Without it a failure ends
  the run; steps already running finish first.
- **Result:** what the last step on each path made, with headings when there are several.
- **Approvals** hold only their own path. State is worked out from the step records, so a run resumes after an approval
  or a restart without doing finished steps again.
- **Checks on save:** no loops, no unknown steps or ways out. Unconnected steps are allowed; the editor points them out.
- **Without `after`** (steps written by an agent or by hand) a step follows the one before it in the list.

## Agent plug-ins

Set on the canvas (`PluginEditor.tsx`), by an agent in chat, or over the API. All are optional.

| Plug-in | Stored on the step | Meaning |
| --- | --- | --- |
| Model | `model: {"use": "fast"}` or `{"key_id", "model"}` | Lumio's small model, or a model on one of the user's own keys. Empty: the agent's own model |
| Memory | `options.memory` (whole workflow) | The agent always has the user's memory; this adds what earlier runs did |
| Knowledge | `scope.knowledge` | Which linked knowledge bases (and their graphs) the step may search |
| Databases, apps, APIs | `scope.connectors`, `scope.apis` | Which connections the step may use |
| Skills | `scope.skills` | Which of the agent's skills it may use |
| Hand over | `handoff: [agent ids]` (up to 4) | Agents the step may give part of its work to, with `ask_teammate`; they use their own tools and memory |

`GET /api/workflows/plugins` lists what the signed-in user can pick. Ids are checked against the user on save, so a
workflow can't name another user's agent, key, knowledge base or connection.

**Embeddings** are not chosen per node. Lumio's memory uses one embedding model for everyone, because vectors from
different models can't be searched together. A linked knowledge base uses its own.

## From a prompt

- **Workflows page:** a sentence becomes a workflow (`POST /api/workflows/draft`, `drafting.py`). It is saved as a
  proposal: off, unable to run, deleted after 7 days. The canvas opens with a summary and what still needs connecting.
- **It does the work, not a plan of it.** The drafter first settles what one run handles, what starts it, what must be
  true, who gets what and what usually goes wrong, for any trade. Steps never research or propose the automation itself;
  what has to be connected goes in `needs`. Sending is a real step, because it stops for the user's yes by itself. The
  second look sends back a draft that ends in a plan. From chat, the request is the user's latest message
  (`chat_tools._said`). Their earlier messages count only where that one refers back to them, since one chat holds many
  subjects, and the agent's wording is background for facts only.
- **Tried before it is shown:** the model also gives an example of what a run would start with and of what each step
  hands on. Every calculation is run on those, and a draft that fails goes back to the model with the error
  (`drafting._trial`). A second look then lists each thing the request asks for with the step that does it, and walks the
  draft through each case. What was asked for at the same time must be separate steps that don't wait for each other,
  which is read from the connections (`drafting._missed`).
  A note or reply the person asked to get must be written by the last step, or that step's instruction must say it
  includes it (`drafting._unseen`).
  A draft never branches on whether a word appears in text ("no urgent symptoms" has "urgent" in it): it checks a field
  or asks a yes/no question. Steps that write the final result answer in plain text.
- **In the editor:** "Describe a change" sends the open workflow as `current`. The changed version comes back unsaved,
  with **Undo change**.
- **In any agent's chat:** `workflow_create` makes the same kind of proposal. The card shows a small diagram with
  **Save & enable** and **Open canvas**.

## Runs in the conversation

A step's agent gets its task in tagged blocks (`engine.build_prompt`). People never see those: `readable.py` parses the
message into the task, what the run started with, and what earlier steps returned, and the chat draws that as a card
(`WorkflowStepMessage.tsx`). It works on messages saved before this existed. JSON is shown as tables and lists
(`ReadableValue.tsx`) and long signed links as a file name. The last step is asked to lead with a one-sentence result.

## Many users, many workers

- Every read and write is filtered by the signed-in user; ids in a workflow are checked against that user.
- Runs are claimed in Postgres (`claim_token`, heartbeats), so workers can be added and one that dies has its run picked
  up by another. Nothing about a run is kept in a process.
- The prompt rate limit is in Redis, shared by all API processes. The canvas keeps its state in the browser and the
  database, so any API process can serve it.

## Steps without an agent

A step's `type` is `agent` (the default) or one of five blocks that run in milliseconds, cost no agent turns and pass
JSON on (`apps/api/app/workflows/blocks.py`; OpenHuman parity, group 3 phase 2). Settings go in `config`. `from` is
`previous`, `input` or an earlier step's id (sequential workflows only); paths look like `rows.0.id`.

| Type | Config | What it does |
| --- | --- | --- |
| `code` | `{code}` | Python over `input`, `prev` and `steps` (earlier steps by id and name). The result is `result` or the last expression. |
| `transform` | `{from, pick?, rename?: {new: path}, template?}` | Takes a path, reshapes objects (or each item of a list), or writes a line per item with `{{field}}`. |
| `dedup` | `{from, path?, key?}` | Keeps only the items (by key) this step hasn't let through in an earlier **successful** run. Keys are sha-256 hashes in `workflow_seen`, written when the run succeeds. |
| `sub_workflow` | `{workflow_id, from}` | Runs another of the user's workflows as a child run (`trigger = "workflow"`, its own run history) and waits. At most 3 deep, never a workflow already in the chain. If the child parks for an approval, the parent parks too and wakes when the child ends. |
| `prompt` | `{from, path?, prompt, each?, fields?}` | One question to the model, without tools. With `each` it answers for every row (at most 50, 4 at a time) and adds its `fields` to the row. A field with fixed choices always gets one of them; any other may be empty. |
| `filter` | `{from, path?, where?, sort?, order?, limit?}` | Keeps the rows for which every `where` condition holds, sorts and limits them. |
| `merge` | `{how: concat\|object\|zip, from: [ids]}` | Joins earlier outputs: one list (or stacked texts), one object by step name, or item by item. |

- **If, row by row:** an `if` with `each: true` takes a list and a field condition. The Yes path gets the rows it holds
  for, the No path the others, and a path without rows doesn't run.
- **Dates in code:** `today` (YYYY-MM-DD, in the user's time zone) and `days_between(start, end)`.
- **The code sandbox** (`sandbox.py`): the code is vetted before it is saved and again before it runs: no import,
  global, with, class or async, no name or attribute starting with `_`, and no `format`/`format_map`. It runs in a
  separate isolated Python process (`-I -S`) with 3 s of CPU, a 5 s wall clock, 256 MB of memory (Linux), no file
  writes, a few open files and only safe builtins (`len`, `sorted`, `sum`, `dict`, …). Data goes in and out as JSON.
- **Where they work:** single, sequential and parallel workflows (a router or supervisor hands work to agents).
  `merge` and reading an earlier step by id need a sequential workflow. Conditions work on blocks; loops and retries
  don't.
- **Export:** a `sub_workflow` step keeps its workflow's id, so after importing into another account pick the workflow
  again.

## App steps

An app step is one job in one app: read a sheet, update a database or CRM, send a message. It is saved as an agent step
with `app`, the app's name as people say it, so conditions, JSON output, loops, retries, approvals and resuming work as
on any agent step. An agent carries it out; it is not a fixed API call. `plugins.app_scope` decides what it may use:

1. the user's own connector of that name,
2. else their API connection of that name,
3. else the marketplaces they have connected (any connector with a search-and-run tool),
4. else the step fails with "… isn't connected" and says where to connect it.

No app is named in the code: any name works. Sends and changes still wait for the user's OK.

## Mail, meeting and page triggers

A workflow with a `mail` (`sender`), `meeting` (`minutes` before) or `page` (`url`, `every_minutes`, optional
`phrase`) trigger gets a linked automation (`automations` table, owned by the Chief), kept in
`workflows.options.automation_id` and created, updated, turned off or deleted with the workflow. The existing checks
fire it: mail after each inbox sync, meetings every minute, pages every N minutes. Then `automations.service.queue_event`
sees the link and starts a workflow run (`runner.queue_from_automation`) instead of an agent job, once per event
(`WorkflowRun.meta.event_id`). The event text becomes the run's input, and steps run with `untrusted_input`. Linked
automations don't appear in Routines.

## Delivering results

`options.deliver = {on: always | success | failure, email, slack, webhook}`, sent after the run ends
(`app/workflows/deliver.py`) and recorded on the run (`deliveries`):

- **email:** only to the user's own sign-in address, through the mail Lumio sends (Resend, SendGrid or SMTP).
- **slack:** an incoming-webhook URL (`https://hooks.slack.com/…`), stored encrypted. The browser only sees a hint.
- **webhook:** a JSON POST (`workflow.run.finished`: status, output, error, link) to an https URL that resolves to a
  public address, signed with `X-Lumio-Signature: sha256=<HMAC>` using a per-workflow secret kept encrypted.
  Redirects aren't followed.

A failed delivery is recorded and never fails the run.

`deliver.channels` sends to the user's own linked channels (`whatsapp`, `telegram`, `slack`, `discord`, `email`,
`teams`, `signal`). `deliver.teams_url` posts a card to a Teams channel; it is stored encrypted and only a hint is
returned, like `slack_url`.

## Approval before a run

With `options.approve_before_run`, a run started by its trigger (schedule, webhook, mail, meeting or page) is
created as `awaiting_approval` and doesn't count toward the 3 active runs. In run history the user can **Approve and
run** or **Decline** (`POST /api/workflows/runs/{id}/decision`). Unanswered runs expire after 3 days. Runs the user
starts with Run now never wait.

## Resumable runs

A run keeps going across restarts and approvals instead of starting over or failing (OpenHuman parity, group 3
phase 1).

- **Checkpoints.** Every step record is saved when it starts and ends. A resumed run keeps the records that already
  ended (`succeeded` or `skipped`, `engine.DONE`) and runs the rest. A loop keeps the items that finished. A router keeps
  its choice. A supervisor keeps finished delegations as history and plans again from there.
- **Restarts.** While a process runs a run it writes `workflow_runs.heartbeat_at` every 30 s and on every step change.
  The worker's scheduler (`runner.recover_runs`, every 30 s) queues again any `running` run with no heartbeat for
  3 minutes, and any `queued` run nobody started for 3 minutes, and starts it. Starting is a claim
  (`UPDATE … WHERE status = 'queued'`), so two processes never run the same run. After 3 restarts a run fails with
  "interrupted".
- **Approvals inside a run.** When a step's action needs approval, its background job holds the card (as before) and
  the run **parks** as `waiting_approval` before the next step (parallel: before the merge). Parked runs don't count
  toward the 3 active runs. When that job ends (approved or declined, then finished; `jobs.service.after_terminal`
  calls `runner.step_job_finished`), the step takes the job's final reply as its output and the run is queued again,
  continuing from the next step. A failed or cancelled job fails the step. Supervisor workflows still finish as
  `needs_approval` and turn `succeeded` when their approvals are answered.
- **One request.** A scheduled workflow that asks before it runs has at most one request open: while it waits, the next
  scheduled times add none, and the waiting run is kept in step with the workflow's latest version
  (`runner._waiting_run`). Runs from webhooks, mail, meetings and pages each carry their own event and ask separately.
- **No overlap.** A scheduled run is skipped while the same workflow has a run `queued`, `running` or
  `waiting_approval` (the scheduler holds the workflow's row lock while it checks). Runs started by hand or by other
  triggers aren't blocked.

## Sharing, export and import

- **Export** (`GET /api/workflows/{id}/export`, the editor's **Export** button) gives portable JSON
  (`"format": "lumio.workflow", "version": 1`, `app/workflows/portable.py`): the name, mode, steps (role, instruction,
  condition, schema, loop, retry), the lead step, the trigger's settings and the memory, approval and budget options.
- **What an export leaves out:**
  - Secrets: webhook and delivery secrets, Slack URLs, and tokens in instructions that look like keys or passwords
    (masked).
  - The account's ids: agents travel by name, a step's chosen connectors and skills are dropped, and API connections
    travel by slug.
  - Run history and notes.
- **Import** (`POST /api/workflows/import`, the **Import** button) creates a new workflow. Agents are matched by name,
  otherwise the Chief runs the step. A webhook trigger gets a new secret.
- **Teams** (`team_workflows` table): a member shares a copy (`POST /api/teams/{id}/workflows`). Teammates see it on
  the Teams page and **Add to my workflows**, which imports it as their own, running with their agents and
  connectors. Whoever shared it, or an admin, can remove it. Sharing, adding and removing are in the team's
  activity log.

## Budgets and counts

- `options.budget.runs_per_day` caps the runs a workflow starts per UTC day (declined and expired runs don't count).
  A run past the cap is refused with a clear message.
- `options.budget.turns_per_run` caps agent turns in one run, counting steps, items, retries and delegations. Steps
  past it fail and say so.
- Agent budgets (`app/budgets`: daily or monthly dollars, daily tokens) apply to each step. A step whose agent is
  over its budget fails with the reason instead of running.
- `GET /api/workflows/stats?days=7` counts runs per workflow and status. The Workflows cards show the last 7 days,
  and the Routines page shows the period's workflow totals.

## Workflows by chat

Agents can build and run workflows in a conversation (`app/workflows/chat_tools.py`). The chat tools are in the
`workflows` group, which loads when a message mentions workflows, automations, templates, schedules or triggers:

| Tool | What it does |
| --- | --- |
| `workflow_templates` | lists templates, optionally by area |
| `workflow_list` | the user's workflows with trigger, on/off and the last run's status |
| `workflow_create` | proposes a workflow from what the user asked for in words, or from a template adapted to it |
| `workflow_update` | proposes changes, said in words, to a workflow named in chat; name and on/off directly |
| `workflow_run` | starts a run now with optional input, like Run now |
| `workflow_runs` | recent runs with each step's status and the output |

The agent only passes on the request. `drafting.py` designs, tries and checks the steps, so chat and the Workflows page
build the same way.

**New workflows are proposals** (OpenHuman parity, group 3 phase 3):

- `workflow_create` checks the workflow with the builder's own validation and saves a **draft**
  (`options.status = "proposed"`, `proposed: true` in the API). A draft is off, has no schedule, mail, meeting or page
  automation and no webhook secret, and can't run: `runner.create_run` raises `NotSaved` (HTTP 409), and PATCH with
  `enabled: true` is refused.
- The chat shows a **proposal card** (`components/WorkflowProposalCard.tsx`, a pending confirmation whose
  `preview.kind` is `workflow_proposal`): the name, trigger, mode and each step in plain words (agent and instruction,
  or what a block does), with **Save & enable**, **Open draft** and **Not now**.
- **Save & enable** approves the card's token (slug `__lumio_workflows__`, tool `workflow_enable`), which calls
  `service.enable_proposal`: the draft is turned on and its trigger armed (webhook secret, automation, next run). This
  is the only way a draft gets turned on.
- Asking for a change before saving (`workflow_update` on a draft) edits the draft at once and shows a fresh card.
- Unsaved drafts are deleted after 7 days (`service.delete_stale_proposals`, in the scheduler loop). They count toward
  the 30-workflow limit until then.

Changes to a **saved** workflow are still shown on a card first and applied only when the user confirms.

Not allowed:

- creating or changing a workflow from a scheduled task or background job;
- creating, changing or running one after content in the turn tried to give instructions.

Webhook secrets are never put in the chat; the workflow's page makes one.

Agents could already be created and changed in chat with `create_agent` and `update_agent`.

## Where the code is

| Piece | Where |
| --- | --- |
| Delivery | `apps/api/app/workflows/deliver.py` |
| Export, import, team copies | `apps/api/app/workflows/portable.py`, `apps/api/app/teams/routes.py` |
| Tables `workflows`, `workflow_runs` | `apps/api/app/models.py` (`Workflow`, `WorkflowRun`) |
| Validation, schedules, CRUD | `apps/api/app/workflows/service.py` |
| Engine (all modes) | `apps/api/app/workflows/engine.py` |
| Running a step as an agent, background runs, scheduler | `apps/api/app/workflows/runner.py` |
| Routes | `apps/api/app/workflows/routes.py` |
| Templates | `apps/api/app/workflows/templates.py` |
| Step scope | `apps/api/app/workflows/scope.py` |
| Workflows by chat | `apps/api/app/workflows/chat_tools.py` (tools registered in `app/agent/deep.py`) |
| API connections and `http_request` | `apps/api/app/api_connections/` (`service.py`, `tool.py`, `routes.py`) |
| API connections page | `apps/web/app/api-connections/page.tsx` (Profile → API connections) |
| Tests | `apps/api/tests/test_workflows.py`, `test_workflows_db.py`, `test_api_connections.py` |
| Builder page | `apps/web/app/workflows/page.tsx` (Automations → Workflows), canvas `apps/web/app/workflows/Canvas.tsx` |
| Steps without an agent | `apps/api/app/workflows/blocks.py`, `sandbox.py` |
| Proposal card in chat | `apps/web/app/components/WorkflowProposalCard.tsx` |

## Live test (6 December 2026, production)

Both workflows were created from templates on the builder page and run with made-up public data:

| Workflow | Mode | Result |
| --- | --- | --- |
| Invoice and PO reconciliation | sequential: Extract → Match → Exceptions | Succeeded in 21.6 s (12.5 s, 5.1 s and 4.0 s). Each step got the previous step's table. The exceptions report found the $10.00 unit-price variance on INV-77, the 2 extra brackets ($15.00) on INV-81, and INV-90 with no PO. |
| Social post drafting | parallel: LinkedIn, X thread and Instagram → Merge | Succeeded in 10.0 s. The three branches started within 1 ms of each other and took about 4.3 s each. The merge step returned one consistent draft per channel. |

Run history showed every step's status, time, output and a link to its conversation.

### Phases 2-6 (6 December 2026, production)

| What | Result |
| --- | --- |
| Router (Support request router) | Routed a double-charge email to Billing (8.6 s) and a webhook HTTP 500 report to Technical. The other steps showed as skipped, with the reason recorded. |
| Supervisor (Research brief) | Succeeded in 23.9 s: researcher, analyst and writer, then the supervisor's brief. The first plan had text after its JSON and fell back to giving each worker its own step once. Decisions now take the first JSON object (PR 330). |
| API connection and memory | A public demo API (jsonplaceholder) passed **Test with GET**. A step called `http_request:demo-todos` and reported todo 3 correctly, and the workflow saved a note for its next run. |
| Conditions, JSON output, loops (Vendor follow-ups) | Succeeded in 17.3 s: JSON listing 3 overdue vendors (Contoso, which had replied, left out), the condition passed, and one draft per vendor ran in parallel. |
| Approval before a run and delivery | A webhook run waited as *Waiting for your OK*, ran once approved, and the signed webhook delivery got HTTP 200. |
| Export, import and counts | The export had no secrets or delivery URL. The import made a new copy with a new webhook secret. The 7-day counts were correct. |
| Layout | No element wider than the screen at 375 px, 768 px and 1366 px on Workflows, Templates, the editor, Teams, Routines and API connections. Checkbox overlap and phone overflow fixed in PR 329. |

## Phases

All six phases are done and live-tested (PRs 321-330). OpenHuman parity (`docs/OPENHUMAN_PARITY.md` group 3) adds:

| Parity phase | Status |
| --- | --- |
| 1. Resumable runs (restart recovery, park on approval, schedule lock) | Live (tested 19 Dec) |
| 2. Code, transform, dedup, sub-workflow and merge steps | Live (tested 19 Dec) |
| 3. Proposal card from chat | Live (tested 19 Dec) |
| 4. Canvas in the editor | Live (tested 19 Dec) |
| 5. Composio app-event triggers | Not planned for now |

1. **Done (PR 321), live-tested: workflows, phase 1.**
   - Single, sequential and parallel-with-merge modes.
   - Manual, schedule and webhook triggers.
   - Run history with per-step output.
   - 13 templates.
   - Builder page on web and desktop.
2. **Done: router and supervisor.**
   - `router`: a small-model call picks one step from the step names and roles; the choice and its reason are
     recorded on the run.
   - `supervisor`: rounds of small-model planning hand tasks to workers (at most 6 per run, parallel within a
     round), then the supervisor's agent writes the final answer.
   - Both show their decisions in run history. Two new templates: Support request router and Research brief.
3. **Done: building blocks per step.**
   - Saved HTTP API connections (see *API connections* below), called by agents with the `http_request` tool.
   - Each step can be narrowed to chosen connectors, API connections and skills (`step.scope`), below its agent's own.
   - Workflow memory: with `options.memory` on, a finished run updates up to 12 short notes, and every step of the
     next run sees them as data.
4. **Done: conditions and data passing** (see *Conditions, structured output, loops and retries* below).
5. **Done: more triggers and outputs** (see *Mail, meeting and page triggers*, *Delivering results* and *Approval
   before a run* below).
6. **Done: sharing and operations** (see *Sharing, export and import* and *Budgets and counts* below).

### Public JSON and reusable analysis

Choose HTTP API for a public HTTPS endpoint. Use a connector for authenticated sources. Add a Code step to join, calculate or validate the JSON using prev, steps by name or ID, and run_id. The script is saved with the workflow and runs in the restricted Python subprocess on each invocation. An agent step remains available for tools and computer use, including the configured E2B fallback. A failed API write never switches to a computer to replay the request.

A GET accepts a JSON array or object up to 4 MB. The Code step accepts up to 1.6 million serialized characters and emits up to 400 KB. Use a Transform step or request fewer fields at the source for oversized inputs. Public API steps reject redirects and nonpublic addresses. Responses are saved in workflow history, so avoid secrets and sensitive data.

POST and PATCH require a review of the exact payload. Batches accept up to 200 entries with distinct string keys and object bodies, with a numeric id for URLs ending in /{id}. The optional PATCH verification records a fresh GET as fresh alongside response. Compare the expected fields in a later Code step. Resume retries a failed read from its checkpoint. When the result of a write is uncertain, check the destination before retrying. The retail example uses DummyJSON simulations.

### Automatic JSON collection and worker scripts

Existing agent steps with literal public HTTPS GET sources, JSON instructions and a responses/errors schema can collect up to eight endpoints concurrently (four active per process). The worker validates public addresses, pins DNS, rejects redirects and omits sensitive response headers. Each source is limited to 1.5 MB, with a combined limit of five million characters. An unsuccessful required source fails the step. Resume retains successful sources. Simple public JSON reads also support an instruction such as `Fetch JSON from https://example.org/data`.

A following stable-ID deduplication and join step can operate directly on the saved responses. Each source must expose one nonempty array of records with IDs. Links use exact ID matches with fields like postId or post_id. Per-record text analysis can consume the matching text and related evidence in batches. Model calls still incur usage charges. For other layouts, use explicit API and Code steps. Use connectors for authentication and approval gates for writes.

On supported Linux hosts the shared run_code tool routes self-contained calculations and simple literal requests.get(...).json() assignments through a restricted subprocess and a separate HTTP reader. The worker_json tool accepts public URLs present in the request, exposing parsed data as responses in the same order. Scripts must print a result or set result. Desktop-local sessions keep their routing. Files, packages, GUI work and unsupported programs retain the existing computer path. Avoid retrying a failed collection through a computer merely to bypass an HTTP error.

### Shared execution planner

Checkme evaluates the current instruction on each run. Existing definitions need no migration.
A complete request like `Fetch JSON from https://dummyjson.com/products?limit=5 and count products`
uses public HTTP and worker aggregation. Other examples include `Calculate 15 * 6`,
`Sum products.price from previous step` (structured workflow data), and `Run Python: print(sum([1, 2]))`.
The Python subset uses the restricted worker subprocess. Literal public GETs are collected outside it.
Ambiguous instructions, custom agent constraints, approvals and continuations stay with their normal executor.
An event can take the shortcut only for its saved action with an unchanged condition and a verified match
or no condition. Desktop preferences take precedence for jobs. Unsupported tasks retain existing computer
routing including E2B where configured. Failed reads are reported without replaying the request on a computer.

### Whole tables and scripts inside Lumio

A paged table over `BIG_TABLE_ROWS` reaches the model as a sample. `aggregate_result` and `group_records` read its
other pages themselves, once per turn, and total every row (`app/agent/table_store.py`; pages stay compressed in
memory). `compute_table` runs the agent's own Python over those rows in the restricted worker process: no network,
files or imports, 10 s of CPU and 256 MB. The cloud computer is only for packages, charts and files.

Tool choice and question type are the model's: no list of business words picks a tool, hides one, or judges an answer.
Search shows its best matches and the names of every other known read (`also_available`).

### Connector discovery and execution

Agent turns in chat, workflows, scheduled jobs and events share the scoped connector catalog.
Search normally returns five ranked actions and can surface up to twelve for multi-part requests, plus applicable gateway guidance. The first two actions
can include compact schemas. Ask for `get_tool_schema` on demand or use `search_tools` with
`broad=true` to expand results in pages of 25. Search individual capabilities or scope a follow-up to one connector for deeper coverage. Only successful read selections can influence the ten-minute
ranking cache. Cache identity includes the account, agent, connector IDs, toolkit assignments,
query and eligible candidates. Current permissions and confirmation checks still apply.

Compare only mode samples at most one ambiguous read search per turn. It compares anonymized
choices using provider and tool names and overlapping search terms. It never authorizes or
selects the action. A missing or low-quality prediction has no effect on execution.

Use “Find the best read-only tool for finding calendar events. Return only the tool name.”
to search the catalog without requesting records. “Count up to 5 recent Gmail and Outlook inbox
messages.” counts at most five from each uniquely resolved account. It does not count the entire inbox.

For explicit bounded aggregation, use a saved instruction like the following with your own slugs.

```text
Aggregate connector reads: {"operation":"sum","reads":[{"connector_slug":"shop","tool_name":"list_orders","args":{},"field":"orders.amount"},{"connector_slug":"wholesale","tool_name":"list_orders","args":{},"field":"orders.amount"}]}
```

The agent can also use `aggregate_connector_reads`. It accepts one to four distinct connector and tool pairs per batch, including multiple tools from the same account,
indexed read-only MCP tools with unambiguous read names or supported built-in mail/calendar reads.
Count, sum, min, max and average operate on returned arrays. Pagination markers, missing fields
and incomplete results stop aggregation. Gateway execute, writes and unsupported connectors
remain on their normal path. Only known built-in reads retry a transient connection/read timeout once.
An unanswered write is never automatically replayed by the planner.

Quality → Cost savings shows scoped search volume, text reduction, observed selections,
comparison charges and provider spend. The latter attributes the whole tracked run to one
provider, catalog or mixed, including any unrelated steps. These figures overlap execution totals.
Chat search counters are included. Chat spend is outside the four-feature ledger.
Agreement is descriptive and does not establish business correctness.

Connector membership and assignments are refreshed at discovery and checked again at
schema lookup and execution. Removing, disabling or replacing a connector during a turn
invalidates previous candidates. A changed account must be discovered again. Newly connected
MCP tools become searchable when the normal catalog sync completes. Remote schema changes
need a catalog sync. Retrieved candidate names and prediction IDs never authorize a call.
Broad discovery ranks up to 400 local hits per search. For larger catalogs, refine the capability
or search a specific connector. Provider-side result limits still apply.

### Multi-tool reads and cost review

Eligible short analytics, email and calendar requests search the agent’s scoped index.
Catalog ranking also covers other requests and gateway families as tools are discovered.
Compare only asks for a primary read and optional supporting read at most once per
turn context. Predictions grant no permissions and never reorder the local selection.
A cache hit, insufficient candidates, or a disabled comparison can skip that request.
Identical eligible MCP reads share a result within a turn until a write invalidates it.
Table totals describe returned rows only. Check filters, pagination and overlapping
metrics before interpreting them.

In Quality, open Cost savings and Recent executions for the request ID, comparison
status, suggested and successful tools, and metered cost estimates. Chat history
before deployment has no retrospective comparison record.

## Checks on connector answers

Code notes only what a response states about itself: more pages, ignored filters, a sample, other dates
(`app/agent/coverage.py`). It never decides what a word means. When a source reports an argument back under another
value (`sale` sent, `sold` back), the model gets both as `source_labels` and judges. A gap adds one line to the reply.
It never replaces what the model wrote, blocks a report, or hides the rows. Dates sent under a name the source ignores
are sent again under its own names (`arg_repair.py`), including when it lists its dates in a `filters` block.
