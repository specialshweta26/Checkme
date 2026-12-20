"""Channel registry (docs/CHANNELS.md): adapters, capabilities, formatting, fallbacks and the triage hook. Pure."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from app.channels import hooks, registry, service


class Echo(registry.Channel):
    id = "echo"
    label = "Echo"
    capabilities = registry.Capabilities(markup="plain", text_max=50)

    def __init__(self):
        self.sent = []

    def enabled(self):
        return True

    async def send(self, address, part):
        self.sent.append((address, part))
        return "id"


@pytest.fixture
def echo():
    ch = registry.register(Echo())
    yield ch
    registry.unregister("echo")


def test_whatsapp_is_registered_with_capabilities():
    wa = registry.get("whatsapp")
    assert wa is not None and wa.label == "WhatsApp"
    caps = wa.capabilities
    assert caps.buttons and caps.media and caps.window_hours == 24 and caps.markup == "whatsapp"
    assert "whatsapp" in registry.ids()
    d = wa.describe()
    assert set(d) == {"id", "label", "enabled", "capabilities"}


def test_unknown_channel():
    assert registry.get("nope") is None
    assert service.enabled("nope") is False


def test_texts_follow_the_channel(echo):
    assert "Checkme on WhatsApp" in service.help_text()
    assert "Voice notes" in service.help_text("whatsapp")
    h = service.help_text("echo")
    assert "Checkme on Echo" in h and "Voice notes" not in h and "this account" in h
    assert "Connect Echo" in service.unknown_text("echo") and "account" in service.unknown_text("echo")
    assert "This number isn't connected" in service.unknown_text()
    note = service.channel_note("echo")
    assert "messaging from Echo" in note and "YES / NO" in note
    assert service.strip_note(f"{note}\n\nhello there") == "hello there"
    assert service.strip_note("plain") == "plain"


def test_text_parts_use_channel_limit_and_markup(echo):
    parts = service.text_parts("**bold** " + "word " * 30, "echo")
    assert len(parts) > 1 and all(len(p["text"]) <= 50 for p in parts)
    assert "*" not in parts[0]["text"]


def test_buttons_fallback_text():
    jid = uuid.uuid4()
    approve = {"type": "buttons", "text": "Send it?", "buttons": [[f"wa:ap:{jid}:0", "Approve"], [f"wa:dn:{jid}:0", "Deny"]]}
    assert "Reply YES to approve or NO to deny." in registry.Channel.buttons_as_text(approve)
    opts = {"type": "buttons", "text": "Which?", "buttons": [[f"wa:op:{jid}:0", "Red"], [f"wa:op:{jid}:1", "Blue"]]}
    assert "1. Red\n2. Blue" in registry.Channel.buttons_as_text(opts)


def test_dedupe_key_keeps_whatsapp_ids():
    assert service.dedupe_key("wamid.1") == "wamid.1"
    assert service.dedupe_key("55", "telegram") == "telegram:55"


def test_window_only_where_declared(echo):
    link = SimpleNamespace(channel="echo", last_inbound_at=None)
    assert service.in_window(link) is True
    wa = SimpleNamespace(channel="whatsapp", last_inbound_at=None)
    assert service.in_window(wa) is False


def test_outcome_parts_without_media_lists_links(echo):
    job = SimpleNamespace(
        id=uuid.uuid4(), status="done", result="Here you go", error="", meta={"channel": {"type": "echo"}},
    )
    parts = service.outcome_parts(job, "", [{"download_url": "https://files.example/a.pdf", "filename": "a.pdf"}])
    assert all(p["type"] == "text" for p in parts)
    assert any("https://files.example/a.pdf" in p["text"] for p in parts)


async def test_deliver_and_progress_go_through_the_adapter(echo):
    link = SimpleNamespace(channel="echo", address="u1", last_inbound_at=None, outbox=[])
    assert await service.deliver(None, link, [{"type": "text", "text": "hi"}]) == "sent"
    assert echo.sent == [("u1", {"type": "text", "text": "hi"})]
    job = SimpleNamespace(id=uuid.uuid4(), parent_id=None, meta={"channel": {"type": "echo", "address": "u1", "inbound_at": "2020-01-01T00:00:00+00:00"}})
    assert await service.progress(job, "plan", "Step 1") is True  # no reply window on this channel


async def test_triage_hook():
    assert await hooks.triage(None, None, None, "hi") is None

    async def boom(*a):
        raise RuntimeError("x")

    hooks.set_triage(boom)
    try:
        assert await hooks.triage(None, None, None, "hi") is None  # a failing triage never drops a message

        async def answer(db, user, link, text):
            return hooks.Decision("reply", "Hello!") if text == "hi" else hooks.Decision("pass")

        hooks.set_triage(answer)
        d = await hooks.triage(None, None, None, "hi")
        assert d.action == "reply" and d.text == "Hello!"
        assert await hooks.triage(None, None, None, "other") is None
    finally:
        hooks.set_triage(None)


def test_watch_message():
    job = SimpleNamespace(title="Price watch", status="done", result="It dropped to $9.", error="", session_id=None, meta={})
    assert service.watch_message(job) == "🔔 **Price watch**\nIt dropped to $9."
    job.status, job.error = "failed", "timeout"
    assert "Couldn't finish: timeout" in service.watch_message(job)


def test_workflow_deliver_channel_option():
    from app.workflows.service import clean_deliver, public_options

    out = clean_deliver({"channel": True}, {})
    assert out["channel"] is True
    assert public_options({"deliver": out})["deliver"]["channel"] is True


def test_channels_keep_their_display_order_whatever_imported_first():
    """main.py imports the mail and Signal workers before the registry loads; the page must still list WhatsApp first."""
    import app.channels.mail  # noqa: F401
    import app.channels.signal  # noqa: F401
    from app.channels import registry

    ids = registry.ids()
    assert ids[: len(registry.ORDER)] == list(registry.ORDER)
