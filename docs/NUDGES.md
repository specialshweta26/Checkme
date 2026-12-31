# Nudges: Lumio reminds you by itself

Lumio notices things that are coming due and tells you, without being asked. Each reminder is a **nudge**: a short
title, a line of context, and a link to act on it.

Code: `apps/api/app/nudges/` (`service.py`, `collect.py`, `engine.py`, `routes.py`). Web: the bell
(`apps/web/app/components/Nudges.tsx`) and Reminders on the Daily Digest (`apps/web/app/today/NudgesPanel.tsx`).

## Kinds

Every nudge is built from one stored record or calendar event. No model writes the text, so nothing in it is
invented.

| Kind | What triggers it | Link |
|---|---|---|
| `digest` | Your day: a morning update and one at 18:30 (docs/DIGEST.md) | The Daily Digest |
| `commitment` | An open commitment from your mail (`Commitment`, found by `scan_commitments`) due in the next 24 hours, and again once it's overdue (up to 3 days back) | The email in the inbox, else the Daily Digest |
| `bill` | A bill, invoice or renewal (`AdminItem`, from `scan_admin`, which now saves the due date) due in the next 3 days | The email |
| `meeting` | A calendar event starting soon. It comes 10 minutes before by default and carries the call link if there is one | Join (the call link) or Meetings |
| `brief` | A meeting with other people. "Prepare the brief" comes an hour before by default | Meetings, where "Prepare brief" writes it |
| `goal` | What the assistant writes about a goal when its check-in is due (docs/GOALS.md "Check-ins"), something new the background loop found for one, and a conversation goal paused by its token budget | The goal's chat, or Goals |
| `task` | Background work waiting 30 minutes or more for your approval or answer, and board cards waiting for your OK | Approvals, or the chat |
| `reminder` | A reminder you set: on the Daily Digest ("Remind me to…"), by asking any agent, or through `POST /api/nudges/reminders` | Daily Digest, or the chat it was set from |

Calendars are read through `app.meetings.service.upcoming`: Gmail and Outlook connectors, plus Composio calendars.
Agents set reminders with the staff tool `set_reminder` (`text`, plus `when` as an ISO time or `in_minutes`). A
reminder only notifies you; nothing runs. Work that should run at a time is still a routine (`schedule_task`).

One thing, one reminder: when an agent sets a reminder within two hours of ones already waiting, nothing is set and it is
shown those first. It then decides by meaning: already covered (done), a change (`replaces` = that reminder's id, which moves
or rewords it), or something else (`different_from` = their ids). One user's reminders are set one at a time, so two chats
or two calls in the same reply can't miss each other. A reminder typed on the Daily Digest is set as it is.

Not nudged: routines that run on their own (they report when they finish), and the morning briefing (it has its own
schedule, docs/GOALS.md).

## Where nudges arrive

- **In the app, always.** The bell in the sidebar or top bar shows new reminders above new mail, with the count on
  the bell. The Daily Digest has the full list, the ones coming up, settings, and a box to add your own. When you open the bell,
  its reminders count as seen.
- **In the browser.** While Lumio is open in a browser tab and you have allowed notifications ("Show reminders as
  browser notifications" in the bell), a new nudge also shows as a browser notification. Clicking it opens the link.
- **On your computer.** When the Lumio desktop app is connected, a nudge shows as a system notification
  (`computer_notify` through the desktop sidecar, docs/COMPUTER.md). The desktop app skips browser notifications so
  you never get two.
- **On your messaging channel.** If you picked a default channel (Connectors → Messaging channels, docs/CHANNELS.md),
  the nudge is sent there with its link, through `channels.service.notify_user`. WhatsApp outside its 24-hour window
  uses the notify template, or waits until you next write.

**Opening one.** Every link to a Lumio page carries the nudge's id (`service.open_href`, `?nudge=<id>`), and the page shows
a card at the top with what the notification was about, plus Done and Snooze for a reminder (`NudgeContext` in the app
shell, so any page and any screen size). A system notification from the desktop app can't carry a link, so there the
newest unseen nudge from the last 15 minutes shows as the card when the app opens. If the chat it came from was
deleted, a new one starts with the notification's words (`service.open_chat`), so the assistant can go on from it. Work
waiting for a yes opens on that item (`/needs?job=<id>`), not only the list.

The last two are **pushes**. Each can be turned off. At most 6 pushes go out per hour; the rest stay in the app.

## Settings

Stored per user in `nudge_states.settings`. Change them from the Daily Digest → Reminders → the settings button, or with
`PATCH /api/nudges/settings`.

| Setting | Default | Meaning |
|---|---|---|
| `on` | on | Nudges at all |
| `kinds.<kind>` | all on | Each kind above |
| `quiet`, `quiet_start`, `quiet_end` | on, 22:00–08:00 | Quiet hours in your timezone (the profile's `timezone`). During them, nudges still land in the app, but pushes wait until quiet hours end. Reminders you set come anyway, because you picked the time |
| `desktop` | on | Push to the desktop app |
| `channel` | on | Push to your default channel (nothing is sent if you haven't picked one) |
| `meeting_lead` | 10 | Minutes before a meeting (1–120) |
| `brief_lead` | 60 | Minutes before a meeting to suggest the brief (10–1440) |

## Snooze, dismiss, done

- **Snooze** (1 hour, or tomorrow when quiet hours end; the API also takes `3h` or an ISO time). The nudge goes
  back to pending and comes again then, with a push. It can't be snoozed past the point where it stops mattering
  (a meeting's start).
- **Dismiss.** It's gone and won't come back. Its key stays, so a later scan doesn't recreate it.
- **Done** (commitments, bills, reminders). Closes it. For a commitment it also closes the commitment, and the other
  open nudges about it ("due soon" and "overdue") close with it.

## Engine

`engine.loop` runs in the worker (`PROCESS_ROLE` worker or all) every 60 seconds. It is safe to run with any number
of worker processes.

1. **Scan.** Every signed-in user (one with a live session) gets a `nudge_states` row. A user is scanned every 5
   minutes, and their calendar every 10. The scan lease is taken with one atomic `UPDATE … WHERE lease is free
   RETURNING`, so two workers never scan the same user at once. Each candidate is inserted with
   `INSERT … ON CONFLICT (user_id, dedupe_key) DO NOTHING`.
2. **Dedupe keys** name the thing and the moment: `commitment:<id>:soon:<due>`, `commitment:<id>:overdue:<due>`,
   `bill:<id>:soon:<due>`, `meeting:<event>:<start>`, `brief:<event>:<start>`, `goal:<id>:checkin:<time>`, `goal:<id>:note:<day>`,
   `cgoal:<session>:budget:<at>`, `job:<id>:<status>`, `card:<id>:awaiting:<at>`, `reminder:<uuid>`. A nudge is made
   once however often it's scanned. A changed due date or a moved meeting is a new key.
3. **Meetings are made ahead.** Their `notify_at` is the lead time before the start, and `expires_at` is just after
   the start. When a calendar read fully succeeds, pending meeting nudges in that window whose key wasn't found again
   (the meeting moved or was cancelled) are expired. A failed read expires nothing.
4. **Send.** Pending nudges whose `notify_at` has come are claimed with `SELECT … FOR UPDATE SKIP LOCKED` and become
   `sent` (they show in the app). Each is marked `push_state = due` now, or `held` until quiet hours end. Expired ones,
   and ones whose kind was turned off, become `expired`.
5. **Push.** Nudges due a push are claimed the same way and set to `push_state = done` before anything is sent. So
   a push goes out at most once, even if a worker dies halfway. A held nudge that you already saw in the app, closed,
   or that expired meanwhile is `skipped`, with the reason in `delivered.skip`.

A scan that fails records the error in `nudge_states.error`, and the next scan tries again. One user's failure never
stops the others.

## API

| Route | What it does |
|---|---|
| `GET /api/nudges` | Sent nudges (newest first), pending ones (`upcoming`), the `unseen` count, settings, kind labels, timezone, default channel, whether the desktop app is online |
| `PATCH /api/nudges/settings` | Change settings (see above) |
| `POST /api/nudges/seen` | Mark sent nudges seen |
| `POST /api/nudges/{id}/snooze` | `{"until": "1h" \| "3h" \| "tomorrow" \| ISO time}` |
| `POST /api/nudges/{id}/dismiss`, `/done` | Close it |
| `POST /api/nudges/reminders` | `{"text", "when"}` (an ISO time, local when it has no offset) or `{"text", "in_minutes"}` |
| `POST /api/nudges/check` | Scan this user now, calendar included, and send what's due. At most 2 a minute |

## Tables

- `nudges`: one row per nudge. Unique `(user_id, dedupe_key)`. Fields: `kind`, `title`, `body`, `href`, `action`,
  `due_at`, `notify_at`, `expires_at`, `status` (pending, sent, done, dismissed, expired), `seen`, `snoozes`,
  `push_state`, `push_at`, `pushed_at`, `delivered`, `source` (the record it came from).
- `nudge_states`: per user. `settings`, `scanned_at`, `calendar_at`, `lease_until`, `error`.

Both are created by `create_all` at startup; no migration needed.

## Web Push (`app/nudges/webpush.py`)

Reaches a browser or an installed phone app with no Lumio tab open.

- **Turning it on:** "Turn on notifications" in the bell, on Goals, and in the reminder settings, which also have Send a test and Turn off. The
  browser asks the user; `public/sw.js` shows the notification and opens its page. It caches nothing.
- **Keys:** one VAPID key pair per installation, made on first use, the private half encrypted in `push_keys`. Nothing to configure.
- **Privacy:** each message is encrypted for the one browser (RFC 8291). A browser is tied to the sign-in that turned it on
  (`push_subscriptions.session_id`), so signing out stops it. A dead address (404, 410, or 8 failures) is dropped.
- **No doubles:** when the desktop app has shown a nudge, only phones get the push; a browser with Web Push on skips the in-page one.
- **API:** `GET /api/nudges/push/key`, `POST /api/nudges/push/{subscribe,unsubscribe,test}`.

## Limits and next steps

- **iPhone and iPad:** Apple allows web notifications only once Lumio is added to the Home Screen; the button says so.
- **The meeting brief isn't written ahead.** The nudge links to Meetings, where you press "Prepare brief". Writing
  it automatically costs a model call per meeting, so that's left as a choice for later.
- **Commitments and bills come from the scans.** `scan_commitments` and `scan_admin` run when an agent calls them,
  or in a routine. Nudges only see what those scans saved.
- **Pushes are at most once.** If the channel send fails, it isn't retried. The nudge is still in the app.
