import unittest
from tests import support
from relay.engine.executor import FaultInjector
from relay.errors import SimulatedCrash


def crash():
    raise SimulatedCrash()


class CrashRecoveryAndIdempotency(unittest.TestCase):
    def tearDown(self):
        self.env.close()

    def test_crash_after_side_effect_resumes_without_duplicating(self):
        """Worst case: effect applied, worker dies before recording it."""
        self.env = support.Env(faults=FaultInjector("after_effect:notify_received", kill=crash))
        self.env.publish_seed("wf_slow_fulfillment")
        rid = self.env.trigger("wf_slow_fulfillment", {"order_id": "ord_2003"})
        with self.assertRaises(SimulatedCrash):
            self.env.worker.run_once()
        # the effect happened exactly once so far, but the step was never marked done
        self.assertEqual(len(self.env.executed("/email/send")), 1)
        self.assertEqual(self.env.steps(rid)[-1]["status"], "running")

        import time; time.sleep(0.4)                      # lease expires -> another worker may recover
        run = self.env.until_status(rid, "succeeded", "failed", timeout=15)
        self.assertEqual(run["status"], "succeeded", run)

        emails = [e for e in self.env.ledger() if e["path"] == "/email/send"]
        self.assertEqual(sum(e["executed"] for e in emails), 1)          # NO duplicate effect
        self.assertEqual(sum(e["replayed"] for e in emails), 1)          # re-sent, deduped by key
        self.assertEqual(len({e["idempotency_key"] for e in emails}), 1)
        step = [s for s in self.env.steps(rid) if s["node_id"] == "notify_received"][0]
        self.assertEqual(step["attempts"], 2)
        self.assertEqual(step["attempt_log"][0]["outcome"], "abandoned")
        self.assertTrue(step["output"]["replayed"])
        self.assertEqual(len(self.env.executed("/chat/message")), 1)     # later steps ran once

    def test_every_side_effect_key_is_executed_at_most_once_across_the_run(self):
        self.env = support.Env()
        self.env.publish_seed("wf_slow_fulfillment")
        rid = self.env.trigger("wf_slow_fulfillment", {"order_id": "ord_2003"})
        self.env.until_status(rid, "succeeded", timeout=15)
        keys = [e["idempotency_key"] for e in self.env.ledger() if e["executed"]]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertTrue(all(k.startswith(f"relay:{rid}:") for k in keys))

    def test_retry_after_transient_failure_reuses_the_same_key(self):
        self.env = support.Env()
        self.env.publish_seed("wf_slow_fulfillment")
        support.mock_world.WORLD.config["mode"] = "down"
        rid = self.env.trigger("wf_slow_fulfillment", {"order_id": "ord_2003"})
        self.env.worker.run_once()                                       # fetch_order fails transiently
        self.assertEqual(self.env.steps(rid)[0]["status"], "waiting")
        support.mock_world.WORLD.config["mode"] = "normal"
        run = self.env.until_status(rid, "succeeded", "failed", timeout=15)
        self.assertEqual(run["status"], "succeeded")
        self.assertGreaterEqual(self.env.steps(rid)[0]["attempts"], 2)
        self.assertEqual(self.env.steps(rid)[0]["idempotency_key"], f"relay:{rid}:1")

    def test_retries_exhausted_fails_the_run(self):
        self.env = support.Env(retry_max_attempts=2)
        self.env.publish_seed("wf_slow_fulfillment")
        support.mock_world.WORLD.config["mode"] = "down"
        rid = self.env.trigger("wf_slow_fulfillment", {"order_id": "ord_2003"})
        run = self.env.until_status(rid, "failed", timeout=15)
        self.assertEqual((run["status"], run["error_code"]), ("failed", "RETRIES_EXHAUSTED"))
        self.assertEqual(self.env.steps(rid)[0]["attempts"], 2)

    def test_poisoned_run_stops_crash_looping(self):
        self.env = support.Env(max_recoveries=1)
        always = FaultInjector("after_effect:notify_received", kill=crash)
        self.env.executor.faults = always
        self.env.publish_seed("wf_slow_fulfillment")
        rid = self.env.trigger("wf_slow_fulfillment", {"order_id": "ord_2003"})
        import time
        for _ in range(4):
            always.fired = False
            try:
                self.env.worker.run_once()
            except SimulatedCrash:
                pass
            time.sleep(0.4)
        self.env.worker.run_once()
        run = self.env.run(rid)
        self.assertEqual((run["status"], run["error_code"]), ("failed", "WORKER_CRASH_LOOP"))


if __name__ == "__main__":
    unittest.main()
