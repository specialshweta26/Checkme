"""Media providers (docs/MEDIA.md "Providers").

A provider takes one request and returns the file's bytes plus what it cost. ``ImageProvider`` and ``VideoProvider``
are the contract; OpenAI Images is the one image provider today and no video provider is chosen yet. Adding one means
a class with ``estimate`` and ``generate`` and a line in ``image_provider`` / ``video_provider``: the tools, approval,
metering and attachments don't change.
"""

from __future__ import annotations

import base64
import logging
import re
from dataclasses import dataclass
from typing import Any, Protocol

log = logging.getLogger(__name__)

SIZES = ("1024x1024", "1024x1536", "1536x1024")
QUALITIES = ("low", "medium", "high")
# Older names the tools used to accept (DALL-E 3 sizes) map to the nearest current one.
_SIZE_ALIASES = {"1024x1792": "1024x1536", "1792x1024": "1536x1024", "square": "1024x1024", "portrait": "1024x1536",
                 "landscape": "1536x1024"}  # fmt: skip
_QUALITY_ALIASES = {"standard": "medium", "hd": "high", "auto": "medium"}

# USD per image, list prices (docs/MEDIA.md "Cost"). Keyed by model prefix, then quality, then square / not square.
IMAGE_PRICES: dict[str, dict[str, tuple[float, float]]] = {
    "gpt-image-1-mini": {"low": (0.005, 0.006), "medium": (0.011, 0.015), "high": (0.036, 0.052)},
    "gpt-image": {"low": (0.011, 0.016), "medium": (0.042, 0.063), "high": (0.167, 0.25)},
    "dall-e-3": {"low": (0.04, 0.08), "medium": (0.04, 0.08), "high": (0.08, 0.12)},
}
_UNAVAILABLE = re.compile(r"model.*(not found|does not exist|not available|must be verified|access)|"
                          r"organization must be verified|invalid model|unknown model", re.I | re.S)  # fmt: skip


class MediaError(RuntimeError):
    """A provider refused or failed; the message is safe to show. ``reasons`` lists each model's refusal."""

    def __init__(self, message: str, reasons: list[str] | None = None, hint: str = ""):
        super().__init__(message)
        self.reasons = list(reasons or [])
        self.hint = hint


def refusal_hint(reasons: list[str]) -> str:
    """What the user can do about the usual refusals."""
    text = " ".join(reasons).lower()
    if "verif" in text:
        return ("GPT Image needs a verified OpenAI organization: verify it at platform.openai.com → Settings → "
                "Organization → General, or add an OpenAI key from a verified organization on the Models page.")  # fmt: skip
    if "billing" in text or "quota" in text or "insufficient" in text:
        return "The OpenAI account is out of credit or over its limit: check billing at platform.openai.com."
    if "does not exist" in text or "not found" in text or "access" in text:
        return "This OpenAI key can't use any image model. Add a key from an account with image access on the Models page."
    return ""


@dataclass(frozen=True)
class ImageRequest:
    prompt: str
    size: str = "1024x1024"
    quality: str = "medium"


@dataclass(frozen=True)
class MediaResult:
    data: bytes
    content_type: str
    model: str
    cost_usd: float
    revised_prompt: str = ""


class ImageProvider(Protocol):
    name: str

    def estimate(self, req: ImageRequest) -> float: ...

    async def generate(self, req: ImageRequest) -> MediaResult: ...


class VideoProvider(Protocol):
    name: str

    def estimate(self, prompt: str, seconds: int) -> float: ...

    async def generate(self, prompt: str, seconds: int) -> MediaResult: ...


def clean_request(prompt: str, size: str = "", quality: str = "") -> ImageRequest:
    text = " ".join(str(prompt or "").split())
    if not text:
        raise MediaError("prompt is required")
    s = str(size or "").strip().lower()
    s = _SIZE_ALIASES.get(s, s)
    q = str(quality or "").strip().lower()
    q = _QUALITY_ALIASES.get(q, q)
    return ImageRequest(prompt=text[:4000], size=s if s in SIZES else SIZES[0], quality=q if q in QUALITIES else "medium")


def image_price(model: str, req: ImageRequest) -> float:
    """List price of one image; an unknown model is priced like the most expensive known one, so approval errs safe."""
    m = (model or "").lower()
    hits = [k for k in IMAGE_PRICES if m.startswith(k)]
    table = IMAGE_PRICES[max(hits, key=len)] if hits else IMAGE_PRICES["gpt-image"]
    square, other = table[req.quality]
    return square if req.size == "1024x1024" else other


def _dalle_size(size: str) -> str:
    return {"1024x1536": "1024x1792", "1536x1024": "1792x1024"}.get(size, "1024x1024")


class OpenAIImages:
    """OpenAI's Images API. Tries the configured model, then the other GPT Image models and DALL-E 3, because which ones
    a key can use depends on the account (GPT Image needs a verified organization; older models get retired)."""

    name = "openai"
    FALLBACKS = ("gpt-image-1.5", "gpt-image-1", "gpt-image-1-mini", "dall-e-3")

    def __init__(self, api_key: str, model: str = "gpt-image-1", base_url: str = "", client: Any = None, fetch: Any = None):
        self.model = model or "gpt-image-1"
        self._key, self._base, self._client, self._fetch = api_key, base_url, client, fetch

    def _sdk(self) -> Any:
        if self._client is None:
            from openai import AsyncOpenAI

            self._client = AsyncOpenAI(api_key=self._key, base_url=self._base or None, timeout=180, max_retries=1)
        return self._client

    def estimate(self, req: ImageRequest) -> float:
        return image_price(self.model, req)

    def models(self) -> list[str]:
        return list(dict.fromkeys([self.model, *self.FALLBACKS]))

    async def _call(self, model: str, req: ImageRequest, b64: bool) -> Any:
        if model.startswith("dall-e"):
            kw: dict[str, Any] = {"size": _dalle_size(req.size), "quality": "hd" if req.quality == "high" else "standard"}
        else:
            kw = {"size": req.size, "quality": req.quality}
        if b64 and model.startswith("dall-e"):
            kw["response_format"] = "b64_json"
        return await self._sdk().images.generate(model=model, prompt=req.prompt, n=1, **kw)

    async def _download(self, url: str) -> bytes:
        if self._fetch is not None:
            return await self._fetch(url)
        from connector_core.http import shared_client

        resp = await shared_client().get(url, timeout=60)
        resp.raise_for_status()
        return resp.content

    async def generate(self, req: ImageRequest) -> MediaResult:
        tried: list[str] = []
        for model in self.models():
            resp, b64 = None, True
            for _ in range(2):
                try:
                    resp = await self._call(model, req, b64)
                    break
                except Exception as exc:  # noqa: BLE001
                    text = str(exc)
                    if b64 and "response_format" in text:
                        b64 = False  # this model only answers with a URL now
                        continue
                    if _UNAVAILABLE.search(text) or "response_format" in text:
                        tried.append(f"{model}: {_safe_error(exc)[:160]}")
                        log.info("image model %s unavailable: %s", model, type(exc).__name__)
                        break
                    raise MediaError(_safe_error(exc)) from None
            if resp is None:
                continue
            row = (getattr(resp, "data", None) or [None])[0]
            data = b""
            if row is not None and getattr(row, "b64_json", None):
                data = base64.b64decode(row.b64_json)
            elif row is not None and getattr(row, "url", None):
                data = await self._download(row.url)
            if not data:
                raise MediaError("The image service returned no image.")
            return MediaResult(data=data, content_type="image/png", model=model, cost_usd=image_price(model, req),
                               revised_prompt=str(getattr(row, "revised_prompt", "") or ""))  # fmt: skip
        raise MediaError("No image model is available to this OpenAI key.", reasons=tried, hint=refusal_hint(tried))


def _safe_error(exc: Exception) -> str:
    text = str(getattr(exc, "message", "") or exc)
    text = re.sub(r"sk-[A-Za-z0-9_-]{6,}", "sk-…", text)  # never echo a key
    if "content_policy" in text or "safety system" in text:
        return "The image service refused this prompt under its content policy."
    return text[:300] or type(exc).__name__


def image_provider(api_key: str, model: str = "", base_url: str = "") -> ImageProvider | None:
    if not api_key:
        return None
    return OpenAIImages(api_key, model=model, base_url=base_url)


def video_provider() -> VideoProvider | None:
    """No video provider is chosen yet (docs/MEDIA.md): the tool says so."""
    return None
