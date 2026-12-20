"""LEGACY SQLite DB-API adapter used by historical unit tests only.
The FastAPI service and production worker use SQLAlchemy via relay.sqlalchemy_db.

SQLite access layer.

One connection per thread, WAL mode, and *every* write transaction starts with
BEGIN IMMEDIATE. That makes read-then-write sequences safe across the API
process and any number of worker processes sharing the same database file.
(The SQL is portable; swapping in Postgres means replacing this module and
using SELECT ... FOR UPDATE SKIP LOCKED in queue.claim.)
"""
from __future__ import annotations

import contextlib
import sqlite3
import threading

SCHEMA = """
CREATE TABLE IF NOT EXISTS workflows (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL CHECK (status IN ('draft','published')),
  definition TEXT NOT NULL,
  webhook_secret TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  published_at TEXT
);

CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY,
  workflow_id TEXT NOT NULL REFERENCES workflows(id),
  status TEXT NOT NULL,
  trigger_type TEXT NOT NULL,
  trigger TEXT NOT NULL,
  snapshot TEXT NOT NULL,               -- definition frozen at trigger time
  idempotency_key TEXT,
  current_node TEXT,
  step_count INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  error_code TEXT,
  cancel_requested INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_runs_idem
  ON runs(workflow_id, idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_runs_wf ON runs(workflow_id, created_at);

CREATE TABLE IF NOT EXISTS steps (
  id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id),
  seq INTEGER NOT NULL,
  node_id TEXT NOT NULL,
  node_type TEXT NOT NULL,
  status TEXT NOT NULL,                 -- running | waiting | succeeded | failed | rejected
  attempts INTEGER NOT NULL DEFAULT 0,
  resolved_input TEXT,
  output TEXT,
  error TEXT,
  error_code TEXT,
  next_node TEXT,                       -- routing decision, persisted with the result
  wake_at REAL,
  wake_reason TEXT,                     -- delay | retry | approval
  idempotency_key TEXT,
  prompt_tokens INTEGER NOT NULL DEFAULT 0,
  completion_tokens INTEGER NOT NULL DEFAULT 0,
  attempt_log TEXT NOT NULL DEFAULT '[]',
  flags TEXT NOT NULL DEFAULT '[]',
  started_at TEXT,
  finished_at TEXT,
  duration_ms INTEGER,
  UNIQUE (run_id, seq)
);

CREATE TABLE IF NOT EXISTS approvals (
  id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id),
  step_id TEXT NOT NULL UNIQUE REFERENCES steps(id),
  node_id TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('pending','approved','rejected','cancelled')),
  title TEXT,
  context TEXT,
  requested_at TEXT NOT NULL,
  decided_at TEXT,
  decided_by TEXT,
  comment TEXT,
  action_fingerprint TEXT,
  consumed_by_step_id TEXT REFERENCES steps(id),
  consumed_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_approvals_status ON approvals(status, requested_at);

CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id),
  status TEXT NOT NULL CHECK (status IN ('queued','leased','done','dead')),
  available_at REAL NOT NULL,
  lease_token TEXT,
  lease_expires_at REAL,
  leased_by TEXT,
  recoveries INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
-- at most one live job per run => a run is never executed by two workers at once
CREATE UNIQUE INDEX IF NOT EXISTS ux_jobs_active ON jobs(run_id) WHERE status IN ('queued','leased');
CREATE INDEX IF NOT EXISTS ix_jobs_claim ON jobs(status, available_at);
"""


class Database:
    def __init__(self, path: str):
        self.path = path
        self._local = threading.local()
        self.conn().executescript(SCHEMA)
        self.migrate()


    def migrate(self):
        """Apply additive, versioned SQLite migrations safely."""
        c = self.conn()
        c.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        applied = {r[0] for r in c.execute("SELECT version FROM schema_migrations")}
        if 1 not in applied:
            cols = {r[1] for r in c.execute("PRAGMA table_info(approvals)")}
            if "action_fingerprint" not in cols:
                c.execute("ALTER TABLE approvals ADD COLUMN action_fingerprint TEXT")
            if "consumed_by_step_id" not in cols:
                c.execute("ALTER TABLE approvals ADD COLUMN consumed_by_step_id TEXT REFERENCES steps(id)")
            if "consumed_at" not in cols:
                c.execute("ALTER TABLE approvals ADD COLUMN consumed_at TEXT")
            c.execute("INSERT INTO schema_migrations(version) VALUES (1)")

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=30, isolation_level=None,
                                check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA busy_timeout=30000")
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA foreign_keys=ON")
            self._local.conn = c
        return c

    @contextlib.contextmanager
    def tx(self):
        """Write transaction. Never nest: pass the yielded connection down."""
        c = self.conn()
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
        except BaseException:
            c.execute("ROLLBACK")
            raise
        else:
            c.execute("COMMIT")
