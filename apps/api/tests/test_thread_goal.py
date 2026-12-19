"""One goal per conversation, without a database: the hold message, the context block and token counting."""

from __future__ import annotations

import uuid

import pytest

from app.goals import thread
from app.models import ConversationGoal


def _goal(**kw) -> ConversationGoal:
    base = dict(session_id=uuid.uuid4(), user_id=uuid.uuid4(), objective="Draft the launch plan", status="active", budget_tokens=0, used_tokens=0, summary="")
    base.update(kw)
    return ConversationGoal(**base)


def test_held_only_when_budget_limited():
    assert thread.held_message(None) == ""
    assert thread.held_message(_goal()) == ""
    msg = thread.held_message(_goal(status="budget_limited", budget_tokens=1000, used_tokens=1200))
    assert "1,200 of 1,000" in msg and "Raise the budget" in msg


def test_settle_limits_and_lifts():
    g = _goal(budget_tokens=100, used_tokens=150)
    thread._settle(g)
    assert g.status == "budget_limited"
    g.budget_tokens = 1000
    thread._settle(g)
    assert g.status == "active"
    g = _goal(status="paused", budget_tokens=100, used_tokens=150)
    thread._settle(g)
    assert g.status == "paused"  # a paused goal is never held


def test_context_block():
    assert thread.context_block(None) == ""
    assert thread.context_block(_goal(status="complete")) == ""
    block = thread.context_block(_goal(budget_tokens=10_000, used_tokens=2_500))
    assert "Draft the launch plan" in block and "7,500 left" in block and "goal_complete" in block
    assert "paused" in thread.context_block(_goal(status="paused"))


def test_turn_tokens_and_budget_checks():
    assert thread.turn_tokens({"input": 1200, "output": 300, "cached": 1000}) == 1500
    assert thread.turn_tokens(None) == 0
    assert thread.clean_budget(None) == 0
    with pytest.raises(thread.ThreadGoalError):
        thread.clean_budget(-5)
    with pytest.raises(thread.ThreadGoalError):
        thread.clean_objective("  ")
