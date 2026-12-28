"""Image generation (docs/MEDIA.md) and video, with fake services: no paid calls."""

from __future__ import annotations

import base64
import json
from datetime import date
from types import SimpleNamespace

import httpx
import pytest

from app.agent import meter
from app.agent.confirm import read_confirm
from app.media import models, providers, sources, tools

PNG = b"\x89PNG\r\n\x1a\nfake"


class FakeProvider:
    name = "Fake"

    def __init__(self, price=0.04, fail=None, kind="image/png"):
        self.price, self.fail, self.kind, self.calls = price, fail, kind, []

    async def estimate(self, req):
        return self.price

    async def generate(self, req, tell=None):
        self.calls.append(req)
        if self.fail:
            raise self.fail if isinstance(self.fail, Exception) else providers.MediaError(self.fail)
        return providers.MediaResult(data=PNG, content_type=self.kind, model="fake-1", cost_usd=self.price)


def _src(service, own=False):
    return SimpleNamespace(own=own, service=lambda kind: service)


REFUSED = providers.MediaError("This OpenAI key can't make images.", ["gpt-image-9: Your organization must be verified"],
                               providers.refusal_hint(["must be verified"]))  # fmt: skip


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
    assert providers.image_price("gpt-image-2.6-flare", sq) == 0.044
    assert providers.image_price("gpt-image-2.5-sunburst", tall) == 0.042
    assert providers.image_price("some-new-model", sq) == 0.053 and providers.image_price("x", tall) == 0.165  # unknown: priced high
    clip = providers.clean_video("x", 10)
    assert providers.video_price("grok-imagine-video-1.5-lite", clip) == 0.2 and providers.video_price("new", clip) == 0.8
    assert providers.clean_video("x", 90, "Portrait") == providers.VideoRequest("x", 15, "portrait")


async def test_generate_attaches_image_and_meters_cost(_no_storage):
    ctx = _ctx()
    fake = FakeProvider(price=0.04)
    with meter.metered("u1", "chat"), meter.as_agent("a1"):
        out = await tools.generate_image(ctx, "a lighthouse at dawn", found=[_src(fake)])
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
    out = await tools.generate_image(ctx, "poster", "1024x1536", "high", found=[_src(fake)])
    assert out["status"] == "awaiting_user_confirmation" and not fake.calls
    card = ctx.pending[0]
    assert card["needs_confirm"] and "0.25" in card["title"]
    signed = read_confirm(card["token"])["payload"]
    assert signed["slug"] == "media" and signed["tool"] == "generate_image"
    # The user approves: the confirmation comes back with the next turn.
    ctx2 = _ctx(confirmations=[signed])
    out2 = await tools.generate_image(ctx2, "poster", "1024x1536", "high", found=[_src(fake)])
    assert out2["ok"] and len(fake.calls) == 1 and ctx2.confirmations == []
    # A different prompt is not covered by that approval.
    ctx3 = _ctx(confirmations=[signed])
    assert (await tools.generate_image(ctx3, "another poster", "1024x1536", "high", found=[_src(fake)]))["status"] == "awaiting_user_confirmation"


async def test_unattended_run_approves_own_spend_until_untrusted_content(monkeypatch):
    monkeypatch.setattr(tools.get_settings(), "media_approval_usd", 0.0)
    fake = FakeProvider(price=0.04)
    assert (await tools.generate_image(_ctx(auto_confirm=True), "a cat", found=[_src(fake)]))["ok"]
    out = await tools.generate_image(_ctx(auto_confirm=True, untrusted_seen=True), "a cat", found=[_src(fake)])
    assert out["status"] == "awaiting_user_confirmation"


async def test_over_budget_agent_is_refused(monkeypatch):
    from app.budgets import service as budgets

    async def status(db, agent, fresh=False):
        return {"over": "daily", "today_usd": 5, "month_usd": 5, "limits": {"daily_usd": 5}}

    monkeypatch.setattr(budgets, "status", status)
    monkeypatch.setattr(budgets, "over_text", lambda agent, st: "This agent is over its daily budget.")
    fake = FakeProvider()
    ctx = _ctx(db=object(), agent=SimpleNamespace(id="a1", name="Art", limits={"daily_usd": 5}))
    out = await tools.generate_image(ctx, "a cat", found=[_src(fake)])
    assert out["status"] == "over_budget" and not fake.calls


async def test_provider_failure_is_reported_and_not_metered():
    out = await tools.generate_image(_ctx(), "a cat", found=[_src(FakeProvider(fail="refused under its content policy"))])
    assert "content policy" in out["error"] and not meter._pending


async def test_no_key_says_how_to_set_up(monkeypatch):
    monkeypatch.setattr(sources.get_settings(), "openai_api_key", "")
    monkeypatch.setattr(sources.get_settings(), "image_api_key", "")
    assert "/models#media" in (await tools.generate_image(_ctx(), "a cat"))["error"]
    video = await tools.generate_video(_ctx(), "a cat")
    assert "Gemini or xAI key" in video["error"] and video["status"] == "needs_key"


async def test_an_approved_video_runs_once(monkeypatch):
    fake = FakeProvider(price=0.42, kind="video/mp4")

    async def find(db, user, kind):
        assert kind == "video"
        return [_src(fake, own=True)]

    monkeypatch.setattr(sources, "find", find)
    ctx = _ctx()
    assert (await tools.generate_video(ctx, "waves", 6))["status"] == "awaiting_user_confirmation" and not fake.calls
    signed = read_confirm(ctx.pending[0]["token"])["payload"]
    again = _ctx(confirmations=[signed])
    out = await tools.run_confirmed(again, signed["tool"], signed["args"])
    assert out["ok"] and out["filename"] == "waves.mp4" and len(fake.calls) == 1 and not again.confirmations and not again.pending


async def test_another_own_key_is_tried_then_lumios(monkeypatch):
    lumio, second = FakeProvider(price=0.04), FakeProvider(price=0.03)
    with meter.metered("u1", "chat"):
        out = await tools.generate_image(_ctx(), "a cat", found=[_src(FakeProvider(fail=REFUSED), own=True), _src(second, own=True), _src(lumio)])
    assert out["ok"] and "own Fake key" in out["paid_by"] and "didn't work first" in out["note"] and not lumio.calls
    assert {k[3] for k in meter._pending} == {"media:usd:own"}
    meter._pending.clear()
    with meter.metered("u1", "chat"):
        out = await tools.generate_image(_ctx(), "a cat", found=[_src(FakeProvider(fail=REFUSED), own=True), _src(lumio)])
    assert out["paid_by"] == "Lumio" and {k[3] for k in meter._pending} == {"media:usd"}  # counts toward the daily cap


async def test_lumio_does_not_pay_for_a_refused_prompt_or_an_empty_account():
    for problem in (providers.MediaError("policy", refused=True), providers.MediaError("Out of credit.")):
        lumio = FakeProvider()
        out = await tools.generate_image(_ctx(), "a cat", found=[_src(FakeProvider(fail=problem), own=True), _src(lumio)])
        assert "error" in out and not lumio.calls


async def test_every_keys_refusal_is_reported_with_the_fix():
    out = await tools.generate_image(_ctx(), "a cat", found=[_src(FakeProvider(fail=REFUSED), own=True), _src(FakeProvider(fail=REFUSED))])
    assert out["reasons"][0].startswith("your Fake key: gpt-image-9") and out["reasons"][1].startswith("Lumio's key: ")
    assert "platform.openai.com" in out["fix"]


def test_the_newest_model_of_a_key_is_used_and_new_versions_need_no_change():
    ids = ["gpt-6-luna", "gpt-image-2", "gpt-image-2.6-sunburst", "gpt-image-2.6-flare", "gpt-image-2-2026-04-21", "gpt-image-2.5-flare", "gpt-image-3"]
    assert models.rank("openai", "image", ids)[:3] == ["gpt-image-3", "gpt-image-2.6-flare", "gpt-image-2.6-sunburst"]
    assert "gpt-image-2-2026-04-21" not in models.rank("openai", "image", ids)
    assert models.rank("google", "image", ["gemini-3.1-flash-image", "gemini-nano-banana-2.1", "gemini-nano-banana-3"])[0] == "gemini-nano-banana-3"
    assert models.rank("xai", "video", ["grok-imagine-video", "grok-imagine-video-1.5", "grok-imagine-video-1.5-lite"])[0] == "grok-imagine-video-1.5-lite"
    assert models.rank("openai", "realtime", ["gpt-realtime-2.1", "gpt-realtime-2.1-mini", "gpt-realtime-whisper"])[0] == "gpt-realtime-2.1-mini"


def _net(handler):
    return httpx.MockTransport(handler)


@pytest.fixture
def listed(monkeypatch):
    have: list[str] = []

    async def ids(base, key):
        return have

    monkeypatch.setattr(models, "listed", ids)
    return have


async def test_openai_tries_the_next_model_and_hides_keys(listed):
    asked = []

    def answer(req):
        body = json.loads(req.content)
        asked.append(body["model"])
        if body["model"] == "gpt-image-9":
            return httpx.Response(404, json={"error": {"message": "The model gpt-image-9 has been shut down"}})
        assert body == {"model": "gpt-image-8", "prompt": "fox", "n": 1, "size": "1536x1024", "quality": "low"}
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]})

    listed[:] = ["gpt-image-8", "gpt-image-9"]
    made = await providers.OpenAIImages("k", "https://o.test/v1", transport=_net(answer)).generate(providers.ImageRequest("fox", "1536x1024", "low"))
    assert asked == ["gpt-image-9", "gpt-image-8"] and made.data == PNG and made.content_type == "image/png"
    bad = providers.OpenAIImages("k", "https://o.test/v1", transport=_net(lambda r: httpx.Response(401, json={"error": {"message": "Incorrect API key: sk-abcdef123456"}})))
    with pytest.raises(providers.MediaError) as err:
        await bad.generate(providers.ImageRequest("fox"))
    assert "sk-abcdef" not in str(err.value) and "Models and keys" in err.value.hint


async def test_unverified_organization_names_each_model_and_the_fix(listed):
    said = {"error": {"message": "Your organization must be verified to use the model."}}
    p = providers.OpenAIImages("k", "https://o.test/v1", transport=_net(lambda r: httpx.Response(403, json=said)))
    with pytest.raises(providers.MediaError) as err:
        await p.generate(providers.ImageRequest("fox"))
    assert len(err.value.reasons) == len(models.DEFAULTS[("openai", "image")]) and "verified organization" in err.value.hint


async def test_google_image_and_video(listed):
    seen = []

    def answer(req):
        seen.append(req)
        assert req.headers["x-goog-api-key"] == "g" and "authorization" not in req.headers
        if req.method == "GET" and "download" in str(req.url):
            return httpx.Response(200, content=b"MP4")
        if req.method == "GET":
            return httpx.Response(200, json={"state": "ACTIVE"})
        body = json.loads(req.content)
        kind = body["response_format"]["type"]
        part = {"type": "image", "data": base64.b64encode(b"\xff\xd8\xffjpg").decode()} if kind == "image" else {
            "type": "video", "uri": "https://g.test/v1beta/files/abc:download?alt=media"}  # fmt: skip
        return httpx.Response(200, json={"steps": [{"type": "thought", "content": []}, {"type": "model_output", "content": [part]}]})

    base = "https://g.test/v1beta/openai"
    pic = await providers.GoogleImages("g", base, transport=_net(answer)).generate(providers.ImageRequest("fox", "1024x1536", "high"))
    assert pic.content_type == "image/jpeg" and str(seen[0].url) == "https://g.test/v1beta/interactions"
    assert json.loads(seen[0].content)["response_format"] == {"type": "image", "mime_type": "image/jpeg", "aspect_ratio": "2:3", "image_size": "2K"}
    clip = await providers.GoogleVideo("g", base, transport=_net(answer)).generate(providers.clean_video("waves", 8, "portrait"))
    assert clip.data == b"MP4" and clip.cost_usd == 0.56
    assert json.loads(seen[1].content)["response_format"] == {"type": "video", "aspect_ratio": "9:16", "resolution": "720p", "duration": "8s", "delivery": "uri"}


async def test_google_never_sends_the_key_elsewhere(listed):
    part = {"type": "video", "uri": "https://evil.test/v1beta/files/abc:download"}
    p = providers.GoogleVideo("g", "https://g.test/v1beta/openai", transport=_net(lambda r: httpx.Response(200, json={"steps": [{"type": "model_output", "content": [part]}]})))
    with pytest.raises(providers.MediaError):
        await p.generate(providers.clean_video("waves"))


async def test_xai_image_and_video(listed):
    seen = []

    def answer(req):
        seen.append(req)
        if req.url.host == "files.test":
            assert "authorization" not in req.headers  # the link is public; the key stays home
            return httpx.Response(200, content=b"MP4")
        if req.url.path.endswith("/images/generations"):
            return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]})
        if req.method == "POST":
            return httpx.Response(200, json={"request_id": "r-1"})
        return httpx.Response(200, json={"status": "done", "video": {"url": "https://files.test/v.mp4"}})

    assert (await providers.XaiImages("x", "https://x.test/v1", transport=_net(answer)).generate(providers.ImageRequest("fox"))).cost_usd == 0.04
    assert json.loads(seen[0].content)["aspect_ratio"] == "1:1"
    clip = await providers.XaiVideo("x", "https://x.test/v1", transport=_net(answer)).generate(providers.clean_video("waves", 5))
    assert clip.data == b"MP4" and clip.model == "grok-imagine-video-1.5-lite" and clip.cost_usd == 0.1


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


@pytest.fixture
def world(monkeypatch, listed):
    keys = {}

    async def of_user(db, user_id):
        return keys.get(user_id, [])

    monkeypatch.setattr("app.model_keys.service._keys", of_user)
    monkeypatch.setattr("app.security.decrypt", lambda enc: enc)
    s = sources.get_settings()
    monkeypatch.setattr(s, "openai_api_key", "sk-lumio")
    monkeypatch.setattr(s, "image_api_key", "")
    monkeypatch.setattr(s, "image_base_url", "")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://proxy.test/v1")

    def key(ident, provider, base="", status="ok"):
        return SimpleNamespace(id=ident, provider=provider, base_url=base, status=status, key_enc=f"secret-{ident}", label=ident)

    return SimpleNamespace(keys=keys, key=key, settings=s)


class _Db:
    async def commit(self):
        pass


async def test_keys_are_tried_in_order_and_stay_with_their_owner_and_service(world):
    me, other = SimpleNamespace(id="me", assistant_prefs={}), SimpleNamespace(id="other", assistant_prefs={})
    world.keys["me"] = [world.key("x1", "xai"), world.key("o1", "openai"), world.key("o2", "openai", status="failed"), world.key("a1", "anthropic")]
    world.keys["other"] = [world.key("g1", "google")]
    found = await sources.find(_Db(), me, "image")
    assert [(f.id, f.key, f.base_url) for f in found] == [
        ("o1", "secret-o1", "https://api.openai.com/v1"), ("x1", "secret-x1", "https://api.x.ai/v1"), ("lumio", "sk-lumio", "https://proxy.test/v1")]  # fmt: skip
    assert [f.id for f in await sources.find(_Db(), me, "video")] == ["x1"]
    assert "secret" not in repr(found)
    with pytest.raises(ValueError):
        await sources.choose(_Db(), other, "image", "x1")  # someone else's key


async def test_the_users_choice_comes_first(world, listed):
    listed[:] = ["grok-imagine-image", "grok-imagine-image-2.0"]
    me = SimpleNamespace(id="me", assistant_prefs={"style": "brief"})
    world.keys["me"] = [world.key("o1", "openai"), world.key("x1", "xai")]
    with pytest.raises(ValueError):
        await sources.choose(_Db(), me, "image", "x1", "gpt-image-2")
    await sources.choose(_Db(), me, "image", "x1", "grok-imagine-image")
    first = (await sources.find(_Db(), me, "image"))[0]
    assert (first.id, first.model) == ("x1", "grok-imagine-image") and me.assistant_prefs["style"] == "brief"
    await sources.choose(_Db(), me, "image", "lumio")
    assert [f.id for f in await sources.find(_Db(), me, "image")] == ["lumio"]
    await sources.choose(_Db(), me, "image", "")
    shown = await sources.options(_Db(), me, "image")
    assert shown["choice"] == {"key": "", "model": ""} and "secret" not in json.dumps(shown)


def test_lumio_image_key_and_address_can_be_set_apart(world, monkeypatch):
    monkeypatch.setattr(world.settings, "image_api_key", "sk-img")
    monkeypatch.setattr(world.settings, "image_base_url", "https://api.openai.com/v1")
    assert (sources.lumio().key, sources.lumio().base_url) == ("sk-img", "https://api.openai.com/v1")
