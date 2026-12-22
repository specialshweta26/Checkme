from types import SimpleNamespace as Obj
import pytest
from app import execution as ex

READ = "Fetch JSON from https://dummyjson.com/products?limit=5 and count products"


@pytest.mark.parametrize("text", [READ, "Calculate 15 * 6", "Run Python: print(42)"])
def test_shared(text):
    p = ex.plan(text)
    assert p.direct
    assert ex.plan(text, step={"instruction": text}) == p
    for kind, meta in [
        ("scheduled", {}),
        ("chat", dict(planner_chat=True)),
        ("event", dict(trusted_plan=True, planner_action=text)),
    ]:
        job = Obj(kind=kind, meta=meta, prompt=ex.SCHEDULE + text if kind == "scheduled" else text)
        assert ex.job_plan(job) == p
        job.meta["history"] = ["reply"]
        assert not ex.job_plan(job).direct


@pytest.mark.parametrize(
    "text",
    [
        READ + " and send a report",
        "Get JSON https://example.org/?token=abc",
        "Run Python: import os; print(os.environ)",
        "Show my desktop",
        "delete all emails",
        "write a script",
    ],
)
def test_agent(text):
    assert not ex.plan(text).direct


def test_event():
    row = Obj(action=READ, condition="status is ready")
    meta = dict(
        planner_action=READ, planner_condition=row.condition, field_verdict=dict(condition=row.condition, match=True)
    )
    assert ex.event_action(row, meta) == READ
    meta["field_verdict"]["match"] = False
    assert not ex.event_action(row, meta)
    assert not ex.job_plan(Obj(kind="event", meta=meta, prompt=READ)).direct
    assert not ex.plan(READ, desktop=True).direct
    assert not ex.plan(READ, step={"agent_id": "a"}).direct


@pytest.mark.asyncio
async def test_api(monkeypatch):
    async def fetch(url):
        return dict(endpoint=url, raw_body='{"products":[{"price":2},{"price":4}]}', status=200, attempts=1)

    monkeypatch.setattr(ex.collection, "fetch", fetch)
    assert (await ex.run_turn(ex.plan(READ)))["text"] == "2"
    assert (await ex.run_turn(ex.plan(READ.replace("count products", "average products.price"))))["text"] == "3"
    assert (await ex.run_turn(ex.plan(READ.replace("count products", "sum products.missing"))))["incomplete"]
    prev = {"data": {"items": [1, 2]}}
    assert (await ex.execute(ex.plan("Count items from previous step", previous=prev), previous=prev))["data"] == 2


def test_routine_formatter():
    assert ex.plan(READ.replace("count products", "count the products.")) == ex.plan(READ)
