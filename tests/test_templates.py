import unittest
from tests import support  # noqa: F401
from relay.errors import TemplateError
from relay.templates import extract_refs, render

CTX = {"trigger": {"body": {"order": "ord_1", "amount": 42, "items": [{"sku": "a"}, {"sku": "b"}],
                            "evil": "{{nodes.x.output}}"}},
       "nodes": {"fetch": {"output": {"body": {"total": 9.5}}}}, "run": {"id": "run_1"}}


class TemplateResolution(unittest.TestCase):
    def test_single_expression_keeps_native_type(self):
        self.assertEqual(render("{{trigger.body.amount}}", CTX), 42)
        self.assertEqual(render("{{ nodes.fetch.output.body.total }}", CTX), 9.5)

    def test_interpolation_and_indexing(self):
        self.assertEqual(render("order {{trigger.body.order}} sku {{trigger.body.items[1].sku}}", CTX),
                         "order ord_1 sku b")

    def test_nested_structures_are_resolved(self):
        out = render({"a": ["{{trigger.body.order}}", 1], "b": {"c": "{{run.id}}"}}, CTX)
        self.assertEqual(out, {"a": ["ord_1", 1], "b": {"c": "run_1"}})

    def test_missing_reference_fails_loudly(self):
        with self.assertRaises(TemplateError):
            render("{{trigger.body.nope}}", CTX)
        with self.assertRaises(TemplateError):
            render("{{secrets.token}}", CTX)

    def test_substituted_values_are_never_re_evaluated(self):
        # a payload that *contains* template syntax must stay inert text
        self.assertEqual(render("{{trigger.body.evil}}", CTX), "{{nodes.x.output}}")
        self.assertEqual(render("m={{trigger.body.evil}}", CTX), "m={{nodes.x.output}}")

    def test_extract_refs(self):
        refs = extract_refs({"a": "{{trigger.body.x}}", "b": ["hi {{nodes.n.output.y}}"]})
        self.assertEqual(sorted(refs), ["nodes.n.output.y", "trigger.body.x"])


if __name__ == "__main__":
    unittest.main()
