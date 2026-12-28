"""Whose key makes an image or a video for one user (docs/MEDIA.md "Whose key").

The user's choice on the Models page comes first (``users.assistant_prefs["media"]``), then their other keys that can do
it, then Lumio's own key (images only). A key only ever serves the user who saved it.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

from app.config import get_settings
from app.media import models, providers

LUMIO = "lumio"


@dataclass(frozen=True)
class Source:
    id: str  # "lumio" or the saved key's id
    provider: str
    base_url: str
    label: str
    key: str = field(repr=False, default="")
    model: str = ""

    @property
    def own(self) -> bool:
        return self.id != LUMIO

    def service(self, kind: str) -> Any:
        return providers.KINDS[kind][self.provider](self.key, self.base_url, self.model)


def lumio() -> Source | None:
    s = get_settings()
    key = s.image_api_key or s.openai_api_key or ""
    base = s.image_base_url or os.environ.get("OPENAI_BASE_URL", "") or "https://api.openai.com/v1"
    return Source(LUMIO, "openai", base, "Lumio", key, s.image_model or "") if key else None


def chosen(user: Any, kind: str) -> dict:
    row = ((getattr(user, "assistant_prefs", None) or {}).get("media") or {}).get(kind)
    return row if isinstance(row, dict) else {}


async def own(db: Any, user: Any, kind: str) -> list[Source]:
    from app.model_keys import service as keys
    from app.model_keys.providers import PROVIDERS
    from app.security import decrypt

    if db is None or getattr(user, "id", None) is None:
        return []
    out = []
    for row in reversed(await keys._keys(db, user.id)):
        secret = decrypt(row.key_enc) if row.provider in providers.KINDS[kind] and row.status != "failed" else ""
        if secret:
            # The service's own address (or the one saved with the key): never the proxy meant for Lumio's key.
            p = PROVIDERS[row.provider]
            out.append(Source(str(row.id), row.provider, row.base_url or p.base_url, row.label or p.name, secret))
    order = list(providers.KINDS[kind])
    return sorted(out, key=lambda s: order.index(s.provider))


async def find(db: Any, user: Any, kind: str) -> list[Source]:
    """The keys to try, in order."""
    from dataclasses import replace

    pick, mine = chosen(user, kind), await own(db, user, kind)
    platform = lumio() if kind == "image" else None
    if pick.get("key") == LUMIO and platform:
        return [platform]
    first = [replace(s, model=str(pick.get("model") or "")) for s in mine if s.id == pick.get("key")]
    return [*first, *(s for s in mine if s.id != pick.get("key")), *([platform] if platform else [])]


async def options(db: Any, user: Any, kind: str) -> dict:
    """What the Models page shows for this kind: the keys that can do it, their models, and what is used now."""
    rows = await own(db, user, kind)
    platform = lumio() if kind == "image" else None
    out = []
    for s in [*rows, *([platform] if platform else [])]:
        found = models.rank(s.provider, kind, await models.listed(s.base_url, s.key))
        out.append({"id": s.id, "name": s.label, "provider": s.provider, "models": found if s.own else [],
                    "model": s.model or next(iter(found or models.DEFAULTS[(s.provider, kind)]), "")})  # fmt: skip
    pick = chosen(user, kind)
    if pick.get("key") not in {r["id"] for r in out}:
        pick = {}
    return {"choice": {"key": pick.get("key", ""), "model": pick.get("model", "")}, "sources": out, "providers": list(providers.KINDS[kind])}


async def choose(db: Any, user: Any, kind: str, key: str, model: str = "") -> None:
    if kind not in providers.KINDS:
        raise ValueError("Pick images or video.")
    have = {r["id"]: r for r in (await options(db, user, kind))["sources"]}
    if key and key not in have:
        raise ValueError("That key isn't saved any more, or can't do this.")
    if model and model not in have.get(key, {}).get("models", []):
        raise ValueError("That key can't use this model. Pick one from its list.")
    prefs = dict(user.assistant_prefs or {})
    saved = {k: v for k, v in (prefs.get("media") or {}).items() if k != kind}
    if key:
        saved[kind] = {"key": key, "model": model}
    user.assistant_prefs = {**prefs, "media": saved}
    await db.commit()
