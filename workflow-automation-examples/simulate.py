"""Validate imported workflows and simulate them with no external services."""

import argparse
import asyncio
import json
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "apps/api"))
from app.workflows import engine, http_api, portable, service


async def simulate(folder, update=False):
    load = lambda name: json.loads((folder / name).read_text())
    spec = service.clean_workflow(portable.import_body(load("workflow.json"), []))
    fixture = load("fixture.json")
    calls = []
    decisions = []

    async def target(url):
        return url, "local.invalid"

    async def send(client, method, url, log, payload=None, **kwargs):
        key = method + " " + url
        calls.append(key)
        if key not in fixture.get("responses", {}):
            raise AssertionError(f"Missing fixture for {key}")
        return fixture["responses"][key]

    async def no_agent(*args, **kwargs):
        raise AssertionError("Offline examples must not call an agent")

    async def save(records):
        pass

    records = None
    with patch.object(http_api, "public_target", target), patch.object(http_api, "send", send):
        for _ in range(len(spec["steps"]) + 1):
            run = await engine.execute(
                spec,
                json.dumps(fixture["input"]),
                run_step=no_agent,
                on_change=save,
                records=records,
                run_id="sandbox-demo",
            )
            if run["status"] != "waiting_approval":
                break
            gate = next(s for s in run["steps"] if s["status"] == "needs_approval")
            decision = fixture["reviews"][len(decisions)]
            decisions.append(decision)
            records = http_api.resume(run["steps"], decision, gate["data"]["review"]["token"])
    result = dict(
        status=run["status"],
        steps=[s["status"] for s in run["steps"]],
        calls=calls,
        reviews=decisions,
        output=run["steps"][-1].get("data"),
        error=run["error"],
    )
    if result["status"] != fixture.get("expected_status", "succeeded"):
        raise RuntimeError(f"{folder.name}: {run['error']}")
    if update:
        (folder / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    elif result != load("result.json"):
        raise AssertionError(f"Unexpected result for {folder.name}")
    print(f"PASS {folder.name} ({result['status']}, {len(calls)} simulated HTTP calls)")


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--update", action="store_true", help="Regenerate expected results after review")
    args = parser.parse_args()
    for spec in sorted(ROOT.glob("*/workflow.json")):
        await simulate(spec.parent, args.update)


if __name__ == "__main__":
    asyncio.run(main())
