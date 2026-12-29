"""Which saved notes may be in every chat (docs/LLD.md "Memory").

Style notes, standing blocks and pinned facts are read in every turn, whatever it is about. A line there that is really
the instruction of one task ("teach a short lesson, then give an exercise") gets carried out in replies to unrelated
messages, even when the prompt says not to. So each line is judged by meaning, once, by the small model, before any
agent reads it. The verdict is cached by the note's text. A line left out is not deleted: What I know still lists it,
and a pinned fact is still found when the user's message is about it.

Fails open: with no verdict in time, the notes are used as they are and judged again on the next turn.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging

from app.cache import get_redis
from app.llm import chat_complete, small_model

log = logging.getLogger(__name__)

VERSION = 1  # of the question below: raise it when the wording changes, so old verdicts are asked again
TTL_S = 90 * 86400
TIMEOUT_S = 5.0
MAX_LINES = 120

QUESTION = (
    "These notes are saved about a user and shown to their assistant in EVERY conversation, whatever it is about. "
    "Find the lines that must not be there: a line that tells the assistant to do a piece of work or add content that "
    "belongs to one task, topic, routine, lesson, report or document. If the user asked something unrelated, following "
    "that line would add something they did not ask for. Read a note as a whole: when it is the instruction for one "
    "task, all of its lines belong to that task, including the ones about its format or language.\n"
    "Keep every other line: facts about the user, people and work; how replies should sound, be formatted, or which "
    "language, units or currency to use; what to avoid; how the user signs or writes; rules for when a given kind of "
    "request comes up; and anything the user clearly wants in every reply. When unsure, keep the line.\n"
    'Return JSON only: {"remove": [line numbers]}.\n\n'
)


def _lines(text: str) -> list[str]:
    return [line for line in (text or "").splitlines() if line.strip()]


def _key(text: str) -> str:
    return f"alwayson:{VERSION}:{hashlib.sha256(text.encode()).hexdigest()[:32]}"


async def _cached(texts: list[str]) -> dict[str, set[int]]:
    try:
        rows = await get_redis().mget([_key(t) for t in texts])
        return {t: set(json.loads(raw)) for t, raw in zip(texts, rows, strict=True) if raw is not None}
    except Exception:  # noqa: BLE001 - no cache: ask again
        return {}


async def _judge(texts: list[str]) -> dict[str, set[int]]:
    """{text: positions of its lines to leave out}, for the texts that got a verdict."""
    where: dict[int, tuple[str, int]] = {}
    shown, asked = [], []
    for i, text in enumerate(texts, 1):
        lines = _lines(text)
        if len(where) + len(lines) > MAX_LINES:
            break
        shown.append(f"Note {i}:")
        for pos, line in enumerate(lines):
            where[len(where) + 1] = (text, pos)
            shown.append(f"{len(where)}. {' '.join(line.split())}")
        asked.append(text)
    if not asked:
        return {}
    resp = await chat_complete(
        [{"role": "user", "content": QUESTION + "\n".join(shown)}],
        response_format={"type": "json_object"}, max_tokens=400, temperature=0, model=small_model(),
    )  # fmt: skip
    remove = json.loads((resp.choices[0].message.content or "").strip()).get("remove")
    if not isinstance(remove, list):
        raise ValueError("no verdict")
    out: dict[str, set[int]] = {t: set() for t in asked}
    for n in remove:
        if str(n).isdigit() and int(n) in where:
            text, pos = where[int(n)]
            out[text].add(pos)
    return out


async def keep(texts: list[str]) -> list[str]:
    """``texts`` in the same order, each without the lines that belong to one task ("" when nothing is left)."""
    wanted = list(dict.fromkeys(t for t in texts if (t or "").strip()))
    if not wanted:
        return list(texts)
    verdicts = await _cached(wanted)
    new = [t for t in wanted if t not in verdicts]
    if new:
        try:
            fresh = await asyncio.wait_for(_judge(new), TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - used as they are this once
            log.info("always-on notes not judged: %s", type(exc).__name__)
            fresh = {}
        verdicts.update(fresh)
        if fresh:
            try:
                pipe = get_redis().pipeline()
                for text, gone in fresh.items():
                    pipe.set(_key(text), json.dumps(sorted(gone)), ex=TTL_S)
                await pipe.execute()
            except Exception:  # noqa: BLE001
                log.info("always-on verdicts not cached", exc_info=True)
    return ["\n".join(line for i, line in enumerate(_lines(t)) if i not in verdicts[t]) if verdicts.get(t) else t for t in texts]
