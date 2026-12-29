"""The Brain view of a linked Memoryx project (docs/ORG_KNOWLEDGE.md "Brain"): what Memoryx remembers about the
signed-in user, the knowledge-graph facts around those topics, and the wiki pages about them, so people can see in
Lumio what their agents' memory and the organisation's knowledge hold.

Memoryx's graph is searched by topic (it has no "whole graph" call), so with no topic given the view starts from the
names that come up most in the user's memories, else from the knowledge base's own description.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from typing import Any
from urllib.parse import quote

from app.models import KnowledgeBase, User
from app.org_knowledge import service
from app.org_knowledge.service import PERSONAL, PERSONAL_TEAM_KEY, KnowledgeError, _text

MAX_MEMORIES = 100
SEED_TOPICS = 5
FACTS_PER_TOPIC = 25
MAX_FACTS = 100
MAX_WIKI = 12


def _memories(data: dict, limit: int = MAX_MEMORIES) -> list[dict]:
    out = []
    for m in (data.get("memories") or [])[:limit]:
        if not isinstance(m, dict) or m.get("id") is None:
            continue
        content = _text(m.get("content") or m.get("memory"), 500)
        if not content:
            continue
        entities = [_text(e, 80) for e in (m.get("entities") or []) if _text(e, 80)][:8]
        out.append({"id": str(m["id"]), "content": content, "kind": _text(m.get("kind"), 30) or "fact",
                    "entities": entities, "created_at": _text(m.get("createdAt"), 40)})  # fmt: skip
    return out


def _graph_facts(data: dict) -> list[dict]:
    out = []
    for f in (data.get("facts") or []):
        if not isinstance(f, dict):
            continue
        subject, obj = _text(f.get("subject"), 120), _text(f.get("object"), 120)
        statement = _text(f.get("statement"), 400)
        if not subject or not (obj or statement):
            continue
        sources = []
        for ref in (f.get("evidence") or [])[:2]:
            if isinstance(ref, dict) and ref.get("sourcePath"):
                page = ref.get("page")
                sources.append(f"{_text(ref.get('sourcePath'), 200)}{f' p. {page}' if isinstance(page, int) else ''}")
        out.append({"subject": subject, "subject_type": _text(f.get("subjectType") or f.get("subject_type"), 40),
                    "predicate": _text(f.get("predicate"), 80), "object": obj,
                    "object_type": _text(f.get("objectType") or f.get("object_type"), 40),
                    "statement": statement, "date": _text(f.get("date"), 40), "sources": sources})  # fmt: skip
    return out


def seed_topics(memories: list[dict], fallback: str) -> list[str]:
    """The names that come up most in the user's memories, else the knowledge base's description."""
    counts = Counter(e for m in memories for e in m.get("entities") or [])
    topics = [name for name, _ in counts.most_common(SEED_TOPICS)]
    if not topics and fallback.strip():
        topics = [_text(fallback, 120)]
    return topics


async def _who(row: KnowledgeBase, user: User, transport=None) -> str:
    """The query naming this user to Memoryx ("" on their own account); refuses a key that would reach someone else's."""
    who = await service.acts_as(row, user, transport=transport)
    if who is None:
        raise KnowledgeError("Couldn't confirm this key keeps your memories apart. Link it with a Memoryx service key.")
    return f"userId={quote(who['userId'])}&" if who else ""


async def memories_of(row: KnowledgeBase, user: User, limit: int, *, transport=None) -> list[dict]:
    """The user's own memories in this project, newest first."""
    who = await _who(row, user, transport)
    data = await service.call(row, "GET", f"/projects/{row.project_id}/memories?{who}limit={limit}", transport=transport)
    own = [m for m in data.get("memories") or [] if isinstance(m, dict) and m.get("visibility", "private") == "private"]
    return _memories({"memories": own}, limit)


async def brain(row: KnowledgeBase, user: User, query: str = "", *, transport=None) -> dict:
    p = f"/projects/{row.project_id}"
    out: dict[str, Any] = {"source": row.name, "query": _text(query, 300), "topics": [], "memories": [], "facts": [],
                           "wiki": [], "errors": []}  # fmt: skip
    if row.team_id is not None and await service.key_kind(row, transport=transport) == PERSONAL:
        out["errors"].append(PERSONAL_TEAM_KEY)
        return out
    try:
        who = await _who(row, user, transport)
        data = await service.call(row, "GET", f"{p}/memories?{who}limit={MAX_MEMORIES}", transport=transport)
        out["memories"] = _memories(data)
    except KnowledgeError as exc:
        out["errors"].append(f"memories: {exc}")
    topics = [out["query"]] if out["query"] else seed_topics(out["memories"], row.description or row.name)
    out["topics"] = topics
    if topics:
        calls = [service.call(row, "POST", f"{p}/kg/search", {"query": t, "maxFacts": FACTS_PER_TOPIC if len(topics) > 1 else MAX_FACTS},
                              transport=transport) for t in topics]  # fmt: skip
        calls.append(service.call(row, "POST", f"{p}/search", {"query": " ".join(topics)[:300], "topK": MAX_WIKI, "includeContent": False},
                                  transport=transport))  # fmt: skip
        parts = await asyncio.gather(*calls, return_exceptions=True)
        seen: set[tuple] = set()
        for part in parts[:-1]:
            if isinstance(part, BaseException):
                out["errors"].append(f"graph: {part}" if isinstance(part, KnowledgeError) else f"graph: {type(part).__name__}")
                continue
            for fact in _graph_facts(part):
                key = (fact["subject"].lower(), fact["predicate"].lower(), fact["object"].lower(), fact["statement"].lower())
                if key not in seen and len(out["facts"]) < MAX_FACTS:
                    seen.add(key)
                    out["facts"].append(fact)
        wiki = parts[-1]
        if isinstance(wiki, BaseException):
            out["errors"].append(f"wiki: {wiki}" if isinstance(wiki, KnowledgeError) else f"wiki: {type(wiki).__name__}")
        else:
            out["wiki"] = service._wiki(wiki, MAX_WIKI)
    out["errors"] = list(dict.fromkeys(out["errors"]))
    return out


async def delete_memory(row: KnowledgeBase, user: User, memory_id: str, *, transport=None) -> None:
    mid = str(memory_id or "").strip()
    if not mid.isdigit():
        raise KnowledgeError("No such memory.")
    who = (await _who(row, user, transport)).rstrip("&")
    if who:  # Memoryx deletes any of the key's users' memories by number, so check whose this is first
        from app.org_knowledge.shared import owned_memory

        await owned_memory(row, str(user.id), mid, transport=transport)
    await service.call(row, "DELETE", f"/projects/{row.project_id}/memories/{mid}{f'?{who}' if who else ''}", transport=transport)
