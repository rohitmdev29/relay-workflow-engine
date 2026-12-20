"""Template resolution for node params: {{trigger.body.x}}, {{nodes.classify.output.category}}.

Security properties
- No eval, no recursion: substituted *values* are never re-evaluated, so a webhook
  payload containing "{{nodes.x.output}}" stays inert text.
- Strict: an unresolvable reference raises TemplateError (fails the step loudly
  instead of silently sending "None" to a customer).
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable

from .errors import TemplateError

_EXPR = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
ROOTS = ("trigger", "nodes", "run")


def _parts(path: str) -> list[str]:
    return re.findall(r"[^.\[\]\s]+", path)


def lookup(path: str, ctx: dict) -> Any:
    parts = _parts(path)
    if not parts or parts[0] not in ROOTS or parts[0] not in ctx:
        raise TemplateError(f"Unknown template root in '{{{{{path}}}}}' (allowed: {', '.join(ROOTS)})")
    cur: Any = ctx
    for i, p in enumerate(parts):
        if isinstance(cur, dict) and p in cur:
            cur = cur[p]
        elif isinstance(cur, list) and p.isdigit() and int(p) < len(cur):
            cur = cur[int(p)]
        else:
            raise TemplateError(f"Unresolved template reference '{path}' (missing '{p}')")
    return cur


def to_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list)) or value is None or isinstance(value, bool):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def render(value: Any, ctx: dict, fmt: Callable[[str, Any], str] | None = None) -> Any:
    """Resolve templates inside str/dict/list. A string that is exactly one
    expression keeps the native type; otherwise values are interpolated as text.
    `fmt(path, value)` customises interpolation (used to fence untrusted data)."""
    if isinstance(value, str):
        m = _EXPR.fullmatch(value.strip())
        if m and fmt is None:
            return lookup(m.group(1), ctx)

        def sub(match: re.Match) -> str:
            v = lookup(match.group(1), ctx)
            return fmt(match.group(1), v) if fmt else to_text(v)

        return _EXPR.sub(sub, value)
    if isinstance(value, dict):
        return {k: render(v, ctx, fmt) for k, v in value.items()}
    if isinstance(value, list):
        return [render(v, ctx, fmt) for v in value]
    return value


def extract_refs(value: Any) -> list[str]:
    """All template paths referenced anywhere inside `value`."""
    if isinstance(value, str):
        return [m.group(1) for m in _EXPR.finditer(value)]
    if isinstance(value, dict):
        return [r for v in value.values() for r in extract_refs(v)]
    if isinstance(value, list):
        return [r for v in value for r in extract_refs(v)]
    return []
