# Privacy and security features

What Lumio does in the app towards India's Digital Personal Data Protection Act and Rules (DPDP) and towards SOC 2.
These features help; they don't make a company compliant by themselves. "What the app can't do" lists the rest.

## The notice

- `/admin/privacy` holds the company's details, a draft privacy notice and draft terms (`app/privacy/texts.py`). The
  draft describes what the app does and names the outside services set up on this server (`app/privacy/processors.py`).
- It isn't legal advice. A lawyer reviews it before it is published. A text with a `[TO COMPLETE…]` part can't be.
- **Until an admin publishes, nobody is asked anything.** From then on everyone accepts it and says they are 18 or
  older before they go on (`ConsentGate.tsx`; `service.gate` answers 403 on the API). Published versions never change;
  a new text is a new version, and the admin says whether everyone has to accept again.
- `/privacy` and `/terms` are public and linked from sign-in and sign-up once published.
- The age check is the person's own statement. Lumio doesn't verify it, and doesn't support accounts for children.

## Consent

Each acceptance and withdrawal is a row in `consent_records` (version, time, IP address, browser). Withdrawing is one
button under Your data. It sets `users.consent_withdrawn_at`, and `User.stopped` is then true, as for a suspended
account: chats, tasks, workflows, reminders, mailbox checks, memory, meetings, message channels and health readings
all stop. Loops that pick up work use `models.working(...)`; add it to any new one. A task that is already running
finishes. Your data, requests, download and delete stay open, and accepting again starts everything.

## Requests and complaints

People send them from Your data: see, correct, erase, name someone to act for them, complain. The contact in the
settings (or every admin) gets an email without the text of the request. The answer goes to the person's page and by
email. The time to answer is set in the console (30 days at first, 90 at most); admins are reminded a week before.

## Two-step sign-in

Anyone can turn it on under Your data (`app/auth/two_step.py`): a code from an authenticator app after the usual
sign-in, whichever it is. A new session has `needs_code` and counts as signed out until the code is right, so every way
in is covered. The key is stored encrypted, the ten recovery codes hashed; a code works once; five wrong ones lock it
for 15 minutes. Every session must be created with `auth.routes.open_session`.

An admin can reset it for someone else (audit log: `two_step_reset`). "Ask every admin for it" on `/admin/privacy`
closes the console to admins without it. It is off at first.

## Logs

The audit log is kept for the days set in the console: 400 at first, never under 365. Who was made an admin is kept
always, because setup relies on it. When an account is deleted, its security log and consents are copied to
`retained_events` without the name, email or user id; the person is a keyed code of their email address
(`service.person_key`), so an entry can be found by someone who has the address. Those are deleted on the same terms.

## Breaches

`/admin/privacy` → Breaches is the register. Open an entry when you know about a breach. It shows the hours left of the
72 for the full report to the Data Protection Board, emails the people affected when an admin presses the button (each
result is saved, and it goes on after a restart), and drafts the report. **Lumio doesn't send anything to the Board**:
file it yourself and mark it done. Admins get an email 24 hours before the report is due and once it is late, and when
five or more accounts were locked for wrong passwords or codes within an hour.

## What the app can't do

- A lawyer's review of the notice and terms, and data processing contracts with each company under "Who gets data".
- Managed Postgres with tested backups, monitoring, a penetration test, and access reviews.
- A private repository, protected `main`, reviews before a merge, and dependency alerts.
- SOC 2 is an audit by an independent auditor over written policies and evidence. These features give some evidence.
