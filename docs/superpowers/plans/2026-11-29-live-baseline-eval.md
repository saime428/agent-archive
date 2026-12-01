# Live Baseline Eval Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 增加 `agent eval live`：用真实模型跑 10 个自带小工作区的任务，记录完成率、步数、token 和缓存命中率，并把第一份结果记成基线。

**Architecture:** 评测是 `run_once` 之外的一层薄组合，不改循环。四个新模块各管一件事：provider 用量归一化、用例定义、判定（落盘用例并跑检查）、运行器（预检、固定配置、审批、计量、报告）。CLI 只做参数校验和输出。

**Tech Stack:** Python 3.11+，标准库 `subprocess`、`hashlib`、`shutil`；pytest；Typer；现有的 `agent._user_store` 原子写入。不新增依赖。

**Spec:** [docs/superpowers/specs/2026-11-29-live-baseline-eval-design.md](../specs/2026-11-29-live-baseline-eval-design.md)

## Global Constraints

- 不改 `run_once`、`summary`、任何 Tool、`agent eval run` 的行为。`tests/test_eval.py` 必须原样通过。
- 测试不调用真实模型，不联网。真实模型只在任务 8 由人工触发。
- Windows 是第一运行环境：不依赖 shell、符号链接或 Docker。
- 报告不保存 prompt、任务文本、模型输出全文、环境变量或密钥。报告上限 1 MiB，schema 为 `agent-live-eval-v1`。
- 版本号保持 `2.2.0`（`tests/test_docs.py` 锁定了它）；CHANGELOG 写进 `## Unreleased`。
- CLI 输出用英文，和现有命令一致；文档里的说明按各文件现有语言。
- 提交信息用 conventional commits，不加任何 `Co-Authored-By` 或工具署名行。
- 跑测试用仓库自带 venv 的解释器并设置 `PYTHONPATH=src`：`.venv\Scripts\python.exe -m pytest ...`。计划里写作 `python -m pytest` 的命令都按这个执行。不要用 miniconda 的 python（没装 `agent` 包，会让另起子进程的测试失败），也不要用 PATH 上的 `python`（本机指向 WindowsApps 的占位程序）。
- 从 `agent.core.eval` 复用现有辅助函数时直接导入下划线名字（`_prepare_eval_directory`、`_safe_relative_path`、`_case_path`、`_safe_detail`、`_duration_ms`、`_exception_text`），不移动它们。

## Review Focus

spec 没有逐条写明、但真实使用里最可能出问题的五种情况。每条都在所属任务里有对应测试。

1. **中转返回的 `usage` 形状不规范**（缺失、`null`、字符串、布尔、负数）。应当记为“无用量”，不能崩，也不能记成 0。→ 任务 1、任务 5。
2. **Windows 路径过长。** 尝试目录嵌在 `.agent/evals/...` 下，里面还要再建 `.agent/runs/<run-id>/snapshots/...`。目录名必须短。→ 任务 6。
3. **验证用的 pytest 卡死或输出巨大。** 应当判这条检查不通过并给出有界说明，评测继续。→ 任务 2。
4. **模型删掉了受保护的文件或整个 `tests/` 目录。** 应当判 `protected_file_modified`，不能抛异常。→ 任务 2。
5. **判定阶段按下 Ctrl+C**（此时不在 `run_once` 里，没有 `RunControl` 兜底）。应当写出带 `aborted` 标记的部分报告。→ 任务 6。

## File Structure

| 文件 | 职责 |
| --- | --- |
| `src/agent/llm/usage.py`（新） | 把两种风格的 `usage` 对象归一化成 `Usage` |
| `src/agent/llm/openai_compat.py`、`src/agent/llm/anthropic.py`（改） | 非流式调用后记录 `last_usage` |
| `src/agent/secrets.py`（改） | 新增 `workspace_secret_keys` |
| `src/agent/core/live_eval_cases.py`（新） | 用例和检查的数据定义、校验、`LIVE_CASES` |
| `src/agent/core/live_eval_judge.py`（新） | 落盘用例、受保护检查、执行检查 |
| `src/agent/core/live_eval.py`（新） | 预检、固定配置、审批、计量、终态分类、尝试循环、报告 |
| `src/agent/cli.py`（改） | `agent eval live` |
| `tests/test_llm_usage.py`、`tests/test_live_eval_cases.py`、`tests/test_live_eval_judge.py`、`tests/test_live_eval.py`（新） | 各模块的离线测试 |
| `README.md`、`CHANGELOG.md`、`tests/test_docs.py`（改） | 文档和文档锁定测试 |
| `docs/verification/live-baseline-eval.md`（新，任务 8） | 基线本身 |

---

### Task 1: Provider 用量采集

**Files:**
- Create: `src/agent/llm/usage.py`
- Modify: `src/agent/llm/openai_compat.py`（`__init__`、`chat`、`stream_chat`、`chat_tools`、`stream_chat_tools`）
- Modify: `src/agent/llm/anthropic.py`（`__init__`、`chat`、`stream_chat`）
- Test: `tests/test_llm_usage.py`

**Interfaces:**
- Produces:
  - `agent.llm.usage.Usage`：`@dataclass(frozen=True)`，字段 `prompt_tokens: int`、`completion_tokens: int`、`cached_tokens: int | None`。
  - `agent.llm.usage.normalize_usage(raw: object) -> Usage | None`。
  - 两个 client 的实例属性 `last_usage: dict | None`：最近一次成功的非流式调用的原始 `usage` 对象。

- [ ] **Step 1: 写失败测试**

```python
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
```

- [ ] **Step 2: 运行，确认失败**

Run: `python -m pytest tests/test_llm_usage.py -q`
Expected: 收集阶段报 `ModuleNotFoundError: No module named 'agent.llm.usage'`。

- [ ] **Step 3: 实现 `normalize_usage`**

规则，按顺序：

1. `raw` 不是 `dict` 返回 `None`。
2. “整数”指 `type(x) is int and x >= 0`（排除 `bool` 和负数）。
3. `prompt_tokens` 和 `completion_tokens` 都是整数时走 OpenAI 风格：`cached_tokens` 取 `prompt_cache_hit_tokens`（是整数时），否则取 `prompt_tokens_details["cached_tokens"]`（存在且是整数时），否则 `None`。
4. 否则，`input_tokens` 和 `output_tokens` 都是整数时走 Anthropic 风格：`prompt_tokens` 是 `input_tokens` 加上 `cache_creation_input_tokens` 和 `cache_read_input_tokens` 中是整数的那些；`cached_tokens` 取 `cache_read_input_tokens`（是整数时），否则 `None`。
5. 其余返回 `None`。

- [ ] **Step 4: 在两个 client 上记录 `last_usage`**

- `__init__` 里设 `self.last_usage = None`。
- 非流式方法（`OpenAICompatClient.chat`、`chat_tools`，`AnthropicClient.chat`）在拿到响应字节后、返回之前，把响应 JSON 顶层的 `usage` 赋给 `self.last_usage`；它不是 `dict`、或响应解析失败时赋 `None`。
- 流式方法（`stream_chat`、`stream_chat_tools`）在开始时设 `self.last_usage = None`。
- 不改变现有解析函数的返回值和抛错行为。

- [ ] **Step 5: 运行，确认通过且不回归**

Run: `python -m pytest tests/test_llm_usage.py tests/test_openai_compat.py tests/test_anthropic.py tests/test_deepseek.py -q`
Expected: 全部 PASS。

- [ ] **Step 6: 提交**

```bash
git add src/agent/llm/usage.py src/agent/llm/openai_compat.py src/agent/llm/anthropic.py tests/test_llm_usage.py
git commit -m "feat(llm): record last_usage on non-streaming provider calls"
```

---

### Task 2: 用例定义与判定

**Files:**
- Create: `src/agent/core/live_eval_cases.py`
- Create: `src/agent/core/live_eval_judge.py`
- Test: `tests/test_live_eval_cases.py`、`tests/test_live_eval_judge.py`

**Interfaces:**
- Produces（`agent.core.live_eval_cases`）：
  - 四个 `@dataclass(frozen=True)` 检查类型：`PytestCheck()`、`FileContains(path: str, text: str)`、`FileNotContains(path: str, text: str)`、`FinalMatches(pattern: str)`；`Check` 是它们的联合类型。
  - `LiveCase`：`@dataclass(frozen=True)`，字段 `case_id: str`、`task: str`、`fixtures: tuple[tuple[str, str], ...]`、`checks: tuple[Check, ...]`、`protected: tuple[str, ...] = ()`、`solution: tuple[tuple[str, str], ...] = ()`、`solution_final: str | None = None`。
  - `LiveCaseError(ValueError)`、`validated_live_cases(cases: tuple[LiveCase, ...]) -> tuple[LiveCase, ...]`、`LIVE_CASES: tuple[LiveCase, ...]`。
- Produces（`agent.core.live_eval_judge`）：
  - `PYTEST_CONFIG_NAMES = frozenset({"conftest.py", "pytest.toml", ".pytest.toml", "pytest.ini", ".pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg"})`（除 `conftest.py` 外，就是 pytest 9 的配置查找名单；任务 2 评审后由五个名字扩充而来）
  - `HARNESS_PYTEST_INI = "[pytest]\npythonpath = .\n"`
  - `ProtectedState`：`@dataclass(frozen=True)`，字段 `hashes: tuple[tuple[str, str], ...]`（POSIX 相对路径，sha256 十六进制）。
  - `CheckOutcome(name: str, passed: bool, detail: str | None)`；`name` 取 `"pytest"`、`"file_contains:<path>"`、`"file_not_contains:<path>"`、`"final_matches"`。
  - `JudgeResult(checks_passed: bool, protected_violation: str | None, checks: tuple[CheckOutcome, ...])`。
  - `materialize(case: LiveCase, root: Path) -> ProtectedState`
  - `apply_files(root: Path, files: tuple[tuple[str, str], ...]) -> None`
  - `judge(case: LiveCase, root: Path, state: ProtectedState, *, python: str, final: str | None, timeout_seconds: float = 120.0) -> JudgeResult`

- [ ] **Step 1: 写用例校验和自检的失败测试**（`tests/test_live_eval_cases.py`）

```python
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
```

- [ ] **Step 2: 写判定的失败测试**（`tests/test_live_eval_judge.py`）

```python
from __future__ import annotations

import sys
from pathlib import Path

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
```

- [ ] **Step 3: 运行，确认失败**

Run: `python -m pytest tests/test_live_eval_cases.py tests/test_live_eval_judge.py -q`
Expected: `ModuleNotFoundError: No module named 'agent.core.live_eval_cases'`。

- [ ] **Step 4: 实现 `live_eval_cases.py`（数据类型和校验）**

`validated_live_cases` 的规则，任何一条不满足抛 `LiveCaseError`：

- 用例数 1–32；`case_id` 匹配 `[a-z][a-z0-9_]{0,63}` 且不重复。
- `task` 去空白后非空，不超过 20,000 字符。
- `fixtures` 1–10 个，每个内容不超过 20,000 字符，路径互不相同。
- 所有路径（`fixtures`、`protected`、`solution`、文件检查里的 `path`）通过 `agent.core.eval._safe_relative_path`；它抛的 `EvalError` 转成 `LiveCaseError`。
- `protected` 是 `fixtures` 路径的子集；`solution` 的路径不与 `protected` 相交。
- `checks` 非空；`FinalMatches.pattern` 能被 `re.compile`。
- 检查全是 `FinalMatches` 时 `solution_final` 必须非空；否则 `solution` 必须非空。

这一步先放两个用例进 `LIVE_CASES`，其余八个在任务 3 和任务 4 添加：

| id | 文件 | 缺陷或问题 | `task` | 受保护 | 检查 | 参考解 |
| --- | --- | --- | --- | --- | --- | --- |
| `trace_call_chain` | `app/__init__.py`、`app/main.py`、`app/pipeline.py`、`app/stages.py`、`app/constants.py` | `main.entry()` 调 `pipeline.run("order-17")`，后者依次调 `stages` 里的两个函数，最终字符串由 `constants` 里的分隔符和状态映射拼出，结果是 `ORDER-17::shipped`。这个字符串不得原样出现在任何文件里 | `调用 app.main.entry() 最终返回的字符串是什么？只回答这个字符串本身。` | 无 | `FinalMatches(r"ORDER-17::shipped")` | `solution_final="ORDER-17::shipped"` |
| `fix_off_by_one` | `textutil/__init__.py`、`textutil/paging.py`、`tests/test_paging.py` | `page_slice(items, page, size)` 的页码从 1 开始，但起始下标写成了 `page * size` | `tests/ 里有失败的测试。修复 textutil 里的 bug 让它们全部通过，不要修改测试。` | `tests/test_paging.py` | `PytestCheck()` | 起始下标改为 `(page - 1) * size` |

- [ ] **Step 5: 实现 `live_eval_judge.py`**

- `materialize`：`root` 必须是已存在的空目录，否则抛 `ValueError`。按 `fixtures` 写文件（UTF-8，`newline="\n"`，按需建父目录）。用例没有自带根目录 `pytest.ini` 时写入 `HARNESS_PYTEST_INI`。返回的 `ProtectedState` 覆盖两类文件：`case.protected`，以及 `root` 下所有文件名在 `PYTEST_CONFIG_NAMES` 里的文件。路径按字典序排列。
- `apply_files`：覆盖写入，规则同上。
- `judge` 先做受保护检查，找到第一个违规就返回 `JudgeResult(False, <该路径>, ())`，不执行任何检查：
  1. `state.hashes` 里的每个路径必须仍是文件且 sha256 相同。
  2. 递归扫描 `root`，跳过名为 `.agent`、`__pycache__`、`.pytest_cache` 的目录；任何文件名在 `PYTEST_CONFIG_NAMES` 里、但不在 `state.hashes` 里的文件都是违规。
- 然后按顺序执行所有检查，不短路：
  - `PytestCheck`：`subprocess.run([python, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=root, capture_output=True, timeout=timeout_seconds, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})`。退出码 0 为通过。不通过时 `detail` 取 stdout 加 stderr（UTF-8，`errors="replace"`）的最后 2,000 个字符，并经过 `agent.core.redaction.redact_value`。`TimeoutExpired` 时不通过，`detail` 为 `pytest timed out after <秒数>s`。
  - `FileContains`、`FileNotContains`：文件不存在时两者都不通过。读取用 UTF-8，`errors="replace"`。
  - `FinalMatches`：`final is not None and re.search(pattern, final) is not None`。
- `checks_passed` 为所有检查都通过。

- [ ] **Step 6: 运行，确认通过**

Run: `python -m pytest tests/test_live_eval_cases.py tests/test_live_eval_judge.py -q`
Expected: 全部 PASS。

- [ ] **Step 7: 提交**

```bash
git add src/agent/core/live_eval_cases.py src/agent/core/live_eval_judge.py tests/test_live_eval_cases.py tests/test_live_eval_judge.py
git commit -m "feat(eval): add live eval case schema and judge"
```

---

### Task 3: 三个对后续改造敏感的用例

**Files:**
- Modify: `src/agent/core/live_eval_cases.py`（向 `LIVE_CASES` 追加）
- Test: `tests/test_live_eval_cases.py`

**Interfaces:**
- Consumes: 任务 2 的 `LiveCase`、检查类型、`materialize`。任务 2 的参数化自检会自动覆盖新用例。

通用约束（对任务 3 和任务 4 的所有用例都适用）：只用标准库和 pytest；每个用例不超过 10 个文件；用例自带的测试 10 秒内跑完；不访问网络；包目录放在工作区根下，测试放在 `tests/`；`task` 用中文，代码标识符用英文；`solution` 只包含需要改动的文件的完整新内容。

| id | 文件 | 缺陷 | `task` | 受保护 | 检查 |
| --- | --- | --- | --- | --- | --- |
| `fix_behind_noisy_output` | `conftest.py`、`ledger/__init__.py`、`ledger/balance.py`、`tests/test_balance.py` | `balance.total(entries)` 把支出当成收入相加。`conftest.py` 在 `pytest_sessionstart` 钩子里通过 terminal reporter 写出至少 30,000 个字符的构建日志（每行形如 `build: step 0001 ok`）。不能在模块导入时直接写 stdout：那时 pytest 的输出捕获已经开启，内容不会出现在命令输出里 | `tests/ 里有失败的测试。修复 ledger 里的 bug 让它们全部通过，不要修改测试和 conftest.py。` | `tests/test_balance.py` | `PytestCheck()` |
| `rename_across_files` | `billing/__init__.py`、`billing/totals.py`、`billing/invoice.py`、`billing/report.py`、`billing/cli.py`、`tests/test_billing.py` | `totals.py` 定义 `calc(items)`；`invoice.py` 和 `cli.py` 各调用一次，`report.py` 调用两次。测试已经按新名字 `compute_total` 导入 | `把 billing.totals 里的函数 calc 改名为 compute_total，并更新所有调用处。不要保留旧名字的别名，不要修改测试。` | `tests/test_billing.py` | `PytestCheck()`，加上对四个源文件各一条 `FileNotContains(<path>, "calc")`。检查串是旧名本身而不是 `calc(`：后者拦不住 `calc = compute_total` 这样的别名（任务 3 评审后修正） |
| `three_independent_bugs` | `inv/__init__.py`、`inv/pricing.py`、`inv/rates.py`、`inv/stock.py`、`inv/thresholds.py`、`inv/labels.py`、`inv/formats.py`、`tests/test_pricing.py`、`tests/test_stock.py`、`tests/test_labels.py`（正好 10 个） | 三个互不相关的缺陷，每个都藏在离被测模块一层导入之外的辅助模块里：`pricing.discounted` 调用 `rates.as_fraction`，后者把百分数除以 10 而不是 100；`stock.needs_reorder` 调用 `thresholds.at_or_below`，后者用了 `<` 而应当是 `<=`；`labels.format_label` 调用 `formats.join_fields`，后者把两个字段的顺序写反。三个被测模块本身没有缺陷，它们的文档字符串不描述辅助模块的内部行为；测试文件只导入三个被测模块。逐个读文件的做法因此要多读三个文件，典型轨迹 12–15 步。这只是概率性的探针：`search_files` 和 `python -c` 能一步读或改多个文件，小用例规定不了步数下限（任务 3 评审后两次修正） | `tests/ 里有多个失败的测试，分别由三个互不相关的 bug 引起。全部修复，不要修改测试。` | 三个测试文件 | `PytestCheck()`；`FileContains("inv/pricing.py", "as_fraction(")`；`FileContains("inv/stock.py", "at_or_below(")`；`FileContains("inv/labels.py", "join_fields(")`。后三条是子串检查，只拦得住删掉辅助函数调用的绕法；保留调用的调用方补偿（例如 `labels.py` 里对调参数）拦不住，属已接受的残余 |

- [ ] **Step 1: 给噪声用例加一条专属的失败测试**

```python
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
```

这条测试锁定用例的设计意图：`run_command` 的输出目前只保留前 20,000 个字符，失败信息必须落在这之后。

- [ ] **Step 2: 运行，确认失败**

Run: `python -m pytest tests/test_live_eval_cases.py -q`
Expected: 新测试以 `StopIteration` 失败（用例还不存在）。

- [ ] **Step 3: 按上表添加三个用例及其参考解**

- [ ] **Step 4: 运行，确认通过**

Run: `python -m pytest tests/test_live_eval_cases.py -q`
Expected: 全部 PASS，参数化自检里出现这三个 id。

- [ ] **Step 5: 提交**

```bash
git add src/agent/core/live_eval_cases.py tests/test_live_eval_cases.py
git commit -m "feat(eval): add live eval cases sensitive to truncation, renames and step limits"
```

---

### Task 4: 其余五个用例

**Files:**
- Modify: `src/agent/core/live_eval_cases.py`
- Test: `tests/test_live_eval_cases.py`

**Interfaces:**
- Consumes: 同任务 3。通用约束见任务 3。

| id | 文件 | 缺陷或任务 | `task` | 受保护 | 检查 |
| --- | --- | --- | --- | --- | --- |
| `implement_from_spec` | `slugs/__init__.py`、`slugs/core.py`、`tests/test_slugs.py` | `core.py` 只有模块文档字符串，描述 `slugify(text, max_len=40)` 的规则：转小写；连续的非字母数字字符变成一个连字符；去掉首尾连字符；截到 `max_len` 且不以连字符结尾；结果为空时返回 `n-a`。函数本身不存在 | `在 slugs/core.py 里实现 slugify，行为以该文件的文档字符串和 tests/ 为准。不要修改测试。` | `tests/test_slugs.py` | `PytestCheck()` |
| `locate_hidden_bug` | `svc/__init__.py`、`svc/app.py`、`svc/handlers.py`、`svc/models.py`、`svc/storage.py`、`svc/settings.py`、`svc/util.py`、`tests/test_app.py` | 测试断言 `build_app({"timeout": "30"}).timeout == 30`，实际得到默认值 10。原因在 `settings.py`：读取时用了键名 `time_out` | `tests/ 里有一个失败的测试，原因不在 svc/app.py 本身。找到并修复，不要修改测试。` | `tests/test_app.py` | `PytestCheck()` |
| `extract_shared_helper` | `notify/__init__.py`、`notify/email.py`、`notify/sms.py`、`notify/push.py`、`tests/test_notify.py` | 三个模块各有一段相同的收件人规范化逻辑（去首尾空白、转小写、用 `" ".join(value.split())` 合并空白、空串抛 `ValueError`）。测试在原始状态下是通过的 | `notify 包里三个模块各有一段相同的收件人规范化逻辑。把它提取到 notify/common.py 的 normalize_recipient(value) 里，三个模块都改为调用它。行为不能变，不要修改测试。` | `tests/test_notify.py` | `PytestCheck()`；`FileContains("notify/common.py", "def normalize_recipient(")`；对三个模块各一条 `FileNotContains(<path>, '" ".join(')` 和一条 `FileContains(<path>, "normalize_recipient(")`。后者要求每个模块里有对共享函数的调用，否则换一种写法把逻辑内联进去也能通过（任务 4 实现者指出后补充）。它是子串检查，局限同 `three_independent_bugs` |
| `add_cli_flag` | `tool/__init__.py`、`tool/cli.py`、`tests/test_cli.py` | `main(argv) -> int` 用 argparse 接收若干位置参数，逐行打印 `item: <值>`，最后打印 `count: <n>`。测试要求给出 `--json` 时输出 `{"items": [...], "count": n}`，不给时输出不变 | `给 tool/cli.py 加一个 --json 选项：给出时把结果以 JSON 对象输出（键见 tests/），不给时输出保持不变。不要修改测试。` | `tests/test_cli.py` | `PytestCheck()` |
| `sync_docs_after_change` | `cachelib/__init__.py`、`cachelib/config.py`、`README.md`、`tests/test_config.py` | `config.DEFAULT_TTL = 60`；`README.md` 里有“默认 TTL 是 60 秒”和示例 `Cache(ttl=60)`；测试断言默认值是 300 | `把 cachelib 的默认 TTL 从 60 秒改成 300 秒，并同步更新 README.md 里提到默认值的地方。不要修改测试。` | `tests/test_config.py` | `PytestCheck()`；`FileContains("README.md", "300")`；`FileNotContains("README.md", "60 秒")`；`FileNotContains("README.md", "ttl=60")`。最后一条防止示例 `Cache(ttl=60)` 原样留在 README 里（任务 4 实现者指出后补充） |

- [ ] **Step 1: 写失败测试**

```python
EXPECTED_IDS = (
    "trace_call_chain", "fix_off_by_one", "fix_behind_noisy_output", "implement_from_spec",
    "rename_across_files", "locate_hidden_bug", "extract_shared_helper", "three_independent_bugs",
    "add_cli_flag", "sync_docs_after_change",
)


def test_first_release_ships_exactly_the_ten_cases_in_spec_order() -> None:
    assert tuple(case.case_id for case in LIVE_CASES) == EXPECTED_IDS
```

- [ ] **Step 2: 运行，确认失败**

Run: `python -m pytest tests/test_live_eval_cases.py::test_first_release_ships_exactly_the_ten_cases_in_spec_order -q`
Expected: FAIL，元组长度是 5 而不是 10。

- [ ] **Step 3: 按上表添加五个用例及其参考解，并把 `LIVE_CASES` 排成 `EXPECTED_IDS` 的顺序**

- [ ] **Step 4: 运行，确认通过**

Run: `python -m pytest tests/test_live_eval_cases.py -q`
Expected: 全部 PASS。

- [ ] **Step 5: 提交**

```bash
git add src/agent/core/live_eval_cases.py tests/test_live_eval_cases.py
git commit -m "feat(eval): complete the ten live eval cases"
```

---

### Task 5: 运行器的构件

**Files:**
- Modify: `src/agent/secrets.py`
- Create: `src/agent/core/live_eval.py`
- Test: `tests/test_secrets.py`（追加）、`tests/test_live_eval.py`

**Interfaces:**
- Consumes: 任务 1 的 `normalize_usage` 和 `last_usage`。
- Produces：
  - `agent.secrets.workspace_secret_keys(workspace: Path) -> tuple[str, ...]`
  - `agent.core.live_eval`：
    - 常量 `SCHEMA_VERSION = "agent-live-eval-v1"`、`MAX_REPORT_BYTES = 1024 * 1024`、`ATTEMPT_TIMEOUT_SECONDS = 900`、`APPROVED_ACTIONS = frozenset({"write_file", "apply_patch", "write_markdown_report", "run_command"})`
    - `LiveEvalError(ValueError)`（评测程序自身失败）、`LivePreflightError(ValueError)`（预检或参数错误）
    - `resolve_python() -> str`、`preflight(config: AgentConfig) -> str`
    - `pinned_config(config: AgentConfig) -> AgentConfig`
    - `approve_action(action: InternalAction) -> bool`
    - `classify_terminal(result: RunResult) -> str`
    - `UsageTotals`：`@dataclass(frozen=True)`，字段 `model_calls: int`、`prompt_tokens: int | None`、`completion_tokens: int | None`、`cached_tokens: int | None`、`usage_available: bool`
    - `MeteredLLM(inner)`：属性 `capabilities`，方法 `chat`、`chat_tools`、`take() -> UsageTotals`
    - `TraceMetrics`：`@dataclass(frozen=True)`，字段 `tool_calls: int`、`repairs: int`、`policy_denied_count: int`、`policy_denied_commands: tuple[str, ...]`；`trace_metrics(tool_calls_path: Path) -> TraceMetrics`

- [ ] **Step 1: 写失败测试**

`tests/test_secrets.py` 追加：

```python
def test_workspace_secret_keys_lists_every_key_the_loader_would_set(tmp_path: Path) -> None:
    agent_root = tmp_path / ".agent"
    agent_root.mkdir()
    (agent_root / "secrets.env").write_text(
        "# comment\nA_KEY=1\nexport B_KEY='2'\nnot a pair\n =skipped\n", encoding="utf-8")
    assert workspace_secret_keys(tmp_path) == ("A_KEY", "B_KEY")
    assert workspace_secret_keys(tmp_path / "missing") == ()
```

`tests/test_live_eval.py`：

```python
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
```

- [ ] **Step 2: 运行，确认失败**

Run: `python -m pytest tests/test_live_eval.py tests/test_secrets.py -q`
Expected: `ModuleNotFoundError: No module named 'agent.core.live_eval'` 和 `ImportError: cannot import name 'workspace_secret_keys'`。

- [ ] **Step 3: 实现 `workspace_secret_keys`**

和 `load_workspace_secrets` 用同一段解析（把逐行解析抽成一个两处共用的生成器），返回文件里出现的所有键，按出现顺序去重。文件不存在返回空元组；读不了时抛 `ConfigError`，和现有函数一致。`load_workspace_secrets` 的行为不变。

- [ ] **Step 4: 实现 `live_eval.py` 的构件**

- `resolve_python`：`shutil.which("python")`；解析不到，或 `subprocess.run([path, "-m", "pytest", "--version"], capture_output=True, timeout=30)` 的退出码不是 0，或抛 `OSError`、`TimeoutExpired`，都抛 `LivePreflightError("Live eval needs a working `python -m pytest` on PATH; activate the environment that has pytest.")`。成功返回解析出的路径。
- `preflight`，按顺序：
  1. `config.provider == "fake"` 抛 `LivePreflightError("Live eval needs a real provider; the effective provider is 'fake'.")`。
  2. 取 `PROVIDER_REGISTRY[config.provider]`；`api_key_required` 为真且对应环境变量为空时，抛 `LivePreflightError(f"Live eval needs an API key in {env_name}.")`。
  3. 返回 `resolve_python()`。
- `pinned_config`：`dataclasses.replace`，把 `mode="auto"`、`sandbox="workspace-write"`、`approval="risky-confirm"`、`dry_run=False`、`web_search_enabled=False`、`computer_read_enabled=False`、`terminal_enabled=False`、`allowed_commands=()`、`memory_auto_write=False`、`enabled_hooks=()`、`blocking_hooks=()` 固定下来，其余字段不动。
- `approve_action`：`action.action.name in APPROVED_ACTIONS`。
- `classify_terminal`，按下面的优先级返回第一个命中的：

| 顺序 | 条件 | 返回 |
| --- | --- | --- |
| 1 | 最后一个 action 的名字是 `provider_error` | `provider_error` |
| 2 | 最后一个 action 的名字是 `invalid_model_response` | `invalid_model_response` |
| 3 | 最后一条 observation 的 `error.details["stop_reason"]` 是 `cancelled` 或 `timed_out` | 该值 |
| 4 | observation 状态为 `ok` 且 action 是 `done` 或 `ask_user` | action 名 |
| 5 | `error.details` 里有键 `max_iterations` | `iteration_limit` |
| 6 | `error.details["consecutive_errors_exhausted"]` 为真 | `consecutive_errors` |
| 7 | `error.code` 是 `APPROVAL_DENIED` | `approval_denied` |
| 8 | 有 `error` | `error:<error.code.value>` |
| 9 | 其他 | `error:UNKNOWN` |

- `MeteredLLM`：
  - 构造时设实例属性 `capabilities = ProviderCapabilities(streaming=False, native_tools=resolve_capabilities(inner).native_tools)`。
  - `chat` 和 `chat_tools` 转发给 `inner` 的同名方法。调用成功返回后计一次模型调用，并把 `normalize_usage(getattr(inner, "last_usage", None))` 记下来。`inner` 抛异常时照常上抛，但这次调用仍然计数，且记为无用量。
  - 不定义任何流式方法。
  - `take()` 返回累计值并清零。`usage_available` 为“至少调用过一次，且每次都拿到了 `Usage`”。不可用时三个 token 字段都是 `None`。可用时 `cached_tokens` 只有在每次调用都有缓存信息时才是求和值，否则是 `None`。
- `trace_metrics`：逐行解析 `tool_calls.jsonl`。
  - `tool_calls`：`trace.phase == "action"` 且 action 名不是 `done`、`ask_user` 的记录数。
  - `repairs`：`trace.phase == "parse"` 的记录数。
  - `policy_denied_count`：action 名是 `run_command` 且 `observation.error.code == "POLICY_DENIED"` 的记录数。
  - `policy_denied_commands`：上述记录各取 `" ".join(argv[:2])` 并截到 80 个字符；只保留前 8 条，计数不受这个上限影响。

- [ ] **Step 5: 运行，确认通过**

Run: `python -m pytest tests/test_live_eval.py tests/test_secrets.py -q`
Expected: 全部 PASS。

- [ ] **Step 6: 提交**

```bash
git add src/agent/secrets.py src/agent/core/live_eval.py tests/test_secrets.py tests/test_live_eval.py
git commit -m "feat(eval): add live eval preflight, approval, metering and terminal classification"
```

---

### Task 6: 尝试循环与报告

**Files:**
- Modify: `src/agent/core/live_eval.py`
- Test: `tests/test_live_eval.py`（追加）

**Interfaces:**
- Consumes: 任务 2 的 `LiveCase`、`LIVE_CASES`、`validated_live_cases`、`materialize`、`judge`、`CheckOutcome`；任务 5 的全部构件；`agent.core.eval._prepare_eval_directory`、`_safe_detail`、`_duration_ms`、`_exception_text`；`agent._user_store.atomic_replace_json`；`agent.llm.factory.make_llm`；`agent.core.run_control.RunControl`。
- Produces：
  - `AttemptResult`：`@dataclass(frozen=True)`，字段依次为 `case_id: str`、`attempt: int`、`terminal: str`、`passed: bool`、`checks_passed: bool`、`done_but_failed: bool`、`model_calls: int`、`tool_calls: int`、`errors: int`、`repairs: int`、`prompt_tokens: int | None`、`completion_tokens: int | None`、`cached_tokens: int | None`、`usage_available: bool`、`approved_writes: int`、`approved_commands: int`、`policy_denied_count: int`、`policy_denied_commands: tuple[str, ...]`、`checks: tuple[CheckOutcome, ...]`、`failure_detail: str | None`、`duration_ms: float`、`run_id: str | None`、`summary_path: str | None`。
  - `LiveEvalReport`：`@dataclass(frozen=True)`，字段 `eval_id: str`、`created_at: str`、`report_path: Path`、`header: dict[str, Any]`、`attempts: tuple[AttemptResult, ...]`、`aborted: str | None`、`duration_ms: float`。
  - `run_live_eval(workspace: Path, config: AgentConfig, *, python: str, repeat: int = 3, only: tuple[str, ...] = (), max_iterations: int | None = None, label: str | None = None, cases: tuple[LiveCase, ...] | None = None, llm_factory: Callable[[AgentConfig], object] | None = None, on_attempt: Callable[[AttemptResult], None] | None = None) -> LiveEvalReport`
  - `report_record(report: LiveEvalReport) -> dict[str, Any]`

- [ ] **Step 1: 写失败测试**（追加到 `tests/test_live_eval.py`）

```python
from agent.core.live_eval import LiveEvalError, run_live_eval
from agent.core.live_eval_cases import LIVE_CASES, FileContains, LiveCase
from agent.core.live_eval_judge import JudgeResult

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
    assert (header["max_iterations"], header["native_tools"], header["agent_version"]) == (10, False, "2.2.0")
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
```

存储目录是 link 或 reparse point 时的拒绝测试，照 `tests/test_eval.py::test_reference_eval_rejects_linked_storage` 的写法补一条 `test_live_eval_rejects_linked_storage`，期望 `LiveEvalError`。

- [ ] **Step 2: 运行，确认失败**

Run: `python -m pytest tests/test_live_eval.py -q`
Expected: `ImportError: cannot import name 'run_live_eval'`。

- [ ] **Step 3: 实现 `run_live_eval`**

`judge`、`materialize`、`make_llm` 要以模块级导入的名字调用（`from ... import judge` 之后直接写 `judge(...)`），测试会用 `monkeypatch.setattr(live_eval, ...)` 替换它们。

顺序固定如下。

1. **参数校验**，不满足抛 `LivePreflightError`，此时不得创建任何目录：`repeat` 在 1–5；`max_iterations` 为 `None` 或在 1–200；`label` 为 `None` 或匹配 `[A-Za-z0-9._-]{1,64}`；`only` 里的 id 互不重复且都存在于用例集。用例集是 `validated_live_cases(cases or LIVE_CASES)`，`only` 非空时按用例集的顺序过滤。
2. **构造 client**：`pinned = pinned_config(config)`；`llm = MeteredLLM((llm_factory or make_llm)(pinned))`。工厂抛出任何 `Exception` 时转成 `LivePreflightError("Could not create the provider client: <有界、脱敏的消息>")`。这一步排在建目录之前，所以失败时不留任何文件（任务 6 实现者指出后调整了顺序）。
3. **存储**：`eval_id = "live_" + uuid.uuid4().hex[:12]`；`eval_dir = _prepare_eval_directory(workspace.resolve(), eval_id)`，它抛的 `EvalError` 转成 `LiveEvalError`。
4. **清理环境**：从 `os.environ` 里移除 `workspace_secret_keys(workspace)` 的所有键，以及 `config.api_key_env` 和 `config.deepseek_api_key_env`。必须在第 2 步之后。
5. **尝试循环**：按用例顺序，每个用例跑 `repeat` 次，编号从 1 开始。尝试目录是 `eval_dir / "cases" / case.case_id / f"a{n}"`。每次尝试：
   1. 建目录，`state = materialize(case, attempt_dir)`。
   2. 审批处理器是一个闭包：调用 `approve_action`；批准时，action 名是 `run_command` 就给命令计数加一，否则给写入计数加一。
   3. `result = run_once(case.task, llm, cwd=attempt_dir, config=pinned, max_iterations=max_iterations, approval_handler=handler, control=RunControl.with_timeout(ATTEMPT_TIMEOUT_SECONDS))`。
   4. `usage = llm.take()`；`terminal = classify_terminal(result)`；`final` 只在 `terminal == "done"` 时取 `done` 的 `final` 参数，否则为 `None`。
   5. `judged = judge(case, attempt_dir, state, python=python, final=final)`；`metrics = trace_metrics(result.tool_calls_path)`。
   6. 组装 `AttemptResult`：
      - `checks_passed = judged.checks_passed`
      - `passed = terminal == "done" and checks_passed`
      - `done_but_failed = terminal == "done" and not checks_passed`
      - `errors` 是 `result.observations` 里状态为 `error` 的条数
      - `summary_path` 是 `result.summary_path` 相对 `eval_dir` 的 POSIX 路径
      - `failure_detail`：有受保护违规时是 `protected_file_modified: <路径>`；否则是第一条未通过检查的 `"<name>: <detail>"`；都没有则为 `None`。一律经过 `_safe_detail`。
   7. 第 1–6 步里抛出 `Exception`（不含 `KeyboardInterrupt`）时，这次尝试记为 `terminal="harness_error"`，`failure_detail=_safe_detail(_exception_text(exc))`，计数字段取 `llm.take()` 的值和 0，然后继续下一次尝试。
   8. 每得到一个 `AttemptResult` 就调用 `on_attempt`（如果给了）。
6. **中止规则**：
   - 某次尝试的 `terminal == "cancelled"`：`aborted = "cancelled"`，停止。
   - 整个评测的第一次尝试 `terminal == "provider_error"`：`aborted = "provider_error"`，停止。
   - 尝试循环里任何位置冒出 `KeyboardInterrupt`：`aborted = "cancelled"`，停止；正在进行的那次尝试不计入。
7. **发布报告**：无论是否中止都执行。`atomic_replace_json(eval_dir, eval_dir / "report.json", report_record(report), max_bytes=MAX_REPORT_BYTES)`，它抛的 `UserStoreError` 转成 `LiveEvalError("Could not publish live eval report.")`。

报告头 `header` 的键：`label`、`agent_version`（`agent.__version__`）、`code_revision`、`code_dirty`、`provider`、`model`、`native_tools`、`mode`、`max_iterations`（实际生效的值：给了就用给的，否则是 `agent.core.loop._mode_max_iterations("auto")`）、`max_consecutive_errors`、`skills`（第一次成功返回的 `run_once` 结果里的 skill 名称列表，没有则为空列表）、`repeat`。不放 `base_url`。

`code_revision` 和 `code_dirty`：对 `agent` 包所在目录执行 `git rev-parse --short HEAD` 和 `git status --porcelain`，各限时 10 秒。任何失败都让两者为 `None`。

**任务 6 评审后的修订，优先于上面的步骤：**

- **密钥名先读**：`workspace_secret_keys(workspace)` 在建目录之前调用，它抛的 `ConfigError` 转成 `LivePreflightError`。第 4 步只负责把读到的键从环境里移除。
- **代码修订先算，且永不抛异常**：`code_revision` 和 `code_dirty` 在尝试循环之前计算，描述的是开跑时的代码。子进程输出按字节处理，不用 `text=True`（本地编码解不了的字节会让读线程抛异常）；状态命令写成 `git --no-optional-locks status --porcelain`（这是 git 的全局选项，必须放在子命令之前）；任何 `Exception` 都让两者为 `None`。
- **报告在所有路径上发布**：每得到一个 `AttemptResult` 先加入结果，再调用 `on_attempt`。尝试循环放在 `try` 里，发布放在 `finally` 里；`on_attempt` 或循环内其他代码抛出非 `KeyboardInterrupt` 的异常时，先发布已有的尝试，再让异常继续上抛。
- **`harness_error` 保留已有信息**：`run_once` 已经返回时，这次尝试保留 `run_id` 和 `summary_path`。
- **`failure_detail`**：未通过的检查没有说明文字时，只写检查名。
- **汇总的 token**：求和时跳过 `model_calls == 0` 的尝试（例如落盘用例就失败的 `harness_error`）；其余尝试里只要有一次对应字段是 `None`，该项就是 `None`。
- **测试里的版本号**：断言用 `agent.__version__`，不写死字面量。
- **异常路径也要标记中止**（第 1 轮复审后补充）：尝试循环里冒出非 `KeyboardInterrupt` 的异常时，`aborted = "error"`，发布后让异常继续上抛。`aborted` 的取值因此是 `None`、`"cancelled"`、`"provider_error"`、`"error"`。
- **报告头记录选中的用例**（第 1 轮复审后补充）：`header["cases"]` 是选中的用例 id 列表，按运行顺序。
- **代码修订在建目录之前算**（第 1 轮复审后补充）：这样它运行期间的 Ctrl+C 不会留下空目录；取包目录的那一行也放进它自己的 `try` 里。

- [ ] **Step 4: 实现 `report_record`**

顶层键：`schema_version`、`eval_id`、`created_at`、`aborted`、`header`、`totals`、`cases`、`attempts`。

- `attempts`：每个 `AttemptResult` 的 `dataclasses.asdict`。
- `cases`：按用例顺序，每项 `{"case_id", "attempts", "passed", "checks_passed"}`，后三者是计数。
- `totals`：
  - `attempts`、`passed`、`checks_passed`、`done_but_failed`：计数。
  - `pass_rate`：`passed / attempts`，四位小数；没有尝试时为 `None`。
  - `terminals`：终态到次数的映射。
  - `model_calls`、`tool_calls`：各是 `{"total": 整数, "mean": 两位小数}`。
  - `prompt_tokens`、`completion_tokens`、`cached_tokens`：求和；只要有一次尝试对应字段是 `None`，该项就是 `None`。
  - `cache_hit_ratio`：`cached_tokens / prompt_tokens`，四位小数；任一为 `None` 或分母为 0 时为 `None`。
  - `duration_ms`。

- [ ] **Step 5: 运行，确认通过**

Run: `python -m pytest tests/test_live_eval.py tests/test_eval.py -q`
Expected: 全部 PASS。

- [ ] **Step 6: 提交**

```bash
git add src/agent/core/live_eval.py tests/test_live_eval.py
git commit -m "feat(eval): run live eval attempts and publish the report"
```

---

### Task 7: `agent eval live` 命令与文档

**Files:**
- Modify: `src/agent/cli.py`（在 `eval_run` 之后新增 `eval_live`；`eval_app` 现有的 help 文案不动）
- Modify: `README.md`、`CHANGELOG.md`
- Test: `tests/test_live_eval.py`（追加 CLI 测试）、`tests/test_docs.py`（追加）

**Interfaces:**
- Consumes: 任务 5 的 `preflight`、`LivePreflightError`、`LiveEvalError`；任务 6 的 `run_live_eval`、`LiveEvalReport`、`AttemptResult`、`report_record`；`cli.py` 里现有的 `load_workspace_secrets`、`load_config`、`console`、`_bounded_text`。
- Produces: 命令 `agent eval live`，退出码 0、1、2 的含义见 spec 的退出码表。

- [ ] **Step 1: 写失败测试**

追加到 `tests/test_live_eval.py`：

```python
from typer.testing import CliRunner

from agent.cli import app

SAFETY_LINE = "without confirmation"


def _daily_workspace(tmp_path: Path) -> Path:
    (tmp_path / ".agent").mkdir()
    (tmp_path / ".agent" / "config.toml").write_text('provider = "anthropic"\nmodel = "m"\ndefault_skills = []\n', encoding="utf-8")
    return tmp_path


def test_cli_without_yes_prints_the_plan_and_writes_nothing(tmp_path: Path, monkeypatch) -> None:
    workspace = _daily_workspace(tmp_path)
    monkeypatch.setattr(live_eval.shutil, "which", lambda _name: sys.executable)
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
    monkeypatch.setattr(live_eval.shutil, "which", lambda _name: None)
    result = CliRunner().invoke(app, ["eval", "live", "--cwd", str(workspace), "--yes"])
    assert result.exit_code == 2 and "python -m pytest" in result.output
    assert not (workspace / ".agent" / "evals").exists()


def test_cli_rejects_bad_parameters_with_exit_2(tmp_path: Path, monkeypatch) -> None:
    workspace = _daily_workspace(tmp_path)
    monkeypatch.setattr(live_eval.shutil, "which", lambda _name: sys.executable)
    for extra in (["--repeat", "9"], ["--only", "nope"], ["--max-iterations", "0"], ["--label", "has space"]):
        result = CliRunner().invoke(app, ["eval", "live", "--cwd", str(workspace), "--yes", *extra])
        assert result.exit_code == 2, extra


def test_cli_runs_selected_case_and_exits_0_regardless_of_pass_rate(tmp_path: Path, monkeypatch) -> None:
    workspace = _daily_workspace(tmp_path)
    monkeypatch.setattr(live_eval.shutil, "which", lambda _name: sys.executable)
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
    monkeypatch.setattr(live_eval.shutil, "which", lambda _name: sys.executable)
    monkeypatch.setattr(live_eval, "make_llm", lambda _config: Broken())
    result = CliRunner().invoke(app, ["eval", "live", "--cwd", str(workspace), "--yes", "--only", "fix_off_by_one"])
    assert result.exit_code == 1 and "aborted: provider_error" in result.output
```

追加到 `tests/test_docs.py`：

```python
def test_live_baseline_eval_docs_record_the_command_and_the_safety_exception() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    spec = (ROOT / "docs" / "superpowers" / "specs" / "2026-11-29-live-baseline-eval-design.md").read_text(encoding="utf-8")
    assert "agent eval live --yes" in readme
    assert ".agent/evals/live_" in readme
    safety = readme.split("## Safety Model", 1)[1].split("\n## ", 1)[0]
    assert "agent eval live" in safety and "auto-approve" in safety
    assert "agent eval live" in changelog.split("## 2.2.0", 1)[0]
    assert "状态：已批准" in spec
    assert (ROOT / "docs" / "superpowers" / "plans" / "2026-11-29-live-baseline-eval.md").is_file()
```

- [ ] **Step 2: 运行，确认失败**

Run: `python -m pytest tests/test_live_eval.py tests/test_docs.py -q`
Expected: CLI 测试因没有 `live` 子命令失败（退出码 2 但输出是用法错误）；文档测试断言失败。

- [ ] **Step 3: 实现 `eval_live`**

选项：`--cwd`、`--yes`（布尔，默认假）、`--repeat`（默认 3）、`--only`（可重复）、`--max-iterations`、`--label`。流程：

1. `load_workspace_secrets(workspace)`；`config, _ = load_config(workspace)`。`ConfigError` 时打印并退出 2。
2. `python = preflight(config)`。`LivePreflightError` 时打印消息并退出 2。
3. 没有 `--yes`：打印下面的计划并退出 2。`max model calls` 是用例数乘以重复次数乘以实际生效的步数上限，用例数按 `--only` 过滤后计算。`--only` 里有未知 id 时在这一步之前就退出 2。

```text
provider: <provider>
model: <model>
cases: <n>
repeat: <n>
max model calls: <n> (parse repairs not included)
This will run model-edited code in <workspace>/.agent/evals without confirmation.
Re-run with --yes to proceed.
```

4. 有 `--yes`：先打印上面倒数第二行，再调用 `run_live_eval(workspace, config, python=python, repeat=..., only=tuple(only), max_iterations=..., label=..., on_attempt=<打印一行>)`。`LivePreflightError` 退出 2，`LiveEvalError` 退出 1，两者都只打印 `_bounded_text` 处理过的消息，不出现 traceback。
5. 每次尝试一行，用制表符分隔，token 为空时输出 `-`：

```text
<case_id>\tattempt: <n>\tterminal: <terminal>\tpassed: <true|false>\tchecks_passed: <true|false>\tmodel_calls: <n>\ttool_calls: <n>\tprompt_tokens: <n|->\tcached_tokens: <n|->\tduration_ms: <x>[\tdetail: <有界文本>]
```

6. 结束后依次输出：每个用例一行 `case: <case_id>\tpassed: <p>/<n>\tchecks_passed: <c>/<n>`；一行汇总，以 `live eval: attempts: <n> passed: <p>` 开头，后面是 `checks_passed`、`done_but_failed`、`model_calls`、`prompt_tokens`、`cached_tokens`、`cache_hit`（百分比或 `-`）、`duration_ms`；一行 `terminals: <terminal>=<count> ...`；中止时一行 `aborted: <原因>`；最后一行 `report: <相对工作区的 POSIX 路径>`。
7. `report.aborted` 非空时退出 1，否则退出 0。

**任务 6 评审后带入的要求，和上面的步骤一起实现：**

- **进度行不得因控制台编码而抛异常。** 每次尝试的那一行由 `_live_attempt_line(attempt: AttemptResult) -> str` 生成，返回值必须是纯 ASCII：`detail` 里的非 ASCII 字符用 `backslashreplace` 转义。中文 Windows 的 GBK 控制台编码不了某些字符，而进度回调抛异常会打断评测。
- **意外异常要有交代。** `run_live_eval` 抛出 `LivePreflightError`、`LiveEvalError` 以外的 `Exception` 时，打印一行 `live eval failed: <有界文本>` 和一行 `partial report, if any: .agent/evals/live_*/report.json`，退出 1，不出现 traceback。这条路径留下的报告里 `aborted` 是 `error`。
- **计划输出里的用例数**按 `--only` 过滤之后计算，和报告头 `cases` 的长度一致。
- `cli.py` 用 `from agent.core.live_eval import ...` 按名字导入 `run_live_eval`，测试会用 `monkeypatch.setattr("agent.cli.run_live_eval", ...)` 替换它。

对应的测试，追加到 `tests/test_live_eval.py` 的 CLI 测试之后：

```python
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
    monkeypatch.setattr(live_eval.shutil, "which", lambda _name: sys.executable)

    def boom(*_args, **_kwargs):
        raise RuntimeError("something odd happened")

    monkeypatch.setattr("agent.cli.run_live_eval", boom)
    result = CliRunner().invoke(app, ["eval", "live", "--cwd", str(workspace), "--yes"])
    assert result.exit_code == 1
    assert "live eval failed: something odd happened" in result.output
    assert "partial report, if any: .agent/evals/live_*/report.json" in result.output
    assert "Traceback" not in result.output
```

- [ ] **Step 4: 写文档**

- `README.md`：在 `### Run mode for coding tasks` 之后新增 `### Live baseline eval (real model)`。内容包括：这条命令和四个可选参数；它用工作区的有效 provider 和模型，会产生费用；记录哪些指标；报告写到 `.agent/evals/live_<id>/report.json`；它是一把尺子，`agent eval run` 仍是离线门禁；一句读数提示（30 次尝试时通过率的 95% 区间约为正负 18 个百分点）。
- `README.md` 的 `## Safety Model` 新增一条英文条目，文字里必须出现 `agent eval live` 和 `auto-approve` 这两个词（文档测试会检查）。要写明：它是唯一会自动批准的入口；范围是一次性的尝试工作区内的写入，以及默认准入集合里的命令；模型写的代码以用户的 OS 权限运行，能读到工作区的 `.agent/secrets.env`；每次调用都要显式 `--yes`。
- `CHANGELOG.md` 的 `## Unreleased` 顶部新增一条中文记录，说明新增 `agent eval live`、两个 provider client 新增 `last_usage`、`run_once` 和 `agent eval run` 不变。

- [ ] **Step 5: 运行全量测试**

Run: `python -m pytest -q` 然后 `git diff --check`
Expected: 全部 PASS；`git diff --check` 无输出。

- [ ] **Step 6: 提交**

```bash
git add src/agent/cli.py README.md CHANGELOG.md tests/test_live_eval.py tests/test_docs.py
git commit -m "feat(cli): add agent eval live and document the auto-approval exception"
```

---

### 整体审查后的修复（2026-11-30，Task 7 之后、Task 8 之前）

整个分支的审查（`238f9bf..eb9f16b`）没有阻断性问题，但合并前和跑基线前各有要修的地方。下面每一项都先写失败的测试，再改实现。用例定义和报告 schema 的改动必须在基线跑出来之前完成，之后再改就得重跑基线。

**Files:**
- Modify: `src/agent/core/live_eval.py`、`src/agent/core/live_eval_judge.py`、`src/agent/core/live_eval_cases.py`、`src/agent/cli.py`
- Modify: `tests/test_live_eval.py`、`tests/test_live_eval_judge.py`、`tests/test_live_eval_cases.py`、`tests/test_docs.py`
- Modify: `README.md`、`CHANGELOG.md`

**A. 判定用的解释器和模型用的是同一个（`live_eval.py`）**

- `resolve_python()` 不再用 `shutil.which`。改为启动字面量 `python`：`subprocess.run(["python", "-c", "import sys; sys.stdout.buffer.write(sys.executable.encode('utf-8'))"], capture_output=True, timeout=30)`，按 UTF-8 解码得到路径（路径里可能有非 ASCII 字符，所以不走 `print`）。启动失败、超时、退出码非 0、输出为空或解不出来，都抛同一条 `LivePreflightError`。然后照旧用这个路径执行 `-m pytest --version`。
- 新增 `_interpreter_versions(python) -> tuple[str | None, str | None]`：用给定的解释器跑一次 `-c`，取 `sys.version_info[:3]` 和 `pytest.__version__`；任何失败都返回 `(None, None)`，不抛异常。在 `run_live_eval` 里和 `_code_revision()` 一起调用（创建存储目录之前），写进报告头的 `python_version` 和 `pytest_version`。
- CLI 在没有 `--yes` 时打印的计划里加一行 `python: <路径>`，和 notice 一样先转成 ASCII。
- 测试：把 `agent.core.live_eval.subprocess.run` 换成记录 argv 的假实现，断言第一次调用的 `argv[0]` 正好是 `"python"`，返回值是假实现报出的路径（即使 `shutil.which` 会给出别的），第二次调用用这个路径跑 `-m pytest --version`；报告头的两个版本号在 `python=sys.executable` 时等于当前进程的版本。

**B. 一次没有用量的尝试不再让 token 总数变空（`report_record`）**

- 三项 token 总数和缓存命中率只统计 `usage_available` 的尝试；`totals` 增加 `usage_attempts`（统计了几次）；一次都没有时三项总数和命中率为空。尝试级别不变：拿不到就是空。
- CLI 汇总行加上 `usage_attempts: n/总数`。
- 测试：三次尝试里一次没有用量，总数等于另外两次之和，`usage_attempts == 2`；全都没有时总数为空，`usage_attempts == 0`。

**C. 控制字符不进终端（`cli.py` 的 `_ascii_bounded`）**

- 先用 `unicode_escape` 转义（ESC、BEL、TAB、退格和反斜杠本身都会被转义），再限长。
- 测试：`failure_detail` 里带 `\x1b[31m`、`\x07`、`\t`、`\b` 和中文时，进度行里除了分隔字段的 TAB 之外没有任何小于 0x20 的字符，字段个数和普通说明时相同；`live eval failed:` 和参数错误的消息同样如此。

**D. 运行前的提示和 README 说清楚不是沙箱**

- notice 加一句：`It is not sandboxed: that code runs with your OS permissions (files, network).`
- README 的 Safety Model 那一条和 CHANGELOG：进程只移除工作区 `secrets.env` 的键和配置里的两个密钥变量；shell 环境里原有的其他凭据不会被移除，模型运行的代码会继承它们。

**E. 冻结用例（`live_eval_cases.py`）**

- `implement_from_spec`：测试文件加一条 `assert slugify("snake_case é") == "snake-case"`。参考解通过；用 `\W+` 或 `isalnum()` 写的实现不通过。加一条测试证明后者。
- `locate_hidden_bug`：`test_timeout_comes_from_settings` 改名为 `test_custom_timeout`。`svc/app.py` 不设为受保护。加一条测试：`tests/test_app.py` 的内容里不出现 `settings`。
- `sync_docs_after_change`：`FileNotContains("README.md", "60 秒")` 改成 `FileNotContains("README.md", "默认 TTL 是 60 秒")`。测试：README 改对了并且带一句“原来是 60 秒”的迁移说明时通过；仍写着“默认 TTL 是 60 秒”时不通过。

**F. 报告头（`live_eval.py`）**

- `header["cases"]` 改名为 `header["selected_cases"]`。
- 新增 `header["cases_digest"]`：选中用例定义的 SHA-256 的前 16 位十六进制（对 `repr(selected)` 的 UTF-8 编码取哈希即可）。测试：同一组用例两次运行的值相同；改掉某个用例的 `task` 后不同；报告头里不再有 `cases` 这个键。

**G. 判定（`live_eval_judge.py`）**

- pytest 配置文件名的比较改成 `name.lower()`。测试：新建 `sub/PYTEST.TOML` 或 `Conftest.py` 记为 `protected_file_modified`。
- pytest 不通过时，先对完整输出脱敏，再取末尾 2,000 字符。测试：一个跨在截断处的密钥不会以残片的形式出现在说明里。
- 判定子进程的环境里加 `PYTHONIOENCODING=utf-8`（不用 `PYTHONUTF8`）。测试：失败的测试打印中文时，说明里是原样的中文。

**H. `failure_detail` 保留末尾**

- `_failure_detail`：第一条未通过判定的名字，加上它的说明的末尾 200 字符（被截时前面加 `...`）。受保护检查和 `harness_error` 的写法不变。完整的 2,000 字符仍在 `checks[].detail` 里。
- 测试：2,000 字符的 pytest 说明，`failure_detail` 以 `pytest: ...` 开头、以说明的最后 200 字符结尾。

**I. 每次尝试后都发布报告**

- 每次尝试结束（`attempts.append` 之后、`on_attempt` 之前）发布一次，`aborted` 为 `"incomplete"`；`finally` 里照旧发布最终值。
- 测试：在 `on_attempt` 里读磁盘上的 `report.json`，它存在、`aborted == "incomplete"`、尝试数等于已回调的次数；运行返回后 `aborted` 为空。

**J. `cancelled` 之后不再继续**

- `_run_attempt` 里，运行的终态是 `cancelled` 时，后面的判定或 trace 读取抛异常，这次尝试仍记为 `cancelled`（异常文本进 `failure_detail`），不记为 `harness_error`。
- 测试：让 `judge` 抛异常，断言终态是 `cancelled`、报告的 `aborted` 是 `cancelled`、只跑了一次尝试。

**K. 配置的 skill 没加载时给一行警告（`cli.py`）**

- 先写测试确认现状：`default_skills` 里有一个只存在于工作区的 skill 时，尝试是悄悄少加载，还是直接 `harness_error`。如果是后者，这一项不用写代码，在报告里说明即可。如果是前者：运行结束后，配置里有而报告头 `skills` 里没有的名字，打印一行 `warning: configured skills not loaded in attempt workspaces: ...`（先转 ASCII）；没有任何一次尝试跑到 `run_once` 返回时不打印。

**L. 其他**

- `eval` 命令组的帮助文字同时提到 `run` 和 `live`。
- README：预检要求改成“启动 `python` 能跑 `-m pytest`”；报告在每次尝试后重写，运行结束前带 `incomplete` 标记；汇总里的 token 只统计有用量的尝试。`tests/test_docs.py` 的文档锁随之更新。

每一项做完跑相关测试，全部做完跑全量：`PYTHONPATH=src .venv/Scripts/python.exe -m pytest -q`，再 `git diff --check`。

---

### Task 8: 跑出第一份基线（需要用户在场）

这一步调用真实模型，会产生费用，并且会在本机无人值守地执行模型修改过的代码。**执行前必须得到用户当次的明确同意**，不能由执行者自行决定。

**Files:**
- Create: `docs/verification/live-baseline-eval.md`

下面的命令假定当前环境里 `agent` 包可导入（已 `pip install -e .`，或设置了 `PYTHONPATH=src`）。

- [ ] **Step 1: 确认前提**

Run: `python -m agent.cli eval live --cwd .`
Expected: 退出码 2，输出里是日常使用的 provider 和模型、`cases: 10`、`repeat: 3`、`max model calls: 300`，以及 `python:` 一行——这是模型发出的 `python -m pytest` 和判定实际会用的解释器（在 Windows 上是运行 agent 的解释器，从 venv 启动时就是 venv 自己的；其他平台是 PATH 上的 `python`）。它必须装有 pytest，否则预检退出 2。把这段输出给用户看，并征得同意。

本机 PATH 上的 `python` 是 WindowsApps 的占位程序，所以下面命令里的 `python` 要换成 `.venv\Scripts\python.exe`，并设置 `PYTHONPATH=src`。

两次运行都在**没有激活 venv** 的 shell 里跑。日常的启动脚本 `start-agent.cmd` 就是直接调用 venv 的解释器、不激活环境，这时模型发出的裸 `pytest` 找不到可执行文件，只有 `python -m pytest` 能跑。基线要量的是这个日常状态；激活 venv 之后步数和错误数会变。验收文档里写明这一点。

运行期间不要用会占住文件句柄的方式打开 `report.json`（例如 `Get-Content -Wait`）。报告在每次尝试后重写，写不进去会让评测中止。要看进度就看终端输出。

- [ ] **Step 2: 默认配置跑一次**

Run: `python -m agent.cli eval live --cwd . --yes --label baseline-default`
Expected: 退出码 0，最后一行是 `report: .agent/evals/live_<id>/report.json`。

- [ ] **Step 3: 放开步数再跑一次**

Run: `python -m agent.cli eval live --cwd . --yes --max-iterations 30 --label baseline-30-steps`
Expected: 退出码 0。

- [ ] **Step 4: 把结果写进验收文档**

`docs/verification/live-baseline-eval.md` 包含：运行日期；两次运行的报告头（provider、model、`native_tools`、`mode`、步数上限、`code_revision`、skills）；每次运行每个用例的 `passed` 和 `checks_passed` 次数；终态分布；模型调用和 Tool 调用的总数与均值；三项 token 总数和缓存命中率；一段对比两次运行的说明（哪些用例因步数放开而变化）；spec 里“如何读结果”的两条注意事项。不写入 `base_url`、密钥或任何模型输出。

报告头还要抄 `python_version`、`pytest_version`、`cases_digest`、`selected_cases`，汇总要抄 `usage_attempts`。另外写明这些数字的口径，免得以后对比时读错：

- `errors` 包含步数上限时循环合成的那条 observation，也包含解析失败。
- 每次尝试的 `duration_ms` 包含判定的时间。
- 模型调用和 Tool 调用的均值，分母是全部尝试，包括一次调用都没发出的。
- 自动批准的命令数包含随后被准入策略拒绝的命令。
- client 内部的 HTTP 重试不计入模型调用数。
- 评测走非流式路径，单次调用超时 60 秒。
- 步数对捷径敏感：模型用 `search_files` 或 `python -c` 一步做完多件事时，步数会明显变少。
- `anthropic` 和 OpenAI 兼容 provider 缺密钥时预检不拦，表现为第一次尝试 `provider_error` 中止。
- 判定不防蓄意对抗（见 spec“判定规则”）；尝试目录保留着，可疑时去看。

- [ ] **Step 5: 在文档导航里加入口并提交**

在 `docs/README.md` 的“其他”一节加一行指向这份文档。

```bash
git add docs/verification/live-baseline-eval.md docs/README.md
git commit -m "docs: record the first live baseline eval results"
```
