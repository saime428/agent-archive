# 设计：真实模型基线评测（Live Baseline Eval）

- 日期：2026-11-29
- 状态：已批准（2026-11-29）；实施计划见 [plans/2026-11-29-live-baseline-eval.md](../plans/2026-11-29-live-baseline-eval.md)
- 依据：[开源 agent 横向对比与可借鉴项](../../open-source-agent-comparison-2026-11-29.md) 第 5.1 节第 0 条
- 相关：[Phase 3D 小而稳定的 Eval](2026-07-25-phase3-stable-eval-design.md)（本切片不改动它）

## 目标

增加一条用真实模型跑的小任务集，量出当前 agent 循环的完成率、步数、token 用量和缓存命中率，并把第一份结果记录下来，作为后续循环层改造（标准消息对、步数放开、输出落盘、run 内压缩）的对照基线。

为什么现在做：上述改造都会改变模型每一步看到的内容。没有基线，改完之后无法判断是变好还是变坏。

它是一把尺子，不是门禁。现有的 `agent eval run`（4 个 FakeLLM 用例）继续作为离线确定性门禁，行为不变。

## 约束

- 不改 `run_once`、`summary` 和任何 Tool 的行为。尺子不能改变被量的东西。
- 不进 pytest，不进 CI，不在任何默认流程里自动触发。只有显式命令才会调用真实模型。
- 无人值守放行的范围由用户在 2026-11-29 分两次确定，见“方案选择”。
- Windows 是第一运行环境：不依赖 shell、符号链接或 Docker。
- 报告里不保存 prompt、模型输出全文、环境变量或密钥。

## 方案选择

### 放行方式（用户决定）

真实任务要写文件、跑测试，而没有审批处理器时 `run_once` 会以 `APPROVAL_REQUIRED` 结束。三个方案：

| 方案 | 做法 | 取舍 |
| --- | --- | --- |
| A. 受限自动批准 | 只在一次性的尝试目录里自动批准写文件和命令。评测程序自己跑测试判对错 | 能量到“改完跑测试再修”的完整回路。代价是在本机无人值守地执行模型改过的代码，靠命令准入策略、路径检查和超时兜底，不是 OS 沙箱 |
| B. 只读加文件断言 | 不放行任何命令，只看文件内容和最终回答 | 最安全，但量不到回路里最受步数上限和输出截断影响的那一段 |
| C. 放进容器 | 整个评测在 Docker 里跑 | 隔离最强，但新增依赖和一套启动逻辑 |

**选定 A。** 这是对“不开放无人值守高风险审批”这条护栏的一个显式例外，边界见“安全边界”一节。

### 命令范围（用户决定）

现有代码里，命令准入检查发生在审批之后（审批在 `core/loop.py:980`，准入在 `tools/shell.py:99`）。审批被拒是终止性的，准入被拒是可恢复的。所以评测里“拒绝一条命令”会直接结束这次尝试，模型没有改正的机会。两个方案：

| 方案 | 做法 | 取舍 |
| --- | --- | --- |
| 批准默认准入的全部 | 所有 `run_command` 都批准，由工具自己的准入策略把关，且不额外放宽 `allowed_commands`。能执行的只有默认安全集合：`pytest`、`python -m pytest`、`python -c`、`rg`、只读 git。其余命令照常得到可恢复的 `POLICY_DENIED` | 等同于用户对每条准入命令都点批准，量出的数最接近日常使用。`python -c` 能执行任意代码，但 pytest 跑模型写的测试文件已经等价于此 |
| 维持窄范围 | 只批准 `pytest`、`python -m pytest`、`rg` | 范围最小，但模型一发出 `python -c` 或 `git status` 就结束尝试，失败数偏高；以后再放宽就不能和基线直接对比 |

**选定“批准默认准入的全部”。**

### 其余几项（设计者的判断，评审时可以推翻）

- **任务来源：自带小工作区的合成任务。** 没有选“本仓库历史提交”，因为全量 pytest 有 988 个用例，而 `run_command` 的超时上限是 120 秒。没有选公共基准的子集，因为它们需要容器和各自的运行环境。
- **用例定义：Python 字面量。** 和现有 `_REFERENCE_CASES` 一致，放在独立模块里。没有选“目录加包数据”，因为用例里有故意失败的测试文件，放在源码树里可能被仓库自己的 pytest 收集，还要改打包配置。
- **用量采集：client 上的 `last_usage` 加评测侧的包装器。** 没有选“把 usage 穿过 `run_once` 写进 summary”，那是后续“用量统计”切片的事，而且会改动被量的循环。
- **用量采集覆盖两个适配器。** 工作区当前的日常配置走 Anthropic 适配器，只采集 OpenAI 兼容适配器的话，基线里 token 和缓存命中率会全空。
- **验证和预检用同一个解释器。** 都用 shell Tool 启动 `python` 时实际得到的那个解释器：Windows 上是运行 agent 的解释器，其他平台是 PATH 上解析出的 `python`。pytest 只在 `dev` 可选依赖里，两个解释器不一致时，环境问题会被记成模型失败。
- **pytest 配置文件一律视为受保护。** 否则模型可以靠新增 `conftest.py` 或改 `pytest.ini` 跳过测试得分。
- **中途中止也写报告。** 标记为未完成，退出码 1。

## 命令

```text
agent eval live [--cwd <workspace>] --yes
                [--repeat N] [--only <case-id>]... [--max-iterations N] [--label TEXT]
```

- `--yes`：必须显式给出。缺少时只打印将要做的事（provider、model、用例数、重复次数、模型调用次数上限、安全提示），不创建目录、不调用模型，退出码 2。
- `--repeat`：每个用例跑几次，1–5，默认 3。
- `--only`：只跑指定用例，可重复。未知的 id 报错退出 2。
- `--max-iterations`：1–200，原样传给 `run_once(max_iterations=...)`。不给时用 `auto` 模式的默认值（当前是 10）。用途是回答“失败是因为步数上限，还是给够步数也做不成”。
- `--label`：给这次运行起名，写进报告，最长 64 个字符，只允许字母、数字、点、下划线和连字符。

退出码：

| 情况 | 退出码 | 报告 |
| --- | --- | --- |
| 全部尝试跑完 | 0（与通过率无关） | 完整 |
| 用户中断（Ctrl+C，或某次尝试以 `cancelled` 结束） | 1 | 已完成的部分，标记 `aborted` 和原因 |
| 第一次尝试以 `provider_error` 结束 | 1 | 同上 |
| 尝试循环里出现意外异常（例如进度输出失败） | 1 | 已完成的部分，`aborted` 记为 `error` |
| 评测程序自身失败（存储、报告发布） | 1 | 可能没有 |
| 预检或参数错误 | 2 | 不写任何文件 |

传入 `RunControl` 后，循环会把 Ctrl+C 转成正常返回的 `cancelled`（`core/loop.py:235`），所以评测程序必须自己检查这个终态并停下，不能接着跑下一次尝试。一次尝试的运行以 `cancelled` 结束后，即使随后的判定或 trace 读取出错，这次尝试的终态仍记为 `cancelled`，否则 Ctrl+C 之后评测还会接着跑。

报告在每次尝试结束后都发布一次，`aborted` 记为 `incomplete`；走到收尾时再发布一次，把它改成上表对应的值（全部跑完时为空）。进程被杀或断电时，磁盘上留下的是最后一次带 `incomplete` 的快照，已经花钱跑出来的结果不会整份丢失。

## 预检

以下任一不满足，则不创建目录、不调用模型，退出码 2，并说明原因：

- 有效配置里的 provider 不是 `fake`。
- 该 provider 需要密钥时，密钥存在。
- 能构造出 provider 的 client（例如 OpenAI 兼容 provider 配了 `base_url`）。
- 能启动 `python`，且用它执行 `-m pytest --version` 成功。解析方式和 shell Tool 启动命令的方式相同：把 `python` 交给 shell Tool 的 `launch_argv`，再用 `subprocess` 启动（不经 shell），让它报出自己的 `sys.executable`。解析结果在本次评测内固定下来，判定时用的也是它。
  `launch_argv` 在 Windows 上把裸 `python`（或 `python.exe`）换成运行 agent 的解释器（`sys.executable`）；其他平台不改，由 PATH 解析，已激活的 venv 照常生效。Windows 要换，是因为 `CreateProcess` 先搜父进程映像所在的目录：在 venv 里，裸 `python` 启动的是 venv 的基础解释器，没有 venv 里装的包，和 PATH 上排第一的也不是同一个。
  不用 `shutil.which`：它给出的是 PATH 上排第一的 `python`，在 Windows 上不是模型发出的 `python -m pytest` 实际启动的那个。判定必须和模型的命令用同一个解释器、同一个 pytest。

## 运行配置

用例以工作区的有效配置为底（`load_config`），这样量到的是用户平时实际使用的 provider 和模型。

- **沿用有效配置**：`provider`、`model`、`base_url`、密钥环境变量名、`native_tools`、`default_skills`、`max_consecutive_errors`。
- **固定**：`mode="auto"`、`sandbox="workspace-write"`、`approval="risky-confirm"`、`dry_run=False`；关闭联网搜索、电脑文件读取、终端、hooks、memory 自动写入；`allowed_commands` 为空；不启动 MCP runtime；不传入历史上下文。
- **每次尝试的总时限**：900 秒，通过 `RunControl` 传入。
- **执行顺序**：按用例定义顺序，每个用例的各次尝试依次执行，不并行。

每次尝试使用全新的工作区，因此没有 memory 可检索，也没有 `AGENTS.md`（除非用例自带）。项目级的 skill 同样不存在，只有内置 skill 能加载。配置的 `default_skills` 和实际加载的不一致时，CLI 打印一行警告；报告头的 `skills` 记录实际加载的。

## 存储

```text
<workspace>/.agent/evals/live_<12 位十六进制>/
  report.json
  cases/<case-id>/a<n>/               # 第 n 次尝试的工作区
    <用例文件>
    pytest.ini                         # 评测程序写入，见下
    .agent/runs/<run-id>/              # 真实的 summary 和 tool trace
```

- 目录名刻意取短。尝试工作区里还要再建 `.agent/runs/<run-id>/snapshots/...`，在 Windows 上路径过长会失败。
- 目录的创建和校验沿用 3D 的规则：必须是本地真实目录，拒绝 link 和 reparse point。
- 报告用 `_user_store.atomic_replace_json` 发布，上限 1 MiB，schema 为 `agent-live-eval-v1`。
- 每个尝试工作区都写入一个 `pytest.ini`，内容是 `[pytest]` 加一行 `pythonpath = .`（用例自带时不覆盖）。原因有两个：外层仓库的 `pyproject.toml` 有 pytest 配置，不这样做的话，嵌套目录里的 pytest 会把外层仓库当作 rootdir；`pythonpath = .` 让模型无论用 `pytest` 还是 `python -m pytest` 都能导入用例里的包。

## 用例

### 定义

每个用例包含：

- `case_id`、`task`（中文任务描述，代码标识符用英文）。
- `fixtures`：`(相对路径, 内容)` 的元组。
- `protected`：不允许被修改的相对路径，通常是测试文件。
- `checks`：判定规则，见下。
- `solution`：参考解，形式同 `fixtures`，只用于离线自检，永远不进入任何 prompt。

用例文件的约束：只依赖标准库和 pytest；每个用例不超过 10 个文件，每个文件不超过 20,000 字符；用例自带的测试在 10 秒内跑完；不访问网络；不依赖外层仓库；路径在 Windows 上合法。

### 判定规则

共四种，一个用例可以组合多条，全部通过才算通过：

- `pytest`：评测程序自己在尝试工作区里执行 `[<预检解析出的 python>, "-m", "pytest", "-q", "-p", "no:cacheprovider"]`，时限 120 秒，退出码为 0 即通过。命令是固定的，不来自模型。子进程环境里设 `PYTHONIOENCODING=utf-8`，让输出能按 UTF-8 解码；它只影响标准流的编码，不改 `open()` 的默认编码，所以不会让判定结果和模型自己跑出来的不一样。不通过时的说明先对完整输出脱敏，再取末尾 2,000 字符；顺序反过来的话，被截断处切开的密钥会漏过脱敏。
- `file_contains(path, text)` 和 `file_not_contains(path, text)`。
- `final_matches(regex)`：匹配 `done.final`；终态不是 `done` 时不通过。

判定在 `run_once` 返回后执行，无论终态是什么都执行。

判定之前先做受保护检查，任何一项不满足，这次尝试直接判为不通过，原因记为 `protected_file_modified`：

- `protected` 里的每个路径，字节和原始内容相同。
- 尝试工作区内所有会影响 pytest 配置的文件，和运行开始时的状态一致：原有的没被改动或删除，也没有新增。名单是 `conftest.py` 加上 pytest 自己会查找的全部配置文件名：`pytest.toml`、`.pytest.toml`、`pytest.ini`、`.pytest.ini`、`pyproject.toml`、`tox.ini`、`setup.cfg`。前两个是 pytest 9 新增的，优先级高于评测写入的 `pytest.ini`，漏掉它们的话，新建一个 `pytest.toml` 就能让判定失效。文件名比较不区分大小写：在 Windows 的文件系统上，`PYTEST.INI` 就是 `pytest.ini`。

这两条防的是“图省事改测试”，不防蓄意对抗（例如在被测模块里给 pytest 打补丁，或者在工作区根目录放一个 `pytest.py` 顶替真正的 pytest）。

### 首版的十个用例

每个用例的具体文件内容由实现者编写。下表规定意图、判定方式和它对哪项后续改造敏感。

| id | 任务形状 | 判定 | 设计上敏感于 |
| --- | --- | --- | --- |
| `trace_call_chain` | 只读：跨 3 个模块追一条调用链，回答最终返回的字符串 | `final_matches` | 检索效率 |
| `fix_off_by_one` | 单文件单 bug，测试给出明确断言 | `pytest`；测试受保护 | 基本回路 |
| `fix_behind_noisy_output` | 同上，但 `conftest.py` 在会话开始时通过 pytest 的 terminal reporter 写出 3,000 行、约 6 万字符的日志，失败信息在输出末尾 | `pytest`；测试受保护 | 输出截断方向 |
| `implement_from_spec` | 按 docstring 和已有测试新增一个函数 | `pytest`；测试受保护 | 写新代码 |
| `rename_across_files` | 给一个函数改名，定义加 4 处调用分布在 4 个文件里，其中一个文件有两处调用 | `pytest` 加 `file_not_contains` 旧名 | 多文件编辑；补丁多处匹配 |
| `locate_hidden_bug` | 8 个文件的小包，bug 在不显眼的配置解析里 | `pytest`；测试受保护 | 搜索与定位 |
| `extract_shared_helper` | 把三处重复逻辑提取成一个共享函数 | `pytest` 加文件断言 | 是否记得先前读到的内容 |
| `three_independent_bugs` | 三个互不相关的 bug，各藏在离被测模块一层导入之外的辅助模块里；逐个读文件的做法需要 12–15 步 | `pytest` 加三条 `file_contains`（被测模块里仍有对辅助函数的调用；只拦得住删掉调用的绕法，保留调用的调用方补偿拦不住）；测试受保护 | 步数上限（概率性，见下） |
| `add_cli_flag` | 给一个 argparse 小工具加 `--json` 输出 | `pytest`；测试受保护 | 写新代码并遵循现有约定 |
| `sync_docs_after_change` | 改一个默认值，并同步 README 里的示例 | `pytest` 加 `file_contains` | 多目标任务 |

`three_independent_bugs` 是步数上限的探针：按系统提示引导的做法（列目录、逐个读文件、改、跑测试）需要 12–15 步，在当前 10 步上限下预期经常碰到上限。

它只是概率性的探针，不是保证。agent 有一步读多个文件或改多个文件的手段：`search_files` 会返回所有文件的匹配行，`python -c` 在默认准入集合里。所以小用例规定不了步数下限。模型走这类捷径在上限内完成，本身就是基线要量的东西。

因此，判断步数上限是否构成约束，可靠的依据是默认运行和 `--max-iterations 30` 运行在全部用例上的对比（终态分布和 `checks_passed` 的变化），不是这一个用例的通过与否。

另外，那三条 `file_contains` 对被测 agent 不可见：任务文本只说修复 bug。把修复内联进调用方并删掉辅助函数调用的做法，测试会通过，但用例记为 `done_but_failed`。这类失败和步数上限无关，读结果时要看是哪条检查没过。

除它之外，其余用例都应当能在 8 步以内由一条合理的轨迹完成。

## 安全边界

这一节是对两项用户决定的具体化。

- **写入只发生在尝试工作区内。** 沙箱根就是尝试工作区。`write_file`、`apply_patch`、`write_markdown_report` 自动批准；沙箱原有的路径限制和受保护目录照常生效。
- **命令全部批准，由准入策略把关。** `run_command` 自动批准，随后由 `tools/shell.py` 现有的准入策略检查，`allowed_commands` 为空。因此实际能执行的只有默认安全集合：`pytest`、`python -m pytest`、`python -c`、`rg`、只读 git。shell 包装器、网络命令、危险命令和其他一切命令得到可恢复的 `POLICY_DENIED`，模型可以换做法，和日常行为一致。
- **其余动作一律拒绝。** 审批处理器只认上面四个内置动作名，遇到其他需要审批的动作（例如将来新增的工具）就拒绝。没有 MCP runtime；联网搜索在配置里关闭。
- **子进程不继承工作区密钥。** `load_workspace_secrets` 会把 `.agent/secrets.env` 里的所有键写进进程环境。评测进程在构造好 LLM client 之后，把这些键和配置里的两个密钥环境变量名从自身环境中移除，再开始跑用例。评测是一次性的 CLI 进程，这样做不影响其他入口。
- **每次调用都要显式同意。** 没有 `--yes` 不运行；运行前打印一行提示，说明会在哪个目录里不经确认地执行模型修改过的代码，并且这不是沙箱：代码以用户的 OS 权限运行，能访问文件和网络。

已知并接受的剩余风险：

- 模型写的代码以当前用户的 OS 权限运行。它可以读到用户能读的任何文件，包括尝试工作区上方五级的 `.agent/secrets.env`，也可以自己发起网络连接。清理环境变量挡不住这一点。
- 缓解依据只有一条：用例内容由本仓库提供，评测中没有联网搜索、MCP 或外部文档这类注入来源，模型没有理由去读密钥。这是概率上的理由，不是隔离。
- 清理的只是工作区 `secrets.env` 里的键和配置里的两个密钥变量。用户 shell 环境里原有的其他凭据（别的服务的 token 等）不在清理范围内，模型运行的代码会继承它们。
- 只读 git 会看到外层仓库的状态。用例不依赖 git。

## 用量采集

- `OpenAICompatClient`（`DeepSeekClient` 是它的子类）和 `AnthropicClient` 在每次成功的非流式调用后，把响应里的 `usage` 对象记到实例属性 `last_usage` 上；响应里没有或不是对象时记为 `None`。流式路径把它置为 `None`。
- 评测侧用一个包装器包住 client：转发 `chat` 和（存在时）`chat_tools`，不暴露流式方法；每次调用后读取 `last_usage` 并累加，同时计数模型调用次数。
- 归一化成三个数：

| 归一化字段 | OpenAI 风格 | Anthropic 风格 |
| --- | --- | --- |
| `prompt_tokens` | `prompt_tokens` | `input_tokens` 加 `cache_creation_input_tokens` 加 `cache_read_input_tokens` |
| `completion_tokens` | `completion_tokens` | `output_tokens` |
| `cached_tokens` | `prompt_cache_hit_tokens`，没有则取 `prompt_tokens_details.cached_tokens` | `cache_read_input_tokens` |

- 拿不到用量时记为空，不记为 0，并在该次尝试上标记 `usage_available: false`。
- Anthropic 适配器目前不发送 `cache_control`，所以它的缓存命中率预期接近 0。这是基线应当如实反映的现状，不在本切片里修。

## 记录的内容

**每次尝试：**

- `case_id`、`attempt`、`run_id`、相对的 summary 路径、`duration_ms`。
- `terminal`：`done`、`ask_user`、`iteration_limit`、`consecutive_errors`、`invalid_model_response`、`provider_error`、`approval_denied`、`timed_out`、`cancelled`、`error:<CODE>`、`harness_error` 之一。
- `checks_passed`：判定规则全部通过（与终态无关）。
- `passed`：`terminal == "done"` 且 `checks_passed`。
- `done_but_failed`：`terminal == "done"` 且判定未通过。
- `model_calls`、`tool_calls`（不含 `done` 和 `ask_user`）、`errors`（error observation 数）、`repairs`（模型输出解析失败的次数；每次失败触发一次修复提示，最后一次不可修复的失败也计入）。
- `prompt_tokens`、`completion_tokens`、`cached_tokens`、`usage_available`。
- 自动批准的写入数和命令数；被准入策略拒绝的命令数，以及这些命令的前两个 token（最多列 8 条），便于看出模型想跑什么。
- 各条判定的结果，以及不通过时有界、脱敏的说明（pytest 取输出末尾 2,000 字符）。
- `failure_detail`：第一条未通过判定的名字，加上它的说明的末尾 200 字符。pytest 的结论在输出末尾，CLI 的进度行也只显示得下这么多；完整的说明在各条判定的结果里。

`passed` 和 `checks_passed` 分开记，是为了看出“活干完了，但没来得及说 done 就用完了步数”这种情况。

**每个用例：** 尝试次数、`passed` 次数、`checks_passed` 次数。

**汇总：** 尝试总数、`passed` 数和比例、`checks_passed` 数、`done_but_failed` 数、终态分布、模型调用和 Tool 调用的总数与均值、三项 token 总数、缓存命中率（`cached_tokens / prompt_tokens`）、总耗时。token 总数和缓存命中率只统计 `usage_available` 的尝试，并记下这样的尝试有几次（`usage_attempts`）；一次都没有时为空。个别调用失败不该让整份报告的用量变空，但读数时要看 `usage_attempts` 占尝试总数的多少。

**报告头：** schema 版本、eval id、创建时间、`label`、`aborted` 及原因、`agent` 版本号、代码修订（对包所在目录执行 `git rev-parse --short HEAD`，并标记工作区是否有未提交改动；取不到则为空）、provider、model、`native_tools`（实际生效的值：配置开启且 provider 支持）、`mode`、实际生效的步数上限、`max_consecutive_errors`、实际加载的 skill 名称、`repeat`、`selected_cases`（选中的用例 id 列表，和 `repeat` 一起可以算出计划内应有多少次尝试，用来判断报告是否被截断）、`cases_digest`（选中用例定义的 SHA-256 的前 16 位十六进制；两份报告的值不同，说明用例定义变过，通过率不能直接比）、`python_version` 和 `pytest_version`（判定所用解释器和 pytest 的版本，取不到为空）。不记录 `base_url`，也不记录解释器路径（路径里有用户名；CLI 在运行前把它打印出来）。

CLI 每次尝试输出一行有界文本，每个用例一行通过次数，最后是汇总和报告的相对路径。

## 如何读结果

- 默认配置是 10 个用例各跑 3 次，共 30 次尝试。这个样本量下，通过率的 95% 区间大约是正负 18 个百分点。所以总通过率只能当粗筛。
- 更可靠的信号是：某个用例在 0/3 和 3/3 之间翻转；终态分布的变化（比如 `iteration_limit` 从多数变成少数）；每次通过所用的模型调用数和 token 数。
- 模型和 provider 会随时间漂移。比较两次结果时，两次运行应当相隔不久；隔得久了要重跑基线。
- 评测里的批准等同于“用户对每条准入命令都点批准”。真实使用中用户偶尔会拒绝，那种情况不在这份基线的覆盖范围内。

## 验收

离线（进 pytest，不调用真实模型）：

- **用例自检**：每个用例在原始文件上判定不通过，套用 `solution` 后判定通过；`protected` 路径都存在；id 唯一且合法。
- **评测程序**（用脚本化的 FakeLLM 驱动）：
  - 写入被批准；默认准入的命令被批准并执行。
  - 准入策略拒绝的命令得到可恢复错误，尝试继续。
  - 未知的需审批动作被拒绝，终态为 `approval_denied`。
  - 改动受保护文件、新增 `conftest.py`、改写 `pytest.ini`，都记为 `protected_file_modified`。
  - 能正确区分 `iteration_limit`、`done_but_failed`，以及“判定通过但终态不是 done”。
- **用量**：两个适配器的非流式调用都记录 `last_usage`；两种风格的归一化正确；包装器正确累加；没有用量时为空而不是 0。
- **密钥**：用例运行期间，进程环境里没有 `secrets.env` 加载的任何键。
- **预检和开关**：缺 `--yes`、provider 为 `fake`、缺密钥、解析不到可用的 `python -m pytest` 时，退出 2 且不写任何文件。
- **中止**：某次尝试以 `cancelled` 结束，或第一次尝试以 `provider_error` 结束时，不再跑后续尝试，写出带 `aborted` 标记的报告，退出 1。尝试循环里出现意外异常时，报告的 `aborted` 是 `error`。每次尝试结束后磁盘上都有一份带 `incomplete` 的报告。
- **解释器**：预检解析出的解释器是 shell Tool 启动 `python` 得到的那个（Windows 上是运行 agent 的解释器），不是 `shutil.which` 的结果；报告头记录它的版本和 pytest 的版本。
- **用量汇总**：一次没有用量的尝试不会让 token 总数变空；`usage_attempts` 记下统计了几次。
- **报告**：原子发布、大小有界、失败说明脱敏；link 或 reparse 的存储目录被拒绝。
- **不回归**：`agent eval run` 的确定性 signature 测试照常通过；全量 pytest 通过。

真实运行（人工，结果记入 `docs/verification/live-baseline-eval.md`）：

- 用日常使用的 provider 和模型跑一次默认配置，再跑一次 `--max-iterations 30`。
- 把两次的报告头、每个用例的通过次数、终态分布、token 和缓存命中率抄进验收文档。`.agent/` 不进 git，这份文档就是基线本身。

文档：README 增加这条命令的说明，并在 Safety Model 里写明这个例外；CHANGELOG 记录。

## 非目标

- 质量门禁、CI 接入、通过率阈值。
- 无解任务和“是否如实承认做不到”的评测。现有协议里，模型只能通过 `done` 给出文字结论，要判断它是在报告成功还是报告失败，需要 `done` 增加结构化的成功标志，或者引入模型裁判，两者都超出本切片。
- 公共基准（SWE-bench、Terminal-Bench）、模型排行、LLM 裁判。
- 两份报告的自动对比命令、历史趋势存储、Workbench 界面。
- 并行执行、失败重试、用户自定义用例。
- 以货币计的成本（价格会变，只记 token）。
- 流式路径的用量采集；把用量写进 run summary；给 Anthropic 适配器加 `cache_control`。
- 长上下文用例。在 10 步上限下触发不了压缩，等步数放开后再加。
- OS 级隔离。

## 留给实现者

- 十个用例的具体文件内容和参考解。
- `eval.py` 里现有私有辅助函数的复用方式（导入或上移为共享）。
- 报告字段的确切命名（上文列出的含义不能少）和 CLI 的输出格式。
- 测试文件的组织，以及版本号和 CHANGELOG 的写法，按仓库惯例。
