from __future__ import annotations

import json

import pytest

from agent.llm.anthropic import AnthropicClient
from agent.llm.openai_compat import OpenAICompatClient
from agent.llm.usage import Usage, normalize_usage


def test_normalize_openai_style_prefers_deepseek_cache_field() -> None:
    raw = {"prompt_tokens": 100, "completion_tokens": 7, "prompt_cache_hit_tokens": 40,
           "prompt_tokens_details": {"cached_tokens": 5}}
    assert normalize_usage(raw) == Usage(100, 7, 40)


def test_normalize_openai_style_falls_back_to_details_then_none() -> None:
    assert normalize_usage({"prompt_tokens": 9, "completion_tokens": 1,
                            "prompt_tokens_details": {"cached_tokens": 3}}) == Usage(9, 1, 3)
    assert normalize_usage({"prompt_tokens": 9, "completion_tokens": 1}) == Usage(9, 1, None)


def test_normalize_anthropic_style_sums_cache_fields_into_prompt() -> None:
    raw = {"input_tokens": 10, "output_tokens": 4,
           "cache_creation_input_tokens": 20, "cache_read_input_tokens": 70}
    assert normalize_usage(raw) == Usage(100, 4, 70)
    assert normalize_usage({"input_tokens": 10, "output_tokens": 4}) == Usage(10, 4, None)


@pytest.mark.parametrize("raw", [
    None, "usage", 3, [], {},
    {"prompt_tokens": "100", "completion_tokens": 7},
    {"prompt_tokens": True, "completion_tokens": 7},
    {"prompt_tokens": -1, "completion_tokens": 7},
    {"input_tokens": 10},
])
def test_normalize_rejects_malformed_usage(raw) -> None:
    assert normalize_usage(raw) is None


def _openai_body(usage) -> bytes:
    message = {"role": "assistant", "content": json.dumps({"message": "m", "action": {"name": "done",
               "args": {"final": "f", "changed_files": [], "next_steps": []}}})}
    payload = {"choices": [{"message": message}]}
    if usage is not None:
        payload["usage"] = usage
    return json.dumps(payload).encode("utf-8")


def test_openai_compat_records_last_usage_for_chat_and_chat_tools() -> None:
    usage = {"prompt_tokens": 12, "completion_tokens": 3}
    client = OpenAICompatClient(api_key="k", model="m", base_url="http://x/v1",
                                transport=lambda *_args: _openai_body(usage))
    assert client.last_usage is None
    client.chat([{"role": "user", "content": "hi"}])
    assert client.last_usage == usage
    client.last_usage = None
    client.chat_tools([{"role": "user", "content": "hi"}], [])
    assert client.last_usage == usage


def test_openai_compat_last_usage_is_none_when_response_has_no_usage_object() -> None:
    client = OpenAICompatClient(api_key="k", model="m", base_url="http://x/v1",
                                transport=lambda *_args: _openai_body("not-an-object"))
    client.chat([{"role": "user", "content": "hi"}])
    assert client.last_usage is None


def test_anthropic_records_last_usage_for_chat() -> None:
    usage = {"input_tokens": 10, "output_tokens": 4}
    body = json.dumps({"content": [{"type": "text", "text": "plain"}], "usage": usage}).encode("utf-8")
    client = AnthropicClient(api_key="k", model="m", transport=lambda *_args: body)
    assert client.last_usage is None
    client.chat([{"role": "user", "content": "hi"}])
    assert client.last_usage == usage
