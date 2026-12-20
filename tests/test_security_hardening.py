"""Regression tests for malformed schema input and redirect-based SSRF bypasses."""
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from relay import jsonschema_lite
from relay.errors import PermanentError
from relay.world import WorldClient


class SchemaHardeningTests(unittest.TestCase):
    def test_malformed_schema_shapes_return_errors_instead_of_raising(self):
        malformed = [
            {"type": 7},
            {"type": []},
            {"properties": []},
            {"required": ["name", 3]},
            {"items": "string"},
            {"anyOf": 3},
            {"pattern": 12},
            {"minLength": True},
        ]
        for schema in malformed:
            with self.subTest(schema=schema):
                self.assertTrue(jsonschema_lite.check_schema(schema))

    def test_false_items_schema_rejects_non_empty_arrays(self):
        self.assertEqual(jsonschema_lite.validate([], {"type": "array", "items": False}), [])
        self.assertTrue(jsonschema_lite.validate(["not allowed"], {"type": "array", "items": False}))

    def test_valid_nested_schema_is_accepted(self):
        schema = {"type": "object", "properties": {
            "name": {"type": "string", "minLength": 1},
            "tags": {"type": "array", "items": {"type": "string"}},
        }, "required": ["name"], "additionalProperties": False}
        self.assertEqual(jsonschema_lite.check_schema(schema), [])
        self.assertEqual(jsonschema_lite.validate({"name": "Relay", "tags": ["ai"]}, schema), [])


class RedirectHardeningTests(unittest.TestCase):
    def test_world_client_does_not_follow_redirects(self):
        reached = []

        class Destination(BaseHTTPRequestHandler):
            def do_GET(self):
                reached.append(True)
                self.send_response(200)
                self.end_headers()

            def log_message(self, *_):
                pass

        destination = HTTPServer(("127.0.0.1", 0), Destination)
        target = f"http://127.0.0.1:{destination.server_port}/private"

        class Redirector(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", target)
                self.end_headers()

            def log_message(self, *_):
                pass

        redirector = HTTPServer(("127.0.0.1", 0), Redirector)
        threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in (destination, redirector)]
        for thread in threads:
            thread.start()
        try:
            client = WorldClient(f"http://127.0.0.1:{redirector.server_port}", 2)
            with self.assertRaises(PermanentError) as caught:
                client.request("GET", "/start")
            self.assertEqual(caught.exception.code, "HTTP_REDIRECT_BLOCKED")
            self.assertEqual(reached, [])
        finally:
            redirector.shutdown()
            destination.shutdown()
            redirector.server_close()
            destination.server_close()


if __name__ == "__main__":
    unittest.main()

class ApprovalFingerprintTests(unittest.TestCase):
    def test_fingerprint_changes_when_refund_amount_or_order_changes(self):
        from relay.store import action_fingerprint
        base = {"type": "order_action", "params": {"action": "refund", "order_id": "A-1", "amount_usd": 25}}
        self.assertEqual(action_fingerprint(base), action_fingerprint(base))
        changed_amount = {"type": "order_action", "params": {"action": "refund", "order_id": "A-1", "amount_usd": 26}}
        changed_order = {"type": "order_action", "params": {"action": "refund", "order_id": "A-2", "amount_usd": 25}}
        self.assertNotEqual(action_fingerprint(base), action_fingerprint(changed_amount))
        self.assertNotEqual(action_fingerprint(base), action_fingerprint(changed_order))


class SSRFAddressTests(unittest.TestCase):
    def test_rejects_private_dns_answer(self):
        from unittest.mock import patch
        from relay.engine.nodes import resolve_public_ip
        records = [(None, None, None, None, ("127.0.0.1", 80))]
        with patch("relay.engine.nodes.socket.getaddrinfo", return_value=records):
            with self.assertRaises(ValueError):
                resolve_public_ip("attacker.example", 80)

    def test_returns_checked_public_address(self):
        from unittest.mock import patch
        from relay.engine.nodes import resolve_public_ip
        records = [(None, None, None, None, ("1.1.1.1", 443))]
        with patch("relay.engine.nodes.socket.getaddrinfo", return_value=records):
            self.assertEqual(resolve_public_ip("example.com", 443), "1.1.1.1")

class DatabaseOperationsTests(unittest.TestCase):
    def test_legacy_database_migrates_and_backup_restores(self):
        import os
        import sqlite3
        import tempfile
        from relay.db import Database
        from relay.maintenance import backup, restore
        with tempfile.TemporaryDirectory() as td:
            legacy = os.path.join(td, "legacy.db")
            # Construct the old approvals table shape to verify additive upgrade.
            c = sqlite3.connect(legacy)
            c.execute("CREATE TABLE approvals (id TEXT PRIMARY KEY, run_id TEXT, step_id TEXT, node_id TEXT, status TEXT, title TEXT, context TEXT, requested_at TEXT, decided_at TEXT, decided_by TEXT, comment TEXT)")
            c.commit(); c.close()
            db = Database(legacy)
            columns = {row[1] for row in db.conn().execute("PRAGMA table_info(approvals)")}
            self.assertIn("action_fingerprint", columns)
            backup_path = os.path.join(td, "backup.db")
            restored_path = os.path.join(td, "restored.db")
            backup(legacy, backup_path)
            restore(backup_path, restored_path)
            self.assertEqual(sqlite3.connect(restored_path).execute("PRAGMA integrity_check").fetchone()[0], "ok")
