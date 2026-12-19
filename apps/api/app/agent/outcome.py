"""How a worker's run ends (docs/OPENHUMAN_PARITY.md group 4, phase 2).

Every worker (a delegated job, a teammate asked in a group, a workflow or supervisor step) ends in one of three states:

- ``done``: it has a result;
- ``question``: it needs something only the user can give. The job parks as ``waiting_input`` and resumes on the answer;
- ``incomplete``: it could not finish. It says why (root cause), what it tried and the next step.

A worker never ends in silence: a crash, a timeout, a stalled run or the no-progress breaker all write an
``incomplete`` report from what is known (the error and the steps on the timeline).
"""

from __future__ import annotations

import re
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


# ---- a worker that gives up in prose ----
#
# A worker that can't finish should call report_incomplete, but a model sometimes just writes "I couldn't read the page"
# and ends. A cheap check on the final reply catches that: a reply with give-up wording goes to one small-model call,
# which says whether the task was actually finished and, if not, writes the report from the reply and the timeline.

_GAVE_UP = re.compile(
    r"\b(couldn[’']?t|could not|can[’']?t|cannot|unable to|wasn[’']?t able|was not able|not able to|failed|failing|"
    r"error|blocked|denied|forbidden|quota|timed? out|not (?:reachable|available|accessible)|no access|gave up|"
    r"didn[’']?t work|did not work)\b",
    re.I,
)

_CHECK = """You check how a background task ended. Given the task, the worker's final reply and the steps it took,
decide whether the task was finished. Return JSON only:
{"finished": true} when the reply delivers what the task asked for (even with caveats), or
{"finished": false, "root_cause": str, "tried": [str], "next_step": str} when it did not: root_cause is the real
blocker in one sentence, tried lists what the worker attempted (from the reply and steps), next_step is the one thing
that would unblock it. A reply that only explains why it couldn't do the task is not finished, even when the worker
re-planned its work into "report the failure". Use only what the reply and steps say; never invent."""

_PLAN_STEP = re.compile(r"^(plan:|going over what write.todos|writing the reply|finishing what)", re.I)


def looks_unfinished(text: str) -> bool:
    """Give-up wording in a final reply: only then is the small-model check worth a call. False when the check is off."""
    from app.config import get_settings

    if not getattr(get_settings(), "worker_gave_up_check", True):
        return False
    return bool(_GAVE_UP.search(text or ""))


async def infer_incomplete(task: str, reply: str, steps: list[dict] | None = None, *, db: Any = None, user: Any = None,
                           agent: Any = None, timeout_s: float = 15.0) -> tuple[dict | None, str]:  # fmt: skip
    """(the incomplete report, or None; what the check decided) for a reply that may have given up in prose. The
    second value is "unfinished", "finished" or "skipped: <why>" and is shown in the job's timeline."""
    import asyncio
    import json
    import logging

    from app import llm_gateway
    from app.inbox.service import parse_json_object
    from app.llm import chat_complete, small_model

    tried = [t for t in tried_from_steps(steps) if not _PLAN_STEP.search(t)]
    body = json.dumps({"task": _line(task, 3000), "final_reply": _line(reply, 3000), "steps": tried}, ensure_ascii=False)
    messages = [
        {"role": "system", "content": _CHECK},
        # JSON mode needs the word "json" in the input messages; the system prompt doesn't count.
        {"role": "user", "content": "Check this and answer in JSON:\n" + body},
    ]

    async def call() -> str:
        tokens = await llm_gateway.enter(db, user, agent) if user is not None else []
        try:
            resp = await chat_complete(messages, response_format={"type": "json_object"}, max_tokens=400, model=small_model())
        finally:
            llm_gateway.leave(tokens)
        return resp.choices[0].message.content or ""

    try:
        data = parse_json_object(await asyncio.wait_for(call(), timeout_s))
    except Exception as exc:  # noqa: BLE001 - the job keeps its reply as it was
        logging.getLogger(__name__).warning("give-up check skipped: %s", type(exc).__name__)
        return None, f"skipped: {type(exc).__name__}"
    if data.get("finished") is not False:
        return None, "finished"
    report = clean(data)
    return (report, "unfinished") if report else (None, "skipped: no report")
