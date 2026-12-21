import asyncio
import pytest
from app.workflows import service, engine, http_api


async def noop(*args, **kwargs):
    pass


async def no_agent(*args, **kwargs):
    raise AssertionError("unexpected agent invocation")


async def execute(spec, records=None):
    return await engine.execute(spec, "", run_step=no_agent, on_change=noop, records=records, run_id="demo")


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["approve", "reject"])
async def test_fulfilment(monkeypatch, action):
    calls = []

    async def mock_target(url):
        return url, "example.org"

    async def mock_send(client, method, url, *args, **kwargs):
        calls.append((method, url))
        if "carts?" in url:
            return dict(total=1, carts=[dict(id=5, userId=1, products=[dict(id=1, quantity=2)])])
        if "products?" in url:
            return dict(
                total=2,
                products=[dict(id=1, stock=1, price=800, category="lamp"), dict(id=2, stock=3, category="lamp")],
            )
        if "users?" in url:
            return dict(total=1, users=[dict(id=1)])
        return dict(id=5, products=[dict(id=1, quantity=2)])

    monkeypatch.setattr(http_api, "public_target", mock_target)
    monkeypatch.setattr(http_api, "send", mock_send)
    spec = service.clean_workflow(service.template_body("api_fulfilment"))
    run = await execute(spec)
    assert len(calls) == 3
    for index in (4, 6):
        assert run["status"] == "waiting_approval", run["error"]
        token = run["steps"][index]["data"]["review"]["token"]
        with pytest.raises(ValueError):
            http_api.resume(run["steps"], action, "stale")
        run = await execute(spec, http_api.resume(run["steps"], action, token))
    assert run["status"] == "succeeded", run["error"]
    result = run["steps"][-1]["data"]
    assert result["summary"]["highValue"] == 1
    assert result["summary"]["inventoryExceptions"] == 1
    if action == "approve":
        assert [m for m, u in calls] == ["GET"] * 3 + ["POST", "PATCH", "GET"]
        assert calls[-1][1].endswith("/carts/5")
        assert result["checks"][0]["matches"] is False
    else:
        assert len(calls) == 3 and result["changesDeclined"]


@pytest.mark.asyncio
async def test_unrelated_api_and_code(monkeypatch):
    async def target(url):
        return url, "example.org"

    async def get(*args, **kw):
        return [{"amount": i} for i in range(30000)]

    monkeypatch.setattr(http_api, "public_target", target)
    monkeypatch.setattr(http_api, "send", get)
    spec = dict(
        mode="sequential",
        steps=[
            dict(id="s1", name="Sales", type="api", config={"url": "https://example.org/sales"}),
            dict(id="s2", type="code", config={"code": 'sum(x["amount"] for x in steps["Sales"])'}),
        ],
    )
    result = await execute(spec)
    assert result["status"] == "succeeded", result["error"]
    assert result["steps"][1]["data"] == sum(range(30000))


@pytest.mark.asyncio
async def test_reject_private():
    for url in ["https://127.0.0.1/", "https://[::1]/", "https://169.254.169.254/"]:
        with pytest.raises(ValueError):
            await http_api.public_target(url)


@pytest.mark.asyncio
async def test_explicit_failure():
    async def fail(*a, **kw):
        return {"text": '{"status":"failed"}'}

    spec = dict(mode="sequential", steps=[dict(name="Fetch", output_schema={"type": "object"}), dict(name="Process")])
    result = await engine.execute(spec, "", run_step=fail, on_change=noop)
    assert [s["status"] for s in result["steps"]] == ["failed", "skipped"]
