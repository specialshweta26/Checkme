"""Saved notes that are really one task's instruction stay out of unrelated chats (app/memory_engine/always_on.py)."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.agent import memory
from app.memory_engine import always_on

TASK = "Give a short lesson.\nTeach one new thing.\nGive an exercise."


class Redis:
    def __init__(self):
        self.data = {}

    async def mget(self, keys):
        return [self.data.get(k) for k in keys]

    def pipeline(self):
        return self

    def set(self, key, value, ex=None):
        self.data[key] = value

    async def execute(self):
        return []


@pytest.fixture
def judge(monkeypatch):
    state = SimpleNamespace(asked=[], remove=[], fail=None, redis=Redis())

    async def complete(messages, **kw):
        state.asked.append(messages[0]["content"])
        if state.fail:
            await state.fail()
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({"remove": state.remove})))])

    monkeypatch.setattr(always_on, "chat_complete", complete)
    monkeypatch.setattr(always_on, "get_redis", lambda: state.redis)
    return state


async def test_a_tasks_lines_go_and_the_rest_stays_and_is_asked_once(judge):
    judge.remove = [2, 3, 4]
    notes = ["Reply in INR", TASK, "", "Lives in Pune"]
    assert await always_on.keep(notes) == ["Reply in INR", "", "", "Lives in Pune"]
    assert await always_on.keep(notes) == ["Reply in INR", "", "", "Lives in Pune"]
    assert len(judge.asked) == 1
    judge.remove = []
    await always_on.keep([*notes, "New note"])
    assert "New note" in judge.asked[1] and "Pune" not in judge.asked[1]  # only what is new


@pytest.mark.parametrize("bad", ["none", [99, "x", None]])
async def test_an_unclear_verdict_removes_nothing(judge, bad):
    judge.remove = bad
    assert await always_on.keep([TASK]) == [TASK]


async def test_slow_or_broken_judge_uses_the_notes_and_asks_again(judge, monkeypatch):
    monkeypatch.setattr(always_on, "TIMEOUT_S", 0.05)
    judge.remove = [1, 2, 3]
    judge.fail = lambda: asyncio.sleep(1)
    assert await always_on.keep([TASK]) == [TASK]
    judge.fail = None
    assert await always_on.keep([TASK]) == [""]


async def test_every_always_read_note_is_judged(judge):
    judge.remove = [2, 3, 4, 6]
    blocks = [SimpleNamespace(label="prefs", value="Reply in INR"), SimpleNamespace(label="voice", value=TASK),
              SimpleNamespace(label="coding", value="branch: fix/x")]  # fmt: skip
    asked = [SimpleNamespace(text="Likes tea"), SimpleNamespace(text="Teach a word each time")]
    kept, facts = await memory._always_on(blocks, asked)
    assert {b.label: b.value for b in kept} == {"prefs": "Reply in INR", "voice": "", "coding": "branch: fix/x"}
    assert [f.text for f in facts] == ["Likes tea"]
