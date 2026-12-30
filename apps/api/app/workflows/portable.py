"""Workflows as portable JSON: export, import and the copy shared with a team (docs/AGENT_BUILDER.md phase 6).

What leaves the account: the name, mode, steps (role, instruction, conditions, schemas, loops, retries), the lead step,
the trigger's settings and the memory, approval and budget options. What never does:

- secrets: webhook and delivery secrets, Slack URLs and anything in an instruction that looks like a key or password;
- the account's own ids: agents travel by name, and connectors and skills chosen for a step are dropped (API
  connections travel by slug);
- run history and the notes kept between runs.
"""

from __future__ import annotations

import json
import re
from typing import Any

FORMAT = "lumio.workflow"
VERSION = 1
MAX_BYTES = 200_000
# A sub_workflow step keeps its workflow's id: importing it into another account asks to pick that workflow again.
_STEP_KEYS = ("id", "name", "role", "instruction", "condition", "output_schema", "for_each", "retry", "type", "config", "after", "on_error", "app")
_TOKEN = re.compile(r"\S{8,}")


def _mask(text: str) -> str:
    """Hide tokens that look like credentials (API keys, passwords) in free text."""
    from app.skills.service import looks_secret

    def repl(m: re.Match) -> str:
        tok = m.group(0)
        if looks_secret(tok) or re.match(r"(?i)^(sk|pk|rk|ghp|gho|xox[abp]|AKIA)[-_A-Za-z0-9]{6,}", tok):
            return "••••(hidden)"
        return tok

    return _TOKEN.sub(repl, text or "")


def _step_out(step: dict, agent_names: dict) -> dict:
    out = {k: step[k] for k in _STEP_KEYS if step.get(k) not in (None, "", {}, []) or (k == "after" and k in step)}
    for k in ("role", "instruction"):
        if k in out:
            out[k] = _mask(out[k])
    if step.get("agent_id") and agent_names.get(str(step["agent_id"])):
        out["agent"] = agent_names[str(step["agent_id"])]
    apis = (step.get("scope") or {}).get("apis")
    if apis is not None:
        out["scope"] = {"apis": list(apis)}
    return out


def export_spec(row: Any, agents: list) -> dict:
    names = {str(a.id): a.name for a in agents}
    trig = dict(row.trigger or {"type": "manual"})
    opts = dict(row.options or {})
    lead = dict(row.merge or {})
    spec = {
        "format": FORMAT,
        "version": VERSION,
        "name": row.name,
        "description": row.description or "",
        "mode": row.mode,
        "steps": [_step_out(s, names) for s in (row.steps or [])],
        "trigger": trig,
        "options": {k: opts[k] for k in ("memory", "approve_before_run", "budget") if k in opts},
    }
    if lead and row.mode in ("parallel", "router", "supervisor"):
        spec["merge"] = _step_out(lead, names)
    return spec


def import_body(spec: Any, agents: list) -> dict:
    """A create body from exported JSON. Raises ValueError for something that isn't an export."""
    if isinstance(spec, str):
        if len(spec.encode()) > MAX_BYTES:
            raise ValueError("That file is too large.")
        try:
            spec = json.loads(spec)
        except ValueError as exc:
            raise ValueError("That isn't valid JSON.") from exc
    if not isinstance(spec, dict) or spec.get("format") != FORMAT:
        raise ValueError("That isn't an exported Lumio workflow.")
    if int(spec.get("version") or 0) > VERSION:
        raise ValueError("That workflow was exported by a newer Lumio.")
    if len(json.dumps(spec).encode()) > MAX_BYTES:
        raise ValueError("That workflow is too large.")
    by_name = {a.name.lower(): str(a.id) for a in agents}

    def step_in(s: Any) -> dict:
        s = dict(s or {}) if isinstance(s, dict) else {}
        out = {k: s[k] for k in _STEP_KEYS if k in s}
        agent = str(s.get("agent") or "").lower()
        out["agent_id"] = by_name.get(agent) if agent else None
        if isinstance(s.get("scope"), dict) and isinstance(s["scope"].get("apis"), list):
            out["scope"] = {"apis": s["scope"]["apis"]}
        return out

    body = {
        "name": str(spec.get("name") or "Imported workflow")[:120],
        "description": str(spec.get("description") or "")[:2000],
        "mode": spec.get("mode") or "sequential",
        "steps": [step_in(s) for s in (spec.get("steps") or [])][:20],
        "trigger": spec.get("trigger") if isinstance(spec.get("trigger"), dict) else {"type": "manual"},
    }
    if isinstance(spec.get("merge"), dict):
        body["merge"] = step_in(spec["merge"])
    opts = spec.get("options") if isinstance(spec.get("options"), dict) else {}
    body["options"] = {k: opts[k] for k in ("memory", "approve_before_run", "budget") if k in opts}
    return body
