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
