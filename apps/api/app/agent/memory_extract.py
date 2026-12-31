"""Async extraction of persona deltas and standing facts after a turn."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.memory import (
    SCOPE_AGENT,
    SCOPE_SHARED,
    SCOPE_USER,
    _SECRET_LANGUAGE,
    merge_block,
    reconcile_related,
    remember,
    retire_fact,
    save_note,
    read_core,
)
from app.llm import chat_complete, small_model
from app.memory_engine import standing
from app.memory_engine.standing import AGENT_ONLY_MARK
from app.models import ChatMessage, ChatSession, Goal, MemoryExtractJob, User, WorkspaceAgent

log = logging.getLogger(__name__)

_ACK = re.compile(
    r"^(ok|okay|thanks|thank you|thx|got it|cool|sure|yes|yep|yeah|no|nope|np|k)[\s!.]*$",
    re.I,
)
def wake() -> None:
    from app.agent.memory_worker import wake as _wake

    _wake()


async def enqueue_extract(
    db: AsyncSession,
    user_id,
    agent_id,
    session_id,
    request_id: str,
    *,
    user_text: str = "",
    assistant_text: str = "",
    peer: bool = False,
    used_tools: list | None = None,
    instructed: bool = False,
    files: list | None = None,
    shared: list | None = None,
) -> MemoryExtractJob | None:
    if not agent_id or not (request_id or "").strip():
        return None
    existing = (
        await db.execute(
            select(MemoryExtractJob).where(
                MemoryExtractJob.request_id == str(request_id)[:64],
                MemoryExtractJob.agent_id == agent_id,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    row = MemoryExtractJob(
        user_id=user_id,
        agent_id=agent_id,
        session_id=session_id,
        request_id=str(request_id)[:64],
        status="queued",
        payload={
            "user_text": user_text or "",
            "assistant_text": assistant_text or "",
            "peer": bool(peer),
            "used_tools": sorted({str(t) for t in used_tools or []}),
            "instructed": bool(instructed),
            **({"files": files} if files else {}),
            **({"shared": [str(t)[:500] for t in shared[:20]]} if shared else {}),
        },
    )
    db.add(row)
    return row


async def enqueue_turn(
    db: AsyncSession,
    user_id,
    agent,
    session_id,
    request_id: str,
    *,
    user_text: str = "",
    assistant_text: str = "",
    thread: list | None = None,
    used_tools: list | None = None,
    instructed: bool = False,
    files: list | None = None,
    shared: list | None = None,
) -> None:
    """``instructed``: nobody spoke; user_text is a stored task's instruction (a routine, a workflow step). ``files``:
    what the user attached, as {key, filename}; its text is kept for later chats (memory_engine/semantic.py). ``shared``:
    team notes and company facts the reply was given, which stay the organisation's and are not learned as the user's."""
    agent_id = getattr(agent, "id", None)
    await enqueue_extract(
        db,
        user_id,
        agent_id,
        session_id,
        request_id,
        user_text=user_text,
        assistant_text=assistant_text,
        used_tools=used_tools,
        instructed=instructed,
        files=files,
        shared=shared,
    )
    seen = {str(agent_id)} if agent_id else set()
    for item in thread or []:
        if not isinstance(item, dict):
            continue
        peer_id = item.get("agent_id")
        if not peer_id or str(peer_id) in seen:
            continue
        try:
            uid = peer_id if isinstance(peer_id, uuid.UUID) else uuid.UUID(str(peer_id))
        except (TypeError, ValueError):
            continue
        seen.add(str(uid))
        await enqueue_extract(
            db,
            user_id,
            uid,
            session_id,
            request_id,
            user_text=user_text,
            assistant_text=item.get("text") or "",
            peer=True,
            used_tools=used_tools,
            instructed=instructed,
            shared=shared,
        )
    wake()


def _skip_turn(user_text: str, assistant_text: str) -> bool:
    user = " ".join((user_text or "").split())
    if not user:
        return True
    if _ACK.match(user):
        return True
    if _SECRET_LANGUAGE.search(user) or _SECRET_LANGUAGE.search(assistant_text or ""):
        return True
    return False


FORGET_TOOLS = {"forget_memory"}
# A turn with one of these adds nothing of its own to memory: it forgot something, or it told one agent something the
# others must not learn (already saved for that agent by the tool).
QUIET_TOOLS = FORGET_TOOLS | {AGENT_ONLY_MARK}
# The Health page promises that phone data isn't added to memory (docs/HEALTH.md). In a chat that has it, only what the
# user says is learned from, never the agent's reply.
HEALTH_TOOL = "health_read"


async def _tells_health(db: AsyncSession, job: MemoryExtractJob) -> bool:
    """Whether this chat has had the user's health data in it: an agent read it in this turn or an earlier one, or a goal
    that follows it checks in here. A later reply can repeat the figures without reading them again."""
    if HEALTH_TOOL in ((job.payload or {}).get("used_tools") or []):
        return True
    if not job.session_id:
        return False
    read = await db.scalar(
        select(ChatMessage.id)
        .where(ChatMessage.user_id == job.user_id, ChatMessage.session_id == job.session_id,
               ChatMessage.meta.contains({"used_tools": [HEALTH_TOOL]}))
        .limit(1)
    )  # fmt: skip
    return read is not None or await db.scalar(
        select(Goal.id).where(Goal.user_id == job.user_id, Goal.coach.contains({"session_id": str(job.session_id), "uses_health": True})).limit(1)
    ) is not None


async def _turn_texts(db: AsyncSession, job: MemoryExtractJob) -> tuple[str, str]:
    user_text, assistant_text, _pending, _quiet = await _turn_parts(db, job)
    return user_text, assistant_text


async def _turn_parts(db: AsyncSession, job: MemoryExtractJob) -> tuple[str, str, bool, bool]:
    """(user text, assistant text, whether the reply left an action waiting for approval, whether the turn is kept
    out of memory: QUIET_TOOLS)."""
    payload = job.payload or {}
    user_text = str(payload.get("user_text") or "")
    assistant_text = str(payload.get("assistant_text") or "")
    pending = bool(payload.get("pending_confirms"))
    quiet = bool(QUIET_TOOLS & set(payload.get("used_tools") or []))
    if job.request_id:
        rows = (
            await db.execute(
                select(ChatMessage)
                .where(ChatMessage.user_id == job.user_id, ChatMessage.request_id == job.request_id)
                .order_by(ChatMessage.id)
            )
        ).scalars().all()
        users = []
        assistants = []
        for row in rows:
            meta = row.meta or {}
            if meta.get("in_progress"):
                continue
            peer = bool(meta.get("peer"))
            speaker = str(meta.get("agent_id") or "")
            if peer and speaker and speaker != str(job.agent_id):
                continue
            if row.role == "user":
                users.append(row.content or "")
            elif row.role == "assistant":
                assistants.append(row.content or "")
                pending = bool(meta.get("pending_confirms"))
                quiet = bool(QUIET_TOOLS & set(meta.get("used_tools") or []))
        if users:
            user_text = users[-1]
        if assistants:
            assistant_text = assistants[-1]
    return user_text, assistant_text, pending, quiet


KNOWN_FACTS = 12


async def known_facts(db: AsyncSession, user: User, agent, about: str) -> list[tuple[int, str]]:
    """The stored facts closest to this turn, as (id, text), so the extractor can say which one a new fact replaces."""
    if db is None:
        return []
    from app.agent.memory import _memory_agent, _ranked_facts

    try:
        owner = await _memory_agent(db, user, agent=agent)
        rows = await _ranked_facts(db, user.id, owner.id, about, limit=KNOWN_FACTS)
    except Exception:  # noqa: BLE001 - extraction still runs, it just can't replace anything
        log.info("memory extract: known facts unavailable", exc_info=True)
        return []
    return [(int(row.id), " ".join((row.text or "").split())) for row in rows if row.id is not None and row.text]


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (text or "").lower()))


def _resolve_supersede(value, known: list[tuple[int, str]]) -> int | None:
    """Map the extractor's ``supersede`` (a known fact's id, or its text) to that fact's id. Anything else is ignored,
    so a fact the extractor wasn't shown can never be retired."""
    if value in (None, "", False) or not known:
        return None
    ids = {fid for fid, _ in known}
    raw = str(value).strip().lstrip("#")
    if raw.isdigit():
        return int(raw) if int(raw) in ids else None
    want = _norm(raw)
    if len(want) < 4:
        return None
    for fid, body in known:
        if _norm(body) == want:
            return fid
    for fid, body in known:
        have = _norm(body)
        if len(want) >= 8 and (want in have or have in want):
            return fid
    return None


async def _extract_json(
    user_text: str,
    assistant_text: str,
    known: list[tuple[int, str]] | None = None,
    saved_notes: list[str] | None = None,
    instructed: bool = False,
    shared: list[str] | None = None,
) -> dict:
    listed = "\n".join(f"{fid}: {body}" for fid, body in (known or [])) or "(none)"
    notes = "\n".join(f"- {line}" for line in (saved_notes or [])) or "(none)"
    prompt = (
        "Extract durable memory for a personal assistant. Return JSON only with keys: "
        "discard (bool), voice (string, how the user themselves writes, for drafts in their name; empty if none), "
        "prefs (string, how the user wants every answer to be, whatever the subject; empty if none), "
        "facts (array of {text, about, predicate, said_by, scope, supersede}), retire (array of ids). "
        "text is one short fact. about is who the fact is about: omit it for the user themselves, otherwise "
        "{name, email, kind} with kind person, org, project or place (include the email only if it appears in the turn). "
        "predicate is a short snake_case key for the kind of fact (lives_in, works_at, role, prefers, phone, birthday, "
        "manages, deadline, status); two facts with the same about and predicate cannot both be true. "
        "said_by is user if the user stated it, assistant if it comes from the assistant's reply or a tool result. "
        "scope is user (default: a fact about the user's world, shared by all of their assistants) or agent (only "
        "about how this one assistant should work). "
        "voice and prefs are read in every later chat about anything. What the user asks for in one task, lesson, routine, "
        "report or document (its content, steps, format or language) is about that task only: never voice or prefs. "
        "They come only from the user saying how they themselves write or how they want to be answered. Text that belongs to "
        "something they talk about or are making (a slogan, a name, a line of a story or of an advert) is not that. "
        "Ignore acknowledgements, tool dumps, secrets, one-off tasks and facts already in the known list. The agent's "
        "saved notes are plain text: do not repeat what they say about the user themselves as facts, voice or prefs. "
        "But always return facts about other people, organisations and projects (with about and predicate), even if a "
        "saved note mentions them, so they are kept as structured facts. "
        "supersede is the id of the known fact that a new fact replaces because it changed or is no longer true "
        "(for example a new city, role, employer or email, for the user or for someone else); leave it out otherwise. "
        "retire lists the ids of known facts this turn shows are no longer true when no new fact here replaces "
        "them (for example because the saved notes already hold the new value).\n"
        f"Known facts (id: text):\n{listed}\n\n"
        f"Agent's saved notes (already kept; do not repeat):\n{notes}\n\n"
        + ("The organisation's own notes (kept by the organisation, which can change or withdraw them; never return what they say as a "
           "fact, whoever it is about):\n" + "\n".join(f"- {t}" for t in shared) + "\n\n" if shared else "")
        + (f"Instruction of a stored task that ran by itself (the user said nothing now): {user_text}\n" if instructed else f"User: {user_text}\n")
        + f"Assistant: {assistant_text}"
    )
    try:
        resp = await chat_complete(
            [{"role": "user", "content": prompt}],
            response_format={"type": "json_object"},
            max_tokens=500,
            temperature=0,
            model=small_model(),
        )
        raw = (resp.choices[0].message.content or "").strip()
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception as exc:  # noqa: BLE001
        log.warning("memory extract llm failed: %s", exc)
        return {}


async def _subject_for(db: AsyncSession, user: User, about) -> int | None:
    """The entity a fact is about (None for the user themselves), found or created by email, then name."""
    if db is None or not isinstance(about, dict):
        return None
    name, email = str(about.get("name") or ""), str(about.get("email") or "")
    if not (name or email):
        return None
    try:
        from app.memory_engine.entities import resolve

        entity = await resolve(db, user.id, name=name, email=email, kind=str(about.get("kind") or "person"))
        return entity.id if entity is not None else None
    except Exception:  # noqa: BLE001 - the fact is still saved, just not linked
        log.info("memory entity resolve failed", exc_info=True)
        await db.rollback()
        return None


def _clean_fact(text: str) -> str:
    body = " ".join((text or "").split())
    if not body or _SECRET_LANGUAGE.search(body):
        return ""
    if _ACK.match(body):
        return ""
    return body


async def apply_extract(
    db: AsyncSession, user: User, agent, payload: dict, session_id=None, known: list[tuple[int, str]] | None = None,
    instructed: bool = False,
) -> dict:
    if payload.get("discard") is True:
        return {"applied": False, "reason": "discard"}
    voice = _clean_fact(str(payload.get("voice") or ""))
    prefs = _clean_fact(str(payload.get("prefs") or ""))
    if instructed:  # a routine's instruction says how to do that routine, never how the user writes or likes answers
        voice = prefs = ""
    applied = {"voice": False, "prefs": False, "facts": 0, "superseded": 0}
    for label, note in (("voice", voice), ("prefs", prefs)):
        if not note:
            continue
        prior = await read_core(db, user, label, agent)
        merged, changed = await merge_block(label, prior or "", note)
        if changed:
            await save_note(db, user, label, prior or "", merged, agent.id, "learned from a chat")
            await reconcile_related(db, user, agent, label, note)
            applied[label] = True
    known = list(known or [])
    already = {_norm(body) for _fid, body in known}
    retired: set[int] = set()
    for item in payload.get("facts") or []:
        if not isinstance(item, dict):
            continue
        body = _clean_fact(str(item.get("text") or ""))
        if not body or _norm(body) in already:
            continue
        from app.memory_engine.consolidate import is_count_fact

        if is_count_fact(body):  # the assistant's own email/meeting counts read back: not a fact
            continue
        sid = _resolve_supersede(item.get("supersede"), known)
        if sid in retired:
            sid = None
        # Facts belong to the user (every one of their agents reads them) unless it is a note about this agent.
        scope = SCOPE_AGENT if str(item.get("scope") or "") == SCOPE_AGENT else SCOPE_USER
        subject_id = await _subject_for(db, user, item.get("about"))
        said_by = "assistant" if instructed else str(item.get("said_by") or "user").lower()
        await remember(
            db,
            user.id,
            "archival",
            body,
            agent.id,
            scope=scope,
            source_session_id=session_id,
            supersedes_id=sid,
            subject_entity_id=subject_id,
            predicate=str(item.get("predicate") or ""),
            trust="user_said" if said_by == "user" else "inferred",
        )
        already.add(_norm(body))
        applied["facts"] += 1
        if sid is not None:
            retired.add(sid)
            applied["superseded"] += 1
    for value in payload.get("retire") or []:
        rid = _resolve_supersede(value, known)
        if rid is None or rid in retired:
            continue
        if await retire_fact(db, user, agent, rid):
            retired.add(rid)
            applied["superseded"] += 1
    return {"applied": bool(applied["voice"] or applied["prefs"] or applied["facts"] or retired), **applied}


KEEP_OUT = "keep_out"  # on a user's message: true when it asks to keep something out of memory, false when it takes that back


async def _keep_out(db: AsyncSession, job: MemoryExtractJob) -> list[str]:
    """What the user asked, earlier in this chat, to keep out of memory: their messages. Each turn is learned from on its
    own, so without this "don't save any of it" held for one message only."""
    if not job.session_id:
        return []
    rows = (
        await db.execute(
            select(ChatMessage.content, ChatMessage.meta)
            .where(ChatMessage.user_id == job.user_id, ChatMessage.session_id == job.session_id, ChatMessage.role == "user",
                   ChatMessage.request_id != job.request_id, ChatMessage.meta.has_key(KEEP_OUT))
            .order_by(ChatMessage.id.desc()).limit(10))
    ).all()  # fmt: skip
    asked = []
    for content, meta in rows:
        if not meta.get(KEEP_OUT):
            break  # taken back here: what came before no longer counts
        asked.append(" ".join((content or "").split())[:600])
    return asked[::-1]


async def _set_keep_out(db: AsyncSession, job: MemoryExtractJob, on: bool) -> None:
    row = (
        await db.execute(select(ChatMessage).where(ChatMessage.user_id == job.user_id, ChatMessage.session_id == job.session_id,
                                                   ChatMessage.request_id == job.request_id, ChatMessage.role == "user")
                         .order_by(ChatMessage.id.desc()).limit(1))
    ).scalar_one_or_none()  # fmt: skip
    if row is not None:
        row.meta = {**(row.meta or {}), KEEP_OUT: on}


async def _judge(prompt: str, key: str) -> bool | None:
    """One yes-or-no question to the small model; None when it gave no clear answer twice."""
    for _ in range(2):
        try:
            resp = await chat_complete([{"role": "user", "content": prompt}], response_format={"type": "json_object"}, max_tokens=100, temperature=0,
                                       model=small_model())  # fmt: skip
            said = json.loads((resp.choices[0].message.content or "").strip()).get(key)
            if isinstance(said, bool):
                return said
        except Exception as exc:  # noqa: BLE001
            log.warning("memory check %s failed: %s", key, type(exc).__name__)
    return None


async def _asks_keep_out(user_text: str) -> bool | None:
    """Whether the user asks for this chat, or something in it, to stay out of memory. A question of its own: as one field
    among many in the extraction it was left out when the turn held nothing worth keeping, and the chat was learned from."""
    return await _judge(
        "A user wrote this message to their assistant, which has a long-term memory. Does the message ask, in any words and any "
        "language, that this chat or something in it is not saved, remembered or added to memory? Asking to forget something saved "
        "earlier, or only talking about memory, is not that. "
        'Return JSON only: {"why": "a few words", "keep_out": bool}.\n\n'
        f"Message:\n{user_text[:4000]}",
        "keep_out",
    )


async def _lasting_rule(db: AsyncSession, job: MemoryExtractJob, label: str, note: str, user_text: str) -> bool:
    """Whether ``note``, about to be read in every later chat, is really about how the user writes or wants answers. The
    turn alone doesn't show what "use that one" chose; the messages before it do. No clear answer means no."""
    before: list[str] = []
    if job.session_id:
        rows = (
            await db.execute(select(ChatMessage.role, ChatMessage.content)
                             .where(ChatMessage.user_id == job.user_id, ChatMessage.session_id == job.session_id,
                                    ChatMessage.role.in_(("user", "assistant")), ChatMessage.request_id != job.request_id,
                                    ChatMessage.created_at <= job.created_at)
                             .order_by(ChatMessage.id.desc()).limit(6))
        ).all()  # fmt: skip
        before = [f"{role}: {' '.join((content or '').split())[:400]}" for role, content in reversed(rows)]
    meaning = "how the user themselves writes" if label == "voice" else "how the user wants every answer to be"
    return await _judge(
        f"An assistant is about to keep a note as {meaning}. It will be applied in every later chat, whatever the subject. Is it "
        "really that: the user describing their own writing, or how they want to be answered from now on? It is not when it is "
        "wording, a name or a choice for something they are making or talking about, or an instruction for this chat or task only. "
        'Return JSON only: {"why": "a few words", "applies_everywhere": bool}.\n\n'
        + ("Earlier in the chat:\n" + "\n".join(before) + "\n\n" if before else "")
        + f"The user's message:\n{user_text[:2000]}\n\nNote:\n{note[:500]}",
        "applies_everywhere",
    ) is True


async def _taken_back(asked: list[str], user_text: str) -> bool:
    """Whether the user now says saving is fine again. Only asked while such a request stands; not judged means no."""
    prompt = (
        "Earlier in this chat a user asked their assistant not to save something to memory. Does their newest message say that saving "
        "from this chat is fine again? Asking to remember one particular thing is not that, and neither is just going on with the chat. "
        'Return JSON only: {"why": "a few words", "saving_is_fine_again": bool}.\n\n'
        "Earlier:\n" + "\n".join(f"- {t}" for t in asked) + f"\n\nNewest message:\n{user_text[:2000]}"
    )
    return await _judge(prompt, "saving_is_fine_again") is True


async def process_job(db: AsyncSession, job: MemoryExtractJob) -> str:
    user = await db.get(User, job.user_id)
    agent = await db.get(WorkspaceAgent, job.agent_id)
    if user is None or agent is None:
        job.status = "failed"
        job.last_error = "missing user or agent"
        return job.status
    if job.session_id and await db.get(ChatSession, job.session_id) is None:
        job.status = "done"  # the chat was deleted before it was learned from
        job.last_error = ""
        return job.status
    user_text, assistant_text, pending, quiet = await _turn_parts(db, job)
    if not quiet:
        # Asked about its own private note, an agent repeats it in an ordinary turn.
        notes = (await standing.private_notes(db, user, [agent.id])).get(agent.id)
        quiet = standing.gives_away(f"{user_text} {assistant_text}", notes)
    if quiet:
        # "Forget everything about Priya" mentions Priya: extracting from that turn saved "Priya Nair is a person"
        # right after she was forgotten. An agent-only turn would become an episode every agent reads.
        job.status = "done"
        job.last_error = ""
        return job.status
    health = await _tells_health(db, job)
    files = (job.payload or {}).get("files") if not health else None

    async def store_files() -> None:
        if files:
            from app.memory_engine import semantic

            await semantic.store_uploads(db, user, agent.id, files)

    held = await _keep_out(db, job)
    if _skip_turn(user_text, assistant_text):
        if not held:
            await store_files()
        job.status = "done"
        job.last_error = ""
        return job.status
    if held:
        # Which turns belong to what they asked to keep out can't be told reliably, so nothing more is learned from this chat
        # by itself. What they ask to remember is saved all the same: the agent does that with its own tool.
        if not await _taken_back(held, user_text):
            job.status = "done"
            job.last_error = ""
            return job.status
        await _set_keep_out(db, job, False)
    if health:
        assistant_text = ""
    known = await known_facts(db, user, agent, f"{user_text}\n{assistant_text}"[:2000])
    try:
        # What remember_for_me already saved this turn: the extractor must not store it a second time.
        saved_notes = [" ".join((row.text or "").split()) for row in standing.fit(await standing.pinned(db, user.id, agent.id))]
    except Exception:  # noqa: BLE001
        saved_notes = []
    instructed = bool((job.payload or {}).get("instructed"))
    told = [str(t) for t in (job.payload or {}).get("shared") or []]
    extract = _extract_json(user_text, assistant_text, known, saved_notes, instructed=instructed, **({"shared": told} if told else {}))
    if instructed:
        payload, keep_out = await extract, False
    else:
        payload, keep_out = await asyncio.gather(extract, _asks_keep_out(user_text))
    if keep_out:
        await _set_keep_out(db, job, True)
        job.status = "done"
        job.last_error = ""
        return job.status
    await store_files()
    if not pending and not health:
        try:
            from app.memory_engine import memoryx

            # A failed extraction never keeps the turn from Memoryx. A retry queues it once.
            async with db.begin_nested():  # a failure undoes only this, not the job
                queued = await memoryx.queue_chat(db, user, agent, job.request_id)
            if queued:
                await db.commit()
        except Exception:  # noqa: BLE001 - a copy; the extract job still succeeds
            log.warning("memoryx chat not queued", exc_info=True)
    if payload and payload.get("discard") is not True:
        for label in ("voice", "prefs"):
            note = _clean_fact(str(payload.get(label) or ""))
            if note and not instructed and not await _lasting_rule(db, job, label, note, user_text):
                payload[label] = ""
        await apply_extract(db, user, agent, payload, job.session_id, known=known, instructed=instructed)
    try:
        from app.memory_engine.episodes import record_turn

        # A reply that left an action waiting for approval is half a story ("prepared it, not posted"). Saved as an
        # episode it outlives the approval and later contradicts what happened, so only finished turns are episodes.
        if not pending and not health:
            await record_turn(db, user, agent, user_text, assistant_text, session_id=job.session_id)
    except Exception:  # noqa: BLE001 - a failed episode write must not fail the extract job
        log.info("episode memory skipped", exc_info=True)
    job.status = "done"
    job.last_error = ""
    return job.status
