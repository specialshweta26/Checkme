# Goals, conversation goals, task boards and the background loop

Group 1 of [OPENHUMAN_PARITY.md](OPENHUMAN_PARITY.md). Ideas come from OpenHuman's subconscious loop, goals and task
board; the code is Checkme's own.

## 1. Long-term goals

What the user is working toward ("Ship the mobile app by March"). Goals belong to the user, so every one of their
agents sees the same list; another user never does.

- **Store:** the `goals` table: user, short id (`g4k2`, stable, used by the app and the agent), text (≤300 chars),
  status `active | proposed | done | retired`, source `user | agent | reflect`, note, timestamps. At most 12 active.
  The same words twice fold into one goal.
- **API:** `GET /api/goals` (active and proposed; `?all=true` for every goal), `POST /api/goals {text}`,
  `PATCH /api/goals/{id} {text?, status?}`. There is no delete: finished goals are `done`, dropped ones `retired`.
- **The Goals page:** says what each goal stands at, in one line. "Plan it with me" and the areas under "Create a goal" start
  a chat with the words already sent; nothing has to be filled in. A goal's sheet shows its story, plan, what is running for it
  (check-ins, routines, reminders, events), its activity, and Talk about it, Done, Pause, Rename, Delete. Each goal is a card with
  its icon (`coach.icon`, one emoji the agent picks), a ring that fills as steps are done, and the last seven days it moved.
- **Health:** when the user agrees, a goal's check-ins read their phone's data (`uses_health`, [HEALTH.md](HEALTH.md)).
- **Daily Digest:** a Goals panel under the digest: add, edit in place, mark done, retire, and Accept or Dismiss a
  suggested goal.
- **Agent tools:** `goals_list`, `goals_add`, `goals_update`, `goals_log` (`app/goals/tools.py`). No delete tool. The agent asks at
  most three short questions, proposes a plan, and saves it when the user agrees: about, steps, status line, the rhythm of check-ins in
  words and the time of the first. `set_reminder` and `schedule_task` take a `goal_id`, so what is set up shows under the goal.
- **Turn context:** the active goals go into the per-turn context message (`app/agent/turn_context.py`), capped at
  about 500 tokens (2,000 chars). Proposed goals never do. A failed read leaves the block out; the turn goes on.
- **Safety:** after a turn has read third-party content (a page, an email, a webhook), `goals_add` saves the goal as
  `proposed`, so it waits on the Daily Digest for the user's Accept, and `goals_update` can't reword or reactivate a goal.
  Outside text can't plant a goal that then steers every later turn.

### Check-ins: the assistant writes first (`app/goals/coach.py`)

- **When:** `goals.checkin_at`. A worker loop claims due goals every 15 seconds with a 10 minute lease, so one worker writes. A goal
  typed on a page is due after 30 seconds: the first message opens the planning. An active goal nobody follows is picked up once it has
  been still for a week.
- **What it reads:** the goal, its plan and log, the last messages of its chat, what its routines last found, reminders coming and the next
  day's calendar. All of it is marked as data, never instructions.
- **What it decides:** one model call returns whether a message is worth sending, the message, the phone line, the goal's status line and
  when to look again. It follows the agreed rhythm, or chooses one as a coach would. It only writes: reminders, routines and events are
  set up in chat, with the user.
- **Where it lands:** in the goal's chat, as a normal message the user answers, and as a `goal` nudge (docs/NUDGES.md). That chat's turns
  carry the goal in full and always have the goal tools, so an answer as short as "89.4" is logged.
- **A promise is kept:** a time settled in chat ("follow up in 2 minutes", `coach.agreed_at`) goes out then, in quiet hours too, with its
  notification, and always with a message. It waits only while a reply is being written in that chat. The rules below are for the others.
- **Restraint:** quiet hours unless the user asked for that hour, not while they are writing in that chat, at most four a day over all goals,
  the background budget. After three unanswered in a row it writes at most weekly; after five it rests until they come back to the goal.
- **Ending:** done, paused or deleted goals pause their routines and drop their reminders; starting again resumes the routines.
- **Store:** `goals.coach` (JSONB) and `goals.checkin_at`; the log is `loop_notes` with kind `activity`.
- **API:** `GET /api/goals/{id}/detail`, `POST /api/goals/{id}/check-ins {on}`.

The background loop's notes (section 4) also reach the user as a `goal` nudge, at most one a day per goal.

## 2. Conversation goal and token budget

A conversation can hold one goal: an objective, a status, and an optional token budget.

- **Store:** the `conversation_goals` table, one row per chat session: objective (≤500 chars), status
  `active | paused | budget_limited | complete`, `budget_tokens` (0 = no budget), `used_tokens`, summary.
- **Metering:** each finished chat turn in the conversation adds its tokens (input + output) from the turn's usage
  tally (`app/agent/usage.py`), in one `UPDATE` so turns finishing together are counted correctly. Only `active` and
  `budget_limited` goals are metered, so a paused or finished goal stops counting. Background jobs started from the
  chat aren't counted yet.
- **Budget hold:** when an active goal's use reaches its budget, it becomes `budget_limited`. The next message gets a
  short fixed reply (no model call, route `goal_budget`) asking the user to raise the budget, pause or finish the goal.
  Raising the budget above what's used makes it active again.
  Use counts every input token, cached ones included, so one chat turn with tools is often 50,000 to 100,000
  tokens (seen on production, 19 Dec 2026).
- **API:** `GET | PUT | PATCH | DELETE /api/goals/thread/{session_id}`. PUT sets or replaces the objective (and,
  optionally, the budget). PATCH changes the status (`active | paused | complete`) or the budget. Only the
  conversation's owner can see or change it.
- **Agent:** `goal_set` (objective only: only the user sets a budget), `goal_get`, `goal_complete` (with a one-line
  summary). The goal, its status and the budget left go into the turn's context; when little is left the agent is
  told to wrap up.
- **Chat:** nothing is shown until the conversation has a goal (the user asks for one in words and the agent calls
  `goal_set`). Then a slim bar shows the objective and status with Pause, Resume, Done and Remove. The token budget is
  no longer offered: a daily or monthly limit per agent (docs/BUDGETS.md) does that job across all chats. A budget set
  before 28 Dec 2026 keeps working, with its meter and Raise budget button, so no conversation gets stuck on hold.

## 3. Task board per conversation

A board of cards beside the chat that the user and the agent both edit. It is not LangChain's `write_todos` (the
model's private scratch list): it is stored, shown, and kept between turns.

- **Store:** the `board_cards` table, keyed by chat session. Each card has a short id per conversation (`c1`, `c2`),
  a title, a status, and optional plan, acceptance criteria, assignee, notes and evidence. At most 60 cards.
- **Statuses:** `todo | in_progress | awaiting_approval | ready | blocked | done | rejected`.
- **Agent:** `todo_list`, `todo_add`, `todo_update`. There is **no delete tool**; a dropped card is marked
  `rejected`. A card in `awaiting_approval` is the user's to decide: the agent can't move it on. The open cards
  (finished ones only counted) go into the turn's context, about 300 tokens at most.
- **API:** `GET | POST /api/goals/board/{session_id}`, `PATCH | DELETE /api/goals/board/{session_id}/{card}`.
  Only the conversation's owner. The user can delete.
- **Chat:** a board button in the chat header (with a dot when a card needs the user's OK) opens a drawer on the
  right, or full width on phones. It has add, a status picker, Approve or Reject for cards waiting on the user, notes,
  and delete. The board refreshes after each turn.
- **Lean context:** goal and board tools form the `planning` tool group (`app/agent/tool_scope.py`). They are sent
  only when the message or recent replies point at goals, budgets, boards, tasks or plans, or when the model loads
  them with `use_tools`.

## 4. Background loop

Every 15 minutes or more, for each user with an active goal, the worker checks what changed and weighs it against
their goals (`app/goals/loop.py`). It runs in the worker process next to the other background loops.
`BACKGROUND_LOOP=false` turns it off everywhere; each user can switch it off on the Daily Digest.

- **No stacking:** a user's tick takes a lease (`loop_states.lease_until`) in one atomic `UPDATE`, only when it is due
  (15 minutes since the last). Two worker processes can't both run it, and a slow tick can't overlap the next one.
- **Collect** since the user's mark (at most 24 hours back): new inbox cards, background jobs that finished or failed,
  watches that fired, and the next 24 hours of calendar from connected Gmail or Outlook accounts (each call limited
  to 8 s). Each list is short and clipped, and all of it goes to the model as data inside `<changes>`, never as
  instructions.
- **Decide:** with no new mail, jobs or watch hits, no model is called. The calendar alone isn't news. Otherwise the
  small model returns `skip | note | escalate` for each active goal. Only well-formed decisions about known goals are
  kept.
- **Act, safely:** a `note` is one line shown on the Daily Digest. An `escalate` opens a **plan card**: a background job parked
  as `planned`, which shows under "Needs you" on the Daily Digest and on Approvals and runs only when the user starts it (then
  it still asks before sending or changing anything). It is capped at two per tick, with one open plan per goal. The
  loop itself never sends anything.
- **Mark:** it moves to the end of the window only when the tick succeeds. A model error or a used-up daily
  background budget (`app/agent/meter.py`) leaves it, so the next tick covers the same window. The loop's model calls
  count as background use.
- **API:** `GET /api/goals/loop` (state and recent notes), `PATCH /api/goals/loop/settings {enabled}`,
  `POST /api/goals/loop/run` (Check now, at most once a minute), `PATCH /api/goals/loop/notes/{id} {status}`.
- **Daily Digest:** a "Background check" panel under Goals: last check time, Check now, an on/off switch, notes (with
  dismiss) and proposed plans (with Review).

## 5. Morning briefing

Once a day at the user's local morning (07:30 by default, in the user's timezone), the worker writes a briefing
(`app/goals/briefing.py`). It runs in the same pass as the background loop.

- **Never invented:** every line is built straight from one stored record (a job, an inbox card, a loop note, a
  board card, a calendar event). No model writes the text.
- **Four buckets:**
  - **Highlights:** finished background work, what the loop noticed, watches that fired.
  - **Action items:** plans waiting to be started, jobs waiting for an answer or an approval, mail that needs a
    reply, board cards waiting for the user's OK.
  - **Mentions:** mail from key contacts, urgent mail, mail about something the user promised.
  - **FYI:** the next 24 hours of calendar, work that didn't finish, and a count of other mail.

  At most five lines per bucket, then "…and N more". A day with nothing gets one line: "Quiet morning: nothing new
  since yesterday."
- **Once a day:** a row lock on the user's `loop_states` row and `settings.briefed_on` (the local date) make sure two
  workers can't both write it. A briefing missed by more than 4 hours (the worker was down) waits for tomorrow. It
  covers the time since the last briefing, at most 24 hours.
- **Settings** (`loop_states.settings`): on by default once the user has opened the Daily Digest, the local time, and "Also send
  it to WhatsApp" (off by default, needs a linked number). The send uses the channel's normal delivery: inside
  WhatsApp's 24-hour window it goes now; outside it, it is held until the user writes and a notification template
  is sent.
- **API:** `GET /api/goals/briefing` (latest briefing and settings), `PATCH /api/goals/briefing/settings
  {on?, time?, channel?}`, and `POST /api/goals/briefing/run` ("Brief me now": shown on the Daily Digest, never sent).
- **Daily Digest:** a Morning briefing card at the top of the row under the digest, with Brief me now and settings.

## 6. Goal reflect

Once a week, or when the user clicks "Suggest changes" on the Daily Digest, a small model proposes changes to the goal list
(`app/goals/reflect.py`). **Nothing is applied until the user accepts it.**

- **Evidence:** only the user's own chat messages and the titles of work they asked for over the last 14 days. No
  mail or web content goes in, so outside text can't steer the proposals.
- **Proposals:** at most four, minimal: `add` (a goal the user has clearly started), `done` (clearly achieved),
  `retire` (clearly dropped) and `reword`. Each needs a reason pointing at the evidence. Malformed proposals, or ones
  about unknown goals, are dropped.
- **One click:** an `add` becomes a `proposed` goal (Accept or Dismiss, as for an agent's suggestion). `done`,
  `retire` and `reword` are `reflect` notes in `loop_notes`, shown under Goals with Accept (applies the change) or
  Dismiss. A new reflect replaces the open suggestions from the last one.
- **Weekly:** it runs in the background loop's pass for users with active goals, once every 7 days
  (`settings.reflected_at`, under a row lock), and counts against the daily background budget. "Suggest changes"
  runs it at most every 10 minutes.
- **API:** `GET /api/goals/proposals`, `POST /api/goals/proposals/{id}/accept | dismiss`, `POST /api/goals/reflect`.
