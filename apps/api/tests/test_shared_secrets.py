"""A server of a split deployment must have the same secrets as the others, or it can't unlock what they saved."""

import logging

import pytest

from app import security
from app.config import Settings


def _settings(monkeypatch, **kw):
    made = Settings.model_construct(**{"token_encryption_key": "", "session_secret": Settings.model_fields["session_secret"].default, **kw})
    monkeypatch.setattr(security, "get_settings", lambda: made)


@pytest.mark.parametrize("role", ["worker", "web", "services"])
def test_a_server_without_the_shared_secrets_does_not_start(monkeypatch, role):
    _settings(monkeypatch)
    with pytest.raises(RuntimeError, match="TOKEN_ENCRYPTION_KEY"):
        security.check_secrets(role)


def test_with_either_secret_or_on_one_machine_it_starts(monkeypatch):
    _settings(monkeypatch)
    security.check_secrets("all")
    _settings(monkeypatch, token_encryption_key="k")
    security.check_secrets("worker")
    _settings(monkeypatch, session_secret="s")
    security.check_secrets("worker")


def test_a_secret_saved_with_another_key_is_reported(monkeypatch, caplog):
    _settings(monkeypatch, token_encryption_key="one")
    saved = security.encrypt("lwk_x")
    assert security.decrypt(saved) == "lwk_x"
    _settings(monkeypatch, token_encryption_key="two")
    with caplog.at_level(logging.WARNING):
        assert security.decrypt(saved) is None
    assert "can't be unlocked" in caplog.text and "lwk_x" not in caplog.text and saved not in caplog.text
