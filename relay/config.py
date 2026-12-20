"""Runtime configuration, read from environment variables."""
from __future__ import annotations

import os
import json
from dataclasses import dataclass, field
from urllib.parse import urlparse
from dotenv import dotenv_values

_DOTENV = dotenv_values(".env")
def _env(name: str, default):
    return os.environ.get(name, _DOTENV.get(name, default))


def _f(name: str, default: float) -> float:
    return float(_env(name, default))


def _i(name: str, default: int) -> int:
    return int(_env(name, default))


def _b(name: str, default: bool) -> bool:
    return _env(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    # storage / services
    db_path: str = "relay.db"
    world_url: str = "http://127.0.0.1:9210"
    demo_token: str = "demo-token"        # legacy single-token admin fallback
    api_tokens: dict = field(default_factory=dict)  # token -> {role, subject}
    retention_days: int = 90
    host: str = "127.0.0.1"
    port: int = 8080
    embedded_worker: bool = False

    # AI provider adapter: rules | rules_naive | openai
    ai_provider: str = "rules"
    ai_base_url: str = "https://api.groq.com/openai/v1"
    ai_api_key: str = ""
    ai_model: str = "llama-3.1-8b-instant"

    # timeouts (seconds) - every external call has one
    ai_timeout: float = 20.0
    world_timeout: float = 5.0

    # execution limits
    default_max_steps: int = 25
    hard_max_steps: int = 200
    max_payload_bytes: int = 256 * 1024

    # durable queue
    lease_seconds: float = 30.0
    poll_interval: float = 0.25
    max_recoveries: int = 5               # lease-expiry recoveries before a run is declared poisoned

    # node-level retry defaults (exponential backoff)
    retry_max_attempts: int = 3
    retry_backoff_seconds: float = 1.0
    retry_backoff_cap: float = 30.0

    # SSRF guard for http_request nodes (world host is always allowed)
    http_allowed_hosts: tuple[str, ...] = field(default_factory=tuple)

    # demo/test-only crash injection, e.g. "after_effect:refund_order"
    fault_inject: str = ""

    catalog_path: str = ""                # optional path to the provided node_catalog.json

    @property
    def world_host(self) -> str:
        return urlparse(self.world_url).hostname or ""

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            db_path=_env("RELAY_DB", cls.db_path),
            world_url=_env("RELAY_WORLD_URL", cls.world_url).rstrip("/"),
            demo_token=_env("RELAY_DEMO_TOKEN", cls.demo_token),
            api_tokens=json.loads(_env("RELAY_API_TOKENS", "{}")),
            retention_days=_i("RELAY_RETENTION_DAYS", cls.retention_days),
            host=_env("RELAY_HOST", cls.host),
            port=_i("RELAY_PORT", cls.port),
            embedded_worker=_b("RELAY_EMBEDDED_WORKER", cls.embedded_worker),
            ai_provider=_env("RELAY_AI_PROVIDER", cls.ai_provider),
            ai_base_url=_env("RELAY_AI_BASE_URL", cls.ai_base_url).rstrip("/"),
            ai_api_key=_env("RELAY_AI_API_KEY", cls.ai_api_key),
            ai_model=_env("RELAY_AI_MODEL", cls.ai_model),
            ai_timeout=_f("RELAY_AI_TIMEOUT", cls.ai_timeout),
            world_timeout=_f("RELAY_WORLD_TIMEOUT", cls.world_timeout),
            default_max_steps=_i("RELAY_DEFAULT_MAX_STEPS", cls.default_max_steps),
            hard_max_steps=_i("RELAY_HARD_MAX_STEPS", cls.hard_max_steps),
            max_payload_bytes=_i("RELAY_MAX_PAYLOAD_BYTES", cls.max_payload_bytes),
            lease_seconds=_f("RELAY_LEASE_SECONDS", cls.lease_seconds),
            poll_interval=_f("RELAY_POLL_INTERVAL", cls.poll_interval),
            max_recoveries=_i("RELAY_MAX_RECOVERIES", cls.max_recoveries),
            retry_max_attempts=_i("RELAY_RETRY_MAX_ATTEMPTS", cls.retry_max_attempts),
            retry_backoff_seconds=_f("RELAY_RETRY_BACKOFF", cls.retry_backoff_seconds),
            retry_backoff_cap=_f("RELAY_RETRY_BACKOFF_CAP", cls.retry_backoff_cap),
            http_allowed_hosts=tuple(
                h.strip() for h in _env("RELAY_HTTP_ALLOWED_HOSTS", "").split(",") if h.strip()
            ),
            fault_inject=_env("RELAY_FAULT_INJECT", ""),
            catalog_path=_env("RELAY_CATALOG_PATH", ""),
        )
