"""Steps that don't call an agent (OpenHuman parity, group 3 phase 2): code, transform, dedup, sub_workflow, merge.

A step's `type` picks one; its settings are in `config`. They run in the engine's process in milliseconds (code in
its sandbox, app/workflows/sandbox.py), cost no agent turns, and pass JSON on like a step with an output schema.

Where a step reads from (`config.from`): "previous" (the step before it), "input" (the run's input) or an earlier
step's id. Paths are like `rows.0.id` or `rows[0].id` (engine.get_path).

Nothing here touches the database: dedup asks `seen(step_id, keys)` and sub_workflow calls `run_sub(...)`, both given
by the runner.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Awaitable, Callable

from app.workflows import sandbox
from app.workflows.engine import get_path, parse_json

TYPES = ("agent", "api", "code", "transform", "dedup", "sub_workflow", "merge", "if", "switch")
BLOCK_TYPES = TYPES[1:]
MERGE_HOW = ("concat", "object", "zip")
MAX_DEPTH = 3  # sub_workflow: a workflow inside a workflow inside a workflow
MAX_TEMPLATE = 4000
MAX_KEYS = 500  # dedup: items checked per run

SeenCheck = Callable[[str, list[str]], Awaitable[set]]
SubRunner = Callable[..., Awaitable[dict]]


class BlockError(RuntimeError):
    pass


def value_of(rec: dict | None) -> Any:
    """A step's output as data: its JSON if it has any, else its text (parsed when the text is JSON)."""
    if not rec:
        return None
    if rec.get("data") is not None:
        return rec["data"]
    text = rec.get("output") or ""
    parsed = parse_json(text) if text.lstrip()[:1] in ("{", "[") else None
    return parsed if parsed is not None else text


def input_value(run_input: str) -> Any:
    text = run_input or ""
    parsed = parse_json(text) if text.lstrip()[:1] in ("{", "[") else None
    return parsed if parsed is not None else text


def source(ref: str | None, run_input: str, prev: dict | None, by_id: dict[str, dict]) -> Any:
    ref = (ref or "previous").strip()
    if ref == "input" or (ref == "previous" and prev is None):
        return input_value(run_input)
    if ref == "previous":
        return value_of(prev)
    if ref not in by_id:
        raise BlockError(f'There is no earlier step "{ref}" that ran in this run.')
    return value_of(by_id[ref])


def steps_view(by_id: dict[str, dict]) -> dict:
    """Earlier steps for code: by id and by name."""
    out: dict = {}
    for sid, rec in by_id.items():
        v = value_of(rec)
        out[sid] = v
        if rec.get("name"):
            out.setdefault(rec["name"], v)
    return out


# ---------------------------------------------------------------- transform


_PLACEHOLDER = re.compile(r"\{\{\s*([^{}]*?)\s*\}\}")


def render(template: str, item: Any) -> str:
    def one(m: re.Match) -> str:
        path = m.group(1)
        v = item if path in ("", ".", "item") else get_path(item, path)
        if v is None:
            return ""
        return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)

    return _PLACEHOLDER.sub(one, template)


def transform(cfg: dict, value: Any) -> Any:
    """pick a path, then rename fields ({new: path}) on the object or on each item of a list, then fill a template
    ("{{name}} owes {{amount}}") per item. Each part is optional."""
    if (cfg.get("pick") or "").strip():
        value = get_path(value, cfg["pick"])
    rename = cfg.get("rename") or {}
    if rename:
        def shape(item: Any) -> dict:
            return {new: (item if path in ("", ".") else get_path(item, path)) for new, path in rename.items()}

        value = [shape(x) for x in value] if isinstance(value, list) else shape(value)
    template = cfg.get("template") or ""
    if template:
        if isinstance(value, list):
            return "\n".join(render(template, x) for x in value)
        return render(template, value)
    return value


# ---------------------------------------------------------------- dedup


def key_of(item: Any, key_path: str) -> str:
    v = item if not key_path else get_path(item, key_path)
    raw = v if isinstance(v, str) else json.dumps(v, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


async def dedup(cfg: dict, value: Any, step_id: str, seen: SeenCheck | None) -> tuple[list, list[str], int]:
    """Items not seen in earlier runs (nor twice in this one). Returns (new items, their keys, how many were dropped).
    The keys are stored only when the run succeeds, so a failed run sees the same items again next time."""
    items = get_path(value, cfg["path"]) if (cfg.get("path") or "").strip() else value
    if isinstance(items, str):
        items = [ln.strip() for ln in items.splitlines() if ln.strip()]
    if not isinstance(items, list):
        raise BlockError("Dedup needs a list of items; point its path at one.")
    items = items[:MAX_KEYS]
    keys = [key_of(x, (cfg.get("key") or "").strip()) for x in items]
    old = await seen(step_id, list(dict.fromkeys(keys))) if seen and keys else set()
    out, kept, used = [], [], set()
    for item, k in zip(items, keys):
        if k in old or k in used:
            continue
        used.add(k)
        out.append(item)
        kept.append(k)
    return out, kept, len(items) - len(out)


# ---------------------------------------------------------------- merge


def merge(cfg: dict, by_id: dict[str, dict], order: list[str]) -> Any:
    """Join earlier outputs: concat (one list, or texts one after another), object ({step name: output}) or zip
    (item i of every list together)."""
    ids = [i for i in (cfg.get("from") or []) if i] or [i for i in order if i in by_id]
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise BlockError(f"Merge reads steps that didn't run: {', '.join(missing)}.")
    recs = [by_id[i] for i in ids]
    values = [value_of(r) for r in recs]
    how = cfg.get("how") or "concat"
    if how == "object":
        return {(r.get("name") or i): v for i, r, v in zip(ids, recs, values)}
    if how == "zip":
        lists = [v if isinstance(v, list) else [v] for v in values]
        names = [r.get("name") or i for i, r in zip(ids, recs)]
        return [dict(zip(names, row)) for row in zip(*lists)]
    if all(isinstance(v, str) for v in values):
        return "\n\n".join(v for v in values if v)
    out: list = []
    for v in values:
        out.extend(v if isinstance(v, list) else [v])
    return out


def _src(ref: str | None) -> str:
    ref = ref or "previous"
    return {"previous": "the previous step's output", "input": "the run's input"}.get(ref, f'step "{ref}"')


def describe(step: dict) -> str:
    """A block step in plain words, for cards and summaries."""
    kind = step.get("type")
    cfg = step.get("config") or {}
    if kind == "api":
        return f"{cfg.get('method')} {cfg.get('url')}"
    if kind == "code":
        first = next((ln.strip() for ln in (cfg.get("code") or "").splitlines() if ln.strip()), "")
        return f"runs a small piece of code (no agent): {first[:100]}"
    if kind == "transform":
        parts = []
        if cfg.get("pick"):
            parts.append(f"takes {cfg['pick']}")
        if cfg.get("rename"):
            parts.append("keeps " + ", ".join(list(cfg["rename"])[:6]))
        if cfg.get("template"):
            parts.append(f'writes "{cfg["template"][:60]}" per item')
        return f"reshapes {_src(cfg.get('from'))}: " + "; ".join(parts or ["as is"])
    if kind == "dedup":
        by = f" by {cfg['key']}" if cfg.get("key") else ""
        return f"keeps only items{by} from {_src(cfg.get('from'))} not seen in earlier runs"
    if kind == "merge":
        what = ", ".join(cfg.get("from") or []) or "every earlier step"
        return f"joins {what} ({cfg.get('how') or 'concat'})"
    if kind == "sub_workflow":
        return f"runs another workflow with {_src(cfg.get('from'))}"
    if kind == "if":
        c = cfg.get("condition") or {}
        what = {"contains": f'the text has "{c.get("value")}"', "not_contains": f'the text doesn\'t have "{c.get("value")}"',
                "field": f"{c.get('path')} {c.get('op')} {c.get('value') or ''}".strip()}.get(c.get("type"), c.get("value") or "")  # fmt: skip
        return f"goes one way for yes, another for no: {what}"
    if kind == "switch":
        return "picks one path: " + ", ".join(x["name"] for x in cfg.get("cases") or [])
    return "a step"


# ---------------------------------------------------------------- run one block


async def run_block(
    spec: dict,
    *,
    run_input: str,
    prev: dict | None,
    by_id: dict[str, dict],
    order: list[str],
    seen: SeenCheck | None = None,
    run_sub: SubRunner | None = None,
    rec: dict | None = None,
    save=None,
    run_id="",
) -> dict:
    """Run one non-agent step. Returns {"data"?, "text", "pending"?, "dedup_keys"?, "child_run"?}."""
    kind = spec.get("type")
    cfg = dict(spec.get("config") or {})
    if kind == "api":
        from . import http_api
        return await http_api.run(cfg, source(cfg.get("from"), run_input, prev, by_id), rec, save)
    if kind == "code":
        variables = {"input": input_value(run_input), "prev": value_of(prev), "steps": steps_view(by_id), "run_id": run_id}
        try:
            result = await sandbox.run(cfg.get("code") or "", variables)
        except sandbox.CodeError as exc:
            raise BlockError(str(exc)) from exc
        return _out(result)
    if kind == "transform":
        return _out(transform(cfg, source(cfg.get("from"), run_input, prev, by_id)))
    if kind == "dedup":
        items, keys, dropped = await dedup(cfg, source(cfg.get("from"), run_input, prev, by_id), spec.get("id") or "", seen)
        out = _out(items)
        out["dedup_keys"] = keys
        out["note"] = f"{len(items)} new, {dropped} seen before"
        return out
    if kind == "merge":
        return _out(merge(cfg, by_id, order))
    if kind == "sub_workflow":
        if run_sub is None:
            raise BlockError("Sub-workflows can't run here.")
        value = source(cfg.get("from"), run_input, prev, by_id)
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=1)
        res = await run_sub(str(cfg.get("workflow_id") or ""), text, existing=(rec or {}).get("child_run"), rec=rec)
        status = res.get("status")
        if status == "waiting_approval":
            return {"text": f"Waiting for an approval inside the sub-workflow \"{res.get('name') or ''}\".",
                    "pending": True, "child_run": res.get("run_id")}  # fmt: skip
        if status not in ("succeeded", "needs_approval"):  # needs_approval: done, an action waits in its conversation
            raise BlockError(f'The sub-workflow "{res.get("name") or ""}" {status or "failed"}: {res.get("error") or ""}'.strip())
        out = {"text": res.get("output") or "", "child_run": res.get("run_id")}
        data = parse_json(out["text"]) if out["text"].lstrip()[:1] in ("{", "[") else None
        if data is not None:
            out["data"] = data
        return out
    raise BlockError(f"Unknown step type {kind!r}.")


def _out(value: Any) -> dict:
    if isinstance(value, str):
        return {"text": value}
    return {"data": value, "text": json.dumps(value, ensure_ascii=False, indent=1, default=str)}
