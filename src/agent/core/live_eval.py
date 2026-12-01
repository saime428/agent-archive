from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import uuid
from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from typing import Any, Callable

import agent
from agent._user_store import UserStoreError, atomic_replace_json
from agent.config import AgentConfig, ConfigError
from agent.core.actions import InternalAction
from agent.core.eval import EvalError, _duration_ms, _exception_text, _prepare_eval_directory, _safe_detail
from agent.core.live_eval_cases import LIVE_CASES, LiveCase, LiveCaseError, validated_live_cases
from agent.core.live_eval_judge import CheckOutcome, JudgeResult, judge, materialize
from agent.core.loop import RunResult, _mode_max_iterations, run_once
from agent.core.run_control import RunControl
from agent.llm.base import ProviderCapabilities, resolve_capabilities
from agent.llm.factory import PROVIDER_REGISTRY, make_llm
from agent.llm.usage import Usage, normalize_usage
from agent.secrets import workspace_secret_keys
from agent.tools.shell import launch_argv

SCHEMA_VERSION = "agent-live-eval-v1"
MAX_REPORT_BYTES = 1024 * 1024
ATTEMPT_TIMEOUT_SECONDS = 900
APPROVED_ACTIONS = frozenset({"write_file", "apply_patch", "write_markdown_report", "run_command"})
_MAX_DENIED_COMMANDS = 8
_MAX_DENIED_COMMAND_CHARS = 80
_FAILURE_TAIL_CHARS = 200
_LABEL = re.compile(r"[A-Za-z0-9._-]{1,64}")


class LiveEvalError(ValueError):
    """The eval harness itself failed."""


class LivePreflightError(ValueError):
    """Preflight or argument error."""


def resolve_python() -> str:
    # Launch `python` exactly as the shell tool does (launch_argv, no shell), so the judge uses the interpreter the
    # model's `python -m pytest` gets: the agent's own on Windows, the first `python` on PATH elsewhere.
    message = "Live eval needs a `python` that can run `python -m pytest`; activate the environment that has pytest."
    probe = "import sys; sys.stdout.buffer.write(sys.executable.encode('utf-8'))"
    try:
        found = subprocess.run(launch_argv(["python", "-c", probe]), capture_output=True, timeout=30)
        path = found.stdout.decode("utf-8").strip() if found.returncode == 0 else ""
        if not path:
            raise LivePreflightError(message)
        done = subprocess.run([path, "-m", "pytest", "--version"], capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError) as exc:
        raise LivePreflightError(message) from exc
    if done.returncode != 0:
        raise LivePreflightError(message)
    return path


def _interpreter_versions(python: str) -> tuple[str | None, str | None]:
    probe = "import sys, pytest; print('%d.%d.%d' % sys.version_info[:3], pytest.__version__)"
    try:
        done = subprocess.run([python, "-c", probe], capture_output=True, timeout=30, check=True)
        version, pytest_version = done.stdout.decode("ascii").split()
        return version, pytest_version
    except Exception:
        return None, None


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


@dataclass(frozen=True)
class AttemptResult:
    case_id: str
    attempt: int
    terminal: str
    passed: bool
    checks_passed: bool
    done_but_failed: bool
    model_calls: int
    tool_calls: int
    errors: int
    repairs: int
    prompt_tokens: int | None
    completion_tokens: int | None
    cached_tokens: int | None
    usage_available: bool
    approved_writes: int
    approved_commands: int
    policy_denied_count: int
    policy_denied_commands: tuple[str, ...]
    checks: tuple[CheckOutcome, ...]
    failure_detail: str | None
    duration_ms: float
    run_id: str | None
    summary_path: str | None


@dataclass(frozen=True)
class LiveEvalReport:
    eval_id: str
    created_at: str
    report_path: Path
    header: dict[str, Any]
    attempts: tuple[AttemptResult, ...]
    aborted: str | None
    duration_ms: float


def _selected_cases(cases: tuple[LiveCase, ...] | None, only: tuple[str, ...], repeat: int,
                    max_iterations: int | None, label: str | None) -> tuple[LiveCase, ...]:
    if type(repeat) is not int or not 1 <= repeat <= 5:
        raise LivePreflightError("repeat must be an integer from 1 to 5.")
    if max_iterations is not None and (type(max_iterations) is not int or not 1 <= max_iterations <= 200):
        raise LivePreflightError("max_iterations must be an integer from 1 to 200.")
    if label is not None and not (isinstance(label, str) and _LABEL.fullmatch(label)):
        raise LivePreflightError("label must be 1-64 characters of letters, digits, '.', '_' or '-'.")
    try:
        available = validated_live_cases(cases or LIVE_CASES)
    except LiveCaseError as exc:
        raise LivePreflightError(str(exc)) from exc
    known = {case.case_id for case in available}
    if len(set(only)) != len(only) or not set(only) <= known:
        raise LivePreflightError(f"only must name distinct known cases: {', '.join(sorted(known))}.")
    return tuple(case for case in available if not only or case.case_id in only)


def _failure_detail(judged: JudgeResult) -> str | None:
    if judged.protected_violation is not None:
        return _safe_detail(f"protected_file_modified: {judged.protected_violation}")
    failed = next((check for check in judged.checks if not check.passed), None)
    if failed is None:
        return None
    if not failed.detail:
        return _safe_detail(failed.name)
    # pytest's verdict is at the end of its output; keep the tail.
    cut = "..." if len(failed.detail) > _FAILURE_TAIL_CHARS else ""
    return _safe_detail(f"{failed.name}: {cut}{failed.detail[-_FAILURE_TAIL_CHARS:]}")


def _run_attempt(case: LiveCase, number: int, eval_dir: Path, llm: MeteredLLM, pinned: AgentConfig, *,
                 python: str, max_iterations: int | None) -> tuple[AttemptResult, list[str] | None]:
    started = perf_counter()
    approved = {"writes": 0, "commands": 0}
    usage: UsageTotals | None = None
    result: RunResult | None = None
    terminal: str | None = None
    summary_path: str | None = None

    def handler(action: InternalAction) -> bool:
        ok = approve_action(action)
        if ok:
            approved["commands" if action.action.name == "run_command" else "writes"] += 1
        return ok

    def build(terminal: str, **fields: Any) -> AttemptResult:
        totals = usage or UsageTotals(0, None, None, None, False)
        base = dict(
            case_id=case.case_id, attempt=number, terminal=terminal, passed=False, checks_passed=False,
            done_but_failed=False, model_calls=totals.model_calls, tool_calls=0, errors=0, repairs=0,
            prompt_tokens=totals.prompt_tokens, completion_tokens=totals.completion_tokens,
            cached_tokens=totals.cached_tokens, usage_available=totals.usage_available,
            approved_writes=approved["writes"], approved_commands=approved["commands"],
            policy_denied_count=0, policy_denied_commands=(), checks=(), failure_detail=None,
            duration_ms=_duration_ms(perf_counter() - started),
            run_id=result.context.run_id if result else None, summary_path=summary_path,
        )
        return AttemptResult(**{**base, **fields})

    try:
        attempt_dir = eval_dir / "cases" / case.case_id / f"a{number}"
        attempt_dir.mkdir(parents=True)
        state = materialize(case, attempt_dir)
        # ponytail: cooperative timeout only; run_once is not killed if a tool call hangs past the deadline.
        result = run_once(case.task, llm, cwd=attempt_dir, config=pinned, max_iterations=max_iterations,
                          approval_handler=handler, control=RunControl.with_timeout(ATTEMPT_TIMEOUT_SECONDS))
        usage = llm.take()
        summary_path = result.summary_path.relative_to(eval_dir).as_posix()
        terminal = classify_terminal(result)
        final = str(result.action.action.args.get("final", "")) if terminal == "done" else None
        judged = judge(case, attempt_dir, state, python=python, final=final)
        metrics = trace_metrics(result.tool_calls_path)
        attempt = build(
            terminal,
            passed=terminal == "done" and judged.checks_passed,
            checks_passed=judged.checks_passed,
            done_but_failed=terminal == "done" and not judged.checks_passed,
            tool_calls=metrics.tool_calls,
            errors=sum(observation.status == "error" for observation in result.observations),
            repairs=metrics.repairs,
            policy_denied_count=metrics.policy_denied_count,
            policy_denied_commands=metrics.policy_denied_commands,
            checks=judged.checks,
            failure_detail=_failure_detail(judged),
        )
        return attempt, [skill.name for skill in result.skills]
    except Exception as exc:
        usage = usage or llm.take()
        skills = [skill.name for skill in result.skills] if result else None
        # A cancelled run stays cancelled, so the eval stops after Ctrl+C even if judging then fails.
        return build("cancelled" if terminal == "cancelled" else "harness_error",
                     failure_detail=_safe_detail(_exception_text(exc))), skills


def _code_revision() -> tuple[str | None, bool | None]:
    # Bytes, not text: undecodable git output must not cost the report.
    try:
        root = Path(agent.__file__).resolve().parent
        head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True,
                              timeout=10, check=True).stdout.strip()
        status = subprocess.run(["git", "--no-optional-locks", "status", "--porcelain"], cwd=root,
                                capture_output=True, timeout=10, check=True).stdout
        if not head:
            return None, None
        return head.decode("ascii", "replace"), bool(status.strip())
    except Exception:
        return None, None


def run_live_eval(
    workspace: Path,
    config: AgentConfig,
    *,
    python: str,
    repeat: int = 3,
    only: tuple[str, ...] = (),
    max_iterations: int | None = None,
    label: str | None = None,
    cases: tuple[LiveCase, ...] | None = None,
    llm_factory: Callable[[AgentConfig], object] | None = None,
    on_attempt: Callable[[AttemptResult], None] | None = None,
) -> LiveEvalReport:
    # 1. Validate before anything touches disk.
    selected = _selected_cases(cases, only, repeat, max_iterations, label)
    started = perf_counter()
    created_at = datetime.now(timezone.utc).isoformat()
    try:
        secret_keys = workspace_secret_keys(workspace)
    except ConfigError as exc:
        raise LivePreflightError(str(exc)) from exc
    # 2. Build the client while the keys are still in the environment, before anything touches disk.
    pinned = pinned_config(config)
    try:
        llm = MeteredLLM((llm_factory or make_llm)(pinned))
    except Exception as exc:
        raise LivePreflightError(
            f"Could not create the provider client: {_safe_detail(_exception_text(exc))}"
        ) from exc
    # Before storage, so a Ctrl+C while git runs leaves no directory behind.
    code_revision, code_dirty = _code_revision()
    python_version, pytest_version = _interpreter_versions(python)
    # Frozen dataclasses of strings and tuples, so repr() is deterministic.
    cases_digest = hashlib.sha256(repr(selected).encode("utf-8")).hexdigest()[:16]
    # 3. Storage.
    eval_id = "live_" + uuid.uuid4().hex[:12]
    try:
        eval_dir = _prepare_eval_directory(workspace.resolve(), eval_id)
    except EvalError as exc:
        raise LiveEvalError(str(exc)) from exc
    # 4. Scrub keys so tools and the judge's pytest cannot read them.
    for key in (*secret_keys, config.api_key_env, config.deepseek_api_key_env):
        os.environ.pop(key, None)
    # 5-6. Attempts and abort rules.
    attempts: list[AttemptResult] = []
    skills: list[str] | None = None
    aborted: str | None = None

    def publish(state: str | None) -> LiveEvalReport:
        header = {
            "label": label,
            "agent_version": agent.__version__,
            "code_revision": code_revision,
            "code_dirty": code_dirty,
            "provider": pinned.provider,
            "model": pinned.model,
            "native_tools": pinned.native_tools and llm.capabilities.native_tools,
            "mode": pinned.mode,
            "max_iterations": max_iterations if max_iterations is not None else _mode_max_iterations("auto"),
            "max_consecutive_errors": pinned.max_consecutive_errors,
            "skills": skills or [],
            "repeat": repeat,
            "selected_cases": [case.case_id for case in selected],
            "cases_digest": cases_digest,
            "python_version": python_version,
            "pytest_version": pytest_version,
        }
        report = LiveEvalReport(eval_id, created_at, eval_dir / "report.json", header, tuple(attempts), state,
                                _duration_ms(perf_counter() - started))
        try:
            atomic_replace_json(eval_dir, report.report_path, report_record(report), max_bytes=MAX_REPORT_BYTES)
        except UserStoreError as exc:
            raise LiveEvalError("Could not publish live eval report.") from exc
        return report

    try:
        for case, number in ((case, n) for case in selected for n in range(1, repeat + 1)):
            attempt, attempt_skills = _run_attempt(case, number, eval_dir, llm, pinned,
                                                   python=python, max_iterations=max_iterations)
            if skills is None:
                skills = attempt_skills
            attempts.append(attempt)
            publish("incomplete")  # a killed terminal must not lose results already paid for
            if on_attempt is not None:
                on_attempt(attempt)
            if attempt.terminal == "cancelled":
                aborted = "cancelled"
                break
            if len(attempts) == 1 and attempt.terminal == "provider_error":
                aborted = "provider_error"
                break
    except KeyboardInterrupt:
        aborted = "cancelled"
    except BaseException:
        aborted = "error"
        raise
    finally:
        # 7. Publish on every exit path; any other exception propagates after publishing.
        report = publish(aborted)
    return report


def _sum_or_none(values: list[int | None]) -> int | None:
    return None if not values or any(value is None for value in values) else sum(values)


def report_record(report: LiveEvalReport) -> dict[str, Any]:
    attempts = report.attempts
    count = len(attempts)
    passed = sum(a.passed for a in attempts)
    # One attempt without usage must not void the totals; usage_attempts says how many were counted.
    metered = [a for a in attempts if a.usage_available]
    prompt = _sum_or_none([a.prompt_tokens for a in metered])
    cached = _sum_or_none([a.cached_tokens for a in metered])
    case_ids = list(dict.fromkeys(a.case_id for a in attempts))

    def calls(values: list[int]) -> dict[str, Any]:
        return {"total": sum(values), "mean": round(sum(values) / count, 2) if count else None}

    return {
        "schema_version": SCHEMA_VERSION,
        "eval_id": report.eval_id,
        "created_at": report.created_at,
        "aborted": report.aborted,
        "header": report.header,
        "totals": {
            "attempts": count,
            "passed": passed,
            "checks_passed": sum(a.checks_passed for a in attempts),
            "done_but_failed": sum(a.done_but_failed for a in attempts),
            "pass_rate": round(passed / count, 4) if count else None,
            "terminals": dict(Counter(a.terminal for a in attempts)),
            "model_calls": calls([a.model_calls for a in attempts]),
            "tool_calls": calls([a.tool_calls for a in attempts]),
            "prompt_tokens": prompt,
            "completion_tokens": _sum_or_none([a.completion_tokens for a in metered]),
            "cached_tokens": cached,
            "cache_hit_ratio": round(cached / prompt, 4) if prompt and cached is not None else None,
            "usage_attempts": len(metered),
            "duration_ms": report.duration_ms,
        },
        "cases": [
            {
                "case_id": case_id,
                "attempts": sum(a.case_id == case_id for a in attempts),
                "passed": sum(a.passed for a in attempts if a.case_id == case_id),
                "checks_passed": sum(a.checks_passed for a in attempts if a.case_id == case_id),
            }
            for case_id in case_ids
        ],
        # Lists, not tuples: atomic_replace_json verifies the JSON round-trip equals the value.
        "attempts": [
            {**asdict(a), "policy_denied_commands": list(a.policy_denied_commands),
             "checks": [asdict(check) for check in a.checks]}
            for a in attempts
        ],
    }
