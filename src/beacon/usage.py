"""Provider-neutral usage extraction and estimated cost helpers."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    model: str | None = None

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


def _non_negative_int(value: Any) -> int:
    try:
        return max(int(value or 0), 0)
    except (TypeError, ValueError):
        return 0


def extract_model(body: bytes) -> str | None:
    try:
        payload = json.loads(body)
    except Exception:
        return None
    value = payload.get("model") if isinstance(payload, dict) else None
    return str(value) if value else None


def extract_usage_payload(payload: dict[str, Any]) -> Usage:
    usage = payload.get("usage") or {}
    message = payload.get("message") or {}
    if not usage and isinstance(message, dict):
        usage = message.get("usage") or {}
    model = payload.get("model") or (message.get("model") if isinstance(message, dict) else None)

    # Anthropic-style token accounting keeps cache reads/writes explicit. Cache
    # tokens are reported separately instead of being silently folded into input.
    if any(key in usage for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")):
        return Usage(
            input_tokens=_non_negative_int(usage.get("input_tokens")),
            cache_read_tokens=_non_negative_int(usage.get("cache_read_input_tokens")),
            cache_write_tokens=_non_negative_int(usage.get("cache_creation_input_tokens")),
            output_tokens=_non_negative_int(usage.get("output_tokens")),
            model=str(model) if model else None,
        )

    # OpenAI-style responses, including newer input/output aliases.
    return Usage(
        input_tokens=_non_negative_int(usage.get("prompt_tokens", usage.get("input_tokens"))),
        output_tokens=_non_negative_int(usage.get("completion_tokens", usage.get("output_tokens"))),
        model=str(model) if model else None,
    )


def extract_usage(body: bytes) -> Usage:
    try:
        payload = json.loads(body)
    except Exception:
        return Usage()
    return extract_usage_payload(payload) if isinstance(payload, dict) else Usage()


def estimate_cost(usage: Usage, model: str | None, pricing: dict[str, dict[str, float]]) -> float:
    if not model or model not in pricing:
        return 0.0
    price = pricing[model]
    million = 1_000_000.0
    return (
        usage.input_tokens * float(price.get("input_per_million", 0))
        + usage.cache_read_tokens * float(price.get("cache_read_per_million", 0))
        + usage.cache_write_tokens * float(price.get("cache_write_per_million", 0))
        + usage.output_tokens * float(price.get("output_per_million", 0))
    ) / million
