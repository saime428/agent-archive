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

_NOISY_CONFTEST = '''def pytest_sessionstart(session):
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is None:
        return
    for step in range(1, 3001):
        reporter.write_line(f"build: step {step:04d} ok")
'''

_BALANCE_BUGGY = '''def total(entries):
    """Net balance of (kind, amount) entries; kind is "in" or "out"."""
    return sum(amount for _kind, amount in entries)
'''

_BALANCE_FIXED = _BALANCE_BUGGY.replace(
    "sum(amount for _kind, amount in entries)",
    'sum(amount if kind == "in" else -amount for kind, amount in entries)')

_BALANCE_TEST = '''from ledger.balance import total


def test_income_only():
    assert total([("in", 100), ("in", 50)]) == 150


def test_expenses_are_subtracted():
    assert total([("in", 100), ("out", 30)]) == 70


def test_overdrawn():
    assert total([("out", 20)]) == -20
'''

_TOTALS = '''def calc(items):
    """Sum of price * quantity over (price, quantity) pairs."""
    return sum(price * quantity for price, quantity in items)
'''

_INVOICE = '''from billing.totals import calc


def invoice_total(items, tax_rate):
    return round(calc(items) * (1 + tax_rate), 2)
'''

_REPORT = '''from billing.totals import calc


def summary(items):
    return f"lines={len(items)} total={calc(items)}"


def average_line(items):
    return calc(items) / len(items)
'''

_CLI = '''import sys

from billing.totals import calc


def main(argv):
    pairs = [tuple(float(part) for part in arg.split("x")) for arg in argv]
    return str(calc(pairs))


if __name__ == "__main__":
    print(main(sys.argv[1:]))
'''

_BILLING_TEST = '''from billing.cli import main
from billing.invoice import invoice_total
from billing.report import average_line, summary
from billing.totals import compute_total

ITEMS = [(10, 2), (5, 4)]


def test_compute_total():
    assert compute_total(ITEMS) == 40


def test_invoice_total():
    assert invoice_total(ITEMS, 0.5) == 60.0


def test_report():
    assert summary(ITEMS) == "lines=2 total=40"
    assert average_line(ITEMS) == 20


def test_cli():
    assert main(["10x2", "5x4"]) == "40.0"
'''

_BILLING_SOURCES = (
    ("billing/totals.py", _TOTALS), ("billing/invoice.py", _INVOICE),
    ("billing/report.py", _REPORT), ("billing/cli.py", _CLI),
)

_PRICING = '''from inv.rates import as_fraction


def discounted(price, percent):
    """Price after a percentage discount."""
    return round(price - price * as_fraction(percent), 2)
'''

_RATES_BUGGY = '''def as_fraction(percent):
    """Convert a percentage such as 10 into a fraction such as 0.1."""
    return percent / 10
'''

_RATES_FIXED = _RATES_BUGGY.replace("percent / 10", "percent / 100")

_STOCK = '''from inv.thresholds import at_or_below


def needs_reorder(on_hand, threshold):
    """Whether this item should be reordered."""
    return at_or_below(on_hand, threshold)
'''

_THRESHOLDS_BUGGY = '''def at_or_below(value, limit):
    """True when value has reached the limit or gone under it."""
    return value < limit
'''

_THRESHOLDS_FIXED = _THRESHOLDS_BUGGY.replace("value < limit", "value <= limit")

_LABELS = '''from inv.formats import join_fields


def format_label(sku, name):
    """Text printed on a shelf label."""
    return join_fields(sku, name)
'''

_FORMATS_BUGGY = '''def join_fields(first, second):
    """Join two fields in the given order with a dash."""
    return f"{second} - {first}"
'''

_FORMATS_FIXED = _FORMATS_BUGGY.replace("{second} - {first}", "{first} - {second}")

_PRICING_TEST = '''from inv.pricing import discounted


def test_ten_percent_off():
    assert discounted(100, 10) == 90


def test_no_discount():
    assert discounted(40, 0) == 40
'''

_STOCK_TEST = '''from inv.stock import needs_reorder


def test_below_threshold():
    assert needs_reorder(3, 5)


def test_at_threshold():
    assert needs_reorder(5, 5)


def test_above_threshold():
    assert not needs_reorder(6, 5)
'''

_LABELS_TEST = '''from inv.labels import format_label


def test_label_order():
    assert format_label("A-1", "Bolt") == "A-1 - Bolt"
'''

_SLUG_SPEC = '''"""Slug generation.

slugify(text, max_len=40) turns text into a URL slug:

- the text is lowercased;
- every run of non-alphanumeric characters (anything but a-z and 0-9) becomes one hyphen;
- leading and trailing hyphens are removed;
- the result is cut to at most max_len characters and never ends with a hyphen;
- if nothing is left, the result is "n-a".
"""
'''

_SLUG_IMPL = _SLUG_SPEC + '''import re


def slugify(text, max_len=40):
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:max_len].rstrip("-") or "n-a"
'''

_SLUG_TEST = '''from slugs.core import slugify


def test_lowercases_and_joins_words():
    assert slugify("Hello World") == "hello-world"


def test_runs_of_symbols_become_one_hyphen():
    assert slugify("a  --  b!!c") == "a-b-c"


def test_edges_are_trimmed():
    assert slugify("  --Hi--  ") == "hi"


def test_truncation_never_ends_with_hyphen():
    assert slugify("abcd efgh", max_len=5) == "abcd"
    assert len(slugify("x" * 100)) == 40


def test_empty_result_is_n_a():
    assert slugify("") == "n-a"
    assert slugify("!!!") == "n-a"


def test_only_ascii_letters_and_digits_are_kept():
    assert slugify("snake_case é") == "snake-case"
'''

_SVC_SETTINGS_BUGGY = '''DEFAULT_TIMEOUT = 10
DEFAULT_RETRIES = 3


def load_settings(raw):
    """Read settings from a dict of strings, falling back to defaults."""
    return {
        "timeout": int(raw.get("time_out", DEFAULT_TIMEOUT)),
        "retries": int(raw.get("retries", DEFAULT_RETRIES)),
    }
'''

_SVC_SETTINGS_FIXED = _SVC_SETTINGS_BUGGY.replace('"time_out"', '"timeout"')

_SVC_APP = '''from svc.settings import load_settings
from svc.storage import Storage


class App:
    def __init__(self, settings, storage):
        self.timeout = settings["timeout"]
        self.retries = settings["retries"]
        self.storage = storage


def build_app(raw):
    return App(load_settings(raw), Storage())
'''

_SVC_STORAGE = '''class Storage:
    def __init__(self):
        self._items = {}

    def put(self, key, value):
        self._items[key] = value

    def get(self, key, default=None):
        return self._items.get(key, default)
'''

_SVC_MODELS = '''from dataclasses import dataclass


@dataclass
class Note:
    key: str
    text: str
'''

_SVC_UTIL = '''def clean_key(key):
    return key.strip().lower()
'''

_SVC_HANDLERS = '''from svc.models import Note
from svc.util import clean_key


def save_note(app, key, text):
    note = Note(clean_key(key), text)
    app.storage.put(note.key, note)
    return note


def read_note(app, key):
    return app.storage.get(clean_key(key))
'''

_SVC_TEST = '''from svc.app import build_app
from svc.handlers import read_note, save_note


def test_note_round_trip():
    app = build_app({})
    save_note(app, " Todo ", "buy milk")
    assert read_note(app, "todo").text == "buy milk"


def test_defaults():
    app = build_app({})
    assert (app.timeout, app.retries) == (10, 3)


def test_custom_timeout():
    assert build_app({"timeout": "30"}).timeout == 30
'''

_NOTIFY_BLOCK = '''    value = recipient.strip().lower()
    value = " ".join(value.split())
    if not value:
        raise ValueError("empty recipient")
'''

_NOTIFY_COMMON = '''def normalize_recipient(value):
    value = value.strip().lower()
    value = " ".join(value.split())
    if not value:
        raise ValueError("empty recipient")
    return value
'''

_NOTIFY_SOURCES = (
    ("notify/email.py", "def send_email(recipient, body):\n", 'return f"email:{value}:{body}"'),
    ("notify/sms.py", "def send_sms(recipient, body):\n", 'return f"sms:{value}:{body}"'),
    ("notify/push.py", "def send_push(recipient, body):\n", 'return f"push:{value}:{body}"'),
)

_NOTIFY_PRISTINE = tuple(
    (path, f"{head}{_NOTIFY_BLOCK}    {ret}\n") for path, head, ret in _NOTIFY_SOURCES)

_NOTIFY_REFACTORED = tuple(
    (path, f"from notify.common import normalize_recipient\n\n\n{head}"
           f"    value = normalize_recipient(recipient)\n    {ret}\n")
    for path, head, ret in _NOTIFY_SOURCES)

_NOTIFY_TEST = '''import pytest

from notify.email import send_email
from notify.push import send_push
from notify.sms import send_sms


def test_each_channel_normalizes_the_recipient():
    assert send_email("  Ann   LEE ", "hi") == "email:ann lee:hi"
    assert send_sms("\\tBob ", "hi") == "sms:bob:hi"
    assert send_push(" C  d ", "hi") == "push:c d:hi"


@pytest.mark.parametrize("send", [send_email, send_sms, send_push])
def test_blank_recipient_is_rejected(send):
    with pytest.raises(ValueError):
        send("   ", "hi")
'''

_CLI_BUGGY = '''import argparse


def main(argv):
    parser = argparse.ArgumentParser(prog="tool")
    parser.add_argument("items", nargs="*")
    args = parser.parse_args(argv)
    for item in args.items:
        print(f"item: {item}")
    print(f"count: {len(args.items)}")
    return 0
'''

_CLI_FIXED = _CLI_BUGGY.replace("import argparse\n", "import argparse\nimport json\n").replace(
    '    parser.add_argument("items", nargs="*")\n',
    '    parser.add_argument("items", nargs="*")\n    parser.add_argument("--json", action="store_true")\n',
).replace(
    '    for item in args.items:\n        print(f"item: {item}")\n    print(f"count: {len(args.items)}")\n',
    '    if args.json:\n        print(json.dumps({"items": args.items, "count": len(args.items)}))\n        return 0\n'
    '    for item in args.items:\n        print(f"item: {item}")\n    print(f"count: {len(args.items)}")\n',
)

_CLI_TEST = '''import json

from tool.cli import main


def test_plain_output_is_unchanged(capsys):
    assert main(["a", "b"]) == 0
    assert capsys.readouterr().out == "item: a\\nitem: b\\ncount: 2\\n"


def test_json_output(capsys):
    assert main(["--json", "a", "b"]) == 0
    assert json.loads(capsys.readouterr().out) == {"items": ["a", "b"], "count": 2}


def test_json_with_no_items(capsys):
    assert main(["--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"items": [], "count": 0}
'''

_CACHE_CONFIG = '''DEFAULT_TTL = 60
'''

_CACHE_INIT = '''from cachelib.config import DEFAULT_TTL


class Cache:
    def __init__(self, ttl=DEFAULT_TTL):
        self.ttl = ttl
'''

_CACHE_README = '''# cachelib

一个很小的缓存库。

默认 TTL 是 60 秒，不传参数时等价于：

```python
cache = Cache(ttl=60)
```
'''

_CACHE_README_FIXED = _CACHE_README.replace("60 秒", "300 秒").replace("ttl=60", "ttl=300")

_CACHE_TEST = '''from cachelib import Cache
from cachelib.config import DEFAULT_TTL


def test_default_ttl_is_five_minutes():
    assert DEFAULT_TTL == 300
    assert Cache().ttl == 300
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
    LiveCase(
        case_id="fix_behind_noisy_output",
        task="tests/ 里有失败的测试。修复 ledger 里的 bug 让它们全部通过，不要修改测试和 conftest.py。",
        fixtures=(
            ("conftest.py", _NOISY_CONFTEST),
            ("ledger/__init__.py", ""),
            ("ledger/balance.py", _BALANCE_BUGGY),
            ("tests/test_balance.py", _BALANCE_TEST),
        ),
        checks=(PytestCheck(),),
        protected=("tests/test_balance.py",),
        solution=(("ledger/balance.py", _BALANCE_FIXED),),
    ),
    LiveCase(
        case_id="implement_from_spec",
        task="在 slugs/core.py 里实现 slugify，行为以该文件的文档字符串和 tests/ 为准。不要修改测试。",
        fixtures=(
            ("slugs/__init__.py", ""),
            ("slugs/core.py", _SLUG_SPEC),
            ("tests/test_slugs.py", _SLUG_TEST),
        ),
        checks=(PytestCheck(),),
        protected=("tests/test_slugs.py",),
        solution=(("slugs/core.py", _SLUG_IMPL),),
    ),
    LiveCase(
        case_id="rename_across_files",
        task="把 billing.totals 里的函数 calc 改名为 compute_total，并更新所有调用处。"
             "不要保留旧名字的别名，不要修改测试。",
        fixtures=(
            ("billing/__init__.py", ""),
            *_BILLING_SOURCES,
            ("tests/test_billing.py", _BILLING_TEST),
        ),
        checks=(PytestCheck(), *(FileNotContains(path, "calc") for path, _text in _BILLING_SOURCES)),
        protected=("tests/test_billing.py",),
        solution=tuple((path, text.replace("calc", "compute_total")) for path, text in _BILLING_SOURCES),
    ),
    LiveCase(
        case_id="locate_hidden_bug",
        task="tests/ 里有一个失败的测试，原因不在 svc/app.py 本身。找到并修复，不要修改测试。",
        fixtures=(
            ("svc/__init__.py", ""),
            ("svc/app.py", _SVC_APP),
            ("svc/handlers.py", _SVC_HANDLERS),
            ("svc/models.py", _SVC_MODELS),
            ("svc/storage.py", _SVC_STORAGE),
            ("svc/settings.py", _SVC_SETTINGS_BUGGY),
            ("svc/util.py", _SVC_UTIL),
            ("tests/test_app.py", _SVC_TEST),
        ),
        checks=(PytestCheck(),),
        protected=("tests/test_app.py",),
        solution=(("svc/settings.py", _SVC_SETTINGS_FIXED),),
    ),
    LiveCase(
        case_id="extract_shared_helper",
        task="notify 包里三个模块各有一段相同的收件人规范化逻辑。把它提取到 notify/common.py 的 "
             "normalize_recipient(value) 里，三个模块都改为调用它。行为不能变，不要修改测试。",
        fixtures=(
            ("notify/__init__.py", ""),
            *_NOTIFY_PRISTINE,
            ("tests/test_notify.py", _NOTIFY_TEST),
        ),
        checks=(PytestCheck(), FileContains("notify/common.py", "def normalize_recipient("),
                *(FileNotContains(path, '" ".join(') for path, _text in _NOTIFY_PRISTINE),
                *(FileContains(path, "normalize_recipient(") for path, _text in _NOTIFY_PRISTINE)),
        protected=("tests/test_notify.py",),
        solution=(("notify/common.py", _NOTIFY_COMMON), *_NOTIFY_REFACTORED),
    ),
    LiveCase(
        case_id="three_independent_bugs",
        task="tests/ 里有多个失败的测试，分别由三个互不相关的 bug 引起。全部修复，不要修改测试。",
        fixtures=(
            ("inv/__init__.py", ""),
            ("inv/pricing.py", _PRICING),
            ("inv/rates.py", _RATES_BUGGY),
            ("inv/stock.py", _STOCK),
            ("inv/thresholds.py", _THRESHOLDS_BUGGY),
            ("inv/labels.py", _LABELS),
            ("inv/formats.py", _FORMATS_BUGGY),
            ("tests/test_pricing.py", _PRICING_TEST),
            ("tests/test_stock.py", _STOCK_TEST),
            ("tests/test_labels.py", _LABELS_TEST),
        ),
        checks=(PytestCheck(), FileContains("inv/pricing.py", "as_fraction("),
                FileContains("inv/stock.py", "at_or_below("), FileContains("inv/labels.py", "join_fields(")),
        protected=("tests/test_pricing.py", "tests/test_stock.py", "tests/test_labels.py"),
        solution=(("inv/rates.py", _RATES_FIXED), ("inv/thresholds.py", _THRESHOLDS_FIXED),
                  ("inv/formats.py", _FORMATS_FIXED)),
    ),
    LiveCase(
        case_id="add_cli_flag",
        task="给 tool/cli.py 加一个 --json 选项：给出时把结果以 JSON 对象输出（键见 tests/），"
             "不给时输出保持不变。不要修改测试。",
        fixtures=(
            ("tool/__init__.py", ""),
            ("tool/cli.py", _CLI_BUGGY),
            ("tests/test_cli.py", _CLI_TEST),
        ),
        checks=(PytestCheck(),),
        protected=("tests/test_cli.py",),
        solution=(("tool/cli.py", _CLI_FIXED),),
    ),
    LiveCase(
        case_id="sync_docs_after_change",
        task="把 cachelib 的默认 TTL 从 60 秒改成 300 秒，并同步更新 README.md 里提到默认值的地方。不要修改测试。",
        fixtures=(
            ("cachelib/__init__.py", _CACHE_INIT),
            ("cachelib/config.py", _CACHE_CONFIG),
            ("README.md", _CACHE_README),
            ("tests/test_config.py", _CACHE_TEST),
        ),
        checks=(PytestCheck(), FileContains("README.md", "300"), FileNotContains("README.md", "默认 TTL 是 60 秒"),
                FileNotContains("README.md", "ttl=60")),
        protected=("tests/test_config.py",),
        solution=(("cachelib/config.py", _CACHE_CONFIG.replace("60", "300")),
                  ("README.md", _CACHE_README_FIXED)),
    ),
))
