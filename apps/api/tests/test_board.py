"""The conversation task board without a database: ids, the context block, and the agent's limits."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

from app.agent import tool_scope
from app.goals import board, tools as goal_tools
from app.models import BoardCard


def _card(short, title, status="todo", assignee=""):
    return BoardCard(session_id=uuid.uuid4(), user_id=uuid.uuid4(), short_id=short, title=title, status=status, assignee=assignee, position=0)


def test_next_card_number():
    assert board._next_number([]) == 1
    assert board._next_number(["c1", "c7", "x", "c3"]) == 8


def test_context_lists_open_cards_and_counts_closed():
    block = board.context_block([_card("c1", "Draft outline", "in_progress", "Writer"), _card("c2", "Old", "done"), _card("c3", "Nope", "rejected")])
    assert "[c1] in_progress: Draft outline @Writer" in block
    assert "Old" not in block and "(2 done or rejected)" in block
    assert board.context_block([]) == ""
    many = [_card(f"c{i}", "x" * 140) for i in range(40)]
    assert len(board.context_block(many)) < board.CONTEXT_CHARS + 60


def test_agent_has_no_delete_tool_and_tools_are_a_lean_group():
    ctx = SimpleNamespace(db=None, user=SimpleNamespace(id="u"), used_tools=[], session_id=None)
    names = {t.name for t in goal_tools.tools(ctx)}
    assert {"todo_list", "todo_add", "todo_update"} <= names
    assert not any("delete" in n for n in names)
    assert all(tool_scope.group_of(n) == "planning" for n in names)
    assert "planning" not in tool_scope.hidden_groups("add a card to the board for the launch", [])
    assert "planning" in tool_scope.hidden_groups("what's the weather in Pune", [])


async def test_agent_cannot_add_a_finished_card():
    ctx = SimpleNamespace(db=object(), user=SimpleNamespace(id="u"), used_tools=[], session_id=uuid.uuid4())
    add = next(t for t in goal_tools.tools(ctx) if t.name == "todo_add")
    assert "error" in json.loads(await add.ainvoke({"title": "x", "status": "done"}))
