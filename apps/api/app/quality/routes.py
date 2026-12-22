from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.deps import current_user
from app.models import User
from app.quality import lessons, service

router = APIRouter(prefix="/quality", tags=["quality"])


class RateIn(BaseModel):
    session_id: str
    request_id: str
    rating: int  # 1 good, -1 bad, 0 clear
    reasons: list[str] = []
    note: str = ""
    agent_id: str = ""


@router.post("/feedback")
async def rate_reply(body: RateIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Thumbs up or down on one reply (0 clears it). A thumbs-down can carry reasons and a note."""
    try:
        return await service.rate(db, user, **body.model_dump())
    except service.QualityError as exc:
        raise HTTPException(400, str(exc)) from None


@router.get("/feedback")
async def list_ratings(rating: int | None = None, agent_id: str = "", days: int = 30, limit: int = 100,
                       user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):  # fmt: skip
    return {"feedback": await service.list_feedback(db, user, rating=rating, agent_id=agent_id, days=days, limit=limit), "reasons": service.REASONS}


@router.get("/feedback/session/{session_id}")
async def session_ratings(session_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        return {"ratings": await service.ratings_for(db, user, session_id)}
    except service.QualityError as exc:
        raise HTTPException(400, str(exc)) from None


@router.get("/summary")
async def quality_summary(agent_id: str = "", days: int = 30, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """How agents are doing: ratings, routine outcomes and draft edits."""
    return await service.summary(db, user, agent_id=agent_id, days=days)


@router.get("/export")
async def export(ids: str = "", days: int = 90, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Thumbs-downs as agent test-case stubs (JSON) for evals/from_feedback.py."""
    try:
        cases = await service.export_cases(db, user, ids=[i for i in ids.split(",") if i], days=days)
    except service.QualityError as exc:
        raise HTTPException(400, str(exc)) from None
    return {"cases": cases}


class LessonIn(BaseModel):
    agent_id: str
    text: str


class AcceptIn(BaseModel):
    text: str = ""


def _lesson_err(exc: Exception) -> HTTPException:
    return HTTPException(400 if not str(exc).startswith("Unknown") else 404, str(exc))


@router.get("/lessons")
async def list_lessons(status: str = "", agent_id: str = "", user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Lessons agents proposed from thumbs-downs (status=proposed), in use (accepted), or dismissed."""
    try:
        return {"lessons": await lessons.list_lessons(db, user, status=status, agent_id=agent_id)}
    except ValueError:
        raise HTTPException(400, "Unknown agent.") from None


@router.post("/lessons")
async def add_lesson(body: LessonIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """A lesson the user writes for an agent: in use at once."""
    try:
        return await lessons.add(db, user, body.agent_id, body.text)
    except lessons.LessonError as exc:
        raise _lesson_err(exc) from None


@router.post("/lessons/{lesson_id}/accept")
async def accept_lesson(lesson_id: str, body: AcceptIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        return await lessons.accept(db, user, lesson_id, body.text)
    except lessons.LessonError as exc:
        raise _lesson_err(exc) from None


@router.post("/lessons/{lesson_id}/dismiss")
async def dismiss_lesson(lesson_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        return await lessons.dismiss(db, user, lesson_id)
    except lessons.LessonError as exc:
        raise _lesson_err(exc) from None


@router.delete("/lessons/{lesson_id}")
async def remove_lesson(lesson_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Stop using an accepted lesson."""
    try:
        return await lessons.remove(db, user, lesson_id)
    except lessons.LessonError as exc:
        raise _lesson_err(exc) from None


class DecisionChange(BaseModel):
    action: str


@router.get("/decisions")
async def decision_stats(user: User = Depends(current_user)):
    from app import decisions
    try:
        return await decisions.stats(user.id)
    except Exception:
        raise HTTPException(503, "Decision usage temporarily unavailable.") from None


@router.post("/decisions")
async def decision_settings(body: DecisionChange, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    from app import decisions
    from app.cache import get_redis

    sample = None
    if body.action == "test":
        sample = await decisions.evaluate(
            user.id, "sample", "A supplier sent an invoice. Payment is due today.",
            [decisions.predicate("relevant", "Is payment due today?"), decisions.DOCUMENT, decisions.URGENCY],
            probe=True,
        )
    elif body.action.startswith("watch:"):
        from app.models import Automation
        ident = body.action[6:]
        if not ident.isascii() or not ident.isdigit() or len(ident) > 18:
            raise HTTPException(400, "Invalid watch.")
        row = await db.get(Automation, int(ident))
        if not row or row.user_id != user.id or row.trigger_type not in ("page","source","inbox"):
            raise HTTPException(404, "Watch not found.")
        try:
            await get_redis().set(decisions.keys(user.id)[0], f"watch:{row.id}", ex=1800)
        except Exception:
            raise HTTPException(503, "Unable to save the decision setting.") from None
    elif body.action in decisions.MODES:
        try:
            await get_redis().set(decisions.keys(user.id)[0], body.action)
        except Exception:
            raise HTTPException(503, "Unable to save the decision setting.") from None
    else:
        raise HTTPException(400, "Unknown decision setting.")
    return {**await decision_stats(user), "sample": sample}


@router.get("/costs")
async def cost_report(days: int = 7, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    from app.costs import report
    from app.agent import connector_plan
    period = max(1, min(90, days))
    result = await report(db, user.id, period)
    return {**result, "connectors": await connector_plan.report(user.id, period)}
