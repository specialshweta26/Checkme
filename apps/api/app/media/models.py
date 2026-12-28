"""Which of a key's models make images, videos or speech (docs/MEDIA.md "Models").

Providers retire these models often (every image model Lumio had named was shut down during 2026), so nothing depends on
one name: the key's own model list is read, its newest model of the right family is used, and ``DEFAULTS`` only fill in
when the list can't be read. A new version in a known family is picked up without a change here.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time

import httpx

log = logging.getLogger(__name__)
TTL_S = 3600
# (provider, kind) -> the names of its model families, best first; then the variant to prefer within one version.
FAMILIES: dict[tuple[str, str], tuple[tuple[str, ...], str]] = {
    ("openai", "image"): (("gpt-image-",), "flare"),
    ("google", "image"): (("nano-banana", "-image"), "flash"),
    ("google", "video"): (("gemini-omni",), "flash"),
    ("xai", "image"): (("grok-imagine-image",), ""),
    ("xai", "video"): (("grok-imagine-video",), "lite"),
    ("openai", "tts"): (("-tts",), "mini"),
    ("openai", "realtime"): (("gpt-realtime",), "mini"),
    ("google", "tts"): (("-tts",), "lite"),
}
DEFAULTS: dict[tuple[str, str], tuple[str, ...]] = {
    ("openai", "image"): ("gpt-image-2.6-flare", "gpt-image-2.5-flare", "gpt-image-2"),
    ("google", "image"): ("gemini-nano-banana-3", "gemini-nano-banana-2.1"),
    ("google", "video"): ("gemini-omni-1.2-flash",),
    ("xai", "image"): ("grok-imagine-image-2.0", "grok-imagine-image"),
    ("xai", "video"): ("grok-imagine-video-1.5-lite", "grok-imagine-video-1.5"),
    ("openai", "tts"): (),  # OpenAI's last ones shut down on 6 January 2027; the realtime model speaks after that
    ("openai", "realtime"): ("gpt-realtime-2.1-mini",),
    ("google", "tts"): ("gemini-3.8-flash-lite-tts", "gemini-3.8-flash-tts"),
}
_SNAPSHOT = re.compile(r"-\d{4}-\d{2}-\d{2}$|-\d{2}-\d{4}$")
_VERSION = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)(?![\d.])")
_OTHER_USE = re.compile(r"translat|transcri|whisper")
_cache: dict[str, tuple[float, list[str]]] = {}


async def listed(base_url: str, key: str) -> list[str]:
    """Every model id this key can use, or [] when the list can't be read. Kept for an hour."""
    slot = hashlib.sha256(f"{base_url}\n{key}".encode()).hexdigest()
    hit = _cache.get(slot)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    try:
        async with httpx.AsyncClient(timeout=12) as http:
            resp = await http.get(f"{base_url.rstrip('/')}/models", headers={"Authorization": f"Bearer {key}"})
            resp.raise_for_status()
            rows = resp.json().get("data") or []
        ids = [str(r.get("id") or "").removeprefix("models/") for r in rows if isinstance(r, dict)]
    except Exception as exc:  # noqa: BLE001 - the defaults are tried instead
        log.info("media: model list not read: %s", type(exc).__name__)
        return []
    if len(_cache) > 500:
        _cache.clear()
    _cache[slot] = (time.monotonic() + TTL_S, ids)
    return ids


def rank(provider: str, kind: str, ids: list[str]) -> list[str]:
    """The ids of this kind, newest first. Dated snapshots of a model that is listed itself are left out."""
    families, prefer = FAMILIES[(provider, kind)]
    found = []
    for i in dict.fromkeys(ids):
        family = next((n for n, name in enumerate(families) if name in i), None)
        if family is None or _OTHER_USE.search(i) or (_SNAPSHOT.search(i) and _SNAPSHOT.sub("", i) in ids):
            continue
        version = _VERSION.search(_SNAPSHOT.sub("", i))
        found.append((family, "preview" in i, -float(version.group(1)) if version else 0.0, bool(prefer) and prefer not in i, len(i), i))
    return [row[-1] for row in sorted(found)]


async def pick(provider: str, kind: str, base_url: str, key: str, chosen: str = "") -> list[str]:
    """What to try, in order: the chosen model, then the key's newest ones."""
    found = rank(provider, kind, await listed(base_url, key)) or list(DEFAULTS[(provider, kind)])
    return list(dict.fromkeys([m for m in [chosen.strip(), *found[:4]] if m]))
