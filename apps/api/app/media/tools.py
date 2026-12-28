"""The generate_image / generate_video agent tools (docs/MEDIA.md).

One call: find the keys that can do it (app/media/sources.py), price the request, refuse when the agent is over its
budget, ask the user with an approval card when the price is above ``MEDIA_APPROVAL_USD``, generate, save the file as an
attachment of this chat (shown inline), and meter the cost against the agent.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from app.config import get_settings
from app.media import providers, sources

log = logging.getLogger(__name__)

SLUG = "media"
TOOLS = {"image": "generate_image", "video": "generate_video"}
# Usage kinds (app/agent/meter.py): units are dollars. Both count toward the agent's budget; only the first is Lumio's
# own spend and counts toward the user's daily cap.
PLATFORM_KIND = "media:usd"
OWN_KIND = "media:usd:own"
SETUP = {
    "image": "Image generation isn't set up. Add an OpenAI, Google Gemini or xAI key in Models and keys (/models#media).",
    "video": "Making videos needs a Google Gemini or xAI key. Add one in Models and keys (/models#media). Offer an image meanwhile.",
}
_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "video/mp4": "mp4"}


def _file_name(prompt: str, content_type: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", prompt.lower())[:6]
    return ("-".join(words) or content_type.split("/")[0])[:60] + "." + _EXT.get(content_type, "bin")


def meter(cost: float, own: bool) -> None:
    from app.agent import meter as usage_meter

    usage_meter.count(OWN_KIND if own else PLATFORM_KIND, round(float(cost), 4))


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


async def _approved(ctx: Any, tool: str, args: dict, title: str, preview: dict) -> dict | None:
    """None when the call may go ahead; otherwise the awaiting-approval result (and a card in ctx.pending)."""
    from app.agent import approval
    from app.agent.confirm import sign_confirm

    found = approval.find_approval(getattr(ctx, "confirmations", None) or [], SLUG, tool, args)
    if found is not None:
        approval.consume(ctx.confirmations, found)
        return None
    if getattr(ctx, "auto_confirm", False) and not getattr(ctx, "untrusted_seen", False):
        return None  # an unattended run the user set up approves its own spend until third-party content arrives
    from app.agent.deep import JOB_CONFIRM_TTL

    ttl = JOB_CONFIRM_TTL if (getattr(ctx, "job", None) is not None or getattr(ctx, "auto_confirm", False)) else 600
    ctx.pending.append({
        "needs_confirm": True,
        "token": sign_confirm("tool", {"slug": SLUG, "tool": tool, "args": args}, ttl=ttl),
        "title": title[:200],
        "preview": preview,
    })  # fmt: skip
    return {"status": "awaiting_user_confirmation", "preview": preview,
            "note": "The user must approve this cost on the card; don't call again until they do."}  # fmt: skip


async def run_confirmed(ctx: Any, tool: str, args: dict) -> dict:
    """An approved request (its approval is in ctx.confirmations, and is used up by the call)."""
    if tool == TOOLS["image"]:
        return await generate_image(ctx, str(args.get("prompt") or ""), str(args.get("size") or ""), str(args.get("quality") or ""))
    if tool == TOOLS["video"]:
        return await generate_video(ctx, str(args.get("prompt") or ""), args.get("seconds") or 6, str(args.get("shape") or ""))
    return {"error": f"Unknown media tool: {tool}"}


async def _generate(ctx: Any, kind: str, req: Any, args: dict, found: list | None) -> dict:
    user, db = getattr(ctx, "user", None), getattr(ctx, "db", None)
    found = await sources.find(db, user, kind) if found is None else found
    if not found:
        return {"error": SETUP[kind], "status": "needs_key"}
    over = await _over_budget(ctx)
    if over:
        return {"error": over, "status": "over_budget"}
    limit = float(get_settings().media_approval_usd or 0)
    service = found[0].service(kind)
    allowed = await service.estimate(req)
    if allowed > limit:
        shown = {"size": req.size, "quality": req.quality} if kind == "image" else {"length": f"{req.seconds} seconds", "shape": req.shape}
        preview = {kind: req.prompt[:300], **shown, "cost": f"about ${allowed:.2f}", "paid by": f"your {service.name} key" if found[0].own else "Lumio"}
        waiting = await _approved(ctx, TOOLS[kind], args, f"Generate {'an image' if kind == 'image' else 'a video'} (about ${allowed:.2f})", preview)
        if waiting is not None:
            return waiting

    progress = getattr(ctx, "progress", None)

    async def tell(text: str) -> None:
        if progress is not None:
            await progress.emit(text, kind="tool", tool=TOOLS[kind])

    failed: list[str] = []
    reasons: list[str] = []
    fix = ""
    result = used = None
    for n, src in enumerate(found):
        if n:
            service = src.service(kind)
            # Lumio pays only when the user's own keys have no such model, and nothing dearer than what was agreed runs.
            if (not src.own and not reasons) or await service.estimate(req) > max(allowed, limit):
                continue
        who = f"your {service.name} key" if src.own else "Lumio's key"
        try:
            result, used = await service.generate(req, tell), src
            break
        except providers.MediaError as exc:
            failed.append(f"{who}: {exc}")
            reasons += [f"{who}: {r}" for r in exc.reasons]
            fix = fix or exc.hint
            if exc.refused:
                break
    if result is None:
        out = {"error": f"{kind.capitalize()} generation failed. " + " ".join(failed)}
        if reasons:
            out["reasons"] = reasons  # each model's refusal, word for word: show these to the user
        if fix:
            out["fix"], out["note"] = fix, "Tell the user the fix in plain words."
        return out
    meter(result.cost_usd, used.own)
    from app.agent.attachments import store_blob
    from connector_core import BinaryResult

    name = _file_name(req.prompt, result.content_type)
    card = await store_blob(user.id, BinaryResult(filename=name, content_type=result.content_type, data=result.data))
    card["generated"] = {"prompt": req.prompt, "model": result.model, "cost_usd": result.cost_usd}
    ctx.attachments.append(card)
    out = {"ok": True, "filename": name, "attached": True, "model": result.model, **{k: v for k, v in args.items() if k != "prompt"},
           "cost_usd": round(result.cost_usd, 4), "paid_by": f"the user's own {service.name} key" if used.own else "Lumio",
           "note": f"The {kind} is attached to this chat and shown inline; don't paste its link."}  # fmt: skip
    if failed:
        out["note"] += f" These didn't work first ({' '.join(failed)[:400]}), so {out['paid_by']} was used; say so in one line."
        if fix:
            out["fix"] = fix
    if result.revised_prompt:
        out["revised_prompt"] = result.revised_prompt[:500]
    return out


async def generate_image(ctx: Any, prompt: str, size: str = "1024x1024", quality: str = "medium", *, found: list | None = None) -> dict:
    try:
        req = providers.clean_request(prompt, size, quality)
    except providers.MediaError as exc:
        return {"error": str(exc)}
    return await _generate(ctx, "image", req, {"prompt": req.prompt, "size": req.size, "quality": req.quality}, found)


async def generate_video(ctx: Any, prompt: str = "", seconds: int = 6, shape: str = "landscape", *, found: list | None = None) -> dict:
    try:
        req = providers.clean_video(prompt, seconds, shape)
    except providers.MediaError as exc:
        return {"error": str(exc)}
    return await _generate(ctx, "video", req, {"prompt": req.prompt, "seconds": req.seconds, "shape": req.shape}, found)
