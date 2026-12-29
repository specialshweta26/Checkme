"""Document memory: the text of files the user attached in chat, so any later chat can find what they say.

The file itself stays where uploads are kept (app/storage.py). Here is its text, and an index of passages searched with
pgvector. A reply gets the few passages that match it, never whole files.
"""

from __future__ import annotations

import logging
import re

log = logging.getLogger(__name__)

UPLOAD = "upload"
MAX_CHARS = 30000  # of one file; the same as the agent's own read_upload
MAX_FILES = 8  # of one message
_CHUNK = 1200
_OVERLAP = 150  # a sentence cut by one passage's end is whole in the next
MAX_DISTANCE = 0.65  # cosine distance; further than this a passage is about something else (as for episodes)


def chunk_text(body: str, size: int = _CHUNK) -> list[str]:
    """The passages of a text. The document row keeps the whole of it."""
    text = body or ""
    return [text[at : at + size] for at in range(0, max(1, len(text) - _OVERLAP), size - _OVERLAP)] if text else []


async def _embed(text: str):
    from app.llm import embed_one

    try:
        return await embed_one(text)
    except Exception:  # noqa: BLE001
        return None


async def _embed_all(texts: list[str]) -> list:
    from app.llm import embed_texts

    try:
        return [vec or None for vec in await embed_texts(texts)]
    except Exception as exc:  # noqa: BLE001 - its words can still be found
        log.info("document embedding skipped: %s", type(exc).__name__)
        return [None] * len(texts)


def _safe(text: str) -> str:
    """Without the lines that hold a password or key: those are never kept in memory. NUL can't be stored."""
    from app.agent.memory import _SECRET_LANGUAGE

    return "\n".join(line for line in (text or "").replace("\x00", "").splitlines() if not _SECRET_LANGUAGE.search(line)).strip()


async def store_document(
    db,
    user_id,
    *,
    body: str,
    title: str = "",
    source: str = "document",
    scope: str = "user",
    agent_id=None,
    group_id=None,
) -> int | None:
    """Keep one text. The same text under the same name is kept once."""
    from sqlalchemy import select

    from app.models import SemanticChunk, SemanticDocument

    text = _safe(body)
    if not text:
        return None
    known = await db.scalar(select(SemanticDocument.id).where(
        SemanticDocument.user_id == user_id, SemanticDocument.status == "active",
        SemanticDocument.title == (title or ""), SemanticDocument.body == text).limit(1))  # fmt: skip
    if known is not None:
        return known
    pages = chunk_text(text)
    vectors = await _embed_all([f"{title}\n{page}" if title else page for page in pages])
    doc = SemanticDocument(
        user_id=user_id,
        agent_id=agent_id,
        group_id=group_id,
        scope=scope or "user",
        source=source or "document",
        title=title or "",
        body=text,
    )
    db.add(doc)
    await db.flush()
    db.add_all(SemanticChunk(document_id=doc.id, user_id=user_id, position=n, text=page, embedding=vec)
               for n, (page, vec) in enumerate(zip(pages, vectors, strict=True)))  # fmt: skip
    await db.commit()
    return doc.id


async def store_uploads(db, user, agent_id, files: list) -> int:
    """Keep the text of the files attached to one message. Read from storage, never taken from the request, and only
    this user's own files. One that can't be read is left out."""
    from types import SimpleNamespace

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.agent.uploads import read_upload

    user_id, saved = user.id, 0
    for item in (files or [])[:MAX_FILES]:
        key = str(item.get("key") or "") if isinstance(item, dict) else ""
        try:
            found = await read_upload(SimpleNamespace(user=SimpleNamespace(id=user_id)), key)
            text = str(found.get("content") or "")[:MAX_CHARS] if found.get("ok") else ""
            title = " ".join(str(item.get("filename") or found.get("filename") or "").split())[:200] if text else ""
            if not text:
                continue
            async with AsyncSession(db.bind, expire_on_commit=False) as own:  # a failure must not undo the caller's work
                saved += bool(await store_document(own, user_id, body=text, title=title, source=UPLOAD, agent_id=agent_id))
        except Exception as exc:  # noqa: BLE001 - the file is still in the chat
            log.warning("upload not kept in memory: %s", type(exc).__name__)
    return saved


def _words(query: str) -> list[str]:
    from app.agent.memory import _HISTORY_STOP

    return [w for w in dict.fromkeys(re.findall(r"\w{4,}", (query or "").lower())) if w not in _HISTORY_STOP][:8]


async def search_documents(db, user_id, agent_id, query: str, *, limit: int = 4) -> list[dict]:
    """The passages that match, best first (never "fact" copies). Documents belong to the user: any of their agents can
    use them. A passage that tries to give the agent instructions is left out: nobody asked for it to be read now."""
    from sqlalchemy import and_, case, func, or_, select

    from app.agent.injection import scan
    from app.models import SemanticChunk, SemanticDocument

    if db is None or not (query or "").strip():
        return []
    # Older builds copied each standing fact here as a "fact" document; those are recalled from memory_passages.
    passages = (
        select(SemanticDocument.source, SemanticDocument.title, SemanticChunk.text)
        .join(SemanticDocument, SemanticDocument.id == SemanticChunk.document_id)
        .where(SemanticChunk.user_id == user_id, SemanticDocument.user_id == user_id,
               SemanticDocument.status == "active", SemanticDocument.source != "fact")
    )  # fmt: skip
    rows: list = []
    vec = await _embed(query)
    try:
        if vec:
            distance = SemanticChunk.embedding.cosine_distance(vec)
            rows = list((await db.execute(passages.where(SemanticChunk.embedding.is_not(None), distance <= MAX_DISTANCE)
                                          .order_by(distance).limit(limit))).all())  # fmt: skip
        words = _words(query)
        if len(rows) < limit and words:
            # Passages with no vector (it couldn't be made), or all of them when the question has none.
            has = [or_(SemanticChunk.text.icontains(w, autoescape=True), SemanticDocument.title.icontains(w, autoescape=True)) for w in words]
            found = sum((case((one, 1), else_=0) for one in has[1:]), case((has[0], 1), else_=0))
            rest = passages.where(and_(found >= min(2, len(words)), SemanticChunk.embedding.is_(None) if vec else True))
            rows += (await db.execute(rest.order_by(found.desc(), func.length(SemanticChunk.text), SemanticChunk.id).limit(limit - len(rows)))).all()
    except Exception as exc:  # noqa: BLE001
        log.info("document search skipped: %s", type(exc).__name__)
        return []
    return [{"source": source, "title": title or "", "body": text or ""} for source, title, text in rows if not scan([title, text])]


async def forget(db, user_id, needle: str) -> list[str]:
    """Take what mentions ``needle`` out of the user's documents: a document named after it goes, others lose the lines
    that say it. The uploaded file stays in its chat. Not committed here."""
    from sqlalchemy import delete, or_, select

    from app.models import SemanticChunk, SemanticDocument

    low = " ".join((needle or "").lower().split())[:120]
    if not low:
        return []
    docs = (
        await db.execute(select(SemanticDocument).where(
            SemanticDocument.user_id == user_id, or_(SemanticDocument.title.icontains(low, autoescape=True),
                                                     SemanticDocument.body.icontains(low, autoescape=True))))
    ).scalars().all()  # fmt: skip
    removed = []
    for doc in docs:
        kept = "\n".join(line for line in (doc.body or "").splitlines() if low not in line.lower()).strip()
        await db.execute(delete(SemanticChunk).where(SemanticChunk.document_id == doc.id))
        removed.append(f"document:{doc.id}")
        if low in (doc.title or "").lower() or not kept:
            await db.delete(doc)
            continue
        doc.body = kept
        pages = chunk_text(kept)
        vectors = await _embed_all([f"{doc.title}\n{page}" if doc.title else page for page in pages])
        db.add_all(SemanticChunk(document_id=doc.id, user_id=user_id, position=n, text=page, embedding=vec)
                   for n, (page, vec) in enumerate(zip(pages, vectors, strict=True)))  # fmt: skip
    return removed
