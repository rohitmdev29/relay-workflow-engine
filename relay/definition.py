"""Workflow definitions: node catalog, normalisation and publish-time validation.

A definition is a graph of typed nodes joined by `next` pointers; condition nodes
branch with on_true/on_false; approval nodes may define on_reject. Backward jumps
(loops) are legal - the engine's step cap is what bounds them.
"""
from __future__ import annotations

import json
from collections import deque

from . import jsonschema_lite
from .templates import ROOTS, extract_refs

# type -> engine-enforced flags. requires_approval nodes cannot run without an approved record.
NODE_TYPES: dict[str, dict] = {
    "http_request": {"requires_approval": False, "side_effect": True},
    "condition": {"requires_approval": False, "side_effect": False},
    "delay": {"requires_approval": False, "side_effect": False},
    "notify": {"requires_approval": False, "side_effect": True},
    "ai": {"requires_approval": False, "side_effect": False},
    "approval": {"requires_approval": False, "side_effect": False},
    "order_action": {"requires_approval": True, "side_effect": True},
}
PARAM_KEYS = ("params", "parameters", "config", "inputs")
TRUE_KEYS = ("on_true", "true", "then", "if_true", "onTrue")
FALSE_KEYS = ("on_false", "false", "else", "if_false", "onFalse")
REJECT_KEYS = ("on_reject", "rejected", "onReject")
OPS = {"==": "==", "eq": "==", "!=": "!=", "ne": "!=", ">": ">", "gt": ">", ">=": ">=", "gte": ">=",
       "<": "<", "lt": "<", "<=": "<=", "lte": "<=", "in": "in", "not_in": "not in", "not in": "not in",
       "contains": "contains", "exists": "exists"}
ORDER_ACTIONS = ("refund", "cancel", "ship")
HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")


def param(params: dict, *names, default=None):
    for n in names:
        if n in params and params[n] is not None:
            return params[n]
    return default


def apply_catalog_file(path: str) -> None:
    """Best-effort import of `requires_approval` flags from a provided node_catalog.json."""
    try:
        with open(path) as fh:
            data = json.load(fh)
        entries = data.get("nodes", data) if isinstance(data, dict) else data
        items = entries.items() if isinstance(entries, dict) else [(e.get("type") or e.get("name"), e) for e in entries]
        for t, meta in items:
            if t in NODE_TYPES and isinstance(meta, dict) and "requires_approval" in meta:
                NODE_TYPES[t]["requires_approval"] = bool(meta["requires_approval"])
    except Exception:   # noqa: BLE001 - catalog is advisory; built-ins stay authoritative
        pass


def _pick(d: dict, keys, default=None):
    for k in keys:
        if k in d:
            return d[k]
    return default


def normalize(raw) -> tuple[dict, list[tuple[str, str, str]]]:
    """Canonical form + structural problems. Never raises."""
    problems: list[tuple[str, str, str]] = []
    canon = {"start": None, "nodes": {}, "limits": {}}
    if not isinstance(raw, dict):
        return canon, [("definition", "DEFINITION_INVALID", "definition must be a JSON object")]
    rn = raw.get("nodes")
    if isinstance(rn, dict):
        items = list(rn.items())
    elif isinstance(rn, list):
        items = [(None, n) for n in rn]
    else:
        items = []
        problems.append(("nodes", "DEFINITION_INVALID", "'nodes' must be a non-empty list"))
    for i, (key, n) in enumerate(items):
        path = f"nodes[{i}]"
        if not isinstance(n, dict):
            problems.append((path, "DEFINITION_INVALID", "node must be an object")); continue
        nid = n.get("id", key)
        if not nid or not isinstance(nid, str):
            problems.append((path, "MISSING_NODE_ID", "every node needs a string 'id'")); continue
        if nid in canon["nodes"]:
            problems.append((path, "DUPLICATE_NODE_ID", f"duplicate node id '{nid}'")); continue
        params = _pick(n, PARAM_KEYS, {})
        if not isinstance(params, dict):
            problems.append((f"nodes.{nid}.params", "INVALID_PARAM", "params must be an object")); params = {}
        br = n.get("branches") if isinstance(n.get("branches"), dict) else {}
        canon["nodes"][nid] = {
            "id": nid, "type": n.get("type"), "params": params, "next": n.get("next"),
            "on_true": _pick(n, TRUE_KEYS, br.get("true")), "on_false": _pick(n, FALSE_KEYS, br.get("false")),
            "on_reject": _pick(n, REJECT_KEYS), "retry": n.get("retry") or params.get("retry"),
        }
    start = _pick(raw, ("start", "entry", "entrypoint", "start_node", "startNode"))
    canon["start"] = start or (next(iter(canon["nodes"]), None))
    if isinstance(raw.get("limits"), dict):
        canon["limits"] = dict(raw["limits"])
    return canon, problems


def successors(node: dict) -> list[str]:
    if node["type"] == "condition":
        out = [node.get("on_true"), node.get("on_false")]
    else:
        out = [node.get("next"), node.get("on_reject") if node["type"] == "approval" else None]
    return [t for t in out if t]


def _validate_params(node: dict) -> list[tuple[str, str, str]]:
    t, p, nid = node["type"], node["params"], node["id"]
    base, errs = f"nodes.{nid}.params", []

    def need(*names):
        if param(p, *names) is None:
            errs.append((base, "MISSING_PARAM", f"{t} node '{nid}' requires '{names[0]}'"))
            return False
        return True

    if t == "http_request":
        need("url")
        m = str(param(p, "method", default="GET")).upper()
        if m not in HTTP_METHODS:
            errs.append((base, "INVALID_PARAM", f"method must be one of {HTTP_METHODS}"))
    elif t == "condition":
        if not param(p, "expression"):
            if need("left", "field", "lhs") | need("op", "operator"):
                pass
            op = param(p, "op", "operator")
            if op is not None and str(op) not in OPS:
                errs.append((base, "INVALID_PARAM", f"unknown operator '{op}'"))
    elif t == "delay":
        s = param(p, "seconds", "duration_seconds", "delay_seconds")
        if s is None:
            errs.append((base, "MISSING_PARAM", f"delay node '{nid}' requires 'seconds'"))
        elif not isinstance(s, (int, float)) or isinstance(s, bool) or not 0 <= s <= 3600:
            errs.append((base, "INVALID_PARAM", "seconds must be a number between 0 and 3600"))
    elif t == "notify":
        need("message")
    elif t == "ai":
        need("prompt")
        schema = param(p, "output_schema", "schema", "response_schema")
        if schema is None:
            errs.append((base, "MISSING_PARAM", f"ai node '{nid}' requires 'output_schema'"))
        else:
            errs += [(f"{base}.output_schema", "INVALID_SCHEMA", e) for e in jsonschema_lite.check_schema(schema)]
        if param(p, "injection_policy", default="flag") not in ("flag", "fail", "ignore"):
            errs.append((base, "INVALID_PARAM", "injection_policy must be flag|fail|ignore"))
    elif t == "order_action":
        need("order_id")
        if need("action") and str(p.get("action")).lower() not in ORDER_ACTIONS:
            errs.append((base, "INVALID_PARAM", f"action must be one of {ORDER_ACTIONS}"))
    return errs


def validate(raw) -> dict:
    """Publish-time validation -> {'errors': [...], 'warnings': [...]}."""
    canon, problems = normalize(raw)
    errors = [{"path": a, "code": b, "message": c} for a, b, c in problems]
    warnings: list[dict] = []
    nodes = canon["nodes"]

    def err(path, code, msg): errors.append({"path": path, "code": code, "message": msg})
    def warn(path, code, msg): warnings.append({"path": path, "code": code, "message": msg})

    if not nodes:
        if not problems:
            err("nodes", "DEFINITION_INVALID", "workflow has no nodes")
        return {"errors": errors, "warnings": warnings}
    if canon["start"] not in nodes:
        err("start", "START_NOT_FOUND", f"start node '{canon['start']}' does not exist")
    ms = canon["limits"].get("max_steps")
    if ms is not None and (not isinstance(ms, int) or isinstance(ms, bool) or ms < 1):
        err("limits.max_steps", "INVALID_LIMIT", "limits.max_steps must be a positive integer")

    for nid, node in nodes.items():
        if node["type"] not in NODE_TYPES:
            err(f"nodes.{nid}.type", "UNKNOWN_NODE_TYPE",
                f"unknown node type '{node['type']}' (known: {', '.join(NODE_TYPES)})")
            continue
        for a, b, c in _validate_params(node):
            err(a, b, c)
        for field in ("next", "on_true", "on_false", "on_reject"):
            tgt = node.get(field)
            if tgt and tgt not in nodes:
                err(f"nodes.{nid}.{field}", "UNKNOWN_NODE_REFERENCE", f"'{field}' points to missing node '{tgt}'")
        scan = {k: v for k, v in node["params"].items() if k not in ("output_schema", "schema", "response_schema")}
        for ref in extract_refs(scan):
            parts = [x for x in ref.replace("[", ".").replace("]", "").split(".") if x]
            if not parts or parts[0] not in ROOTS:
                err(f"nodes.{nid}.params", "UNKNOWN_TEMPLATE_ROOT", f"template '{{{{{ref}}}}}' must start with {ROOTS}")
            elif parts[0] == "nodes" and (len(parts) < 2 or parts[1] not in nodes):
                err(f"nodes.{nid}.params", "UNKNOWN_TEMPLATE_NODE",
                    f"template '{{{{{ref}}}}}' references a node that does not exist")

    if errors:
        return {"errors": errors, "warnings": warnings}

    # reachability + guard analysis (warnings: legal but suspicious)
    seen, queue_ = {canon["start"]}, deque([canon["start"]])
    while queue_:
        for s in successors(nodes[queue_.popleft()]):
            if s not in seen:
                seen.add(s); queue_.append(s)
    for nid in nodes:
        if nid not in seen:
            warn(f"nodes.{nid}", "UNREACHABLE_NODE", f"node '{nid}' cannot be reached from the start node")
    approvals = {n for n, v in nodes.items() if v["type"] == "approval"}
    gated_seen, q2 = {canon["start"]}, deque([canon["start"]])
    while q2:
        cur = q2.popleft()
        if cur in approvals:
            continue                      # anything past an approval node is gated
        for s in successors(nodes[cur]):
            if s not in gated_seen:
                gated_seen.add(s); q2.append(s)
    for nid in gated_seen:
        if NODE_TYPES[nodes[nid]["type"]]["requires_approval"]:
            warn(f"nodes.{nid}", "SENSITIVE_NODE_NOT_GATED",
                 f"sensitive node '{nid}' is reachable without passing an approval node; "
                 "the engine will still refuse to run it without an approved record")
    if not any(not successors(n) for n in nodes.values()):
        warn("nodes", "NO_TERMINAL_NODE", "no node ends the workflow; only the step cap will stop it")
    return {"errors": errors, "warnings": warnings}
