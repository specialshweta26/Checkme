"""Services that make images and videos (docs/MEDIA.md "Services").

A provider takes one request and returns the file's bytes plus what it cost. Adding a service means a class with
``estimate`` and ``generate``, its row in ``IMAGE`` or ``VIDEO``, and its models in ``media/models.py``: the tools,
approval, metering, attachments and the settings page don't change.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

import httpx

from app.media import models

log = logging.getLogger(__name__)

SIZES = ("1024x1024", "1024x1536", "1536x1024")
QUALITIES = ("low", "medium", "high")
_SIZE_ALIASES = {"1024x1792": "1024x1536", "1792x1024": "1536x1024", "square": "1024x1024", "portrait": "1024x1536",
                 "landscape": "1536x1024"}  # fmt: skip
_QUALITY_ALIASES = {"standard": "medium", "hd": "high", "auto": "medium", "xhigh": "high", "max": "high"}
_ASPECT = {"1024x1024": "1:1", "1024x1536": "2:3", "1536x1024": "3:2"}

# USD per image, list prices of December 2026 (docs/MEDIA.md "Cost"): model prefix, quality, square / not square.
IMAGE_PRICES: dict[str, dict[str, tuple[float, float]]] = {
    "gpt-image-2.6": {"low": (0.025, 0.02), "medium": (0.044, 0.034), "high": (0.053, 0.042)},
    "gpt-image-2.5": {"low": (0.006, 0.005), "medium": (0.014, 0.011), "high": (0.053, 0.042)},
    "gpt-image": {"low": (0.006, 0.005), "medium": (0.053, 0.042), "high": (0.211, 0.165)},
    "gemini": {"low": (0.034, 0.034), "medium": (0.034, 0.034), "high": (0.051, 0.051)},
    "grok-imagine-image-2": {"low": (0.04, 0.04), "medium": (0.04, 0.04), "high": (0.04, 0.04)},
    "grok-imagine-image": {"low": (0.02, 0.02), "medium": (0.02, 0.02), "high": (0.02, 0.02)},
}
# USD per second at 720p.
VIDEO_PRICES = {"gemini-omni": 0.07, "grok-imagine-video-1.5-lite": 0.02, "grok-imagine-video-1.5": 0.08, "grok-imagine-video": 0.05}
VIDEO_SECONDS = (3, 15)
VIDEO_WAIT_S = 600
_UNAVAILABLE = re.compile(r"model.*(not found|does not exist|not available|must be verified|access|deprecated|retired|shut ?down|no longer)|"
                          r"organization must be verified|invalid model|unknown model|not supported for", re.I | re.S)  # fmt: skip
_REFUSED = re.compile(r"content.?policy|safety|moderation|prohibited", re.I)


class MediaError(RuntimeError):
    """A provider refused or failed; the message is safe to show. ``reasons`` lists each model's refusal when the key
    can't use any; ``refused`` means the prompt itself was turned down, so another key wouldn't help."""

    def __init__(self, message: str, reasons: list[str] | None = None, hint: str = "", refused: bool = False):
        super().__init__(message)
        self.reasons, self.hint, self.refused = list(reasons or []), hint, refused


def refusal_hint(reasons: list[str], service: str = "OpenAI") -> str:
    """What the user can do about the usual refusals."""
    text = " ".join(reasons).lower()
    if "verif" in text:
        return ("OpenAI's image models need a verified organization: verify it at platform.openai.com → Settings → "
                "Organization → General, or add a Google Gemini or xAI key in Models and keys.")  # fmt: skip
    if any(w in text for w in ("billing", "quota", "insufficient", "credit")):
        return f"The {service} account is out of credit or over its limit: check its billing page."
    if any(w in text for w in ("does not exist", "not found", "access", "permission")):
        return f"This {service} key can't use any such model. Allow it in the key's settings at {service}, or add another key in Models and keys."
    if "api key" in text or "unauthorized" in text or "authentication" in text:
        return f"{service} refused the key. Check it in Models and keys."
    return ""


@dataclass(frozen=True)
class ImageRequest:
    prompt: str
    size: str = "1024x1024"
    quality: str = "medium"


@dataclass(frozen=True)
class VideoRequest:
    prompt: str
    seconds: int = 6
    shape: str = "landscape"

    @property
    def aspect(self) -> str:
        return "9:16" if self.shape == "portrait" else "16:9"


@dataclass(frozen=True)
class MediaResult:
    data: bytes
    content_type: str
    model: str
    cost_usd: float
    revised_prompt: str = ""


def _prompt(prompt: str) -> str:
    text = " ".join(str(prompt or "").split())
    if not text:
        raise MediaError("prompt is required")
    return text[:4000]


def clean_request(prompt: str, size: str = "", quality: str = "") -> ImageRequest:
    text = _prompt(prompt)
    s = str(size or "").strip().lower()
    s = _SIZE_ALIASES.get(s, s)
    q = str(quality or "").strip().lower()
    q = _QUALITY_ALIASES.get(q, q)
    return ImageRequest(prompt=text, size=s if s in SIZES else SIZES[0], quality=q if q in QUALITIES else "medium")


def clean_video(prompt: str, seconds: Any = 6, shape: str = "") -> VideoRequest:
    try:
        n = int(float(seconds or 6))
    except (TypeError, ValueError):
        n = 6
    low, high = VIDEO_SECONDS
    return VideoRequest(_prompt(prompt), max(low, min(high, n)), "portrait" if str(shape or "").strip().lower() == "portrait" else "landscape")


def image_price(model: str, req: ImageRequest) -> float:
    """List price of one image; an unknown model is priced like the most expensive known one, so approval errs safe."""
    hits = [k for k in IMAGE_PRICES if (model or "").lower().startswith(k)]
    square, other = IMAGE_PRICES[max(hits, key=len) if hits else "gpt-image"][req.quality]
    return square if req.size == "1024x1024" else other


def video_price(model: str, req: VideoRequest) -> float:
    hits = [k for k in VIDEO_PRICES if (model or "").lower().startswith(k)]
    return round(req.seconds * (VIDEO_PRICES[max(hits, key=len)] if hits else max(VIDEO_PRICES.values())), 4)


def _safe(text: str) -> str:
    text = re.sub(r"(sk-|xai-|AIza)[A-Za-z0-9_-]{6,}", r"\1…", text or "")  # never echo a key
    return " ".join(text.split())[:300]


class _Service:
    """One key at one service. ``models`` finds what the key can use once; ``generate`` tries them in order."""

    provider = name = kind = ""

    def __init__(self, key: str, base_url: str, model: str = "", transport: Any = None):
        self.key, self.base, self.chosen, self._transport = key, base_url.rstrip("/"), model, transport
        self._models: list[str] | None = None

    async def models(self) -> list[str]:
        if self._models is None:
            self._models = await models.pick(self.provider, self.kind, self.base, self.key, self.chosen)
        return self._models

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.key}"}

    async def _send(self, method: str, url: str, *, own: bool = True, timeout: float = 240, **kw: Any) -> httpx.Response:
        """``own``: the service's own address, so the key goes along. A link to a finished file gets no key."""
        try:
            async with httpx.AsyncClient(timeout=timeout, transport=self._transport, follow_redirects=True) as http:
                resp = await http.request(method, url, headers=self._headers() if own else {}, **kw)
        except httpx.HTTPError as exc:
            raise MediaError(f"{self.name} didn't answer in time. Try again.") from exc
        if resp.status_code >= 400:
            try:
                body = resp.json()
                body = body[0] if isinstance(body, list) and body else body
                err = body.get("error") if isinstance(body, dict) else ""
                said = str((err.get("message") if isinstance(err, dict) else err) or body.get("message") or "")
            except Exception:  # noqa: BLE001
                said = ""
            said = _safe(said) or f"{self.name} answered {resp.status_code}"
            if _REFUSED.search(said):
                raise MediaError(f"{self.name} refused this prompt under its content policy.", refused=True)
            if resp.status_code in (403, 404) or _UNAVAILABLE.search(said):
                raise _Unavailable(said)
            raise MediaError(said, hint=refusal_hint([said], self.name))
        return resp

    async def _make(self, model: str, req: Any, tell: Callable[[str], Awaitable[None]] | None) -> tuple[bytes, str, str]:
        raise NotImplementedError

    def price(self, model: str, req: Any) -> float:
        return image_price(model, req) if self.kind == "image" else video_price(model, req)

    async def estimate(self, req: Any) -> float:
        found = await self.models()
        return self.price(found[0] if found else "", req)

    async def generate(self, req: Any, tell: Callable[[str], Awaitable[None]] | None = None) -> MediaResult:
        tried: list[str] = []
        for model in await self.models():
            try:
                data, kind, revised = await self._make(model, req, tell)
            except _Unavailable as exc:
                tried.append(f"{model}: {str(exc)[:160]}")
                log.info("media model %s unavailable", model)
                continue
            if not data:
                raise MediaError(f"{self.name} returned no {self.kind}.")
            return MediaResult(data, kind, model, self.price(model, req), revised)
        raise MediaError(f"This {self.name} key can't make {self.kind}s.", tried, refusal_hint(tried, self.name))


class _Unavailable(Exception):
    """This key can't use this model; the next one may work."""


def _picture_type(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    return "image/webp" if data[:4] == b"RIFF" else "image/png"


class OpenAIImages(_Service):
    provider, name, kind = "openai", "OpenAI", "image"

    def _body(self, model: str, req: ImageRequest) -> dict:
        return {"model": model, "prompt": req.prompt, "n": 1, "size": req.size, "quality": req.quality}

    async def _make(self, model, req, tell):
        resp = await self._send("POST", f"{self.base}/images/generations", json=self._body(model, req))
        row = (resp.json().get("data") or [{}])[0]
        data = base64.b64decode(row["b64_json"]) if row.get("b64_json") else b""
        if not data and row.get("url"):
            data = (await self._send("GET", row["url"], own=False)).content
        return data, _picture_type(data), str(row.get("revised_prompt") or "")


class XaiImages(OpenAIImages):
    provider, name = "xai", "xAI"

    def _body(self, model, req):
        return {"model": model, "prompt": req.prompt, "n": 1, "aspect_ratio": _ASPECT[req.size], "response_format": "b64_json"}


class _Google(_Service):
    provider, name = "google", "Google Gemini"

    def _headers(self):
        return {"x-goog-api-key": self.key}

    @property
    def native(self) -> str:
        return self.base.removesuffix("/openai")

    async def _interact(self, model: str, prompt: str, wanted: dict) -> dict:
        resp = await self._send("POST", f"{self.native}/interactions", timeout=VIDEO_WAIT_S,
                                json={"model": model, "input": [{"type": "text", "text": prompt}], "response_format": wanted})  # fmt: skip
        parts = [p for s in resp.json().get("steps") or [] if s.get("type") == "model_output" for p in s.get("content") or []]
        found = [p for p in parts if p.get("type") == wanted["type"]]
        if not found:
            said = _safe(" ".join(str(p.get("text") or "") for p in parts))
            raise MediaError(f"Google Gemini made no {wanted['type']}." + (f" It said: {said}" if said else ""), refused=bool(said))
        return found[-1]


class GoogleImages(_Google):
    kind = "image"

    async def _make(self, model, req, tell):
        part = await self._interact(model, req.prompt, {"type": "image", "mime_type": "image/jpeg", "aspect_ratio": _ASPECT[req.size],
                                                        "image_size": "2K" if req.quality == "high" else "1K"})  # fmt: skip
        data = base64.b64decode(part.get("data") or "")
        return data, _picture_type(data), ""


class GoogleVideo(_Google):
    kind = "video"

    async def _make(self, model, req, tell):
        work = asyncio.ensure_future(self._interact(model, req.prompt, {"type": "video", "aspect_ratio": req.aspect, "resolution": "720p",
                                                                        "duration": f"{req.seconds}s", "delivery": "uri"}))  # fmt: skip
        part = await _waiting(work, tell)
        if part.get("data"):
            return base64.b64decode(part["data"]), "video/mp4", ""
        link = str(part.get("uri") or "")
        if not link.startswith(self.native.split("/v1")[0] + "/"):  # the key goes to Google's own address only
            raise MediaError("Google Gemini returned no video.")
        state = link.split(":download")[0]
        for _ in range(60):
            row = (await self._send("GET", state)).json()
            if row.get("state") != "PROCESSING":
                break
            await asyncio.sleep(3)
        return (await self._send("GET", link)).content, "video/mp4", ""


class XaiVideo(_Service):
    provider, name, kind = "xai", "xAI", "video"

    async def _make(self, model, req, tell):
        started = await self._send("POST", f"{self.base}/videos/generations", json={
            "model": model, "prompt": req.prompt, "duration": req.seconds, "aspect_ratio": req.aspect, "resolution": "720p"})  # fmt: skip
        ident = str(started.json().get("request_id") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", ident):
            raise MediaError("xAI didn't start the video. Try again.")

        async def finished() -> str:
            end = time.monotonic() + VIDEO_WAIT_S
            while time.monotonic() < end:
                row = (await self._send("GET", f"{self.base}/videos/{ident}")).json()
                if row.get("status") == "done":
                    video = row.get("video") or {}
                    if video.get("respect_moderation") is False:
                        raise MediaError("xAI refused this prompt under its content policy.", refused=True)
                    return str(video.get("url") or "")
                if row.get("status") == "failed":
                    err = row.get("error")
                    said = _safe(str(err.get("message") if isinstance(err, dict) else err or ""))
                    raise MediaError(f"xAI couldn't make the video. {said}".strip(), refused=bool(_REFUSED.search(said)))
                await asyncio.sleep(5)
            raise MediaError("The video took too long. Try a shorter one.")

        link = await _waiting(asyncio.ensure_future(finished()), tell)
        return (await self._send("GET", link, own=False)).content if link else b"", "video/mp4", ""


async def _waiting(work: asyncio.Future, tell: Callable[[str], Awaitable[None]] | None) -> Any:
    """The result of ``work``, saying every few seconds that it is still going. Stopping the reply stops the work."""
    began = time.monotonic()
    try:
        while True:
            done, _ = await asyncio.wait({work}, timeout=10)
            if done:
                return work.result()
            if tell is not None:
                await tell(f"Making the video ({int(time.monotonic() - began)}s so far, usually one to four minutes)")
    finally:
        if not work.done():
            work.cancel()


IMAGE: dict[str, type[_Service]] = {"openai": OpenAIImages, "google": GoogleImages, "xai": XaiImages}
VIDEO: dict[str, type[_Service]] = {"google": GoogleVideo, "xai": XaiVideo}
KINDS = {"image": IMAGE, "video": VIDEO}
