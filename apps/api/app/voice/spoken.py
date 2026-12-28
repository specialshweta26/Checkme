"""Whether this turn came from a voice conversation (docs/VOICE.md): the answer is read aloud, so it is written for it."""

from __future__ import annotations

from contextvars import ContextVar

SPOKEN: ContextVar[bool] = ContextVar("spoken_turn", default=False)

RULES = (
    "The user is talking to you and hears your answer read aloud. Answer the way a person would say it: the result first, "
    "one to four short sentences. No headings, tables, bullet lists, links or code in the spoken part; round long numbers and "
    "say what matters most. If there is more worth reading, say it's on their screen and offer to go on. Their words come from "
    "speech recognition, so read past small mistakes, and ask one short question when a name, number or date is unclear. "
    "Before anything that sends, changes or pays, say exactly what you prepared and ask for a clear yes. "
)
