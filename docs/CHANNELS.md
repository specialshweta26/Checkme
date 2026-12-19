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
| Telegram | Code shipped; on when its settings are set | Bot API webhook | [Telegram](#telegram) |
| Slack | Code shipped; on when its settings are set | Events API + interactivity | [Slack](#slack) |

## Telegram

One shared Checkme bot serves every user (`app/channels/telegram.py`).

- **Setup.**
  1. Create a bot with [@BotFather](https://t.me/BotFather) (`/newbot`) and copy its token.
  2. On the API service, set:
     - `TELEGRAM_BOT_TOKEN`: the token;
     - `TELEGRAM_WEBHOOK_SECRET`: any random string of 1-256 characters (`A-Z a-z 0-9 _ -`);
     - `TELEGRAM_BOT_USERNAME` (optional): looked up with `getMe` when it's empty.
  3. Deploy. On startup the API calls `setWebhook` with `PUBLIC_WEB_URL/api/channels/telegram/webhook`, the secret
     token, and only `message` and `callback_query` updates. It also sets the bot's command menu.
- **Linking.** **Connect Telegram** gives a `t.me/<bot>?start=<CODE>` link. Pressing Start sends `/start CODE`,
  which links the account. Typing `link CODE` also works.
- **Security.**
  - Every webhook call must carry `X-Telegram-Bot-Api-Secret-Token`, which is compared in constant time.
  - Only private chats are accepted: groups, channels, edits and other bots are ignored.
  - The address is the Telegram user id.
- **Capabilities.**
  - Inline-keyboard buttons for approvals and options. Pressing one also answers the callback, so the spinner
    stops.
  - Photos, documents and voice notes in both directions. Voice notes are transcribed. Bots can't download files
    over 20 MB.
  - "Typing…" shows while a message is being handled.
  - Replies use Telegram's HTML mode. A part Telegram can't parse is re-sent as plain text.

## Slack

Checkme is a Slack app that people talk to in a direct message (`app/channels/slack.py`).

- **Setup.**
  1. At [api.slack.com/apps](https://api.slack.com/apps), create an app and add a bot user.
  2. Give the bot these token scopes: `chat:write`, `im:history`, `im:read`, `im:write`, `users:read`,
     `files:read`.
  3. Under **App Home**, turn on the Messages tab and allow users to send messages.
  4. Turn on **Event Subscriptions**: the request URL is `PUBLIC_WEB_URL/api/channels/slack/events`, and the bot
     events are `message.im`, `app_uninstalled` and `tokens_revoked`.
  5. Turn on **Interactivity**: the request URL is `PUBLIC_WEB_URL/api/channels/slack/interactions`.
  6. Set `SLACK_SIGNING_SECRET`, and `SLACK_APP_ID` for the "open in Slack" link. Then either:
     - **One workspace:** install the app there and set `SLACK_BOT_TOKEN` (`xoxb-…`);
     - **Any workspace ("Add to Slack"):** set `SLACK_CLIENT_ID` and `SLACK_CLIENT_SECRET`, and add the redirect URL
       `PUBLIC_WEB_URL/api/channels/slack/oauth/callback`. Each workspace's bot token is stored encrypted in
       `channel_installs`. The person who installed the app is linked at once, and colleagues link with a code.
       Uninstalling the app deletes the stored token.
- **Linking.** **Add to Slack** installs the app and links you in one step. Otherwise, use **Use a link code** and
  send `link CODE` to the Checkme app's Messages tab.
- **Security.**
  - Every request is checked against Slack's v0 signature, and requests older than 5 minutes are rejected.
  - Only direct messages from people are accepted. Bots, edits and messages in channels are ignored.
  - The address is `<team id>:<user id>`.
- **Capabilities.**
  - Block Kit buttons for approvals (Approve is styled primary, Deny danger) and for options.
  - Replies are mrkdwn.
  - Files you send are read through the bot token. Files the agent attaches are sent as links: uploading needs
    Slack's two-step external upload, which isn't built yet.

## Adding a channel

1. Write `app/channels/<id>.py`: a `Channel` subclass, with `register(...)` at the bottom, and import it in
   `registry._load`.
2. Add its webhook route, if it has one. Verify the signature, parse each message into an
   `Inbound(channel=<id>, address=<sender id>, ...)`, call `service.claim_message(db, message_id, <id>)`, and then
   run `service.handle_inbound` in the background.
3. Add its settings to `app/config.py`. `enabled()` must be False until they are set.
4. Add tests: parsing, signature checks, sending (with a mock transport), and a DB round trip.
