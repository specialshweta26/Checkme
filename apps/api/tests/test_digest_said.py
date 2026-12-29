"""A finished run's line in the Daily Digest (app/digest/service.py)."""

from app.digest.service import said


def test_a_run_without_a_result_shows_no_leftover_value():
    assert [said(x) for x in ("null", " {} ", "[]", '""', "", None)] == [""] * 6
    assert said("Sent 3 reports") == "Sent 3 reports"
