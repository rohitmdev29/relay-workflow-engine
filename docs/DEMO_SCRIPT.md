# Relay demo walkthrough (FastAPI edition)

## Before recording

1. Start the mock world: `python devtools/mock_world.py --port 9210`.
2. Start API: `uvicorn app.main:app --reload --port 8080`.
3. Start worker: `python -m app.worker`.
4. Open `http://127.0.0.1:8080/docs`.
5. Bootstrap the first admin using `X-Setup-Key` from `.env`, then log in and authorize Swagger with the returned JWT.

## Suggested flow

1. **Architecture** — explain the FastAPI control plane, SQLAlchemy tables, Alembic and separate worker process.
2. **Create/publish** — create a workflow with a delay or AI node, then publish it.
3. **Manual run** — enqueue a run with an `Idempotency-Key`; repeat the same request and show that it returns the same run ID.
4. **Webhook ingress** — rotate the workflow webhook secret, send a bad secret (401), then a valid event with an idempotency key (202). Repeat the event to show deduplication.
5. **AI and guardrails** — use `RELAY_AI_PROVIDER=rules` for offline classification. Explain schema validation, untrusted-data fencing and injection detection.
6. **Human approval** — create a workflow with an approval node followed by an order action. Show the approval fingerprint, reject a mismatched fingerprint, then approve the exact action and show the worker resumes.
7. **Crash recovery** — run `pytest tests/test_fastapi_sqlalchemy.py -q`; the simulated crash-after-effect test proves lease expiry and idempotency-based recovery without a duplicate mock-world side effect.
8. **Operations** — show Alembic revision history, SQLite backup/restore, terminal-run retention and Docker Compose services.
9. **Wrap-up** — show the test report and explain that live PostgreSQL and real third-party provider validation are environment-specific pre-deployment checks.
