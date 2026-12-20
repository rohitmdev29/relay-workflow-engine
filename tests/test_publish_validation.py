import copy
import unittest
from tests import support
from relay import definition


def wf(*nodes, **extra):
    return {"start": nodes[0]["id"], "nodes": list(nodes), **extra}


def codes(report, kind="errors"):
    return {e["code"] for e in report[kind]}


class PublishValidation(unittest.TestCase):
    def test_seed_workflows_are_valid(self):
        for wid, seed in support.SEEDS.items():
            report = definition.validate(seed["definition"])
            self.assertEqual(report["errors"], [], wid)

    def test_unknown_node_type(self):
        self.assertIn("UNKNOWN_NODE_TYPE", codes(definition.validate(wf({"id": "a", "type": "teleport"}))))

    def test_missing_required_params(self):
        r = definition.validate(wf({"id": "a", "type": "http_request", "params": {}}))
        self.assertIn("MISSING_PARAM", codes(r))
        r = definition.validate(wf({"id": "a", "type": "ai", "params": {"prompt": "x"}}))
        self.assertIn("MISSING_PARAM", codes(r))

    def test_dangling_next_and_branch_references(self):
        r = definition.validate(wf({"id": "a", "type": "delay", "params": {"seconds": 1}, "next": "ghost"}))
        self.assertIn("UNKNOWN_NODE_REFERENCE", codes(r))
        r = definition.validate(wf({"id": "c", "type": "condition", "params": {"expression": "1 == 1"}, "on_true": "x"}))
        self.assertIn("UNKNOWN_NODE_REFERENCE", codes(r))

    def test_start_duplicate_and_empty(self):
        self.assertIn("START_NOT_FOUND", codes(definition.validate({"start": "zzz", "nodes": [
            {"id": "a", "type": "delay", "params": {"seconds": 0}}]})))
        self.assertIn("DUPLICATE_NODE_ID", codes(definition.validate(wf(
            {"id": "a", "type": "delay", "params": {"seconds": 0}}, {"id": "a", "type": "delay", "params": {"seconds": 0}}))))
        self.assertTrue(definition.validate({"nodes": []})["errors"])
        self.assertTrue(definition.validate("nope")["errors"])

    def test_invalid_ai_schema_and_limits(self):
        r = definition.validate(wf({"id": "a", "type": "ai", "params": {"prompt": "p", "output_schema": {"type": "wat"}}}))
        self.assertIn("INVALID_SCHEMA", codes(r))
        r = definition.validate(wf({"id": "a", "type": "delay", "params": {"seconds": 0}}, limits={"max_steps": 0}))
        self.assertIn("INVALID_LIMIT", codes(r))

    def test_template_must_reference_existing_node(self):
        r = definition.validate(wf({"id": "a", "type": "notify", "params": {"message": "{{nodes.ghost.output.x}}"}}))
        self.assertIn("UNKNOWN_TEMPLATE_NODE", codes(r))

    def test_sensitive_node_without_approval_is_flagged(self):
        r = definition.validate(wf({"id": "a", "type": "order_action",
                                    "params": {"action": "refund", "order_id": "ord_1"}}))
        self.assertEqual(r["errors"], [])
        self.assertIn("SENSITIVE_NODE_NOT_GATED", codes(r, "warnings"))

    def test_loops_are_legal_but_unreachable_nodes_warn(self):
        r = definition.validate(wf({"id": "a", "type": "delay", "params": {"seconds": 0}, "next": "a"},
                                   {"id": "orphan", "type": "delay", "params": {"seconds": 0}}))
        self.assertEqual(r["errors"], [])
        self.assertIn("UNREACHABLE_NODE", codes(r, "warnings"))


if __name__ == "__main__":
    unittest.main()
