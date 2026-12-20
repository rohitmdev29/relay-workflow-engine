# Relay — FastAPI + SQLAlchemy Durable Workflow Orchestrator

Relay is a durable workflow orchestration service. The public HTTP API is **FastAPI**; persistence is managed by **SQLAlchemy 2.0** and **Alembic**; PostgreSQL is the recommended production database (SQLite is supported for local development). The original workflow executor has been moved onto the SQLAlchemy-managed `engine_*` tables. Flask is no longer a runtime dependency or serving entry point.

## What is included

- FastAPI REST API with OpenAPI/Swagger at `/docs` and a lightweight browser console at `/console`.
- SQLAlchemy 2.0 ORM/Core models and a versioned Alembic migration chain.
- PostgreSQL and SQLite database URLs.
- Dedicated worker process using the original Relay executor and node handlers.
- Durable jobs, lease expiry, heartbeat renewal, lease fencing, crash recovery and poisoned-run limits.
- Retry/backoff for transient node failures.
- Stable per-step idempotency keys for external side effects.
- Action-specific human approval fingerprints; an approval is consumed by one concrete step and remains resumable by that same step after a crash.
- AI provider adapter (offline rules provider or OpenAI-compatible endpoint), JSON Schema validation and prompt-injection guardrails.
- SSRF defenses: allow-listing, DNS/IP checks, pinned destination IP, private/reserved address rejection and redirects disabled.
- JWT authentication, Argon2 password hashing and role-based authorization.
- SQLite online backup/restore; PostgreSQL `pg_dump`/`pg_restore`; terminal-run retention.
- Legacy SQLite import helper for existing Relay engine data.
- Docker Compose, Windows batch scripts, test suite and PDF documentation.

## Architecture

```text
Client / Swagger
      |
      v
FastAPI (app/main.py, app/api/routes.py)
      |  auth + role checks + Pydantic validation
      v
Service / repository boundary
      |
      +------------------------------+
      |                              |
      v                              v
SQLAlchemy API models           Relay execution tables
users, api_workflows            engine_workflows, engine_runs,
                                engine_steps, engine_jobs,
                                engine_approvals
      |                              |
      +---------- PostgreSQL --------+
                     ^
                     |
              Dedicated worker
                     |
          Executor -> node handlers
          HTTP / AI / condition / delay / approval / order action
```

The API and worker share the same `DATABASE_URL`. The API creates a durable run and job in one engine transaction. The worker claims due jobs, renews leases, executes steps, persists each transition and reclaims expired leases after crashes. PostgreSQL claims use `FOR UPDATE SKIP LOCKED`; SQLite development claims use `BEGIN IMMEDIATE`.

## Quick start (Windows / VS Code)

1. Extract the ZIP and open the project root in VS Code.
2. Open **Terminal → New Terminal** (PowerShell).
3. Run:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
copy .env.example .env
```

If PowerShell blocks activation for this terminal only:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

4. Edit `.env`. Keep SQLite for a local demo, and replace the JWT/bootstrap secrets.
5. Apply migrations:

```powershell
alembic upgrade head
```

6. Start the mock external services in a separate terminal:

```powershell
python devtools/mock_world.py --port 9210
```

7. Start the API in another terminal:

```powershell
uvicorn app.main:app --reload --host 127.0.0.1 --port 8080
```

8. Start the worker in a third terminal:

```powershell
python -m app.worker
```

Open `http://127.0.0.1:8080/console` for the browser console or `http://127.0.0.1:8080/docs` for Swagger. Bootstrap the first admin with `POST /api/v1/auth/bootstrap`, header `X-Setup-Key` equal to `BOOTSTRAP_ADMIN_KEY`. The first bootstrap succeeds only while the users table is empty.

Convenience scripts are in `scripts/`: `setup_windows.bat`, `migrate_windows.bat`, `run_windows.bat`, `run_worker_windows.bat`, `start_local_windows.bat`, and `test_windows.bat`.

## PostgreSQL

Start the included database service:

```powershell
docker compose up -d db
```

Set in `.env`:

```env
DATABASE_URL=postgresql+psycopg://relay:YOUR_PASSWORD@localhost:5432/relay
```

Then run `alembic upgrade head`, start the API and start at least one worker. For production, use a managed PostgreSQL service, strong unique secrets, TLS at the proxy, restrictive CORS, and a private network between API, worker and database.

## Worker and recovery

Run API and worker as separate processes. Do not run a worker inside each Uvicorn web process in production. The worker claims one due job, holds a lease token, renews the lease while running and fences every state-changing transaction with that token. If the process dies, the lease expires and another worker resumes the same run. Repeated crash recovery beyond `RELAY_MAX_RECOVERIES` fails the run as poisoned rather than looping forever.

Every side-effecting step receives a stable key (`relay:{run_id}:{step_seq}`). External systems must honor the `Idempotency-Key` header for true at-most-once effects across an ambiguous network failure. Relay's mock world does so. A third-party provider that ignores idempotency keys cannot be given an absolute exactly-once guarantee by the caller alone.

## Configuration

See `.env.example`. Important values:

- `DATABASE_URL`: `sqlite:///./data/relay_fastapi.db` or `postgresql+psycopg://...`.
- `JWT_SECRET`: long random value, at least 32 characters in production.
- `BOOTSTRAP_ADMIN_KEY`: one-time bootstrap secret; rotate/disable after first admin setup.
- `ENVIRONMENT`: set `production` for production safety checks.
- `CORS_ORIGINS`: explicit comma-separated frontend origins.
- `RELAY_WORLD_URL`: mock world or trusted service base URL.
- `RELAY_AI_PROVIDER`: `rules` (offline) or `openai` (OpenAI-compatible API).
- `RELAY_AI_BASE_URL`, `RELAY_AI_API_KEY`, `RELAY_AI_MODEL`: AI provider configuration.
- `RELAY_HTTP_ALLOWED_HOSTS`: additional exact hostnames allowed by outbound HTTP nodes.
- `RELAY_LEASE_SECONDS`, `RELAY_MAX_RECOVERIES`, `RELAY_RETRY_MAX_ATTEMPTS`: worker controls.

## Tests

```powershell
pytest -q
```

The suite includes the original executor, AI, retry, idempotency, prompt-injection, approval and recovery tests plus FastAPI/SQLAlchemy end-to-end tests. It verifies the API-to-worker run path, role enforcement, idempotency, one-time approval binding and recovery after a simulated crash immediately after an external side effect.

## Database operations

SQLite backup:

```powershell
python -m app.maintenance backup .\backups\relay.db
```

SQLite restore to a different file:

```powershell
python -m app.maintenance restore .\backups\relay.db --target-url sqlite:///./data/relay-restored.db
```

Prune terminal runs older than 90 days:

```powershell
python -m app.maintenance prune --days 90
```

PostgreSQL backup/restore uses `pg_dump` and `pg_restore`; both utilities must be installed and available on PATH. Restore into a maintenance window, then run Alembic migrations before bringing services back.

## Importing an existing original Relay SQLite database

For the original SQLite engine database (tables `workflows`, `runs`, `steps`, `approvals`, `jobs`):

1. Configure the new `DATABASE_URL`.
2. Run `alembic upgrade head` and bootstrap the first admin.
3. Stop old API/worker processes and take a backup of the source database.
4. Run:

```powershell
python scripts/import_legacy_sqlite.py .\relay.db
```

The importer copies the five engine tables in foreign-key order, links imported workflows to the first bootstrapped admin so they appear in the API, and skips primary keys already present. It does not migrate user accounts from the earlier preview API; create users through the new bootstrap/admin endpoints. For the previous FastAPI preview release, migration `0003` renames its old `workflows` table to `api_workflows` when needed.

## Project layout

```text
app/                    FastAPI application
  static/                browser console
  api/routes.py          REST endpoints
  core/                  settings, SQLAlchemy engine, JWT/Argon2 security
  models/                API ORM models + engine SQLAlchemy Core tables
  worker.py              dedicated worker entry point
  maintenance.py         backup, restore, retention
relay/                   workflow definition, executor, nodes, AI, guardrails
  engine/                 worker, executor and run lifecycle
  sqlalchemy_db.py        SQLAlchemy adapter used by the migrated executor
migrations/               Alembic environment and revisions
scripts/                  Windows helpers and legacy DB importer
devtools/                 local mock external world
tests/                    unit, recovery, security and API integration tests
docs/                     architecture, API, operations, Windows guide and PDF
```

## Production checklist

- [ ] Use PostgreSQL and managed backups/PITR.
- [ ] Replace and securely store JWT, bootstrap and AI provider secrets.
- [ ] Complete first-admin bootstrap and rotate/disable the bootstrap key.
- [ ] Restrict CORS, bind only private interfaces, terminate TLS at a trusted proxy.
- [ ] Run migrations as a release step, not concurrently in every API replica.
- [ ] Run worker replicas separately from API replicas.
- [ ] Configure trusted outbound host allow-lists and validate third-party idempotency support.
- [ ] Set log retention and avoid logging credentials, tokens or sensitive customer payloads.
- [ ] Test restore procedures and crash recovery in a staging environment.

See `docs/` for the detailed documentation and `docs/Relay_Engineering_Documentation.pdf` for the printable guide.
