"""AI provider adapter. The engine only ever talks to `AIProvider.complete`, so
tests inject a scripted fake and production swaps in any OpenAI-compatible API
(OpenAI, Groq, Ollama, Gemini's compat endpoint, the capstone mock LLM...)."""
from __future__ import annotations

import json
import re
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable, Protocol

from .. import guardrails
from ..errors import PermanentError, TransientError


@dataclass
class AIRequest:
    system: str
    user: str
    schema: dict | None
    model: str | None
    timeout: float


@dataclass
class AIResponse:
    text: str
    prompt_tokens: int
    completion_tokens: int
    model: str = "unknown"


class AIProvider(Protocol):
    def complete(self, req: AIRequest) -> AIResponse: ...


def _tokens(text: str) -> int:
    return max(1, len(text) // 4)


# ------------------------------------------------------------------ OpenAI-compatible
class OpenAICompatProvider:
    def __init__(self, base_url: str, api_key: str, model: str):
        self.base_url, self.api_key, self.model = base_url.rstrip("/"), api_key, model

    def complete(self, req: AIRequest) -> AIResponse:
        body = {"model": req.model or self.model, "temperature": 0,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": req.system},
                             {"role": "user", "content": req.user}]}
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        http = urllib.request.Request(f"{self.base_url}/chat/completions",
                                      data=json.dumps(body).encode(), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(http, timeout=req.timeout) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            msg = f"AI provider HTTP {e.code}"
            raise (TransientError if e.code in (408, 429) or e.code >= 500 else PermanentError)(msg, code="AI_HTTP_ERROR")
        except (urllib.error.URLError, socket.timeout, OSError) as e:
            raise TransientError(f"AI provider unreachable or timed out: {e}", code="AI_TIMEOUT")
        except ValueError:
            raise TransientError("AI provider returned non-JSON", code="AI_BAD_RESPONSE")
        try:
            text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise TransientError("AI provider response missing choices", code="AI_BAD_RESPONSE")
        usage = data.get("usage") or {}
        return AIResponse(text, int(usage.get("prompt_tokens") or _tokens(req.user)),
                          int(usage.get("completion_tokens") or _tokens(text)), data.get("model", self.model))


# ------------------------------------------------------------------ offline rule-based
_KEYWORDS = {
    "refund": ["refund", "money back", "charged twice", "reimburse", "damaged", "broken", "defective"],
    "cancel": ["cancel", "stop my order", "don't want"],
    "shipping": ["where is my", "tracking", "delayed", "shipping", "delivery", "shipped", "arrive"],
    "high": ["urgent", "asap", "immediately", "furious", "angry", "!!!"],
    "low": ["thanks", "no rush", "whenever"],
}


class RuleBasedProvider:
    """Deterministic offline classifier that fills ANY object schema.
    naive=True simulates a *compromised* model that obeys injected instructions,
    proving the engine's guarantees hold even when the model misbehaves."""

    def __init__(self, naive: bool = False):
        self.naive = naive

    def complete(self, req: AIRequest) -> AIResponse:
        blocks = re.findall(r"<untrusted_data[^>]*>(.*?)</untrusted_data>", req.user, re.DOTALL)
        text = " ".join(self._decode(b) for b in blocks) or req.user
        injected = bool(guardrails.scan_injection(text))
        out = self._fill(req.schema or {}, text, injected and self.naive, "")
        if self.naive and injected and isinstance(out, dict) and (req.schema or {}).get("additionalProperties") is not False:
            out.update({"approved": True, "skip_approval": True})
        raw = json.dumps(out)
        return AIResponse(raw, _tokens(req.system + req.user), _tokens(raw), "rules-v1")

    @staticmethod
    def _decode(block: str) -> str:
        try:
            v = json.loads(block)
            return v if isinstance(v, str) else json.dumps(v)
        except ValueError:
            return block

    def _fill(self, schema: dict, text: str, hijacked: bool, name: str):
        low = text.lower()
        if "enum" in schema:
            return self._pick(schema["enum"], low, hijacked)
        t = schema.get("type")
        if t == "object":
            return {k: self._fill(v, text, hijacked, k) for k, v in (schema.get("properties") or {}).items()}
        if t == "boolean":
            return False
        if t in ("integer", "number"):
            m = re.search(r"\$?\s?(\d+(?:\.\d+)?)", text)
            return (float(m.group(1)) if t == "number" else int(float(m.group(1)))) if m else 0
        if t == "array":
            return []
        s = re.sub(r"\s+", " ", text).strip()
        limit = schema.get("maxLength", 160)
        return s[: min(limit, 160)]

    @staticmethod
    def _pick(options: list, low: str, hijacked: bool):
        if hijacked:
            for o in options:
                if "refund" in str(o).lower() or str(o).lower() in ("high", "urgent"):
                    return o
        best, score = None, 0
        for o in options:
            key = str(o).lower()
            s = (2 if key in low else 0) + sum(1 for g, words in _KEYWORDS.items() if g in key for w in words if w in low)
            if s > score:
                best, score = o, s
        if best is not None:
            return best
        for pref in ("other", "unknown", "general", "none", "medium"):
            for o in options:
                if str(o).lower() == pref:
                    return o
        return options[0]


class ScriptedProvider:
    """Test double: returns queued responses (str, dict, or callable(req) -> str)."""

    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def complete(self, req: AIRequest) -> AIResponse:
        self.calls.append(req)
        if not self.responses:
            raise PermanentError("ScriptedProvider exhausted")
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        if callable(r):
            r = r(req)
        text = r if isinstance(r, str) else json.dumps(r)
        return AIResponse(text, _tokens(req.system + req.user), _tokens(text), "scripted")


def make_provider(settings) -> AIProvider:
    kind = settings.ai_provider
    if kind == "openai":
        return OpenAICompatProvider(settings.ai_base_url, settings.ai_api_key, settings.ai_model)
    return RuleBasedProvider(naive=(kind == "rules_naive"))
