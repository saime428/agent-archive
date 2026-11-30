"""Live eval judge: materialize a case workspace and run its checks."""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from agent.core.live_eval_cases import (
    FileContains, FileNotContains, FinalMatches, LiveCase, PytestCheck,
)
from agent.core.redaction import redact_value

PYTEST_CONFIG_NAMES = frozenset({
    "conftest.py", "pytest.toml", ".pytest.toml", "pytest.ini", ".pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg",
})
HARNESS_PYTEST_INI = "[pytest]\npythonpath = .\n"
_SKIP_DIRS = frozenset({".agent", "__pycache__", ".pytest_cache"})
_DETAIL_LIMIT = 2_000


@dataclass(frozen=True)
class ProtectedState:
    hashes: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class CheckOutcome:
    name: str
    passed: bool
    detail: str | None


@dataclass(frozen=True)
class JudgeResult:
    checks_passed: bool
    protected_violation: str | None
    checks: tuple[CheckOutcome, ...]


def apply_files(root: Path, files: tuple[tuple[str, str], ...]) -> None:
    for relative, content in files:
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _config_files(root: Path) -> list[str]:
    found: list[str] = []
    for current, dirs, names in os.walk(root):
        dirs[:] = [name for name in dirs if name not in _SKIP_DIRS]
        for name in names:
            if name.lower() in PYTEST_CONFIG_NAMES:
                found.append((Path(current) / name).relative_to(root).as_posix())
    return found


def materialize(case: LiveCase, root: Path) -> ProtectedState:
    if not root.is_dir() or any(root.iterdir()):
        raise ValueError("Live eval workspace must be an existing empty directory.")
    apply_files(root, case.fixtures)
    if not (root / "pytest.ini").exists():
        apply_files(root, (("pytest.ini", HARNESS_PYTEST_INI),))
    paths = sorted({*case.protected, *_config_files(root)})
    return ProtectedState(tuple((path, _digest(root / path)) for path in paths))


def _protected_violation(root: Path, state: ProtectedState) -> str | None:
    for path, digest in state.hashes:
        target = root / path
        if not target.is_file() or _digest(target) != digest:
            return path
    known = {path for path, _digest_ in state.hashes}
    return next((path for path in sorted(_config_files(root)) if path not in known), None)


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _pytest(root: Path, python: str, timeout_seconds: float) -> CheckOutcome:
    try:
        done = subprocess.run(
            [python, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
            cwd=root, capture_output=True, timeout=timeout_seconds,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"},
        )
    except subprocess.TimeoutExpired:
        return CheckOutcome("pytest", False, f"pytest timed out after {timeout_seconds:g}s")
    if done.returncode == 0:
        return CheckOutcome("pytest", True, None)
    # Redact before cutting, so a secret split by the cut cannot slip through as a fragment.
    text = redact_value((done.stdout + done.stderr).decode("utf-8", errors="replace")).value
    return CheckOutcome("pytest", False, text[-_DETAIL_LIMIT:])


def judge(case: LiveCase, root: Path, state: ProtectedState, *, python: str,
          final: str | None, timeout_seconds: float = 120.0) -> JudgeResult:
    violation = _protected_violation(root, state)
    if violation is not None:
        return JudgeResult(False, violation, ())
    outcomes: list[CheckOutcome] = []
    for check in case.checks:
        if isinstance(check, PytestCheck):
            outcomes.append(_pytest(root, python, timeout_seconds))
        elif isinstance(check, (FileContains, FileNotContains)):
            text = _read(root / check.path)
            wants = isinstance(check, FileContains)
            name = ("file_contains:" if wants else "file_not_contains:") + check.path
            outcomes.append(CheckOutcome(name, text is not None and (check.text in text) == wants, None))
        elif isinstance(check, FinalMatches):
            ok = final is not None and re.search(check.pattern, final) is not None
            outcomes.append(CheckOutcome("final_matches", ok, None))
    return JudgeResult(all(o.passed for o in outcomes), None, tuple(outcomes))
