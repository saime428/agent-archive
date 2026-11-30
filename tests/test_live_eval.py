from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

import agent.core.live_eval as live_eval
from agent.config import AgentConfig
from agent.core.actions import ActionCall, InternalAction
from agent.core.live_eval import (
    LivePreflightError, MeteredLLM, approve_action, classify_terminal, pinned_config, preflight, trace_metrics,
)
from agent.core.loop import run_once
from agent.llm.fake import FakeLLMClient
from agent.llm.openai_compat import ProviderError


@pytest.fixture(autouse=True)
def _restore_environ():
    # 评测会从进程环境里移除密钥变量；别让它影响同一进程里的其他测试。
    snapshot = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(snapshot)


def _action(name: str, args: dict) -> dict:
    return {"message": name, "action": {"name": name, "args": args}}


def write(path: str, content: str) -> dict:
    return _action("write_file", {"path": path, "content": content, "create_parents": False})


def command(argv: list[str]) -> dict:
    return _action("run_command", {"argv": argv, "timeout_seconds": 20})


def _internal(name: str) -> InternalAction:
    from datetime import datetime, timezone
    return InternalAction(run_id="r", action_id="a", created_at=datetime.now(timezone.utc),
                          message="m", action=ActionCall(name=name, args={}))


def test_pinned_config_keeps_provider_fields_and_fixes_the_rest() -> None:
    daily = AgentConfig(provider="anthropic", model="m", base_url="https://relay.example", api_key_env="K",
                        native_tools=False, default_skills=("code-dev",), max_consecutive_errors=4,
                        mode="guided", sandbox="read-only", approval="always", dry_run=True,
                        web_search_enabled=True, computer_read_enabled=True, terminal_enabled=True,
                        allowed_commands=("npm test",), memory_auto_write=True,
                        enabled_hooks=("audit",), blocking_hooks=("audit",))
    pinned = pinned_config(daily)
    assert (pinned.provider, pinned.model, pinned.base_url, pinned.api_key_env) == ("anthropic", "m", "https://relay.example", "K")
    assert (pinned.native_tools, pinned.default_skills, pinned.max_consecutive_errors) == (False, ("code-dev",), 4)
    assert (pinned.mode, pinned.sandbox, pinned.approval, pinned.dry_run) == ("auto", "workspace-write", "risky-confirm", False)
    assert (pinned.web_search_enabled, pinned.computer_read_enabled, pinned.terminal_enabled) == (False, False, False)
    assert (pinned.allowed_commands, pinned.memory_auto_write, pinned.enabled_hooks, pinned.blocking_hooks) == ((), False, (), ())


@pytest.mark.parametrize("name,expected", [
    ("write_file", True), ("apply_patch", True), ("write_markdown_report", True), ("run_command", True),
    ("mcp__srv__tool", False), ("future_tool", False),
])
def test_approve_action_only_knows_the_four_builtin_actions(name: str, expected: bool) -> None:
    assert approve_action(_internal(name)) is expected


def test_preflight_rejects_fake_provider_missing_key_and_missing_pytest(monkeypatch) -> None:
    monkeypatch.setattr(live_eval.shutil, "which", lambda _name: sys.executable)
    with pytest.raises(LivePreflightError, match="real provider"):
        preflight(AgentConfig(provider="fake"))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(LivePreflightError, match="DEEPSEEK_API_KEY"):
        preflight(AgentConfig(provider="deepseek"))
    assert preflight(AgentConfig(provider="anthropic", model="m")) == sys.executable
    monkeypatch.setattr(live_eval.shutil, "which", lambda _name: None)
    with pytest.raises(LivePreflightError, match="python -m pytest"):
        preflight(AgentConfig(provider="anthropic", model="m"))


class _UsageFake(FakeLLMClient):
    def __init__(self, usages: list[object], **kwargs) -> None:
        super().__init__(**kwargs)
        self._usages = list(usages)
        self.last_usage = None

    def chat(self, messages, *, temperature=None):
        self.last_usage = self._usages.pop(0) if self._usages else None
        return super().chat(messages, temperature=temperature)


def test_metered_llm_sums_usage_and_resets_on_take() -> None:
    inner = _UsageFake([{"prompt_tokens": 100, "completion_tokens": 10, "prompt_cache_hit_tokens": 40},
                        {"prompt_tokens": 50, "completion_tokens": 5, "prompt_cache_hit_tokens": 20}])
    metered = MeteredLLM(inner)
    assert metered.capabilities.streaming is False and metered.capabilities.native_tools is False
    assert not hasattr(metered, "stream_chat")
    metered.chat([{"role": "user", "content": "a"}])
    metered.chat([{"role": "user", "content": "b"}])
    totals = metered.take()
    assert (totals.model_calls, totals.prompt_tokens, totals.completion_tokens, totals.cached_tokens, totals.usage_available) == (2, 150, 15, 60, True)
    assert metered.take().model_calls == 0


@pytest.mark.parametrize("usages", [[None], [{"prompt_tokens": "9"}], [{"prompt_tokens": 9, "completion_tokens": 1}, None]])
def test_metered_llm_reports_unavailable_usage_as_none_not_zero(usages) -> None:
    metered = MeteredLLM(_UsageFake(usages))
    for _ in usages:
        metered.chat([{"role": "user", "content": "a"}])
    totals = metered.take()
    assert (totals.prompt_tokens, totals.completion_tokens, totals.cached_tokens, totals.usage_available) == (None, None, None, False)


def test_metered_llm_keeps_tokens_when_only_cache_info_is_missing() -> None:
    metered = MeteredLLM(_UsageFake([{"prompt_tokens": 9, "completion_tokens": 1}]))
    metered.chat([{"role": "user", "content": "a"}])
    totals = metered.take()
    assert (totals.prompt_tokens, totals.cached_tokens, totals.usage_available) == (9, None, True)


def _run(root: Path, actions: list[dict], **kwargs):
    root.mkdir(parents=True, exist_ok=True)
    kwargs.setdefault("approval_handler", approve_action)
    return run_once("task", FakeLLMClient(actions=actions), cwd=root,
                    config=pinned_config(AgentConfig(provider="anthropic", model="m", default_skills=())), **kwargs)


def _missing() -> dict:
    return _action("read_file", {"path": "missing.txt", "start_line": None, "max_lines": None})


def test_classify_terminal_done_and_iteration_limit(tmp_path: Path) -> None:
    assert classify_terminal(_run(tmp_path / "a", [])) == "done"
    assert classify_terminal(_run(tmp_path / "b", [write("n.txt", "x")], max_iterations=1)) == "iteration_limit"


def test_classify_terminal_consecutive_errors_and_ask_user(tmp_path: Path) -> None:
    assert classify_terminal(_run(tmp_path / "a", [_missing(), _missing(), _missing()])) == "consecutive_errors"
    ask = _action("ask_user", {"question": "q", "options": [], "reason": "r"})
    assert classify_terminal(_run(tmp_path / "b", [ask])) == "ask_user"


def test_classify_terminal_approval_denied(tmp_path: Path) -> None:
    result = _run(tmp_path, [write("n.txt", "x")], approval_handler=lambda _action: False)
    assert classify_terminal(result) == "approval_denied"
    assert not (tmp_path / "n.txt").exists()


def test_classify_terminal_provider_error(tmp_path: Path) -> None:
    class Broken(FakeLLMClient):
        def chat(self, messages, *, temperature=None):
            raise ProviderError("boom")
    result = run_once("task", Broken(), cwd=tmp_path, config=pinned_config(AgentConfig(provider="anthropic", model="m", default_skills=())))
    assert classify_terminal(result) == "provider_error"


def test_trace_metrics_counts_tools_repairs_and_policy_denied_commands(tmp_path: Path) -> None:
    result = _run(tmp_path, [command(["ls", "-la", "x"]), command([sys.executable, "-c", "print('ok')"]), write("n.txt", "x")])
    metrics = trace_metrics(result.tool_calls_path)
    assert (metrics.tool_calls, metrics.repairs) == (3, 0)
    assert (metrics.policy_denied_count, metrics.policy_denied_commands) == (1, ("ls -la",))


def test_trace_metrics_caps_the_listed_commands_but_not_the_count(tmp_path: Path) -> None:
    actions: list[dict] = []
    for index in range(9):
        # 每条被拒的命令后面跟一个成功的动作，避免触发“连续 3 次出错即停”。
        actions += [command([f"tool{index}"]), _action("list_dir", {"path": ".", "max_entries": None})]
    result = _run(tmp_path, actions, max_iterations=20)
    metrics = trace_metrics(result.tool_calls_path)
    assert metrics.policy_denied_count == 9
    assert metrics.policy_denied_commands == tuple(f"tool{index}" for index in range(8))
