"""Repository functions. Every function takes an open sqlite3 connection so
callers decide transaction boundaries (read: db.conn(), write: db.tx())."""
from __future__ import annotations

import sqlite3
import hashlib
import json

from .util import iso, jdump, jload, new_id

_JSON_COLS = {"definition", "trigger", "snapshot", "resolved_input", "output",
              "attempt_log", "flags", "context"}
TERMINAL_RUN = ("succeeded", "failed", "cancelled")


def _row(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    for k in _JSON_COLS & d.keys():
        d[k] = jload(d[k])
    return d


def _set_clause(fields: dict) -> tuple[str, list]:
    cols = ", ".join(f"{k}=?" for k in fields)
    vals = [jdump(v) if k in _JSON_COLS and v is not None else v for k, v in fields.items()]
    return cols, vals


# ---------------------------------------------------------------- workflows
def insert_workflow(conn, *, id, name, description, definition, webhook_secret) -> dict:
    ts = iso()
    conn.execute(
        "INSERT INTO workflows(id,name,description,status,definition,webhook_secret,version,"
        "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (id, name, description, "draft", jdump(definition), webhook_secret, 0, ts, ts))
    return get_workflow(conn, id)


def get_workflow(conn, wf_id: str) -> dict | None:
    return _row(conn.execute("SELECT * FROM workflows WHERE id=?", (wf_id,)).fetchone())


def list_workflows(conn, status: str | None = None) -> list[dict]:
    sql, args = "SELECT * FROM workflows", ()
    if status:
        sql, args = sql + " WHERE status=?", (status,)
    return [_row(r) for r in conn.execute(sql + " ORDER BY created_at, id", args)]


def update_workflow(conn, wf_id: str, **fields) -> dict:
    fields["updated_at"] = iso()
    cols, vals = _set_clause(fields)
    conn.execute(f"UPDATE workflows SET {cols} WHERE id=?", (*vals, wf_id))
    return get_workflow(conn, wf_id)


# --------------------------------------------------------------------- runs
def insert_run(conn, *, workflow_id, trigger_type, trigger, snapshot, idempotency_key) -> dict:
    run_id = new_id("run")
    conn.execute(
        "INSERT INTO runs(id,workflow_id,status,trigger_type,trigger,snapshot,idempotency_key,created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (run_id, workflow_id, "queued", trigger_type, jdump(trigger), jdump(snapshot),
         idempotency_key, iso()))
    return get_run(conn, run_id)


def get_run(conn, run_id: str) -> dict | None:
    return _row(conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())


def find_run_by_idempotency(conn, workflow_id: str, key: str) -> dict | None:
    return _row(conn.execute("SELECT * FROM runs WHERE workflow_id=? AND idempotency_key=?",
                             (workflow_id, key)).fetchone())


def list_runs(conn, workflow_id=None, status=None, limit=100) -> list[dict]:
    where, args = [], []
    if workflow_id:
        where.append("workflow_id=?"); args.append(workflow_id)
    if status:
        where.append("status=?"); args.append(status)
    sql = "SELECT * FROM runs" + (" WHERE " + " AND ".join(where) if where else "")
    sql += " ORDER BY created_at DESC, id LIMIT ?"
    return [_row(r) for r in conn.execute(sql, (*args, limit))]


def update_run(conn, run_id: str, **fields) -> None:
    cols, vals = _set_clause(fields)
    conn.execute(f"UPDATE runs SET {cols} WHERE id=?", (*vals, run_id))


def finish_run(conn, run_id: str, status: str, *, code: str | None = None,
               message: str | None = None) -> None:
    """Move a run to a terminal state and cancel its still-pending approvals."""
    update_run(conn, run_id, status=status, error_code=code, error=message, finished_at=iso())
    if status != "succeeded":
        conn.execute("UPDATE approvals SET status='cancelled', decided_at=? "
                     "WHERE run_id=? AND status='pending'", (iso(), run_id))


def fail_poisoned_run(conn, run_id: str) -> None:
    run = get_run(conn, run_id)
    if run and run["status"] not in TERMINAL_RUN:
        finish_run(conn, run_id, "failed", code="WORKER_CRASH_LOOP",
                   message="Run repeatedly lost its worker (lease expired too many times); giving up.")


# -------------------------------------------------------------------- steps
def insert_step(conn, *, run_id, seq, node_id, node_type, idempotency_key) -> dict:
    step_id = new_id("stp")
    conn.execute(
        "INSERT INTO steps(id,run_id,seq,node_id,node_type,status,idempotency_key) VALUES (?,?,?,?,?,?,?)",
        (step_id, run_id, seq, node_id, node_type, "running", idempotency_key))
    return get_step(conn, step_id)


def get_step(conn, step_id: str) -> dict | None:
    return _row(conn.execute("SELECT * FROM steps WHERE id=?", (step_id,)).fetchone())


def last_step(conn, run_id: str) -> dict | None:
    return _row(conn.execute("SELECT * FROM steps WHERE run_id=? ORDER BY seq DESC LIMIT 1",
                             (run_id,)).fetchone())


def list_steps(conn, run_id: str) -> list[dict]:
    return [_row(r) for r in conn.execute("SELECT * FROM steps WHERE run_id=? ORDER BY seq", (run_id,))]


def update_step(conn, step_id: str, **fields) -> None:
    cols, vals = _set_clause(fields)
    conn.execute(f"UPDATE steps SET {cols} WHERE id=?", (*vals, step_id))


# ---------------------------------------------------------------- approvals
def insert_approval(conn, *, run_id, step_id, node_id, title, context, action_fingerprint=None) -> dict:
    conn.execute(
        "INSERT INTO approvals(id,run_id,step_id,node_id,status,title,context,requested_at,action_fingerprint) "
        "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
        (new_id("apr"), run_id, step_id, node_id, "pending", title, jdump(context), iso(), action_fingerprint))
    return _row(conn.execute("SELECT * FROM approvals WHERE step_id=?", (step_id,)).fetchone())


def get_approval(conn, approval_id: str) -> dict | None:
    return _row(conn.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone())


def list_approvals(conn, status=None, run_id=None) -> list[dict]:
    where, args = [], []
    if status:
        where.append("status=?"); args.append(status)
    if run_id:
        where.append("run_id=?"); args.append(run_id)
    sql = "SELECT * FROM approvals" + (" WHERE " + " AND ".join(where) if where else "")
    return [_row(r) for r in conn.execute(sql + " ORDER BY requested_at, id", args)]


def action_fingerprint(action: dict) -> str:
    canonical = json.dumps(action, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

def has_approved_before(conn, run_id: str, seq: int, fingerprint: str | None = None) -> bool:
    """Only an approval bound to this exact action can authorize a sensitive step."""
    if not fingerprint:
        return False
    current = conn.execute("SELECT id FROM steps WHERE run_id=? AND seq=?", (run_id, seq)).fetchone()
    if current is None:
        return False
    step_id = current["id"]
    approval = conn.execute(
        "SELECT a.id FROM approvals a JOIN steps s ON s.id=a.step_id "
        "WHERE a.run_id=? AND a.status='approved' AND s.seq<? AND a.action_fingerprint=? "
        "AND (a.consumed_by_step_id IS NULL OR a.consumed_by_step_id=?) ORDER BY s.seq DESC LIMIT 1",
        (run_id, seq, fingerprint, step_id)).fetchone()
    if approval is None:
        return False
    # A single human approval can authorize one concrete execution step only.
    # Re-entry by the same step is allowed after a worker crash, preserving recovery.
    changed = conn.execute(
        "UPDATE approvals SET consumed_by_step_id=?, consumed_at=COALESCE(consumed_at, ?) "
        "WHERE id=? AND (consumed_by_step_id IS NULL OR consumed_by_step_id=?)",
        (step_id, iso(), approval['id'], step_id))
    return changed.rowcount == 1
