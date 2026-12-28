"""Storing and reading what the phone sends (docs/HEALTH.md). Only the user's own agents read it; it is never saved as a memory."""

from __future__ import annotations

import hashlib
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.health.parse import WORKOUT, Sample
from app.models import HealthLink, HealthSample, User
from app.nudges.service import zone
from app.security import random_token

KEEP_DAYS = 800
MAX_DAYS = 400
MAX_METRICS = 60
# Units of things that add up over a day. Everything else (kg, bpm, %, °C, mmHg) is a level: the day's average says more.
ADDS_UP = {"count", "steps", "kcal", "cal", "kj", "km", "mi", "m", "ft", "min", "hr", "h", "s", "ml", "l", "fl_oz_us", "g", "mg", "mcg", ""}


def hashed(key: str) -> str:
    return hashlib.sha256((key or "").encode()).hexdigest()


async def link_of(db: AsyncSession, user_id: uuid.UUID) -> HealthLink | None:
    return (await db.execute(select(HealthLink).where(HealthLink.user_id == user_id))).scalar_one_or_none()


async def connect(db: AsyncSession, user_id: uuid.UUID) -> str:
    """A new key for the phone, shown once. The one before it stops working."""
    key = f"lh_{random_token(24)}"
    now = datetime.now(timezone.utc)
    row = pg_insert(HealthLink).values(user_id=user_id, key_hash=hashed(key), created_at=now)
    await db.execute(row.on_conflict_do_update(index_elements=[HealthLink.user_id], set_={"key_hash": hashed(key), "created_at": now}))
    await db.commit()
    return key


async def disconnect(db: AsyncSession, user_id: uuid.UUID, *, erase: bool) -> None:
    await db.execute(delete(HealthLink).where(HealthLink.user_id == user_id))
    if erase:
        await db.execute(delete(HealthSample).where(HealthSample.user_id == user_id))
    await db.commit()


async def owner(db: AsyncSession, key: str) -> User | None:
    if not key or len(key) > 200:
        return None
    q = select(User).join(HealthLink, HealthLink.user_id == User.id).where(HealthLink.key_hash == hashed(key))
    return (await db.execute(q)).scalar_one_or_none()


async def save(db: AsyncSession, user_id: uuid.UUID, samples: list[Sample]) -> int:
    now = datetime.now(timezone.utc)
    oldest = now - timedelta(days=KEEP_DAYS)
    rows = [
        {"user_id": user_id, "ref": s.ref, "metric": s.metric, "unit": s.unit, "at": s.at, "day": s.day, "value": s.value,
         "source": s.source, "data": s.data, "updated_at": now}
        for s in samples if s.at >= oldest
    ]  # fmt: skip
    for i in range(0, len(rows), 1000):
        q = pg_insert(HealthSample).values(rows[i : i + 1000])
        new = {c: q.excluded[c] for c in ("unit", "at", "day", "value", "data", "updated_at")}
        await db.execute(q.on_conflict_do_update(constraint="uq_health_samples_user_ref", set_=new))
    link = await link_of(db, user_id)
    if link is not None:
        link.last_at, link.received = now, (link.received or 0) + len(rows)
    await db.execute(delete(HealthSample).where(HealthSample.user_id == user_id, HealthSample.at < oldest))
    await db.commit()
    return len(rows)


def today(user: User) -> date:
    return datetime.now(zone(user.timezone or "")).date()


def _day_value(unit: str, total: float | None, avg: float | None) -> float | None:
    value = total if unit.strip().lower() in ADDS_UP else avg
    return None if value is None else round(value, 2)


async def daily(db: AsyncSession, user_id: uuid.UUID, since: date, until: date, metrics: list[str] | None = None) -> dict[str, dict]:
    """Per measure, each day's figure. With several readings in a day, also their spread, so the reader can judge."""
    newest = HealthSample.at.desc()
    q = (
        select(HealthSample.metric, HealthSample.day, func.sum(HealthSample.value), func.avg(HealthSample.value), func.min(HealthSample.value),
               func.max(HealthSample.value), func.count(), func.max(HealthSample.unit),
               func.array_agg(aggregate_order_by(HealthSample.value, newest))[1], func.array_agg(aggregate_order_by(HealthSample.data, newest))[1])
        .where(HealthSample.user_id == user_id, HealthSample.day >= since, HealthSample.day <= until, HealthSample.metric != WORKOUT)
        .group_by(HealthSample.metric, HealthSample.day).order_by(HealthSample.metric, HealthSample.day)
    )  # fmt: skip
    if metrics:
        q = q.where(HealthSample.metric.in_(metrics))
    out: dict[str, dict] = {}
    for metric, day, total, avg, low, high, n, unit, last, data in (await db.execute(q)).all():
        point: dict[str, Any] = {"day": day.isoformat(), "value": _day_value(unit or "", total, avg)}
        if n > 1 and total is not None:
            point.update(total=round(total, 2), average=round(avg, 2), low=low, high=high, last=last, readings=n)
        if data:
            point["more"] = data
        out.setdefault(metric, {"unit": unit or "", "days": []})["days"].append(point)
    return out


async def workouts(db: AsyncSession, user_id: uuid.UUID, since: date, until: date, limit: int = 60) -> list[dict]:
    q = select(HealthSample).where(HealthSample.user_id == user_id, HealthSample.metric == WORKOUT, HealthSample.day >= since, HealthSample.day <= until)
    rows = (await db.execute(q.order_by(HealthSample.at.desc()).limit(limit))).scalars().all()
    return [{"day": r.day.isoformat(), "at": r.at.isoformat(), "minutes": r.value, **(r.data or {})} for r in rows]


async def overview(db: AsyncSession, user: User, days: int = 7) -> dict:
    """What there is, with the latest figure and the average of the days that have one."""
    end = today(user)
    seen = await daily(db, user.id, end - timedelta(days=days - 1), end)
    out = {}
    for name, m in list(seen.items())[:MAX_METRICS]:
        values = [d["value"] for d in m["days"] if d["value"] is not None]
        last = m["days"][-1]
        out[name] = {"unit": m["unit"], "latest": last["value"], "on": last["day"], "days_with_data": len(m["days"]),
                     "daily_average": round(sum(values) / len(values), 2) if values else None}  # fmt: skip
        if last["value"] is None:
            out[name]["more"] = last.get("more")
    return {"days": days, "today": end.isoformat(), "measures": out, "workouts": await workouts(db, user.id, end - timedelta(days=days - 1), end, 14)}
