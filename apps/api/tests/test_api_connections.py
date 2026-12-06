"""Saved HTTP API connections and the http_request tool (docs/AGENT_BUILDER.md "API connections"), with no network:
requests go to an httpx MockTransport."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from app.api_connections import service, tool
from app.security import encrypt
from app.workflows import scope


def _conn(**kw):
    base = dict(id="c1", name="Shop", slug="shop", description="Orders API", base_url="https://api.shop.test/v1",
                auth_header="Authorization", auth_value_enc=encrypt("Bearer sk-test"), allowed_methods=["GET", "POST"], agent_ids=[])
    base.update(kw)
    return SimpleNamespace(**base)


def _ctx(conns, **kw):
    base = dict(api_connections=conns, used_tools=[], confirmations=[], pending=[], auto_confirm=False, job=None,
                untrusted_seen=False, injections=[], query="", user=SimpleNamespace(email="me@example.com", id=1), db=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _transport(seen):
    def handler(request: httpx.Request):
        seen.append(request)
        if request.url.path.endswith("/redirect"):
            return httpx.Response(302, headers={"location": "http://169.254.169.254/"})
        return httpx.Response(200, json={"path": request.url.path, "q": dict(request.url.params), "method": request.method})

    return httpx.MockTransport(handler)


def test_urls_stay_under_the_base_url():
    c = _conn()
    assert service.build_url(c, "/orders/1") == "https://api.shop.test/v1/orders/1"
    assert service.build_url(c, "orders", {"page": 2}) == "https://api.shop.test/v1/orders?page=2"
    assert service.build_url(c, "/") == "https://api.shop.test/v1"
    assert service.build_url(c, "/orders?status=open", {"page": 1}) == "https://api.shop.test/v1/orders?status=open&page=1"
    for bad in ("https://evil.test/x", "//evil.test/x", "/../admin", "/a/./b", "\\\\evil", "/x#frag"):
        with pytest.raises(service.ApiError):
            service.build_url(c, bad)


def test_validation_of_saved_fields():
    assert service.clean_base_url("https://api.x.test/v2/") == "https://api.x.test/v2"
    for bad in ("ftp://x", "https://user:pw@x.test", "https://x.test/?a=1", "nohost"):
        with pytest.raises(service.ApiError):
            service.clean_base_url(bad)
    assert service.clean_methods(["post", "get"]) == ["GET", "POST"]
    with pytest.raises(service.ApiError):
        service.clean_methods(["TRACE"])
    assert service.clean_header_name("X-Api-Key") == "X-Api-Key"
    for bad in ("Host", "Cookie", "bad header"):
        with pytest.raises(service.ApiError):
            service.clean_header_name(bad)
    assert service.slugify("My CRM (prod)") == "my-crm-prod"


async def test_send_adds_auth_never_follows_redirects_and_respects_methods():
    seen = []
    c = _conn()
    out = await service.send(c, "GET", "/orders", {"status": "open"}, headers={"Authorization": "stolen", "Host": "x", "X-Trace": "1"}, transport=_transport(seen))
    assert out["ok"] and out["body"]["path"] == "/v1/orders" and out["body"]["q"] == {"status": "open"}
    assert seen[0].headers["authorization"] == "Bearer sk-test" and seen[0].headers["x-trace"] == "1"
    red = await service.send(c, "GET", "/redirect", transport=_transport(seen))
    assert red["status"] == 302 and red["redirect_not_followed"].startswith("http://169.254")
    assert len(seen) == 2  # the redirect was not followed
    with pytest.raises(service.ApiError, match="only allows"):
        await service.send(c, "DELETE", "/orders/1", transport=_transport(seen))


async def test_reads_run_and_mark_the_turn_untrusted():
    seen = []
    ctx = _ctx({"shop": _conn()})
    out = await tool.run(ctx, "shop", "GET", "/orders", transport=_transport(seen))
    assert out["status"] == 200 and ctx.untrusted_seen and ctx.used_tools == ["http_request:shop"]
    missing = await tool.run(ctx, "nope", "GET", "/")
    assert "No API connection" in missing["error"]


async def test_a_write_asks_for_approval_then_runs_once_approved():
    seen = []
    ctx = _ctx({"shop": _conn()})
    first = await tool.run(ctx, "shop", "POST", "/orders", body={"sku": "A1"}, transport=_transport(seen))
    assert first["status"] == "awaiting_user_confirmation" and not seen
    card = ctx.pending[0]
    assert card["needs_confirm"] and "POST" in card["title"] and card["preview"]["body"] == {"sku": "A1"}
    from app.agent.confirm import read_confirm

    payload = read_confirm(card["token"])["payload"]
    ctx2 = _ctx({"shop": _conn()}, confirmations=[payload])
    done = await tool.run(ctx2, "shop", "POST", "/orders", body={"sku": "A1"}, transport=_transport(seen))
    assert done["status"] == 200 and seen[0].method == "POST" and ctx2.confirmations == []
    # The approval covered that exact request only.
    other = await tool.run(ctx2, "shop", "POST", "/orders", body={"sku": "B2"}, transport=_transport(seen))
    assert other["status"] == "awaiting_user_confirmation"


async def test_unattended_runs_write_only_before_untrusted_content():
    seen = []
    clean = _ctx({"shop": _conn()}, auto_confirm=True)
    assert (await tool.run(clean, "shop", "POST", "/orders", body={}, transport=_transport(seen)))["status"] == 200
    dirty = _ctx({"shop": _conn()}, auto_confirm=True, untrusted_seen=True)
    assert (await tool.run(dirty, "shop", "POST", "/orders", body={}, transport=_transport(seen)))["status"] == "awaiting_user_confirmation"
    injected = _ctx({"shop": _conn()}, auto_confirm=True, injections=[{"source": "web"}])
    assert (await tool.run(injected, "shop", "POST", "/orders", body={}, transport=_transport(seen)))["status"] == "awaiting_user_confirmation"


def test_the_tool_lists_connections_and_is_absent_without_any():
    assert tool.tools(_ctx({})) == []
    [t] = tool.tools(_ctx({"shop": _conn()}))
    assert t.name == "http_request" and "shop: Shop, https://api.shop.test/v1 (GET, POST)" in t.description


def test_a_step_scope_narrows_connectors_and_skills():
    conns = [SimpleNamespace(id="a", slug="gmail"), SimpleNamespace(id="b", slug="hubspot"), SimpleNamespace(id="c", slug="computer")]
    skills = [{"id": "s1"}, {"id": "s2"}]
    assert scope.filter_connectors(conns) == conns and scope.filter_skills(skills) == skills
    token = scope.STEP_SCOPE.set({"connectors": ["b"], "skills": ["s2"], "apis": ["shop"]})
    try:
        assert [c.slug for c in scope.filter_connectors(conns)] == ["hubspot", "computer"]
        assert scope.filter_skills(skills) == [{"id": "s2"}]
        assert scope.allowed("apis") == ["shop"]
    finally:
        scope.STEP_SCOPE.reset(token)
