# Chat

**Chat** (`/chat`) is the default window. The agents, Chief of Staff included, are listed under **Agents** in the
sidebar, each with its own window (`/chat?agent=<id>`); groups have theirs (`/chat?group=<id>`).

- A chat belongs to one window. `chat_sessions.channel` is `main` for the Chat page and empty for its agent's or
  group's own window. `POST /api/chat` takes `channel: "main"` instead of an agent id.
- Chat holds what the user writes there, every workflow run (one chat per step) and the goals planned from the Goals
  page. The main agent answers; in a workflow step's chat, the agent that ran the step does.
- A goal is followed up in the chat where it was planned. Planning it again on the Chat page moves its follow-ups there.
- **New chat** and **Past chats** are in every window: in the chat header, under the top bar on phones, and in the
  sidebar. Past chats lists only that window's chats. `GET /api/chat/sessions` returns the newest 40 of each window.
- Clearing an agent's conversation leaves the Chat page alone.
- The web app uses the id `main` (`MAIN_CHAT` in `app/lib.ts`) where a window is named by its agent.

## Home

With no messages, the Chat page shows its home (`components/ChatHome.tsx`): a greeting, the most urgent item of
[Needs you](NEEDS_YOU.md) ready to decide, what comes after it, and what the agents are working on. Opening `/chat` continues
the last chat for 30 minutes (`HOME_AFTER_MS`); after that it opens on the home, and the chat is under Past chats. A link to a
chat (`?c=<session id>`) always opens it. Agents' own windows keep their welcome.

## Work view

- **Screen beside the chat:** in windows of 1180px or more, the live screen opens next to the chat, with Take over, Full
  screen and Close. Smaller windows and the desktop app show it over the whole window. Teaching a task is always full screen.
- **Steps:** while an agent uses the computer, its last five steps are listed above the status line.
- **Approval card** (`components/ApprovalCard.tsx`): what an agent prepared and stopped before doing, with everything it
  contains. Approve sends "Yes" with the same approval tokens as typing it; Leave it declines; writing what to change works too.

## Emails in an answer

- Each email an answer talks about can be opened right under the words about it, with that email's attachments. The reply's
  `meta.mail_threads` lists them (`_mail_threads` in `app/agent/deep.py`, up to 100): the emails that were opened, and those of
  a list whose subject or sender the answer names. `components/mailSections.ts` finds each one's place in the answer.
- `MAIL_ITEMS` (`app/agent/read_context.py`) asks for one numbered item per email; three or more automatic notices of one kind are
  one item with a count, and `_grouped_mail` gives each of them that item's title (`group`) so all their buttons sit under it. It is in the full prompt and in the short one
  a plain read uses; a rule in only one of them is missed. Emails older than the period asked for get no button.
- Attachments are listed by name (`GET /api/chat/mail/files`) and fetched only when one is opened (`POST /api/chat/mail/file`).

Tests: `apps/api/tests/test_chat_window_db.py`, `test_mail_links.py`, `test_mail_answer_files.py`.

## Long chats

A follow-up can be about something said 5 or 50 messages ago, so the assistant is given the whole chat word for word, up to
`history_chars` (60,000 characters, about 15,000 tokens). Very long old messages are shortened and can be reread in full with
`read_history`. When a chat outgrows that, its oldest half is folded into a running summary after the reply is out
(`app/chat/window.py`, `app/agent/thread_summary.py`): names, dates, amounts, decisions, and questions put off for later. The
summary comes first, then everything after it word for word. For exact words from the folded part the assistant uses
`search_history`, which ranks this chat's messages by the words they share with the query.
