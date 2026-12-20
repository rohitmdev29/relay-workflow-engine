# Relay 3.0 — Current Engineering Review

Review basis: unified FastAPI + SQLAlchemy release assembled from the supplied Relay source tree. See `reports/verification_report.md` for executed checks and `MIGRATION_STATUS.md` for deployment limitations.

## Executive summary

Relay now has one public API stack: FastAPI. SQLAlchemy 2.0 and Alembic own both the control-plane tables and the durable workflow execution tables. The original executor and node handlers remain in place but their repository/transaction calls are routed through `relay/sqlalchemy_db.py` into `engine_*` tables. Flask is removed from runtime requirements and is no longer an HTTP entry point.

The release includes workflow authoring/publishing, manual and webhook triggers, run detail/cancellation, approval decisions, a browser console, durable worker execution, leases/fencing, retries, crash recovery, AI nodes, SSRF defenses, action-specific approvals, backups/restores, retention, legacy SQLite import and Windows/Docker instructions.

## Architecture at a glance

1. `app/main.py` builds the FastAPI application and serves `/console`, `/docs` and `/health`.
2. `app/api/routes.py` handles JWT auth, role checks, workflow management, webhook secret rotation, run lifecycle and approval decisions.
3. `app/core/database.py` creates the SQLAlchemy engine and request-scoped ORM sessions; SQLite connections enable foreign keys, WAL and busy timeout.
4. `app/models/entities.py` defines control-plane `User` and `Workflow` ORM entities.
5. `app/models/engine_tables.py` defines durable execution tables using SQLAlchemy Core metadata.
6. Alembic revisions `0001`–`0003` create and adopt the schema.
7. `relay/sqlalchemy_db.py` adapts the original executor repository interface to SQLAlchemy Core and the `engine_*` tables.
8. `relay/engine/worker.py` claims durable jobs, renews leases and runs the executor.
9. `relay/engine/executor.py` owns the state machine and persists step attempts/results/routing.
10. `relay/engine/nodes.py` implements HTTP, AI, condition, delay, approval, notify and order-action nodes.
11. `relay/world.py`, `relay/ai/provider.py` and `relay/guardrails.py` implement external HTTP, AI provider integration and untrusted-input protections.

## Important design decisions

- API workflow definitions and engine snapshots are separate: `api_workflows` holds ownership/editable definition state; `engine_workflows` holds the execution-facing published definition and webhook secret.
- Each run stores an immutable snapshot so later edits cannot change an active run.
- A job lease token fences writes from stale workers. PostgreSQL uses `FOR UPDATE SKIP LOCKED`; SQLite development uses `BEGIN IMMEDIATE`.
- Every side-effecting step reuses a stable idempotency key across retries and crash recovery. Exactly-once external effects depend on the downstream service honoring that key.
- A sensitive approval stores a SHA-256 fingerprint over the exact resolved action and parameters. It is bound to one step ID when used; the same step can resume after a crash but a later loop iteration cannot reuse the approval.
- Outbound HTTP nodes validate allow-listed hosts and public DNS answers, pin the selected address and refuse redirects.
- AI output is schema-validated; prompt-injection defenses treat fetched/customer text as untrusted input.

## File-by-file map

### FastAPI application (`app/`)

- `app/main.py` — application construction, production secret checks, CORS, `/console`, `/health`.
- `app/api/routes.py` — bootstrap/login, users, workflow create/list/read/publish, webhook-secret rotation, run enqueue/list/read/cancel, webhook ingress and approval list/decision.
- `app/core/config.py` — Pydantic settings loaded from environment and `.env`.
- `app/core/database.py` — SQLAlchemy engine, SQLite pragmas, session dependency.
- `app/core/security.py` — JWT bearer tokens, Argon2 password hashing and role hierarchy.
- `app/models/entities.py` — `User` and API `Workflow` ORM models.
- `app/models/engine_tables.py` — Core tables and indexes for engine workflows, runs, steps, approvals and jobs.
- `app/schemas/api.py` — Pydantic request/response contracts.
- `app/worker.py` — dedicated worker process entry point.
- `app/maintenance.py` — SQLAlchemy-aware SQLite/PostgreSQL backup, restore and terminal-run pruning.
- `app/static/console.html` — small browser console using the FastAPI endpoints.

### Workflow engine (`relay/`)

- `relay/definition.py` — normalize and validate workflow graph definitions, node parameters and references.
- `relay/templates.py` — safe template extraction and resolution; no code evaluation or recursive re-expansion.
- `relay/store.py` — repository operations for workflows, runs, steps, approvals and transitions.
- `relay/queue.py` — enqueue, claim, renew, fencing, complete, reschedule and queue depth.
- `relay/sqlalchemy_db.py` — SQLAlchemy adapter for the executor repository API.
- `relay/engine/worker.py` — worker polling, lease heartbeat, worker startup and drain helper.
- `relay/engine/executor.py` — durable execution state machine, retry scheduling, approval enforcement and crash recovery.
- `relay/engine/runs.py` — run start, cancellation and approval decision services.
- `relay/engine/nodes.py` — HTTP, AI, condition, delay, approval, notify and order-action handlers.
- `relay/world.py` — HTTP client with redirects disabled and pinned destination support.
- `relay/ai/provider.py` — provider protocol, offline rules provider and OpenAI-compatible adapter.
- `relay/guardrails.py` — prompt-injection scanning, untrusted-data fencing and AI system policy.
- `relay/jsonschema_lite.py` — constrained JSON Schema validator for AI output.
- `relay/db.py` and `relay/maintenance.py` — legacy SQLite DB-API compatibility helpers used by the historical executor unit-test harness; not used by the FastAPI/SQLAlchemy production runtime.
- `relay/api/` — Flask API retired; no Flask application remains.

### Migrations, scripts and tests

- `migrations/versions/0001_initial.py` — users and API workflows.
- `migrations/versions/0002_durable_engine.py` — full SQLAlchemy engine schema.
- `migrations/versions/0003_legacy_workflow_table_rename.py` — adopt previous preview workflow table.
- `scripts/import_legacy_sqlite.py` — import original Relay engine records and link them to the first bootstrapped admin.
- `scripts/*_windows.bat` — Windows setup, migration, API, worker, local start and test shortcuts.
- `tests/test_engine.py` — workflow state machine and approval behavior.
- `tests/test_idempotency.py` — retries, crash recovery and idempotent external effects.
- `tests/test_guardrails.py` — prompt injection, approval enforcement and step caps.
- `tests/test_fastapi_sqlalchemy.py` — FastAPI/SQLAlchemy integration, role checks, console, webhook, worker recovery, approval consumption, backup/restore and retention.

## Verification and remaining deployment checks

The supplied build environment ran **63 tests and 8 subtests successfully**. The suite includes a SQLAlchemy-backed worker crash simulation after an external effect and confirms that recovery does not duplicate the mock-world side effect. A live PostgreSQL server, production networking and real external providers were not available here; validate PostgreSQL locking, backup/restore and downstream idempotency in staging before production deployment.
