# Checkme scheduled jobs and event processing

## Start with the existing Render services

Keep the existing API on `PROCESS_ROLE=web` and the existing background worker on
`PROCESS_ROLE=worker`. Both use the same application image, Postgres, Redis, credentials
and encryption settings. Render manages the worker separately from the blueprint. Update
the worker environment too, including the API's environment group: a worker without the same
`TOKEN_ENCRYPTION_KEY` and `SESSION_SECRET` can't unlock saved sign-ins, so it refuses to start.
No additional VM is required.

For E2B on demand, set the following on the API and worker, with the E2B API key supplied
through secrets. The numbers below are example limits. Choose them to fit the provider
quota, allowing room for interactive sessions and idle sandboxes.

```dotenv
SERVER_RUNNER_JOBS=false
COMPUTER_PROVIDER=e2b
JOB_POOL=all
JOB_CONCURRENCY=4
WORKFLOW_CONCURRENCY=2
JOB_COMPUTER_LIMIT=4
JOB_COMPUTER_SECONDS=600
DAILY_COMPUTER_SECONDS=900
PRO_DAILY_COMPUTER_SECONDS=3600
```

Leave SERVER_RUNNER_URL and SERVER_RUNNER_TOKEN unset. A configured VM can be enabled
later with those settings and SERVER_RUNNER_JOBS=true. See [server runner](SERVER_RUNNER.md).
Neither selecting a provider nor checking an event reserves a computer. Connector calls
can run without one. A step requiring a computer takes a renewable per-user database lease.
Desktop-only steps, blocked navigation and a known unavailable runner can move to E2B.
A timeout after submitting a VM command has an unknown outcome. Check the effect before
repeating that command. A job can still have external effects even if its worker dies.

Computer limits default to zero (disabled). The Pro override falls back to the default
when unset. The daily usage ledger covers background computer turns, including workflow
steps, in 16 PostgreSQL hash partitions by customer. Time starts at the first computer call
and ends at turn release. Usage is checked at admission and sampled every 15 seconds.
Time crossing midnight counts against the starting UTC day. An interrupted turn may lose
its last sample. The job time watcher runs every 30 seconds. These are soft limits on
background work, not a provider bill or a hard cap on live E2B sandboxes. Interactive chat
uses its existing lifecycle. Keep provider-side spending controls enabled.

## Delivery and recovery

- Task schedulers lock up to 50 due records at a time. An occurrence and the next local
  calendar time commit together. A one-shot schedule is exhausted once dispatched. Check
  the associated job for its outcome. Recurring ticks coalesce during an outstanding
  queued or running job. A manual Run Now keeps its synchronous response.
- A webhook delivery and its job commit together. Workflow triggers use workflow_runs,
  their existing durable step records, and a separate claim token. Use stable event IDs.
- Post-commit Redis notifications are wake hints. Workers also scan every three seconds.
  Jobs carry a new ownership token per attempt and a heartbeat every 20 seconds. Recovery
  checks every 15 seconds for heartbeats older than 90 seconds. Interrupted attempts back
  off before retry. After three attempts a failed job carries meta.dead_letter. Inspect
  its timeline and reconcile external writes before explicitly retrying. Workflow recovery
  retains its separate three-minute stale window and step-level resume policy.
- Database fencing protects job results. It cannot roll back external operations. Retain
  connector idempotency keys and reconcile uncertain sends, charges and deployments.

## Deploys

Render keeps the old worker running for some minutes beside the new one. Each worker notes its build and start time in
Redis on every scan (`app/jobs/handover.py`), and one that sees a newer build alive takes no more jobs or workflow runs.
It finishes what it has. The note expires after 20 seconds, so if the new worker dies the old one carries on.

## Scaling out

Reminders and inbox checks work through everyone who is due (`app/jobs/drain.py`), `NUDGE_PARALLEL_USERS` and
`INBOX_PARALLEL_USERS` at a time (8 each). Users are claimed with SKIP LOCKED, so a second `PROCESS_ROLE=services`
process takes different users. When a round runs out of time the log says "more are waiting; add a background process".
A waiting desktop app holds neither a database nor a Redis connection: one Redis subscription per server wakes it.
Recording a skill by demonstration still lives in one server's memory (`app/skills/service.py`), so with several API
servers its calls must reach the same one.

The first extra replica can run PROCESS_ROLE=executor with JOB_POOL=all alongside the
combined worker. This adds execution slots without duplicating inbox polling or schedules.
For a fully split installation run web, scheduler (tasks and workflow recovery), services
(inbox, channels, watches and other loops), and executor. Keep all four responsibilities
covered. Each process opens its own DB_POOL_SIZE plus DB_MAX_OVERFLOW connections at
most (defaults 20 and 20). Leave server capacity for API traffic and maintenance.

Executor pool combinations:

- all handles every kind.
- interactive plus automation separates chat and delegated work from automations.
- interactive plus connector plus computer splits automations further. First occurrences
  start in connector. Previous computer use routes future runs to computer. This is a
  scheduling hint. Either pool may need computer access. Workflow scans run in all,
  automation or connector. Avoid leaving a pool without consumers.

Run `python -m app.jobs.metrics` from apps/api to read aggregate ready counts, oldest age,
delayed jobs, active jobs, workflow backlog, computer leases and recent dead letters.
Increase replicas when ready age grows across consecutive samples and provider and DB
capacity remain available. A full computer limit or exhausted provider quota calls for
capacity review before adding replicas. Keep a single writable Postgres primary per queue.
Regional routing, managed queue adoption and VM fleets require separate infrastructure
decisions based on observed load.

## Rollout and validation

1. Test startup migrations on a backup. New columns and tables are additive. Prebuild large
   indexes concurrently before startup if index builds would block production writes.
2. Drain old workers before enabling new claims. Old binaries do not enforce lease tokens.
   Avoid mixing old schedulers and new executors. Deploy the same revision to every role.
3. Test a one-shot task, duplicate webhook, approval continuation, stopped worker and
   recovery with Redis unavailable. Check the job timeline and Routines history.
4. For rollback, stop new dispatch, drain queued work and revert all roles together.
   Leave additive database structures in place.
5. For a synchronized scheduling benchmark use a disposable empty pgvector database.
   The test claims due rows and should never point at production. From apps/api run
   `CHECKME_BURST_SIZE=1000 python -m pytest -qs tests/test_jobs_db.py -k synchronized_burst`
   with CHECKME_TEST_DATABASE_URL set. This measures queue insertion only. Measure actual
   model, connector and sandbox latency separately before making capacity commitments.

## Built-in operations on the existing Linux worker

Scheduled and event jobs and their automated workflow steps can call `worker_data`.
It accepts arithmetic, inclusive sums of squares, CSV or flat JSON filtering, grouped
count/sum/average/min/max and small XLSX or text PDF exports. Reports support up to
2,000 rows. PDF text uses Windows-1252. Use the computer for other scripts or formats.
A single numeric print such as `print(sum(i*i for i in range(1,118)))` can be translated
to predefined arithmetic. No customer Python bytecode runs on the worker.

The parent validates ownership, streams at most 10 MiB per upload and stores output
under the current user. A fresh Linux child receives only the operation and input on
stdin, with an empty environment, closed inherited descriptors and no root privileges.
A default-deny seccomp filter blocks file opens, networking and process creation before
reading input. Limits per child are 128 MiB address space, 10 CPU seconds and 1 MiB
serialized output. One slot per worker process serializes calculations and a 30-second
timeout bounds queueing and calculation. These controls apply to this fixed tool only.
They do not make the application container a general-purpose code sandbox.

The job result provider is `builtin` after successful local work unless a computer
was also requested. Worker logs identify the operation and job ID without input data.
The original sandbox path handles unsupported run_code requests. A report upload or
external action is never automatically repeated by the built-in engine.
