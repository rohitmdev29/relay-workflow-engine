"""The durable execution engine.

Exactly-once *effects* come from: at-least-once execution + stable idempotency keys.
  * a step row is persisted BEFORE its side effect runs (intent log)
  * its idempotency key (relay:<run>:<seq>) is fixed at creation, so a retry or a
    post-crash re-execution sends the SAME key and the downstream dedupes it
  * the result AND the routing decision are persisted in one transaction, so a
    resumed run never re-asks the model or re-evaluates a branch
  * every write is fenced by the job's lease token (a zombie worker can't corrupt state)
Approval gates, the step cap and schema validation are enforced HERE, never by prompts.
"""
from __future__ import annotations

import contextlib
import logging
import os
import time

from .. import queue, store
from ..definition import NODE_TYPES
from ..errors import ApprovalRequired, LeaseLost, NodeError, TransientError
from ..util import iso, now
from .nodes import HANDLERS, UNSET, NodeContext

log = logging.getLogger("relay.executor")
CONTINUE, STOP = True, False


class FaultInjector:
    """Demo/test-only crash injection: 'after_effect:<node_id>' kills the process right
    after a side effect succeeded but before its result is persisted - the worst case."""

    def __init__(self, spec: str = "", marker: str | None = None, kill=None):
        self.point, _, self.node = (spec or "").partition(":")
        self.marker, self.kill, self.fired = marker, kill or (lambda: os._exit(137)), False

    def maybe_crash(self, point: str, node_id: str) -> None:
        if not self.point or point != self.point or node_id != self.node or self.fired:
            return
        if self.marker:
            if os.path.exists(self.marker):
                return
            open(self.marker, "w").close()
        self.fired = True
        log.error("FAULT INJECTION: crashing at %s:%s", point, node_id)
        self.kill()


class RunExecutor:
    def __init__(self, db, settings, world, ai, faults: FaultInjector | None = None):
        self.db, self.settings, self.world, self.ai = db, settings, world, ai
        self.faults = faults or FaultInjector()

    # ----------------------------------------------------------------- entry
    def process(self, job: queue.Job) -> None:
        try:
            self._process(job)
        except LeaseLost as e:
            log.warning("abandoning run %s: %s", job.run_id, e)
        except Exception as e:  # noqa: BLE001 - a bug must not retry-loop a run forever
            log.exception("internal error in run %s", job.run_id)
            with contextlib.suppress(LeaseLost):
                with self._fenced(job) as c:
                    store.finish_run(c, job.run_id, "failed", code="INTERNAL_ERROR", message=repr(e))
                    queue.complete(c, job)

    @contextlib.contextmanager
    def _fenced(self, job):
        with self.db.tx() as conn:
            queue.assert_owner(conn, job)
            yield conn

    # ------------------------------------------------------------- main loop
    def _process(self, job):
        run = store.get_run(self.db.conn(), job.run_id)
        if run is None or run["status"] in store.TERMINAL_RUN or run["status"] == "waiting_approval":
            with self._fenced(job) as c:
                queue.complete(c, job)
            return
        with self._fenced(job) as c:
            store.update_run(c, run["id"], status="running", started_at=run["started_at"] or iso())

        while True:
            conn = self.db.conn()
            run = store.get_run(conn, job.run_id)
            if run["cancel_requested"]:
                return self._finish(job, run, "cancelled", "CANCELLED", "Cancelled by request")
            step = store.last_step(conn, run["id"])
            if step is None:
                step = self._open_step(job, run, run["snapshot"]["start"])
            elif step["status"] == "succeeded":
                if step["next_node"] is None:
                    return self._finish(job, run, "succeeded")
                step = self._open_step(job, run, step["next_node"])
            elif step["status"] == "waiting":
                if step["wake_reason"] == "approval":
                    with self._fenced(job) as c:
                        queue.complete(c, job)
                    return
                if step["wake_at"] and step["wake_at"] > now():
                    with self._fenced(job) as c:
                        queue.reschedule(c, job, step["wake_at"])
                    return
                if step["wake_reason"] == "delay":
                    self._complete_delay(job, run, step)
                    continue
            elif step["status"] in ("failed", "rejected"):
                return self._finish(job, run, "failed", step["error_code"], step["error"])
            # status == running (crash recovery) or waiting/retry (backoff elapsed): (re)execute
            if step is None:
                return
            if self._execute(job, run, step) is STOP:
                return

    # ------------------------------------------------------------ step lifecycle
    def _open_step(self, job, run, node_id):
        snap = run["snapshot"]
        with self._fenced(job) as c:
            fresh = store.get_run(c, run["id"])
            node = snap["nodes"].get(node_id)
            cap = snap["limits"]["max_steps"]
            if node is None or node["type"] not in NODE_TYPES:
                store.finish_run(c, run["id"], "failed", code="INVALID_DEFINITION",
                                 message=f"Node '{node_id}' is missing or has an unknown type")
            elif fresh["step_count"] >= cap:
                store.finish_run(c, run["id"], "failed", code="STEP_CAP_EXCEEDED",
                                 message=f"Step cap exceeded: run reached limits.max_steps={cap} executed nodes")
            else:
                seq = fresh["step_count"] + 1
                step = store.insert_step(c, run_id=run["id"], seq=seq, node_id=node_id,
                                         node_type=node["type"], idempotency_key=f"relay:{run['id']}:{seq}")
                store.update_run(c, run["id"], step_count=seq, current_node=node_id)
                return step
            queue.complete(c, job)
        return None

    def _tpl_context(self, conn, run) -> dict:
        nodes = {}
        for s in store.list_steps(conn, run["id"]):
            if s["status"] == "succeeded":
                nodes[s["node_id"]] = {"output": s["output"], "status": "succeeded"}
        return {"trigger": run["trigger"], "nodes": nodes,
                "run": {"id": run["id"], "workflowId": run["workflow_id"]}}

    def _execute(self, job, run, step):
        node = run["snapshot"]["nodes"][step["node_id"]]
        handler = HANDLERS[node["type"]]
        ctx = NodeContext(run=run, step=step, node=node, settings=self.settings, world=self.world,
                          ai=self.ai, idempotency_key=step["idempotency_key"])
        conn = self.db.conn()
        try:
            ctx.params = handler.resolve(node["params"], self._tpl_context(conn, run), ctx)
        except NodeError as e:
            return self._fail_step(job, run, step, e)
        if NODE_TYPES[node["type"]]["requires_approval"]:
            fingerprint = store.action_fingerprint({"type": node["type"], "params": ctx.params})
            if not store.has_approved_before(conn, run["id"], step["seq"], fingerprint):
                return self._fail_step(job, run, step, ApprovalRequired(
                    f"Node '{node['id']}' has no approval for this exact action and parameters"))

        log_ = list(step["attempt_log"])
        if log_ and "finishedAt" not in log_[-1]:
            log_[-1].update(finishedAt=iso(), outcome="abandoned")   # previous worker died mid-attempt
        attempt = step["attempts"] + 1
        entry = {"n": attempt, "startedAt": iso()}
        with self._fenced(job) as c:
            store.update_step(c, step["id"], status="running", attempts=attempt, wake_at=None, wake_reason=None,
                              resolved_input=handler.trace_input(ctx.params), attempt_log=log_ + [entry],
                              started_at=step["started_at"] or iso(), error=None, error_code=None)
        step["attempt_log"], step["attempts"] = log_ + [entry], attempt
        t0 = time.monotonic()
        self.faults.maybe_crash("before_effect", node["id"])
        try:
            outcome = handler.run(ctx)
        except TransientError as e:
            return self._on_transient(job, run, step, node, e, entry, t0)
        except NodeError as e:
            return self._fail_step(job, run, step, e, entry, t0)
        self.faults.maybe_crash("after_effect", node["id"])
        return self._complete(job, run, step, node, outcome, entry, t0)

    # ---------------------------------------------------------------- outcomes
    @staticmethod
    def _close_entry(step, entry, t0, outcome, error=None, detail=None):
        entry.update(finishedAt=iso(), durationMs=int((time.monotonic() - t0) * 1000), outcome=outcome)
        if error:
            entry["error"] = error
        if detail:
            entry["detail"] = detail
        return step["attempt_log"]

    def _complete(self, job, run, step, node, o, entry, t0):
        dur = int((time.monotonic() - t0) * 1000)
        tokens = dict(prompt_tokens=step["prompt_tokens"] + o.tokens[0],
                      completion_tokens=step["completion_tokens"] + o.tokens[1])
        if o.wait_reason == "approval":
            self._close_entry(step, entry, t0, "waiting_approval")
            with self._fenced(job) as c:
                store.update_step(c, step["id"], status="waiting", wake_reason="approval",
                                  attempt_log=step["attempt_log"], **tokens)
                # Bind the approval to the immediately-following sensitive action after
                # resolving its templates against the same persisted run context.
                fingerprint = None
                approval_context = o.approval["context"]
                next_id = node.get("next")
                next_node = run["snapshot"]["nodes"].get(next_id) if next_id else None
                if next_node and NODE_TYPES[next_node["type"]]["requires_approval"]:
                    next_handler = HANDLERS[next_node["type"]]
                    next_ctx = NodeContext(run=run, step=step, node=next_node, settings=self.settings,
                                           world=self.world, ai=self.ai, idempotency_key=step["idempotency_key"])
                    next_params = next_handler.resolve(next_node["params"], self._tpl_context(c, run), next_ctx)
                    bound_action = {"type": next_node["type"], "params": next_params}
                    fingerprint = store.action_fingerprint(bound_action)
                    approval_context = dict(approval_context) if isinstance(approval_context, dict) else {"details": approval_context}
                    approval_context["authorizedAction"] = bound_action
                store.insert_approval(c, run_id=run["id"], step_id=step["id"], node_id=node["id"],
                                      title=o.approval["title"], context=approval_context,
                                      action_fingerprint=fingerprint)
                store.update_run(c, run["id"], status="waiting_approval")
                queue.complete(c, job)
            return STOP
        if o.wait_until:
            self._close_entry(step, entry, t0, "waiting_delay")
            with self._fenced(job) as c:
                store.update_step(c, step["id"], status="waiting", wake_reason="delay", wake_at=o.wait_until,
                                  output=o.output, attempt_log=step["attempt_log"], **tokens)
                queue.reschedule(c, job, o.wait_until)
            return STOP
        nxt = node.get("next") if o.next_node is UNSET else o.next_node
        self._close_entry(step, entry, t0, "succeeded", detail=o.detail)
        with self._fenced(job) as c:
            store.update_step(c, step["id"], status="succeeded", output=o.output, next_node=nxt,
                              attempt_log=step["attempt_log"], flags=o.flags, finished_at=iso(),
                              duration_ms=dur, **tokens)
        return CONTINUE

    def _complete_delay(self, job, run, step):
        node = run["snapshot"]["nodes"][step["node_id"]]
        with self._fenced(job) as c:
            store.update_step(c, step["id"], status="succeeded", next_node=node.get("next"),
                              wake_reason=None, finished_at=iso())

    def _on_transient(self, job, run, step, node, e, entry, t0):
        self._close_entry(step, entry, t0, "transient_error", error=e.message)
        failures = sum(1 for a in step["attempt_log"] if a.get("outcome") == "transient_error")
        retry = node.get("retry") or {}
        max_attempts = int(retry.get("max_attempts", self.settings.retry_max_attempts))
        if failures >= max_attempts:
            exhausted = NodeError(f"Retries exhausted after {failures} attempts: {e.message}",
                                  code="RETRIES_EXHAUSTED", tokens=e.tokens)
            return self._fail_step(job, run, step, exhausted, entry, t0, entry_closed=True)
        base = float(retry.get("backoff_seconds", self.settings.retry_backoff_seconds))
        wake = now() + min(self.settings.retry_backoff_cap, base * 2 ** (failures - 1))
        with self._fenced(job) as c:
            store.update_step(c, step["id"], status="waiting", wake_reason="retry", wake_at=wake,
                              error=e.message, error_code=e.code, attempt_log=step["attempt_log"])
            queue.reschedule(c, job, wake)
        return STOP

    def _fail_step(self, job, run, step, e: NodeError, entry=None, t0=None, entry_closed=False):
        if entry is not None and not entry_closed:
            self._close_entry(step, entry, t0 or time.monotonic(), "failed", error=e.message, detail=e.detail)
        flags = (e.detail or {}).get("flags", []) if isinstance(e.detail, dict) else []
        with self._fenced(job) as c:
            store.update_step(c, step["id"], status="failed", error=e.message, error_code=e.code,
                              attempt_log=step["attempt_log"], flags=flags, finished_at=iso(),
                              prompt_tokens=step["prompt_tokens"] + e.tokens[0],
                              completion_tokens=step["completion_tokens"] + e.tokens[1])
            store.finish_run(c, run["id"], "failed", code=e.code, message=e.message)
            queue.complete(c, job)
        return STOP

    def _finish(self, job, run, status, code=None, message=None):
        with self._fenced(job) as c:
            store.finish_run(c, run["id"], status, code=code, message=message)
            queue.complete(c, job)
