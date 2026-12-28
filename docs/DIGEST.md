# Daily Digest

`/digest` (28 Dec 2026; it replaced Today, and `/today` redirects to it). One page a person can open at any time to see
where their day stands. Every line is a stored record or a calendar event; no model writes any of it.

| Part | What's in it |
|---|---|
| Next up | The next calendar event within 12 hours, counting down, with Join and Prepare |
| Your schedule | Today's and tomorrow's events from every connected calendar. Loads by itself (`GET /api/digest/schedule`), because reading calendars can take seconds |
| To do | Questions and approvals from agents, then promises and bills found in mail (due within 7 days or up to 14 days late; undated promises for 7 days). Promises and bills can be ticked off |
| Emails to answer | The past week's mail waiting for a reply: key contacts, urgent and promises first. Review, edit, send or put off. These cards used to sit in Chief's chat |
| Finished today | Workflows, routines and tasks, including those that failed and why |
| Runs by itself | The next runs of routines and workflows |
| Below | Reminders, the morning briefing, goals and the background check |

On phones it is one column: schedule, to do, emails, working now, finished, runs by itself.

## Keeping the user up to date

`digest.service.updates` adds two reminders a day (kind `digest`, docs/NUDGES.md): the morning one at the briefing's time
("Your day: 2 meetings, 3 emails to answer"), and one at 18:30 with what finished, what is left and how tomorrow starts.
None on a day with nothing to say, and no morning one when the morning briefing already goes to the user's phone. Meetings
are announced before they start as before, so the user hears from Lumio through the day, in the app, on their computer and
on their default channel, outside quiet hours. Turn any of it off in Reminders → settings.
