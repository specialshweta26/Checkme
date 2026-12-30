from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import TimeoutError as PoolTimeout
from fastapi.middleware.cors import CORSMiddleware

from app.account.appearance import router as appearance_router
from app.desktop.prefs import router as computer_prefs_router
from app.account.routes import router as account_router
from app.agents.routes import router as agents_router
from app.automations.routes import router as automations_router, webhook_router
from app.auth.email import router as email_auth_router
from app.auth.two_step import router as two_step_router
from app.privacy.routes import admin as privacy_admin_router
from app.privacy.routes import router as privacy_router
from app.auth.routes import me_router, router as auth_router
from app.auth.sso import router as sso_router
from app.channels.routes import hub as channels_hub
from app.channels.webhooks import router as channel_webhooks
from app.channels.routes import router as channels_router
from app.chat.routes import router as chat_router
from app.config import get_settings
from app.connectors.routes import router as connectors_router
from app.connectors.deploy_routes import router as deploy_router
from app.model_keys.routes import router as model_keys_router
from app.connectors.github_status import router as github_router
from app.desktop.routes import router as desktop_router
from app.files import router as files_router
from app.db import init_db
from app.inbox.routes import router as inbox_router
from app.memory_engine.routes import router as memory_router
from app.storage import ensure_bucket
from app.skills.routes import router as skills_router
from app.browser_runs.routes import login_router as browser_logins_router
from app.browser_runs.routes import hook_router as browser_hook_router
from app.browser_runs.routes import runs_router as browser_history_router
from app.browser_runs.routes import router as browser_runs_router
from app.tasks.routes import router as tasks_router
from app.quality.routes import router as quality_router
from app.approvals.routes import router as approvals_router
from app.handoffs.routes import router as handoffs_router
from app.budgets.routes import router as budgets_router
from app.agent_browsers.routes import router as agent_browsers_router
from app.today.routes import router as today_router
from app.jobs.routes import router as jobs_router
from app.meetings.routes import router as meetings_router

log = logging.getLogger("assistant")
logging.basicConfig(level=logging.INFO)


async def _reclaim_redis_later() -> None:
    from app.cache import reclaim_if_full

    for delay in (0, 5, 15, 30, 45, 60):
        if delay:
            await asyncio.sleep(delay)
        try:
            out = await asyncio.wait_for(reclaim_if_full(), 15)
        except Exception as vis_exc:  # noqa: BLE001
            log.warning("redis reclaim skipped: %s", vis_exc)
            continue
        if out.get("ok"):
            return


async def _sync_builtins_later() -> None:
    await asyncio.sleep(0.2)
    try:
        from sqlalchemy import select

        from app.connectors.service import sync_builtin
        from app.db import SessionLocal
        from app.models import Connector

        async with SessionLocal() as db:
            rows = (await db.execute(select(Connector).where(Connector.kind == "builtin"))).scalars().all()
            for row in rows:
                try:
                    await sync_builtin(db, row)
                except Exception as vis_exc:  # noqa: BLE001
                    log.warning("builtin sync skipped for %s: %s", row.slug, vis_exc)
                await asyncio.sleep(0)
    except Exception as vis_exc:  # noqa: BLE001
        log.warning("startup connector sync skipped: %s", vis_exc)
    await _resync_reset_mcp()


async def _resync_reset_mcp() -> None:
    """Re-read user MCP servers whose tools the policy migration reset to needs-approval (ToolIndex.policy_v 2), so
    tools the server marks read-only stop asking. Each connector is re-synced once; a failure leaves it asking."""
    try:
        from sqlalchemy import select

        from app.connectors.service import sync_connector
        from app.db import SessionLocal
        from app.models import Connector, ToolIndex

        async with SessionLocal() as db:
            keys = set((await db.execute(select(ToolIndex.server_key).where(ToolIndex.policy_v == 2).distinct())).scalars().all())
            if not keys:
                return
            rows = (
                await db.execute(select(Connector).where(Connector.kind != "builtin", Connector.server_key.in_(keys)))
            ).scalars().all()
            for row in rows:
                try:
                    await sync_connector(db, row)
                except Exception as vis_exc:  # noqa: BLE001
                    log.warning("mcp re-sync after policy reset skipped for %s: %s", row.slug, vis_exc)
                await asyncio.sleep(0)
    except Exception as vis_exc:  # noqa: BLE001
        log.warning("mcp policy re-sync skipped: %s", vis_exc)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await init_db()
    _s = get_settings()
    log.info(
        "computer backend: %s (COMPUTER_PROVIDER=%s, E2B key set=%s, Daytona key set=%s)",
        _s.computer_backend or "none",
        _s.computer_provider or "unset",
        bool(_s.e2b_api_key),
        bool(_s.daytona_api_key),
    )
    try:
        ensure_bucket()
    except Exception as vis_exc:  # noqa: BLE001
        log.warning("object storage not ready: %s", vis_exc)
    from app.agent.memory_worker import start_memory_worker
    from app.security import check_secrets
    from app.memory_engine.learn import start_memory_learner
    from app.memory_engine.consolidate import start_memory_consolidator
    from app.memory_engine.memoryx import start_memoryx_sync
    from app.agent.meter import start_usage_flusher
    from app.loop_watch import watch_loop
    from app.inbox.worker import start_inbox_worker
    from app.inbox.push import start_mail_push
    from app.automations.triggers import start_meeting_triggers
    from app.automations.watches import start_watches
    from app.automations.sources import migrate_watch_keys, source_loop
    from app.channels.mail import start_email_channel
    from app.channels.signal import start_signal_channel
    from app.jobs.worker import start_job_worker
    from app.meetings.bot import start_bot_scheduler
    from app.tasks.scheduler import start_scheduler
    from app.workflows.runner import start_workflow_scheduler
    from app.goals.loop import start_loop as start_goals_loop
    from app.goals.coach import start_coach as start_goal_coach
    from app.nudges.engine import start_nudges

    # "worker" retains the combined deployment. Split installations run scheduler,
    # executor and services independently so adding job capacity never duplicates pollers.
    role = (get_settings().process_role or "all").strip().lower()
    check_secrets(role)
    workers = [
        asyncio.create_task(watch_loop(), name="loop-watch"),
        await start_usage_flusher(),
    ]
    if role in ("all", "web"):
        if _s.watch_encryption_key:
            workers.append(asyncio.create_task(migrate_watch_keys(), name="upgrade-watch-keys"))
        workers.append(asyncio.create_task(_sync_builtins_later(), name="startup-sync"))
        from app.desktop.agent import index_tokens_later

        workers.append(asyncio.create_task(index_tokens_later(), name="desktop-tokens"))
        from app.channels.registry import startup as channels_startup

        workers.append(asyncio.create_task(channels_startup(), name="channels-startup"))
        if get_settings().disk_backup:
            from app.ops.disk_backup import run_once

            workers.append(asyncio.create_task(run_once(), name="disk-backup"))
    from app.jobs import dispatch
    from app.workflows.runner import workflow_worker
    if role not in {"all", "web", "worker", "scheduler", "executor", "services"}:
        raise ValueError("Unknown PROCESS_ROLE")
    if get_settings().job_pool not in {"all", "automation", "interactive", "computer", "connector"}:
        raise ValueError("Unknown JOB_POOL")
    if role in ("all", "worker", "scheduler"):
        workers.extend([await start_scheduler(), await start_workflow_scheduler()])
    if role in ("all", "worker", "executor"):
        if role in ("worker", "executor"):
            from app.jobs.builtin import check_isolation
            workers.append(asyncio.create_task(check_isolation(), name="builtin-isolation-check"))
        workers.extend([await start_job_worker(), asyncio.create_task(dispatch.listen(), name="job-listener")])
        if get_settings().job_pool not in {"interactive", "computer"}:
            workers.append(asyncio.create_task(workflow_worker(), name="workflow-worker"))
    if role in ("all", "worker", "services"):
        from app.inbox.worker import start_wake_listener
        from app.agent import catalog_sync
        from app.ops import tidy
        from app.privacy import incidents

        workers += [
            asyncio.create_task(tidy.loop(), name="tidy-logs"),
            asyncio.create_task(incidents.loop(), name="privacy-reminders"),
            asyncio.create_task(catalog_sync.worker(), name="gateway-metadata-sync"),
            asyncio.create_task(_reclaim_redis_later(), name="redis-reclaim"),
            await start_inbox_worker(),
            await start_mail_push(),
            await start_meeting_triggers(),
            await start_bot_scheduler(),
            await start_watches(),
            asyncio.create_task(source_loop(), name="source-watches"),
            await start_email_channel(),
            await start_signal_channel(),
            await start_memory_worker(),
            await start_memory_learner(),
            await start_memory_consolidator(),
            await start_memoryx_sync(),
            await start_goals_loop(),
            await start_nudges(),
            await start_goal_coach(),
        ]
        if role in ("worker", "services"):
            workers.append(await start_wake_listener())
    log.info("process role: %s (%s background tasks)", role, len(workers))
    cfg = get_settings()
    log.info(
        "oauth google=%s microsoft=%s public_web_url=%s db=%s",
        bool(cfg.google_client_id),
        bool(cfg.microsoft_client_id),
        cfg.public_web_url,
        cfg.database_host,
    )
    try:
        yield
    finally:
        # A deploy stops this process: let chat turns in flight finish first (Render waits up to its shutdown delay).
        from app.chat.routes import finish_running_turns

        try:
            left = await finish_running_turns(get_settings().shutdown_grace_s)
            if left:
                log.warning("shutdown: %s chat turn(s) still running were cut off", left)
        except Exception:  # noqa: BLE001
            log.warning("shutdown: waiting for turns failed", exc_info=True)
        for worker in workers:
            worker.cancel()
        for worker in workers:
            try:
                await worker
            except asyncio.CancelledError:
                pass


app = FastAPI(title="Lumio", lifespan=lifespan)


@app.exception_handler(PoolTimeout)
async def pool_busy(request, exc):
    return JSONResponse({"detail": "Database busy. Please retry shortly."}, status_code=503,
                        headers={"Retry-After": "3", "Cache-Control": "no-store"})


s = get_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=[s.public_web_url, "http://localhost:3000", "tauri://localhost", "https://tauri.localhost"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def lumio_client_kind(request: Request, call_next):
    from app.desktop.client import reset_client_kind, set_client_kind

    token = set_client_kind(request.headers.get("x-lumio-client") or "")
    try:
        return await call_next(request)
    finally:
        reset_client_kind(token)


app.include_router(two_step_router, prefix="/api")
app.include_router(privacy_router, prefix="/api")
app.include_router(privacy_admin_router, prefix="/api")
app.include_router(email_auth_router, prefix="/api")  # before /auth/{provider}/… so these paths win
app.include_router(sso_router, prefix="/api")
app.include_router(auth_router, prefix="/api")
app.include_router(me_router, prefix="/api")
app.include_router(account_router, prefix="/api")
app.include_router(appearance_router, prefix="/api")
app.include_router(computer_prefs_router, prefix="/api")
app.include_router(chat_router, prefix="/api")
app.include_router(agents_router, prefix="/api")
app.include_router(memory_router, prefix="/api")
app.include_router(github_router, prefix="/api")
app.include_router(deploy_router, prefix="/api")
app.include_router(model_keys_router, prefix="/api")
app.include_router(connectors_router, prefix="/api")
app.include_router(tasks_router, prefix="/api")
app.include_router(quality_router, prefix="/api")
app.include_router(approvals_router, prefix="/api")
app.include_router(handoffs_router, prefix="/api")
app.include_router(budgets_router, prefix="/api")
app.include_router(agent_browsers_router, prefix="/api")
app.include_router(today_router, prefix="/api")
app.include_router(meetings_router, prefix="/api")
app.include_router(automations_router, prefix="/api")
app.include_router(webhook_router, prefix="/api")
app.include_router(channels_router, prefix="/api")
app.include_router(channel_webhooks, prefix="/api")
app.include_router(channels_hub, prefix="/api")
app.include_router(jobs_router, prefix="/api")
app.include_router(skills_router, prefix="/api")
app.include_router(browser_runs_router, prefix="/api")
app.include_router(browser_logins_router, prefix="/api")
app.include_router(browser_history_router, prefix="/api")
app.include_router(browser_hook_router, prefix="/api")
app.include_router(inbox_router, prefix="/api")
app.include_router(files_router, prefix="/api")
app.include_router(desktop_router, prefix="/api")
from app.billing.routes import router as billing_router  # noqa: E402

app.include_router(billing_router, prefix="/api")
from app.voice.routes import router as voice_router  # noqa: E402

app.include_router(voice_router, prefix="/api")
from app.admin.routes import me_router as admin_me_router  # noqa: E402
from app.admin.routes import router as admin_router  # noqa: E402

app.include_router(admin_router, prefix="/api")
app.include_router(admin_me_router, prefix="/api")
from app.teams.routes import router as teams_router  # noqa: E402

app.include_router(teams_router, prefix="/api")

from app.workflows.routes import hook_router as workflow_hook_router  # noqa: E402
from app.workflows.routes import router as workflows_router  # noqa: E402

app.include_router(workflows_router, prefix="/api")
app.include_router(workflow_hook_router, prefix="/api")
from app.health.routes import hook_router as health_hook_router, router as health_router  # noqa: E402

app.include_router(health_router, prefix="/api")
app.include_router(health_hook_router, prefix="/api")
from app.api_connections.routes import router as api_connections_router  # noqa: E402

app.include_router(api_connections_router, prefix="/api")
from app.org_knowledge.routes import providers_router as memory_providers_router  # noqa: E402
from app.org_knowledge.routes import router as knowledge_router  # noqa: E402

app.include_router(knowledge_router, prefix="/api")
app.include_router(memory_providers_router, prefix="/api")
from app.goals.routes import router as goals_router  # noqa: E402

app.include_router(goals_router, prefix="/api")
from app.digest.routes import router as digest_router  # noqa: E402

app.include_router(digest_router, prefix="/api")
from app.needs.routes import router as needs_router  # noqa: E402

app.include_router(needs_router, prefix="/api")
from app.nudges.routes import router as nudges_router  # noqa: E402

app.include_router(nudges_router, prefix="/api")


@app.get("/health")
@app.get("/api/health")
async def health():
    import os

    # The commit this process runs (built into the image, or set by Render): shows when a deploy is live.
    return {"ok": True, "commit": (os.environ.get("GIT_COMMIT") or os.environ.get("RENDER_GIT_COMMIT") or "")[:12]}
