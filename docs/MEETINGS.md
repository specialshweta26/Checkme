# Meeting assistant

Lumio listens to a meeting, keeps a live transcript, answers questions during the meeting, and writes notes afterwards.
Before a meeting it prepares a brief from the calendar event and what it already knows. No bot joins the call.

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
- `GET /api/meetings/upcoming` lists events from two hours ago (meetings under way) to 36 hours ahead, from the built-in
  Gmail and Outlook connectors and any Composio calendar (the listing tool is found in the toolkit's catalog). Each
  calendar's read is reported, and Meet, Teams and Zoom links show as Join call.
  `POST /api/meetings/prepare` makes a brief for one: who's coming, what Lumio knows about them and the topic, and
  what to ask.
- Usage counts as transcription seconds and model calls, and the daily cap applies.
- Consent: before recording, the user confirms everyone in the meeting knows it is being recorded.

## Phases

1. Web recorder (phone microphone, Chrome tab audio), live transcript, questions, notes. **Built.**
2. Calendar: upcoming meetings and briefs. **Built.**
3. Desktop app: native system-audio capture. **Built** (desktop 0.1.51; needs macOS 12.3+ to run). Still to do: a reminder when a calendar meeting starts.
4. Notes to agents: action items become tasks for the right agent; follow-up email drafts wait for approval.
5. Optional bot for meetings the user doesn't attend (a meeting-bot service; paid, ask first).
