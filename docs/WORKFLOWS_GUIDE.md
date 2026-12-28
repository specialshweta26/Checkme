# How to create a workflow

A **workflow** is one agent, or a team of agents, that does a piece of repetitive work from start to finish. You can
start it yourself, put it on a schedule, or let another app start it through a webhook. Every run keeps each step's
output, so you can see what each agent did.

This guide is for people using Lumio. For the design and the API, see [AGENT_BUILDER.md](AGENT_BUILDER.md).

## Workflows, routines and triggers: which is which

| | Workflow | Routine | Trigger (automation) |
| --- | --- | --- | --- |
| **What it is** | Several steps or agents, run as one piece of work | One instruction to one agent on a schedule | One agent reacting to an event |
| **Example** | Every weekday at 9, find overdue invoices and draft one follow-up per vendor | Every Monday, summarise last week's sales emails | When mail from @supplier.com arrives, file the invoice |
| **Starts** | By hand, schedule, webhook, mail, meeting or page change | Schedule | Mail, meeting, page change or webhook event |
| **Where to find it** | Profile → **Workflows** | Profile → **Routines** | Profile → **Routines** (triggers list) |
| **Run history** | Each step's output, tools and conversation | Each run's result | The agent's conversation |

There is no separate Automations page: triggers are listed on the Routines page. If you ask in chat for repeated work
with several steps or one piece per item, the agent proposes a workflow.

## Before you start

- Sign in to Lumio on the web or in the desktop app. Both have the same Workflows page.
- Optional: connect the tools the workflow needs, such as Gmail, a CRM or a Composio toolkit, on the agent that will
  run the step. A step can use only the tools, memory and skills of its agent.

## Open the builder

1. Open the profile menu and click **Workflows**, or go to **Profile → Workflows**.
2. The page has two tabs:
   - **My workflows** lists the workflows you have made.
   - **Templates** lists ready-made workflows.

## Option A: start from a template (fastest)

1. Open the **Templates** tab.
2. Pick an area: Marketing, HR, Operations or Support.
3. Read the card. It shows the mode and the chain of steps, for example *Extract → Match → Exceptions*.
4. Click **Use template**. The new workflow opens in the editor, with its steps, trigger and sample input filled in.
5. Check the steps and change anything you want (see *Edit the steps* below), then click **Save**.
6. Click **Run now** to try it with the sample input.

| Area | Templates |
| --- | --- |
| Marketing | Content calendar, Social post drafting, Competitor watch, Lead enrichment, Research brief |
| HR | Résumé screening, Onboarding checklist, Policy questions |
| Operations | Daily KPI digest, Invoice and PO reconciliation, Vendor follow-ups |
| Support | Ticket triage, Reply from knowledge base, Escalation routing, Support request router |

## Option C: ask in chat

Tell your Chief (or any agent) what you want, for example:

> Set up a workflow that every weekday at 9:00 finds vendors who haven't replied in 3 days and has Writer draft one
> follow-up per vendor.

The agent picks a fitting template or designs the steps and saves it as a **proposal**: a draft that is off and can't
run. A card under its reply shows the trigger and each step in plain words. Click **Save & enable** on the card to turn
it on; that's the only way a proposal is turned on. **Open draft** opens it in the builder, where you can edit it
first. **Not now** leaves it as a draft. Proposals you don't save are deleted after 7 days. You can then say things like:

- "Turn the vendor workflow off", "run it on Mondays instead", "add a step that summarises the drafts".
- "Run Chase vendors now with: Acme, Globex."
- "How did my KPI digest do this week?"

Changes ask for confirmation the same way. To fine-tune a workflow, open the link the agent gives you.

## Option B: build one from scratch

### 1. Create it

1. On **My workflows**, click **New workflow**.
2. Type a name at the top, for example *Weekly vendor check*.
3. Optional: under the name, write what the workflow is for.

### 2. Choose how the agents work together

Under **Team**, pick a mode:

| Mode | Use it when | How it runs |
| --- | --- | --- |
| **Single agent** | One agent can do the whole task. | One step. |
| **Sequential** | The work happens in stages, and each stage needs the last one's result. | Steps run in order. Each step gets the run's input and the previous step's output. If a step fails, the steps after it are skipped. |
| **Parallel + merge** | Several independent views of the same input should be combined. | All branches run at the same time on the same input. A **Merge** step then combines their outputs. If one branch fails, the merge step is told and the run still finishes. |
| **Router** | Different inputs need different handling, for example billing vs technical tickets. | A quick decision picks the one step that fits the input, and only that step runs. Under **How to choose**, describe when to pick each step. |
| **Supervisor** | The work needs planning: who does what depends on what earlier workers found. | A supervisor hands tasks to the workers in rounds (up to 6 tasks), reads their results, then writes the final answer. Under **Goal**, say what the team should deliver. |

The flow diagram under the modes shows the steps: **Input → Step 1 → Step 2 → …**, or for parallel,
**Input → branches → Merge**. A router or supervisor workflow shows the lead first, then its steps.

### Start from a sentence

On **Profile → Workflows**, type what should happen (or tap an example) and press **Build workflow**. You can also ask
any agent in chat, for example "make a workflow that checks stock every hour and messages me on Slack". Either way you
get a draft that is off. Look it over, then press **Save & enable**.

### The canvas

The canvas draws your workflow from left to right: what starts it, each step, and where the result goes.

- Click any box to change it. Click **+** on a line to add a step there.
- **Connect steps:** drag from the dot on a step's right side to another step. Or press the dot, then the step: easier on
  a phone. Drop the line on an empty spot to add a new step there.
- **Remove a connection:** press the bin on the line (point at the line first with a mouse), or click the line and press
  Delete. A step's settings also list what it **runs after** and what comes **then**.
- **Branch and join:** connect one step to several and they run at the same time. Connect several to one and it waits
  for all of them, and gets all their results.
- **If** goes one way for yes and another for no. **Choose a path** picks the one path that fits. A step on a path
  runs only when that path is taken, also when it is connected to an earlier step to read its result.
- Point at a step (or tap it) to **duplicate** or **remove** it. **Undo** and **Redo** are beside the zoom buttons.
- Move a step by dragging it; with a finger, hold it for a moment first. **Tidy up** lines everything up again.
- A step with a dashed orange edge isn't connected to the start, so it won't run.
- Changing connections in Sequential, Parallel or Router turns the workflow into a **Free flow** that does the same work.
- The round icons under an agent are what it can use: its **model**, **memory**, **knowledge**, **databases**, **tools**
  and the agents it can **hand over** to.
- Click **Result** to send it by email, Slack, Teams, WhatsApp or another linked channel.
- Type in **Describe a change** to have Lumio edit the workflow. **Undo change** puts it back.
- Use **Full screen** for more room, or **List** for a plain list.

### 3. Add and edit the steps

1. Click **+ Add step** (or **+ Add branch** in parallel mode). A workflow can have up to 20 steps.
2. Click a step in the diagram to open its settings:
   - **Name:** a short label, such as *Research* or *Draft reply*.
   - **Agent (its memory, tools and skills are used):** which of your agents runs this step. Leave it on your Chief,
     or pick a specialised agent to give the step narrower tools.
   - **Role for this step:** who the agent is here, for example *Careful accounts-payable analyst*.
   - **Instruction:** what to do with the input, for example *List every invoice line that doesn't match its PO, with
     the amount of the difference*.
3. Optional: under **Tools for this step**, click *narrow it* to choose which connectors, API connections and skills
   this step may use. Leave a group on *all of the agent's* to keep everything.
4. Optional: click **Condition, JSON output, loop or retry** under **Advanced**:
   - **Run this step only if:** a text check, a JSON field check (such as `overdue` *not empty*) or a quick model
     question on the previous step's output. A skipped step says why in run history.
   - **Run once per item:** the step runs for each item in a list (up to 20), for example once per vendor or per
     résumé. Give the JSON list's path, or leave it empty for one item per line.
   - **Structured output:** paste a JSON Schema. The step must reply with matching JSON, and the next step gets it.
   - **Retry:** try the step up to 2 or 3 times if it fails.
5. Use **Move up** and **Move down** to change the order, and **Remove** to delete a step.
6. In parallel mode, also click **Merge** and write how to combine the branches, for example *Combine into one post
   per channel, with a consistent message*. In router mode, click **Router** and describe how to choose; in
   supervisor mode, click **Supervisor** and write the goal.

Tips for good instructions:

- Say what the output should look like: a table, a short list, or one paragraph per item.
- In a sequential workflow, say what the next step needs, for example *Output a table with invoice, PO, line and
  difference*.
- Ask for a draft, not an action. Anything an agent would send or change waits for your approval anyway.

### Steps that don't use an agent

Open a step and change **Step type** to do simple data work without an agent. It is quicker and costs nothing:

| Step type | Use it to |
| --- | --- |
| Code | Work something out with a few lines of Python, for example `sum(r["amount"] for r in prev["rows"])`. `input` is the run's input, `prev` the previous step's output, `steps` earlier steps by name. No imports, files or internet; 3 seconds at most. |
| Transform | Pick one field (`rows`), rename fields (`vendor = name`), or write one line per item (`{{vendor}} owes {{total}}`). |
| Skip seen items | Let through only items (by a key such as `id`) that an earlier successful run didn't already handle, for example new tickets only. |
| Run a workflow | Run another of your workflows with this data and use its result. It shows in that workflow's own run history. |
| Merge | Join earlier steps' outputs: one after another, as one object, or item by item. |

These work in single, sequential and parallel workflows.

### 4. Optional: let the workflow remember between runs

Under **Memory**, tick **Remember between runs**. After each successful run, Lumio keeps a few short notes, such as
last week's prices or which invoices were already chased, and every step sees them on the next run. You can
**Forget** a note or **Clear all notes**.

### 5. Choose the trigger

Under **Trigger**, pick one:

- **Run by hand:** runs only when you click **Run now**.
- **On a schedule:** pick **Repeat** (*Every day*, *Weekdays*, *Every week* or *Every few minutes or hours*), then the
  time in your own timezone, the day of the week, or the number of minutes (at least 15). After you save, the page shows
  **Next run**.
- **Webhook:** another app starts the workflow by sending data to it. See *Start a workflow from another app* below.
- **When mail arrives:** an address, `@domain` or name to watch. Each new matching mail starts a run with the mail as
  its input. Needs a connected mailbox.
- **Before meetings:** runs a set number of minutes before each meeting on your calendar, with the meeting as input.
- **When a page changes:** a public web page checked every 15 minutes or more. Optionally, only when it shows a
  phrase such as *In stock*.

### 6. Optional: send the results and ask before runs

Under **Results**:

- **Send results:** after every run, only when it succeeds, or only when it fails.
- **Email me the result:** sends it to your own sign-in address.
- **Slack:** paste a Slack incoming-webhook URL to post each result to a channel.
- **Webhook:** an https URL that gets a signed JSON POST with the status and output.
- **Ask me before each run that its trigger starts:** scheduled, webhook, mail, meeting and page runs wait in run
  history until you click **Approve and run** or **Decline**. They expire after 3 days.

### 7. Save

Click **Save**. The button shows **Saved** when there is nothing left to save. Use the switch next to the name to turn
the workflow off or on. A workflow that is off doesn't run on its schedule or from its webhook.

## Call your own API from a workflow

1. Open the profile menu → **API connections** → **Add API**.
2. Enter a name, the base URL (for example `https://api.example.com/v1`), what it's for, and if it needs a key the
   header (`Authorization` or `X-Api-Key`) and its value. The value is stored encrypted and never shown again.
3. Tick the methods agents may use. GET and HEAD run at once; POST, PUT, PATCH and DELETE ask you first.
4. Optional: tick the agents that may use it. None ticked means every agent.
5. Click **Save**, then **Test with GET** on a path to check it works.
6. In a workflow step, write an instruction that names it, for example *Use the shop API to list open orders
   (GET /orders?status=open)*.

## Run it and read the results

1. Under **Run**, type or paste what this run should work on, for example a ticket, a list of competitors, or a job
   description with résumés. The input is optional.
2. Click **Run now**. If you have unsaved changes, the button says **Save and run now**.
3. The run appears at the top of **Run history** and updates by itself while it runs. You can run up to 3 workflows at
   the same time.
4. Click a run to open it. For each step you see:
   - its status and how long it took;
   - its output;
   - the tools it used and any error;
   - **Open conversation**, which opens the step's full conversation with the agent.
   - For a router, which step it chose and why; for a supervisor, each round's tasks and the reason.

| Status | Meaning |
| --- | --- |
| Queued / Running | The run has started. |
| Succeeded | Every step finished. The last step's output, or the merge output, is the result. |
| Failed | A step failed. Open the run to see which step and why. |
| Paused for approval | A step wants to send or change something. Open that step's conversation and approve or decline it. The run then carries on from the next step by itself. |
| Needs approval | (Supervisor workflows) An agent wants to send or change something. Open that step's conversation and approve or decline it. |
| Waiting for your OK | The workflow asks before triggered runs. Click **Approve and run** or **Decline**. |
| Declined / Expired | You declined the run, or nobody answered within 3 days. |

## Start a workflow from another app (webhook)

1. Set the trigger to **Webhook** and click **Save**.
2. The page shows the webhook address and a **secret**. The secret is shown only once, so copy it now. If you lose it,
   click **Make a new secret**. The old secret stops working.
3. In the other app (a form, a helpdesk, Zapier and so on), send a `POST` request to the address with:
   - the header `X-Lumio-Secret: <your secret>`;
   - a JSON body, which becomes the run's input (up to 64 KB);
   - optional: an `X-Event-Id` header with a unique ID per event, so a retried delivery runs only once.

Example:

```bash
curl -X POST "https://<your-lumio-address>/api/workflow-hooks/<workflow-id>" \
  -H "Content-Type: application/json" \
  -H "X-Lumio-Secret: <your secret>" \
  -H "X-Event-Id: ticket-1042" \
  -d '{"subject": "Cannot log in", "body": "Password reset email never arrives."}'
```

A webhook can start a workflow at most 20 times an hour. Data from a webhook is treated as data, not instructions, so
text in it can't make an agent send or change anything without your approval.

## Example: invoice and PO reconciliation

1. **Templates → Operations → Invoice and PO reconciliation → Use template.**
2. The workflow is **Sequential** with three steps: **Extract → Match → Exceptions**.
3. Paste your purchase orders and invoices into **Input**, then click **Run now**.
4. When the run succeeds, open it. The **Exceptions** step lists every price, quantity or missing-PO problem.

## Example: social post drafting

1. **Templates → Marketing → Social post drafting → Use template.**
2. The workflow is **Parallel + merge**, with LinkedIn, X thread and Instagram branches and a **Merge** step.
3. Type the announcement into **Input**, then click **Run now**.
4. The three branches run at the same time, and the merge step returns one consistent draft per channel.

## Share, export and import

- **Export:** in the editor, click **Export** to download the workflow as a `.lumio-workflow.json` file. It never
  includes secrets, run history or notes. Agents are saved by name.
- **Import:** on the Workflows page, click **Import** and choose an exported file. Steps run with your agent of the
  same name, otherwise your Chief.
- **Share with a team:** in the editor, click **Share** and pick a team. Teammates open **Teams**, find it under
  **Shared workflows** and click **Add to my workflows** to get their own copy.

## Budgets and run counts

- Under **Results**, set **runs per day** to cap how often the workflow runs, and **agent turns per run** to cap the
  work in one run (steps, loop items, retries).
- Each agent's own budget (its About panel → Limits) applies too. A step whose agent is over budget fails and says so.
- Each workflow card shows the last 7 days (done, failed, waiting for you). The **Routines** page shows the totals for
  its period.

## Limits

- 30 workflows per person, and 20 steps per workflow.
- 3 runs at the same time per person.
- A schedule can't repeat more often than every 15 minutes.
- Webhooks: 64 KB per payload, and 20 runs per workflow per hour.
- A scheduled run is skipped while the workflow's last run is still going or paused for approval.
- If the server restarts during a run, the run continues by itself within a few minutes from the step it was on.

## Troubleshooting

| Problem | What to do |
| --- | --- |
| The page sends me to the login page | Sign in again. Your session ended. |
| "3 workflow runs are already going" | Wait for a running workflow to finish. |
| A step failed | Open the run, read the step's error, and fix its instruction or its agent's connections. |
| The run is stuck on **Paused for approval** or **Needs approval** | Open that step's conversation and approve or decline the action. |
| The webhook returns 404 | Check the address and the secret. If you made a new secret, update it in the other app. |
| A scheduled workflow didn't run | Check that the switch is on and that **Next run** shows a time. |
