"""Node handlers. A handler turns resolved params into a NodeOutcome; it never
touches the database - persistence, retries, gates and caps live in the executor."""
from __future__ import annotations

import json
import re
import time
import ipaddress
import socket
from dataclasses import dataclass, field
from urllib.parse import urlparse

from .. import guardrails, jsonschema_lite
from ..definition import OPS, param
from ..errors import PermanentError, SchemaViolation, TemplateError
from ..templates import lookup, render
from ..world import NOTIFY_ROUTES, ORDER_ACTION_ROUTES
from ..ai.provider import AIRequest

UNSET = object()


@dataclass
class NodeOutcome:
    output: dict | None = None
    next_node: object = UNSET            # UNSET => follow node["next"]
    wait_until: float | None = None
    wait_reason: str | None = None       # delay | approval
    approval: dict | None = None
    tokens: tuple[int, int] = (0, 0)
    flags: list = field(default_factory=list)
    detail: dict | None = None


@dataclass
class NodeContext:
    run: dict
    step: dict
    node: dict
    settings: object
    world: object
    ai: object
    params: dict = field(default_factory=dict)
    untrusted: list = field(default_factory=list)
    idempotency_key: str = ""


class Handler:
    type = ""

    def resolve(self, params: dict, tpl: dict, ctx: NodeContext) -> dict:
        return render(params, tpl)

    def trace_input(self, params: dict) -> dict:
        return params

    def run(self, ctx: NodeContext) -> NodeOutcome:  # pragma: no cover
        raise NotImplementedError


def resolve_public_ip(host: str, port: int) -> str:
    """Resolve a hostname, reject every non-global answer, and return a pinned IP."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = sorted({item[4][0] for item in infos})
    if not addresses:
        raise ValueError("DNS returned no addresses")
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if not ip.is_global:
            raise ValueError(f"non-public destination {address}")
    return addresses[0]


# --------------------------------------------------------------------------- http_request
class HttpRequestHandler(Handler):
    type = "http_request"

    def run(self, ctx):
        p, s = ctx.params, ctx.settings
        url = str(p["url"])
        if not url.startswith("http"):
            url = ctx.world.base_url + "/" + url.lstrip("/")
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in ("http", "https") or not host or parsed.username or parsed.password:
            raise PermanentError("Only credential-free HTTP(S) URLs are allowed", code="INVALID_URL")
        if host != s.world_host and host not in {h.lower() for h in s.http_allowed_hosts}:
            raise PermanentError(f"Host '{host}' is not on the http_request allow-list", code="HOST_NOT_ALLOWED")
        pinned_ip = None
        if host != s.world_host:
            try:
                pinned_ip = resolve_public_ip(host, parsed.port or (443 if parsed.scheme == "https" else 80))
                # The HTTP connection uses this exact checked address, preventing a second DNS lookup.

            except (OSError, ValueError) as exc:
                raise PermanentError(f"Unsafe or unresolvable destination: {exc}", code="SSRF_BLOCKED")
        method = str(param(p, "method", default="GET")).upper()
        timeout = min(float(param(p, "timeout_seconds", default=s.world_timeout)), 30.0)
        key = ctx.idempotency_key if method != "GET" else None
        resp = ctx.world.request(method, url, p.get("body"), idempotency_key=key, timeout=timeout, pinned_ip=pinned_ip)
        return NodeOutcome(output={"status": resp["status"], "body": resp["body"], "replayed": resp["replayed"]})


# ----------------------------------------------------------------------------- condition
_MASK = re.compile(r"\{\{[^{}]*\}\}")
_EXPR = re.compile(r"^(?P<l>.*?)\s*(?P<op>==|!=|>=|<=|>|<|\s+not\s+in\s+|\s+in\s+|\s+contains\s+)\s*(?P<r>.*)$", re.DOTALL)


def _operand(text: str, tpl: dict):
    text = text.strip()
    m = re.fullmatch(r"\{\{\s*([^{}]+?)\s*\}\}", text)
    if m:
        return lookup(m.group(1), tpl)
    if "{{" in text:
        return render(text, tpl)
    if len(text) >= 2 and text[0] == text[-1] == "'":
        return text[1:-1]
    try:
        return json.loads(text)
    except ValueError:
        return text


def _split_expression(expr: str):
    masks: list[str] = []
    masked = _MASK.sub(lambda m: masks.append(m.group(0)) or f"\x00{len(masks) - 1}\x00", expr)
    m = _EXPR.match(masked)
    if not m:
        raise TemplateError(f"Cannot parse condition expression: {expr!r}")
    un = lambda s: re.sub(r"\x00(\d+)\x00", lambda k: masks[int(k.group(1))], s)  # noqa: E731
    return un(m["l"]), " ".join(m["op"].split()), un(m["r"])


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        raise PermanentError(f"Cannot compare non-numeric value {v!r}", code="CONDITION_ERROR")


def compare(left, op, right) -> bool:
    if op == "==":
        return left == right or (not isinstance(left, bool) and str(left) == str(right))
    if op == "!=":
        return not compare(left, "==", right)
    if op in (">", ">=", "<", "<="):
        a, b = _num(left), _num(right)
        return {">": a > b, ">=": a >= b, "<": a < b, "<=": a <= b}[op]
    if op == "in":
        return left in right if isinstance(right, (list, dict, str)) else False
    if op == "not in":
        return not compare(left, "in", right)
    if op == "contains":
        return right in left if isinstance(left, (list, dict, str)) else False
    if op == "exists":
        return left is not None
    raise PermanentError(f"Unknown operator {op}", code="CONDITION_ERROR")


class ConditionHandler(Handler):
    type = "condition"

    def resolve(self, params, tpl, ctx):
        expr = params.get("expression")
        if expr:
            l, op, r = _split_expression(str(expr))
            return {"left": _operand(l, tpl), "op": OPS.get(op, op), "right": _operand(r, tpl)}
        op = str(param(params, "op", "operator"))
        return {"left": render(param(params, "left", "field", "lhs"), tpl), "op": OPS.get(op, op),
                "right": render(param(params, "right", "value", "rhs"), tpl)}

    def run(self, ctx):
        p, node = ctx.params, ctx.node
        result = compare(p["left"], p["op"], p["right"])
        return NodeOutcome(output={"result": result},
                           next_node=node.get("on_true") if result else node.get("on_false"))


# ------------------------------------------------------------------------------- delay
class DelayHandler(Handler):
    type = "delay"

    def run(self, ctx):
        seconds = float(param(ctx.params, "seconds", "duration_seconds", "delay_seconds", default=0))
        if seconds <= 0:
            return NodeOutcome(output={"waitedSeconds": 0})
        return NodeOutcome(wait_until=time.time() + seconds, wait_reason="delay", output={"waitedSeconds": seconds})


# ----------------------------------------------------------------------------- notify
class NotifyHandler(Handler):
    type = "notify"

    def run(self, ctx):
        p = ctx.params
        channel = str(param(p, "channel", default="email")).lower()
        route = NOTIFY_ROUTES.get(channel)
        if not route:
            raise PermanentError(f"Unsupported notify channel '{channel}'", code="INVALID_CHANNEL")
        to = param(p, "to", "recipient", "target")
        if route == "/email/send":
            body = {"to": to, "subject": param(p, "subject", default="Notification"), "message": p["message"]}
        else:
            body = {"channel": to or "general", "message": p["message"]}
        resp = ctx.world.request("POST", route, body, idempotency_key=ctx.idempotency_key)
        return NodeOutcome(output={"channel": channel, "to": to, "delivered": True,
                                   "response": resp["body"], "replayed": resp["replayed"]})


# ------------------------------------------------------------------------ order_action
class OrderActionHandler(Handler):
    type = "order_action"

    def run(self, ctx):
        p = ctx.params
        action = str(p["action"]).lower()
        route = ORDER_ACTION_ROUTES[action].format(order_id=p["order_id"])
        body = {k: v for k, v in {"amount_usd": param(p, "amount_usd", "amount"),
                                  "reason": p.get("reason")}.items() if v is not None}
        resp = ctx.world.request("POST", route, body, idempotency_key=ctx.idempotency_key)
        return NodeOutcome(output={"action": action, "orderId": p["order_id"],
                                   "response": resp["body"], "replayed": resp["replayed"]})


# ------------------------------------------------------------------------------ approval
class ApprovalHandler(Handler):
    type = "approval"

    def run(self, ctx):
        p = ctx.params
        title = param(p, "title", "message", default=f"Approval required at '{ctx.node['id']}'")
        return NodeOutcome(wait_reason="approval",
                           approval={"title": str(title), "context": param(p, "context", "details", default={})})


# ------------------------------------------------------------------------------- ai
def _extract_json(text: str):
    t = text.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", t, re.DOTALL)
    if fence:
        t = fence.group(1)
    try:
        return json.loads(t), None
    except ValueError:
        pass
    a, b = t.find("{"), t.rfind("}")
    if a != -1 and b > a:
        try:
            return json.loads(t[a:b + 1]), None
        except ValueError:
            pass
    return None, "response was not valid JSON"


class AiHandler(Handler):
    type = "ai"
    MODEL_ATTEMPTS = 2      # first try + ONE retry that includes the validation errors

    def resolve(self, params, tpl, ctx):
        def fence(path, value):
            ctx.untrusted.append(value)
            return guardrails.wrap_untrusted(path, value)
        out = dict(params)
        out["prompt"] = render(params["prompt"], tpl, fmt=fence)
        return out

    def trace_input(self, params):
        return {**params, "prompt": params["prompt"][:4000]}

    def run(self, ctx):
        p = ctx.params
        schema = param(p, "output_schema", "schema", "response_schema")
        flags = guardrails.scan_injection(" ".join(json.dumps(v) if not isinstance(v, str) else v for v in ctx.untrusted))
        if flags and param(p, "injection_policy", default="flag") == "fail":
            raise PermanentError("Prompt-injection pattern detected; node policy is 'fail'",
                                 code="INJECTION_DETECTED", detail={"flags": flags})
        system = guardrails.SYSTEM_POLICY + "\n\n" + guardrails.schema_instruction(schema)
        user, pt, ct, attempts = p["prompt"], 0, 0, []
        for n in range(1, self.MODEL_ATTEMPTS + 1):
            resp = ctx.ai.complete(AIRequest(system, user, schema, p.get("model"), ctx.settings.ai_timeout))
            pt, ct = pt + resp.prompt_tokens, ct + resp.completion_tokens
            parsed, problem = _extract_json(resp.text)
            errors = [problem] if problem else jsonschema_lite.validate(parsed, schema)
            attempts.append({"n": n, "valid": not errors, "errors": errors[:5], "model": resp.model})
            if not errors:
                return NodeOutcome(output=parsed, tokens=(pt, ct), flags=flags, detail={"modelAttempts": attempts})
            user = (p["prompt"] + "\n\nYour previous reply was rejected by schema validation:\n- "
                    + "\n- ".join(errors[:5]) + "\nReturn ONLY corrected JSON.")
        raise SchemaViolation("AI output failed schema validation after retry: " + "; ".join(errors[:3]),
                              tokens=(pt, ct), detail={"modelAttempts": attempts, "flags": flags})


HANDLERS: dict[str, Handler] = {h.type: h for h in (
    HttpRequestHandler(), ConditionHandler(), DelayHandler(), NotifyHandler(),
    AiHandler(), ApprovalHandler(), OrderActionHandler())}
