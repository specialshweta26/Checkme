"""Workflow builder API (docs/AGENT_BUILDER.md)."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.deps import current_user
from app.models import User, Workflow, WorkflowRun
from app.workflows import runner, service, templates

router = APIRouter(prefix="/workflows", tags=["workflows"])
hook_router = APIRouter(prefix="/workflow-hooks", tags=["workflows"])

MAX_HOOK_BYTES = 64 * 1024
HOOK_RUNS_PER_HOUR = 20


class WorkflowIn(BaseModel):
    name: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=4000)
    mode: str = "sequential"
    steps: list[dict] = Field(default_factory=list)
    merge: dict | None = None
    trigger: dict | None = None
    enabled: bool = True
    options: dict | None = None


class FromTemplateIn(BaseModel):
    template: str = Field(min_length=1, max_length=60)
    name: str | None = Field(default=None, max_length=120)


class DraftIn(BaseModel):
    prompt: str = Field(min_length=1)  # drafting.MAX_PROMPT, with a message people can read
    # The workflow open in the canvas, with its unsaved edits: the answer is then a changed version, not saved.
    current: WorkflowIn | None = None


class RunIn(BaseModel):
    input: str = Field(default="", max_length=20000)


def _bad(exc: Exception) -> HTTPException:
    if isinstance(exc, LookupError):
        return HTTPException(404, str(exc).strip("'\"") or "Not found.")
    if isinstance(exc, runner.RunLimit):
        return HTTPException(429, str(exc))
    if isinstance(exc, runner.NotSaved):
        return HTTPException(409, str(exc))
    return HTTPException(400, str(exc))


def _with_secret(payload: dict, secret: str | None) -> dict:
    if secret:
        payload["webhook_secret"] = secret  # shown once; only its hash is stored
    return payload


@router.get("")
async def list_workflows(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    return {"workflows": await service.list_for(db, user)}


@router.get("/templates")
async def list_templates(user: User = Depends(current_user)):
    return {"templates": templates.catalogue(), "categories": list(templates.CATEGORIES)}


@router.post("")
async def create_workflow(body: WorkflowIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    data = body.model_dump()
    if data.get("merge") is None:
        data.pop("merge")
    try:
        row, secret = await service.create(db, user, data)
    except service.WorkflowError as exc:
        raise _bad(exc) from exc
    return _with_secret(service.serialize(row), secret)


@router.post("/from-template")
async def create_from_template(body: FromTemplateIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        data = service.template_body(body.template)
        if body.name:
            data["name"] = body.name
        row, secret = await service.create(db, user, data, template_key=body.template)
    except service.WorkflowError as exc:
        raise _bad(exc) from exc
    return _with_secret(service.serialize(row), secret)


@router.get("/plugins")
async def step_plugins(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """What this user's agent steps can plug in: agents, tools, databases, APIs, knowledge, channels and model keys."""
    from app.model_keys import service as model_keys
    from app.workflows import plugins

    models = await model_keys.overview(db, user)
    return {
        **await plugins.catalog(db, user),
        "models": [{k: key.get(k) for k in ("id", "label", "hint", "provider", "models")}
                   for key in models["keys"] if key.get("runs") and key.get("status") == "ok"],
        "agent_models": {aid: (c.get("agent") or {}).get("model") or "" for aid, c in models["agents"].items()},
        "default_model": (models["choices"].get("agent") or {}).get("model") or "",
    }  # fmt: skip


@router.post("/draft")
async def draft_workflow(body: DraftIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """A workflow from a sentence. New ones are saved as a proposal (off until turned on); with ``current`` the changed
    workflow is only returned, for the canvas to show before it is saved."""
    from app.cache import rate_limited
    from app.workflows import drafting

    if await rate_limited(f"wf-draft:{user.id}", drafting.PER_HOUR, 3600):
        raise HTTPException(429, "That's a lot of drafts in an hour. Try again a little later.")
    try:
        if body.current is not None:
            return await drafting.draft(db, user, body.prompt, body.current.model_dump())
        row, summary, needs = await drafting.create(db, user, body.prompt)
    except (drafting.DraftError, service.WorkflowError) as exc:
        raise _bad(exc) from exc
    return {"workflow": service.serialize(row), "summary": summary, "needs": needs}


@router.get("/stats")
async def workflow_stats(days: int = 7, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Run counts per workflow and status for the dashboard (succeeded, failed, needs_approval, …)."""
    return {"days": max(1, min(days, 90)), "counts": await service.run_counts(db, user, days)}


@router.post("/import")
async def import_workflow(body: dict = Body(...), user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Create a workflow from exported JSON ({"workflow": <export>})."""
    from app.workflows import portable

    agents = await _agents(db, user)
    try:
        data = portable.import_body(body.get("workflow"), agents)
        row, secret = await service.create(db, user, data)
    except (ValueError, service.WorkflowError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return _with_secret(service.serialize(row, service._tz(user)), secret)


async def _agents(db: AsyncSession, user: User) -> list:
    from app.models import WorkspaceAgent

    return list((await db.execute(select(WorkspaceAgent).where(WorkspaceAgent.user_id == user.id))).scalars())


@router.post("/runs/{run_id}/decision")
async def decide_run(run_id: str, body: dict = Body(default={}), user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Approve or decline a run that waits for approval before it starts (options.approve_before_run)."""
    try:
        run = await service.get_run(db, user, run_id)
        action = body.get("api_action")
        if action is None:
            run = await runner.decide_start(db, user, run, bool(body.get("approve")))
        else:
            from app.workflows import http_api
            await db.refresh(run, with_for_update=True)
            expected = "failed" if action == "retry" else "waiting_approval"
            meta = run.meta or {}
            if run.user_id != user.id or run.status != expected:
                raise ValueError("This API run cannot resume from that state.")
            if await runner.active_runs(db, user.id) >= runner.MAX_ACTIVE_PER_USER:
                raise runner.RunLimit("Wait for an active workflow to finish.")
            run.steps = http_api.resume(run.steps, action, body.get("review_id"))
            run.status = "queued"
            run.error = ""
            run.finished_at = None
            run.heartbeat_at = datetime.now(timezone.utc)
            run.meta = {**meta, "api_action": action, "api_at": run.heartbeat_at.isoformat()}
            await db.commit()
            await db.refresh(run)
    except LookupError as exc:
        raise _bad(exc) from exc
    except runner.RunLimit as exc:
        raise HTTPException(429, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if run.status == "queued":
        runner.start_in_background(run.id)
    return service.serialize_run(run)


@router.get("/runs/{run_id}")
async def get_run(run_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        run = await service.get_run(db, user, run_id)
    except LookupError as exc:
        raise _bad(exc) from exc
    return service.serialize_run(run)


@router.get("/{wf_id}")
async def get_workflow(wf_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        row = await service.get_owned(db, user, wf_id)
    except LookupError as exc:
        raise _bad(exc) from exc
    return service.serialize(row)


@router.patch("/{wf_id}")
async def patch_workflow(wf_id: str, request: Request, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        body = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(400, "Body must be JSON.") from exc
    if not isinstance(body, dict):
        raise HTTPException(400, "Body must be a JSON object.")
    allowed = {"name", "description", "mode", "steps", "merge", "trigger", "enabled", "options", "notes"}
    body = {k: v for k, v in body.items() if k in allowed}
    try:
        row = await service.get_owned(db, user, wf_id)
        row, secret = await service.update(db, user, row, body)
    except (LookupError, service.WorkflowError) as exc:
        raise _bad(exc) from exc
    return _with_secret(service.serialize(row), secret)


@router.delete("/{wf_id}")
async def delete_workflow(wf_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        row = await service.get_owned(db, user, wf_id)
    except LookupError as exc:
        raise _bad(exc) from exc
    await service.delete_workflow(db, row)
    return {"ok": True}


@router.post("/{wf_id}/enable")
async def enable_workflow(wf_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Turn on a proposal from the canvas: the same as Save & enable on its card in chat, by the signed-in user."""
    try:
        row = await service.get_owned(db, user, wf_id)
        row, secret = await service.enable_proposal(db, user, row)
    except (LookupError, service.WorkflowError) as exc:
        raise _bad(exc) from exc
    return _with_secret(service.serialize(row), secret)


@router.get("/{wf_id}/export")
async def export_workflow(wf_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """The workflow as portable JSON, without secrets, run history or this account's ids."""
    from app.workflows import portable

    try:
        row = await service.get_owned(db, user, wf_id)
    except LookupError as exc:
        raise _bad(exc) from exc
    return portable.export_spec(row, await _agents(db, user))


@router.post("/{wf_id}/webhook-secret")
async def new_webhook_secret(wf_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        row = await service.get_owned(db, user, wf_id)
    except LookupError as exc:
        raise _bad(exc) from exc
    if (row.trigger or {}).get("type") != "webhook":
        raise HTTPException(400, "This workflow isn't started by a webhook.")
    secret = await service.rotate_secret(db, row)
    return {"webhook_url": service.webhook_url(row.id), "webhook_secret": secret}


@router.post("/{wf_id}/run")
async def run_workflow(wf_id: str, body: RunIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        row = await service.get_owned(db, user, wf_id)
        run = await runner.create_run(db, user, row, trigger="manual", run_input=body.input)
    except (LookupError, runner.RunLimit, runner.NotSaved) as exc:
        raise _bad(exc) from exc
    runner.start_in_background(run.id)
    return service.serialize_run(run)


@router.get("/{wf_id}/runs")
async def list_runs(wf_id: str, limit: int = 30, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        row = await service.get_owned(db, user, wf_id)
    except LookupError as exc:
        raise _bad(exc) from exc
    return {"runs": await service.list_runs(db, user, row, limit)}


# ---------------------------------------------------------------- webhook trigger (no session; the secret is the key)


@hook_router.post("/{wf_id}")
async def receive_hook(
    wf_id: str,
    request: Request,
    secret: str = Header(default="", alias="X-Lumio-Secret"),
    legacy_secret: str = Header(default="", alias="X-Checkme-Secret"),
    event_id: str = Header(default="", alias="X-Event-Id"),
    idempotency_key: str = Header(default="", alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_db),
):
    raw = await request.body()
    if len(raw) > MAX_HOOK_BYTES:
        raise HTTPException(413, f"Payload exceeds {MAX_HOOK_BYTES} bytes.")
    try:
        uid = uuid.UUID(wf_id)
    except ValueError as exc:
        raise HTTPException(404, "Workflow not found.") from exc
    row = await db.get(Workflow, uid)
    # The same answer for a missing workflow and a wrong secret, so a caller learns nothing.
    if (
        row is None
        or (row.trigger or {}).get("type") != "webhook"
        or not service.secret_matches(secret or legacy_secret, row.webhook_secret_hash)
    ):
        raise HTTPException(404, "Workflow not found.")
    if not row.enabled:
        raise HTTPException(409, "This workflow is turned off.")
    text = raw.decode("utf-8", errors="replace").strip()
    try:
        text = json.dumps(json.loads(text), ensure_ascii=False, indent=1) if text else ""
    except json.JSONDecodeError:
        pass  # plain text is fine too
    await db.execute(select(Workflow.id).where(Workflow.id == row.id).with_for_update())
    key = (event_id or idempotency_key).strip()[:200]
    if key:
        dup = (
            await db.execute(
                select(WorkflowRun.id).where(
                    WorkflowRun.workflow_id == row.id, WorkflowRun.meta["event_id"].astext == key
                )
            )
        ).scalars().first()
        if dup is not None:
            return {"accepted": True, "duplicate": True, "run_id": str(dup)}
    hour_ago = datetime.now(timezone.utc) - timedelta(hours=1)
    recent = (
        await db.execute(
            select(func.count())
            .select_from(WorkflowRun)
            .where(WorkflowRun.workflow_id == row.id, WorkflowRun.trigger == "webhook", WorkflowRun.created_at >= hour_ago)
        )
    ).scalar() or 0
    if recent >= HOOK_RUNS_PER_HOUR:
        raise HTTPException(429, f"This workflow ran {HOOK_RUNS_PER_HOUR} times from webhooks in the last hour.")
    user = await db.get(User, row.user_id)
    if user is None:
        raise HTTPException(404, "Workflow not found.")
    try:
        run = await runner.create_run(db, user, row, trigger="webhook", run_input=text, meta={"event_id": key} if key else {})
    except runner.RunLimit as exc:
        raise _bad(exc) from exc
    runner.start_in_background(run.id)
    return {"accepted": True, "duplicate": False, "run_id": str(run.id), "status": run.status}
