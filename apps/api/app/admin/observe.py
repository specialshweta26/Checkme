"""One person's account as an admin sees it (docs/ADMIN.md "One person"): their agents, connectors, use, and what ran for
each reply and background job.

Built from what the app already records. It never returns what the person or an agent wrote, nor what a tool was given
or gave back: names, counts, times, costs, and error messages with secrets hidden. Opening someone's page is written to
the audit log, which that person can download too.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import String, case, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.latency import breakdown
from app.jobs.trace import redact
from app.models import AgentJob, AuditEvent, ChatMessage, ChatSession, Connector, JobTraceStep, ModelChoice, ModelKey, ScheduledTask, UsageDaily, User, Workflow, WorkspaceAgent  # fmt: skip

PAGE = 30


def _iso(at: datetime | None) -> str | None:
    return at.isoformat() if at else None


def _error(text) -> str:
    return " ".join(str(redact(str(text or "")))[:300].split())


async def note_view(db: AsyncSession, admin: User, target: User, request) -> None:
    """One audit row per admin and person each hour."""
    from app.admin import audit

    since = datetime.now(timezone.utc) - timedelta(hours=1)
    seen = await db.scalar(select(AuditEvent.id).where(AuditEvent.action == "admin_viewed_account", AuditEvent.user_id == target.id,
                                                       AuditEvent.actor_id == admin.id, AuditEvent.at >= since).limit(1))  # fmt: skip
    if seen is None:
        audit.record(db, "admin_viewed_account", target.id, admin.id, target=target.email, request=request)
        await db.commit()


def _agent_of():
    """The agent that wrote a reply: named on the message in a group chat, else the chat's own agent."""
    return func.coalesce(ChatMessage.meta["agent_id"].astext, cast(ChatSession.agent_id, String))


async def person(db: AsyncSession, user: User, days: int) -> dict:
    from app.model_keys.providers import PROVIDERS

    since = datetime.now(timezone.utc) - timedelta(days=days)
    usage = ChatMessage.meta["usage"]
    failed = case((ChatMessage.meta["failed"].astext == "true", 1), else_=0)
    agent = _agent_of().label("agent")
    replies = {
        r.agent: r
        for r in await db.execute(
            select(agent, func.count().label("n"), func.sum(failed).label("failed"), func.max(ChatMessage.created_at).label("last"),
                   func.sum(usage["cost_usd"].astext.cast(UsageDaily.units.type)).label("cost"),
                   func.sum(func.coalesce(usage["input"].astext.cast(UsageDaily.input_tokens.type), 0)
                            + func.coalesce(usage["output"].astext.cast(UsageDaily.output_tokens.type), 0)).label("tokens"))
            .join(ChatSession, ChatSession.id == ChatMessage.session_id)
            .where(ChatMessage.user_id == user.id, ChatMessage.role == "assistant", ChatMessage.created_at >= since)
            .group_by(agent)
        )
    }  # fmt: skip
    jobs = dict((await db.execute(select(cast(AgentJob.agent_id, String), func.count()).where(AgentJob.user_id == user.id, AgentJob.created_at >= since)
                                  .group_by(AgentJob.agent_id))).all())  # fmt: skip
    models = {c.scope: c.model for c in (await db.execute(select(ModelChoice).where(ModelChoice.user_id == user.id, ModelChoice.purpose == "agent"))).scalars()}
    agents = []
    for a in (await db.execute(select(WorkspaceAgent).where(WorkspaceAgent.user_id == user.id).order_by(WorkspaceAgent.created_at))).scalars():
        r = replies.get(str(a.id))
        agents.append({
            "id": str(a.id), "name": a.name, "title": a.title, "default": a.kind == "default", "archived": bool(a.archived),
            "model": models.get(str(a.id)) or "", "replies": r.n if r else 0, "failed": int(r.failed or 0) if r else 0,
            "tokens": int(r.tokens or 0) if r else 0, "cost_usd": float(r.cost) if r and r.cost is not None else None,
            "jobs": jobs.get(str(a.id), 0), "last_reply": _iso(r.last) if r else None,
        })  # fmt: skip
    connectors = (await db.execute(select(Connector).where(Connector.user_id == user.id).order_by(Connector.name))).scalars()
    use = (await db.execute(
        select(UsageDaily.day, UsageDaily.feature, UsageDaily.model, UsageDaily.calls, UsageDaily.input_tokens, UsageDaily.cached_tokens, UsageDaily.output_tokens)
        .where(UsageDaily.user_id == user.id, UsageDaily.day >= since.date())
    )).all()  # fmt: skip
    by_day: dict = {}
    by_model: dict = {}
    for u in use:
        for key, table in ((u.day.isoformat(), by_day), ((u.feature, u.model), by_model)):
            row = table.setdefault(key, {"calls": 0, "input": 0, "cached": 0, "output": 0})
            for k, v in (("calls", u.calls), ("input", u.input_tokens), ("cached", u.cached_tokens), ("output", u.output_tokens)):
                row[k] += int(v or 0)
    keys = (await db.execute(select(ModelKey).where(ModelKey.user_id == user.id))).scalars()

    async def count(model, *where):
        return int(await db.scalar(select(func.count()).select_from(model).where(model.user_id == user.id, *where)) or 0)

    return {
        "user": {"id": str(user.id), "email": user.email, "name": user.display_name, "provider": user.primary_provider, "timezone": user.timezone,
                 "created_at": _iso(user.created_at), "suspended": user.suspended_at is not None},
        "days": days,
        "agents": agents,
        "default_model": models.get("user") or "",
        "connectors": [{"name": c.alias or c.name, "provider": c.provider, "kind": c.kind, "enabled": c.enabled, "health": c.health,
                        "problem": _error(c.health_detail) if c.health != "ok" else "", "synced_at": _iso(c.last_synced_at)} for c in connectors],
        # Which services, never the key or its last characters.
        "model_keys": [{"provider": PROVIDERS[k.provider].name if k.provider in PROVIDERS else k.provider, "status": k.status} for k in keys],
        "by_day": [{"day": d, **v} for d, v in sorted(by_day.items())],
        "by_model": sorted(({"feature": f, "model": m, **v} for (f, m), v in by_model.items()), key=lambda r: -(r["input"] + r["output"]))[:20],
        "routines": await count(ScheduledTask, ScheduledTask.status == "active"),
        "workflows": await count(Workflow),
    }  # fmt: skip


def _tools(digest, timing: dict) -> list[dict]:
    """What the reply called, in order: each tool with its time, and how the calls it kept a record of ended."""
    ended: dict[str, list] = {}
    for d in digest if isinstance(digest, list) else []:
        if isinstance(d, dict):
            ended.setdefault(str(d.get("tool")), []).append(d)
    out = []
    for t in timing.get("tools") or []:
        if not isinstance(t, dict) or not t.get("tool"):
            continue
        kept = ended.get(str(t["tool"])) or []
        out.append({"tool": str(t["tool"]), "ms": int(t.get("ms") or 0), **_ending(kept.pop(0) if kept else {})})
    for name, rest in ended.items():  # recorded without a time
        out += [{"tool": name, "ms": None, **_ending(d)} for d in rest]
    return out[:80]


def _ending(d: dict) -> dict:
    return {"status": str(d.get("status") or ""), "error": _error((d.get("facts") or {}).get("error")) if d.get("status") == "error" else ""}


async def activity(db: AsyncSession, user: User, agent_id: str = "", before: datetime | None = None, problems: bool = False) -> dict:
    """Replies and background jobs, latest first: what each one used, called and cost."""
    before = before or datetime.now(timezone.utc) + timedelta(minutes=1)
    meta = ChatMessage.meta
    where = [ChatMessage.user_id == user.id, ChatMessage.role == "assistant", ChatMessage.created_at < before,
             func.coalesce(meta["in_progress"].astext, "false") != "true"]  # fmt: skip
    jobs_where = [AgentJob.user_id == user.id, AgentJob.created_at < before]
    if agent_id:
        where.append(_agent_of() == agent_id)
        jobs_where.append(cast(AgentJob.agent_id, String) == agent_id)
    if problems:
        where.append(func.coalesce(meta["failed"].astext, "false") == "true")
        jobs_where.append(AgentJob.status == "failed")
    rows = (await db.execute(
        select(ChatMessage.id, ChatMessage.created_at, ChatMessage.session_id, _agent_of().label("agent"), meta["usage"].label("usage"),
               meta["performance"].label("performance"), meta["timing"].label("timing"), meta["tool_digest"].label("digest"),
               meta["failed"].astext.label("failed"), meta["stopped"].astext.label("stopped"))
        .join(ChatSession, ChatSession.id == ChatMessage.session_id).where(*where).order_by(ChatMessage.created_at.desc()).limit(PAGE + 1)
    )).all()  # fmt: skip
    jobs = (await db.execute(
        select(AgentJob.id, AgentJob.created_at, AgentJob.session_id, AgentJob.agent_id, AgentJob.kind, AgentJob.role, AgentJob.status, AgentJob.error,
               AgentJob.attempts, AgentJob.parent_id, AgentJob.execution_provider, AgentJob.started_at, AgentJob.finished_at, AgentJob.meta["usage"].label("usage"))
        .where(*jobs_where).order_by(AgentJob.created_at.desc()).limit(PAGE + 1)
    )).all()  # fmt: skip
    steps = dict((await db.execute(select(JobTraceStep.job_id, func.count()).where(JobTraceStep.job_id.in_([j.id for j in jobs])).group_by(JobTraceStep.job_id))).all()) if jobs else {}  # fmt: skip
    names = {str(i): n for i, n in await db.execute(select(WorkspaceAgent.id, WorkspaceAgent.name).where(WorkspaceAgent.user_id == user.id))}
    items = []
    for r in rows:
        timing = r.timing if isinstance(r.timing, dict) else {}
        b = breakdown(timing)
        items.append((r.created_at, {
            "type": "reply", "id": str(r.id), "at": _iso(r.created_at), "chat": str(r.session_id), "agent": names.get(r.agent or "", ""),
            "usage": r.usage if isinstance(r.usage, dict) else None, "performance": r.performance if isinstance(r.performance, dict) else None,
            "status": "failed" if r.failed == "true" else "stopped" if r.stopped not in (None, "", "false") else "done",
            "ms": b["total_ms"], "model_ms": b["model_ms"], "model_calls": b["model_calls"], "connector_ms": b["connector_ms"], "stages": b["stages"],
            "tools": _tools(r.digest, timing),
            "calls": [{k: c.get(k) for k in ("connector", "tool", "ms", "pages", "cached") if c.get(k) is not None} for c in b["calls"]],
        }))  # fmt: skip
    for j in jobs:
        ms = int((j.finished_at - j.started_at).total_seconds() * 1000) if j.finished_at and j.started_at else 0
        items.append((j.created_at, {
            "type": "job", "id": str(j.id), "at": _iso(j.created_at), "chat": str(j.session_id or ""), "agent": names.get(str(j.agent_id), ""),
            "kind": j.kind, "role": j.role, "status": j.status, "error": _error(j.error), "attempts": j.attempts, "ms": ms,
            "helper": j.parent_id is not None, "computer": j.execution_provider or "", "steps": steps.get(j.id, 0),
            "usage": j.usage if isinstance(j.usage, dict) else None,
        }))  # fmt: skip
    items.sort(key=lambda x: x[0], reverse=True)
    more = len(items) > PAGE
    return {"items": [i for _, i in items[:PAGE]], "next": _iso(items[PAGE - 1][0]) if more else None}


async def job_steps(db: AsyncSession, user: User, job_id: uuid.UUID) -> list[dict]:
    rows = (await db.execute(select(JobTraceStep).where(JobTraceStep.job_id == job_id, JobTraceStep.user_id == user.id)
                             .order_by(JobTraceStep.started_at, JobTraceStep.id).limit(300))).scalars()  # fmt: skip
    return [{"tool": s.tool or s.kind, "ms": s.ms, "ok": s.ok, "error": _error(s.error), "at": _iso(s.started_at), "attempt": s.attempt} for s in rows]
