from datetime import datetime

from app.clock import coming_days


def test_the_coming_days_are_named_across_a_year_end():
    said = coming_days(datetime(2026, 12, 28, 17, 45))
    assert said.startswith("Today is Monday 2026-12-28;")
    assert "Thu 2026-12-31" in said and "Fri 2027-01-01" in said and said.count("Mon ") == 1


def test_every_prompt_that_sets_times_has_them():
    import inspect

    from app.agent import deep
    from app.goals import coach
    from app.tasks import parse

    for module in (deep, coach, parse):
        assert "coming_days(" in inspect.getsource(module)
