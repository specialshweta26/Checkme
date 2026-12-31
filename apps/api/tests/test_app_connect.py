"""Connect an app from chat (app/connectors/app_connect.py), and routines staying out of the user's style notes."""

import json
import uuid
from types import SimpleNamespace

import pytest

from app.agent import deep, memory_extract
from app.connectors import app_connect, composio_box

CATALOG = [
    {"slug": "zoho", "name": "Zoho"},
    {"slug": "zoho_mail", "name": "Zoho Mail"},
    {"slug": "zoho_books", "name": "Zoho Books"},
    {"slug": "gmail", "name": "Gmail"},
    {"slug": "serpapi", "name": "SerpApi"},
]


class Row(SimpleNamespace):
    pass


class DB:
    def __init__(self):
        self.commits = 0

    async def commit(self):
        self.commits += 1


@pytest.fixture
def market(monkeypatch):
    state = SimpleNamespace(linked=[], started=[], row=Row(enabled=False), key="k")

    async def toolkits(query="", limit=40):
        return list(CATALOG)

    async def connections(user_id):
        return state.linked

    async def start(user_id, toolkit, callback, credentials=None):
        state.started.append(toolkit)
        if toolkit == "serpapi":
            return {"toolkit": toolkit, "needs_credentials": True, "fields": [{"name": "api_key"}]}
        return {"toolkit": toolkit, "redirect_url": f"https://connect.example/{toolkit}"}

    async def row(db, user):
        return state.row

    monkeypatch.setattr(composio_box, "list_toolkits", toolkits)
    monkeypatch.setattr(composio_box, "list_connections", connections)
    monkeypatch.setattr(composio_box, "start_connect", start)
    monkeypatch.setattr(app_connect, "marketplace_row", row)
    monkeypatch.setattr(app_connect, "get_settings", lambda: SimpleNamespace(composio_api_key=state.key, public_web_url="https://lumio.example"))
    return state


def _ctx(**kw):
    return deep.RunContext(db=DB(), user=SimpleNamespace(id=uuid.uuid4()), connectors={}, **kw)


async def test_card_shows_with_the_marketplace_connector_off(market):
    ctx = _ctx()  # no composio connector in this chat at all
    tool = next(t for t in deep.harness_tools(ctx) if t.name == "connect_app")
    out = json.loads(await tool.ainvoke({"app": "ZOHO MAIL"}))
    assert out["status"] == "card_shown"
    (card,) = deep._connect_cards(ctx)
    assert card["toolkit"] == "zoho_mail" and card["name"] == "Zoho Mail" and card["redirect_url"]
    assert market.row.enabled is False  # only pressing Connect changes the account


async def test_key_apps_get_a_card_with_their_field(market):
    ctx = _ctx()
    assert (await app_connect.connect_app(ctx, "serpapi"))["status"] == "card_shown"
    (card,) = deep._connect_cards(ctx)
    assert card["needs_credentials"] and card["fields"]


async def test_an_unclear_name_is_the_models_choice(market):
    ctx = _ctx()
    out = await app_connect.connect_app(ctx, "zoho email")
    assert out["status"] == "choose" and "zoho_mail" in [a["app"] for a in out["apps"]]
    assert not market.started and not deep._connect_cards(ctx)
    assert (await app_connect.connect_app(ctx, "nothing like it"))["apps"] == []


async def test_connected_apps_get_no_second_card(market):
    market.linked = [{"toolkit": "gmail", "status": "ACTIVE"}]
    assert (await app_connect.connect_app(_ctx(), "gmail"))["status"] == "switched_off"
    market.row.enabled = True
    assert (await app_connect.connect_app(_ctx(), "gmail"))["status"] == "already_connected"
    market.linked = [{"toolkit": "gmail", "status": "EXPIRED"}]
    assert (await app_connect.connect_app(_ctx(), "gmail"))["status"] == "card_shown"


async def test_unattended_runs_get_no_card(market):
    out = await app_connect.connect_app(_ctx(auto_confirm=True), "gmail")
    assert "error" in out and not market.started


async def test_pressing_connect_switches_the_marketplace_on(market):
    db = DB()
    assert await app_connect.switch_on(db, None) is True
    assert market.row.enabled and db.commits == 1
    assert await app_connect.switch_on(db, None) is False


async def test_a_routine_never_writes_the_users_style(monkeypatch):
    wrote, facts = [], []

    async def upsert(db, user, label, before, value, agent_id, reason):
        wrote.append((label, value))

    async def read(db, user, label, agent=None):
        return ""

    async def none(*a, **k):
        return None

    async def remember(*a, **k):
        facts.append(k["trust"])

    monkeypatch.setattr(memory_extract, "save_note", upsert)
    monkeypatch.setattr(memory_extract, "read_core", read)
    monkeypatch.setattr(memory_extract, "reconcile_related", none)
    monkeypatch.setattr(memory_extract, "remember", remember)
    user, agent = SimpleNamespace(id=uuid.uuid4()), SimpleNamespace(id=uuid.uuid4())
    found = {"voice": "Give a short language lesson with one assignment", "prefs": "Teach daily",
             "facts": [{"text": "Is learning a language", "said_by": "user"}]}  # fmt: skip
    await memory_extract.apply_extract(None, user, agent, found, instructed=True)
    assert wrote == [] and facts == ["inferred"]
    await memory_extract.apply_extract(None, user, agent, {"prefs": "Short answers"})
    assert [label for label, _ in wrote] == ["prefs"]
