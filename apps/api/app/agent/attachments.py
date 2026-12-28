from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import re
import uuid
from typing import Any

from app.cache import get_redis
from app.config import get_settings
from app.connectors.runtime import RuntimeConnector, is_binary
from app.llm import chat_complete
from app.security import file_link_ttl_s
from app.storage import extract_text, get_bytes, put_bytes, signed_url
from connector_core.text import clip

log = logging.getLogger(__name__)

PREVIEW_TYPES = {
    "application/pdf",
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "video/mp4",
    "text/plain",
    "text/csv",
    "text/html",
}
MAX_AUTO = 8


def is_previewable(filename: str, content_type: str) -> bool:
    name = (filename or "").lower()
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype in PREVIEW_TYPES:
        return True
    return name.endswith((".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".txt", ".csv", ".html"))


def _kind(filename: str, content_type: str) -> str:
    name = (filename or "").lower()
    ctype = (content_type or "").lower()
    if "pdf" in ctype or name.endswith(".pdf"):
        return "pdf"
    if ctype.startswith("image/") or name.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")):
        return "image"
    if ctype.startswith("video/"):
        return "video"
    if name.endswith(".html") or "html" in ctype:
        return "html"
    if name.endswith((".txt", ".csv", ".md")) or ctype.startswith("text/"):
        return "text"
    if name.endswith(".docx"):
        return "docx"
    return "file"


def _cache_key(user_id, message_id: str, attachment_id: str) -> str:
    return f"att:{user_id}:{message_id}:{attachment_id}"


async def cache_attachment(user_id, message_id: str, attachment_id: str, card: dict) -> None:
    try:
        await get_redis().set(
            _cache_key(user_id, message_id, attachment_id),
            json.dumps(
                {
                    "filename": card.get("filename"),
                    "extracted_text": card.get("extracted_text") or "",
                    "download_url": card.get("download_url"),
                    "preview_url": card.get("preview_url"),
                    "kind": card.get("kind"),
                }
            ),
            ex=max(86400, file_link_ttl_s()),
        )
    except Exception:  # noqa: BLE001
        return


async def cached_attachment(user_id, message_id: str, attachment_id: str) -> dict | None:
    try:
        raw = await get_redis().get(_cache_key(user_id, message_id, attachment_id))
    except Exception:  # noqa: BLE001
        return None
    return json.loads(raw) if raw else None


async def store_blob(user_id, blob, message_id: str = "", attachment_id: str = "") -> dict:
    import re

    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", blob.filename or "file")[:180] or "file"
    key = f"{user_id}/{uuid.uuid4().hex}/{safe_name}"
    await asyncio.to_thread(put_bytes, key, blob.data, blob.content_type)
    download = signed_url(key, blob.filename, inline=False, content_type=blob.content_type)
    preview = (
        signed_url(key, blob.filename, inline=True, content_type=blob.content_type)
        if is_previewable(blob.filename, blob.content_type)
        else None
    )
    text = await asyncio.to_thread(extract_text, blob.filename, blob.content_type, blob.data, limit=8000)
    card = {
        "filename": blob.filename,
        "content_type": blob.content_type,
        "size": len(blob.data),
        "kind": _kind(blob.filename, blob.content_type),
        "url": download,
        "download_url": download,
        "preview_url": preview,
        "previewable": bool(preview),
        "extracted_text": clip(text, 4000) if text else "",
        "message_id": message_id,
        "attachment_id": attachment_id,
    }
    if message_id and attachment_id:
        await cache_attachment(user_id, message_id, attachment_id, card)
    return card


async def summarize_texts(items: list[dict], focus: str | None = None) -> str:
    parts = [f"### {i['filename']}\n{i.get('extracted_text') or '(no extractable text)'}" for i in items]
    if not any(i.get("extracted_text") for i in items):
        names = ", ".join(i["filename"] for i in items)
        return f"No extractable text in: {names}. Use the preview or download links."
    prompt = (
        "You are a senior analyst. Write a detailed briefing of these files, not a short summary. "
        "For each file cover: what it is, the important numbers and dates, trends or exceptions, "
        "risks or decisions, and what the user should do next. Quote figures exactly. "
        f"Focus: {focus or 'overall'}\n\n" + clip("\n\n".join(parts), 16000)
    )
    try:
        resp = await chat_complete([{"role": "user", "content": prompt}], max_tokens=1800)
        return (resp.choices[0].message.content or "").strip()
    except Exception as exc:  # noqa: BLE001
        log.warning("attachment summary failed: %s", exc)
        return clip("\n".join(p[:400] for p in parts), 800)


async def hydrate_attachments(
    user,
    runtime: RuntimeConnector,
    message_id: str,
    listed: list[dict],
    out_cards: list[dict],
    *,
    summarize: bool = True,
    focus: str | None = None,
) -> list[dict]:
    limit = get_settings().attachment_max_bytes
    processed = []
    for meta in (listed or [])[:MAX_AUTO]:
        att_id = meta.get("attachment_id") or meta.get("id")
        if not att_id:
            processed.append({**meta, "error": "missing attachment_id"})
            continue
        try:
            blob = await runtime.call(
                "download_attachment", {"message_id": message_id, "attachment_id": att_id}
            )
            if not is_binary(blob):
                processed.append({**meta, "error": "not a file"})
                continue
            if len(blob.data) > limit:
                processed.append({**meta, "filename": blob.filename, "error": "larger than 25 MB"})
                continue
            card = await store_blob(user.id, blob, message_id, att_id)
            card["connector_slug"] = getattr(runtime, "slug", None)
            processed.append(card)
            public = {k: card[k] for k in card if k != "extracted_text"}
            out_cards.append(public)
        except Exception as exc:  # noqa: BLE001
            log.warning("attachment hydrate failed: %s", exc)
            processed.append({**meta, "error": str(exc)[:200]})
    if summarize and processed:
        summary = await summarize_texts([p for p in processed if p.get("filename")], focus)
        for p in processed:
            p["summary"] = summary if p.get("extracted_text") is not None else p.get("error")
        processed = [{**p, "message_summary": summary} for p in processed]
    return processed


async def summarize_one(user, runtime: RuntimeConnector, message_id: str, attachment_id: str) -> dict:
    cached = await cached_attachment(user.id, message_id, attachment_id)
    if cached is None:
        blob = await runtime.call("download_attachment", {"message_id": message_id, "attachment_id": attachment_id})
        if not is_binary(blob):
            return {"error": "not a file"}
        cached = await store_blob(user.id, blob, message_id, attachment_id)
    summary = await summarize_texts([{"filename": cached.get("filename") or "file", "extracted_text": cached.get("extracted_text") or ""}], None)
    return {
        "filename": cached.get("filename"),
        "summary": summary,
        "download_url": cached.get("download_url"),
        "preview_url": cached.get("preview_url"),
    }


async def process_message_result(
    user, runtime: RuntimeConnector, result: Any, out_cards: list[dict], summarize: bool = True
) -> Any:
    if not isinstance(result, dict):
        return result
    message_id = result.get("message_id")
    listed = result.get("attachments")
    if not message_id or not listed:
        return result
    hydrated = await hydrate_attachments(user, runtime, message_id, listed, out_cards, summarize=summarize)
    result["attachments"] = [
        {
            "attachment_id": h.get("attachment_id"),
            "message_id": h.get("message_id") or message_id,
            "connector_slug": h.get("connector_slug") or getattr(runtime, "slug", None),
            "filename": h.get("filename"),
            "content_type": h.get("content_type"),
            "size": h.get("size"),
            "kind": h.get("kind"),
            "download_url": h.get("download_url"),
            "preview_url": h.get("preview_url"),
            "previewable": h.get("previewable"),
            "error": h.get("error"),
        }
        for h in hydrated
    ]
    if summarize:
        summaries = [h.get("message_summary") for h in hydrated if h.get("message_summary")]
        if summaries:
            result["attachment_summary"] = summaries[0]
    return result


MAX_IMAGES = 4
_IMAGE_NAME = re.compile(r"\.(png|jpe?g|webp|gif)$", re.I)
_IMAGE_MAX_SIDE = 1600


def uploaded_images(user_id, uploads: list[dict]) -> list[str]:
    """Storage keys of this user's uploaded images. Keys come from the client, so only their own count."""
    keys = []
    for item in uploads or []:
        key = str(item.get("key") or "")
        name = str(item.get("filename") or key)
        kind = str(item.get("content_type") or "")
        if key.startswith(f"{user_id}/") and (kind.startswith("image/") or _IMAGE_NAME.search(name)):
            keys.append(key)
    return keys[:MAX_IMAGES]


def _as_data_url(data: bytes) -> str:
    """A size the model can take: larger screenshots are scaled down, which also keeps the request small."""
    from PIL import Image

    with Image.open(io.BytesIO(data)) as img:
        img = img.convert("RGB")
        img.thumbnail((_IMAGE_MAX_SIDE, _IMAGE_MAX_SIDE))
        out = io.BytesIO()
        img.save(out, "JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()


async def image_message(keys: list[str]) -> Any:
    """A message that shows the model the uploaded images, or None if none could be loaded."""
    from langchain_core.messages import HumanMessage

    parts: list[dict] = []
    for key in keys:
        try:
            data, _ = await asyncio.to_thread(get_bytes, key)
            url = await asyncio.to_thread(_as_data_url, data)
        except Exception as exc:  # noqa: BLE001 - the turn still has the file names and any extracted text
            log.warning("uploaded image not loaded: %s", type(exc).__name__)
            continue
        parts.append({"type": "image_url", "image_url": {"url": url}})
    if not parts:
        return None
    return HumanMessage(content=[{"type": "text", "text": "The images the user attached to their message:"}, *parts])


DESCRIBE_PROMPT = ("Describe each image for someone who can't see it, so they can answer questions about it: every piece "
                   "of text, number, table row, chart value and label exactly as shown, then what the image shows. Number "
                   "the images. No opinions.")  # fmt: skip


async def described_image_message(keys: list[str]) -> Any:
    """The uploaded images described in words, for a chosen model that can't read images (docs/LLD.md "Model
    gateway", phase 5). Lumio's own vision model does the reading. None if none could be loaded or read."""
    from langchain_core.messages import HumanMessage

    from app import llm_gateway

    content: list[dict] = [{"type": "input_text", "text": DESCRIBE_PROMPT}]
    for key in keys:
        try:
            data, _ = await asyncio.to_thread(get_bytes, key)
            content.append({"type": "input_image", "image_url": await asyncio.to_thread(_as_data_url, data)})
        except Exception as exc:  # noqa: BLE001
            log.warning("uploaded image not loaded: %s", type(exc).__name__)
    if len(content) == 1:
        return None
    vision = llm_gateway.ModelSpec(provider="openai", model=llm_gateway.resolve(None, "vision").model,
                                   api_key=get_settings().openai_api_key or "", purpose="vision")  # fmt: skip
    kwargs: dict[str, Any] = {"model": vision.model, "input": [{"role": "user", "content": content}], "max_output_tokens": 1500}
    reasoning = llm_gateway.reasoning_for(vision.model)
    if reasoning:
        kwargs["reasoning"] = reasoning
    try:
        resp = await llm_gateway.openai_client(vision).responses.create(**kwargs)
        llm_gateway.record_usage(vision, getattr(resp, "usage", None))
        text = (getattr(resp, "output_text", "") or "").strip()
    except Exception as exc:  # noqa: BLE001 - the turn still has the file names
        log.warning("images not described: %s", type(exc).__name__)
        return None
    if not text:
        return None
    n = len(content) - 1
    return HumanMessage(content=f"The user attached {n} image{'s' if n != 1 else ''}. The model you run on can't read images, "
                                f"so Lumio described them:\n\n{text}")  # fmt: skip
