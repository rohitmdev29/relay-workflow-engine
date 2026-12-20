"""Shared test harness: temp DB + in-process mock world + executor/worker."""
import dataclasses
import os
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "devtools"))

import mock_world  # noqa: E402
from relay import queue, store  # noqa: E402
from relay.ai.provider import RuleBasedProvider  # noqa: E402
from relay.config import Settings  # noqa: E402
from relay.db import Database  # noqa: E402
from relay.engine import runs as run_service  # noqa: E402
from relay.engine.executor import FaultInjector, RunExecutor  # noqa: E402
from relay.engine.worker import Worker  # noqa: E402
from relay.util import iso  # noqa: E402
from relay.world import WorldClient  # noqa: E402

import json  # noqa: E402

with open(os.path.join(ROOT, "data", "seed_workflows.json")) as fh:
    SEEDS = {w["id"]: w for w in json.load(fh)["workflows"]}


class Env:
    def __init__(self, ai=None, faults=None, **overrides):
        self.tmp = tempfile.mkdtemp()
        mock_world.WORLD.reset()
        self.server = mock_world.serve(0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        port = self.server.server_address[1]
        base = dict(db_path=os.path.join(self.tmp, "t.db"), world_url=f"http://127.0.0.1:{port}",
                    demo_token="", lease_seconds=0.3, poll_interval=0.02, retry_backoff_seconds=0.05,
                    world_timeout=1.0, ai_timeout=2.0)
        base.update(overrides)
        self.settings = Settings(**base)
        self.db = Database(self.settings.db_path)
        self.world = WorldClient(self.settings.world_url, self.settings.world_timeout)
        self.ai = ai or RuleBasedProvider()
        self.executor = RunExecutor(self.db, self.settings, self.world, self.ai, faults or FaultInjector())
        self.worker = Worker(self.db, self.settings, self.executor, "test-worker")

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    # --- helpers
    def publish(self, wf_id, definition, secret="s3cret"):
        with self.db.tx() as c:
            store.insert_workflow(c, id=wf_id, name=wf_id, description="", definition=definition, webhook_secret=secret)
            store.update_workflow(c, wf_id, status="published", version=1, published_at=iso())

    def publish_seed(self, wf_id):
        self.publish(wf_id, SEEDS[wf_id]["definition"])

    def trigger(self, wf_id, body, key=None):
        wf = store.get_workflow(self.db.conn(), wf_id)
        run, _ = run_service.start_run(self.db, self.settings, wf, trigger_type="manual", body=body,
                                       headers={}, idempotency_key=key)
        return run["id"]

    def run(self, run_id):
        return store.get_run(self.db.conn(), run_id)

    def steps(self, run_id):
        return store.list_steps(self.db.conn(), run_id)

    def drain(self, timeout=10, until=None):
        self.worker.drain(timeout, until)

    def until_status(self, run_id, *statuses, timeout=10):
        self.drain(timeout, until=lambda: self.run(run_id)["status"] in statuses)
        return self.run(run_id)

    def ledger(self):
        return list(mock_world.WORLD.ledger)

    def executed(self, path_part):
        return [e for e in self.ledger() if path_part in e["path"] and e["executed"]]

    def approve(self, run_id, decision="approve"):
        ap = store.list_approvals(self.db.conn(), "pending", run_id)[0]
        return run_service.decide_approval(self.db, ap["id"], decision, "tester", "ok")

