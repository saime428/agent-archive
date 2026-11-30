from __future__ import annotations

import json
from dataclasses import dataclass


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int | None


def _is_count(value: object) -> bool:
    return type(value) is int and value >= 0


def normalize_usage(raw: object) -> Usage | None:
    """Map an OpenAI-style or Anthropic-style usage object onto Usage."""
    if not isinstance(raw, dict):
        return None
    if _is_count(raw.get("prompt_tokens")) and _is_count(raw.get("completion_tokens")):
        cached = raw.get("prompt_cache_hit_tokens")
        if not _is_count(cached):
            details = raw.get("prompt_tokens_details")
            cached = details.get("cached_tokens") if isinstance(details, dict) else None
            if not _is_count(cached):
                cached = None
        return Usage(raw["prompt_tokens"], raw["completion_tokens"], cached)
    if _is_count(raw.get("input_tokens")) and _is_count(raw.get("output_tokens")):
        created = raw.get("cache_creation_input_tokens")
        read = raw.get("cache_read_input_tokens")
        prompt = raw["input_tokens"] + sum(v for v in (created, read) if _is_count(v))
        return Usage(prompt, raw["output_tokens"], read if _is_count(read) else None)
    return None


def extract_usage(response_body: bytes) -> dict | None:
    """Top-level `usage` object of a JSON response body, else None."""
    try:
        usage = json.loads(response_body.decode("utf-8")).get("usage")
    except (AttributeError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return usage if isinstance(usage, dict) else None
