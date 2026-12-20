#!/usr/bin/env python3
"""Local stand-in for the capstone's mock world (stdlib only).

Endpoints: POST /email/send, POST /chat/message, GET /orders[/{id}],
POST /orders/{id}/refund|cancel|ship, GET /shipments/{order_id},
GET /admin/ledger, POST /admin/config, POST /admin/reset, GET /flaky.

Every mutating POST honours the `Idempotency-Key` header: the first call executes
and is recorded; later calls with the same key are replayed (executed=false).
The ledger is what the duplicate-effect check inspects.
Use the official scripts/mock_world.py for final verification; this one exists so
the repo is self-contained and testable.
"""
import argparse
import copy
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SEED_ORDERS = {
    "ord_2001": {"id": "ord_2001", "customer": "Asha Verma", "customer_email": "asha@example.com", "total_usd": 120.0, "status": "delivered"},
    "ord_2002": {"id": "ord_2002", "customer": "Rohan Das", "customer_email": "rohan@example.com", "total_usd": 89.5, "status": "delivered"},
    "ord_2003": {"id": "ord_2003", "customer": "Meera Iyer", "customer_email": "meera@example.com", "total_usd": 45.0, "status": "processing"},
}
NEVER_SHIPS = {"ord_9001"}


class World:
    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        with self.lock:
            self.orders = copy.deepcopy(SEED_ORDERS)
            self.ledger, self.replays, self.flaky_calls = [], {}, {}
            self.config = {"mode": "normal", "latency_ms": 0}   # mode: normal | down

    def record(self, **kw):
        entry = {"id": len(self.ledger) + 1, "ts": time.time(), **kw}
        self.ledger.append(entry)
        return entry


WORLD = World()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, status, payload, headers=None):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(n)) if n else {}
        except ValueError:
            return {}

    def do_GET(self):
        w, path = WORLD, self.path.split("?")[0]
        if w.config["latency_ms"]:
            time.sleep(w.config["latency_ms"] / 1000)
        if path == "/admin/ledger":
            return self._send(200, {"entries": w.ledger})
        if w.config["mode"] == "down" and not path.startswith("/admin"):
            return self._send(503, {"error": "world is down"})
        if path == "/orders":
            return self._send(200, {"orders": list(w.orders.values())})
        if path.startswith("/orders/"):
            o = w.orders.get(path.split("/")[2])
            return self._send(200, o) if o else self._send(404, {"error": "order not found"})
        if path.startswith("/shipments/"):
            oid = path.split("/")[2]
            shipped = oid in w.orders and oid not in NEVER_SHIPS and w.orders[oid]["status"] == "shipped"
            return self._send(200, {"order_id": oid, "status": "shipped" if shipped else "pending"})
        if path == "/flaky":      # fails the first N calls per key, then succeeds
            q = dict(p.split("=") for p in self.path.split("?")[1].split("&")) if "?" in self.path else {}
            key, n = q.get("key", "k"), int(q.get("fail_times", 2))
            w.flaky_calls[key] = w.flaky_calls.get(key, 0) + 1
            return self._send(503, {"error": "flaky"}) if w.flaky_calls[key] <= n else self._send(200, {"ok": True})
        if path == "/health":
            return self._send(200, {"status": "ok"})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        w, path, body = WORLD, self.path.split("?")[0], None
        body = self._body()
        if path == "/admin/reset":
            w.reset()
            return self._send(200, {"ok": True})
        if path == "/admin/config":
            w.config.update({k: v for k, v in body.items() if k in w.config})
            return self._send(200, w.config)
        if w.config["latency_ms"]:
            time.sleep(w.config["latency_ms"] / 1000)
        if w.config["mode"] == "down":
            return self._send(503, {"error": "world is down"})
        key = self.headers.get("Idempotency-Key")
        with w.lock:
            if key and key in w.replays:
                status, payload = w.replays[key]
                w.record(method="POST", path=path, idempotency_key=key, status=status, executed=False, replayed=True, body=body)
                return self._send(status, payload, {"X-Idempotent-Replayed": "true"})
            status, payload = self._execute(w, path, body)
            if key and status < 500:
                w.replays[key] = (status, payload)
            w.record(method="POST", path=path, idempotency_key=key, status=status,
                     executed=status < 400, replayed=False, body=body)
        self._send(status, payload)

    @staticmethod
    def _execute(w, path, body):
        parts = path.strip("/").split("/")
        if path == "/email/send":
            if not body.get("to"):
                return 422, {"error": "'to' is required"}
            return 200, {"id": f"msg_{len(w.ledger) + 1}", "sent": True}
        if path == "/chat/message":
            return 200, {"id": f"chat_{len(w.ledger) + 1}", "posted": True}
        if len(parts) == 3 and parts[0] == "orders":
            order = w.orders.get(parts[1])
            if not order:
                return 404, {"error": "order not found"}
            action = parts[2]
            if action == "refund":
                amount = float(body.get("amount_usd", order["total_usd"]))
                if order["status"] == "refunded":
                    return 409, {"error": "order already refunded"}
                if amount > order["total_usd"]:
                    return 422, {"error": "refund exceeds order total"}
                order["status"] = "refunded"
                return 200, {"refund_id": f"rf_{len(w.ledger) + 1}", "amount_usd": amount}
            if action in ("cancel", "ship"):
                order["status"] = "cancelled" if action == "cancel" else "shipped"
                return 200, {"order_id": order["id"], "status": order["status"]}
        return 404, {"error": "not found"}


def serve(port: int, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9210)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()
    print(f"mock world on http://{args.host}:{args.port}")
    serve(args.port, args.host).serve_forever()
