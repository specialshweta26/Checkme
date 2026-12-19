"""The generate_image / generate_video agent tools (docs/MEDIA.md).

One call: pick the key (the user's own OpenAI key from the Models page, else Lumio's), price the request, refuse when
the agent is over its budget, ask the user with an approval card when the price is above ``MEDIA_APPROVAL_USD``,
generate, save the image as an attachment of this chat (shown inline), and meter the cost against the agent.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from app.config import get_settings
from app.media import providers

log = logging.getLogger(__name__)

SLUG = "media"
IMAGE_TOOL = "generate_image"
# Usage kinds (app/agent/meter.py): units are dollars. Both count toward the agent's budget; only the first is Lumio's
# own spend and counts toward the user's daily cap.
PLATFORM_KIND = "media:usd"
OWN_KIND = "media:usd:own"
OPENAI_URL = "https://api.openai.com/v1"


async def image_key(db: Any, user_id: Any) -> tuple[str, str, str]:
    """(api_key, base_url, source): the user's own working OpenAI key if they saved one, else Lumio's."""
    if db is not None and user_id is not None:
        try:
            from sqlalchemy import select

            from app.models import ModelKey
            from app.security import decrypt

            q = select(ModelKey).where(ModelKey.user_id == user_id, ModelKey.provider == "openai").order_by(ModelKey.created_at.desc())
            for row in (await db.execute(q)).scalars():
                if row.status == "failed":
                    continue
                secret = decrypt(row.key_enc)
                if secret:
                    # Pinned to OpenAI's own address: an OPENAI_BASE_URL meant for Lumio's key must not get the user's.
                    return secret, row.base_url or OPENAI_URL, "user"
        except Exception as exc:  # noqa: BLE001 - fall back to Lumio's key
            log.warning("own image key not read: %s", type(exc).__name__)
    return platform_key()


def platform_key() -> tuple[str, str, str]:
    s = get_settings()
    return s.image_api_key or s.openai_api_key or "", s.image_base_url or "", "platform"


def _file_name(prompt: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", prompt.lower())[:6]
    return ("-".join(words) or "image")[:60] + ".png"


def meter(cost: float, source: str) -> None:
    from app.agent import meter as usage_meter

    usage_meter.count(OWN_KIND if source == "user" else PLATFORM_KIND, round(float(cost), 4))


async def _over_budget(ctx: Any) -> str:
    agent, db = getattr(ctx, "agent", None), getattr(ctx, "db", None)
    if agent is None or db is None or not getattr(agent, "limits", None):
        return ""
    try:
        from app.budgets import service as budgets

        st = await budgets.status(db, agent, fresh=True)
        return budgets.over_text(agent, st) if st.get("over") else ""
    except Exception:  # noqa: BLE001 - a budget read failure doesn't block
        return ""


async def _approved(ctx: Any, args: dict, title: str, preview: dict) -> dict | None:
    """None when the call may go ahead; otherwise the awaiting-approval result (and a card in ctx.pending)."""
    from app.agent import approval
    from app.agent.confirm import sign_confirm

    found = approval.find_approval(getattr(ctx, "confirmations", None) or [], SLUG, IMAGE_TOOL, args)
    if found is not None:
        approval.consume(ctx.confirmations, found)
        return None
    if getattr(ctx, "auto_confirm", False) and not getattr(ctx, "untrusted_seen", False):
        return None  # an unattended run the user set up approves its own spend until third-party content arrives
    from app.agent.deep import JOB_CONFIRM_TTL

    ttl = JOB_CONFIRM_TTL if (getattr(ctx, "job", None) is not None or getattr(ctx, "auto_confirm", False)) else 600
    ctx.pending.append({
        "needs_confirm": True,
        "token": sign_confirm("tool", {"slug": SLUG, "tool": IMAGE_TOOL, "args": args}, ttl=ttl),
        "title": title[:200],
        "preview": preview,
    })  # fmt: skip
    return {"status": "awaiting_user_confirmation", "preview": preview,
            "note": "The user must approve this cost on the card; don't call again until they do."}  # fmt: skip


async def generate_image(ctx: Any, prompt: str, size: str = "1024x1024", quality: str = "medium", *, provider: Any = None) -> dict:
    try:
        req = providers.clean_request(prompt, size, quality)
    except providers.MediaError as exc:
        return {"error": str(exc)}
    user = getattr(ctx, "user", None)
    source = "test"
    if provider is None:
        api_key, base_url, source = await image_key(getattr(ctx, "db", None), getattr(user, "id", None))
        provider = providers.image_provider(api_key, get_settings().image_model, base_url)
        if provider is None:
            return {"error": "Image generation isn't set up: add an OpenAI key on the Models page."}
    over = await _over_budget(ctx)
    if over:
        return {"error": over, "status": "over_budget"}
    cost = provider.estimate(req)
    threshold = float(get_settings().media_approval_usd or 0)
    if cost > threshold:
        args = {"prompt": req.prompt, "size": req.size, "quality": req.quality}
        who = "your OpenAI key" if source == "user" else "Lumio"
        preview = {"image": req.prompt[:300], "size": req.size, "quality": req.quality, "cost": f"about ${cost:.2f}", "paid by": who}
        waiting = await _approved(ctx, args, f"Generate an image (about ${cost:.2f})", preview)
        if waiting is not None:
            return waiting
    fell_back, own_reasons = "", []
    try:
        try:
            result = await provider.generate(req)
        except providers.MediaError as exc:
            lumio_key, lumio_url, _ = platform_key()
            if source != "user" or not exc.reasons or not lumio_key:
                raise
            # The user's own key can't make images (no image model on its project): Lumio's key pays instead.
            own_reasons = [f"your key: {r}" for r in exc.reasons]
            fell_back = "; ".join(exc.reasons)[:300]
            source = "platform"
            result = await providers.image_provider(lumio_key, get_settings().image_model, lumio_url).generate(req)
    except providers.MediaError as exc:
        out = {"error": f"Image generation failed: {exc}"}
        reasons = own_reasons + ([f"Lumio's key: {r}" for r in exc.reasons] if own_reasons else list(exc.reasons))
        if reasons:
            out["reasons"] = reasons  # each model's refusal, word for word: show these to the user
        if exc.hint:
            out["fix"] = exc.hint
            out["note"] = "Tell the user the fix in plain words."
        return out
    meter(result.cost_usd, source)
    from app.agent.attachments import store_blob
    from connector_core import BinaryResult

    name = _file_name(req.prompt)
    card = await store_blob(user.id, BinaryResult(filename=name, content_type=result.content_type, data=result.data))
    card["generated"] = {"prompt": req.prompt, "model": result.model, "cost_usd": result.cost_usd}
    ctx.attachments.append(card)
    out = {"ok": True, "filename": name, "attached": True, "model": result.model, "size": req.size, "quality": req.quality,
           "cost_usd": round(result.cost_usd, 4), "paid_by": "user's own key" if source == "user" else "Lumio",
           "note": "The image is attached to this chat and shown inline; don't paste its link."}  # fmt: skip
    if fell_back:
        out["note"] += " The user's own OpenAI key can't make images (" + fell_back + "), so Lumio's key was used; say so."
    if result.revised_prompt:
        out["revised_prompt"] = result.revised_prompt[:500]
    return out


async def generate_video(ctx: Any, prompt: str = "", seconds: int = 5) -> dict:
    if providers.video_provider() is None:
        return {"error": "Video generation is not configured: no video provider has been chosen yet. Offer an image "
                         "instead (generate_image).", "prompt": str(prompt or "")[:200]}  # fmt: skip
    return {"error": "Video generation is not configured."}
