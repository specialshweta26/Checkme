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
- **Today:** a Goals panel under the four columns: add, edit in place, mark done, retire, and Accept or Dismiss a
  suggested goal.
- **Agent tools:** `goals_list`, `goals_add`, `goals_update` (`app/goals/tools.py`). No delete tool.
- **Turn context:** the active goals go into the per-turn context message (`app/agent/turn_context.py`), capped at
  about 500 tokens (2,000 chars). Proposed goals never do. A failed read leaves the block out; the turn goes on.
- **Safety:** after a turn has read third-party content (a page, an email, a webhook), `goals_add` saves the goal as
  `proposed`, so it waits on Today for the user's Accept, and `goals_update` can't reword or reactivate a goal.
  Outside text can't plant a goal that then steers every later turn.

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
- **API:** `GET | PUT | PATCH | DELETE /api/goals/thread/{session_id}`. PUT sets or replaces the objective (and,
  optionally, the budget). PATCH changes the status (`active | paused | complete`) or the budget. Only the
  conversation's owner can see or change it.
- **Agent:** `goal_set` (objective only: only the user sets a budget), `goal_get`, `goal_complete` (with a one-line
  summary). The goal, its status and the budget left go into the turn's context; when little is left the agent is
  told to wrap up.
- **Chat:** a slim bar under the chat header shows the objective, status, a usage meter, and Raise budget, Pause,
  Resume or Done buttons. "Set a goal for this chat" opens a small form. Group chats don't show it.
