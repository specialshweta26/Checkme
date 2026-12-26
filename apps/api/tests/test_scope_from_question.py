"""A new question is never narrowed by a filter that only an earlier chat used."""

from types import SimpleNamespace as NS

from app.agent import action_memory, deep, read_context


def test_the_rule_is_wherever_the_model_sees_earlier_chats():
    prompt = deep.system_prompt(NS(name="Sam", timezone="Asia/Kolkata", email="s@example.test"), [], "")
    assert read_context.SCOPE in prompt
    assert read_context.ANSWER.startswith(read_context.SCOPE) and "standing preference" in read_context.SCOPE


def test_remembered_arguments_say_they_are_not_filters_for_this_question():
    text = action_memory.block([{"slug": "clinic", "action": "get_visits", "questions": ["visits in ward 4"], "args": '{"ward": "4"}'}])
    assert "never a filter from the last arguments" in text
