# Messaging channels

Checkme users can talk to their agents from messaging apps, and Checkme can message them first (watch alerts,
workflow results, briefings) on the channel they choose. This doc covers the design, every channel, how to set
each one up on the server, and how to add a new one. WhatsApp's own setup is in [WHATSAPP.md](WHATSAPP.md).

## Design

All channels share one contract, so the agent loop has no code for any single platform.

- **Registry** (`apps/api/app/channels/registry.py`). Each adapter is a `Channel` with:
  - `id`, `label`;
  - `capabilities`: buttons, media, voice, typing, threads, reactions, `window_hours` (WhatsApp: 24),
    `text_max` and `markup` (whatsapp | markdown | slack | html | plain);
  - `enabled()`: the server has the settings the channel needs;
  - `send(address, part)`, where a part is `{"type": "text" | "buttons" | "media", ...}`. A platform without
    buttons sends `buttons_as_text(part)`: approvals become "Reply YES / NO" and options a numbered list;
  - optionally `download(media_id)`, `notify_closed_window(...)` and `link_info(code)`;
  - inbound parsing and signature checks, used by that channel's webhook route (or worker).
- **Shared service** (`apps/api/app/channels/service.py`). One copy of everything else, for every channel:
  - linking with a one-time code (`link CODE`; codes are per channel and expire after 15 minutes);
  - the commands: `name: …`, `/use`, `/agents`, `/room`, `/new`, `/stop`, `continue`, `/unlink`, `/help`;
  - routing to an agent, approvals and questions, progress updates, and the outbox for channels with a reply
    window;
  - deduplication of webhook retries;
  - `notify_user`, which sends proactive messages.
- **Threads.** Every channel conversation is an ordinary chat session (`state.channel = <id>`), so it also shows
  in the app under the agent.
- **Security.**
  - Only a linked address reaches a user's agents. Unknown senders get "connect from the app", at most once an
    hour.
  - Everything is scoped by the link's `user_id`. Approvals are accepted only from an address linked to the job's
    user.
  - Webhooks are signature-checked per platform.
  - Nothing logs a token or a message body.
- **Triage hook** (`apps/api/app/channels/hooks.py`). `set_triage(fn)` registers a function that sees each plain
  inbound message before it starts a job. It returns one of:
  - `Decision("reply", text)`, to answer directly;
  - `Decision("ignore")`;
  - `Decision("brief", text)`, so the agent gets the brief instead of the raw message;
  - None, to change nothing.

  A triage function that fails never drops a message. With no function registered, every message goes to the
  agent as before.

## Default channel

- **Setting.** Each user chooses a default channel under **Connectors → Messaging channels**. It is stored in
  `channel_prefs.default_channel`.
  - Off (empty) means proactive messages appear only in the app.
  - Only a channel that is set up on the server and linked to the user can be chosen.
- **What uses it.**
  - Watches (page and inbox triggers) send their result there when the job finishes.
  - Workflows send their result there when the delivery option **Message me on my default channel** is ticked
    (`options.deliver.channel`).
  - Briefings and other proactive features call `service.notify_user(db, user_id, text)`. It returns `sent`,
    `queued` (held until the user next writes, on channels with a reply window), `off`, `unlinked` or `failed`, and
    it never raises.

## API

| Method | Path | What |
|---|---|---|
| GET | `/api/channels` | Every channel, with whether it's set up, its capabilities, your links and the default |
| PUT | `/api/channels/default` | `{"channel": "telegram"}`, or `""` to turn proactive messages off |
| POST | `/api/channels/default/test` | Sends a test message through the default channel |
| GET | `/api/channels/{id}` | One channel's status and links |
| POST | `/api/channels/{id}/link-code` | A one-time link code, with instructions and a deep link where the platform has one |
| DELETE | `/api/channels/{id}/links/{link_id}` | Disconnect |

WhatsApp's older routes (`/api/channels/whatsapp/...`, webhooks included) are unchanged.

## Channels

| Channel | Status | Inbound | Setup |
|---|---|---|---|
| WhatsApp | Live | Twilio or Meta webhook | [WHATSAPP.md](WHATSAPP.md) |

## Adding a channel

1. Write `app/channels/<id>.py`: a `Channel` subclass, with `register(...)` at the bottom, and import it in
   `registry._load`.
2. Add its webhook route, if it has one. Verify the signature, parse each message into an
   `Inbound(channel=<id>, address=<sender id>, ...)`, call `service.claim_message(db, message_id, <id>)`, and then
   run `service.handle_inbound` in the background.
3. Add its settings to `app/config.py`. `enabled()` must be False until they are set.
4. Add tests: parsing, signature checks, sending (with a mock transport), and a DB round trip.
