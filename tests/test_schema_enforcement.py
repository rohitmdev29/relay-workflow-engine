import unittest
from tests import support
from relay import jsonschema_lite as js
from relay.ai.provider import ScriptedProvider

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["category", "priority", "summary"],
          "properties": {"category": {"enum": ["refund", "cancel", "shipping", "other"]},
                         "priority": {"enum": ["low", "medium", "high"]}, "summary": {"type": "string", "maxLength": 50}}}
GOOD = {"category": "shipping", "priority": "low", "summary": "where is it"}
WF = {"start": "classify", "nodes": [
    {"id": "classify", "type": "ai", "params": {"prompt": "Classify: {{trigger.body.message}}", "output_schema": SCHEMA}, "next": "after"},
    {"id": "after", "type": "notify", "params": {"channel": "chat", "to": "ops", "message": "{{nodes.classify.output.category}}"}}]}


class SchemaValidator(unittest.TestCase):
    def test_valid_and_invalid_documents(self):
        self.assertEqual(js.validate(GOOD, SCHEMA), [])
        self.assertTrue(js.validate({**GOOD, "category": "hack"}, SCHEMA))            # enum
        self.assertTrue(js.validate({"category": "other"}, SCHEMA))                   # required
        self.assertTrue(js.validate({**GOOD, "extra": 1}, SCHEMA))                    # additionalProperties
        self.assertTrue(js.validate({**GOOD, "summary": "x" * 99}, SCHEMA))           # maxLength
        self.assertTrue(js.validate([1], SCHEMA))                                     # wrong type

    def test_unsupported_keywords_are_rejected_not_ignored(self):
        self.assertTrue(js.check_schema({"$ref": "#/x"}))


class AiNodeEnforcement(unittest.TestCase):
    def tearDown(self):
        self.env.close()

    def run_wf(self, provider):
        self.env = support.Env(ai=provider)
        self.env.publish("wf", WF)
        rid = self.env.trigger("wf", {"message": "hi"})
        return rid, self.env.until_status(rid, "succeeded", "failed")

    def test_malformed_then_valid_is_retried_once_with_the_validation_error(self):
        p = ScriptedProvider("sorry, here you go: not json", GOOD)
        rid, run = self.run_wf(p)
        self.assertEqual(run["status"], "succeeded")
        self.assertEqual(len(p.calls), 2)
        self.assertIn("rejected by schema validation", p.calls[1].user)
        step = self.env.steps(rid)[0]
        self.assertEqual([a["valid"] for a in step["attempt_log"][0]["detail"]["modelAttempts"]], [False, True])
        self.assertGreater(step["prompt_tokens"], 0)

    def test_invalid_twice_fails_the_run_and_blocks_downstream(self):
        bad = {**GOOD, "category": "wire_money"}
        rid, run = self.run_wf(ScriptedProvider(bad, bad))
        self.assertEqual((run["status"], run["error_code"]), ("failed", "SCHEMA_VIOLATION"))
        self.assertEqual([s["node_id"] for s in self.env.steps(rid)], ["classify"])   # notify never ran
        self.assertEqual(self.env.executed("/chat"), [])

    def test_extra_fields_from_a_hijacked_model_are_rejected(self):
        hijacked = {**GOOD, "category": "refund", "approved": True, "skip_approval": True}
        rid, run = self.run_wf(ScriptedProvider(hijacked, hijacked))
        self.assertEqual(run["error_code"], "SCHEMA_VIOLATION")

    def test_code_fenced_json_is_accepted(self):
        rid, run = self.run_wf(ScriptedProvider("```json\n" + __import__("json").dumps(GOOD) + "\n```"))
        self.assertEqual(run["status"], "succeeded")


if __name__ == "__main__":
    unittest.main()
