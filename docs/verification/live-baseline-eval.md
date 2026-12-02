# 实时基线评测验收记录

- 日期：2026-12-02
- 状态：已完成（首份基线）
- 设计：[`2026-11-29-live-baseline-eval-design.md`](../superpowers/specs/2026-11-29-live-baseline-eval-design.md)
- 计划：[`2026-11-29-live-baseline-eval.md`](../superpowers/plans/2026-11-29-live-baseline-eval.md)
- 背景：[13 个开源 agent 的对比与可借鉴清单](../open-source-agent-comparison-2026-11-29.md)（本文是清单第 0 项）

`.agent/` 不进 git，所以这份文档就是基线本身。以后每做一项循环层的改造，用同样的命令重跑，和这里的数字对比。

## 当前结论

- **步数上限是眼下最主要的约束。** 默认上限 10 步时，30 次尝试通过 16 次；放到 30 步，通过 29 次。
- **默认运行里 8 次撞上限，其中 5 次活已经干完。** 判定通过了，只是没来得及说 `done`。另有 1 次判定通过但以 `invalid_model_response` 结束，所以“判定通过”比“通过”多 6 次。
- **约三成的模型调用花在修复动作格式上。** 默认运行 374 次调用里 127 次是修复，30 步运行 453 次里 135 次。
- **缓存命中率 84%–87%。** DeepSeek 会自动缓存请求前缀，命中率已经在这个水平。
- **模型说 `done` 的时候，判定都通过。** 两次运行的 `done_but_failed` 都是 0。
- **没有命令被准入策略拒绝。** 模型发出的命令都在默认放行的范围内。
- **评测程序自身零错误。** 两次都跑满 30 次尝试，没有 `harness_error`，没有中止。

## 怎么跑的

```powershell
$env:PYTHONPATH = "src"; .\.venv\Scripts\python.exe -m agent.cli eval live --cwd . --yes --label baseline-default
$env:PYTHONPATH = "src"; .\.venv\Scripts\python.exe -m agent.cli eval live --cwd . --yes --max-iterations 30 --label baseline-30-steps
```

- **代码**：`feat/live-baseline-eval` 分支的 `c167765`，工作区干净。
- **shell 状态**：仓库根目录，没有激活 venv，和 `start-agent.cmd` 启动 agent 的方式一致。这时模型发出的裸 `pytest` 找不到可执行文件，只有 `python -m pytest` 能跑。激活 venv 之后步数和错误数会变。
- **环境变量**：启动前从进程环境里移除了本机代理变量和与评测无关的第三方凭据。provider 的密钥来自工作区的 `.agent/secrets.env`。
- **解释器**：模型的 `python` 和判定用的是同一个，即仓库 venv 的解释器。
- **时间**：两次运行前后相接，第二次在第一次结束约半分钟后启动。
- **冒烟**：正式运行之前先跑过一次 `--only fix_off_by_one --repeat 1`，通过。

## 报告头

| 字段 | 默认步数 | 30 步 |
| --- | --- | --- |
| `eval_id` | `live_f037fe134f24` | `live_811b408780fe` |
| `created_at`（UTC） | 2026-12-02T15:34:18 | 2026-12-02T15:50:37 |
| `label` | `baseline-default` | `baseline-30-steps` |
| `aborted` | 空 | 空 |
| `agent_version` | 2.2.0 | 2.2.0 |
| `code_revision` / `code_dirty` | `c167765` / 否 | `c167765` / 否 |
| `provider` / `model` | `deepseek` / `deepseek-flash` | 同左 |
| `native_tools` | 否（JSON 动作协议） | 同左 |
| `mode` | `auto` | `auto` |
| `max_iterations` | 10 | 30 |
| `max_consecutive_errors` | 3 | 3 |
| `skills` | `code-dev` | `code-dev` |
| `repeat` | 3 | 3 |
| `selected_cases` | 全部 10 个 | 全部 10 个 |
| `cases_digest` | `2dcc179c6c00284c` | `2dcc179c6c00284c` |
| `python_version` / `pytest_version` | 3.13.13 / 9.1.1 | 3.13.13 / 9.1.1 |

## 每个用例

`通过` 是终态为 `done` 且判定通过的次数，`判定通过` 不看终态。最后一列是 30 步运行里三次尝试各自的 Tool 调用数。

| 用例 | 默认：通过 | 默认：判定通过 | 默认：终态 | 30 步：通过 | 30 步：判定通过 | 30 步：Tool 调用 |
| --- | --- | --- | --- | --- | --- | --- |
| `trace_call_chain` | 2/3 | 2/3 | `done` 2，`invalid_model_response` 1 | 3/3 | 3/3 | 6、8、6 |
| `fix_off_by_one` | 3/3 | 3/3 | `done` 3 | 3/3 | 3/3 | 6、7、7 |
| `fix_behind_noisy_output` | 2/3 | 3/3 | `done` 2，`invalid_model_response` 1 | 2/3 | 2/3 | 12、8、5 |
| `implement_from_spec` | 3/3 | 3/3 | `done` 3 | 3/3 | 3/3 | 8、6、7 |
| `rename_across_files` | 0/3 | 2/3 | `iteration_limit` 3 | 3/3 | 3/3 | 10、13、13 |
| `locate_hidden_bug` | 1/3 | 3/3 | `iteration_limit` 2，`done` 1 | 3/3 | 3/3 | 10、10、11 |
| `extract_shared_helper` | 0/3 | 1/3 | `iteration_limit` 1，`ask_user` 1，`invalid_model_response` 1 | 3/3 | 3/3 | 13、15、12 |
| `three_independent_bugs` | 0/3 | 0/3 | `iteration_limit` 2，`invalid_model_response` 1 | 3/3 | 3/3 | 17、17、17 |
| `add_cli_flag` | 3/3 | 3/3 | `done` 3 | 3/3 | 3/3 | 7、7、6 |
| `sync_docs_after_change` | 2/3 | 2/3 | `done` 2，`invalid_model_response` 1 | 3/3 | 3/3 | 9、6、10 |

30 步运行里唯一没通过的是 `fix_behind_noisy_output` 的第 3 次尝试，终态 `invalid_model_response`。

## 汇总

| 指标 | 默认步数 | 30 步 |
| --- | --- | --- |
| 尝试 | 30 | 30 |
| 通过 | 16（53.3%） | 29（96.7%） |
| 判定通过 | 22 | 29 |
| `done_but_failed` | 0 | 0 |
| 终态：`done` | 16 | 29 |
| 终态：`iteration_limit` | 8 | 0 |
| 终态：`invalid_model_response` | 5 | 1 |
| 终态：`ask_user` | 1 | 0 |
| 模型调用：总数 / 均值 | 374 / 12.47 | 453 / 15.10 |
| Tool 调用：总数 / 均值 | 230 / 7.67 | 289 / 9.63 |
| 格式修复（`repairs`）总数 | 127 | 135 |
| `errors` 总数 | 139 | 139 |
| prompt token | 1,080,969 | 1,577,560 |
| completion token | 121,174 | 78,435 |
| cached token | 904,064 | 1,369,344 |
| 缓存命中率 | 83.63% | 86.80% |
| `usage_attempts` | 30/30 | 30/30 |
| 自动批准的写入 / 命令 | 29 / 19 | 53 / 24 |
| 被准入策略拒绝的命令 | 0 | 0 |
| 总耗时 | 947.6 秒 | 595.0 秒 |

## 两次运行的对比

步数放开后翻转的用例有四个：

| 用例 | 默认：通过 | 30 步：通过 | 30 步里实际用的 Tool 调用 |
| --- | --- | --- | --- |
| `rename_across_files` | 0/3 | 3/3 | 10–13 |
| `locate_hidden_bug` | 1/3 | 3/3 | 10–11 |
| `extract_shared_helper` | 0/3 | 3/3 | 12–15 |
| `three_independent_bugs` | 0/3 | 3/3 | 17 |

- 这四个用例在 30 步运行里至少要 10 次 Tool 调用，加上最后的 `done`，10 步之内做不完。
- `locate_hidden_bug` 和 `rename_across_files` 在默认运行里有 4 次是判定已经通过才撞上限的，差的就是说 `done` 的那一步。
- `three_independent_bugs` 按设计是步数上限的探针。它在默认运行里 0/3、30 步运行里 3/3，三次都用了 17 次 Tool 调用。
- 其余六个用例在两次运行里的通过次数相差不超过 1，属于抖动范围。

## 其他观察

- **每次尝试几乎都有格式修复。** 60 次尝试里只有 1 次修复数为 0，其余在 1 到 7 之间。冒烟那次的轨迹里，四次修复分别是：第一条回复不是合法 JSON，`apply_patch` 两次缺字段，`run_command` 一次缺字段。
- **`invalid_model_response` 从 5 次降到 1 次。** 样本太小，不能据此说它和步数上限有关。
- **默认运行里有一次失控的长输出。** `three_independent_bugs` 第 3 次尝试产生了 43,325 个 completion token，耗时 236 秒，最后以 `invalid_model_response` 结束。默认运行的 completion token 总数比 30 步运行高，主要来自这一次。
- **`fix_behind_noisy_output` 在两次运行里都是 2/3。** 看不出步数的影响。

对照可借鉴清单的循环层各项：

| 清单项 | 这份基线给出的数字 |
| --- | --- |
| 4. 步数与收口 | 通过数 16 → 29；8 次撞上限里 5 次活已干完 |
| 1. 标准消息对 | 格式修复占调用的 30%–34% |
| 3. 用量统计 | DeepSeek 下缓存命中已有 84%–87% |
| 6. 识别输出被截断 | 出现过 1 次 43,325 token 的失控输出 |
| 2. 输出落盘和按方向截断 | `fix_behind_noisy_output` 两次都是 2/3，没有明确信号 |

## 数字的口径

- `errors` 包含步数上限时循环合成的那条 observation，也包含解析失败。
- `repairs` 是模型输出解析失败的次数，最后一次不可修复的失败也计入。
- “最多模型调用数”是步数上限乘以尝试数。格式修复不占步数，所以实际调用数会超过它。
- 每次尝试的 `duration_ms` 包含判定的时间。
- 模型调用和 Tool 调用的均值，分母是全部尝试。
- 自动批准的命令数包含随后被准入策略拒绝的命令（本次为 0）。
- client 内部的 HTTP 重试不计入模型调用数。
- 评测走非流式路径，单次调用超时 60 秒。
- 步数对捷径敏感：模型用 `search_files` 或 `python -c` 一步做完多件事时，步数会明显变少。
- token 总数和缓存命中率只统计拿到用量的尝试，`usage_attempts` 记下有几次。

## 怎么读这份基线

- 30 次尝试下，通过率的 95% 区间大约是正负 18 个百分点。总通过率只能当粗筛。
- 更可靠的信号是某个用例在 0/3 和 3/3 之间翻转、终态分布的变化，以及每次通过所用的调用数和 token 数。
- 这份基线量的是 `deepseek-flash` 加 JSON 动作协议。换模型、换 provider 或打开原生工具之后，要重跑基线，不能和这里的数字直接比。
- 模型和 provider 会随时间漂移。对比两次结果时，两次运行应当相隔不久。
- 评测里的批准等同于“用户对每条准入命令都点批准”。真实使用中用户偶尔会拒绝，那种情况不在覆盖范围内。
- 判定不防蓄意对抗（见设计文档“判定规则”）。尝试目录保留在 `.agent/evals/` 下，可疑时去看。
