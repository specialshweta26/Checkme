# Meeting assistant

Lumio listens to a meeting, keeps a live transcript, answers questions during the meeting, and writes notes afterwards.
Before a meeting it prepares a brief from the calendar event and what it already knows. It can listen on the user's own
device (no bot joins the call), or send a notetaker bot to the call ("Bot" below).

## Where it listens

| Where | How | Hears |
|---|---|---|
| Phone (web app saved to the home screen) | The phone's microphone | The room: in-person meetings, or a call on a laptop's speakers |
| Computer, Chrome or Edge | "A call on this computer": share the call's tab (tick "Share tab audio"), or Entire screen (tick "Share system audio"), mixed with the microphone | Both sides of a web call; with Entire screen, the Zoom or Teams app too (Windows, and recent macOS). Works with headphones |
| Desktop app (0.1.51+) | "A call on this computer": the computer's sound captured natively (macOS 13+ ScreenCaptureKit, Windows WASAPI loopback), mixed with the microphone; or the microphone alone | Any call app, with headphones. On a Mac, allow Lumio under Screen & System Audio Recording once |

Limits a web page can't avoid: a phone can't hear a call made on the same phone (the call app takes the microphone),
and recording stops if the screen locks or the user leaves the page. The page keeps the screen awake (Wake Lock) and
says so.

## How it works

- `POST /api/meetings` starts a meeting. The page records in clips of about 20 seconds and uploads each one to
  `POST /api/meetings/{id}/audio`. Each clip is transcribed (the same model as voice input) and appended to the
  transcript, so a crash or reload loses at most one clip. Audio is not stored.
- Questions: type one in the side box (`POST /api/meetings/{id}/ask`), or say "Lumio, …?" in the meeting. The answer
  uses the transcript so far, the brief, and the user's memory. It appears only on the user's screen; Lumio never
  speaks in the meeting.
- `POST /api/meetings/{id}/end` writes the notes: summary, decisions, action items (owner, task, due), open questions.
- **Where meetings are kept:** each meeting, with its transcript and notes, is a row in `meetings`. Once the notes are
  written (when the user ends it, when a bot leaves, or on Rewrite notes), they are also saved to the user's memory as
  one passage: "Meeting “title” on date with people: summary. Decisions… Action items… Open questions…"
  (`service.remember_meeting`). Memory is shared by all of the user's agents, so Chief and the others can answer
  "what did we decide with Acme?". Rewriting the notes replaces that passage instead of adding another
  (`notes.memory_id`).
- `GET /api/meetings/upcoming` lists events from two hours ago (meetings under way) to 36 hours ahead, from the built-in
  Gmail and Outlook connectors and any Composio calendar (the listing tool is found in the toolkit's catalog). Each
  calendar's read is reported, and Meet, Teams and Zoom links show as Join call.
  `POST /api/meetings/prepare` makes a brief for one (`service.make_brief`), from four sources:
  - the event itself;
  - **earlier meetings about the same thing** (`prior_meetings`): up to 3 of the user's finished meetings, scored by
    the same calendar series (a recurring meeting's instances share an id before "_"), shared attendees, and title
    topic words;
  - **recent mail threads about it** (`related_mail`): one `search_messages` call per connected Gmail or Outlook
    mailbox, for the title's topic words or the attendees, from the last 90 days, at most 6 threads, one per thread;
  - the user's memory: saved facts, earlier meetings' notes, past conversations and documents (never a note kept for one
    agent only).

  Each source has its own time limit, and one that fails or finds nothing doesn't stop the brief. The brief has
  Purpose, Who's coming, Last time (decisions and open action items), From email, What to know, and Ask or decide.
  It ends with the sources it used ("Sources: 2 earlier meetings, 3 email threads, memory").
- Usage counts as transcription seconds and model calls, and the daily cap applies.
- Consent: before recording, the user confirms everyone in the meeting knows it is being recorded.

## Phases

1. Web recorder (phone microphone, Chrome tab audio), live transcript, questions, notes. **Built.**
2. Calendar: upcoming meetings and briefs. **Built.**
3. Desktop app: native system-audio capture. **Built** (desktop 0.1.51; needs macOS 12.3+ to run). Still to do: a reminder when a calendar meeting starts.
4. Notes to agents: action items become tasks for the right agent; follow-up email drafts wait for approval.
5. Optional bot for meetings the user doesn't attend. **Built**, self-hosted on E2B (see "Bot"). Still to do: auto-join
   rules (for example "every meeting with an external guest"), a spoken reply in the call, and audio capture for calls
   that have no captions.

## Bot

The user chose a self-hosted bot that runs in E2B, December 2026. Code: `app/meetings/bot.py` (API) and
`app/meetings/meetbot.py` (runs inside the sandbox).

- **Sending it:**
  - On the Meetings page, use **Send Lumio bot** on a calendar meeting that has a Meet, Zoom, Teams or Webex link, or
    paste any meeting link into "Send a bot to a call". Either way, `POST /api/meetings/bot` with `join_url`, and the
    optional `title`, `meeting_id`, `at` and `event_key`.
  - There is no consent checkbox (the user's choice, December 2026): the bot shows in the call's participant list as
    "Lumio notetaker (first name)", so everyone in the call sees it. Recording with the microphone still asks.
  - A meeting that starts more than 2 minutes from now is *scheduled*: a worker loop (`start_bot_scheduler`) starts
    the bot when the meeting begins.
  - At most two bots per user run at once.
- **Auto-join** (`app/meetings/autojoin.py`):
  - Off by default. Turning it on (the switch above "Coming up", `PUT /api/meetings/bot/auto` with `on`) means Lumio's bot joins every calendar meeting that has a Meet, Zoom, Teams or Webex link, with no
    click per meeting. The setting is kept in `users.meeting_prefs`.
  - Every 2 minutes the worker reads the calendars of the users who turned it on. Each meeting that starts within 10
    minutes, or started less than 15 minutes ago, gets a scheduled bot. The usual scheduler then starts it when the
    meeting begins.
  - It never doubles a bot: a meeting that already has or had one, from auto-join or **Send Lumio bot**, is left
    alone. The usual limits apply: two bots at once, and the user's daily cap.
  - **Skip** on a calendar meeting (`POST /api/meetings/bot/skip`), cancelling its scheduled bot, or deleting its
    meeting leaves it out for good. **Include** brings it back.
- **Where it runs:**
  - Each bot gets its own short-lived E2B Desktop sandbox, never the user's computer.
  - Chromium runs headed on the sandbox's display with no microphone or camera permission.
  - The sandbox's timeout is `MEETING_BOT_MAX_MINUTES` plus 15 minutes, so it dies even if nothing stops it.
  - It costs E2B sandbox time only, about $0.10 to $0.20 per bot-hour, counted as usage kind `meetbot:minutes`.
- **What it does:**
  - Joins as a guest and waits up to `MEETING_BOT_ADMIT_WAIT_S` (600 s) to be let in.
  - Turns on the call's own captions and posts each finished caption line, with the speaker, to
    `POST /api/meetings/bot/ingest`. The token it uses is signed for that one meeting, and the endpoint needs no user
    session.
  - Lines join the transcript as "Speaker: text". "Lumio, …?" said in the call gets an answer on the user's screen,
    as with a recorded meeting.
  - When the call ends, the bot is removed, the time limit passes, or the user presses **Stop bot**: the sandbox is
    killed, the minutes are counted, and the notes are written.
- **States** (shown on the meeting page): scheduled, starting (installing the browser, about a minute), joining,
  waiting_admission ("admit Lumio notetaker"), in_call, then ended, failed (with the reason) or stopped. Cancelling a
  scheduled bot turns it back into a plain prepared meeting.
- **Per platform** (each platform's steps are data in `meetbot.FLOWS`, so a UI change is a selector edit):
  - Google Meet: "Ask to join", and the host admits the bot. Meetings made by personal Google accounts admit only
    signed-in guests, so the bot needs its own Google account (below). Workspace meetings that block outside guests
    refuse it either way.
  - Zoom: opens the web client (`app.zoom.us/wc/join/…`). Captions work only when the host has turned captions on.
  - Teams: "Continue on this browser", then the lobby, then live captions from the More menu.
  - Webex: "Join from this browser" as a guest. Captions need the host's captions or Webex Assistant on.
  - If the bot can't turn captions on itself, it says so on the meeting page.
- **The bot's Google account** (for Meet):
  - In "Send a bot to a call", **Sign in the bot's Google account** starts a short-lived sandbox with a plain
    Chromium at Google's sign-in (`meetbot.py signin`; not driven by Playwright, because Google refuses sign-in from
    automated browsers). The page shows its live screen, and the user signs in to an account made for the bot.
  - **Done** (`POST /api/meetings/bot/google/finish`) reads the profile's cookies (`meetbot.py export`), keeps only the
    google.com ones, checks they hold a sign-in (`SID`), saves them encrypted in `users.meeting_prefs.bot_google`,
    and kills the sandbox. **Cancel** kills it; the sandbox dies after 30 minutes anyway.
  - A Meet bot then starts signed in (`GOOGLE_STATE`), so Meet shows the account's own name and no name box. One
    sign-in serves every meeting, and the page shows "Bot signed in as <account>" (read from Google's ListAccounts at
    Done).
  - **Staying signed in:** Google rotates sign-in cookies as they're used. At the end of each call the bot sends the
    fresh google.com cookies back with its last report (`google_state` on `/bot/ingest`). Lumio keeps them, encrypted,
    only if they still hold a sign-in. They are never logged. No sandbox runs between meetings just to refresh them,
    because each one costs E2B time.
  - **Signed out:** before joining, the bot checks ListAccounts. If Google signed the account out, or the join lands on
    a Google sign-in page, the bot ends as `needs_signin` instead of failing silently. The meeting and the calendar
    event show "Bot needs a new Google sign-in", the Meetings page asks for a new sign-in, and the user gets one nudge a
    day ("Lumio's meeting bot needs a new Google sign-in", linking to Meetings). Signing in again clears it.
- **Limits:**
  - A call with no captions gives no transcript, because the bot doesn't record audio.
  - Meet's sign-in-only meetings can't be joined by a guest.

| Variable | Default | Meaning |
|---|---|---|
| `MEETING_BOT_MAX_MINUTES` | 120 | Longest a bot stays (5 to 240) |
| `MEETING_BOT_ADMIT_WAIT_S` | 600 | How long it waits to be let in |
| `E2B_API_KEY` | | Needed: without it, the bot buttons don't show |

**When a call is over.** The bot leaves by itself when the call closes, when everyone else has left for two minutes (15
minutes if nobody ever came), when the calendar end has passed and nobody has spoken for five minutes, after 25 silent
minutes in a call where people did speak, and at its time limit. It sends a sign of life every 30 seconds from the
moment it starts. The server closes a bot it hasn't heard from for five minutes (15 before its first word), a meeting
whose bot left during a restart, and a recording whose tab has sent nothing for two hours, and writes their notes
(`close_finished` in `app/meetings/bot.py`). The same call in two calendars gets one bot.

