"""An email's attachments under its summary (app/chat/routes.py /chat/mail/files and /chat/mail/file)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Response

from app.chat import routes

USER = SimpleNamespace(id="u1")


class _Db:
    def __init__(self, row):
        self.row = row

    async def execute(self, _q):
        return SimpleNamespace(scalar_one_or_none=lambda: self.row)


@pytest.mark.asyncio
async def test_names_are_listed_without_downloading(monkeypatch):
    calls = []

    class Runtime:
        def __init__(self, row):
            pass

        async def call(self, tool, args):
            calls.append(tool)
            return {"attachments": [{"attachment_id": "a1", "filename": "Lease.pdf", "size": 2048, "mime_type": "application/pdf"}]}

    monkeypatch.setattr(routes, "RuntimeConnector", Runtime)
    out = await routes.mail_files("gmail", "m1", Response(), USER, _Db(object()))
    assert out == {"files": [{"attachment_id": "a1", "filename": "Lease.pdf", "size": 2048}]} and calls == ["list_attachments"]


@pytest.mark.asyncio
async def test_a_mailbox_that_is_not_yours_is_not_found():
    with pytest.raises(HTTPException) as err:
        await routes.mail_files("gmail", "m1", Response(), USER, _Db(None))
    assert err.value.status_code == 404


@pytest.mark.asyncio
async def test_an_opened_file_comes_back_as_a_card_for_that_email(monkeypatch):
    async def invoke(db, user, row, tool, args, cards):
        cards.append({"filename": "Lease.pdf", "download_url": "/api/files/1", "extracted_text": "long"})
        return {}

    monkeypatch.setattr("app.agent.invoke.invoke_named", invoke)
    body = routes.SummarizeIn(message_id="m1", attachment_id="a1", connector_slug="gmail")
    card = await routes.open_mail_file(body, USER, _Db(object()))
    assert card["message_id"] == "m1" and card["download_url"] == "/api/files/1" and "extracted_text" not in card
