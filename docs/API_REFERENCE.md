# API reference

Base path: `/api/v1`. Interactive OpenAPI: `/docs`. Browser console: `/console`.

## Authentication

### Bootstrap first admin

`POST /api/v1/auth/bootstrap`

Header: `X-Setup-Key: <BOOTSTRAP_ADMIN_KEY>`

Body:

```json
{"email":"admin@example.com","password":"use-a-long-password"}
```

Bootstrap is one-time: it is rejected once a user exists. Store the first JWT securely.

### Login

`POST /api/v1/auth/token` — OAuth2 form fields `username` (email) and `password`. Returns a bearer access token.

### Current user

`GET /api/v1/users/me` — bearer token required.

### Create user

`POST /api/v1/users` — admin only. Body contains email, password (minimum 12 characters), and role (`admin`, `editor`, `operator`, `viewer`).

## Roles

| Role | Permissions |
|---|---|
| viewer | Read own workflows, runs and approvals |
| operator | Viewer permissions + enqueue runs and read run state |
| editor | Operator permissions + create/publish workflows |
| admin | Full access, user administration and approval decisions |

Workflow ownership is enforced: non-admin users cannot read or operate another owner's workflow/run.

## Workflows

- `POST /api/v1/workflows` — editor/admin; creates a validated draft.
- `GET /api/v1/workflows` — list visible workflows.
- `GET /api/v1/workflows/{workflow_id}` — read a visible workflow.
- `POST /api/v1/workflows/{workflow_id}/publish` — editor/admin; validates and publishes a workflow.
- `POST /api/v1/workflows/{workflow_id}/webhook-secret/rotate` — editor/admin; rotates the secret and returns it once.

Create body:

```json
{
  "name": "Example",
  "description": "Optional description",
  "definition": {
    "start": "pause",
    "nodes": [
      {"id":"pause","type":"delay","params":{"seconds":0}}
    ]
  }
}
```

The definition is normalized at creation and frozen into every run. Publishing increments its version.

## Webhook trigger

`POST /api/v1/hooks/{workflow_id}` — unauthenticated integration endpoint protected by `X-Relay-Secret`. The secret is created/rotated through the workflow secret endpoint and is never returned by workflow read routes. An optional `Idempotency-Key` deduplicates provider redeliveries.

## Runs

- `POST /api/v1/workflows/{workflow_id}/runs` — operator/admin; returns HTTP 202.
- `GET /api/v1/workflows/{workflow_id}/runs?limit=50` — list visible runs.
- `GET /api/v1/runs/{run_id}` — run state and persisted trace.
- `POST /api/v1/runs/{run_id}/cancel` — operator/admin; cancels an owned run.

An optional `Idempotency-Key` request header deduplicates repeated run submissions within the same workflow. Keys are limited to 255 printable characters.

## Approvals

- `GET /api/v1/approvals?run_id=<id>&status=pending` — list visible approval requests.
- `POST /api/v1/approvals/{approval_id}/decision` — admin only.

Body:

```json
{
  "decision": "approved",
  "action_fingerprint": "<64-character-sha256-for-sensitive-actions>",
  "comment": "Reviewed"
}
```

For approvals that authorize a sensitive action, `action_fingerprint` is mandatory and must exactly match the fingerprint calculated from the resolved action parameters. For a general approval node that is not authorizing a sensitive action, omit the fingerprint. Valid decisions are `approved` and `rejected`.

## Health

`GET /health` — unauthenticated liveness endpoint. It does not claim that every dependency is healthy; use infrastructure monitoring for database and worker readiness.

## Error conventions

FastAPI validation errors use HTTP 422. Authentication failures use 401; insufficient role uses 403; missing or non-owned resources return 404; conflicting state transitions use 409. Do not expose internal exception details to clients in production.
