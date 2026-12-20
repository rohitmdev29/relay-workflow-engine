# Operations, security and deployment

## API and worker processes

Run at least one API process and one worker process. Keep them separate in production so API request latency is not coupled to long-running workflow nodes. Scale workers horizontally; PostgreSQL row locks and `SKIP LOCKED` allow concurrent claims. Use a process supervisor or container orchestrator to restart failed workers.

## Environment variables

The main configuration is in `.env.example`. Never commit `.env`. Use a secrets manager for `JWT_SECRET`, `BOOTSTRAP_ADMIN_KEY`, `RELAY_AI_API_KEY` and database credentials. Set `ENVIRONMENT=production`; the application refuses weak/default JWT and bootstrap secrets in production.

## Database migration policy

Run `alembic upgrade head` once as a release/deployment step before starting new API and worker versions. Do not run schema migrations independently from every API replica. Review Alembic revisions before production use. Test upgrades against a copy of production data.

## Backup and restore

SQLite backup uses the online backup API and validates integrity. Restore writes to a different target file and validates the source first. PostgreSQL backup/restore calls `pg_dump` and `pg_restore`; install PostgreSQL client utilities and run restore in a maintenance window. For production PostgreSQL, prefer managed snapshots and point-in-time recovery in addition to logical dumps.

## Retention

`python -m app.maintenance prune --days 90` deletes only terminal runs and their jobs, approvals and steps. It leaves workflows and users untouched. Choose a retention period based on audit and legal requirements. Take and test backups before first use.

## Legacy import

For the original Relay SQLite database, stop old processes, make a backup, migrate the new database, then run `python scripts/import_legacy_sqlite.py <source.db>`. Import order follows foreign keys; duplicate primary keys are skipped. User identities from the previous preview are not imported. Validate record counts and representative run traces before retiring the old database.

## Security checklist

- Use TLS between clients and the API; bind the service to private interfaces behind a trusted reverse proxy.
- Restrict CORS to known frontend origins.
- Use separate least-privilege accounts for humans and service integrations.
- Rotate secrets; disable bootstrap after initial setup.
- Keep outbound HTTP host allow-lists narrow; do not allow arbitrary user-supplied hosts.
- Restrict egress at the network layer too; application SSRF defenses are not a substitute for network policy.
- Do not log bearer tokens, API keys, passwords or full sensitive payloads.
- Enforce idempotency at every external provider that performs a side effect.
- Audit approval decisions and protect database backups.
- Test recovery after worker termination and after a database restart.

## Monitoring

Monitor API availability, worker heartbeat/process state, queued job age/depth, expired lease recoveries, poisoned runs, retries, step failure codes, database connection saturation, disk usage and backup age. Alert on a rising queue age or recovery count.

## PostgreSQL Docker Compose

The compose file starts PostgreSQL, API and worker. Change all placeholder credentials before use. In a real production deployment, move secrets out of the compose file and use an orchestrator's secret store.
