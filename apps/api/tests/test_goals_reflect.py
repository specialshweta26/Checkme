"""Goal reflect without a database: only small, well-formed proposals about known goals survive."""

from __future__ import annotations

import json

import pytest

from app.goals import reflect
from app.models import Goal


def test_parse_keeps_minimal_valid_changes():
    raw = json.dumps({"changes": [
        {"op": "add", "text": "Learn Spanish", "why": "Asked for Spanish lessons three times"},
        {"op": "done", "goal": "g1aa", "why": "Said the app shipped"},
        {"op": "retire", "goal": "g1aa", "why": "dup on the same goal"},
        {"op": "reword", "goal": "g2bb", "text": "", "why": "no text"},
        {"op": "delete", "goal": "g2bb", "why": "not allowed"},
        {"op": "retire", "goal": "gzzz", "why": "unknown"},
        {"op": "add", "text": "No reason"},
    ]})
    out = reflect.parse_changes(raw, {"g1aa", "g2bb"})
    assert [(c["op"], c["goal"]) for c in out] == [("add", ""), ("done", "g1aa")]


def test_changes_that_change_nothing_are_dropped():
    goals_by_id = {"g1aa": "Keep vendor follow-ups under a week", "g2bb": "Ship the app"}
    raw = json.dumps({"changes": [
        {"op": "reword", "goal": "g1aa", "text": "keep vendor follow-ups  under a week.", "why": "same words"},
        {"op": "add", "text": "Ship the app", "why": "already a goal"},
        {"op": "reword", "goal": "g2bb", "text": "Ship the app by March", "why": "said March twice"},
    ]})
    out = reflect.parse_changes(raw, goals_by_id)
    assert [(c["op"], c["goal"], c["text"]) for c in out] == [("reword", "g2bb", "Ship the app by March")]


def test_at_most_four():
    raw = json.dumps({"changes": [{"op": "add", "text": f"Goal {i}", "why": "w"} for i in range(9)]})
    assert len(reflect.parse_changes(raw, set())) == reflect.MAX_PROPOSALS


def test_garbage_raises_and_prompt_has_goals():
    with pytest.raises(ValueError):
        reflect.parse_changes("nope", set())
    prompt = reflect.build_prompt([Goal(short_id="g1aa", text="Ship the app", status="active")], {"messages": ["shipped it!"], "work": []})
    assert "g1aa: Ship the app" in prompt and "shipped it!" in prompt
