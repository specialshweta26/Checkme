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
| Discord | Code shipped; on when its settings are set | HTTP interactions (slash commands, buttons) | [Discord](#discord) |
| Email | Code shipped; on when its settings are set | IMAP IDLE worker + SMTP | [Email](#email) |
| Microsoft Teams | Code shipped; on when its settings are set | Bot Framework messaging endpoint | [Microsoft Teams](#microsoft-teams) |
| Signal | Code shipped; only where you host signal-cli-rest-api | Receive-polling worker | [Signal](#signal) |

"Code shipped" means the adapter and its tests are in place. A channel turns on only after its bot or app is
created and its settings are added on Render. Until then, its card on the Connectors page says "not set up".
Checked on production on 20 December 2026: every card except WhatsApp says "not set up", and none has been
live-tested yet.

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

## Discord

Checkme talks to Discord over HTTP interactions (`app/channels/discord.py`), so no Gateway websocket has to stay
open. People use slash commands in a DM with the app.

- **Setup.**
  1. At the [Discord developer portal](https://discord.com/developers/applications), create an application and add
     a bot.
  2. Set `DISCORD_APPLICATION_ID`, `DISCORD_PUBLIC_KEY` and `DISCORD_BOT_TOKEN`.
  3. Set the Interactions Endpoint URL to `PUBLIC_WEB_URL/api/channels/discord/interactions`. Discord sends a signed
     PING to check it, so deploy first.
  4. Under **Installation**, enable User Install with the `applications.commands` scope.
  5. On startup the API registers the commands `/ask` (with an optional file), `/link`, `/agents`, `/use`, `/new`,
     `/stop` and `/help`. They are available in DMs with the bot and in private channels.
- **Linking.** **Connect Discord** gives a link that adds the app to your account, and a code. In a DM with the app,
  run `/link CODE`.
- **Replies.**
  - Every interaction is acknowledged within Discord's 3 seconds (deferred).
  - Replies edit the "thinking…" message and then go out as follow-ups while the interaction token is fresh
    (15 minutes). After that, the bot DMs the user.
  - Follow-up tokens are kept in memory, so with `PROCESS_ROLE` split between web and worker, late replies go by DM.
- **Security.**
  - Every request's Ed25519 signature is checked.
  - Interactions from server channels get a private "use me in a DM" answer and are not processed.
  - Bots are ignored, and `allowed_mentions` is empty, so replies can't ping anyone.
- **Capabilities.** Buttons for approvals (Approve green, Deny red) and options. Replies use Discord markdown.
  Files are read from Discord's CDN only, and files the agent attaches are sent as links.

## Email

People email a dedicated Checkme mailbox from their own address (`app/channels/mail.py`).

- **Setup.**
  1. Create a mailbox just for this, with IMAP and SMTP access, for example a Google Workspace or Gmail account
     with an app password.
  2. Set:
     - `CHANNEL_EMAIL_ADDRESS`, `CHANNEL_EMAIL_PASSWORD` and optionally `CHANNEL_EMAIL_USERNAME`;
     - `CHANNEL_EMAIL_IMAP_HOST` (port 993);
     - `CHANNEL_EMAIL_SMTP_HOST` (port 587 uses STARTTLS, 465 implicit TLS);
     - `CHANNEL_EMAIL_ALLOWED_SENDERS`.

     These are separate from `SMTP_*`, which is the mail Checkme itself sends.
- **Allowlist (required).** `CHANNEL_EMAIL_ALLOWED_SENDERS` takes addresses, `@domain` entries, or `*` for anyone.
  **Empty means nobody**: every message is dropped without a reply.
- **Sender authentication.** The receiving server's `Authentication-Results` must show `dmarc=pass`, or a
  `dkim=pass` whose signing domain is the From domain. Otherwise the message is dropped, so a forged From can't
  link an address or reach anyone's agents. `CHANNEL_EMAIL_REQUIRE_AUTH=false` turns this off, for test mailboxes
  only.
- **Mail loops.** Auto-replies (`Auto-Submitted`), mailing lists (`List-Id`, `Precedence: bulk`) and the
  mailbox's own address are never answered. Checkme's replies carry `Auto-Submitted: auto-replied`.
- **Worker.** It runs in the worker process.
  - It holds an IMAP IDLE connection on INBOX, refreshed every 29 minutes. Servers without IDLE are polled every
    `CHANNEL_EMAIL_POLL_S` seconds (default 60).
  - Unseen messages are fetched and marked seen, at most 25 per pass.
  - Messages are deduplicated on `Message-ID`, so several worker processes are safe.
  - IMAP errors back off exponentially, up to 10 minutes.
- **Linking.** **Connect Email** opens a `mailto:` link with the subject `link CODE`. Send it from the address you
  want to use.
- **Messages.**
  - Replies stay in the thread (`Re:` subject, `In-Reply-To`, `References`), as plain text with an HTML part.
  - Quoted text and signatures are cut off before the agent reads a message.
  - The first attachment is read. Files the agent attaches are sent as links.
  - Approvals are "Reply YES or NO".

## Microsoft Teams

The Checkme bot works in a personal (1:1) Teams chat, over the Bot Framework (`app/channels/teams.py`).

- **Setup.**
  1. In Azure, create an **Azure Bot** (the F0 tier is free) and choose single- or multi-tenant.
  2. Set its messaging endpoint to `PUBLIC_WEB_URL/api/channels/teams/messages`, and turn on the Microsoft Teams
     channel.
  3. Set `TEAMS_APP_ID` and `TEAMS_APP_PASSWORD` (a client secret). For a single-tenant bot, also set
     `TEAMS_TENANT_ID`: then only that tenant can write.
  4. Package a Teams app manifest with the bot id, then upload it to Teams or publish it to your organization.
- **Security.**
  - Every request's bearer JWT is verified (RS256) against Microsoft's published keys. The issuer must be
    `https://api.botframework.com`, the audience must be `TEAMS_APP_ID`, and the token's `serviceUrl` claim must
    match the activity's.
  - Only personal chats are accepted: no team channels, group chats or other bots.
  - Before a bot token is sent anywhere, the `serviceUrl` must be an https Microsoft host from an allowlist.
- **Address.** `<serviceUrl>|<conversation id>` of the user's 1:1 chat with the bot.
- **Linking.** **Connect Microsoft Teams** opens a chat with the bot. Send it `link CODE`.
- **Capabilities.** Markdown replies, "typing…", and Adaptive Card buttons for approvals (positive or destructive)
  and options. Files the agent attaches are sent as links.

## Signal

Signal has no official bot API, so Checkme talks to a
[signal-cli-rest-api](https://github.com/bbernhard/signal-cli-rest-api) that you host and register to a number
yourself (`app/channels/signal.py`). Checkme never registers or runs Signal itself.

- **Setup.**
  1. Run signal-cli-rest-api in `normal` or `native` mode. `json-rpc` mode has no receive endpoint.
  2. Register or link a number in it.
  3. Set `SIGNAL_API_URL`, for example `http://signal-api:8080` on a private network, and `SIGNAL_NUMBER`.
     `SIGNAL_API_TOKEN` is optional: it's sent as a bearer token for an API behind an authenticating proxy. Don't
     expose the API to the internet without one.
- **Worker.** In the worker process it polls `GET /v1/receive/<number>` and handles direct messages only. Group
  messages, receipts, typing events and sync messages are ignored. Errors back off exponentially.
- **Address.** The sender's E.164 number, or their Signal UUID when they hide their number.
- **Linking.** Send `link CODE` to the Checkme number. The card links to `signal.me`.
- **Messages.**
  - Replies use Signal's styled text (bold, italic, strikethrough, monospace).
  - Approvals are "Reply YES or NO".
  - Voice notes and files you send are read. Files the agent attaches are sent as links.

## Adding a channel

1. Write `app/channels/<id>.py`: a `Channel` subclass, with `register(...)` at the bottom, and import it in
   `registry._load`.
2. Add its webhook route, if it has one. Verify the signature, parse each message into an
   `Inbound(channel=<id>, address=<sender id>, ...)`, call `service.claim_message(db, message_id, <id>)`, and then
   run `service.handle_inbound` in the background.
3. Add its settings to `app/config.py`. `enabled()` must be False until they are set.
4. Add tests: parsing, signature checks, sending (with a mock transport), and a DB round trip.
