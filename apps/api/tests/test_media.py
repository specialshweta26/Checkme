"""Image generation (docs/MEDIA.md) with fake providers and a fake OpenAI client: no paid calls."""

from __future__ import annotations

import base64
from datetime import date
from types import SimpleNamespace

import pytest

from app.agent import meter
from app.agent.confirm import read_confirm
from app.media import providers, tools

PNG = b"\x89PNG\r\n\x1a\nfake"


class FakeProvider:
    name = "fake"

    def __init__(self, price=0.04, fail=None):
        self.price, self.fail, self.calls = price, fail, []

    def estimate(self, req):
        return self.price

    async def generate(self, req):
        self.calls.append(req)
        if self.fail:
            raise providers.MediaError(self.fail)
        return providers.MediaResult(data=PNG, content_type="image/png", model="fake-1", cost_usd=self.price)


def _ctx(**kw):
    base = dict(user=SimpleNamespace(id="u1"), db=None, agent=None, attachments=[], pending=[], confirmations=[],
                auto_confirm=False, untrusted_seen=False, job=None, used_tools=[])  # fmt: skip
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.fixture(autouse=True)
def _no_storage(monkeypatch):
    stored = []

    async def store_blob(user_id, blob, message_id="", attachment_id=""):
        stored.append(blob)
        return {"filename": blob.filename, "content_type": blob.content_type, "kind": "image", "preview_url": "/p", "size": len(blob.data)}

    monkeypatch.setattr("app.agent.attachments.store_blob", store_blob)
    meter._pending.clear()
    meter._agent_pending.clear()
    yield stored
    meter._pending.clear()
    meter._agent_pending.clear()


def test_clean_request_maps_old_sizes_and_qualities():
    req = providers.clean_request("  a  red   fox ", "1792x1024", "hd")
    assert req == providers.ImageRequest(prompt="a red fox", size="1536x1024", quality="high")
    assert providers.clean_request("x", "999x1", "weird").size == "1024x1024"
    with pytest.raises(providers.MediaError):
        providers.clean_request("   ")


def test_prices_by_model_quality_and_shape():
    sq = providers.ImageRequest("x", "1024x1024", "medium")
    tall = providers.ImageRequest("x", "1024x1536", "high")
    assert providers.image_price("gpt-image-1", sq) == 0.042
    assert providers.image_price("gpt-image-1", tall) == 0.25
    assert providers.image_price("gpt-image-1-mini", sq) == 0.011
    assert providers.image_price("dall-e-3", tall) == 0.12
    assert providers.image_price("some-new-model", tall) == 0.25  # unknown: priced high, so approval errs safe


async def test_generate_attaches_image_and_meters_cost(_no_storage):
    ctx = _ctx()
    fake = FakeProvider(price=0.04)
    with meter.metered("u1", "chat"), meter.as_agent("a1"):
        out = await tools.generate_image(ctx, "a lighthouse at dawn", provider=fake)
    assert out["ok"] and out["attached"] and out["cost_usd"] == 0.04
    assert ctx.attachments[0]["kind"] == "image" and ctx.attachments[0]["generated"]["model"] == "fake-1"
    assert _no_storage[0].filename == "a-lighthouse-at-dawn.png" and _no_storage[0].data == PNG
    units = {k[3]: v[4] for k, v in meter._pending.items()}
    assert units == {"media:usd": pytest.approx(0.04)}  # source "test" is not the user's key, so it's Lumio's spend
    assert {k[3] for k in meter._agent_pending} == {"media:usd"}


async def test_costly_image_asks_first_then_runs_once_approved(monkeypatch):
    monkeypatch.setattr(tools.get_settings(), "media_approval_usd", 0.10)
    ctx = _ctx()
    fake = FakeProvider(price=0.25)
    out = await tools.generate_image(ctx, "poster", "1024x1536", "high", provider=fake)
    assert out["status"] == "awaiting_user_confirmation" and not fake.calls
    card = ctx.pending[0]
    assert card["needs_confirm"] and "0.25" in card["title"]
    signed = read_confirm(card["token"])["payload"]
    assert signed["slug"] == "media" and signed["tool"] == "generate_image"
    # The user approves: the confirmation comes back with the next turn.
    ctx2 = _ctx(confirmations=[signed])
    out2 = await tools.generate_image(ctx2, "poster", "1024x1536", "high", provider=fake)
    assert out2["ok"] and len(fake.calls) == 1 and ctx2.confirmations == []
    # A different prompt is not covered by that approval.
    ctx3 = _ctx(confirmations=[signed])
    assert (await tools.generate_image(ctx3, "another poster", "1024x1536", "high", provider=fake))["status"] == "awaiting_user_confirmation"


async def test_unattended_run_approves_own_spend_until_untrusted_content(monkeypatch):
    monkeypatch.setattr(tools.get_settings(), "media_approval_usd", 0.0)
    fake = FakeProvider(price=0.04)
    assert (await tools.generate_image(_ctx(auto_confirm=True), "a cat", provider=fake))["ok"]
    out = await tools.generate_image(_ctx(auto_confirm=True, untrusted_seen=True), "a cat", provider=fake)
    assert out["status"] == "awaiting_user_confirmation"


async def test_over_budget_agent_is_refused(monkeypatch):
    from app.budgets import service as budgets

    async def status(db, agent, fresh=False):
        return {"over": "daily", "today_usd": 5, "month_usd": 5, "limits": {"daily_usd": 5}}

    monkeypatch.setattr(budgets, "status", status)
    monkeypatch.setattr(budgets, "over_text", lambda agent, st: "This agent is over its daily budget.")
    fake = FakeProvider()
    ctx = _ctx(db=object(), agent=SimpleNamespace(id="a1", name="Art", limits={"daily_usd": 5}))
    out = await tools.generate_image(ctx, "a cat", provider=fake)
    assert out["status"] == "over_budget" and not fake.calls


async def test_provider_failure_is_reported_and_not_metered():
    out = await tools.generate_image(_ctx(), "a cat", provider=FakeProvider(fail="refused under its content policy"))
    assert "content policy" in out["error"] and not meter._pending


async def test_no_key_says_how_to_set_up(monkeypatch):
    monkeypatch.setattr(tools.get_settings(), "openai_api_key", "")
    out = await tools.generate_image(_ctx(), "a cat")
    assert "Models page" in out["error"]


async def test_video_is_not_configured():
    out = await tools.generate_video(_ctx(), "a cat")
    assert "not configured" in out["error"].lower()


class _Images:
    def __init__(self, refuse_models=(), url_only=()):
        self.refuse, self.url_only, self.calls = set(refuse_models), set(url_only), []

    async def generate(self, **kw):
        self.calls.append(kw)
        if kw["model"] in self.refuse:
            raise RuntimeError(f"Your organization must be verified to use the model `{kw['model']}`.")
        if kw["model"] in self.url_only:
            if "response_format" in kw:
                raise RuntimeError("Unknown parameter: 'response_format'.")
            return SimpleNamespace(data=[SimpleNamespace(b64_json=None, url="https://img.test/a.png", revised_prompt="")])
        return SimpleNamespace(data=[SimpleNamespace(b64_json=base64.b64encode(PNG).decode(), revised_prompt="")])


async def test_openai_provider_uses_the_configured_model():
    images = _Images()
    p = providers.OpenAIImages("sk-test", client=SimpleNamespace(images=images))
    res = await p.generate(providers.ImageRequest("fox", "1536x1024", "low"))
    assert res.data == PNG and res.model == "gpt-image-1" and res.cost_usd == 0.016
    assert images.calls[0] == {"model": "gpt-image-1", "prompt": "fox", "size": "1536x1024", "quality": "low", "n": 1}


async def test_openai_provider_falls_back_through_models_and_url_answers():
    async def fetch(url):
        assert url == "https://img.test/a.png"
        return PNG

    images = _Images(refuse_models={"gpt-image-1", "gpt-image-1.5", "gpt-image-1-mini"}, url_only={"dall-e-3"})
    p = providers.OpenAIImages("sk-test", client=SimpleNamespace(images=images), fetch=fetch)
    res = await p.generate(providers.ImageRequest("fox", "1536x1024", "high"))
    assert res.model == "dall-e-3" and res.data == PNG and res.cost_usd == 0.12
    assert [c["model"] for c in images.calls] == ["gpt-image-1", "gpt-image-1.5", "gpt-image-1-mini", "dall-e-3", "dall-e-3"]
    assert images.calls[-1]["size"] == "1792x1024" and "response_format" not in images.calls[-1]


async def test_openai_provider_names_every_refusal_when_nothing_works():
    images = _Images(refuse_models=set(providers.OpenAIImages.FALLBACKS) | {"gpt-image-1"})
    p = providers.OpenAIImages("sk-test", client=SimpleNamespace(images=images))
    with pytest.raises(providers.MediaError) as err:
        await p.generate(providers.ImageRequest("fox"))
    reasons = " ".join(err.value.reasons)
    assert "gpt-image-1:" in reasons and "dall-e-3:" in reasons
    assert "verified OpenAI organization" in err.value.hint


async def test_tool_returns_each_refusal_and_the_fix():
    out = await tools.generate_image(_ctx(), "a cat", provider=_Refusing())
    assert out["reasons"] == ["gpt-image-1: Your organization must be verified"] and "platform.openai.com" in out["fix"]


class _Refusing(FakeProvider):
    async def generate(self, req):
        reasons = ["gpt-image-1: Your organization must be verified"]
        raise providers.MediaError("No image model is available to this OpenAI key.", reasons, providers.refusal_hint(reasons))


async def test_openai_provider_hides_keys_in_errors():
    class Bad:
        async def generate(self, **kw):
            raise RuntimeError("Incorrect API key provided: sk-abcdef123456")

    p = providers.OpenAIImages("sk-test", client=SimpleNamespace(images=Bad()))
    with pytest.raises(providers.MediaError) as err:
        await p.generate(providers.ImageRequest("fox"))
    assert "sk-abcdef" not in str(err.value)


async def test_agent_budget_counts_media_dollars(monkeypatch):
    class DB:
        async def execute(self, q):
            return SimpleNamespace(scalars=lambda: [])

    today = meter._today()
    meter._agent_pending[("a1", "u1", today, "media:usd")] = [1, 0, 0, 0, 0.042]
    meter._agent_pending[("a1", "u1", today, "media:usd:own")] = [1, 0, 0, 0, 0.25]
    use = await meter.agent_usage(DB(), "a1", date(today.year, today.month, 1))
    assert use["today_usd"] == pytest.approx(0.292) and use["tokens"] == 0


async def test_user_cap_counts_only_media_lumio_paid(monkeypatch):
    async def rows(db, user_id, since):
        return [{"model": "media:usd", "cost_usd": 0.04, "units": 0.04, "input": 0, "output": 0, "feature": "chat"},
                {"model": "media:usd:own", "cost_usd": 0.25, "units": 0.25, "input": 0, "output": 0, "feature": "chat"}]

    monkeypatch.setattr(meter, "usage_rows", rows)
    assert (await meter.day_spend(None, "u1"))["cost_usd"] == pytest.approx(0.04)


async def test_own_key_without_image_access_falls_back_to_lumios(monkeypatch):
    made = []

    async def own_key(db, user_id):
        return "sk-own", "", "user"

    def fake_provider(api_key, model="", base_url=""):
        made.append(api_key)
        return _Refusing() if api_key == "sk-own" else FakeProvider(price=0.04)

    monkeypatch.setattr(tools, "image_key", own_key)
    monkeypatch.setattr(tools.providers, "image_provider", fake_provider)
    monkeypatch.setattr(tools.get_settings(), "openai_api_key", "sk-lumio")
    with meter.metered("u1", "chat"):
        out = await tools.generate_image(_ctx(), "a cat")
    assert out["ok"] and out["paid_by"] == "Lumio" and "can't make images" in out["note"]
    assert made == ["sk-own", "sk-lumio"]
    assert {k[3] for k in meter._pending} == {"media:usd"}  # Lumio's spend, so it counts toward the daily cap


async def test_own_key_refusal_without_a_platform_key_reports_it(monkeypatch):
    async def own_key(db, user_id):
        return "sk-own", "", "user"

    monkeypatch.setattr(tools, "image_key", own_key)
    monkeypatch.setattr(tools.providers, "image_provider", lambda *a, **k: _Refusing())
    monkeypatch.setattr(tools.get_settings(), "openai_api_key", "")
    out = await tools.generate_image(_ctx(), "a cat")
    assert out["reasons"] and "fix" in out


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self._rows


class _Db:
    def __init__(self, rows):
        self.rows = rows

    async def execute(self, q):
        return _Rows(self.rows)


async def test_own_key_goes_to_openai_not_lumios_proxy(monkeypatch):
    from types import SimpleNamespace

    import app.security as security

    monkeypatch.setattr(security, "decrypt", lambda enc: "sk-own")
    row = SimpleNamespace(status="ok", key_enc="x", base_url="")
    assert await tools.image_key(_Db([row]), "u1") == ("sk-own", "https://api.openai.com/v1", "user")
    row.base_url = "https://my.gateway/v1"
    assert (await tools.image_key(_Db([row]), "u1"))[1] == "https://my.gateway/v1"


def test_lumio_image_key_and_address_can_be_set_apart(monkeypatch):
    s = tools.get_settings()
    monkeypatch.setattr(s, "openai_api_key", "sk-chat")
    monkeypatch.setattr(s, "image_api_key", "")
    monkeypatch.setattr(s, "image_base_url", "")
    assert tools.platform_key() == ("sk-chat", "", "platform")
    monkeypatch.setattr(s, "image_api_key", "sk-img")
    monkeypatch.setattr(s, "image_base_url", "https://api.openai.com/v1")
    assert tools.platform_key() == ("sk-img", "https://api.openai.com/v1", "platform")


async def test_both_keys_refusing_reports_each_keys_reasons(monkeypatch):
    async def own_key(db, user_id):
        return "sk-own", "https://api.openai.com/v1", "user"

    monkeypatch.setattr(tools, "image_key", own_key)
    monkeypatch.setattr(tools.providers, "image_provider", lambda *a, **k: _Refusing())
    monkeypatch.setattr(tools.get_settings(), "openai_api_key", "sk-lumio")
    monkeypatch.setattr(tools.get_settings(), "image_api_key", "")
    out = await tools.generate_image(_ctx(), "a cat")
    assert any(r.startswith("your key: ") for r in out["reasons"])
    assert any(r.startswith("Lumio's key: ") for r in out["reasons"])
