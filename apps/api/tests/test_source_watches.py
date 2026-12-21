from types import SimpleNamespace as S

import httpx
import pytest

from app.automations import sources as src
from app.security import encrypt

CASES = [
    ("sheets", "stock", "lt", "100", 110, 85),
    ("gmail", "subject", "contains", "complaint", "hello", "Complaint received"),
    ("shopify", "total_price", "gte", "1000", "456", "1500.00"),
    ("sales", "revenue", "drop_pct", "20", 100, 80),
    ("database", "type", "eq", "customer", "supplier", "customer"),
    ("drive", "name", "contains", "invoice", "x.png", "Invoice.pdf"),
    ("api", "status", "changed", "", "packed", "shipped"),
    ("multi", "stock", "lt", "20", 30, 10),
]


@pytest.mark.parametrize("kind,key,op,value,a,b", CASES)
def test_cross_transport(kind, key, op, value, a, b):
    rules = [src.Rule(field=key, op=op, value=value)]
    if kind == "multi":
        rules.append(src.Rule(field="velocity", op="gt", value="5"))
    spec = src.Source(kind=kind, target="test", rules=rules).model_dump()
    row = {"id": "x", "velocity": 8, key: a}
    s, hits = src.transition({"spec": spec}, [row], "poll", src.now())
    assert not hits
    if kind in ("gmail", "shopify"):
        row["id"] = "second"
    row[key] = b
    s, hits = src.transition(s, [row], "webhook", src.now())
    assert hits == [row]
    s, hits = src.transition(s, [row], "poll", src.now())
    assert hits == []
    if kind == "multi":
        s, hits = src.transition(s, [dict(row, velocity=1)], "poll", src.now())
        assert not hits
        assert src.transition(s, [row], "poll", src.now())[1] == [row]


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1/data",
        "http://example.org",
        "https://u:p@server",
        "https://localhost:8787",
        "https://example.org/?token=abc",
    ],
)
async def test_private_feeds_rejected(url):
    with pytest.raises(ValueError):
        await src.public_target(url)


@pytest.mark.parametrize("kind", ["gmail", "sheets", "drive", "shopify", "sales", "api", "multi", "database"])
async def test_provider_reads(monkeypatch, kind):
    from app.auth import tokens

    async def token(_):
        return "dummy"

    async def scalar(_):
        return S(id="account")

    async def fake(client, url, headers, **kw):
        if kind == "sheets":
            return {"values": [["id", "stock"], ["1", "12"]]}
        if kind == "drive":
            return {"files": [{"id": "1", "name": "invoice.pdf"}]}
        if kind == "gmail":
            if url.endswith("/1"):
                return {"payload": {"headers": [{"name": "Subject", "value": "Complaint"}]}}
            return {"messages": [{"id": "1"}]}
        if kind == "shopify":
            assert headers["X-Shopify-Access-Token"] == "dummy"
            return {
                "data": {
                    "orders": {
                        "nodes": [
                            {
                                "id": "gid://shopify/Order/1",
                                "name": "order",
                                "totalPriceSet": {"shopMoney": {"amount": "24", "currencyCode": "USD"}},
                            }
                        ]
                    }
                }
            }
        assert kw["pinned"]
        return {"items": [{"id": "1", "stock": 12}]}

    monkeypatch.setattr(src, "fetch", fake)
    monkeypatch.setattr(tokens, "account_access_token", token)
    cfg = src.Source(kind=kind, target="example", path="items").model_dump()
    row = S(
        id=1,
        user_id=None,
        state={
            "spec": cfg,
            "baseline": True,
            "private": encrypt({"token": "dummy"}),
            "renew": 10**10,
        },
    )
    out = await src.read_source(S(scalar=scalar), row)
    assert out[0]["id"] == "1"
    if kind == "gmail":
        assert out[0]["subject"] == "Complaint"


async def test_shopify_wrong_signature():
    async def scalar(_):
        return S(
            trigger="shopify",
            state={
                "spec": {"target": "a.myshopify.com"},
                "private": encrypt({"signing": "demo"}),
            },
        )

    with pytest.raises(PermissionError):
        await src.deliver(S(scalar=scalar), 1, {"x-shopify-hmac-sha256": "incorrect"}, b"{}")


async def test_pinned_https_and_redirect(monkeypatch):
    async def ip(_):
        return "93.184.216.34"

    monkeypatch.setattr(src, "public_target", ip)

    def handle(req):
        assert req.url.host == "93.184.216.34" and req.headers["host"] == "source.example"
        assert req.extensions["sni_hostname"] == "source.example"
        return httpx.Response(302, headers={"location": "http://localhost"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(ValueError, match="302"):
            await src.fetch(client, "https://source.example/items", {}, pinned=True)


@pytest.mark.asyncio
async def test_public_poll_needs_no_key_but_private_poll_fails_closed(monkeypatch):
    row = S(state={"spec": src.Source(kind="api", target="https://example.org").model_dump(), "private": None})
    async def fetch(client, target, headers, **kw):
        assert not headers and kw["pinned"]
        return {"id": 1}
    monkeypatch.setattr(src, "fetch", fetch)
    assert await src.read_source(None, row) == [{"id": 1}]
    row.state["private"] = "bad-ciphertext"
    with pytest.raises(ValueError, match="cannot be decrypted"):
        await src.read_source(None, row)
