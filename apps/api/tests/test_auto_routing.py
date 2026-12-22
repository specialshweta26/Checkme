import asyncio
import json
from types import SimpleNamespace as Obj

import httpx
import pytest
from app.jobs import script_router
from app.workflows import collection, engine, http_api


async def noop(*a, **kw):
    pass


async def unexpected(*a, **kw):
    raise AssertionError("unexpected agent")


def workflow():
    return dict(
        mode="sequential",
        steps=[
            dict(
                name="Read",
                instruction="GET JSON concurrently https://example.org/stories, https://example.org/replies.",
                output_schema={
                    "type": "object",
                    "properties": {"responses": {"type": "array"}, "errors": {"type": "array"}},
                },
            ),
            dict(name="Join", instruction="Deduplicate stable IDs and join rows"),
            dict(name="Interpret", instruction="Analyze each story with its replies"),
        ],
    )


async def test_collection_retries_only_missing_and_blocks_empty(monkeypatch):
    calls = []

    async def fetch(url):
        calls.append(url)
        if url.endswith("replies") and calls.count(url) == 1:
            return dict(endpoint=url, error="limit", attempts=3, status=429)
        data = (
            {"stories": [{"id": 1, "body": "abc"}, {"id": 1, "body": "def"}]}
            if url.endswith("stories")
            else {"replies": [{"id": 7, "storyId": 1, "body": "hello"}]}
        )
        return dict(endpoint=url, attempts=1, status=200, raw_body=json.dumps(data))

    monkeypatch.setattr(collection, "fetch", fetch)
    spec = workflow()
    spec["steps"] = spec["steps"][:2]
    run = await engine.execute(spec, "", run_step=unexpected, on_change=noop)
    assert [s["status"] for s in run["steps"]] == ["failed", "skipped"]
    recovered = http_api.resume(run["steps"], "retry")
    run = await engine.execute(spec, "", run_step=unexpected, on_change=noop, records=recovered)
    assert run["status"] == "succeeded" and len(calls) == 3
    assert run["steps"][1]["data"]["duplicates"] == {"stories": [1]}
    assert collection.failure(dict(responses=[], errors=[{"error": "no quota"}]))


async def test_no_false_done_without_schema():
    async def blocked(*a, **kw):
        return {"text": '{"responses":[],"errors":[{"attempts":0}]}'}

    spec = workflow()
    spec["steps"][0] = {"name": "Read"}
    run = await engine.execute(spec, "", run_step=blocked, on_change=noop)
    assert [s["status"] for s in run["steps"]] == ["failed", "skipped", "skipped"]


async def test_concurrent_read(monkeypatch):
    waiting = asyncio.Event()
    started = []

    async def fetch(url):
        started.append(url)
        if len(started) == 2:
            waiting.set()
        await asyncio.wait_for(waiting.wait(), 1)
        return {"endpoint": url, "raw_body": "{}", "attempts": 1, "status": 200}

    monkeypatch.setattr(collection, "fetch", fetch)
    data = await collection.collect(collection.plan(workflow()["steps"][0]))
    assert len(data["responses"]) == 2 and not data["errors"]


async def test_no_cookie_and_retry(monkeypatch):
    attempts = []

    def handler(req):
        attempts.append(req)
        if len(attempts) == 1:
            return httpx.Response(429, headers={"Retry-After": "2"})
        return httpx.Response(200, json={"rows": [1]}, headers={"set-cookie": "secret"})

    monkeypatch.setattr(asyncio, "sleep", noop)
    log = []
    captured = {}
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await http_api.send(client, "GET", "https://example.org", log, capture=captured)
    assert log[0]["retry_delay_s"] == 2 and len(log) == 2
    assert "set-cookie" not in captured["headers"] and json.loads(captured["raw_body"]) == {"rows": [1]}


def test_script_routing():
    url = "https://example.org/stock"
    code = f"import requests\nrows=requests.get('{url}').json()\nprint(sum(r['qty'] for r in rows))"
    assert script_router.prepare(code, [url])[1] == [url]
    assert script_router.prepare(code, []) is None
    for text in ["import os; print(os.environ)", "print(open('secret').read())", "import pandas", "print(missing)"]:
        assert script_router.prepare(text, []) is None


@pytest.mark.parametrize("kind", ["scheduled", "event", "workflow", "chat"])
async def test_isolated_execution(monkeypatch, kind):
    from app.agent import computer_harness

    monkeypatch.setattr(script_router, "sys", Obj(platform="linux"))

    async def invoke(spec, payload):
        if spec["operation"] != "isolated_python":
            return {"error": "unsupported"}
        assert "print" in json.loads(payload)["code"]
        return {"stdout": "9\n"}

    monkeypatch.setattr(script_router.builtin, "invoke", invoke)
    monkeypatch.setattr(computer_harness, "run_computer", unexpected)
    ctx = Obj(
        user=Obj(id="user"),
        job=Obj(kind=kind, user_id="user", id="test", meta={}) if kind in ("scheduled", "event") else None,
        used_tools=[],
    )
    result = await computer_harness.run_code(ctx, "rows=[2,3,4]\nprint(sum(rows))")
    assert result["provider"] == "worker_python"


def test_refuses_mixed_actions():
    step = workflow()["steps"][0]
    step["instruction"] += " Then send a message."
    assert not collection.plan(step)


async def test_joined_evidence_excludes_unrelated_rows(monkeypatch):
    async def fetch(url):
        raw = (
            {"stories": [{"id": 5, "body": "Evidence", "private": "hidden"}]}
            if url.endswith("stories")
            else {"replies": [{"id": 8, "storyId": 5, "body": "linked"}, {"id": 7, "storyId": 2, "body": "not linked"}]}
        )
        return dict(endpoint=url, attempts=1, status=200, raw_body=json.dumps(raw))

    monkeypatch.setattr(collection, "fetch", fetch)

    async def analyzer(step, prompt, **kw):
        assert collection.analysis_input(step, step["_joined"]) == [
            {"id": 5, "body": "Evidence", "related": [{"id": 8, "body": "linked"}]}
        ]
        return {"text": "done"}

    result = await engine.execute(workflow(), "", run_step=analyzer, on_change=noop)
    assert result["status"] == "succeeded", result["error"]


async def test_unavailable_computer_fallback(monkeypatch):
    from app.agent import computer_harness

    monkeypatch.setattr(script_router, "sys", Obj(platform="linux"))

    async def computer(ctx, name, args):
        return {"stdout": "computer", "provider": "fallback"}

    monkeypatch.setattr(computer_harness, "run_computer", computer)
    ctx = Obj(user=Obj(id="x"), used_tools=[])
    assert (await computer_harness.run_code(ctx, "import pandas as pd\nprint(pd.__version__)"))[
        "provider"
    ] == "fallback"


async def test_analysis_json_request(monkeypatch):
    from app import llm, llm_gateway

    async def enter(*args):
        return []

    monkeypatch.setattr(llm_gateway, "enter", enter)
    calls = []

    async def chat(messages, **opts):
        instructions, items = llm._split_messages(messages)
        assert "json" in items[0]["content"].lower()
        assert opts["response_format"] == {"type": "json_object"}
        records = json.loads(items[0]["content"].split("\n", 1)[1])
        calls.append(len(records))
        data = {
            "rows": [dict(id=r["id"], evidence=r["body"], related_ids=[], interpretation="neutral") for r in records]
        }
        return Obj(choices=[Obj(message=Obj(content=json.dumps(data)))])

    monkeypatch.setattr(llm, "chat_complete", chat)
    result = await collection.analyze(
        None,
        Obj(id=1),
        Obj(id=2),
        dict(instruction="Analyze each ticket", _evidence=[dict(id=i, body="ok") for i in range(30)]),
    )
    assert len(result["structured_rows"]) == 30
    assert calls == [8, 8, 8, 6]
