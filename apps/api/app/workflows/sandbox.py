"""The `code` step's sandbox: a small piece of Python over the run's data, with no imports, no I/O and hard limits.

Defence in depth:
- `check()` rejects code before it is saved or run: no import, global, nonlocal, with, async, no name or attribute
  that starts with an underscore, and no `format`/`format_map` (whose format strings reach attributes by name).
- The code runs in a separate, isolated Python process (`-I -S`) with CPU, memory, file-size and open-file limits and
  a wall-clock timeout, with only a short list of builtins. Data goes in and out as JSON on stdin/stdout.

Inside the code: `input` (the run's input, parsed JSON or text), `prev` (the previous step's JSON or text) and
`steps` (earlier steps by id and by name), `today` (YYYY-MM-DD where the user is) and `days_between(start, end)`. The result is the variable `result` if the code sets it, else the value of
its last expression.
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
import sys
from typing import Any

MAX_CODE = 12_000  # characters: a full invoice match fits; time and memory are what keep a step small
TIMEOUT_S = 5.0  # wall clock for the whole child process
CPU_S = 3  # CPU seconds
MEMORY_MB = 256
MAX_IO = 400_000  # bytes of JSON in or out

SAFE_BUILTINS = (
    "abs", "all", "any", "bool", "dict", "divmod", "enumerate", "filter", "float", "frozenset", "int", "isinstance",
    "len", "list", "map", "max", "min", "pow", "range", "repr", "reversed", "round", "set", "sorted", "str", "sum",
    "tuple", "zip", "True", "False", "None", "ValueError", "KeyError", "IndexError", "TypeError", "Exception",
)  # fmt: skip
BANNED_ATTRS = ("format", "format_map", "mro", "gi_frame", "gi_code", "f_globals", "f_locals", "f_builtins", "cr_frame")
BANNED_NODES = (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal, ast.With, ast.AsyncWith, ast.AsyncFunctionDef,
                ast.AsyncFor, ast.Await, ast.Yield, ast.YieldFrom, ast.ClassDef)  # fmt: skip


class CodeError(ValueError):
    pass


def check(code: str) -> ast.Module:
    """Parse and vet the code. Raises CodeError with a plain reason."""
    code = code or ""
    if not code.strip():
        raise CodeError("The code step is empty.")
    if len(code) > MAX_CODE:
        raise CodeError(f"The code is longer than {MAX_CODE:,} characters. Make it shorter, or split it into two code steps.")
    try:
        tree = ast.parse(code, mode="exec")
        compile(tree, "<code step>", "exec")  # finds what parsing doesn't, such as a return outside a function
    except SyntaxError as exc:
        raise CodeError(f"Line {exc.lineno}: {exc.msg}.") from exc
    for node in ast.walk(tree):
        if isinstance(node, BANNED_NODES):
            what = type(node).__name__.lower().replace("from", " from")
            raise CodeError(f"Code steps can't use {what} (no imports, I/O or classes).")
        if isinstance(node, ast.Attribute) and (node.attr.startswith("_") or node.attr in BANNED_ATTRS):
            raise CodeError(f"Code steps can't use .{node.attr}.")
        if isinstance(node, ast.Name) and node.id.startswith("_"):
            raise CodeError(f"Names can't start with an underscore ({node.id}).")
        if isinstance(node, (ast.FunctionDef, ast.Lambda)):
            args = node.args
            for a in [*args.args, *args.kwonlyargs, *args.posonlyargs, args.vararg, args.kwarg]:
                if a is not None and a.arg.startswith("_"):
                    raise CodeError(f"Names can't start with an underscore ({a.arg}).")
        if isinstance(node, ast.FunctionDef) and node.name.startswith("_"):
            raise CodeError(f"Names can't start with an underscore ({node.name}).")
    return tree


# The child: reads {"code", "vars"} as JSON, runs the code with the safe builtins, prints {"ok", "result"|"error"}.
_CHILD = r"""
import ast, json, sys
req = json.loads(sys.stdin.read())
import builtins as b
safe = {n: getattr(b, n) for n in req["builtins"] if hasattr(b, n)}
tree = ast.parse(req["code"], mode="exec")
if tree.body and isinstance(tree.body[-1], ast.Expr):
    last = tree.body[-1]
    tree.body[-1] = ast.Assign(targets=[ast.Name(id="result", ctx=ast.Store())], value=last.value)
    ast.fix_missing_locations(tree)
def days_between(start, end):
    # Whole days from one YYYY-MM-DD date to another; times of day are ignored.
    def number(value):
        y, m, d = (int(p) for p in str(value).strip()[:10].split("-"))
        if not (1 <= m <= 12 and 1 <= d <= 31):
            raise ValueError("Dates must look like 2026-01-31.")
        y, m = (y - 1, m + 12) if m <= 2 else (y, m)
        return 365 * y + y // 4 - y // 100 + y // 400 + (153 * (m - 3) + 2) // 5 + d
    return number(end) - number(start)
env = {"__builtins__": safe, "days_between": days_between, **req["vars"]}
for alias, original in req.get("aliases", {}).items():
    if alias == "prev":
        env["prev"] = env["steps"][original]
    else:
        env["steps"][alias[1:]] = env["steps"][original]
try:
    exec(compile(tree, "<code step>", "exec"), env)
    out = {"ok": True, "result": env.get("result")}
except MemoryError:
    out = {"ok": False, "error": "The code used too much memory."}
except Exception as exc:
    line = getattr(getattr(exc, "__traceback__", None), "tb_next", None)
    where = f" (line {line.tb_lineno})" if line is not None else ""
    out = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:500] + where}
try:
    text = json.dumps(out, default=str)
except (TypeError, ValueError) as exc:
    text = json.dumps({"ok": False, "error": f"The result can't be turned into JSON: {exc}"})
sys.stdout.write(text)
"""


def _limits() -> None:  # pragma: no cover - runs in the child before exec
    import resource

    for what, value in (
        (resource.RLIMIT_CPU, CPU_S),
        (resource.RLIMIT_FSIZE, 0),
        (resource.RLIMIT_NOFILE, 32),
        (getattr(resource, "RLIMIT_AS", None), MEMORY_MB * 1024 * 1024),
    ):
        if what is None:
            continue
        try:
            resource.setrlimit(what, (value, value))
        except (ValueError, OSError):
            pass  # macOS doesn't enforce RLIMIT_AS; the timeout and CPU limit still apply


async def run(code: str, variables: dict[str, Any]) -> Any:
    """Run vetted code over `variables`. Returns the result; raises CodeError on any failure."""
    check(code)
    # Avoid copying a large response three times (step id, display name, previous).
    aliases = {}
    if isinstance(variables.get("steps"), dict):
        unique, ids = {}, {}
        for key, value in variables["steps"].items():
            if isinstance(value, (list, dict)) and id(value) in ids:
                aliases["@" + key] = ids[id(value)]
            else:
                unique[key] = value
                ids[id(value)] = key
        variables = dict(variables, steps=unique)
        if isinstance(variables.get("prev"), (list, dict)) and id(variables["prev"]) in ids:
            aliases["prev"] = ids[id(variables.pop("prev"))]
    payload = json.dumps({"code": code, "vars": variables, "aliases": aliases, "builtins": list(SAFE_BUILTINS)}, default=str, separators=(",", ":"))
    if len(payload) > MAX_IO * 4:
        raise CodeError("The data given to the code step is too large.")
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONHASHSEED": "0"}
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-S", "-c", _CHILD,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env=env, preexec_fn=_limits if os.name == "posix" else None,
    )  # fmt: skip
    try:
        out, err = await asyncio.wait_for(proc.communicate(payload.encode()), TIMEOUT_S)
    except asyncio.TimeoutError as exc:
        proc.kill()
        await proc.wait()
        raise CodeError(f"The code ran longer than {TIMEOUT_S:g} seconds.") from exc
    if proc.returncode != 0 or not out:
        if proc.returncode in (-9, -24, 137, 152):  # SIGKILL / SIGXCPU
            raise CodeError(f"The code used more than {CPU_S} seconds of CPU.")
        tail = (err or b"").decode(errors="replace").strip().splitlines()[-1:] or ["no output"]
        raise CodeError(f"The code stopped: {tail[0][:300]}")
    if len(out) > MAX_IO:
        raise CodeError("The code's result is too large.")
    res = json.loads(out.decode())
    if not res.get("ok"):
        raise CodeError(res.get("error") or "The code failed.")
    return res.get("result")
