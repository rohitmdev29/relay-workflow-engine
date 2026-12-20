import unittest
from tests import support


class EngineFlows(unittest.TestCase):
    def tearDown(self):
        self.env.close()

    def test_deterministic_workflow_with_approval_end_to_end(self):
        self.env = support.Env()
        self.env.publish_seed("wf_expense_approval")
        rid = self.env.trigger("wf_expense_approval", {"employee": "K", "employee_email": "k@x.c", "amount_usd": 1800})
        self.assertEqual(self.env.until_status(rid, "waiting_approval")["status"], "waiting_approval")
        self.env.approve(rid)
        run = self.env.until_status(rid, "succeeded", "failed")
        self.assertEqual(run["status"], "succeeded")
        self.assertEqual([s["node_id"] for s in self.env.steps(rid)],
                         ["check_amount", "manager_approval", "notify_approved"])

    def test_condition_branch_skips_approval_for_small_amounts(self):
        self.env = support.Env()
        self.env.publish_seed("wf_expense_approval")
        rid = self.env.trigger("wf_expense_approval", {"employee": "P", "employee_email": "p@x.c", "amount_usd": 120})
        self.assertEqual(self.env.until_status(rid, "succeeded", "failed")["status"], "succeeded")
        self.assertEqual([s["node_id"] for s in self.env.steps(rid)], ["check_amount", "notify_auto"])

    def test_ai_node_branching_routes_non_refund_to_support_chat(self):
        self.env = support.Env()
        self.env.publish_seed("wf_support_triage")
        rid = self.env.trigger("wf_support_triage", {"order_id": "ord_2003", "message": "Where is my order? tracking is stuck"})
        run = self.env.until_status(rid, "succeeded", "failed")
        self.assertEqual(run["status"], "succeeded", run)
        self.assertEqual([s["node_id"] for s in self.env.steps(rid)],
                         ["fetch_order", "classify", "is_refund", "notify_support"])
        self.assertEqual(len(self.env.executed("/chat/message")), 1)

    def test_reject_ends_run_cleanly_without_side_effects(self):
        self.env = support.Env()
        self.env.publish_seed("wf_expense_approval")
        rid = self.env.trigger("wf_expense_approval", {"employee": "K", "employee_email": "k@x.c", "amount_usd": 900})
        self.env.until_status(rid, "waiting_approval")
        self.env.approve(rid, "reject")
        run = self.env.run(rid)
        self.assertEqual((run["status"], run["error_code"]), ("cancelled", "APPROVAL_REJECTED"))
        self.assertEqual(self.env.ledger(), [])

    def test_double_decision_conflicts(self):
        self.env = support.Env()
        self.env.publish_seed("wf_expense_approval")
        rid = self.env.trigger("wf_expense_approval", {"employee": "K", "employee_email": "k@x.c", "amount_usd": 900})
        self.env.until_status(rid, "waiting_approval")
        self.env.approve(rid)
        from relay.errors import Conflict
        from relay import store
        ap = store.list_approvals(self.env.db.conn(), run_id=rid)[0]
        from relay.engine import runs
        with self.assertRaises(Conflict):
            runs.decide_approval(self.env.db, ap["id"], "approve", "x", None)

    def test_durable_delay_does_not_block_and_completes(self):
        self.env = support.Env()
        self.env.publish_seed("wf_slow_fulfillment")
        rid = self.env.trigger("wf_slow_fulfillment", {"order_id": "ord_2003"})
        run = self.env.until_status(rid, "succeeded", "failed", timeout=15)
        self.assertEqual(run["status"], "succeeded")
        delay = [s for s in self.env.steps(rid) if s["node_id"] == "warehouse_delay"][0]
        self.assertEqual(delay["status"], "succeeded")

    def test_cancel_a_run_waiting_for_approval(self):
        self.env = support.Env()
        self.env.publish_seed("wf_expense_approval")
        rid = self.env.trigger("wf_expense_approval", {"employee": "K", "employee_email": "k@x.c", "amount_usd": 900})
        self.env.until_status(rid, "waiting_approval")
        from relay.engine import runs
        cancelled = runs.cancel_run(self.env.db, rid)
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(self.env.run(rid)["status"], "cancelled")
        self.assertEqual(__import__('relay.store', fromlist=['list_approvals']).list_approvals(self.env.db.conn(), "pending"), [])

    def test_trace_contains_inputs_outputs_attempts_timing_and_tokens(self):
        self.env = support.Env()
        self.env.publish_seed("wf_support_triage")
        rid = self.env.trigger("wf_support_triage", {"order_id": "ord_2003", "message": "where is my order"})
        self.env.until_status(rid, "succeeded")
        from relay import store
        steps = self.env.steps(rid)
        ai = [step for step in steps if step["node_type"] == "ai"][0]
        self.assertIn("prompt", ai["resolved_input"])
        self.assertIn("category", ai["output"])
        self.assertGreater(ai["prompt_tokens"], 0)
        self.assertEqual(ai["attempts"], 1)
        self.assertIsNotNone(ai["duration_ms"])
        self.assertGreater(sum(step["prompt_tokens"] for step in steps), 0)

    def test_template_error_fails_the_step_loudly(self):
        self.env = support.Env()
        self.env.publish_seed("wf_expense_approval")
        rid = self.env.trigger("wf_expense_approval", {"employee": "K"})            # amount_usd missing
        run = self.env.until_status(rid, "failed")
        self.assertEqual(run["error_code"], "TEMPLATE_ERROR")

    def test_permanent_business_error_is_not_retried(self):
        self.env = support.Env()
        wf = {"start": "r", "nodes": [{"id": "r", "type": "http_request", "params": {"url": "/orders/ord_nope"}}]}
        self.env.publish("wf_404", wf)
        rid = self.env.trigger("wf_404", {})
        run = self.env.until_status(rid, "failed")
        self.assertEqual(run["error_code"], "HTTP_404")
        self.assertEqual(self.env.steps(rid)[0]["attempts"], 1)

    def test_ssrf_guard_blocks_unlisted_hosts(self):
        self.env = support.Env()
        wf = {"start": "r", "nodes": [{"id": "r", "type": "http_request", "params": {"url": "http://169.254.169.254/latest"}}]}
        self.env.publish("wf_ssrf", wf)
        rid = self.env.trigger("wf_ssrf", {})
        self.assertEqual(self.env.until_status(rid, "failed")["error_code"], "HOST_NOT_ALLOWED")


if __name__ == "__main__":
    unittest.main()
