from __future__ import annotations

import asyncio
import re
import uuid
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.attachments import is_previewable
from app.config import get_settings
from app.db import get_db
from app.deps import current_user
from app.models import ChatMessage, User
from app.security import load_file_token
from app.storage import extract_text, get_bytes, guess_media_type, put_bytes, render_pdf_preview, signed_url
from connector_core.text import clip

router = APIRouter(prefix="/files", tags=["files"])


@router.get("")
async def get_file(t: str = Query(..., min_length=8), render: bool = False):
    data = load_file_token(t)
    if not data or not data.get("key"):
        raise HTTPException(404, "File not found.")
    try:
        body, stored_type = await asyncio.to_thread(get_bytes, data["key"])
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(404, "File not found") from exc
    filename = data.get("filename") or "file"
    content_type = guess_media_type(filename, data.get("content_type") or stored_type)
    if render and content_type == "application/pdf":
        try:
            png = await asyncio.to_thread(render_pdf_preview, body, max_pages=12)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(422, "Could not render this PDF") from exc
        return Response(
            content=png,
            media_type="image/png",
            headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"},
        )
    disposition = "inline" if data.get("inline") or render else "attachment"
    safe = quote(filename)
    return Response(
        content=body,
        media_type=content_type,
        headers={
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{safe}",
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
        },
    )


async def _public(key: str, filename: str, content_type: str, data: bytes) -> dict:
    """A stored file as the message box attaches it, with its text for the agent."""
    preview = is_previewable(filename, content_type)
    kind = "pdf" if "pdf" in content_type or filename.lower().endswith(".pdf") else "image" if content_type.startswith("image/") else "file"
    return {
        "key": key,
        "filename": filename,
        "content_type": content_type,
        "size": len(data),
        "kind": kind,
        "download_url": signed_url(key, filename, inline=False, content_type=content_type),
        "preview_url": signed_url(key, filename, inline=True, content_type=content_type) if preview else None,
        "previewable": preview,
        "extracted_text": clip(await asyncio.to_thread(extract_text, filename, content_type, data, limit=16000) or "", 12000),
    }


@router.get("/recent")
async def recent_files(q: str = "", user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """The files in this user's chats, latest first: what they attached and what their agents made."""
    meta = ChatMessage.meta
    rows = (await db.execute(
        select(meta["uploads"], meta["attachments"], ChatMessage.created_at)
        .where(ChatMessage.user_id == user.id, or_(func.jsonb_typeof(meta["uploads"]) == "array", func.jsonb_typeof(meta["attachments"]) == "array"))
        .order_by(ChatMessage.id.desc()).limit(400)
    )).all()  # fmt: skip
    out: dict[str, dict] = {}
    words = q.strip().lower()
    for uploads, made, at in rows:
        for item, mine in [(i, True) for i in uploads or []] + [(i, False) for i in made or []]:
            key = str(item.get("key") or "") if isinstance(item, dict) else ""
            name = str(item.get("filename") or key.rsplit("/", 1)[-1]) if key else ""
            if key.startswith(f"{user.id}/") and key not in out and words in name.lower():
                out[key] = {"key": key, "filename": name, "at": at.isoformat(), "mine": mine, "kind": str(item.get("kind") or "file")}
    return {"files": list(out.values())[:60]}


class ReuseIn(BaseModel):
    key: str
    filename: str = ""


@router.post("/reuse")
async def reuse_file(body: ReuseIn, user: User = Depends(current_user)):
    """Attach a file from an earlier chat again. Only the user's own files."""
    if not body.key.startswith(f"{user.id}/") or ".." in body.key:
        raise HTTPException(404, "File not found")
    try:
        data, stored_type = await asyncio.to_thread(get_bytes, body.key)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(404, "That file is no longer stored.") from exc
    name = (body.filename or body.key.rsplit("/", 1)[-1])[:180]
    return await _public(body.key, name, guess_media_type(name, stored_type), data)


@router.post("/upload")
async def upload_files(files: list[UploadFile] = File(...), user: User = Depends(current_user)):
    if not files:
        raise HTTPException(400, "No files selected")
    limit = get_settings().attachment_max_bytes
    out = []
    for upload in files[:8]:
        data = await upload.read()
        if len(data) > limit:
            raise HTTPException(400, f"{upload.filename or 'file'} is larger than the 25 MB limit")
        filename = re.sub(r"[^A-Za-z0-9._-]+", "_", upload.filename or "file")[:180] or "file"
        content_type = guess_media_type(filename, upload.content_type)
        key = f"{user.id}/{uuid.uuid4().hex}/{filename}"
        await asyncio.to_thread(put_bytes, key, data, content_type)
        out.append(await _public(key, upload.filename or filename, content_type, data))
    return {"files": out}
