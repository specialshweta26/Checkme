"""Running workflows for real: each step is a turn of a Lumio agent (`run_deep_agent`) in its own conversation, runs
happen in the background, and a scheduler starts scheduled workflows (docs/AGENT_BUILDER.md)."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update

from app.db import SessionLocal
from app.models import ChatMessage, ChatSession, User, Workflow, WorkflowRun, WorkspaceAgent
from app.security import random_token
from app.workflows import engine, service

log = logging.getLogger(__name__)

MAX_ACTIVE_PER_USER = 3
SCHEDULER_EVERY_S = 30
STALE_AFTER = timedelta(hours=2)
APPROVAL_EXPIRES = timedelta(days=3)
_tasks: set[asyncio.Task] = set()


class RunLimit(RuntimeError):
    pass


def _meter(kind: str, user_id) -> None:
    try:
        from app.agent import meter

        meter.count(kind, 1, user_id=user_id, feature="workflows")
    except Exception:  # noqa: BLE001 - metering never breaks a run
        log.debug("workflow meter failed", exc_info=True)


async def _agent_for(db, user: User, agent_id) -> WorkspaceAgent:
    from app.agents.service import ensure_default_agent

    if agent_id:
        row = await db.get(WorkspaceAgent, uuid.UUID(str(agent_id)))
        if row is not None and row.user_id == user.id:
            return row
    return await ensure_default_agent(db, user)


async def _hold(db, user, agent, sess, wf_name: str, step_name: str, prompt: str, text: str, pending: list) -> str | None:
    """An action that needs approval parks a background job on the step's conversation, like a routine does."""
    from app.jobs import service as jobs

    cards = [p for p in pending if isinstance(p, dict) and p.get("token")]
    if not cards:
        return None
    job = jobs.new_job(
        user.id,
        agent=agent,
        prompt=prompt,
        title=f"Workflow · {wf_name} · {step_name}"[:200],
        role="worker",
        kind="scheduled",
        session_id=sess.id,
        history=[],
    )
    job.status = "running"
    job.meta = {**(job.meta or {}), "workflow": True}
    db.add(job)
    for ev in jobs.apply_outcome(job, prompt, {"text": text, "pending_confirms": cards}):
        db.add(ev)
    agent.unread = True
    return str(job.id)


def capped(run_step, limit: int):
    """A workflow's budget.turns_per_run: agent turns (steps, items, retries, delegations) one run may take."""
    used = {"n": 0}

    async def run(step: dict, prompt: str, *, untrusted: bool) -> dict:
        if used["n"] >= limit:
            raise RuntimeError(f"This run reached its budget of {limit} agent turns, so this step didn't run.")
        used["n"] += 1
        return await run_step(step, prompt, untrusted=untrusted)

    return run


def make_step_runner(user_id, wf_name: str):
    """run_step for the engine. Each step gets its own database session, so parallel branches don't share one."""

    async def run_step(step: dict, prompt: str, *, untrusted: bool) -> dict:
        from app.agent.deep import run_deep_agent

        async with SessionLocal() as db:
            user = await db.get(User, user_id)
            if user is None:
                raise RuntimeError("User is missing.")
            agent = await _agent_for(db, user, step.get("agent_id"))
            from app.budgets import service as budgets

            if budgets.limits(agent):
                st = await budgets.status(db, agent)
                if st.get("over"):
                    raise RuntimeError(budgets.over_text(agent, st) + " Raise the budget in its About panel, under Limits.")
            sess = ChatSession(
                user_id=user.id,
                title=f"Workflow · {wf_name} · {step.get('name') or 'Step'}"[:200],
                state={"workflow": True},
                agent_id=agent.id,
            )
            db.add(sess)
            await db.flush()
            request_id = random_token(12)
            _meter("workflow:steps", user.id)
            from app.workflows.scope import STEP_SCOPE

            scope_token = STEP_SCOPE.set(dict(step.get("scope") or {}) or None)
            # Plain values: after a rollback the ORM objects can't be read without a query.
            sess_id, sess_title, agent_id, uid = sess.id, sess.title, agent.id, user.id
            try:
                result = await run_deep_agent(
                    db, user, sess.id, request_id, [], prompt,
                    auto_confirm=True, workspace_agent=agent, untrusted_input=untrusted,
                )  # fmt: skip
            except Exception as exc:  # noqa: BLE001 - keep the conversation so run history can link to it
                await db.rollback()
                why = (str(exc) or type(exc).__name__)[:800]
                async with SessionLocal() as keep:
                    keep.add(ChatSession(id=sess_id, user_id=uid, title=sess_title, state={"workflow": True}, agent_id=agent_id))
                    await keep.flush()
                    keep.add(ChatMessage(session_id=sess_id, user_id=uid, role="user", content=prompt, request_id=request_id))
                    keep.add(ChatMessage(session_id=sess_id, user_id=uid, role="assistant", content=f"This workflow step failed: {why}",
                                         request_id=request_id, meta={"workflow": True, "error": True}))  # fmt: skip
                    await keep.commit()
                raise engine.StepFailed(why, str(sess_id)) from exc
            finally:
                STEP_SCOPE.reset(scope_token)
            text = (result.get("text") or "").strip() or "Done."
            pending = result.get("pending_confirms") or []
            job_id = await _hold(db, user, agent, sess, wf_name, step.get("name") or "Step", prompt, text, pending)
            db.add(ChatMessage(session_id=sess.id, user_id=user.id, role="user", content=prompt, request_id=request_id))
            db.add(
                ChatMessage(
                    session_id=sess.id, user_id=user.id, role="assistant", content=text, request_id=request_id,
                    meta={"used_tools": result.get("used_tools") or [], "workflow": True},
                )
            )  # fmt: skip
            await db.commit()
            from app.agent import outcome

            report = outcome.incomplete_of(result)
            if report is None and result.get("question") and not pending:
                # Nobody is in a workflow run to answer mid-way: the question becomes the reason it couldn't finish.
                q = result["question"]
                report = {"root_cause": f"Needs an answer: {q.get('question') if isinstance(q, dict) else q}",
                          "tried": [], "next_step": "Put the answer in the workflow's instruction or input and run it again."}  # fmt: skip
            return {
                "incomplete": report,
                "text": text,
                "used_tools": [str(t) for t in (result.get("used_tools") or [])],
                "pending": bool(job_id),
                "job": job_id,
                "session_id": str(sess.id),
                "agent_id": str(agent.id),
            }

    return run_step


def make_decider(user_id):
    """decide() for router and supervisor workflows: one small-model JSON call with the user's own model choice."""

    async def decide(messages: list[dict]) -> dict:
        from app import llm_gateway
        from app.llm import chat_complete, small_model

        async with SessionLocal() as db:
            user = await db.get(User, user_id)
            tokens = await llm_gateway.enter(db, user)
        try:
            _meter("workflow:decisions", user_id)
            resp = await asyncio.wait_for(
                chat_complete(messages, response_format={"type": "json_object"}, max_tokens=600, model=small_model()), 60
            )
        finally:
            llm_gateway.leave(tokens)
        raw = resp.choices[0].message.content if hasattr(resp, "choices") else str(resp)
        # Models sometimes add a second object or a note after the JSON: take the first object, not all-or-nothing.
        out = engine.parse_json(raw or "")
        if not isinstance(out, dict):
            raise ValueError("the decision wasn't a JSON object")
        return out

    return decide


async def active_runs(db, user_id) -> int:
    return int(
        (
            await db.execute(
                select(func.count())
                .select_from(WorkflowRun)
                .where(WorkflowRun.user_id == user_id, WorkflowRun.status.in_(("queued", "running")))
            )
        ).scalar()
        or 0
    )


async def create_run(db, user: User, wf: Workflow, *, trigger: str, run_input: str, meta: dict | None = None) -> WorkflowRun:
    # A run that something other than the user started waits for their OK when the workflow asks for that.
    hold = trigger != "manual" and bool((wf.options or {}).get("approve_before_run"))
    cap = int(((wf.options or {}).get("budget") or {}).get("runs_per_day") or 0)
    if cap:
        day = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        today = (
            await db.execute(
                select(func.count()).select_from(WorkflowRun).where(
                    WorkflowRun.workflow_id == wf.id, WorkflowRun.created_at >= day,
                    WorkflowRun.status.notin_(("declined", "expired")),
                )
            )
        ).scalar() or 0  # fmt: skip
        if today >= cap:
            raise RunLimit(f'"{wf.name}" has used its {cap} runs for today (its budget). It can run again tomorrow (UTC).')
    if not hold and await active_runs(db, user.id) >= MAX_ACTIVE_PER_USER:
        raise RunLimit(f"{MAX_ACTIVE_PER_USER} workflow runs are already going. Try again when one finishes.")
    spec = {"name": wf.name, "mode": wf.mode, "steps": wf.steps, "merge": wf.merge}
    turns = int(((wf.options or {}).get("budget") or {}).get("turns_per_run") or 0)
    if turns:
        spec["turns_per_run"] = turns
    if (wf.options or {}).get("memory") and wf.notes:
        spec["notes"] = list(wf.notes)
    run = WorkflowRun(
        workflow_id=wf.id,
        user_id=user.id,
        trigger=trigger,
        status="awaiting_approval" if hold else "queued",
        input=(run_input or "")[:20000],
        steps=engine.new_records(spec),
        meta={**(meta or {}), "spec": spec},
    )
    db.add(run)
    wf.last_run_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(run)
    return run


async def execute_run(run_id, *, run_step=None, decide=None) -> None:
    """Run one queued run to the end, saving each step's progress as it goes."""
    async with SessionLocal() as db:
        run = await db.get(WorkflowRun, run_id)
        if run is None or run.status not in ("queued",):
            return
        spec = dict((run.meta or {}).get("spec") or {})
        run.status = "running"
        run.started_at = datetime.now(timezone.utc)
        await db.commit()
        user_id, trigger, run_input, wf_id = run.user_id, run.trigger, run.input or "", run.workflow_id
        _meter("workflow:runs", user_id)

        async def on_change(steps: list[dict]) -> None:
            await db.execute(update(WorkflowRun).where(WorkflowRun.id == run_id).values(steps=[dict(s) for s in steps]))
            await db.commit()

        step_runner = run_step or make_step_runner(user_id, spec.get("name") or "Workflow")
        if spec.get("turns_per_run"):
            step_runner = capped(step_runner, int(spec["turns_per_run"]))
        try:
            result = await engine.execute(
                spec,
                run_input,
                run_step=step_runner,
                on_change=on_change,
                # Webhook payloads are third-party; notes are summaries of earlier outputs, which may quote the web.
                untrusted_input=trigger in service.UNTRUSTED_TRIGGERS or bool(spec.get("notes")),
                records=[dict(s) for s in (run.steps or [])],
                decide=decide or make_decider(user_id),
            )
        except Exception as exc:  # noqa: BLE001
            log.exception("workflow run %s failed", run_id)
            result = {"status": "failed", "output": "", "error": str(exc)[:800] or type(exc).__name__, "steps": None}
        values = {
            "status": result["status"],
            "output": (result.get("output") or "")[:20000],
            "error": (result.get("error") or "")[:2000],
            "finished_at": datetime.now(timezone.utc),
        }
        if result.get("steps") is not None:
            values["steps"] = [dict(s) for s in result["steps"]]
        await db.execute(update(WorkflowRun).where(WorkflowRun.id == run_id).values(**values))
        await db.commit()
        if result["status"] == "succeeded" and result.get("output"):
            await remember(wf_id, run_id, spec.get("name") or "Workflow", result["output"], decide=decide or make_decider(user_id))
        await send_results(run_id)


async def send_results(run_id, *, transport=None) -> list:
    """Deliver a finished run where its workflow asks (app/workflows/deliver.py). Never fails the run."""
    from app.workflows import deliver

    try:
        async with SessionLocal() as db:
            run = await db.get(WorkflowRun, run_id)
            wf = await db.get(Workflow, run.workflow_id) if run is not None else None
            opts = dict(((wf.options or {}).get("deliver") or {}) if wf is not None else {})
            if not opts or wf is None:
                return []
            user = await db.get(User, run.user_id)
            fin = run.finished_at.isoformat() if run.finished_at else None
            sent = await deliver.deliver(
                opts, user, {"id": wf.id, "name": wf.name},
                {"id": run.id, "status": run.status, "trigger": run.trigger, "output": run.output, "error": run.error, "finished_at": fin},
                transport=transport,
            )  # fmt: skip
            if sent:
                run.meta = {**(run.meta or {}), "deliveries": sent}
                await db.commit()
            return sent
    except Exception:  # noqa: BLE001
        log.info("workflow run %s: delivery failed", run_id, exc_info=True)
        return []


async def decide_start(db, user: User, run: WorkflowRun, approve: bool) -> WorkflowRun:
    """The user's answer to a run waiting for approval before it starts."""
    if run.status != "awaiting_approval":
        raise ValueError("This run isn't waiting for approval.")
    if not approve:
        run.status = "declined"
        run.finished_at = datetime.now(timezone.utc)
        run.error = "You declined this run."
        await db.commit()
        return run
    if await active_runs(db, user.id) >= MAX_ACTIVE_PER_USER:
        raise RunLimit(f"{MAX_ACTIVE_PER_USER} workflow runs are already going. Approve this one when one finishes.")
    run.status = "queued"
    run.meta = {**(run.meta or {}), "approved_at": datetime.now(timezone.utc).isoformat()}
    await db.commit()
    await db.refresh(run)
    return run


async def remember(workflow_id, run_id, name: str, output: str, *, decide) -> list | None:
    """Update the workflow's notes from a finished run when its memory is on. Never fails the run."""
    try:
        async with SessionLocal() as db:
            wf = await db.get(Workflow, workflow_id)
            if wf is None or not (wf.options or {}).get("memory"):
                return None
            plan = await decide(engine.notes_messages(name, list(wf.notes or []), output))
            raw = plan.get("notes") if isinstance(plan, dict) else None
            if not isinstance(raw, list):
                return None
            now = datetime.now(timezone.utc).isoformat()
            wf.notes = [{"text": str(t)[:300], "at": now, "run_id": str(run_id)} for t in raw if str(t).strip()][: service.MAX_NOTES]
            await db.commit()
            return wf.notes
    except Exception:  # noqa: BLE001
        log.info("workflow notes not updated for %s", workflow_id, exc_info=True)
        return None


async def linked_workflow(db, row) -> Workflow | None:
    """The workflow an automation starts, if it is a workflow's mail, meeting or page trigger."""
    found = (
        await db.execute(
            select(Workflow).where(Workflow.user_id == row.user_id, Workflow.options["automation_id"].astext == str(row.id))
        )
    ).scalars().first()
    return found


async def linked_automation_ids(db, user_id) -> set[int]:
    rows = (
        await db.execute(select(Workflow.options["automation_id"].astext).where(Workflow.user_id == user_id, Workflow.options.has_key("automation_id")))
    ).scalars().all()
    return {int(r) for r in rows if r and str(r).isdigit()}


async def queue_from_automation(db, row, wf: Workflow, event_id: str, prompt: str) -> dict:
    """Start a run of `wf` for one mail, meeting or page event, once per event."""
    kind = row.trigger_type
    key = f"{kind}:{event_id}"[:255]
    seen = (
        await db.execute(select(WorkflowRun.id).where(WorkflowRun.workflow_id == wf.id, WorkflowRun.meta["event_id"].astext == key))
    ).scalar()
    if seen is not None:
        return {"accepted": True, "duplicate": True, "run_id": str(seen)}
    if not wf.enabled:
        return {"accepted": False, "duplicate": False, "reason": "workflow is off"}
    user = await db.get(User, wf.user_id)
    try:
        run = await create_run(db, user, wf, trigger=kind, run_input=prompt, meta={"event_id": key})
    except RunLimit:
        log.info("workflow %s: %s event skipped, too many active runs", wf.id, kind)
        return {"accepted": False, "duplicate": False, "reason": "too many active runs"}
    if run.status == "queued":
        start_in_background(run.id)
    return {"accepted": True, "duplicate": False, "run_id": str(run.id), "status": run.status}


def start_in_background(run_id) -> None:
    task = asyncio.create_task(execute_run(run_id), name=f"workflow-run-{run_id}")
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


# ---------------------------------------------------------------- scheduler


async def fail_interrupted() -> int:
    """Runs left queued or running by a restart can't finish; mark them failed so they don't block new runs."""
    cutoff = datetime.now(timezone.utc) - STALE_AFTER
    async with SessionLocal() as db:
        res = await db.execute(
            update(WorkflowRun)
            .where(WorkflowRun.status.in_(("queued", "running")), WorkflowRun.created_at < cutoff)
            .values(status="failed", error="The run was interrupted (the server restarted). Run it again.",
                    finished_at=datetime.now(timezone.utc))
        )  # fmt: skip
        expired = await db.execute(
            update(WorkflowRun)
            .where(WorkflowRun.status == "awaiting_approval", WorkflowRun.created_at < datetime.now(timezone.utc) - APPROVAL_EXPIRES)
            .values(status="expired", error="Nobody approved this run within 3 days.", finished_at=datetime.now(timezone.utc))
        )  # fmt: skip
        await db.commit()
        return int(res.rowcount or 0) + int(expired.rowcount or 0)


async def tick() -> int:
    now = datetime.now(timezone.utc)
    started: list = []
    async with SessionLocal() as db:
        rows = (
            await db.execute(
                select(Workflow)
                .where(Workflow.enabled.is_(True), Workflow.next_run_at.is_not(None), Workflow.next_run_at <= now)
                .order_by(Workflow.next_run_at)
                .limit(10)
                .with_for_update(skip_locked=True)
            )
        ).scalars().all()
        for wf in rows:
            user = await db.get(User, wf.user_id)
            wf.next_run_at = service.next_run(wf.trigger or {}, service._tz(user) if user else service.ZoneInfo("UTC"))
            if user is None:
                wf.enabled = False
                continue
            try:
                run = await create_run(db, user, wf, trigger="schedule", run_input="")
                started.append(run.id)
            except RunLimit:
                log.info("workflow %s skipped: user has too many active runs", wf.id)
        await db.commit()
    for rid in started:
        start_in_background(rid)
    return len(started)


async def scheduler_loop() -> None:
    await asyncio.sleep(6)
    while True:
        try:
            await fail_interrupted()
            await tick()
        except Exception:  # noqa: BLE001
            log.exception("workflow scheduler tick failed")
        await asyncio.sleep(SCHEDULER_EVERY_S)


async def start_workflow_scheduler() -> asyncio.Task:
    return asyncio.create_task(scheduler_loop(), name="workflow-scheduler")
