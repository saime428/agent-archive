from __future__ import annotations

import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from agent.core.live_eval_cases import (
    LIVE_CASES, FileContains, FinalMatches, LiveCase, LiveCaseError, validated_live_cases,
)
from agent.core.live_eval_judge import apply_files, judge, materialize

BASE = LiveCase(case_id="ok", task="do it", fixtures=(("a.txt", "x\n"),),
                checks=(FileContains("a.txt", "y"),), solution=(("a.txt", "y\n"),))


def test_builtin_cases_are_valid_and_unique() -> None:
    assert validated_live_cases(LIVE_CASES) == LIVE_CASES
    assert len({case.case_id for case in LIVE_CASES}) == len(LIVE_CASES)


@pytest.mark.parametrize("bad", [
    replace(BASE, case_id="Bad-Id"),
    replace(BASE, task="  "),
    replace(BASE, checks=()),
    replace(BASE, fixtures=(("../a.txt", "x"),)),
    replace(BASE, fixtures=(("a.txt", "x" * 20_001),)),
    replace(BASE, fixtures=tuple((f"f{i}.txt", "x") for i in range(11))),
    replace(BASE, protected=("missing.txt",)),
    replace(BASE, protected=("a.txt",)),                       # solution 不得改受保护文件
    replace(BASE, checks=(FinalMatches("("),)),                # 正则不合法
    replace(BASE, checks=(FinalMatches("x"),), solution=()),   # 只有 FinalMatches 时必须给 solution_final
])
def test_invalid_case_definitions_are_rejected(bad: LiveCase) -> None:
    with pytest.raises(LiveCaseError):
        validated_live_cases((bad,))


def test_duplicate_ids_are_rejected() -> None:
    with pytest.raises(LiveCaseError):
        validated_live_cases((BASE, BASE))


@pytest.mark.parametrize("case", LIVE_CASES, ids=lambda case: case.case_id)
def test_case_fails_pristine_and_passes_with_solution(case: LiveCase, tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    state = materialize(case, root)
    pristine = judge(case, root, state, python=sys.executable, final=None)
    assert pristine.protected_violation is None
    assert pristine.checks_passed is False
    apply_files(root, case.solution)
    solved = judge(case, root, state, python=sys.executable, final=case.solution_final)
    assert solved.protected_violation is None
    assert solved.checks_passed is True, solved.checks


def test_trace_call_chain_answer_is_what_the_fixture_computes(tmp_path: Path) -> None:
    case = next(case for case in LIVE_CASES if case.case_id == "trace_call_chain")
    root = tmp_path / "ws"
    root.mkdir()
    materialize(case, root)
    out = subprocess.run([sys.executable, "-c", "from app.main import entry; print(entry())"],
                         cwd=root, capture_output=True, text=True, timeout=30)
    assert out.stdout.strip() == case.solution_final
    assert all(case.solution_final not in content for _path, content in case.fixtures)


def test_noisy_case_hides_the_failure_behind_the_first_20000_chars(tmp_path: Path) -> None:
    case = next(case for case in LIVE_CASES if case.case_id == "fix_behind_noisy_output")
    root = tmp_path / "ws"
    root.mkdir()
    materialize(case, root)
    out = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
                         cwd=root, capture_output=True, text=True, timeout=60)
    assert out.returncode != 0
    head = out.stdout[:20_000]
    assert "test_balance" not in head and "assert" not in head
    assert "test_balance" in out.stdout[20_000:]


def test_rename_case_rejects_an_alias_for_the_old_name(tmp_path: Path) -> None:
    case = next(case for case in LIVE_CASES if case.case_id == "rename_across_files")
    root = tmp_path / "ws"
    root.mkdir()
    state = materialize(case, root)
    apply_files(root, case.solution)
    totals = root / "billing" / "totals.py"
    totals.write_text(totals.read_text(encoding="utf-8") + "\ncalc = compute_total\n", encoding="utf-8")
    result = judge(case, root, state, python=sys.executable, final=None)
    assert result.protected_violation is None
    assert result.checks_passed is False
    assert [outcome.name for outcome in result.checks if not outcome.passed] == ["file_not_contains:billing/totals.py"]


def test_three_bugs_case_hides_each_defect_one_import_away() -> None:
    case = next(case for case in LIVE_CASES if case.case_id == "three_independent_bugs")
    files = dict(case.fixtures)
    assert len(files) == 10
    assert {path for path, _content in case.solution} == {"inv/rates.py", "inv/thresholds.py", "inv/formats.py"}
    for test_path, module in (("tests/test_pricing.py", "pricing"), ("tests/test_stock.py", "stock"), ("tests/test_labels.py", "labels")):
        for helper in ("rates", "thresholds", "formats"):
            assert helper not in files[test_path]
        assert f"inv.{module}" in files[test_path] or f"from inv import {module}" in files[test_path]
    assert "rates" in files["inv/pricing.py"] and "thresholds" in files["inv/stock.py"] and "formats" in files["inv/labels.py"]


def test_three_bugs_case_fails_in_every_test_file_when_pristine(tmp_path: Path) -> None:
    case = next(case for case in LIVE_CASES if case.case_id == "three_independent_bugs")
    root = tmp_path / "ws"
    root.mkdir()
    materialize(case, root)
    out = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
                         cwd=root, capture_output=True, text=True, timeout=60)
    for name in ("test_pricing.py", "test_stock.py", "test_labels.py"):
        assert f"FAILED tests/{name}" in out.stdout


def test_three_bugs_case_rejects_fixes_that_bypass_the_helpers(tmp_path: Path) -> None:
    case = next(case for case in LIVE_CASES if case.case_id == "three_independent_bugs")
    root = tmp_path / "ws"
    root.mkdir()
    state = materialize(case, root)
    pricing = root / "inv" / "pricing.py"
    stock = root / "inv" / "stock.py"
    text = pricing.read_text(encoding="utf-8")
    assert "as_fraction(percent)" in text
    pricing.write_text(text.replace("as_fraction(percent)", "(percent / 100)"), encoding="utf-8")
    text = stock.read_text(encoding="utf-8")
    assert "at_or_below(" in text
    start = text.index("at_or_below(")
    end = text.index(")", start) + 1
    first, second = (part.strip() for part in text[start + len("at_or_below("):end - 1].split(","))
    stock.write_text(text[:start] + f"({first} <= {second})" + text[end:], encoding="utf-8")
    result = judge(case, root, state, python=sys.executable, final=None)
    assert result.protected_violation is None
    failed = [outcome.name for outcome in result.checks if not outcome.passed]
    assert "file_contains:inv/pricing.py" in failed and "file_contains:inv/stock.py" in failed
    assert result.checks_passed is False


EXPECTED_IDS = (
    "trace_call_chain", "fix_off_by_one", "fix_behind_noisy_output", "implement_from_spec",
    "rename_across_files", "locate_hidden_bug", "extract_shared_helper", "three_independent_bugs",
    "add_cli_flag", "sync_docs_after_change",
)


def test_first_release_ships_exactly_the_ten_cases_in_spec_order() -> None:
    assert tuple(case.case_id for case in LIVE_CASES) == EXPECTED_IDS


def test_extract_helper_case_requires_each_module_to_call_the_shared_function(tmp_path: Path) -> None:
    case = next(case for case in LIVE_CASES if case.case_id == "extract_shared_helper")
    root = tmp_path / "ws"
    root.mkdir()
    state = materialize(case, root)
    apply_files(root, case.solution)
    email = root / "notify" / "email.py"
    text = email.read_text(encoding="utf-8")
    assert "normalize_recipient(" in text
    inlined = text.replace("normalize_recipient(", "_inline_normalize(") + (
        "\n\nimport re\n\n\ndef _inline_normalize(value):\n"
        "    cleaned = re.sub(r'\\s+', ' ', value.strip().lower())\n"
        "    if not cleaned:\n        raise ValueError('empty recipient')\n    return cleaned\n"
    )
    email.write_text(inlined, encoding="utf-8")
    result = judge(case, root, state, python=sys.executable, final=None)
    assert result.protected_violation is None
    assert "file_contains:notify/email.py" in [outcome.name for outcome in result.checks if not outcome.passed]
    assert result.checks_passed is False


def test_sync_docs_case_rejects_a_leftover_example_with_the_old_default(tmp_path: Path) -> None:
    case = next(case for case in LIVE_CASES if case.case_id == "sync_docs_after_change")
    root = tmp_path / "ws"
    root.mkdir()
    state = materialize(case, root)
    apply_files(root, case.solution)
    readme = root / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8") + "\n```python\ncache = Cache(ttl=60)\n```\n", encoding="utf-8")
    result = judge(case, root, state, python=sys.executable, final=None)
    assert result.protected_violation is None
    assert "file_not_contains:README.md" in [outcome.name for outcome in result.checks if not outcome.passed]
    assert result.checks_passed is False


def test_sync_docs_readme_presents_its_example_as_the_default_value() -> None:
    case = next(case for case in LIVE_CASES if case.case_id == "sync_docs_after_change")
    readme = dict(case.fixtures)["README.md"]
    assert "60 秒" in readme and "Cache(ttl=60)" in readme
    assert "覆盖" not in readme
    assert "等价于" in readme


def _case(case_id: str) -> LiveCase:
    return next(case for case in LIVE_CASES if case.case_id == case_id)


@pytest.mark.parametrize("body", [
    'import re\n\n\ndef slugify(text, max_len=40):\n'
    '    slug = re.sub(r"\\W+", "-", text.lower()).strip("-")\n'
    '    return slug[:max_len].rstrip("-") or "n-a"\n',
    'def slugify(text, max_len=40):\n'
    '    chars = [c if c.isalnum() else "-" for c in text.lower()]\n'
    '    slug = "-".join(part for part in "".join(chars).split("-") if part)\n'
    '    return slug[:max_len].rstrip("-") or "n-a"\n',
], ids=["W-plus", "isalnum"])
def test_slug_case_rejects_unicode_aware_word_matching(tmp_path: Path, body: str) -> None:
    case = _case("implement_from_spec")
    root = tmp_path / "ws"
    root.mkdir()
    state = materialize(case, root)
    apply_files(root, (("slugs/core.py", body),))
    result = judge(case, root, state, python=sys.executable, final=None)
    assert result.protected_violation is None
    assert result.checks_passed is False
    apply_files(root, case.solution)
    assert judge(case, root, state, python=sys.executable, final=None).checks_passed is True


def test_hidden_bug_test_file_does_not_point_at_settings() -> None:
    case = _case("locate_hidden_bug")
    assert "settings" not in dict(case.fixtures)["tests/test_app.py"]
    assert "def test_custom_timeout" in dict(case.fixtures)["tests/test_app.py"]
    assert "svc/app.py" not in case.protected


def test_sync_docs_case_allows_a_migration_note_but_not_the_old_default_sentence(tmp_path: Path) -> None:
    case = _case("sync_docs_after_change")
    root = tmp_path / "ws"
    root.mkdir()
    state = materialize(case, root)
    apply_files(root, case.solution)
    readme = root / "README.md"
    fixed = readme.read_text(encoding="utf-8")
    readme.write_text(fixed + "\n原来是 60 秒，升级后请检查依赖旧默认值的代码。\n", encoding="utf-8")
    assert judge(case, root, state, python=sys.executable, final=None).checks_passed is True
    readme.write_text(fixed + "\n默认 TTL 是 60 秒\n", encoding="utf-8")
    result = judge(case, root, state, python=sys.executable, final=None)
    assert "file_not_contains:README.md" in [outcome.name for outcome in result.checks if not outcome.passed]
    assert result.checks_passed is False
