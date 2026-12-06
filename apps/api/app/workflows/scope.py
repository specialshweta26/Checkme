"""What one workflow step may use (docs/AGENT_BUILDER.md phase 3): a narrower set than its agent's own.

The workflow runner sets STEP_SCOPE around a step's agent turn; run_deep_agent reads it. Each key is a list of ids
(or slugs) the step may use, or missing/None for "everything the agent has".

    {"connectors": [connector ids], "skills": [skill ids], "apis": [API connection slugs or ids]}
"""

from __future__ import annotations

import contextvars

STEP_SCOPE: contextvars.ContextVar[dict | None] = contextvars.ContextVar("workflow_step_scope", default=None)
KEYS = ("connectors", "skills", "apis")
# Connectors every step keeps: the shared computer is how agents read files and browse, not a third-party account.
ALWAYS = frozenset({"computer"})


def current() -> dict:
    return STEP_SCOPE.get() or {}


def allowed(key: str) -> list[str] | None:
    value = current().get(key)
    return None if value is None else [str(v) for v in value]


def filter_connectors(conns: list) -> list:
    only = allowed("connectors")
    if only is None:
        return conns
    return [c for c in conns if str(getattr(c, "slug", "")) in ALWAYS or str(getattr(c, "id", "")) in only or str(getattr(c, "slug", "")) in only]


def filter_skills(skills: list) -> list:
    only = allowed("skills")
    if only is None:
        return skills

    def sid(s) -> str:
        return str(s.get("id") if isinstance(s, dict) else getattr(s, "id", ""))

    return [s for s in skills if sid(s) in only]
