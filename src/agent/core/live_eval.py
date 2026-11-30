from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path

from agent.config import AgentConfig
from agent.core.actions import InternalAction
from agent.core.loop import RunResult
from agent.llm.base import ProviderCapabilities, resolve_capabilities
from agent.llm.factory import PROVIDER_REGISTRY
from agent.llm.usage import Usage, normalize_usage

SCHEMA_VERSION = "agent-live-eval-v1"
MAX_REPORT_BYTES = 1024 * 1024
ATTEMPT_TIMEOUT_SECONDS = 900
APPROVED_ACTIONS = frozenset({"write_file", "apply_patch", "write_markdown_report", "run_command"})
_MAX_DENIED_COMMANDS = 8
_MAX_DENIED_COMMAND_CHARS = 80


class LiveEvalError(ValueError):
    """The eval harness itself failed."""


class LivePreflightError(ValueError):
    """Preflight or argument error."""


def resolve_python() -> str:
    message = "Live eval needs a working `python -m pytest` on PATH; activate the environment that has pytest."
    path = shutil.which("python")
    if not path:
        raise LivePreflightError(message)
    try:
        done = subprocess.run([path, "-m", "pytest", "--version"], capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LivePreflightError(message) from exc
    if done.returncode != 0:
        raise LivePreflightError(message)
    return path


def preflight(config: AgentConfig) -> str:
    if config.provider == "fake":
        raise LivePreflightError("Live eval needs a real provider; the effective provider is 'fake'.")
    spec = PROVIDER_REGISTRY[config.provider]
    if spec.api_key_required and spec.api_key_env is not None:
        env_name = spec.api_key_env(config)
        if not os.environ.get(env_name):
            raise LivePreflightError(f"Live eval needs an API key in {env_name}.")
    return resolve_python()


def pinned_config(config: AgentConfig) -> AgentConfig:
    return replace(
        config,
        mode="auto",
        sandbox="workspace-write",
        approval="risky-confirm",
        dry_run=False,
        web_search_enabled=False,
        computer_read_enabled=False,
        terminal_enabled=False,
        allowed_commands=(),
        memory_auto_write=False,
        enabled_hooks=(),
        blocking_hooks=(),
    )


def approve_action(action: InternalAction) -> bool:
    return action.action.name in APPROVED_ACTIONS


def classify_terminal(result: RunResult) -> str:
    name = result.action.action.name
    observation = result.observations[-1] if result.observations else result.observation
    error = observation.error
    details = (error.details if error else None) or {}
    if name in ("provider_error", "invalid_model_response"):
        return name
    if details.get("stop_reason") in ("cancelled", "timed_out"):
        return details["stop_reason"]
    if observation.status == "ok" and name in ("done", "ask_user"):
        return name
    if "max_iterations" in details:
        return "iteration_limit"
    if details.get("consecutive_errors_exhausted"):
        return "consecutive_errors"
    if error is not None:
        if error.code == "APPROVAL_DENIED":
            return "approval_denied"
        return f"error:{error.code.value}"
    return "error:UNKNOWN"


@dataclass(frozen=True)
class UsageTotals:
    model_calls: int
    prompt_tokens: int | None
    completion_tokens: int | None
    cached_tokens: int | None
    usage_available: bool


class MeteredLLM:
    """Counts model calls and sums usage; non-streaming on purpose."""

    def __init__(self, inner: object) -> None:
        self._inner = inner
        self.capabilities = ProviderCapabilities(
            streaming=False, native_tools=resolve_capabilities(inner).native_tools
        )
        self._usages: list[Usage | None] = []

    def _call(self, method: str, *args, **kwargs):
        try:
            response = getattr(self._inner, method)(*args, **kwargs)
        except BaseException:
            # last_usage is stale after a failed call, so don't read it.
            self._usages.append(None)
            raise
        self._usages.append(normalize_usage(getattr(self._inner, "last_usage", None)))
        return response

    def chat(self, *args, **kwargs):
        return self._call("chat", *args, **kwargs)

    def chat_tools(self, *args, **kwargs):
        return self._call("chat_tools", *args, **kwargs)

    def take(self) -> UsageTotals:
        usages, self._usages = self._usages, []
        if not usages or any(u is None for u in usages):
            return UsageTotals(len(usages), None, None, None, False)
        cached = [u.cached_tokens for u in usages]
        return UsageTotals(
            len(usages),
            sum(u.prompt_tokens for u in usages),
            sum(u.completion_tokens for u in usages),
            None if any(c is None for c in cached) else sum(cached),
            True,
        )


@dataclass(frozen=True)
class TraceMetrics:
    tool_calls: int
    repairs: int
    policy_denied_count: int
    policy_denied_commands: tuple[str, ...]


def trace_metrics(tool_calls_path: Path) -> TraceMetrics:
    tool_calls = repairs = denied = 0
    commands: list[str] = []
    for line in tool_calls_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        phase = (record.get("trace") or {}).get("phase")
        action = record.get("action", {}).get("action", {})
        name = action.get("name")
        if phase == "parse":
            repairs += 1
        if phase == "action" and name not in ("done", "ask_user"):
            tool_calls += 1
        error = (record.get("observation") or {}).get("error") or {}
        if name == "run_command" and error.get("code") == "POLICY_DENIED":
            denied += 1
            if len(commands) < _MAX_DENIED_COMMANDS:
                argv = (action.get("args") or {}).get("argv") or []
                commands.append(" ".join(str(a) for a in argv[:2])[:_MAX_DENIED_COMMAND_CHARS])
    return TraceMetrics(tool_calls, repairs, denied, tuple(commands))
