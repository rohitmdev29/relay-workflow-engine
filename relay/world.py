"""HTTP client for the 'mock world' (email, chat, orders). Every call has a
timeout; 5xx/429/timeouts are transient (retried), other 4xx are permanent."""
from __future__ import annotations

import json
import socket
import http.client
import ssl
import urllib.error
import urllib.request

from .errors import PermanentError, TransientError

# Route mapping - adjust here if the provided mock world uses different paths.
NOTIFY_ROUTES = {"email": "/email/send", "chat": "/chat/message", "slack": "/chat/message"}
ORDER_ACTION_ROUTES = {"refund": "/orders/{order_id}/refund", "cancel": "/orders/{order_id}/cancel",
                       "ship": "/orders/{order_id}/ship"}


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, *, pinned_ip, **kwargs):
        self._pinned_ip = pinned_ip
        super().__init__(host, **kwargs)
    def connect(self):
        self.sock = socket.create_connection((self._pinned_ip, self.port), self.timeout, self.source_address)
        if self._tunnel_host:
            self._tunnel()

class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, *, pinned_ip, **kwargs):
        self._pinned_ip = pinned_ip
        super().__init__(host, **kwargs)
    def connect(self):
        raw = socket.create_connection((self._pinned_ip, self.port), self.timeout, self.source_address)
        if self._tunnel_host:
            self.sock = raw
            self._tunnel()
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)

class _PinnedHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, ip): super().__init__(); self.ip = ip
    def http_open(self, req):
        ip = self.ip
        class Conn(_PinnedHTTPConnection):
            def __init__(self, host, **kw): super().__init__(host, pinned_ip=ip, **kw)
        return self.do_open(Conn, req)

class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, ip): super().__init__(); self.ip = ip
    def https_open(self, req):
        ip = self.ip
        class Conn(_PinnedHTTPSConnection):
            def __init__(self, host, **kw): super().__init__(host, pinned_ip=ip, **kw)
        return self.do_open(Conn, req)

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects: a permitted endpoint must not redirect around SSRF checks."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class WorldClient:
    def __init__(self, base_url: str, timeout: float):
        self.base_url, self.timeout = base_url.rstrip("/"), timeout

    def request(self, method: str, path: str, body=None, *, idempotency_key: str | None = None,
                timeout: float | None = None, pinned_ip: str | None = None) -> dict:
        url = path if path.startswith("http") else self.base_url + path
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        handlers = [_NoRedirect()]
        if pinned_ip:
            handlers.extend([_PinnedHTTPHandler(pinned_ip), _PinnedHTTPSHandler(pinned_ip)])
        opener = urllib.request.build_opener(*handlers)
        try:
            with opener.open(req, timeout=timeout or self.timeout) as resp:
                status, raw, hdrs = resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as e:
            if 300 <= e.code < 400:
                raise PermanentError(f"{method} {url} returned a redirect; redirects are disabled", code="HTTP_REDIRECT_BLOCKED")
            status, raw, hdrs = e.code, e.read(), e.headers
        except (urllib.error.URLError, socket.timeout, OSError) as e:
            raise TransientError(f"{method} {url} failed: {e}", code="NETWORK_ERROR")
        try:
            payload = json.loads(raw) if raw else None
        except ValueError:
            payload = raw.decode("utf-8", "replace")[:2000]
        if status >= 500 or status in (408, 429):
            raise TransientError(f"{method} {url} -> HTTP {status}: {payload}", code=f"HTTP_{status}")
        if status >= 400:
            raise PermanentError(f"{method} {url} -> HTTP {status}: {payload}", code=f"HTTP_{status}")
        replayed = any("replay" in k.lower() and str(v).lower() == "true" for k, v in hdrs.items())
        return {"status": status, "body": payload, "replayed": replayed}
