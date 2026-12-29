from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.agent.deep import system_prompt
from app.goals.routes import GoalPlan, Preferences, write_preferences
from app.goals.service import context_block


def test_progress_only_shows_next_active_step():
    plan = GoalPlan(steps=[{"text": "First", "done": True}, {"text": "  Second  "}, {"text": "Third"}])
    goal = SimpleNamespace(plan=plan.model_dump(), status="active", text="Learn", short_id="abc")
    assert "(1/3 steps) Next: Second" in context_block([goal])
    assert "Third" not in context_block([goal])
    goal.status = "retired"
    assert not context_block([goal])
    with pytest.raises(ValidationError):
        GoalPlan(steps=[{"text": " "}])
    with pytest.raises(ValidationError):
        GoalPlan(steps=[{"text": "too many"}] * 31)


@pytest.mark.asyncio
async def test_style_preserves_ideas():
    user = SimpleNamespace(assistant_prefs={"favorites": ["abc"]})
    db = AsyncMock()
    updated = await write_preferences(Preferences(style="brief"), user, db)
    assert updated == {"style": "brief", "favorites": ["abc"], "hidden": []}
    db.commit.assert_awaited_once()
    with pytest.raises(ValidationError):
        Preferences(style="other")


def test_chat_prompt_styles():
    user = SimpleNamespace(timezone="Asia/Kolkata")
    assert "When connector data comes back for an analytical question" in system_prompt(user, [], "")
    for style, hint in [("brief", "one to three"), ("conversational", "thoughtful colleague")]:
        prompt = system_prompt(user, [], "", reply_style=style)
        assert hint in prompt and "approval requirements" in prompt
        assert "When connector data comes back for an analytical question" not in prompt


def test_detailed_fast_answers_keep_tool_limits():
    from app.agent import fast_path

    plan = SimpleNamespace(kind=fast_path.DIRECT)
    assert "concisely" in fast_path.prompt_hint(plan)
    hint = fast_path.prompt_hint(plan, detailed=True)
    assert "concisely" not in hint and "Only use a tool" in hint
