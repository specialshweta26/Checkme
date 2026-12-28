"""An old worker takes no new work once a newer build is alive (app/jobs/handover.py)."""

from __future__ import annotations

import asyncio

import pytest

from app.jobs import handover


class Redis:
    def __init__(self):
        self.kept, self.down = {}, False

    async def get(self, key):
        if self.down:
            raise ConnectionError
        return self.kept.get(key)

    async def set(self, key, value, ex=None):
        assert ex == handover.ALIVE_S
        self.kept[key] = value


@pytest.fixture
def as_build(monkeypatch):
    r = Redis()
    monkeypatch.setattr("app.cache.get_redis", lambda: r)

    async def ask(build, started, queue="workflows"):
        monkeypatch.setenv("GIT_COMMIT", build)
        monkeypatch.setattr(handover, "STARTED", started)
        return await handover.superseded(queue)

    ask.redis = r
    return ask


async def test_the_older_build_steps_aside_and_the_newer_one_works(as_build):
    assert not await as_build("old", 1)
    assert not await as_build("new", 2)
    assert await as_build("old", 1)
    assert not await as_build("new", 2)


async def test_the_older_build_carries_on_when_the_newer_one_is_gone(as_build):
    await as_build("new", 2)
    assert await as_build("old", 1)
    as_build.redis.kept.clear()  # its note ran out
    assert not await as_build("old", 1)


async def test_replicas_of_one_build_share_the_work_and_queues_are_apart(as_build):
    await as_build("same", 2)
    assert not await as_build("same", 1)
    assert not await as_build("old", 1, "jobs")


async def test_no_build_or_no_redis_changes_nothing(as_build):
    await as_build("new", 2)
    assert not await as_build("", 1)
    as_build.redis.down = True
    assert not await as_build("old", 1)


async def test_an_old_worker_leaves_queued_runs_alone(monkeypatch):
    from app.workflows import runner

    async def yes(queue):
        return True

    def touched():
        raise AssertionError("it looked for work")

    monkeypatch.setattr(runner, "superseded", yes)
    monkeypatch.setattr(runner, "SessionLocal", touched)
    errors = []
    monkeypatch.setattr(runner.log, "exception", lambda *a: errors.append(a))
    task = asyncio.create_task(runner.workflow_worker())
    await asyncio.sleep(0.05)
    task.cancel()
    assert not errors
