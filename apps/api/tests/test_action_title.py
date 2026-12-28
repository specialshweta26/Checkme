from app.agent.deep import action_title


def test_an_approval_is_named_in_words():
    assert action_title("Gmail", "create_event", {"title": "Weekly  sketch"}) == "Gmail: create event “Weekly sketch”"
    assert action_title("Gmail", "send_message", {"subject": "Invoice"}) == "Gmail: send message “Invoice”"
    assert action_title("Shop", "delete_item", {"title": 4}) == action_title("Shop", "delete_item", None) == "Shop: delete item"
