# Relay architecture and execution model

## Runtime boundaries

### FastAPI control plane

`app/main.py` constructs the FastAPI app. `app/api/routes.py` owns authentication, role checks, workflow authoring/publishing, run enqueue/read, and approval decisions. `app/core/security.py` verifies JWTs and Argon2 password hashes. `app/core/database.py` creates the SQLAlchemy engine and request-scoped sessions. The public routes are under `/api/v1`.

### SQLAlchemy persistence

The `users` and `api_workflows` tables store control-plane identity and workflow ownership. The execution engine uses separate `engine_*` tables registered in the same SQLAlchemy metadata: `engine_workflows`, `engine_runs`, `engine_steps`, `engine_approvals`, and `engine_jobs`. This avoids collisions with the old preview schema and keeps engine snapshots distinct from editable API workflow records.

Alembic owns schema creation and upgrades. Do not call `Base.metadata.create_all()` from application startup. Migration `0001` creates API tables, `0002` creates the complete execution schema, and `0003` adopts the previous preview's `workflows` table if that table exists and `api_workflows` does not.

### Executor compatibility boundary

`relay/sqlalchemy_db.py` is a narrow compatibility adapter. The existing executor/repository API still uses compact SQL statements and transaction boundaries, but the adapter executes them through SQLAlchemy Core against `engine_*` tables. It translates positional qmark parameters to SQLAlchemy named binds and never interpolates parameter values into SQL. The adapter lets the established node execution semantics be retained while moving storage and transactions under SQLAlchemy.

This adapter is synchronous. FastAPI uses synchronous SQLAlchemy sessions and runs synchronous endpoints in its threadpool. The worker is a separate synchronous process. This is intentional for this release; it avoids pretending the existing synchronous executor is an async engine.

## Run lifecycle

1. An operator submits a run request for a published workflow.
2. The API normalizes and validates the workflow definition and freezes a snapshot into `engine_runs.snapshot`.
3. The run and queued job are written in one database transaction.
4. A worker claims the job and writes a random lease token and expiry.
5. A heartbeat renews the lease. Before any state mutation, the executor checks that the worker still owns the lease token.
6. The executor opens a step, resolves templates, records resolved inputs and attempt metadata, then invokes the node handler.
7. A successful result and next-node decision are persisted before the next step is opened.
8. Delay nodes reschedule the durable job. Approval nodes complete the current job and wait for a human decision. Transient failures schedule retry with backoff.
9. Terminal runs complete the job. Expired leases can be reclaimed by another worker.

## Job leasing and crash recovery

PostgreSQL uses `SELECT ... FOR UPDATE SKIP LOCKED` so multiple workers can claim different jobs without blocking one another. SQLite development mode uses `BEGIN IMMEDIATE` to serialize claim transactions. Each job has a lease token, lease expiry, worker identity and recovery count. A stale worker cannot update run/step/job state after losing its lease because each write is fenced by the token.

If a worker dies after an external request but before persisting the result, the run resumes from the same running step. The step keeps its stable idempotency key. A cooperating external service recognizes the repeated key and replays the prior result rather than applying the effect twice. Relay cannot guarantee exactly-once behavior against a provider that ignores idempotency keys.

## Retry behavior

Node handlers classify errors as transient or permanent. Transient network, timeout, rate-limit and selected server errors are retried according to node retry configuration and global backoff limits. Permanent validation/business errors fail immediately. Attempt history, error codes and timings are persisted on the step.

## Human approvals

An approval node can be followed by a sensitive action node. The executor resolves the next action's templates and stores a canonical SHA-256 fingerprint over the action type and exact resolved parameters. The API decision endpoint requires that fingerprint for sensitive approvals. When the sensitive step starts, the engine atomically binds the approval to that step ID. The same step may re-enter after a crash; a later loop iteration cannot reuse that approval. This is one-time authorization at the workflow-step level.

## AI nodes

The AI adapter supports deterministic local rules and OpenAI-compatible chat-completions providers. The node fences untrusted input, applies prompt-injection scanning, requests structured output, validates output against the workflow's JSON Schema and retries one malformed response with validation feedback. Provider credentials are configuration, not workflow definition fields.

## Outbound HTTP / SSRF

HTTP request nodes must target the configured base host or an explicitly allowed hostname. Hostnames are resolved; all returned addresses must be public/global; the checked address is pinned for the connection to reduce DNS-rebinding exposure. Redirects are disabled so an allowed endpoint cannot redirect to a forbidden internal destination. Keep the allow-list narrow and avoid allowing user-controlled arbitrary hostnames.

## Important operational guarantees

- A workflow run is immutable with respect to later workflow edits because it carries a definition snapshot.
- One active job per run is enforced by a partial unique index.
- A worker's writes are lease-token fenced.
- A side-effecting step reuses its idempotency key across retries/recovery.
- An approval fingerprint binds a human decision to exact resolved parameters.
- A step cap bounds loops and runaway workflows.
