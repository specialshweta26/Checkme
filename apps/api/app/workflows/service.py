"""Workflows: validation, schedules and storage (docs/AGENT_BUILDER.md)."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import User, Workflow, WorkflowRun, WorkspaceAgent
from app.security import random_token
from app.workflows import templates

MODES = ("flow", "single", "sequential", "parallel", "router", "supervisor")  # flow: free connections (workflows/flow.py)
PLANNED_MODES: tuple[str, ...] = ()
# Modes with a lead step, kept in the workflow's `merge` field: the merge step, the router or the supervisor.
LEAD_MODES = ("parallel", "router", "supervisor")
LEAD_DEFAULTS = {
    "parallel": ("Merge", "Combine the branch outputs into one clear result. Note any branch that failed."),
    "router": ("Router", "Pick the one step that fits the input best."),
    "supervisor": ("Supervisor", "Get the work done well using the workers, then write the final result."),
}
RESERVED_IDS = ("merge", "router", "supervisor")
TRIGGERS = ("manual", "schedule", "webhook", "mail", "meeting", "page")
# Triggers that run through a linked automation (app/automations), kept in options["automation_id"].
AUTOMATION_TRIGGERS = ("mail", "meeting", "page")
# Triggers whose input comes from other people or the web, so steps run with untrusted_input.
UNTRUSTED_TRIGGERS = ("webhook", "mail", "meeting", "page")
DELIVER_ON = ("always", "success", "failure")
SCHEDULE_KINDS = ("interval", "daily", "weekdays", "weekly")
MAX_STEPS = 20
MAX_INSTRUCTION = 40_000  # characters of one step's instruction, about 10k tokens
MAX_WORKFLOWS = 30
MIN_INTERVAL = 15
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


class WorkflowError(ValueError):
    pass


PROPOSAL_DAYS = 7  # a proposal nobody saved is deleted after this many days


def is_proposed(row) -> bool:
    """A draft the chat agent proposed (options.status = "proposed"): off, no trigger armed, no webhook secret, and
    turned on only by Save & enable on its card in chat (enable_proposal)."""
    return (getattr(row, "options", None) or {}).get("status") == "proposed"


def _tz(user: User) -> ZoneInfo:
    try:
        return ZoneInfo(user.timezone or "UTC")
    except Exception:  # noqa: BLE001
        return ZoneInfo("UTC")


def _text(value, limit: int) -> str:
    return str(value or "").strip()[:limit]


def _agent_ref(value) -> str | None:
    if not value:
        return None
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError) as exc:
        raise WorkflowError("A step names an unknown agent.") from exc


OPTIONS = ("memory", "approve_before_run", "deliver", "budget", "layout")
MAX_RUNS_PER_DAY = 500
MAX_TURNS_PER_RUN = 200
MAX_NOTES = 12


MAX_HANDOFF = 4  # agents one step may hand part of its work to


def clean_model(raw) -> dict | None:
    """The model one step runs on: {"use": "fast"} (Lumio's small model) or {"key_id", "model"} (one of the user's own
    keys). Empty means the agent's own. Ownership is checked in check_agents."""
    if not raw:
        return None
    if isinstance(raw, str):
        raw = {"use": raw}
    if not isinstance(raw, dict):
        raise WorkflowError("A step's model must be an object.")
    if raw.get("use"):
        if raw["use"] != "fast":
            raise WorkflowError('A step\'s model is "fast" or a model on one of your keys.')
        return {"use": "fast"}
    if not raw.get("key_id"):
        return None
    try:
        key = str(uuid.UUID(str(raw["key_id"])))
    except (TypeError, ValueError) as exc:
        raise WorkflowError("A step names a model key you don't have.") from exc
    name = _text(raw.get("model"), 160)
    if not name:
        raise WorkflowError("Pick a model for the step, or use the agent's own.")
    return {"key_id": key, "model": name}


def clean_handoff(raw, agent_id: str | None) -> list[str]:
    """Agents a step may hand part of its work to (docs/HANDOFFS.md)."""
    if not raw:
        return []
    if not isinstance(raw, list):
        raise WorkflowError("A step's handoff must be a list of agents.")
    out = [a for a in dict.fromkeys(_agent_ref(v) for v in raw) if a and a != agent_id]
    if len(out) > MAX_HANDOFF:
        raise WorkflowError(f"A step can hand work to at most {MAX_HANDOFF} agents.")
    return out


SCOPE_KEYS = ("connectors", "skills", "apis", "knowledge")


def clean_scope(raw) -> dict:
    """A step's narrower tools: {"connectors": [...], "skills": [...], "apis": [...], "knowledge": [...]}; a missing key
    means all."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key in SCOPE_KEYS:
        value = raw.get(key)
        if value is None:
            continue
        if not isinstance(value, list):
            raise WorkflowError(f"A step's {key} must be a list.")
        out[key] = [str(v)[:80] for v in value if str(v).strip()][:50]
    return out


def clean_options(raw, current: dict | None = None) -> dict:
    """memory (bool), approve_before_run (bool) and deliver (where results go). Secrets in deliver are encrypted
    here and never serialized back (see public_options)."""
    out = dict(current or {})
    if not isinstance(raw, dict):
        raise WorkflowError("Options must be an object.")
    for key in ("memory", "approve_before_run"):
        if key in raw:
            out[key] = bool(raw.get(key))
    if "deliver" in raw:
        out["deliver"] = clean_deliver(raw.get("deliver"), dict((current or {}).get("deliver") or {}))
    if "budget" in raw:
        out["budget"] = clean_budget(raw.get("budget"))
        if not out["budget"]:
            out.pop("budget")
    if "layout" in raw:
        out["layout"] = clean_layout(raw.get("layout"))
        if not out["layout"]:
            out.pop("layout")
    return out


MAX_LAYOUT = 40  # nodes with a saved position: trigger, lead, steps, output
CANVAS_MAX = 12000  # pixels


def clean_layout(raw) -> dict:
    """Canvas positions the user arranged: {node_id: {"x": n, "y": n}}. Only where nodes sit; editing is the form."""
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise WorkflowError("layout must be an object.")
    out = {}
    for key, pos in list(raw.items())[:MAX_LAYOUT]:
        node = _text(key, 60)
        if not node or not isinstance(pos, dict):
            continue
        try:
            x, y = float(pos.get("x")), float(pos.get("y"))
        except (TypeError, ValueError):
            continue
        out[node] = {"x": round(max(0.0, min(x, CANVAS_MAX))), "y": round(max(0.0, min(y, CANVAS_MAX)))}
    return out


def clean_budget(raw) -> dict:
    """{"runs_per_day": n, "turns_per_run": n}: caps for one workflow. Agent budgets (app/budgets) apply as well."""
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise WorkflowError("budget must be an object.")
    out = {}
    for key, hi in (("runs_per_day", MAX_RUNS_PER_DAY), ("turns_per_run", MAX_TURNS_PER_RUN)):
        value = raw.get(key)
        if value in (None, "", 0):
            continue
        n = _int(value, -1)
        if n < 1 or n > hi:
            raise WorkflowError(f"budget.{key} must be between 1 and {hi}.")
        out[key] = n
    return out


TEAMS_HOSTS = (".webhook.office.com", ".logic.azure.com", ".api.powerplatform.com")


def _teams_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return (parts.scheme == "https" and len(url) <= 1000 and parts.port in (None, 443) and not parts.username
                and (parts.hostname or "").endswith(TEAMS_HOSTS))  # fmt: skip
    except ValueError:
        return False


def clean_deliver(raw, current: dict) -> dict:
    """{"on": always|success|failure, "email": bool, "channel": bool, "channels": [channel ids], "slack_url": str|"",
    "teams_url": str|"", "webhook_url": str|""}. A URL left out keeps
    the saved one; an empty string removes it."""
    from app.security import encrypt

    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise WorkflowError("deliver must be an object.")
    out = dict(current)
    if "on" in raw:
        if raw["on"] not in DELIVER_ON:
            raise WorkflowError(f"deliver.on must be one of: {', '.join(DELIVER_ON)}.")
        out["on"] = raw["on"]
    out.setdefault("on", "always")
    if "email" in raw:
        out["email"] = bool(raw["email"])
    if "channel" in raw:
        out["channel"] = bool(raw["channel"])
    if "channels" in raw:
        from app.channels import registry

        if not isinstance(raw["channels"] or [], list):
            raise WorkflowError("deliver.channels must be a list.")
        picked = list(dict.fromkeys(str(c).strip().lower() for c in raw["channels"] or [] if str(c).strip()))
        unknown = [c for c in picked if c not in registry.ids()]
        if unknown:
            raise WorkflowError(f"Unknown channel {unknown[0]}. Use: {', '.join(registry.ids())}.")
        out["channels"] = picked
        if not picked:
            out.pop("channels")
    if "teams_url" in raw:
        url = str(raw.get("teams_url") or "").strip()
        if not url:
            out.pop("teams", None)
        else:
            if not _teams_url(url):
                raise WorkflowError("A Teams delivery needs the address of a Teams incoming webhook or its Workflows webhook (https://…webhook.office.com or …logic.azure.com).")
            out["teams"] = {"enc": encrypt(url), "hint": urlsplit(url).hostname or "Teams"}
    if "slack_url" in raw:
        url = str(raw.get("slack_url") or "").strip()
        if not url:
            out.pop("slack", None)
        else:
            if not re.fullmatch(r"https://hooks\.slack\.com/[A-Za-z0-9/_-]{10,300}", url):
                raise WorkflowError("A Slack delivery needs an incoming-webhook URL (https://hooks.slack.com/…).")
            out["slack"] = {"enc": encrypt(url), "hint": "hooks.slack.com/…" + url[-4:]}
    if "webhook_url" in raw:
        url = str(raw.get("webhook_url") or "").strip()
        if not url:
            out.pop("webhook", None)
        else:
            if not url.startswith("https://") or len(url) > 500:
                raise WorkflowError("A webhook delivery needs an https:// URL.")
            keep = (out.get("webhook") or {}).get("secret_enc") if (out.get("webhook") or {}).get("url") == url else None
            out["webhook"] = {"url": url, "secret_enc": keep or encrypt(random_token(24))}
    return out


def public_options(options: dict | None) -> dict:
    """Options for the browser: no encrypted values."""
    opts = dict(options or {})
    d = dict(opts.get("deliver") or {})
    if d:
        opts["deliver"] = {
            "on": d.get("on") or "always",
            "email": bool(d.get("email")),
            "channel": bool(d.get("channel")),
            "channels": list(d.get("channels") or []),
            "slack": (d.get("slack") or {}).get("hint") or "",
            "teams": (d.get("teams") or {}).get("hint") or "",
            "webhook_url": (d.get("webhook") or {}).get("url") or "",
        }
    opts.pop("automation_id", None)
    return opts


def clean_notes(raw) -> list[dict]:
    if not isinstance(raw, list):
        raise WorkflowError("Notes must be a list.")
    now = datetime.now(timezone.utc).isoformat()
    out = []
    for item in raw[:MAX_NOTES]:
        text = _text(item.get("text") if isinstance(item, dict) else item, 500)
        if text:
            out.append({"text": text, "at": (item.get("at") if isinstance(item, dict) else None) or now, "run_id": (item.get("run_id") if isinstance(item, dict) else None)})
    return out


CONDITION_TYPES = ("contains", "not_contains", "field", "judge")


def clean_condition(raw) -> dict | None:
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise WorkflowError("A step's condition must be an object.")
    kind = raw.get("type") or "contains"
    if kind not in CONDITION_TYPES:
        raise WorkflowError(f"A condition's type must be one of: {', '.join(CONDITION_TYPES)}.")
    value = raw.get("value")
    if isinstance(value, bool):
        value = "true" if value else "false"
    elif isinstance(value, (int, float)):
        value = str(value)  # 0 is a value too
    out = {"type": kind, "value": _text(value, 500)}
    if kind == "field":
        from app.workflows.engine import CONDITION_OPS

        out["path"] = _text(raw.get("path"), 200)
        out["op"] = raw.get("op") or "=="
        if not out["path"]:
            raise WorkflowError("A field condition needs the field's path, such as overdue or totals.count.")
        if out["op"] not in CONDITION_OPS:
            raise WorkflowError(f"A condition's operator must be one of: {', '.join(CONDITION_OPS)}.")
        if value is None and out["op"] not in ("exists", "empty", "not_empty"):
            raise WorkflowError(f'The condition on "{out["path"]}" needs a value to compare with.')
    elif not out["value"]:
        raise WorkflowError("A condition needs the text or question to check.")
    return out


def clean_output_schema(raw) -> dict | None:
    if not raw:
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise WorkflowError("The output schema isn't valid JSON.") from exc
    if not isinstance(raw, dict) or "type" not in raw:
        raise WorkflowError('The output schema must be a JSON Schema object with a "type", such as {"type": "object"}.')
    if len(json.dumps(raw)) > 6000:
        raise WorkflowError("The output schema is too long.")
    return raw


def clean_for_each(raw) -> dict | None:
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise WorkflowError("A step's for_each must be an object.")
    src = raw.get("from") or "previous"
    if src not in ("previous", "input"):
        raise WorkflowError('for_each.from must be "previous" or "input".')
    from app.workflows.engine import MAX_ITEMS

    return {
        "from": src,
        "path": _text(raw.get("path"), 200),
        "max": max(1, min(_int(raw.get("max"), MAX_ITEMS), MAX_ITEMS)),
        "concurrency": max(1, min(_int(raw.get("concurrency"), 3), 5)),
    }


def clean_retry(raw) -> dict | None:
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise WorkflowError("A step's retry must be an object.")
    from app.workflows.engine import MAX_ATTEMPTS

    attempts = max(1, min(_int(raw.get("attempts"), 2), MAX_ATTEMPTS))
    return {"attempts": attempts, "backoff_s": max(1, min(_int(raw.get("backoff_s"), 5), 60))} if attempts > 1 else None


def _int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


FIELD_TYPES = ("string", "number", "integer", "boolean", "array", "object")
_REF = re.compile(r"[A-Za-z0-9_.-]{1,40}")


def _ref(value, what: str) -> str:
    ref = _text(value, 40) or "previous"
    if ref not in ("previous", "input") and not _REF.fullmatch(ref):
        raise WorkflowError(f"{what} must be previous, input or an earlier step's id.")
    return ref


def _path(value, what: str) -> str:
    path = _text(value, 200)
    if path and not re.fullmatch(r"[^\s{}]{1,200}", path):
        raise WorkflowError(f"{what} must be a path like rows.0.id.")
    return path


def clean_block(kind: str, raw, index: int) -> dict:
    """The `config` of a step that isn't an agent (app/workflows/blocks.py)."""
    from app.workflows import blocks, sandbox

    cfg = raw if isinstance(raw, dict) else {}
    where = f"Step {index + 1}"
    if kind == "api":
        from . import http_api
        try:
            return http_api.config(cfg)
        except (ValueError, RecursionError) as exc:
            raise WorkflowError(f"{where} has an invalid API configuration. {exc}") from exc
    if kind == "code":
        code = str(cfg.get("code") or "")
        try:
            sandbox.check(code)
        except sandbox.CodeError as exc:
            raise WorkflowError(f"{where}: {exc}") from exc
        return {"code": code}
    if kind == "transform":
        rename = cfg.get("rename") or {}
        if not isinstance(rename, dict):
            raise WorkflowError(f"{where}: rename must map new names to paths.")
        out = {"from": _ref(cfg.get("from"), f"{where}'s source"), "pick": _path(cfg.get("pick"), f"{where}'s pick")}
        clean_rename = {}
        for new, path in list(rename.items())[:30]:
            name = _text(new, 60)
            if name:
                clean_rename[name] = _path(path, f"{where}'s rename") or "."
        if clean_rename:
            out["rename"] = clean_rename
        template = str(cfg.get("template") or "")[: blocks.MAX_TEMPLATE]
        if template.strip():
            out["template"] = template
        if not (out["pick"] or clean_rename or template.strip()):
            raise WorkflowError(f"{where}: a transform needs a pick, a rename or a template.")
        return out
    if kind == "dedup":
        return {"from": _ref(cfg.get("from"), f"{where}'s source"), "path": _path(cfg.get("path"), f"{where}'s path"),
                "key": _path(cfg.get("key"), f"{where}'s key")}  # fmt: skip
    if kind == "merge":
        how = cfg.get("how") or "concat"
        if how not in blocks.MERGE_HOW:
            raise WorkflowError(f"{where}: merge must be one of: {', '.join(blocks.MERGE_HOW)}.")
        src = cfg.get("from") or []
        if not isinstance(src, list):
            raise WorkflowError(f"{where}: merge's from must be a list of step ids.")
        return {"how": how, "from": [_ref(x, f"{where}'s from") for x in src[:MAX_STEPS] if str(x).strip()]}
    if kind == "if":
        cond = clean_condition(cfg.get("condition"))
        if not cond:
            raise WorkflowError(f"{where}: say what the If checks.")
        if cfg.get("each") is True:
            if cond["type"] != "field":
                raise WorkflowError(f"{where}: to send each row its own way, the If has to check a field of the row. Put a prompt or code step before it that adds one.")
            return {"condition": cond, "each": True, "path": _path(cfg.get("path"), f"{where}'s path")}
        return {"condition": cond}
    if kind == "filter":
        raw_where = cfg.get("where") or []
        wheres = [clean_condition(c) for c in (raw_where if isinstance(raw_where, list) else [raw_where])[:8]]
        if any(c and c["type"] != "field" for c in wheres):
            raise WorkflowError(f"{where}: a filter checks fields of each row.")
        out = {"from": _ref(cfg.get("from"), f"{where}'s source"), "path": _path(cfg.get("path"), f"{where}'s path"),
               "where": [c for c in wheres if c], "sort": _path(cfg.get("sort"), f"{where}'s sort"),
               "order": "desc" if cfg.get("order") == "desc" else "asc", "limit": max(0, min(_int(cfg.get("limit"), 0), blocks.MAX_ROWS))}  # fmt: skip
        if not (out["where"] or out["sort"] or out["limit"]):
            raise WorkflowError(f"{where}: say which rows to keep, how to sort them or how many.")
        return out
    if kind == "prompt":
        prompt = _text(cfg.get("prompt"), MAX_INSTRUCTION)
        if not prompt:
            raise WorkflowError(f"{where}: write what to ask the model.")
        fields = cfg.get("fields") or {}
        if not isinstance(fields, dict):
            raise WorkflowError(f"{where}: fields must map names to types.")
        clean_fields = {}
        for key, spec in list(fields.items())[:20]:
            spec = spec if isinstance(spec, dict) else {"type": str(spec or "string")}
            if not _REF.fullmatch(str(key)) or spec.get("type") not in FIELD_TYPES:
                raise WorkflowError(f"{where}: a field needs a simple name and one of the types {', '.join(FIELD_TYPES)}.")
            clean_fields[str(key)] = {k: v for k, v in spec.items() if k in ("type", "enum", "description", "items")}
        if len(json.dumps(clean_fields)) > 6000:
            raise WorkflowError(f"{where}: the fields are too long.")
        return {"from": _ref(cfg.get("from"), f"{where}'s source"), "path": _path(cfg.get("path"), f"{where}'s path"), "prompt": prompt,
                "each": cfg.get("each") is True, **({"fields": clean_fields} if clean_fields else {})}  # fmt: skip
    if kind == "switch":
        from app.workflows.flow import MAX_CASES

        cases: list[dict] = []
        for n, raw_case in enumerate((cfg.get("cases") or [])[:MAX_CASES] if isinstance(cfg.get("cases"), list) else []):
            row = raw_case if isinstance(raw_case, dict) else {"name": raw_case}
            name = _text(row.get("name"), 60)
            if not name:
                raise WorkflowError(f"{where}: give every path a name.")
            cid = _text(row.get("id"), 40) or f"c{n + 1}"
            if any(c["id"] == cid for c in cases):
                raise WorkflowError(f"{where}: two paths have the same id.")
            cases.append({"id": cid, "name": name, "when": _text(row.get("when"), 500)})
        if len(cases) < 2:
            raise WorkflowError(f"{where} needs at least two paths to choose from.")
        return {"instruction": _text(cfg.get("instruction"), 4000), "cases": cases}
    if kind == "sub_workflow":
        try:
            wf_id = str(uuid.UUID(str(cfg.get("workflow_id") or "")))
        except (TypeError, ValueError) as exc:
            raise WorkflowError(f"{where}: pick the workflow to run.") from exc
        return {"workflow_id": wf_id, "from": _ref(cfg.get("from"), f"{where}'s source")}
    raise WorkflowError(f"{where}: unknown step type {kind!r}.")


def clean_step(raw: dict, index: int, *, free: bool = False) -> dict:
    """``free``: in a flow no step is a lead, so none of their ids is taken."""
    if not isinstance(raw, dict):
        raise WorkflowError("Each step must be an object.")
    from app.workflows.blocks import TYPES

    kind = raw.get("type") or "agent"
    if kind not in TYPES:
        raise WorkflowError(f"A step's type must be one of: {', '.join(TYPES)}.")
    sid = _text(raw.get("id"), 40) or f"s{index + 1}"
    ok_id = sid not in ("trigger", "result") if free else sid not in RESERVED_IDS and not re.fullmatch(r"d\d+", sid)
    more = {"on_error": "continue"} if raw.get("on_error") == "continue" else {}
    if kind != "agent":
        return {
            "id": sid if ok_id else f"s{index + 1}",
            "name": _text(raw.get("name"), 80) or f"Step {index + 1}",
            "type": kind,
            "agent_id": None,
            "instruction": _text(raw.get("instruction"), 2000),  # a note on what it does; nothing runs it
            "config": clean_block(kind, raw.get("config"), index),
            **({"condition": clean_condition(raw.get("condition"))} if raw.get("condition") else {}),
            **more,
        }
    instruction = _text(raw.get("instruction"), MAX_INSTRUCTION)
    if not instruction:
        raise WorkflowError(f"Step {index + 1} needs an instruction.")
    return {
        "id": sid if ok_id else f"s{index + 1}",
        "name": _text(raw.get("name"), 80) or f"Step {index + 1}",
        "agent_id": _agent_ref(raw.get("agent_id")),
        "role": _text(raw.get("role"), 1000),
        "instruction": instruction,
        **({"app": _text(raw.get("app"), 60)} if _text(raw.get("app"), 60) else {}),  # the one app this step works in
        **({"scope": clean_scope(raw.get("scope"))} if clean_scope(raw.get("scope")) else {}),
        **{k: v for k, v in (
            ("condition", clean_condition(raw.get("condition"))),
            ("output_schema", clean_output_schema(raw.get("output_schema"))),
            ("for_each", clean_for_each(raw.get("for_each"))),
            ("retry", clean_retry(raw.get("retry"))),
            ("model", clean_model(raw.get("model"))),
            ("handoff", clean_handoff(raw.get("handoff"), _agent_ref(raw.get("agent_id")))),
        ) if v},
        **more,
    }


def clean_schedule(raw: dict | None) -> dict:
    raw = raw or {}
    kind = raw.get("kind") or "daily"
    if kind not in SCHEDULE_KINDS:
        raise WorkflowError(f"Schedule must be one of: {', '.join(SCHEDULE_KINDS)}.")
    if kind == "interval":
        try:
            every = int(raw.get("every_minutes") or 60)
        except (TypeError, ValueError) as exc:
            raise WorkflowError("Every how many minutes?") from exc
        if every < MIN_INTERVAL:
            raise WorkflowError(f"A workflow can run at most every {MIN_INTERVAL} minutes.")
        return {"kind": kind, "every_minutes": min(every, 7 * 24 * 60)}
    at = _text(raw.get("at"), 5) or "09:00"
    try:
        hh, mm = (int(p) for p in at.split(":"))
        if not (0 <= hh < 24 and 0 <= mm < 60):
            raise ValueError
    except ValueError as exc:
        raise WorkflowError("Time must look like 09:30.") from exc
    out = {"kind": kind, "at": f"{hh:02d}:{mm:02d}"}
    if kind == "weekly":
        try:
            day = str(raw.get("weekday", 0)).strip().lower()
            names = [d.lower() for d in WEEKDAYS]
            wd = next((i for i, d in enumerate(names) if len(day) >= 3 and d.startswith(day)), None)
            wd = int(day) if wd is None else wd
        except (TypeError, ValueError) as exc:
            raise WorkflowError("Pick a day of the week.") from exc
        if not 0 <= wd <= 6:
            raise WorkflowError("Pick a day of the week.")
        out["weekday"] = wd
    return out


def clean_trigger(raw: dict | None) -> dict:
    raw = raw or {}
    kind = raw.get("type") or "manual"
    if kind not in TRIGGERS:
        raise WorkflowError(f"Trigger must be one of: {', '.join(TRIGGERS)}.")
    if kind == "schedule":
        return {"type": kind, "schedule": clean_schedule(raw.get("schedule"))}
    if kind == "mail":
        sender = " ".join(str(raw.get("sender") or "").split()).lower()[:200]
        if not sender:
            raise WorkflowError("A mail trigger needs a sender to watch: an address, @domain or name.")
        return {"type": kind, "sender": sender}
    if kind == "meeting":
        from app.automations.triggers import minutes_before

        return {"type": kind, "minutes": minutes_before(raw.get("minutes") or 15)}
    if kind == "page":
        from app.automations import watches

        url = str(raw.get("url") or "").strip()
        try:
            url = watches.clean_url(url)
        except Exception as exc:  # noqa: BLE001
            raise WorkflowError(f"That page can't be watched: {exc}") from exc
        from urllib.parse import urlparse

        host = urlparse(url).hostname or ""
        if not url.startswith(("https://", "http://")) or "://" in url.split("://", 1)[1] or "." not in host:
            raise WorkflowError("A page trigger needs the page's https:// address.")
        return {"type": kind, "url": url, "every_minutes": watches.every(raw.get("every_minutes") or 60),
                "phrase": _text(raw.get("phrase"), 200)}  # fmt: skip
    return {"type": kind}


def schedule_label(trigger: dict) -> str:
    if trigger.get("type") == "webhook":
        return "When the webhook is called"
    if trigger.get("type") == "mail":
        return f"When mail arrives from {trigger.get('sender') or 'a sender'}"
    if trigger.get("type") == "meeting":
        return f"{trigger.get('minutes') or 15} minutes before each meeting"
    if trigger.get("type") == "page":
        what = f' shows "{trigger["phrase"]}"' if trigger.get("phrase") else " changes"
        return f"When {trigger.get('url') or 'the page'}{what}"
    if trigger.get("type") != "schedule":
        return "When you run it"
    s = trigger.get("schedule") or {}
    if s.get("kind") == "interval":
        m = s.get("every_minutes") or 60
        return f"Every {m // 60} hours" if m % 60 == 0 and m >= 120 else ("Every hour" if m == 60 else f"Every {m} minutes")
    at = s.get("at") or "09:00"
    if s.get("kind") == "weekdays":
        return f"Weekdays at {at}"
    if s.get("kind") == "weekly":
        return f"Every {WEEKDAYS[int(s.get('weekday') or 0)]} at {at}"
    return f"Every day at {at}"


def next_run(trigger: dict, tz: ZoneInfo, after: datetime | None = None) -> datetime | None:
    """The next time a scheduled workflow is due, in UTC, strictly after `after` (default now)."""
    if trigger.get("type") != "schedule":
        return None
    s = trigger.get("schedule") or {}
    now = (after or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if s.get("kind") == "interval":
        return now + timedelta(minutes=max(MIN_INTERVAL, int(s.get("every_minutes") or 60)))
    hh, mm = (int(p) for p in (s.get("at") or "09:00").split(":"))
    local = now.astimezone(tz)
    cand = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    for _ in range(9):
        if cand > local:
            ok = True
            if s.get("kind") == "weekdays":
                ok = cand.weekday() < 5
            elif s.get("kind") == "weekly":
                ok = cand.weekday() == int(s.get("weekday") or 0)
            if ok:
                return cand.astimezone(timezone.utc)
        # Step a calendar day in local time so the wall-clock time survives daylight-saving changes.
        cand = (cand + timedelta(days=1)).replace(hour=hh, minute=mm, tzinfo=None).replace(tzinfo=tz)
    return None


def clean_workflow(body: dict, *, partial: bool = False, current: Workflow | None = None) -> dict:
    from app.workflows import flow

    out: dict = {}
    if not partial or "name" in body:
        name = _text(body.get("name"), 120)
        if not name:
            raise WorkflowError("Give the workflow a name.")
        out["name"] = name
    if "description" in body:
        out["description"] = _text(body.get("description"), 2000)
    mode = body.get("mode", current.mode if current else "sequential")
    if mode in PLANNED_MODES:
        raise WorkflowError(f"{mode.capitalize()} workflows are coming in a later phase; use sequential or parallel for now.")
    if mode not in MODES:
        raise WorkflowError(f"Mode must be one of: {', '.join(MODES)}.")
    if not partial or "mode" in body:
        out["mode"] = mode
    if not partial or "steps" in body:
        raw_steps = body.get("steps") or []
        if not isinstance(raw_steps, list) or not raw_steps:
            raise WorkflowError("Add at least one step.")
        if len(raw_steps) > MAX_STEPS:
            raise WorkflowError(f"A workflow can have at most {MAX_STEPS} steps.")
        steps = [clean_step(s, i, free=mode == flow.MODE) for i, s in enumerate(raw_steps)]
        seen: set[str] = set()
        for i, s in enumerate(steps):
            if s["id"] in seen:
                s["id"] = f"s{i + 1}-{random_token(3)}"
            seen.add(s["id"])
        if mode == flow.MODE:
            try:
                flow.link(steps, raw_steps)
            except ValueError as exc:
                raise WorkflowError(str(exc)) from exc
        out["steps"] = steps
    elif mode == flow.MODE and current is not None and current.mode != flow.MODE:
        raise WorkflowError("Send the steps with their connections to turn this into a flow.")
    steps_now = out.get("steps") if "steps" in out else (current.steps if current else [])
    if mode == "single" and len(steps_now or []) > 1:
        raise WorkflowError("A single-agent workflow has one step. Use sequential or parallel for more.")
    if mode == "parallel" and len(steps_now or []) < 2:
        raise WorkflowError("A parallel workflow needs at least two branches.")
    for i, st in enumerate(steps_now or []):
        if (st.get("for_each") or {}).get("from") == "previous" and mode != flow.MODE and (i == 0 or mode != "sequential"):
            raise WorkflowError(f'Step {i + 1} loops over the previous step\'s output, but nothing runs before it. Loop over the input instead.')
        if st.get("for_each") and mode in ("router", "supervisor"):
            raise WorkflowError("Loops work in single, sequential and parallel workflows.")
        if st.get("condition") and mode in ("router", "supervisor"):
            raise WorkflowError("Conditions work in single, sequential and parallel workflows; a router or supervisor already decides.")
    ids_so_far: list[str] = []
    for i, st in enumerate(steps_now or []):
        kind = st.get("type") or "agent"
        if kind != "agent":
            if kind in flow.BRANCHING and mode != flow.MODE:
                raise WorkflowError(f'Step {i + 1}: an If or a Choose a path step needs connections, so use mode "flow".')
            if mode not in ("flow", "single", "sequential", "parallel"):
                raise WorkflowError(f"Step {i + 1}: {kind} steps work in single, sequential and parallel workflows.")
            cfg = st.get("config") or {}
            refs = [cfg.get("from")] if isinstance(cfg.get("from"), str) else list(cfg.get("from") or [])
            for ref in refs:
                if ref in ("previous", "input", None, ""):
                    continue
                if mode == flow.MODE:
                    if ref in flow.ancestors(steps_now, st["id"]):
                        continue
                    raise WorkflowError(f'"{st.get("name")}" reads a step that doesn\'t run before it. Connect that step first, or read the previous step.')
                if mode != "sequential" or ref not in ids_so_far:
                    raise WorkflowError(f'Step {i + 1} reads step "{ref}", which isn\'t an earlier step of this sequential workflow.')
            if kind == "merge" and mode != flow.MODE and (mode != "sequential" or i == 0):
                raise WorkflowError(f"Step {i + 1}: a merge step joins earlier steps, so it needs a sequential workflow and a step before it.")
            if kind == "sub_workflow" and current is not None and cfg.get("workflow_id") == str(current.id):
                raise WorkflowError(f"Step {i + 1}: a workflow can't run itself.")
        ids_so_far.append(st.get("id") or "")
    if mode == "router" and len(steps_now or []) < 2:
        raise WorkflowError("A router workflow needs at least two steps to choose from.")
    mode_changed = bool(current) and mode != current.mode
    if mode in LEAD_MODES and ("merge" in body or not partial or mode_changed):
        m = body.get("merge") or {}
        if mode_changed and "merge" not in body:
            m = {}
        name, instruction = LEAD_DEFAULTS[mode]
        out["merge"] = {
            "name": _text(m.get("name"), 80) or name,
            # The router is a small-model decision, not an agent turn.
            "agent_id": None if mode == "router" else _agent_ref(m.get("agent_id")),
            "role": _text(m.get("role"), 1000),
            "instruction": _text(m.get("instruction"), MAX_INSTRUCTION) or instruction,
            **({"scope": clean_scope(m.get("scope"))} if mode != "router" and clean_scope(m.get("scope")) else {}),
            **({"model": clean_model(m.get("model"))} if mode != "router" and clean_model(m.get("model")) else {}),
        }
    if not partial or "trigger" in body:
        out["trigger"] = clean_trigger(body.get("trigger"))
    if "enabled" in body:
        out["enabled"] = bool(body.get("enabled"))
    if "options" in body and body.get("options") is not None:
        out["options"] = clean_options(body.get("options"), dict(current.options or {}) if current is not None else {})
    if "notes" in body:
        out["notes"] = clean_notes(body.get("notes"))
    return out


def _agent_ids(wf: dict) -> set[str]:
    ids = {s.get("agent_id") for s in wf.get("steps") or [] if s.get("agent_id")}
    if (wf.get("merge") or {}).get("agent_id"):
        ids.add(wf["merge"]["agent_id"])
    for s in wf.get("steps") or []:
        ids.update(s.get("handoff") or [])
    return ids


async def check_subworkflows(db: AsyncSession, user: User, steps: list, self_id=None) -> None:
    """A sub_workflow step must name another workflow of this user."""
    ids = {(s.get("config") or {}).get("workflow_id") for s in steps or [] if s.get("type") == "sub_workflow"}
    ids.discard(None)
    if not ids:
        return
    if self_id is not None and str(self_id) in ids:
        raise WorkflowError("A workflow can't run itself as a step.")
    rows = (
        await db.execute(select(Workflow.id).where(Workflow.user_id == user.id, Workflow.id.in_([uuid.UUID(i) for i in ids])))
    ).scalars().all()
    if len(rows) != len(ids):
        raise WorkflowError("A sub-workflow step names a workflow you don't have.")


async def check_agents(db: AsyncSession, user: User, wf: dict) -> None:
    await check_subworkflows(db, user, wf.get("steps") or [], wf.get("_self"))
    for step in [*(wf.get("steps") or []), wf.get("merge") or {}]:
        if step.get("model"):
            from app.model_keys import service as model_keys

            try:
                await model_keys.check_step_model(db, user, step["model"])
            except model_keys.ModelKeyError as exc:
                raise WorkflowError(f'"{step.get("name") or "Step"}": {exc}') from exc
    ids = _agent_ids(wf)
    if not ids:
        return
    rows = (
        await db.execute(
            select(WorkspaceAgent.id).where(
                WorkspaceAgent.user_id == user.id, WorkspaceAgent.id.in_([uuid.UUID(i) for i in ids])
            )
        )
    ).scalars().all()
    if len(rows) != len(ids):
        raise WorkflowError("A step names an agent you don't have.")


def hash_secret(secret: str) -> str:
    return hashlib.sha256((secret or "").encode()).hexdigest()


def secret_matches(secret: str, stored: str | None) -> bool:
    return bool(stored) and hmac.compare_digest(hash_secret(secret), stored or "")


def webhook_url(wf_id) -> str:
    return f"{get_settings().public_web_url}/api/workflow-hooks/{wf_id}"


def serialize(row: Workflow, tz: ZoneInfo | None = None, *, last_run: dict | None = None) -> dict:
    trigger = row.trigger or {"type": "manual"}
    return {
        "id": str(row.id),
        "name": row.name,
        "description": row.description or "",
        "mode": row.mode,
        "steps": list(row.steps or []),
        "merge": dict(row.merge or {}) if row.mode in LEAD_MODES else None,
        "trigger": trigger,
        "trigger_label": schedule_label(trigger),
        "webhook_url": webhook_url(row.id) if trigger.get("type") == "webhook" else None,
        "webhook_ready": bool(row.webhook_secret_hash),
        "template_key": row.template_key or "",
        "enabled": bool(row.enabled),
        "proposed": is_proposed(row),
        "options": public_options(row.options),
        "notes": list(row.notes or []),
        "next_run_at": row.next_run_at.isoformat() if row.next_run_at else None,
        "last_run_at": row.last_run_at.isoformat() if row.last_run_at else None,
        "last_run": last_run,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def serialize_run(run: WorkflowRun, *, full: bool = True) -> dict:
    steps = list(run.steps or [])
    if not full:
        def slim(rec: dict) -> dict:
            out = {k: v for k, v in rec.items() if k not in ("output", "input", "data")}
            if rec.get("items"):
                out["items"] = [slim(i) for i in rec["items"]]
            return out

        steps = [slim(s) for s in steps]
    dur = None
    if run.started_at and run.finished_at:
        dur = int((run.finished_at - run.started_at).total_seconds() * 1000)
    return {
        "id": str(run.id),
        "workflow_id": str(run.workflow_id),
        "trigger": run.trigger,
        "status": run.status,
        "input": run.input or "",
        "output": (run.output or "") if full else (run.output or "")[:400],
        "error": run.error or "",
        "steps": steps,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "duration_ms": dur,
        "deliveries": list((run.meta or {}).get("deliveries") or []),
    }


def apply(row: Workflow, data: dict, user: User) -> None:
    for key, value in data.items():
        setattr(row, key, value)
    if row.mode not in LEAD_MODES:
        row.merge = {}
    row.next_run_at = next_run(row.trigger or {}, _tz(user)) if row.enabled else None


async def count_workflows(db: AsyncSession, user: User) -> int:
    return int(
        (await db.execute(select(func.count()).select_from(Workflow).where(Workflow.user_id == user.id))).scalar() or 0
    )


async def create(db: AsyncSession, user: User, body: dict, *, template_key: str = "", proposed: bool = False) -> tuple[Workflow, str | None]:
    """Create a workflow. Returns it and, for a webhook trigger, the secret (shown once). A proposal (from chat) is
    saved off, with no trigger armed and no secret, until enable_proposal."""
    if await count_workflows(db, user) >= MAX_WORKFLOWS:
        raise WorkflowError(f"You can have at most {MAX_WORKFLOWS} workflows.")
    data = clean_workflow(body)
    await check_agents(db, user, data)
    row = Workflow(user_id=user.id, template_key=template_key, enabled=True, description="", merge={}, options={}, notes=[])
    if proposed:
        data["enabled"] = False
        data["options"] = {**(data.get("options") or {}), "status": "proposed"}
    apply(row, data, user)
    secret = None
    if proposed:
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return row, None
    if (row.trigger or {}).get("type") == "webhook":
        secret = random_token(24)
        row.webhook_secret_hash = hash_secret(secret)
    db.add(row)
    await db.flush()
    await sync_automation(db, user, row)
    await db.commit()
    await db.refresh(row)
    return row, secret


def template_body(key: str) -> dict:
    t = templates.get_template(key)
    if t is None:
        raise WorkflowError("Unknown template.")
    # One that starts by itself and works in the user's apps stays off until they have connected those and turn it on.
    waits = (t.get("trigger") or {}).get("type", "manual") != "manual" and any(s.get("app") for s in t["steps"])
    return {
        "enabled": not waits,
        "name": t["name"],
        "description": t["summary"],
        "mode": t["mode"],
        "steps": [{"id": f"s{i + 1}", **s} for i, s in enumerate(t["steps"])],
        "merge": t.get("merge") or {},
        "trigger": t.get("trigger") or {"type": "manual"},
        "options": dict(t.get("options") or {}),
    }


async def get_owned(db: AsyncSession, user: User, wf_id) -> Workflow:
    try:
        uid = wf_id if isinstance(wf_id, uuid.UUID) else uuid.UUID(str(wf_id))
    except (TypeError, ValueError) as exc:
        raise LookupError("Workflow not found.") from exc
    row = await db.get(Workflow, uid)
    if row is None or row.user_id != user.id:
        raise LookupError("Workflow not found.")
    return row


async def enable_proposal(db: AsyncSession, user: User, row: Workflow) -> tuple[Workflow, str | None]:
    """Save & enable on a proposal card: the draft becomes a normal workflow, on, with its trigger armed."""
    if not is_proposed(row):
        raise WorkflowError("That workflow was already saved.")
    opts = dict(row.options or {})
    opts.pop("status", None)
    row.options = opts
    row.enabled = True
    row.next_run_at = next_run(row.trigger or {}, _tz(user))
    secret = None
    if (row.trigger or {}).get("type") == "webhook" and not row.webhook_secret_hash:
        secret = random_token(24)
        row.webhook_secret_hash = hash_secret(secret)
    await sync_automation(db, user, row)
    await db.commit()
    await db.refresh(row)
    return row, secret


async def update(db: AsyncSession, user: User, row: Workflow, body: dict) -> tuple[Workflow, str | None]:
    if is_proposed(row) and body.get("enabled"):
        raise WorkflowError("This workflow is a proposal. Turn it on with Save & enable, in the canvas or on its card in chat.")
    data = clean_workflow(body, partial=True, current=row)
    await check_agents(db, user, {"steps": data.get("steps") or [], "merge": data.get("merge") or {}, "_self": row.id})
    was_webhook = (row.trigger or {}).get("type") == "webhook"
    apply(row, data, user)
    secret = None
    if is_proposed(row):
        await db.commit()
        await db.refresh(row)
        return row, None
    if (row.trigger or {}).get("type") == "webhook" and not was_webhook and not row.webhook_secret_hash:
        secret = random_token(24)
        row.webhook_secret_hash = hash_secret(secret)
    await sync_automation(db, user, row)
    await db.commit()
    await db.refresh(row)
    return row, secret


async def sync_automation(db: AsyncSession, user: User, row: Workflow) -> None:
    """Mail, meeting and page triggers run through a linked automation (app/automations) that starts this workflow.
    Create, update or remove it to match the workflow. The link is options["automation_id"]."""
    from app.models import Automation

    trig = row.trigger or {}
    opts = dict(row.options or {})
    linked = await db.get(Automation, int(opts["automation_id"])) if opts.get("automation_id") else None
    if linked is not None and linked.user_id != user.id:
        linked = None
    if trig.get("type") not in AUTOMATION_TRIGGERS:
        if linked is not None:
            await db.delete(linked)
        if "automation_id" in opts:
            opts.pop("automation_id")
            row.options = opts
        return
    kind = trig["type"]
    if kind == "page":
        from app.connectors.urlsafety import UnsafeUrl, validate_public_url

        try:
            await validate_public_url(trig["url"])
        except UnsafeUrl as exc:
            raise WorkflowError(f"That page can't be watched: {exc}") from exc
    pattern = {"mail": trig.get("sender"), "meeting": str(trig.get("minutes") or 15), "page": trig.get("url")}[kind]
    if linked is None or linked.trigger_type != kind:
        if linked is not None:
            await db.delete(linked)
        from app.agents.service import ensure_default_agent

        chief = await ensure_default_agent(db, user)
        linked = Automation(user_id=user.id, agent_id=chief.id, trigger_type=kind, requires_approval=True, state={})
        db.add(linked)
    if linked.trigger != pattern:
        linked.state = {}  # a new sender, page or timing starts fresh
    linked.name = f"Workflow · {row.name}"[:200]
    linked.trigger = pattern
    linked.condition = trig.get("phrase") or "" if kind == "page" else ""
    linked.action = f'Start the workflow "{row.name}".'
    linked.enabled = bool(row.enabled)
    linked.every_minutes = int(trig.get("every_minutes") or 60) if kind == "page" else 60
    await db.flush()
    opts["automation_id"] = linked.id
    row.options = opts


async def delete_stale_proposals(db: AsyncSession) -> int:
    """Proposals nobody saved within PROPOSAL_DAYS are deleted (they never ran and have no trigger armed)."""
    from sqlalchemy import delete

    cutoff = datetime.now(timezone.utc) - timedelta(days=PROPOSAL_DAYS)
    res = await db.execute(delete(Workflow).where(Workflow.options["status"].astext == "proposed", Workflow.created_at < cutoff))
    await db.commit()
    return int(res.rowcount or 0)


async def run_counts(db: AsyncSession, user: User, days: int = 7) -> dict:
    """Runs per workflow and status over the last `days` days: {workflow_id: {status: n}, "_total": {status: n}}."""
    since = datetime.now(timezone.utc) - timedelta(days=max(1, min(days, 90)))
    rows = (
        await db.execute(
            select(WorkflowRun.workflow_id, WorkflowRun.status, func.count())
            .where(WorkflowRun.user_id == user.id, WorkflowRun.created_at >= since)
            .group_by(WorkflowRun.workflow_id, WorkflowRun.status)
        )
    ).all()
    out: dict = {"_total": {}}
    for wf_id, status, n in rows:
        out.setdefault(str(wf_id), {})[status] = int(n)
        out["_total"][status] = out["_total"].get(status, 0) + int(n)
    return out


async def delete_workflow(db: AsyncSession, row: Workflow) -> None:
    from app.models import Automation

    aid = (row.options or {}).get("automation_id")
    if aid:
        linked = await db.get(Automation, int(aid))
        if linked is not None and linked.user_id == row.user_id:
            await db.delete(linked)
    await db.delete(row)
    await db.commit()


async def rotate_secret(db: AsyncSession, row: Workflow) -> str:
    secret = random_token(24)
    row.webhook_secret_hash = hash_secret(secret)
    await db.commit()
    return secret


async def list_for(db: AsyncSession, user: User) -> list[dict]:
    rows = (
        await db.execute(select(Workflow).where(Workflow.user_id == user.id).order_by(Workflow.created_at.desc()))
    ).scalars().all()
    last: dict = {}
    if rows:
        runs = (
            await db.execute(
                select(WorkflowRun)
                .where(WorkflowRun.user_id == user.id)
                .order_by(WorkflowRun.created_at.desc())
                .limit(200)
            )
        ).scalars().all()
        for r in runs:
            last.setdefault(r.workflow_id, serialize_run(r, full=False))
    tz = _tz(user)
    return [serialize(r, tz, last_run=last.get(r.id)) for r in rows]


async def list_runs(db: AsyncSession, user: User, wf: Workflow, limit: int = 30) -> list[dict]:
    rows = (
        await db.execute(
            select(WorkflowRun)
            .where(WorkflowRun.workflow_id == wf.id, WorkflowRun.user_id == user.id)
            .order_by(WorkflowRun.created_at.desc())
            .limit(max(1, min(limit, 100)))
        )
    ).scalars().all()
    return [serialize_run(r, full=False) for r in rows]


async def get_run(db: AsyncSession, user: User, run_id) -> WorkflowRun:
    try:
        uid = run_id if isinstance(run_id, uuid.UUID) else uuid.UUID(str(run_id))
    except (TypeError, ValueError) as exc:
        raise LookupError("Run not found.") from exc
    row = await db.get(WorkflowRun, uid)
    if row is None or row.user_id != user.id:
        raise LookupError("Run not found.")
    return row
