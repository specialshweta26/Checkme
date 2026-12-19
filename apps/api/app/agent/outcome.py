"""How a worker's run ends (docs/OPENHUMAN_PARITY.md group 4, phase 2).

Every worker (a delegated job, a teammate asked in a group, a workflow or supervisor step) ends in one of three states:

- ``done``: it has a result;
- ``question``: it needs something only the user can give. The job parks as ``waiting_input`` and resumes on the answer;
- ``incomplete``: it could not finish. It says why (root cause), what it tried and the next step.

A worker never ends in silence: a crash, a timeout, a stalled run or the no-progress breaker all write an
``incomplete`` report from what is known (the error and the steps on the timeline).
"""

from __future__ import annotations

from typing import Any

DONE = "done"
QUESTION = "question"
INCOMPLETE = "incomplete"

MAX_FIELD = 600
MAX_TRIED = 8


def _line(value: Any, limit: int = MAX_FIELD) -> str:
    return " ".join(str(value or "").split())[:limit]


def clean(raw: Any) -> dict | None:
    """A model's or caller's incomplete report -> {root_cause, tried, next_step}, or None when there is no root cause."""
    if not isinstance(raw, dict):
        return None
    root = _line(raw.get("root_cause"))
    if not root:
        return None
    tried = raw.get("tried")
    if isinstance(tried, str):
        tried = [tried]
    items = [_line(t, 200) for t in (tried if isinstance(tried, list) else [])]
    return {
        "root_cause": root,
        "tried": [t for t in items if t][:MAX_TRIED],
        "next_step": _line(raw.get("next_step")) or "Tell me how you'd like to proceed.",
    }


def report_text(report: dict) -> str:
    """The report as the user and a parent agent read it."""
    lines = [f"Couldn't finish: {report['root_cause']}"]
    if report.get("tried"):
        lines.append("Tried: " + "; ".join(report["tried"]))
    lines.append(f"Next step: {report['next_step']}")
    return "\n".join(lines)


def tried_from_steps(steps: list[dict] | None) -> list[str]:
    """The last distinct timeline steps (JobProgress.steps), newest last."""
    seen: list[str] = []
    for step in steps or []:
        text = _line(step.get("text") if isinstance(step, dict) else step, 200)
        if text and text not in seen:
            seen.append(text)
    return seen[-MAX_TRIED:]


def from_exception(exc: BaseException, steps: list[dict] | None = None) -> dict:
    """A crashed run's report."""
    why = _line(str(exc)) or type(exc).__name__
    return {
        "root_cause": f"The run stopped with an error: {why}",
        "tried": tried_from_steps(steps),
        "next_step": "Run it again; if the same error comes back, change the task or check the connection it names.",
    }


def stalled(steps: list[dict] | None = None, *, why: str = "") -> dict:
    """A run stopped because nothing happened for too long (the stall watchdog) or a worker gave up mid-way."""
    return {
        "root_cause": why or "Nothing happened for several minutes, so the run was stopped.",
        "tried": tried_from_steps(steps),
        "next_step": "Run it again; a narrower task or a site that responds faster usually gets through.",
    }


def state_of(result: dict | None) -> str:
    """done / question / incomplete for a finished agent turn's result dict."""
    if not isinstance(result, dict):
        return DONE
    if result.get("question"):
        return QUESTION
    if clean(result.get("incomplete")):
        return INCOMPLETE
    if result.get("error") and not str(result.get("text") or "").strip():
        return INCOMPLETE
    return DONE


def incomplete_of(result: dict | None) -> dict | None:
    """The incomplete report in a result: the worker's own, or one made from a bare error."""
    if not isinstance(result, dict):
        return None
    own = clean(result.get("incomplete"))
    if own:
        return own
    if result.get("error") and not str(result.get("text") or "").strip():
        return {"root_cause": _line(result["error"]), "tried": [], "next_step": "Run it again or change the task."}
    return None
