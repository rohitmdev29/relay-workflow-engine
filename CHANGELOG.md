# Changelog

## 3.0.0 — FastAPI + SQLAlchemy unified execution release

- Retired Flask as the public API and runtime dependency.
- Migrated the complete workflow executor persistence to SQLAlchemy Core tables managed by Alembic.
- Connected FastAPI workflow creation, publish, manual runs, webhook ingress, cancellation, run details and approval decisions to the durable worker.
- Added PostgreSQL row-locking job claims with `SKIP LOCKED`; SQLite development uses immediate write transactions.
- Added durable leases, fencing, heartbeat, recovery, poison-run cutoff, retries and idempotency-backed crash recovery tests.
- Bound approvals to exact action fingerprints and one concrete step execution.
- Retained and integrated AI nodes, schema validation, prompt-injection protections and SSRF-safe HTTP node handling.
- Added SQLAlchemy-aware backup/restore, retention and legacy SQLite engine-data importer.
- Added Windows scripts, Docker Compose API/worker/database stack, engineering docs and PDF guide.
- Verification: 62 tests passed and 8 subtests passed in the build environment. Live PostgreSQL deployment validation remains outstanding.
