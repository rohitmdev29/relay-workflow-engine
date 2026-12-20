# Relay FastAPI + SQLAlchemy verification report

Date: 2026-12-18

## Test results

- `pytest -q`: 63 passed, 8 subtests passed.
- Python compilation (`python -m compileall -q app relay tests`): passed.
- Alembic migration chain through `0003_legacy_workflow_table_rename`: passed on a fresh SQLite database.
- FastAPI bootstrap, workflow create/publish, run enqueue, worker execution and run detail: passed.
- Idempotent API run submission: passed.
- Viewer role denied workflow creation: passed.
- Webhook secret validation, event deduplication and run cancellation: passed.
- FastAPI browser console delivery: passed.
- Exact one-time approval binding: passed.
- SQLAlchemy SQLite backup/restore and terminal-run retention: passed.
- Simulated worker crash after external side effect, lease expiry and resume without duplicate mock-world effect: passed.

## Not verified in this environment

- Live PostgreSQL server integration, multi-worker load and PostgreSQL `SKIP LOCKED` behavior.
- PostgreSQL `pg_dump`/`pg_restore` against your deployment environment.
- Your real third-party HTTP/AI providers and their idempotency behavior.

## Recommendation

Run the supplied tests locally, then execute the PostgreSQL and external-provider validation checklist in `docs/OPERATIONS.md` before production deployment.
