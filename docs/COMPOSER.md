# The message box

Text on top; below it `+`, the agent's model, the microphone, and talk or send (`apps/web/app/chat/page.tsx`).

`+` (`components/ComposerMenu.tsx`) is a popover on wide screens and a sheet on phones:

- **Photos and files**; files can also be pasted or dropped on the box.
- **Take a screenshot**: one picture of a tab, window or screen picked in the browser's own dialog. Only where the browser
  offers it (not on phones or in the desktop app).
- **Add from library**: files from the user's own chats (`GET /api/files/recent`, `POST /api/files/reuse`).
- **Use a connected app**, **Web search**, **Deep research**, **Create image**, **Business report**, **Slide deck** (docs/REPORTS.md), **Think longer**: for the next message only.
  They show as chips, go with the message as `app`, `tool` and `think`, and are kept in the message's `meta.pick`, so
  Retry repeats them.
- **Reply style**: for every reply until changed.

Server side (`app/chat/picks.py`): an explicit pick replaces the guess about the kind of turn, keeps that tool's group
loaded, and is stated in the turn's context. Think longer runs the agent's model with high reasoning for that message
(`llm_gateway.THINK_HARDER`); a model without a reasoning setting ignores it. Teammates' and background runs don't
inherit the tool or app. Group chats offer files and reply style only.
