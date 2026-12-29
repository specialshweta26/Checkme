"""What the user picked in the message box for one message (docs/COMPOSER.md): a tool, a connected app, more thinking.

An explicit choice, so nothing is guessed from the wording: the turn keeps that tool's group loaded, and the model is
told what was picked in this turn's context. It holds for the user's own message only, not for a teammate's or a
background job's run.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass

# tool -> (the tool group it needs, see agent/tool_scope.py; the kind of turn, see agent/fast_path.py; what the model is told)
TOOLS: dict[str, tuple[str, str, str]] = {
    "search": ("", "quick_web", "Web search. Look this up with web_search before you answer, even if you think you know, and give "
               "the dates and source links. If one search isn't enough, read more pages with one web_read call."),
    "research": ("research", "deep", "Deep research. Work from many independent sources: plan the questions, use research_crawl "
                 "and web_read, compare what the sources say, and write a structured report with the findings, where sources "
                 "disagree, what is uncertain, and a link for each claim. Use the user's own connected sources too when the "
                 "topic is about their work. If one thing decides the direction and isn't clear, ask it first."),
    "image": ("media", "direct", "Create an image. Make it with generate_image from what they describe, using any attached image or "
              "earlier message as context. Ask only if there is nothing to go on."),
    "report": ("office", "deep", "Business report. First do the analysis for what they ask, from the sources themselves: go back to the data "
               "even if an earlier message covered it, and go deeper (longer periods, breakdowns, comparisons, causes). Then make it "
               "with create_report, format report. If there is no subject to go on, ask for it."),
    "slides": ("office", "deep", "Slide deck. First do the analysis for what they ask, from the sources themselves: go back to the data "
               "even if an earlier message covered it, and go deeper (longer periods, breakdowns, comparisons, causes). Then make it "
               "with create_report, format deck. If there is no subject to go on, ask for it."),
}  # fmt: skip


@dataclass(frozen=True)
class Pick:
    tool: str = ""
    app: str = ""  # a connector's slug
    think: bool = False

    def __bool__(self) -> bool:
        return bool(self.tool or self.app or self.think)

    @property
    def group(self) -> str:
        return TOOLS[self.tool][0] if self.tool else ""

    @property
    def kind(self) -> str:
        return TOOLS[self.tool][1] if self.tool else ""

    def meta(self) -> dict:
        """Kept with the user's message, so the chat shows what was picked and Retry repeats it."""
        return {k: v for k, v in (("tool", self.tool), ("app", self.app), ("think", self.think)) if v}


PICK: ContextVar[Pick] = ContextVar("message_pick", default=Pick())


def read(tool: str = "", app: str = "", think: bool = False) -> Pick:
    return Pick(tool if tool in TOOLS else "", str(app or "").strip()[:60], bool(think))


def note(pick: Pick, connectors: list) -> str:
    """The lines for this turn's context."""
    lines = []
    if pick.tool:
        lines.append(f"In the message box the user picked: {TOOLS[pick.tool][2]}")
    if pick.app:
        conn = next((c for c in connectors or [] if str(getattr(c, "slug", "")) == pick.app), None)
        if conn is not None:
            name = getattr(conn, "alias", None) or getattr(conn, "name", "") or pick.app
            lines.append(f"In the message box the user picked their connected app {name} (connector {pick.app}): use it for this "
                         "request, and name it if it can't do what they ask.")  # fmt: skip
        else:
            lines.append("In the message box the user picked a connected app that you can't use. Say so in one line and that it can "
                         "be given to you in your About panel, then help with what you have.")  # fmt: skip
    return "\n".join(lines)
