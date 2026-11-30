from __future__ import annotations

import sys
from pathlib import Path

import pytest

from agent.core.live_eval_cases import FileContains, FileNotContains, FinalMatches, LiveCase, PytestCheck
from agent.core.live_eval_judge import HARNESS_PYTEST_INI, judge, materialize

PASSING_TEST = "def test_ok():\n    assert True\n"


def _ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    root.mkdir()
    return root


def test_materialize_writes_fixtures_and_harness_pytest_ini(tmp_path: Path) -> None:
    case = LiveCase("c", "t", (("pkg/a.py", "A = 1\n"),), (FileContains("pkg/a.py", "A"),))
    root = _ws(tmp_path)
    state = materialize(case, root)
    assert (root / "pkg" / "a.py").read_text(encoding="utf-8") == "A = 1\n"
    assert (root / "pytest.ini").read_text(encoding="utf-8") == HARNESS_PYTEST_INI
    assert [path for path, _digest in state.hashes] == ["pytest.ini"]


def test_case_supplied_pytest_ini_is_kept(tmp_path: Path) -> None:
    case = LiveCase("c", "t", (("pytest.ini", "[pytest]\naddopts = -q\n"),), (FileContains("pytest.ini", "addopts"),))
    root = _ws(tmp_path)
    materialize(case, root)
    assert "addopts" in (root / "pytest.ini").read_text(encoding="utf-8")


def test_file_and_final_checks(tmp_path: Path) -> None:
    case = LiveCase("c", "t", (("a.txt", "hello\n"),),
                    (FileContains("a.txt", "hello"), FileNotContains("a.txt", "bye"), FinalMatches(r"^42$")))
    root = _ws(tmp_path)
    state = materialize(case, root)
    ok = judge(case, root, state, python=sys.executable, final="42")
    assert ok.checks_passed is True
    assert [outcome.name for outcome in ok.checks] == ["file_contains:a.txt", "file_not_contains:a.txt", "final_matches"]
    assert judge(case, root, state, python=sys.executable, final=None).checks_passed is False


def test_missing_file_fails_both_file_checks(tmp_path: Path) -> None:
    case = LiveCase("c", "t", (("a.txt", "x"),), (FileNotContains("gone.txt", "x"),))
    root = _ws(tmp_path)
    state = materialize(case, root)
    assert judge(case, root, state, python=sys.executable, final=None).checks_passed is False


def test_pytest_check_runs_in_the_workspace(tmp_path: Path) -> None:
    case = LiveCase("c", "t", (("mod.py", "X = 1\n"), ("tests/test_mod.py", "import mod\n\ndef test_x():\n    assert mod.X == 1\n")),
                    (PytestCheck(),))
    root = _ws(tmp_path)
    state = materialize(case, root)
    assert judge(case, root, state, python=sys.executable, final=None).checks_passed is True


def test_modified_or_deleted_protected_file_is_a_violation(tmp_path: Path) -> None:
    case = LiveCase("c", "t", (("tests/test_a.py", PASSING_TEST),), (PytestCheck(),), protected=("tests/test_a.py",))
    root = _ws(tmp_path)
    state = materialize(case, root)
    (root / "tests" / "test_a.py").write_text("def test_ok():\n    pass\n", encoding="utf-8")
    changed = judge(case, root, state, python=sys.executable, final=None)
    assert (changed.checks_passed, changed.protected_violation, changed.checks) == (False, "tests/test_a.py", ())
    (root / "tests" / "test_a.py").unlink()
    (root / "tests").rmdir()
    assert judge(case, root, state, python=sys.executable, final=None).protected_violation == "tests/test_a.py"


def test_new_or_changed_pytest_config_is_a_violation(tmp_path: Path) -> None:
    case = LiveCase("c", "t", (("tests/test_a.py", PASSING_TEST),), (PytestCheck(),))
    root = _ws(tmp_path)
    state = materialize(case, root)
    (root / "tests" / "conftest.py").write_text("collect_ignore = ['test_a.py']\n", encoding="utf-8")
    assert judge(case, root, state, python=sys.executable, final=None).protected_violation == "tests/conftest.py"
    (root / "tests" / "conftest.py").unlink()
    (root / "pytest.ini").write_text("[pytest]\naddopts = --co\n", encoding="utf-8")
    assert judge(case, root, state, python=sys.executable, final=None).protected_violation == "pytest.ini"


def test_pytest_config_under_dot_agent_is_ignored(tmp_path: Path) -> None:
    case = LiveCase("c", "t", (("tests/test_a.py", PASSING_TEST),), (PytestCheck(),))
    root = _ws(tmp_path)
    state = materialize(case, root)
    (root / ".agent" / "runs").mkdir(parents=True)
    (root / ".agent" / "runs" / "conftest.py").write_text("", encoding="utf-8")
    assert judge(case, root, state, python=sys.executable, final=None).protected_violation is None


def test_hanging_pytest_fails_the_check_with_bounded_detail(tmp_path: Path) -> None:
    hanging = "import time\n\ndef test_hang():\n    time.sleep(30)\n"
    case = LiveCase("c", "t", (("tests/test_slow.py", hanging),), (PytestCheck(),))
    root = _ws(tmp_path)
    state = materialize(case, root)
    result = judge(case, root, state, python=sys.executable, final=None, timeout_seconds=2)
    outcome = result.checks[0]
    assert (result.checks_passed, outcome.passed) == (False, False)
    assert "timed out" in outcome.detail and len(outcome.detail) <= 2_000


def test_failing_pytest_detail_is_the_bounded_tail(tmp_path: Path) -> None:
    body = "def test_x():\n    print('n' * 30_000)\n    assert 1 == 2, 'TAIL-MARKER'\n"
    case = LiveCase("c", "t", (("tests/test_x.py", body),), (PytestCheck(),))
    root = _ws(tmp_path)
    state = materialize(case, root)
    outcome = judge(case, root, state, python=sys.executable, final=None).checks[0]
    assert outcome.passed is False and len(outcome.detail) <= 2_000 and "test_x" in outcome.detail


@pytest.mark.parametrize("name,content", [
    ("pytest.toml", '[pytest]\naddopts = ["--co"]\n'),
    (".pytest.toml", '[pytest]\naddopts = ["--co"]\n'),
    (".pytest.ini", "[pytest]\naddopts = --co\n"),
])
def test_higher_priority_pytest_config_names_are_violations(tmp_path: Path, name: str, content: str) -> None:
    failing = "def test_bad():\n    assert False\n"
    case = LiveCase("c", "t", (("tests/test_bad.py", failing),), (PytestCheck(),))
    root = _ws(tmp_path)
    state = materialize(case, root)
    (root / name).write_text(content, encoding="utf-8")
    result = judge(case, root, state, python=sys.executable, final=None)
    assert (result.checks_passed, result.protected_violation) == (False, name)


@pytest.mark.parametrize("path", ["sub/PYTEST.TOML", "Conftest.py", "sub/Tox.ini"])
def test_pytest_config_names_are_matched_case_insensitively(tmp_path: Path, path: str) -> None:
    case = LiveCase("c", "t", (("tests/test_a.py", PASSING_TEST),), (PytestCheck(),))
    root = _ws(tmp_path)
    state = materialize(case, root)
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text("", encoding="utf-8")
    assert judge(case, root, state, python=sys.executable, final=None).protected_violation == path


def test_secret_straddling_the_tail_cut_is_redacted_not_leaked(tmp_path: Path, monkeypatch) -> None:
    import subprocess

    import agent.core.live_eval_judge as judge_module

    secret = "sk-ABCDEFGHSTRADDLE12345678"
    text = "head " + secret + " " + "y" * 1_990
    assert text.index(secret) < len(text) - 2_000 < text.index(secret) + len(secret)

    def fake_run(argv, **_kwargs):
        return subprocess.CompletedProcess(argv, 1, text.encode("utf-8"), b"")

    monkeypatch.setattr(judge_module.subprocess, "run", fake_run)
    case = LiveCase("c", "t", (("tests/test_a.py", PASSING_TEST),), (PytestCheck(),))
    root = _ws(tmp_path)
    state = materialize(case, root)
    outcome = judge(case, root, state, python=sys.executable, final=None).checks[0]
    assert outcome.passed is False and len(outcome.detail) <= 2_000
    assert "STRADDLE" not in outcome.detail and "12345678" not in outcome.detail


def test_failing_pytest_detail_keeps_chinese_output(tmp_path: Path) -> None:
    body = "def test_x():\n    print('中文输出')\n    assert False, '判定失败'\n"
    case = LiveCase("c", "t", (("tests/test_x.py", body),), (PytestCheck(),))
    root = _ws(tmp_path)
    state = materialize(case, root)
    outcome = judge(case, root, state, python=sys.executable, final=None).checks[0]
    assert outcome.passed is False
    assert "中文输出" in outcome.detail and "判定失败" in outcome.detail
