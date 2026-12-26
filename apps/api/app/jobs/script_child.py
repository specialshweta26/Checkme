"""Unprivileged subprocess only. Install the same syscall filter as worker_data before reading input."""

import builtins
import collections
import datetime
import heapq  # noqa: F401 - Counter.most_common loads it on first use, when files can no longer be opened
import json
import resource
import runpy
import sys
from pathlib import Path

if __name__ == "__main__":
    restrict = runpy.run_path(str(Path(__file__).with_name("builtin_child.py")))["restrict"]
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    restrict(256 << 20)
    try:
        sys.stdin.buffer.readline(8193)
        req = json.loads(sys.stdin.buffer.read(10000001))
        lines = []

        def emit(*values, sep=" ", end="\n"):
            if not isinstance(sep, str) or not isinstance(end, str):
                raise ValueError
            line = sep.join(map(str, values)) + end
            if len(line) > 200000 or len(lines) >= 10000:
                raise ValueError
            lines.append(line)

        safe = {name: getattr(builtins, name) for name in req["builtins"]}
        safe["print"] = emit
        plain = (bool, bytes, dict, float, frozenset, int, list, set, str, tuple)
        # Scripts check what a value is; only plain data types are handed out, never one that can build others.
        safe["type"] = lambda value: next((t for t in plain if value.__class__ is t), "other")
        scope = {"__builtins__": safe, "responses": req["responses"]}
        if req.get("tables"):
            scope.update(tables=req["tables"], rows=next(iter(req["tables"].values())))
            scope.update(Counter=collections.Counter, defaultdict=collections.defaultdict)
            scope.update(date=datetime.date, datetime=datetime.datetime, timedelta=datetime.timedelta)
        exec(compile(req["code"], "<worker>", "exec"), scope)
        text = "".join(lines)
        if not text and "result" in scope:
            text = json.dumps(scope["result"], allow_nan=False)
        if len(text) > 200000:
            raise ValueError
        print(json.dumps({"stdout": text}, allow_nan=False))
    except BaseException as exc:
        print(json.dumps({"error": type(exc).__name__ + ": " + str(exc)[:300]}))
