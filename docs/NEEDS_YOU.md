# Needs you: one list of everything waiting for the user

**Needs you** (`/needs`, in the menu with a count) puts every decision in one list, the most urgent first. The chat home
([CHAT.md](CHAT.md)) shows the first of them. `/approvals` redirects to `/needs?show=approvals`, so old links still work.

| Filter | What is in it | What can be done |
| --- | --- | --- |
| Approvals | Agents' plans, actions, questions and hand-overs ([APPROVALS.md](APPROVALS.md)); workflow runs that wait for a yes | Approve or decline, answer, run or not |
| Replies | Emails the inbox flagged for an answer; promises made in mail | Edit and send the reply (shorter, warmer, or say what to change), Cc, Bcc, reply to everyone, attach; mark as done |
| Bills | Bills found in mail | Open the bill, mark as paid |
| Goals | Goal check-ins, suggested goals, suggested changes to a goal | Answer, add, accept or decline |

- **Order:** what runs out in minutes, then work that is stopped, what is due, plans, goals, and last what has expired.
- **Count:** what has expired stays on the page under "Ran out", but isn't counted and isn't on the chat home.
- Mail from one of the user's own addresses isn't listed: it waits for no answer (`OWN_MAIL` in `app/inbox/alerts.py`).
- **Remind me tomorrow** hides an item until the next morning and leaves a reminder ([NUDGES.md](NUDGES.md)). It isn't offered
  for an approval that runs out in minutes.
- **Decide several** ticks plans and actions and approves or declines them together.
- Nothing is approved from the chat home unless everything it would do is in sight there. Otherwise its button opens the item.
- The whole mailbox stays on the Inbox page (`/inbox`), opened from this page.
- `/needs?item=<id>` opens one item; `?show=approvals|replies|bills|goals` opens a filter. On phones the item takes the page.

## API

- `GET /api/needs` returns `{items, count, counts}`; `GET /api/needs/count` only the counts (menu, every 30 s).
- `POST /api/needs/later {id}` puts an item off until tomorrow morning.
- Everything else goes to the endpoint that already owned it (approvals, inbox, admin items, goals, workflows).

Code: `apps/api/app/needs/`, `apps/web/app/needs/page.tsx`, `apps/web/app/components/Needs.tsx` (what each kind offers).
Tests: `apps/api/tests/test_needs_db.py`.
