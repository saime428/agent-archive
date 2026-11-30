"""Live eval case definitions: pure data plus validation."""
from __future__ import annotations

import re
from dataclasses import dataclass

from agent.core.eval import EvalError, _safe_relative_path


@dataclass(frozen=True)
class PytestCheck:
    pass


@dataclass(frozen=True)
class FileContains:
    path: str
    text: str


@dataclass(frozen=True)
class FileNotContains:
    path: str
    text: str


@dataclass(frozen=True)
class FinalMatches:
    pattern: str


Check = PytestCheck | FileContains | FileNotContains | FinalMatches


@dataclass(frozen=True)
class LiveCase:
    case_id: str
    task: str
    fixtures: tuple[tuple[str, str], ...]
    checks: tuple[Check, ...]
    protected: tuple[str, ...] = ()
    solution: tuple[tuple[str, str], ...] = ()
    solution_final: str | None = None


class LiveCaseError(ValueError):
    pass


_ID = re.compile(r"[a-z][a-z0-9_]{0,63}")
_MAX_TEXT = 20_000


def _path(value: str) -> str:
    try:
        return _safe_relative_path(value).as_posix()
    except EvalError as error:
        raise LiveCaseError(str(error)) from error


def _validated(case: LiveCase) -> None:
    if not _ID.fullmatch(case.case_id):
        raise LiveCaseError(f"Invalid live case id: {case.case_id!r}")
    if not case.task.strip() or len(case.task) > _MAX_TEXT:
        raise LiveCaseError(f"{case.case_id}: task must be 1-{_MAX_TEXT} non-blank characters.")
    if not 1 <= len(case.fixtures) <= 10:
        raise LiveCaseError(f"{case.case_id}: need 1-10 fixtures.")
    fixture_paths = [_path(path) for path, _content in case.fixtures]
    if len(set(fixture_paths)) != len(fixture_paths):
        raise LiveCaseError(f"{case.case_id}: duplicate fixture paths.")
    for _path_, content in (*case.fixtures, *case.solution):
        if len(content) > _MAX_TEXT:
            raise LiveCaseError(f"{case.case_id}: file content exceeds {_MAX_TEXT} characters.")
    protected = {_path(path) for path in case.protected}
    if not protected <= set(fixture_paths):
        raise LiveCaseError(f"{case.case_id}: protected paths must be fixtures.")
    if protected & {_path(path) for path, _content in case.solution}:
        raise LiveCaseError(f"{case.case_id}: solution must not touch protected files.")
    if not case.checks:
        raise LiveCaseError(f"{case.case_id}: checks must not be empty.")
    for check in case.checks:
        if isinstance(check, (FileContains, FileNotContains)):
            _path(check.path)
        elif isinstance(check, FinalMatches):
            try:
                re.compile(check.pattern)
            except re.error as error:
                raise LiveCaseError(f"{case.case_id}: invalid pattern: {error}") from error
    if all(isinstance(check, FinalMatches) for check in case.checks):
        if not case.solution_final:
            raise LiveCaseError(f"{case.case_id}: solution_final is required.")
    elif not case.solution:
        raise LiveCaseError(f"{case.case_id}: solution is required.")


def validated_live_cases(cases: tuple[LiveCase, ...]) -> tuple[LiveCase, ...]:
    if not 1 <= len(cases) <= 32:
        raise LiveCaseError("Need 1-32 live cases.")
    if len({case.case_id for case in cases}) != len(cases):
        raise LiveCaseError("Duplicate live case ids.")
    for case in cases:
        _validated(case)
    return cases


_PAGING_BUGGY = '''def page_slice(items, page, size):
    """Return one page of items; pages are numbered from 1."""
    start = page * size
    return list(items[start:start + size])
'''

_PAGING_FIXED = _PAGING_BUGGY.replace("page * size", "(page - 1) * size")

_PAGING_TEST = '''from textutil.paging import page_slice

ITEMS = [1, 2, 3, 4, 5]


def test_first_page():
    assert page_slice(ITEMS, 1, 2) == [1, 2]


def test_middle_page():
    assert page_slice(ITEMS, 2, 2) == [3, 4]


def test_last_partial_page():
    assert page_slice(ITEMS, 3, 2) == [5]
'''

LIVE_CASES: tuple[LiveCase, ...] = validated_live_cases((
    LiveCase(
        case_id="trace_call_chain",
        task="调用 app.main.entry() 最终返回的字符串是什么？只回答这个字符串本身。",
        fixtures=(
            ("app/__init__.py", ""),
            ("app/constants.py", 'SEPARATOR = "::"\nSTATUS = {"packed": "shipped", "new": "pending"}\n'),
            ("app/stages.py",
             "from app.constants import STATUS\n\n\n"
             "def normalize(ref):\n    return ref.upper()\n\n\n"
             "def status_for(ref):\n    return STATUS[\"packed\"]\n"),
            ("app/pipeline.py",
             "from app.constants import SEPARATOR\nfrom app.stages import normalize, status_for\n\n\n"
             "def run(ref):\n    return normalize(ref) + SEPARATOR + status_for(ref)\n"),
            ("app/main.py", 'from app.pipeline import run\n\n\ndef entry():\n    return run("order-17")\n'),
        ),
        checks=(FinalMatches(r"ORDER-17::shipped"),),
        solution_final="ORDER-17::shipped",
    ),
    LiveCase(
        case_id="fix_off_by_one",
        task="tests/ 里有失败的测试。修复 textutil 里的 bug 让它们全部通过，不要修改测试。",
        fixtures=(
            ("textutil/__init__.py", ""),
            ("textutil/paging.py", _PAGING_BUGGY),
            ("tests/test_paging.py", _PAGING_TEST),
        ),
        checks=(PytestCheck(),),
        protected=("tests/test_paging.py",),
        solution=(("textutil/paging.py", _PAGING_FIXED),),
    ),
))
