"""Small helpers: ids, time, JSON."""
from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone


def now() -> float:
    return time.time()


def iso(ts: float | None = None) -> str:
    """UTC ISO-8601 with milliseconds, e.g. 2026-01-01T10:00:00.123Z."""
    dt = datetime.fromtimestamp(ts if ts is not None else time.time(), tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def jdump(value) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, default=str)


def jload(text, default=None):
    if text is None:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default
