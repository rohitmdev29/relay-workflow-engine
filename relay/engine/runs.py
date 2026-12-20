"""Run lifecycle services shared by the API and the tests: start, cancel, decide approval."""
from __future__ import annotations

from .. import definition, queue, store
from ..errors import Conflict, NotFound
from ..util import iso


def start_run(db, settings, wf: dict, *, trigger_type: str, body, headers: dict,
              idempotency_key: str | None = None) -> tuple[dict, bool]:
    """Create a run + enqueue its job atomically. Returns (run, created).
    The definition is frozen into the run (snapshot) so later edits can't affect it."""
    if wf["status"] != "published":
        raise Conflict("Workflow is a draft; publish it before triggering runs", code="WORKFLOW_NOT_PUBLISHED")
    snapshot, _ = definition.normalize(wf["definition"])
    limits = dict(snapshot.get("limits") or {})
    requested = limits.get("max_steps", settings.default_max_steps)
    limits["max_steps"] = max(1, min(int(requested), settings.hard_max_steps))
    snapshot["limits"] = limits
    with db.tx() as conn:
        if idempotency_key:
            existing = store.find_run_by_idempotency(conn, wf["id"], idempotency_key)
            if existing:
                return existing, False
        run = store.insert_run(conn, workflow_id=wf["id"], trigger_type=trigger_type,
                               trigger={"type": trigger_type, "body": body, "headers": headers},
                               snapshot=snapshot, idempotency_key=idempotency_key)
        queue.enqueue(conn, run["id"])
    return run, True


def cancel_run(db, run_id: str) -> dict:
    with db.tx() as conn:
        run = store.get_run(conn, run_id)
        if run is None:
            raise NotFound(f"Run '{run_id}' not found")
        if run["status"] in store.TERMINAL_RUN:
            return run
        if run["status"] in ("queued", "waiting_approval"):
            store.finish_run(conn, run_id, "cancelled", code="CANCELLED", message="Cancelled by request")
            conn.execute("UPDATE jobs SET status='done', lease_token=NULL WHERE run_id=? "
                         "AND status IN ('queued','leased')", (run_id,))
        else:   # running: the worker notices the flag between steps
            store.update_run(conn, run_id, cancel_requested=1)
        return store.get_run(conn, run_id)


def decide_approval(db, approval_id: str, decision: str, decided_by: str | None, comment: str | None) -> dict:
    """Human decision. Approve -> run resumes. Reject -> run ends 'cancelled' (or follows on_reject)."""
    approved = decision == "approve"
    with db.tx() as conn:
        ap = store.get_approval(conn, approval_id)
        if ap is None:
            raise NotFound(f"Approval '{approval_id}' not found")
        if ap["status"] != "pending":
            raise Conflict(f"Approval already {ap['status']}", code="APPROVAL_ALREADY_DECIDED")
        run = store.get_run(conn, ap["run_id"])
        if run["status"] != "waiting_approval":
            raise Conflict(f"Run is {run['status']}, not waiting for approval", code="RUN_NOT_WAITING")
        node = run["snapshot"]["nodes"][ap["node_id"]]
        ts = iso()
        conn.execute("UPDATE approvals SET status=?, decided_at=?, decided_by=?, comment=? WHERE id=?",
                     ("approved" if approved else "rejected", ts, decided_by, comment, approval_id))
        out = {"decision": "approved" if approved else "rejected", "decidedBy": decided_by, "comment": comment}
        target = node.get("next") if approved else node.get("on_reject")
        if approved or target:
            store.update_step(conn, ap["step_id"], status="succeeded", output=out, next_node=target,
                              wake_reason=None, finished_at=ts)
            store.update_run(conn, run["id"], status="queued")
            queue.enqueue(conn, run["id"])
        else:
            store.update_step(conn, ap["step_id"], status="rejected", output=out, error="Approval rejected",
                              error_code="APPROVAL_REJECTED", wake_reason=None, finished_at=ts)
            store.finish_run(conn, run["id"], "cancelled", code="APPROVAL_REJECTED",
                             message=f"Approval rejected by {decided_by or 'reviewer'}")
        return store.get_approval(conn, approval_id)
