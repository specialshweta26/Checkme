"""An agent introduces itself as itself: only the user's default agent is their chief of staff."""

from types import SimpleNamespace

from app.agent.deep import system_prompt
from app.agents.focus import who_line


def _agent(**kw):
    return SimpleNamespace(**{"id": "a", "name": "Shyam", "title": "", "instructions": "", "focus": "", "kind": "custom", **kw})


def test_an_untitled_agent_is_not_the_chief_of_staff():
    assert "chief of staff" not in who_line(_agent()).lower()
    assert "You are Shyam" in who_line(_agent())
    prompt = system_prompt(SimpleNamespace(timezone="UTC", display_name="A", email="a@b.c"), [], "", agent=_agent())
    assert "chief of staff" not in prompt.lower()


def test_titles_and_the_default_agent_are_kept():
    assert who_line(_agent(title="Market lead")) == "You are Shyam, this user's Market lead."
    assert who_line(_agent(name="Chief", kind="default")) == "You are Chief, this user's chief of staff."
