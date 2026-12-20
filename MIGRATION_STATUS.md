# Migration status — completed FastAPI + SQLAlchemy execution migration

The former preview API has been retired. FastAPI is the only HTTP serving entry point; Flask is not a runtime dependency. The original Relay executor, node handlers and AI provider are retained and now persist through the SQLAlchemy-backed `relay/sqlalchemy_db.py` adapter into Alembic-managed `engine_*` tables.

## Completed

- FastAPI API, OpenAPI docs, JWT authentication, Argon2 password hashing and role/ownership enforcement.
- Workflow validation, publish/snapshot, manual run enqueue, webhook ingress, webhook secret rotation, run listing/detail/cancellation approval decision endpoints and browser console.
- SQLAlchemy 2.0 ORM/Core schema, SQLite development and PostgreSQL support, Alembic migrations `0001`–`0003`.
- Full original workflow executor and node handlers wired to SQLAlchemy persistence: HTTP, AI, condition, delay, approval, notify and order actions.
- Durable jobs, lease claims, heartbeat renewal, lease fencing, expired-lease recovery and poisoned-run cutoff.
- Transient retries/backoff, stable side-effect idempotency keys and crash-after-effect recovery test.
- Exact approval fingerprints and one-time step binding; same-step crash resume is allowed but later workflow iterations cannot reuse the approval.
- SSRF host allow-listing, DNS/public-IP validation, destination IP pinning and redirect blocking.
- AI JSON Schema validation, retry of malformed output and prompt-injection guardrails.
- SQLite online backup/restore, PostgreSQL `pg_dump`/`pg_restore`, terminal-run retention and legacy SQLite engine-table importer.
- Windows setup/run/test scripts, Docker Compose API+worker+PostgreSQL+mock-world stack, detailed Markdown and PDF documentation.

## Verification

The test suite was run in the build environment: **63 tests passed, plus 8 subtests** (including FastAPI-to-worker execution, role enforcement, webhook secret validation, idempotency, one-time approval binding, SQLite backup/restore/retention and simulated crash recovery after an external side effect). PostgreSQL integration was not run against a live PostgreSQL server in this environment; it is supported by SQLAlchemy/psycopg and PostgreSQL-specific row-locking SQL, but must be verified in your staging database before production deployment.

## Migration notes

- For a new database, set `DATABASE_URL` and run `alembic upgrade head`.
- For the previous FastAPI preview database, migration `0003` renames `workflows` to `api_workflows` if required.
- For the original Relay SQLite engine DB-API database, stop old workers, back up the file, migrate the new database, then run `python scripts/import_legacy_sqlite.py <old-db-path>`.
- User accounts from the preview are not imported; bootstrap the first admin and recreate users through the new API.

## Remaining deployment validation

- Run the suite against the exact PostgreSQL major version used in deployment.
- Test `pg_dump`/`pg_restore` in your infrastructure and rehearse recovery.
- Confirm each external side-effect provider honors idempotency keys.
- Configure secrets, TLS, CORS, egress controls, observability and production retention policy.

This is a completed code migration with a remaining environment-specific deployment verification checklist; it is not a claim that an untested production deployment is already certified.
