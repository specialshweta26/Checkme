"""A new question is never narrowed by a filter that only an earlier chat used."""

from types import SimpleNamespace as NS

from app.agent import action_memory, deep, read_context


def test_the_rule_is_wherever_the_model_sees_earlier_chats():
    prompt = deep.system_prompt(NS(name="Sam", timezone="Asia/Kolkata", email="s@example.test"), [], "")
    assert read_context.SCOPE in prompt and read_context.VALUES in prompt
    assert read_context.ANSWER.startswith(read_context.SCOPE) and "standing preference" in read_context.SCOPE


def test_remembered_arguments_say_they_are_not_filters_for_this_question():
    text = action_memory.block([{"slug": "clinic", "action": "get_visits", "questions": ["visits in ward 4"], "args": '{"ward": "4"}'}])
    assert "never a filter from the last arguments" in text


def test_a_peek_at_a_few_rows_is_not_reported_as_a_gap():
    from app.agent import coverage

    ctx = NS(routing={}, results=[], derived=[])
    page = {"rows": [{"ward": i} for i in range(10)], "total": 519, "limit": 10, "offset": 0, "hasMore": True}
    assert coverage.check(ctx, "get_wards", "get_wards", {"limit": 10}, page, "r1", "beds", "context") == ""
    assert coverage.check(ctx, "get_wards", "get_wards", {"limit": 10}, page, "r2", "beds", "overall") == ""
    assert coverage.unresolved(ctx) == [] and not ctx.routing.get("coverage")  # no gap, and no proof either
    assert coverage.check(ctx, "get_wards", "get_wards", {}, page, "r3", "beds", "overall")  # nobody asked for a part
    assert coverage.unresolved(ctx)


def test_valid_values_are_looked_up_before_the_user_is_asked():
    assert "don't ask the user yet" in read_context.ANSWER and "means all of them" in read_context.ANSWER


def test_the_web_guess_never_overrules_a_connected_source():
    from app.agent import fast_path

    for kind in (fast_path.QUICK_WEB, fast_path.DIRECT):
        hint = fast_path.prompt_hint(fast_path.TurnPlan(kind, "wording"))
        assert "this is a quick web question" not in hint and "read that source" in hint
