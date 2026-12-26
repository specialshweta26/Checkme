"""Route self-contained Python and public JSON reads without provisioning a desktop."""

import ast
import json
import re
import subprocess
import sys
from app.workflows import collection, sandbox
from . import builtin


def prepare(code, allowed):
    if len(code) > sandbox.MAX_CODE:
        return None
    try:
        tree = ast.parse(code)
        sources = []
        body = []
        for line in tree.body:
            if (
                isinstance(line, ast.Import)
                and len(line.names) == 1
                and line.names[0].name == "requests"
                and line.names[0].asname is None
            ):
                continue
            # Only lower unconditional, literal, read-only calls. Never execute the supplied networking code.
            if isinstance(line, ast.Assign) and isinstance(line.value, ast.Call):
                m = re.fullmatch(r"requests\.get\('([^']+)'(?:, timeout=\d+)?\)\.json\(\)", ast.unparse(line.value))
                if m:
                    url = m[1]
                    if url not in allowed:
                        return None
                    collection.public(url)
                    line.value = ast.parse(f"responses[{len(sources)}]", mode="eval").body
                    sources.append(url)
            body.append(line)
        tree.body = body
        if not body or len(sources) > 8:
            return None
        code = ast.unparse(tree)
        tree = sandbox.check(code)
        names = set(sandbox.SAFE_BUILTINS) | {"print", "responses", "type"}
        names.update(n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))
        if any(isinstance(n, ast.Name) and n.id not in names for n in ast.walk(tree)):
            return None
        if not any(isinstance(n, ast.Name) and n.id in ("print", "result") for n in ast.walk(tree)):
            return None
        return code, sources
    except (SyntaxError, ValueError, RecursionError):
        return None


async def route(ctx, code, urls=None):
    from app.desktop.client import prefer_local

    if (
        prefer_local()
        or sys.platform != "linux"
        or (getattr(getattr(ctx, "job", None), "meta", None) or {}).get("client") == "desktop"
    ):
        return None
    allowed = collection.urls(getattr(ctx, "query", "") or "")
    from app import execution
    planned = execution.script(code, allowed, urls)
    if planned.stages == ("blocked",):
        return {"error": "Use up to eight public HTTPS URLs from the request"}
    if not planned.direct:
        return None
    return await execute_plan(ctx, planned)


async def execute_plan(ctx, planned):
    code, sources = planned.code, planned.sources
    values = []
    if sources:
        from app.agent.deep import note_untrusted

        note_untrusted(ctx)
        report = await collection.collect(sources)
        if report["errors"]:
            return {
                "ok": False,
                "error": collection.failure(report),
                "details": report["errors"],
                "provider": "worker_http",
            }
        values = [json.loads(r["raw_body"]) for r in report["responses"]]
    try:
        data = json.dumps(
            dict(code=code, responses=values, builtins=sandbox.SAFE_BUILTINS), ensure_ascii=False
        ).encode()
        if len(data) > 6000000:
            return {"error": "Worker input exceeds 6 MB"}
        async with builtin.SLOT:
            result = await builtin.invoke({"operation": "isolated_python"}, data)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        return {"error": "Worker isolation unavailable"} if sources else None
    if not sources and result.get("error")=="unsupported":
        return None
    if "stdout" not in result:
        return dict(result, ok=False, provider="worker_python")
    ctx.used_tools.append("worker_python")
    if getattr(ctx, "job", None):
        ctx.job._builtin_used = True
    if sources:
        from app.agent.injection import guard

        result = guard(result, "public JSON analysis", ctx)
    return {**result, "provider": "worker_python", "ok": True, "exit_code": 0}
