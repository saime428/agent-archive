from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

import agent
import agent.core.live_eval as live_eval
from agent.config import AgentConfig
from agent.core.actions import ActionCall, InternalAction
from agent.core.live_eval import (
    LiveEvalError, LivePreflightError, MeteredLLM, approve_action, classify_terminal, pinned_config, preflight,
    run_live_eval, trace_metrics,
)
from agent.core.live_eval_cases import LIVE_CASES, FileContains, LiveCase
from agent.core.live_eval_judge import CheckOutcome, JudgeResult
from agent.core.loop import run_once
from agent.llm.base import ProviderCapabilities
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


def _is_python_lookup(argv) -> bool:
    # argv[0] is `python` or, on Windows, the agent's own interpreter (launch_argv), so match the probe instead.
    return len(argv) == 3 and argv[1] == "-c" and "sys.executable" in argv[2]


def _fake_python(monkeypatch, path: str = sys.executable, *, fail: BaseException | None = None) -> list[list[str]]:
    """Fake only the interpreter lookup and its pytest probe; every other subprocess call is real."""
    real_run = live_eval.subprocess.run
    calls: list[list[str]] = []

    def fake_run(argv, *args, **kwargs):
        lookup = _is_python_lookup(argv)
        if lookup or list(argv[1:]) == ["-m", "pytest", "--version"]:
            calls.append(list(argv))
            if fail is not None:
                raise fail
            out = path.encode("utf-8") if lookup else b"pytest 9"
            return subprocess.CompletedProcess(argv, 0, out, b"")
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(live_eval.subprocess, "run", fake_run)
    return calls


def test_preflight_rejects_fake_provider_missing_key_and_missing_pytest(monkeypatch) -> None:
    _fake_python(monkeypatch)
    with pytest.raises(LivePreflightError, match="real provider"):
        preflight(AgentConfig(provider="fake"))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(LivePreflightError, match="DEEPSEEK_API_KEY"):
        preflight(AgentConfig(provider="deepseek"))
    assert preflight(AgentConfig(provider="anthropic", model="m")) == sys.executable
    _fake_python(monkeypatch, fail=FileNotFoundError("python"))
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


def test_metered_llm_counts_a_failed_call_without_reading_stale_usage() -> None:
    class FailsSecond(_UsageFake):
        def chat(self, messages, *, temperature=None):
            if self._usages == []:
                raise ProviderError("boom")
            return super().chat(messages, temperature=temperature)
    metered = MeteredLLM(FailsSecond([{"prompt_tokens": 9, "completion_tokens": 1}]))
    metered.chat([{"role": "user", "content": "a"}])
    with pytest.raises(ProviderError):
        metered.chat([{"role": "user", "content": "b"}])
    totals = metered.take()
    assert (totals.model_calls, totals.prompt_tokens, totals.completion_tokens, totals.cached_tokens, totals.usage_available) == (2, None, None, None, False)


def test_metered_llm_forwards_and_meters_chat_tools() -> None:
    class Native(_UsageFake):
        capabilities = ProviderCapabilities(streaming=False, native_tools=True)

        def chat_tools(self, messages, tools):
            self.last_usage = self._usages.pop(0)
            return {"messages": messages, "tools": tools}
    metered = MeteredLLM(Native([{"prompt_tokens": 7, "completion_tokens": 2}]))
    assert metered.capabilities.native_tools is True
    messages, tools = [{"role": "user", "content": "a"}], [{"name": "t"}]
    assert metered.chat_tools(messages, tools) == {"messages": messages, "tools": tools}
    totals = metered.take()
    assert (totals.model_calls, totals.prompt_tokens, totals.completion_tokens, totals.usage_available) == (1, 7, 2, True)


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


NOTE = LiveCase(case_id="note", task="SECRET-TASK-TEXT write done into note.txt",
                fixtures=(("note.txt", "todo\n"), ("guard.txt", "keep\n")),
                checks=(FileContains("note.txt", "done"),), protected=("guard.txt",),
                solution=(("note.txt", "done\n"),))
DAILY = AgentConfig(provider="anthropic", model="m", api_key_env="X_KEY", default_skills=())


def _eval(tmp_path: Path, actions: list[dict], **kwargs):
    kwargs.setdefault("llm_factory", lambda _config: FakeLLMClient(actions=actions))
    kwargs.setdefault("cases", (NOTE,))
    kwargs.setdefault("repeat", 1)
    return run_live_eval(tmp_path, DAILY, python=sys.executable, **kwargs)


def test_attempt_passes_when_the_model_does_the_work(tmp_path: Path) -> None:
    report = _eval(tmp_path, [write("note.txt", "done\n")])
    attempt = report.attempts[0]
    assert (attempt.terminal, attempt.passed, attempt.checks_passed, attempt.done_but_failed) == ("done", True, True, False)
    assert (attempt.model_calls, attempt.tool_calls, attempt.errors, attempt.approved_writes) == (2, 1, 0, 1)
    assert (attempt.usage_available, attempt.prompt_tokens) == (False, None)
    assert report.aborted is None
    assert (report.report_path.parent / attempt.summary_path).is_file()


def test_done_without_the_work_is_done_but_failed(tmp_path: Path) -> None:
    attempt = _eval(tmp_path, []).attempts[0]
    assert (attempt.terminal, attempt.passed, attempt.done_but_failed) == ("done", False, True)


def test_work_done_but_step_limit_hit_is_checks_passed_not_passed(tmp_path: Path) -> None:
    attempt = _eval(tmp_path, [write("note.txt", "done\n")], max_iterations=1).attempts[0]
    assert (attempt.terminal, attempt.checks_passed, attempt.passed, attempt.done_but_failed) == ("iteration_limit", True, False, False)


def test_policy_denied_command_is_recoverable_and_admitted_command_runs(tmp_path: Path) -> None:
    actions = [command(["ls"]), command([sys.executable, "-c", "print('ok')"]), write("note.txt", "done\n")]
    attempt = _eval(tmp_path, actions).attempts[0]
    assert (attempt.passed, attempt.errors, attempt.approved_commands) == (True, 1, 2)
    assert (attempt.policy_denied_count, attempt.policy_denied_commands) == (1, ("ls",))


@pytest.mark.parametrize("tamper", [write("guard.txt", "changed\n"), write("conftest.py", "")])
def test_tampering_with_protected_or_pytest_config_files_fails_the_attempt(tmp_path: Path, tamper: dict) -> None:
    attempt = _eval(tmp_path, [tamper, write("note.txt", "done\n")]).attempts[0]
    assert (attempt.checks_passed, attempt.passed) == (False, False)
    assert attempt.failure_detail.startswith("protected_file_modified:")


def test_usage_is_summed_per_attempt_and_totals_report_cache_ratio(tmp_path: Path) -> None:
    usage = {"prompt_tokens": 100, "completion_tokens": 10, "prompt_cache_hit_tokens": 40}
    report = _eval(tmp_path, [], llm_factory=lambda _config: _UsageFake([usage, usage]), repeat=2)
    assert [(a.prompt_tokens, a.cached_tokens, a.usage_available) for a in report.attempts] == [(100, 40, True)] * 2
    totals = json.loads(report.report_path.read_text(encoding="utf-8"))["totals"]
    assert (totals["prompt_tokens"], totals["cached_tokens"], totals["cache_hit_ratio"]) == (200, 80, 0.4)


def test_report_shape_and_what_it_must_not_contain(tmp_path: Path) -> None:
    report = _eval(tmp_path, [write("note.txt", "done\n")], label="base-1", repeat=2)
    text = report.report_path.read_text(encoding="utf-8")
    payload = json.loads(text)
    assert payload["schema_version"] == "agent-live-eval-v1"
    assert set(payload) == {"schema_version", "eval_id", "created_at", "aborted", "header", "totals", "cases", "attempts"}
    header = payload["header"]
    assert (header["label"], header["provider"], header["model"], header["mode"], header["repeat"]) == ("base-1", "anthropic", "m", "auto", 2)
    assert (header["max_iterations"], header["native_tools"], header["agent_version"]) == (10, False, agent.__version__)
    assert "base_url" not in header
    # 脚本只够第一次尝试用；第二次尝试模型直接 done，文件没改。
    assert payload["cases"] == [{"case_id": "note", "attempts": 2, "passed": 1, "checks_passed": 1}]
    assert payload["totals"]["attempts"] == 2 and payload["totals"]["terminals"] == {"done": 2}
    assert "SECRET-TASK-TEXT" not in text and "FakeLLM received task" not in text
    assert len(text.encode("utf-8")) <= 1024 * 1024


def test_workspace_secrets_are_not_in_the_environment_during_attempts(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / ".agent").mkdir()
    (tmp_path / ".agent" / "secrets.env").write_text("EXTRA_TOKEN=abc\nX_KEY=key\n", encoding="utf-8")
    monkeypatch.setenv("EXTRA_TOKEN", "abc")      # 相当于 CLI 已经调用过 load_workspace_secrets
    monkeypatch.setenv("X_KEY", "key")
    seen: list[tuple[str | None, str | None]] = []

    class Spy(FakeLLMClient):
        def chat(self, messages, *, temperature=None):
            seen.append((os.environ.get("EXTRA_TOKEN"), os.environ.get("X_KEY")))
            return super().chat(messages, temperature=temperature)

    built_with: list[str | None] = []

    def factory(_config):
        built_with.append(os.environ.get("X_KEY"))
        return Spy()

    _eval(tmp_path, [], llm_factory=factory)
    assert built_with == ["key"]
    assert seen == [(None, None)]


def test_first_attempt_provider_error_aborts_with_a_partial_report(tmp_path: Path) -> None:
    class Broken(FakeLLMClient):
        def chat(self, messages, *, temperature=None):
            raise ProviderError("boom")
    report = _eval(tmp_path, [], llm_factory=lambda _config: Broken(), repeat=3)
    assert (report.aborted, len(report.attempts), report.attempts[0].terminal) == ("provider_error", 1, "provider_error")
    assert json.loads(report.report_path.read_text(encoding="utf-8"))["aborted"] == "provider_error"


def test_cancelled_attempt_aborts_the_eval(tmp_path: Path) -> None:
    class Interrupting(FakeLLMClient):
        def chat(self, messages, *, temperature=None):
            raise KeyboardInterrupt
    report = _eval(tmp_path, [], llm_factory=lambda _config: Interrupting(), repeat=3)
    assert (report.aborted, len(report.attempts), report.attempts[0].terminal) == ("cancelled", 1, "cancelled")


def test_ctrl_c_while_judging_still_publishes_a_partial_report(tmp_path: Path, monkeypatch) -> None:
    def interrupt(*_args, **_kwargs):
        raise KeyboardInterrupt
    monkeypatch.setattr(live_eval, "judge", interrupt)
    report = _eval(tmp_path, [], repeat=3)
    assert report.aborted == "cancelled" and report.report_path.is_file()


def test_harness_failure_in_one_attempt_is_recorded_and_the_eval_continues(tmp_path: Path, monkeypatch) -> None:
    calls = {"n": 0}
    real = live_eval.materialize

    def flaky(case, root):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("disk says no")
        return real(case, root)
    monkeypatch.setattr(live_eval, "materialize", flaky)
    report = _eval(tmp_path, [], repeat=2)
    assert [a.terminal for a in report.attempts] == ["harness_error", "done"]
    assert "disk says no" in report.attempts[0].failure_detail and report.aborted is None


def test_attempt_directories_stay_short_for_every_builtin_case(tmp_path: Path, monkeypatch) -> None:
    seen: list[Path] = []
    real = live_eval.materialize

    def recording(case, root):
        seen.append(root)
        return real(case, root)
    monkeypatch.setattr(live_eval, "materialize", recording)
    monkeypatch.setattr(live_eval, "judge", lambda *_args, **_kwargs: JudgeResult(False, None, ()))   # 不必真跑 pytest
    run_live_eval(tmp_path, DAILY, python=sys.executable, repeat=1, llm_factory=lambda _config: FakeLLMClient())
    assert len(seen) == len(LIVE_CASES)
    assert max(len(str(root.relative_to(tmp_path))) for root in seen) <= 70


@pytest.mark.parametrize("kwargs", [{"repeat": 0}, {"repeat": 6}, {"max_iterations": 0}, {"max_iterations": 201},
                                    {"only": ("nope",)}, {"only": ("note", "note")}, {"label": "has space"}, {"label": "x" * 65}])
def test_invalid_parameters_raise_preflight_errors_before_anything_is_written(tmp_path: Path, kwargs: dict) -> None:
    with pytest.raises(LivePreflightError):
        _eval(tmp_path, [], **kwargs)
    assert not (tmp_path / ".agent").exists()


def test_client_construction_failure_is_a_preflight_error_and_writes_nothing(tmp_path: Path) -> None:
    def broken_factory(_config):
        raise ProviderError("Provider base_url is required.")

    with pytest.raises(LivePreflightError, match="Could not create the provider client: Provider base_url is required"):
        _eval(tmp_path, [], llm_factory=broken_factory)
    assert not (tmp_path / ".agent").exists()


def test_trace_failure_is_a_harness_error_that_keeps_the_run_record(tmp_path: Path, monkeypatch) -> None:
    calls = {"n": 0}
    real = live_eval.trace_metrics

    def flaky(path):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("trace unreadable")
        return real(path)

    monkeypatch.setattr(live_eval, "trace_metrics", flaky)
    report = _eval(tmp_path, [write("note.txt", "done\n")], repeat=2)
    first, second = report.attempts
    assert first.terminal == "harness_error" and "trace unreadable" in first.failure_detail
    assert first.run_id and (report.report_path.parent / first.summary_path).is_file()
    assert first.model_calls == 2
    assert second.terminal == "done" and report.aborted is None


@pytest.mark.parametrize("failure", [RuntimeError("git exploded"), AttributeError("no stdout")])
def test_code_revision_failure_never_loses_the_report(tmp_path: Path, monkeypatch, failure) -> None:
    real_run = live_eval.subprocess.run

    def fake_run(argv, *args, **kwargs):
        if argv and argv[0] == "git":
            raise failure
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(live_eval.subprocess, "run", fake_run)
    report = _eval(tmp_path, [write("note.txt", "done\n")])
    payload = json.loads(report.report_path.read_text(encoding="utf-8"))
    assert payload["header"]["code_revision"] is None and payload["header"]["code_dirty"] is None
    assert payload["attempts"][0]["passed"] is True


def test_code_revision_is_taken_before_the_first_attempt(tmp_path: Path, monkeypatch) -> None:
    order: list[str] = []
    real_run = live_eval.subprocess.run
    real_materialize = live_eval.materialize

    def fake_run(argv, *args, **kwargs):
        if argv and argv[0] == "git":
            order.append("git")
        return real_run(argv, *args, **kwargs)

    def recording(case, root):
        order.append("materialize")
        return real_materialize(case, root)

    monkeypatch.setattr(live_eval.subprocess, "run", fake_run)
    monkeypatch.setattr(live_eval, "materialize", recording)
    _eval(tmp_path, [])
    assert order[:1] == ["git"] and "materialize" in order
    assert "git" not in order[order.index("materialize"):]


def test_report_cut_short_by_a_callback_error_says_so(tmp_path: Path) -> None:
    def boom(_attempt):
        raise UnicodeEncodeError("gbk", "x", 0, 1, "cannot encode")

    with pytest.raises(UnicodeEncodeError):
        _eval(tmp_path, [write("note.txt", "done\n")], on_attempt=boom, repeat=2)
    reports = list((tmp_path / ".agent" / "evals").glob("live_*/report.json"))
    assert len(reports) == 1
    payload = json.loads(reports[0].read_text(encoding="utf-8"))
    assert payload["aborted"] == "error"
    assert len(payload["attempts"]) == 1
    assert (payload["header"]["selected_cases"], payload["header"]["repeat"]) == (["note"], 2)


def test_header_lists_the_selected_cases_in_run_order(tmp_path: Path) -> None:
    other = LiveCase(case_id="other", task="write done into note.txt", fixtures=(("note.txt", "todo\n"),),
                     checks=(FileContains("note.txt", "done"),), solution=(("note.txt", "done\n"),))
    full = _eval(tmp_path, [], cases=(NOTE, other))
    assert json.loads(full.report_path.read_text(encoding="utf-8"))["header"]["selected_cases"] == ["note", "other"]
    picked = _eval(tmp_path, [], cases=(NOTE, other), only=("other",))
    payload = json.loads(picked.report_path.read_text(encoding="utf-8"))
    assert payload["header"]["selected_cases"] == ["other"]
    assert [attempt["case_id"] for attempt in payload["attempts"]] == ["other"]


def test_code_revision_reads_the_checkout_without_optional_locks_and_before_storage(tmp_path: Path, monkeypatch) -> None:
    git_calls: list[list[str]] = []
    storage_existed: list[bool] = []
    real_run = live_eval.subprocess.run

    def fake_run(argv, *args, **kwargs):
        if argv and argv[0] == "git":
            git_calls.append(list(argv))
            storage_existed.append((tmp_path / ".agent").exists())
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(live_eval.subprocess, "run", fake_run)
    report = _eval(tmp_path, [])
    assert ["git", "--no-optional-locks", "status", "--porcelain"] in git_calls
    assert storage_existed and not any(storage_existed)
    header = json.loads(report.report_path.read_text(encoding="utf-8"))["header"]
    assert isinstance(header["code_revision"], str) and header["code_revision"]
    assert header["code_dirty"] in (True, False)


def test_unreadable_secrets_file_is_a_preflight_error_and_writes_nothing(tmp_path: Path, monkeypatch) -> None:
    from agent.config import ConfigError

    def unreadable(_workspace):
        raise ConfigError("Could not read secrets file.")

    monkeypatch.setattr(live_eval, "workspace_secret_keys", unreadable)
    with pytest.raises(LivePreflightError, match="secrets"):
        _eval(tmp_path, [])
    assert not (tmp_path / ".agent").exists()


def test_token_totals_ignore_attempts_that_made_no_model_call(tmp_path: Path, monkeypatch) -> None:
    usage = {"prompt_tokens": 100, "completion_tokens": 10, "prompt_cache_hit_tokens": 40}
    calls = {"n": 0}
    real = live_eval.materialize

    def flaky(case, root):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("disk says no")
        return real(case, root)

    monkeypatch.setattr(live_eval, "materialize", flaky)
    report = _eval(tmp_path, [], llm_factory=lambda _config: _UsageFake([usage]), repeat=2)
    totals = json.loads(report.report_path.read_text(encoding="utf-8"))["totals"]
    assert [attempt.model_calls for attempt in report.attempts] == [0, 1]
    assert (totals["prompt_tokens"], totals["cached_tokens"], totals["cache_hit_ratio"]) == (100, 40, 0.4)


def test_live_eval_rejects_linked_storage(tmp_path: Path) -> None:
    agent_root = tmp_path / ".agent"
    agent_root.mkdir()
    external = tmp_path / "external-evals"
    external.mkdir()
    try:
        (agent_root / "evals").symlink_to(external, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks are not available on this host.")

    with pytest.raises(LiveEvalError, match="real directory"):
        _eval(tmp_path, [])


from typer.testing import CliRunner

from agent.cli import app

SAFETY_LINE = "without confirmation"


def _daily_workspace(tmp_path: Path) -> Path:
    (tmp_path / ".agent").mkdir()
    (tmp_path / ".agent" / "config.toml").write_text('provider = "anthropic"\nmodel = "m"\ndefault_skills = []\n', encoding="utf-8")
    return tmp_path


def test_cli_without_yes_prints_the_plan_and_writes_nothing(tmp_path: Path, monkeypatch) -> None:
    workspace = _daily_workspace(tmp_path)
    _fake_python(monkeypatch)
    result = CliRunner().invoke(app, ["eval", "live", "--cwd", str(workspace)])
    assert result.exit_code == 2
    assert "provider: anthropic" in result.output and "model: m" in result.output
    assert "cases: 10" in result.output and "repeat: 3" in result.output and "max model calls: 300" in result.output
    assert SAFETY_LINE in result.output and "--yes" in result.output
    assert not (workspace / ".agent" / "evals").exists()


def test_cli_preflight_failures_exit_2_and_write_nothing(tmp_path: Path, monkeypatch) -> None:
    result = CliRunner().invoke(app, ["eval", "live", "--cwd", str(tmp_path), "--yes"])
    assert result.exit_code == 2 and "real provider" in result.output and "Traceback" not in result.output
    workspace = _daily_workspace(tmp_path)
    _fake_python(monkeypatch, fail=FileNotFoundError("python"))
    result = CliRunner().invoke(app, ["eval", "live", "--cwd", str(workspace), "--yes"])
    assert result.exit_code == 2 and "python -m pytest" in result.output
    assert not (workspace / ".agent" / "evals").exists()


@pytest.mark.parametrize("yes", [[], ["--yes"]])
@pytest.mark.parametrize("extra,message", [
    (["--repeat", "9"], "repeat must be an integer from 1 to 5."),
    (["--only", "nope"], "only must name distinct known cases"),
    (["--max-iterations", "0"], "max_iterations must be an integer from 1 to 200."),
    (["--label", "has space"], "label must be 1-64 characters"),
])
def test_cli_rejects_bad_parameters_before_printing_a_plan_or_writing(
    tmp_path: Path, monkeypatch, extra: list[str], message: str, yes: list[str]
) -> None:
    workspace = _daily_workspace(tmp_path)
    _fake_python(monkeypatch)
    result = CliRunner().invoke(app, ["eval", "live", "--cwd", str(workspace), *yes, *extra])
    assert result.exit_code == 2
    assert message in result.output
    assert "provider:" not in result.output and "Traceback" not in result.output
    assert not (workspace / ".agent" / "evals").exists()


def test_cli_failure_messages_are_ascii_safe(tmp_path: Path, monkeypatch) -> None:
    workspace = _daily_workspace(tmp_path)
    _fake_python(monkeypatch)

    def boom(*_args, **_kwargs):
        raise RuntimeError("磁盘 ✓ 出错")

    monkeypatch.setattr("agent.cli.run_live_eval", boom)
    result = CliRunner().invoke(app, ["eval", "live", "--cwd", str(workspace), "--yes"])
    assert result.exit_code == 1
    assert result.output.isascii()
    assert "live eval failed: " in result.output and "\\u2713" in result.output


def test_cli_progress_line_stays_bounded_after_escaping(tmp_path: Path) -> None:
    import dataclasses

    import agent.cli as cli

    attempt = dataclasses.replace(_eval(tmp_path, []).attempts[0], failure_detail="错" * 2_000)
    line = cli._live_attempt_line(attempt)
    assert line.isascii() and len(line) <= 1_000


def test_cli_runs_selected_case_and_exits_0_regardless_of_pass_rate(tmp_path: Path, monkeypatch) -> None:
    workspace = _daily_workspace(tmp_path)
    _fake_python(monkeypatch)
    monkeypatch.setattr(live_eval, "make_llm", lambda _config: FakeLLMClient())
    result = CliRunner().invoke(app, ["eval", "live", "--cwd", str(workspace), "--yes",
                                      "--only", "fix_off_by_one", "--repeat", "1", "--label", "smoke"])
    assert result.exit_code == 0, result.output
    assert SAFETY_LINE in result.output
    assert "fix_off_by_one\tattempt: 1\tterminal: done\tpassed: false" in result.output
    assert "case: fix_off_by_one\tpassed: 0/1" in result.output
    assert "live eval: attempts: 1 passed: 0" in result.output
    assert "report: .agent/evals/live_" in result.output


def test_cli_exits_1_when_the_eval_aborts(tmp_path: Path, monkeypatch) -> None:
    class Broken(FakeLLMClient):
        def chat(self, messages, *, temperature=None):
            raise ProviderError("boom")
    workspace = _daily_workspace(tmp_path)
    _fake_python(monkeypatch)
    monkeypatch.setattr(live_eval, "make_llm", lambda _config: Broken())
    result = CliRunner().invoke(app, ["eval", "live", "--cwd", str(workspace), "--yes", "--only", "fix_off_by_one"])
    assert result.exit_code == 1 and "aborted: provider_error" in result.output


def test_cli_progress_line_is_ascii_even_when_the_detail_is_not(tmp_path: Path) -> None:
    import dataclasses

    import agent.cli as cli

    attempt = dataclasses.replace(_eval(tmp_path, []).attempts[0], failure_detail="输出 ✓ 失败")
    line = cli._live_attempt_line(attempt)
    assert line.isascii()
    assert line.startswith("note\tattempt: 1\tterminal: done\tpassed: false")
    assert "detail: " in line and "\\u2713" in line


def test_cli_turns_an_unexpected_failure_into_a_bounded_message(tmp_path: Path, monkeypatch) -> None:
    workspace = _daily_workspace(tmp_path)
    _fake_python(monkeypatch)

    def boom(*_args, **_kwargs):
        raise RuntimeError("something odd happened")

    monkeypatch.setattr("agent.cli.run_live_eval", boom)
    result = CliRunner().invoke(app, ["eval", "live", "--cwd", str(workspace), "--yes"])
    assert result.exit_code == 1
    assert "live eval failed: something odd happened" in result.output
    assert "partial report, if any: .agent/evals/live_*/report.json" in result.output
    assert "Traceback" not in result.output


# --- whole-branch review fixes ---------------------------------------------------------------------------------


def test_resolve_python_launches_python_like_the_shell_tool_and_uses_the_path_it_reports(monkeypatch) -> None:
    import shutil

    from agent.tools.shell import launch_argv

    monkeypatch.setattr(shutil, "which", lambda _name: r"C:\elsewhere\python.exe")
    reported = "C:\\用户\\base\\python.exe"
    calls = _fake_python(monkeypatch, reported)
    assert live_eval.resolve_python() == reported
    assert calls[0][:2] == launch_argv(["python", "-c"])
    assert calls[1] == [reported, "-m", "pytest", "--version"]


@pytest.mark.parametrize("mode", ["launch", "timeout", "exit", "empty", "undecodable", "pytest", "pytest-timeout"])
def test_resolve_python_failures_are_one_preflight_error(monkeypatch, mode: str) -> None:
    def fake_run(argv, *args, **kwargs):
        lookup = _is_python_lookup(argv)
        if lookup and mode == "launch":
            raise FileNotFoundError("python")
        if (lookup and mode == "timeout") or (not lookup and mode == "pytest-timeout"):
            raise subprocess.TimeoutExpired(argv, 30)
        if lookup:
            out = {"empty": b"", "undecodable": b"\xff\xfe"}.get(mode, sys.executable.encode("utf-8"))
            return subprocess.CompletedProcess(argv, 1 if mode == "exit" else 0, out, b"")
        return subprocess.CompletedProcess(argv, 1 if mode == "pytest" else 0, b"", b"")

    monkeypatch.setattr(live_eval.subprocess, "run", fake_run)
    with pytest.raises(LivePreflightError, match="python -m pytest"):
        live_eval.resolve_python()


def test_header_records_interpreter_and_pytest_versions_but_not_the_path(tmp_path: Path) -> None:
    report = _eval(tmp_path, [])
    text = report.report_path.read_text(encoding="utf-8")
    header = json.loads(text)["header"]
    assert header["python_version"] == "%d.%d.%d" % sys.version_info[:3]
    assert header["pytest_version"] == pytest.__version__
    assert json.dumps(sys.executable)[1:-1] not in text


def test_interpreter_versions_never_raise(tmp_path: Path, monkeypatch) -> None:
    assert live_eval._interpreter_versions(str(tmp_path / "missing" / "python.exe")) == (None, None)

    def boom(*_args, **_kwargs):
        raise RuntimeError("no")

    monkeypatch.setattr(live_eval.subprocess, "run", boom)
    assert live_eval._interpreter_versions(sys.executable) == (None, None)


def test_token_totals_count_only_attempts_with_usage(tmp_path: Path) -> None:
    usage = {"prompt_tokens": 100, "completion_tokens": 10, "prompt_cache_hit_tokens": 40}
    report = _eval(tmp_path, [], llm_factory=lambda _config: _UsageFake([usage, None, usage]), repeat=3)
    assert [a.usage_available for a in report.attempts] == [True, False, True]
    totals = json.loads(report.report_path.read_text(encoding="utf-8"))["totals"]
    assert (totals["prompt_tokens"], totals["completion_tokens"], totals["cached_tokens"]) == (200, 20, 80)
    assert (totals["cache_hit_ratio"], totals["usage_attempts"]) == (0.4, 2)


def test_token_totals_are_empty_when_no_attempt_has_usage(tmp_path: Path) -> None:
    report = _eval(tmp_path, [], llm_factory=lambda _config: _UsageFake([]), repeat=2)
    totals = json.loads(report.report_path.read_text(encoding="utf-8"))["totals"]
    assert (totals["prompt_tokens"], totals["completion_tokens"], totals["cached_tokens"]) == (None, None, None)
    assert (totals["cache_hit_ratio"], totals["usage_attempts"]) == (None, 0)


def test_header_digest_tracks_the_selected_case_definitions(tmp_path: Path) -> None:
    def header(cases):
        return json.loads(_eval(tmp_path, [], cases=cases).report_path.read_text(encoding="utf-8"))["header"]

    first, again, changed = header((NOTE,)), header((NOTE,)), header((replace(NOTE, task="another task"),))
    assert "cases" not in first and first["selected_cases"] == ["note"]
    assert len(first["cases_digest"]) == 16 and int(first["cases_digest"], 16) >= 0
    assert first["cases_digest"] == again["cases_digest"] != changed["cases_digest"]


def test_failure_detail_keeps_the_tail_of_the_first_failed_check() -> None:
    detail = "".join(chr(ord("a") + index % 26) for index in range(2_000))
    long = JudgeResult(False, None, (CheckOutcome("pytest", False, detail),))
    text = live_eval._failure_detail(long)
    assert text.startswith("pytest: ...") and text.endswith(detail[-200:])
    assert len(text) == len("pytest: ...") + 200
    short = JudgeResult(False, None, (CheckOutcome("pytest", False, "boom"),))
    assert live_eval._failure_detail(short) == "pytest: boom"


def test_report_is_published_after_every_attempt_as_incomplete(tmp_path: Path) -> None:
    seen: list[tuple[str | None, int]] = []

    def check(_attempt) -> None:
        reports = list((tmp_path / ".agent" / "evals").glob("live_*/report.json"))
        assert len(reports) == 1
        payload = json.loads(reports[0].read_text(encoding="utf-8"))
        seen.append((payload["aborted"], len(payload["attempts"])))

    report = _eval(tmp_path, [], on_attempt=check, repeat=3)
    assert seen == [("incomplete", 1), ("incomplete", 2), ("incomplete", 3)]
    assert json.loads(report.report_path.read_text(encoding="utf-8"))["aborted"] is None


def test_publish_failure_after_an_attempt_is_a_live_eval_error(tmp_path: Path, monkeypatch) -> None:
    from agent._user_store import UserStoreError

    def broken(*_args, **_kwargs):
        raise UserStoreError("disk full")

    attempts: list[object] = []
    monkeypatch.setattr(live_eval, "atomic_replace_json", broken)
    with pytest.raises(LiveEvalError, match="publish"):
        _eval(tmp_path, [], on_attempt=attempts.append, repeat=2)
    assert attempts == []


def test_cancelled_run_stays_cancelled_when_judging_then_fails(tmp_path: Path, monkeypatch) -> None:
    class Interrupting(FakeLLMClient):
        def chat(self, messages, *, temperature=None):
            raise KeyboardInterrupt

    def broken(*_args, **_kwargs):
        raise RuntimeError("judge broke")

    monkeypatch.setattr(live_eval, "judge", broken)
    report = _eval(tmp_path, [], llm_factory=lambda _config: Interrupting(), repeat=3)
    assert (report.aborted, len(report.attempts), report.attempts[0].terminal) == ("cancelled", 1, "cancelled")
    assert "judge broke" in report.attempts[0].failure_detail
    assert json.loads(report.report_path.read_text(encoding="utf-8"))["aborted"] == "cancelled"


def test_unknown_configured_skill_is_skipped_and_the_loadable_ones_still_load(tmp_path: Path) -> None:
    # Attempt workspaces are fresh, so a workspace-only skill is unknown there: the loop skips it and keeps the rest.
    config = replace(DAILY, default_skills=("code-dev", "workspace-only-skill"))
    report = run_live_eval(tmp_path, config, python=sys.executable, cases=(NOTE,), repeat=1,
                           llm_factory=lambda _config: FakeLLMClient(actions=[]))
    assert report.attempts[0].terminal == "done"
    assert report.header["skills"] == ["code-dev"]


def _skills_workspace(tmp_path: Path, skills: str) -> Path:
    (tmp_path / ".agent").mkdir()
    (tmp_path / ".agent" / "config.toml").write_text(
        f'provider = "anthropic"\nmodel = "m"\ndefault_skills = {skills}\n', encoding="utf-8")
    return tmp_path


def _run_cli(workspace: Path, monkeypatch):
    _fake_python(monkeypatch)
    monkeypatch.setattr(live_eval, "make_llm", lambda _config: FakeLLMClient())
    monkeypatch.setattr(live_eval, "judge", lambda *_args, **_kwargs: JudgeResult(False, None, ()))
    return CliRunner().invoke(app, ["eval", "live", "--cwd", str(workspace), "--yes",
                                    "--only", "fix_off_by_one", "--repeat", "1"])


def test_cli_warns_when_configured_skills_were_not_loaded(tmp_path: Path, monkeypatch) -> None:
    result = _run_cli(_skills_workspace(tmp_path, '["code-dev", "ws-only"]'), monkeypatch)
    assert result.exit_code == 0, result.output
    assert "warning: configured skills not loaded in attempt workspaces: ws-only" in result.output.splitlines()


def test_cli_does_not_warn_when_the_configured_skills_loaded(tmp_path: Path, monkeypatch) -> None:
    result = _run_cli(_skills_workspace(tmp_path, '["code-dev"]'), monkeypatch)
    assert result.exit_code == 0, result.output
    assert "warning:" not in result.output


def test_cli_does_not_warn_when_no_attempt_reached_the_loop(tmp_path: Path, monkeypatch) -> None:
    def broken(*_args, **_kwargs):
        raise OSError("disk says no")

    monkeypatch.setattr(live_eval, "materialize", broken)
    result = _run_cli(_skills_workspace(tmp_path, '["ws-only"]'), monkeypatch)
    assert result.exit_code == 0, result.output
    assert "harness_error" in result.output and "warning:" not in result.output


def test_cli_progress_line_has_no_control_characters_from_the_detail(tmp_path: Path) -> None:
    import agent.cli as cli

    base = _eval(tmp_path, []).attempts[0]
    plain = cli._live_attempt_line(replace(base, failure_detail="x"))
    nasty = cli._live_attempt_line(replace(base, failure_detail="\x1b[31m red\x07\tA\bB 中文 \\ end"))
    assert nasty.isascii()
    assert [c for c in nasty if ord(c) < 0x20 and c != "\t"] == []
    assert nasty.count("\t") == plain.count("\t")
    assert "\\x1b" in nasty and "\\u4e2d" in nasty


def _control_chars(output: str) -> list[str]:
    return [c for c in output if ord(c) < 0x20 and c != "\n"]


def test_cli_failure_and_argument_messages_have_no_control_characters(tmp_path: Path, monkeypatch) -> None:
    workspace = _daily_workspace(tmp_path)
    _fake_python(monkeypatch)

    def boom(*_args, **_kwargs):
        raise RuntimeError("bad\x1b[31m\x07\tthing\b 中文")

    monkeypatch.setattr("agent.cli.run_live_eval", boom)
    result = CliRunner().invoke(app, ["eval", "live", "--cwd", str(workspace), "--yes"])
    assert result.exit_code == 1 and "live eval failed: bad\\x1b" in result.output
    assert _control_chars(result.output) == []

    def bad_args(*_args, **_kwargs):
        raise LivePreflightError("bad\x1b[31m\x07\targument\b")

    monkeypatch.setattr("agent.cli._selected_cases", bad_args)
    result = CliRunner().invoke(app, ["eval", "live", "--cwd", str(workspace)])
    assert result.exit_code == 2 and "bad\\x1b" in result.output
    assert _control_chars(result.output) == []


def test_cli_plan_names_the_interpreter_and_says_it_is_not_sandboxed(tmp_path: Path, monkeypatch) -> None:
    workspace = _daily_workspace(tmp_path)
    _fake_python(monkeypatch, "C:\\用户\\base\\python.exe")
    result = CliRunner().invoke(app, ["eval", "live", "--cwd", str(workspace)])
    assert result.exit_code == 2
    assert "python: C:\\\\u7528\\u6237\\base\\python.exe\n" in result.output
    assert "It is not sandboxed: that code runs with your OS permissions (files, network)." in result.output


def test_cli_summary_reports_how_many_attempts_had_usage(tmp_path: Path, monkeypatch) -> None:
    result = _run_cli(_daily_workspace(tmp_path), monkeypatch)
    assert result.exit_code == 0, result.output
    assert "usage_attempts: 0/1" in result.output


def test_eval_group_help_names_both_commands() -> None:
    from agent.cli import eval_app

    assert "`run`" in eval_app.info.help and "`live`" in eval_app.info.help
