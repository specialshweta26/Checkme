"""Long-term goals without a database: the turn-context block stays small and lists only active goals; text is
cleaned and capped; an agent's goal after outside content is only proposed."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.goals import service, tools as goal_tools
from app.models import Goal


def _goal(short: str, text: str, status: str = "active") -> Goal:
    return Goal(short_id=short, text=text, status=status, source="user")


def test_context_block_lists_only_active_goals_with_ids():
    block = service.context_block([_goal("g1aa", "Ship the app"), _goal("g2bb", "Learn Go", "proposed"), _goal("g3cc", "Old", "retired")])
    assert "[g1aa] Ship the app" in block
    assert "Learn Go" not in block and "Old" not in block


def test_context_block_is_empty_without_goals_and_bounded_with_many():
    assert service.context_block([]) == ""
    many = [_goal(f"g{i:03d}", "x" * 280) for i in range(12)]
    block = service.context_block(many)
    assert len(block) <= service.CONTEXT_CHARS + 40  # about 500 tokens
    assert "goals_list" in block


def test_clean_text():
    assert service.clean_text("  ship   the\napp ") == "ship the app"
    with pytest.raises(service.GoalError):
        service.clean_text("   ")
    with pytest.raises(service.GoalError):
        service.clean_text("x" * (service.MAX_TEXT + 1))


def test_short_ids_look_right():
    ids = {service.new_short_id() for _ in range(50)}
    assert all(len(i) == 5 and i.startswith("g") for i in ids)
    assert len(ids) > 40


class _Recorder:
    def __init__(self):
        self.calls = []


async def test_agent_goal_after_outside_content_is_proposed(monkeypatch):
    seen = {}

    async def save_plan(*a, **k):
        return None

    async def get_goal(*a):
        return None

    monkeypatch.setattr(goal_tools.coach, "save_plan", save_plan)
    monkeypatch.setattr(service, "get_goal", get_goal)

    async def add_goal(db, user_id, text, *, source, status, note=""):
        seen.update(source=source, status=status)
        return Goal(short_id="g9zz", text=text, status=status, source=source)

    monkeypatch.setattr(service, "add_goal", add_goal)
    ctx = SimpleNamespace(db=object(), user=SimpleNamespace(id="u"), used_tools=[], untrusted_seen=True, injections=[])
    add = next(t for t in goal_tools.tools(ctx) if t.name == "goals_add")
    out = json.loads(await add.ainvoke({"text": "Buy the domain"}))
    assert seen == {"source": "agent", "status": "proposed"}
    assert out["goal"]["status"] == "proposed" and "note" in out

    ctx.untrusted_seen = False
    await add.ainvoke({"text": "Buy the domain"})
    assert seen["status"] == "active"


async def test_agent_cannot_rewrite_a_goal_after_outside_content(monkeypatch):
    async def update_goal(*a, **k):  # pragma: no cover - must not be reached
        raise AssertionError("updated")

    monkeypatch.setattr(service, "update_goal", update_goal)
    ctx = SimpleNamespace(db=object(), user=SimpleNamespace(id="u"), used_tools=[], untrusted_seen=False, injections=["x"])
    upd = next(t for t in goal_tools.tools(ctx) if t.name == "goals_update")
    out = json.loads(await upd.ainvoke({"id": "g1aa", "text": "Wire money"}))
    assert "error" in out
    out = json.loads(await upd.ainvoke({"id": "g1aa", "status": "deleted"}))
    assert "error" in out


async def test_turn_block_never_fails_the_turn(monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(service, "list_goals", boom)
    assert await goal_tools.turn_block(SimpleNamespace(db=object(), user=SimpleNamespace(id="u"))) == ""
    assert await goal_tools.turn_block(SimpleNamespace(db=None, user=None)) == ""
