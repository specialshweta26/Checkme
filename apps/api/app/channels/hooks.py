"""Hook points other modules plug into without the channel code knowing about them.

Inbound triage (docs/OPENHUMAN_PARITY.md group 4): before a plain channel message starts an agent job, a triage
function may decide to answer it directly, ignore it, or turn it into a brief for the agent. Register one with
``set_triage``; with none registered every message goes to the agent as before.

    async def triage(db, user, link, text) -> Decision | None
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Awaitable, Callable

log = logging.getLogger(__name__)


@dataclass
class Decision:
    action: str  # reply | brief | ignore | pass
    text: str = ""


TriageFn = Callable[..., Awaitable["Decision | None"]]
_triage: TriageFn | None = None


def set_triage(fn: TriageFn | None) -> None:
    global _triage
    _triage = fn


async def triage(db, user, link, text: str) -> Decision | None:
    """The registered triage decision, or None (send to the agent unchanged). A failing triage never drops a message."""
    if _triage is None:
        return None
    try:
        decision = await _triage(db, user, link, text)
    except Exception as exc:  # noqa: BLE001
        log.warning("channel triage failed: %s", type(exc).__name__)
        return None
    if decision is None or decision.action not in {"reply", "brief", "ignore"}:
        return None
    if decision.action == "reply" and not decision.text.strip():
        return None
    return decision
