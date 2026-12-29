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

Tests: `apps/api/tests/test_chat_window_db.py`.
