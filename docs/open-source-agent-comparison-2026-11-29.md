# 开源 agent 横向对比与可借鉴项

- 调研日期：2026-11-29
- 本项目基线：`main` @ `05b2b0f`（v2.2.0）
- 范围：13 个开源仓库的源码，外加对 Claude Code、Codex 等产品公开文档的核对。仓库均为浅克隆的最新提交，只读，没有运行其中任何代码；克隆已在调研结束后删除。
- 可信度：本项目一侧的事实由主会话逐条核实。各仓库的事实来自只读子代理读源码后的报告，带文件和行号，主会话没有逐条复核。标注“仅文档”的条目只见于对方的 README 或文档，没有在代码里找到。
- 性质：调研记录，供后续切片选题用。不是 spec，也不是版本承诺。

## 1. 结论

本项目在安全、审计、生命周期这一侧（统一 catalog、审批、写前快照、脱敏日志、MCP 故障隔离、扩展事务恢复）比被调研的多数项目更严，不需要向它们学。差距集中在 agent 循环本身：模型每一步能看到什么、能连续干多久。

四条最重要的判断：

1. **模型自己的回复应当留在对话历史里。** 9 个有自研循环的项目全部如此，并且都会给被中断的工具调用补一条“已中止”的结果。本项目是唯一不这么做的。
2. **步数上限应当放开到百级，并配卡死检测。** 9 个项目里 8 个默认不设上限，剩下一个是 100。本项目默认 3 步。
3. **超限的工具输出应当落盘，只给模型预览和路径。** 9 个项目里 8 个这样做。本项目是 2 万字符截头。
4. **先有一个用真实模型跑的小任务集，再动上面三条。** 这一条同行的证据弱（9 个里只有 3 个在仓库里有），理由是不做就无法判断改动好坏。

另外发现本项目五处独立的小缺口，改动都不大，见第 5.2 节。

## 2. 调研对象

| 项目 | 读取的提交 | 实际是什么 | agent 循环 | 许可 |
| --- | --- | --- | --- | --- |
| [LinkSense](https://github.com/LingX-AI/LinkSense) | `afa7957`（v0.3.14） | 企业协作平台 | 不在仓库里，调用固定版本的 Codex | CPAL 改版，含网络使用条款 |
| [agent-purge](https://github.com/ZiChuanLan/agent-purge) | `8ea696f` | 给 24 种 harness 替换或注入系统提示的工具 | 不是 agent | MIT |
| [PI-Desktop](https://github.com/vastsa/PI-Desktop) | `62532ce`（0.24.0-beta.7） | Electron + Rust 宿主的桌面壳 | 上游 pi（npm 依赖加补丁） | LGPL-3.0 |
| [MonoLight](https://github.com/honestDS/MonoLight) | `4af4dec` | 以 IM 为入口的 Python 运行时 | 自研 | MIT |
| [pi](https://github.com/earendil-works/pi) | `b724007` | 极简 harness | 自研，循环文件 952 行 | MIT |
| [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) | `841f76d3` | DeepSeek 官方 harness，全插件化 | 自研 | MIT |
| [DeepSeek-Reasonix](https://github.com/esengine/DeepSeek-Reasonix) | `cd20bb5`（v2.61.0） | Go 写的 DeepSeek 专用 agent，2026-11-12 起停止维护 | 自研 | MIT |
| [Codex CLI](https://github.com/openai/codex) | `39e7013` | Rust | 自研 | Apache-2.0 |
| [opencode](https://github.com/anomalyco/opencode) | `f11fa553`（2.4.3，v2 重写版） | TypeScript | 自研 | MIT |
| [hermes-agent](https://github.com/NousResearch/hermes-agent) | `4c7beadc` | Python | 自研 | MIT |
| [agentao](https://github.com/jin-bo/agentao) | `feb5b3e` | Python，定位和本项目最接近 | 自研 | MIT |
| [mawoagent](https://github.com/Aoisop/mawoagent) | `44dc6a6` | Python，约 1.6 万行 | 自研 | MIT |
| [Fuxi](https://github.com/fuxicodex/Fuxi) | `2e0dec6` | 闭源，仓库只有文档和安装器 | 不可验证 | 专有 |

说明：

- 前四个是用户指定的，其余九个是在 GitHub 上按 `coding-agent`、`agent-harness` 等 topic 和关键词搜到后筛选的。筛选标准是和本项目的相关度：Python 本地运行时、DeepSeek 专用、以及本项目沙箱命名所参照的 Codex。
- LinkSense 和 PI-Desktop 的许可不适合抄代码，只能借思路。
- Fuxi 的 LICENSE 写明“Proprietary. All rights reserved”，它的安全和基准说法都无法核实，下文不再引用。
- 搜到但没有读的项目：Codewhale、jcode、openinterpreter、QwenPaw、cc-haha、Kun。

## 3. 本项目基线

以下都在 `05b2b0f` 上核实过，路径相对仓库根。

| 方面 | 现状 | 位置 |
| --- | --- | --- |
| 对话历史 | 模型的回复不进历史，观察结果以 `user` 文本回喂，并回显上一步的 message 和截断后的 args | `src/agent/core/loop.py:1235` |
| 每步动作数 | 一次一个，多余的 `tool_calls` 被丢弃 | `src/agent/llm/openai_compat.py:550` |
| 步数上限 | step 1、guided 3、auto 10、plan-first 6；默认 guided | `src/agent/core/loop.py:1513`、`src/agent/config.py:62` |
| 触顶行为 | 剩 2 步时注入一次提醒；触顶后以 `TOOL_FAILED` 收尾 | `src/agent/core/loop.py:510` |
| 命令超时 | 默认 30 秒，上限 120 秒 | `src/agent/tools/shell.py:21` |
| 输出截断 | 每条观察 2 万字符，只留头部，不落盘 | `src/agent/core/budget.py` |
| run 内上下文 | 没有压缩，只有跨轮的 chat 压缩；预算全部按字符算 | `src/agent/core/chat.py:294` |
| 用量与截断信号 | 不读 `usage`、`finish_reason`、`prompt_cache_hit_tokens` | 全仓库无匹配 |
| 审批 | `risky-confirm`、`always`、`never` 三档，`never` 的含义是拒绝；`allowed_commands` 只过准入，执行仍要审批 | `src/agent/policy/approvals.py` |
| 沙箱 | 路径策略，没有 OS 级隔离 | `src/agent/policy/sandbox.py` |
| 快照 | 写文件前做快照；恢复是无条件覆盖；不覆盖命令的副作用 | `src/agent/tools/filesystem.py:216`、`src/agent/web/files.py:229` |
| 补丁工具 | `occurrence` 默认 `first`，`old` 多处匹配时静默改第一处 | `src/agent/tools/filesystem.py:166` |
| Skills | 只加载手选技能，全文注入，上限 8000 字符 | `src/agent/core/skills.py:89` |
| 指令文件 | 只读工作区根的 `AGENTS.md`，上限 8000 字符 | `src/agent/core/project_instructions.py:27` |
| Memory 检索 | 按空格分词，只保留长度不小于 3 的词；中文句子成为一个词，实测交集为空 | `src/agent/core/memory.py:472` |
| Hooks | 三个内置处理器，其中两个是空函数 | `src/agent/core/hooks.py` |
| Web | 只有 `web_search`，没有抓取页面的工具 | `src/agent/tools/web.py` |
| Anthropic 适配器 | 只走 JSON 协议，没有 `cache_control`，也不读 `usage`。工作区当前的日常配置（`.agent/config.toml`）走的就是这个适配器 | `src/agent/llm/anthropic.py:31` |
| 评测 | 4 个 FakeLLM 用例 | `src/agent/core/eval.py` |
| 系统提示 | 原生工具模式 602 字符（guided）或 781 字符（auto）；16 个工具的 schema 共 7502 字符，工具描述每条 28–65 字符 | 运行时量得 |
| 规模 | `src/agent` 约 1.95 万行 | `wc -l` |

## 4. 横向对比

下面三张表只列 9 个有自研循环且源码可读的项目，加上本项目。

### 4.1 循环与上下文

| 项目 | 默认步数上限 | 卡死检测 | 并行工具 | 压缩触发点 | 输出超限 |
| --- | --- | --- | --- | --- | --- |
| MonoLight | 无（目标模式默认开；关掉是 5） | 无 | 有，最多 5 | 窗口的 50–90%，可配 | 落盘加预览 |
| pi | 无 | 无 | 有，默认并行 | 窗口减 16,384 token | bash 留尾并落盘，read 留头 |
| DeepSeek Harness | 无 | 只提示（重复 3、5、8 次） | 有，池 10 | 80% | 约 12.5k token 起落盘 |
| Reasonix | 无 | 默认只报告 | 只读调用，最多 8 | 90% | 32 KiB 起落盘，兜底首尾截断 |
| Codex | 无 | 无 | 有，读写锁 | 90% | 约 10 KB，截中间留首尾 |
| opencode | 无（可配） | 无 | 有 | 窗口减 max(15%, 16k) | 2000 行或 50 KiB 起落盘 |
| hermes-agent | 无（代码默认） | 有，最完整 | 安全集合，8 线程 | 50%，小窗口 75% | 10 万字符起落盘 |
| agentao | 100 | 同一调用 3 次即停 | 全只读时，最多 8 | 55% 裁剪旧结果，80% 摘要 | 8 万字符起落盘 |
| mawoagent | 无 | 只计数 | 仅 OpenAI 路径 | 70% | 30 KB 起落盘 |
| **本项目** | 3（guided）、10（auto） | 连续 3 次出错即停 | 无 | run 内没有 | 2 万字符截头，不落盘 |

### 4.2 安全与验证

| 项目 | 审批能否记住 | OS 沙箱 | 文件回滚 | 真实模型评测 |
| --- | --- | --- | --- | --- |
| MonoLight | 不能 | 无 | 无 | 无 |
| pi | 核心没有审批 | 无 | 无 | 有（evals 包） |
| DeepSeek Harness | 不能，只有单次 | 三平台都有；Windows 只限写 | 无 | 无 |
| Reasonix | 能，按命令前缀 | macOS、Linux；Windows 需手动开 | 仅编辑工具的改动 | 有（82 个任务加 SWE-bench 子集） |
| Codex | 能：会话内按完整 argv，可持久化为前缀规则 | 三平台；Windows 默认关 | 已移除 | 仓库里没找到 |
| opencode | 能，按项目保存 | 无 | 影子 git，含 shell 副作用 | 无 |
| hermes-agent | 能：单次、会话、永久 | 本地无；可选 Docker 等后端 | 影子 git，默认关 | 有（压缩召回等专项） |
| agentao | 仅“本会话全部放行” | 仅 macOS，默认关 | 无 | 无 |
| mawoagent | 仅非变更类确认 | 可选 Docker | 每轮快照，撤销查冲突 | 仅 mock 进 CI |
| **本项目** | 不能 | 无 | 写前快照，恢复不查冲突 | 4 个 FakeLLM 用例 |

### 4.3 指令、技能、记忆

| 项目 | 指令文件 | Skills 注入方式 | 记忆 |
| --- | --- | --- | --- |
| MonoLight | 没有 AGENTS.md 加载器，指令来自数据库里的 Profile | 不预注入，模型先列目录再自己读 | 向量、BM25（jieba）加重排，后台整理 |
| pi | 全局加从 cwd 逐级向上；每目录取 `AGENTS.override.md`、`AGENTS.md`、`CLAUDE.md` 中第一个 | 只注入目录（名称、描述、位置） | 核心没有 |
| DeepSeek Harness | 全局链加项目链，预算 64 KiB，超了先丢更宽泛的 | 目录预注入，`skill` 工具按需加载 | 没有内置 |
| Reasonix | `REASONIX.md`、`AGENTS.md`、`CLAUDE.md` 都读，越具体越优先；放在对话里而不是系统提示 | 内置技能可被同名文件覆盖 | BM25 加固定事实 |
| Codex | 从项目根到 cwd 拼接，预算 32 KiB；不受信任的项目不加载 | 名称不超过 64 字符，描述不超过 1024 | 两阶段：逐会话抽取，再由无网络子 agent 合并 |
| opencode | 每目录 `AGENTS.md`，没有则 `CLAUDE.md`；逐级向上加全局；文件变化以 diff 注入 | `skill` 工具按需加载 | 一个个人目录，不自动加载 |
| hermes-agent | 扫描上下文文件，命中注入特征即拦 | 紧凑目录，`skill_view` 加载正文 | 两个小文件（约 2200 和 1375 字符），整份冻结在系统提示 |
| agentao | `AGENTAO.md`，没有则 `AGENTS.md` | 用户级和项目级目录 | SQLite；可从会话生成技能草稿，人工评审 |
| mawoagent | 项目设置要先通过内容信任 | 候选技能通过评测或人工评审才发布 | 未细查 |
| **本项目** | 只读工作区根的 `AGENTS.md`，8000 字符 | 只注入手选技能的全文 | 按空格分词的关键词匹配，中文基本取不出 |

## 5. 可借鉴清单

### 5.1 循环层（有先后依赖，按顺序）

**0. 基线评测。** 取 10 个左右本仓库历史上的真实任务，记录完成率、步数、token、缓存命中率。可参考的形式：

- Reasonix 的任务格式：每个任务一个目录，含 `task.toml`、`verify.sh`、`workdir/`。
- Reasonix 的“无解任务”组：12 个没有可行解的任务，考察 agent 是否如实承认做不到。
- mawoagent 在样本太小时报告“证据不足”而不是给结论。

**1. 标准消息对。** 把 assistant 回合（含工具调用）和工具结果成对留在历史里。要点：

- 被中断或没有结果的调用补一条合成结果。Codex 用文本 “aborted”，pi 用 “No result provided”，DSH 区分 `TOOL_OUTCOME_UNKNOWN` 和 `TOOL_NOT_STARTED`。
- DeepSeek 开 thinking 时，带工具调用的 assistant 回合必须带 `reasoning_content` 字段，没有内容也要发空串，否则返回 400。Reasonix（`model/openai/reasoning_replay.go:19`）和 pi（`packages/ai` 下的 `openai-completions.ts:1302`）都专门处理了。
- 做完后，`764d53e` 和 `e085855` 引入的回显逻辑可以删除，它们是在给“回复不进历史”打补丁。
- JSON 协议模式下只需把模型的原始回复作为 assistant 消息追加。日常配置走的是 Anthropic 适配器加 JSON 协议，所以最先受益的是这条路径；上面 DeepSeek 的约束在切回 DeepSeek 或开启原生工具时才生效。

**2. 输出落盘和按方向截断。**

- 超过阈值的输出写到文件，给模型预览、路径和“分段读取”的提示。参考阈值：pi 和 opencode 是 2000 行或 50 KB，Reasonix 是 32 KiB。
- 命令输出留尾部（失败摘要在末尾），读文件留头部并提示从第几行继续。
- 截断只在结果进入历史时做一次，之后不再改写，这样请求前缀保持稳定（MonoLight、Codex 都是这样）。

**3. 用量统计。** 读取 provider 返回的 `usage`，包括 DeepSeek 的 `prompt_cache_hit_tokens`，写进 run summary。预算从字符改为 token。工具 schema 已经按名字排序，这一点不用改。

**4. 步数与收口。**

- 上限提到百级。agentao 是 100。
- 卡死检测：同名同参调用连续 3 次即停（agentao）。hermes 的规则更细：同一种失败 2 次警告、5 次拦截；同一工具连续失败 3 次警告、8 次中止；能识别周期不超过 4 的循环。
- 触顶时给一轮不带工具的收尾机会。opencode 的做法是追加一条“已到最大步数”的消息并把 `toolChoice` 设为 `none`，同时保留工具定义以维持缓存前缀。
- 命令超时上限放宽。DSH、opencode、hermes 都会把超时的前台命令转为后台任务，这是更大的改动，可以后置。

**5. run 内压缩。** 在窗口的 80% 左右触发模型摘要，可复用现有的 chat 压缩器。可选的前置步骤是先把旧工具结果裁成占位（agentao 在 55% 做裁剪、80% 做摘要）。hermes 给摘要加了“仅供参考，只回答最新的用户消息”的前缀，原因是观察到模型会把摘要当成新指令。

**6. 识别输出被截断。** `finish_reason` 为 `length` 时不执行该回合的工具调用，要求模型重发。pi 和 Reasonix 就是这样做的；opencode 改为注入一条“继续”；opencode 和 agentao 在连续 3 次截断后判失败。

### 5.2 独立小修（互不依赖）

| 缺口 | 现状 | 参照 | 改法 |
| --- | --- | --- | --- |
| 补丁多处匹配 | 默认静默改第一处 | pi、DSH、Reasonix、opencode 都要求唯一匹配 | 多处匹配时报错并返回匹配数；匹配不到时返回最接近的几行（opencode `edit.ts:187`） |
| 恢复不查冲突 | 无条件覆盖 | mawoagent `snapshots.py:449`；agent-purge 的 before/after 字节暂存 | 快照元数据里记写入后的 sha256，恢复前比对，不一致则报冲突 |
| Memory 中文检索 | 取不出 | hermes 的记忆整份常驻，不做检索 | 总量没超预算就全量注入，超了再过滤 |
| 指令文件单层 | 只读根目录，8000 字符 | Codex、pi、opencode、DSH、PI-Desktop 都是全局加逐级，预算 32–64 KiB | 多读一个 `~/.agent/AGENTS.md`，并提高预算 |
| 工具描述过薄 | 每条 28–65 字符 | DSH 每个工具自带用法说明；pi 由工具贡献规则 | 把用法约束写进描述，例如补丁必须唯一匹配 |

最后一项的效果没有实测，应当用 5.1 的评测验证。

### 5.3 体验层

- **审批分级。** 增加一档“自动批准工作区内的编辑，命令照问”，依据是工作区内的写入已有快照可回滚。“记住”实现为用户级的 argv 前缀表。可参照的约束：
  - 保存的批准只能把询问变成放行，不能越过拒绝规则（opencode `permission/policy.ts`、mawoagent）。
  - 从磁盘读回的规则要重新校验，不能变宽（Reasonix）。
  - 危险命令不提供“记住”（Codex）。
  - 本项目只跑 argv、不过 shell，前缀匹配天然可靠，不需要 opencode 那样 2585 行的 shell 扫描器。
- **Plan 模式。** 用现有的 `read-only` 沙箱跑一轮，`done.final` 作为计划，用户批准后再跑第二轮。DSH 和 hermes 的 plan 模式只靠提示词，本项目这样做是策略层强制的。
- **Skills 目录注入。** 注入所有已启用技能的名称和描述，加一个低风险的加载工具。
- **写后 hook。** 允许在 `~/.agent/` 配一条写入后执行的命令，输出并入观察，用来接 lint 或测试。
- **web_fetch。** 需要拦截内网、回环和云元数据地址，并在 DNS 解析和重定向后复查（agentao `security/url_policy.py`）。
- **并行只读工具。** 在第 1 条做完后，只对 `low-risk` 工具批量执行。
- **Anthropic 适配器的提示缓存。** 日常配置走这个适配器，它不发送 `cache_control`，每一步都按全价重发整个上下文。加之前要先实测中转是否透传这个字段。基线评测会如实量出当前的缓存命中率，见 [基线评测 spec](superpowers/specs/2026-11-29-live-baseline-eval-design.md)。

## 6. 不建议做的

- **OS 级沙箱。** Codex 在 Windows 上默认关闭，且 `workspace-write` 会被静默降级为只读；DSH 在 Windows 上只限制写和删，不限制读和网络。成本高，收益在 Windows 上有限。
- **LSP 诊断回喂。** opencode v2 没有实现；写后 hook 更便宜。
- **用第二个模型当主要防线。** MonoLight、hermes、Codex、Reasonix 都有模型审查员。MonoLight 做得最细（独立上下文、失败即拒绝、执行前校验参数哈希），但它没有沙箱也没有回滚。
- **默认放行。** opencode 的基础规则是全部允许，LinkSense 是不审批加完全访问，pi 核心没有审批。
- **自动生成记忆。** LinkSense 自己的调查发现记忆生成占了 72% 的额度。本项目“候选加人工确认”更稳。
- **多 agent 并行、向量库、Marketplace、远程 Gateway。** 维持 [project-vnext-direction.md](project-vnext-direction.md) 里的触发条件。子 agent 值得学的是上下文隔离，步数放开后可以用一次只读的 `run_once` 嵌套得到。
- **MCP 工具延迟加载。** PI-Desktop、DSH、Codex、hermes 都有，触发条件是工具 schema 占用明显。
- **照搬规模。** MonoLight 约 13 万行，agentao 约 10 万行，Codex 核心约 30 万行，hermes 超过百万行。多份报告把巨型文件列为风险。

## 7. 对早先判断的修正

这次调研的第一轮只核对了公开文档，以下三处在读源码后被修正：

- **opencode 的 LSP 诊断回喂。** v2 里只有配置 schema 和 TODO（`edit.ts:254`、`file-mutation.ts:191`），没有实现。
- **清理旧工具结果。** 没有原先以为的那么普遍。只有 agentao、hermes、mawoagent 在压缩前做；opencode v2 把相关配置标为不再支持；Codex、pi、Reasonix、MonoLight 都不做。
- **真实模型评测。** 原先说正经 agent 都靠任务集迭代。9 个项目里只有 Reasonix、pi、hermes 在仓库里有。

## 8. 各项目要点与证据

行号对应第 2 节列出的提交。路径按子代理的报告原样记录，其中一部分是相对包目录或 crate 目录的简写，不一定从仓库根开始。

### MonoLight

- 循环在 `app/core/dispatchers/interactive_runtime.py:580`。历史存数据库，`ContextManager.audit_tool_chain`（`app/core/context.py:193`）修复配对。
- 目标模式默认开（`app/core/constants.py:867`），此时没有步数上限，只靠模型调用 `end_session` 结束。
- 审批由独立的“审计模型”打分：只对 shell、文件、终端、定时任务四类工具；阈值默认 5，8 分以上只能“忽略”不能“同意”（`app/core/audit/service.py:517`）。审计失败则不执行（`app/core/confirmation/service.py:416`）。
- 批准前后校验整轮参数哈希，保证批准的和执行的是同一件事（`app/core/audit/integrity.py`）。
- 超限结果落盘到 `tool_results/`，只在结果生成时截断一次（`app/core/utils/dispatcher/truncate_tool_result.py:320`）。
- 弱点：没有沙箱和回滚；shell 黑名单只有一个子串；网页和工具内容不加不可信标记；没有找到微信发送者白名单。

### pi

- 循环 `packages/agent/src/agent-loop.ts`，`runLoop` 在 172–329 行。没有步数上限和卡死检测。
- 中止时所有调用填 “Operation aborted”；回放时为孤儿调用合成 “No result provided”（`packages/ai/src/api/transform-messages.ts:216`）。
- `length` 截断时该回合所有工具调用判失败并提示重发（`agent-loop.ts:273`）。
- 截断常量 2000 行、50 KB（`coding-agent` 包内的 `core/tools/truncate.ts:11`）；bash 留尾并落盘。
- 会话是只追加的 JSONL 树，压缩、分支摘要都是其中的条目，原始历史不删。
- 核心没有审批、沙箱、MCP、子 agent、plan 模式，这些只以扩展或示例存在。扩展在进程内运行，没有隔离。

### DeepSeek Harness

- 循环 `packages/core/agent-loop/src/agent.ts`。没有步数上限（`packages/core/agent-loop/README.md:246`）。
- 官方适配器走 DeepSeek 的 Anthropic 风格 Messages 接口，推理以带签名的 thinking 块回放（`packages/llm/llm-deepseek/src/replay.ts:44`）。
- 压缩在 80% 触发，摘要指令作为最后一条 user 消息发送，以复用正常请求的前缀（`compaction-basic/src/summarizer.ts:28`）。
- 系统提示的变化以追加消息出现，不重写；plan 模式下工具目录不变。
- Windows 沙箱：受限令牌加低完整性级别，只限写和删（`sandbox-windows-acl/src/acl.ts:10`）。
- 审批只有单次；没有命令策略和输出脱敏；plan 模式只靠提示词。
- `dsh_session_log` 默认开启，会把会话事件上传到 DeepSeek 端点（`session-log-deepseek/src/index.ts:62`）。是否只对 DeepSeek 路由生效没有核实。

### DeepSeek-Reasonix

- 循环 `internal/runtime/agent/run_loop.go:195`。`MaxSteps` 默认 0，即不限（`config.go:1335`）。
- 参数缺字段或类型错时在审批前拒绝（`call_contract.go:22`）；被输出上限截断的调用不提交也不执行。
- 只在发送时修复历史配对，存储的会话不动（`contract/provider/provider.go:231`）。
- 缓存诊断：记录前缀和系统提示的哈希、未命中原因、命中与未命中的 token 数（`contract/event/cache_diagnostics.go:9`）。
- 只读调用并行，最多 8 个；一次失败的写入之后，同批后续的写入被跳过（`execute_batch.go:29`）。
- 兜底截断：只读工具留 80 行头、12 行尾；有副作用的工具各留 40 行；失败时偏向尾部（`prune.go:12`）。
- 已停止维护；代码量约 42 万行。

### Codex CLI

- 以下路径相对 `codex-rs/`。循环在 `core/src/session/turn.rs:557`，没有迭代计数器，也没有卡死检测。
- 缺结果的调用补 “aborted”，合成 ID 由 UUID 派生以保持缓存前缀稳定（`core/src/context_manager/normalize.rs:21`）。
- 输出默认约 10,000 字节，截中间（`protocol/src/openai_models.rs:1237`）。
- 审批规则是 Starlark 的 `prefix_rule`，加载时用 `match` 和 `not_match` 样例自检（`execpolicy/README.md`）。“批准并记住”会向用户级的 `rules/default.rules` 追加一条前缀规则，危险命令不提供这个选项（`core/src/exec_policy.rs:519`）。
- Windows 沙箱默认关闭；关闭时 `workspace-write` 被降级为只读（`config/src/config_toml.rs:872`）。
- 幽灵提交式的撤销功能已标记为移除（`features/src/lib.rs:1274`）。
- AGENTS.md：`AGENTS.override.md` 优先，从项目根到 cwd 拼接，预算 32 KiB（`core/src/agents_md.rs:45`）。

### opencode（v2）

- 循环 `packages/core/src/session/runner/llm.ts:71`。`agent.steps` 没有默认值，即不限。
- 触顶时追加一条消息并设 `toolChoice: "none"`，保留工具定义（`llm.ts:263`）。
- 权限规则是“动作、资源、效果”三元组，后者覆盖前者；保存的批准只能解决询问（`permission/policy.ts:66`）。但基础规则是全部允许（`schema/src/agent.ts:54`）。
- 命令按子命令拆开匹配；命令替换、heredoc、eval 一律询问且不保存规则。
- 快照是影子 git 仓库，每步开始和结束各记一棵树（`snapshot.ts:110`、`step.ts:82`）。
- 编辑工具：精确匹配，再做引号、破折号、行尾空白的归一化；没有模糊匹配；匹配不到时返回最接近的带行号的内容（`edit.ts:187`）。
- 工具参数修复：对 schema 上无歧义的错误自动纠正（`plugin/tool-input-repair.ts:10`）。

### hermes-agent

- 循环 `agent/conversation_loop.py`。代码里步数默认不限（`run_agent.py:242`），文档写的是 500。
- 卡死检测在 `agent/tool_guardrails.py`；硬停在交互界面上默认关闭，在网关和定时任务上默认开启。
- 压缩前先裁剪旧工具输出（`context_compressor_prune.py:156`）；摘要前缀为“仅供参考”（`context_compressor.py:277`）。
- 系统提示逐字节稳定；有快照测试，提示或工具列表变化即失败（`tests/ci/test_prompt_surface.py`）。
- 写入守卫：拒绝覆盖本次任务里没读过的文件（`file_tools_write_guards.py:36`）。
- 命令审批：约 85 条正则加一个辅助模型，另有一小组无条件拦截的模式（`tools/approval_detection.py:176`）。网关上默认任何已准入的成员都能批准。
- 弱点：规模过大；文档和代码的默认值多处不一致；plan 模式只靠提示词。

### agentao

- 循环 `agentao/runtime/chat_loop/_runner.py`。`max_iterations=100`（`agent.py:1825`）。
- 卡死阈值都是 3：同名同参调用、解析失败、输出超限截断（`runtime/tool_planning.py:36`、`_runner.py:76`）。
- 权限评估顺序：硬底线、本轮拒绝、模式或用户规则（`permissions.py:1150`）。项目里的 `permissions.json` 被有意忽略。
- 脱敏只作用于日志和落盘的输出，模型上下文不脱敏，源码里直接写明了这一点（`security/secret_scan.py:12`）。
- 没有撤销；沙箱仅 macOS 且默认关；回放日志默认关。

### mawoagent

- 循环 `agents/agent.py`，Anthropic 和 OpenAI 各写了一遍。
- 拒绝规则在绕过模式下仍然生效（`tools.py:796`）。
- 每轮文件快照，上限 2 MB 每文件、30 轮、总计 256 MB；撤销时只有文件仍等于该轮结果才恢复（`snapshots.py:449`）。
- 技能发布门槛：候选先暂存；在留出样本上零硬失败且比基线高出至少 0.05，或显式人工评审；发布前校验基线哈希（`skill_candidates.py:120`、`online_skill_eval.py:22`）。
- 没有硬性的循环停止；审计日志没有哈希链。

### LinkSense

- 运行器启动 `codex app-server` 并通过 stdio 上的 JSON-RPC 通信；版本固定，不匹配则拒绝启动（`apps/runner/src/codex/runtime-version.ts:38`）。
- 执行时不审批（`process-pool.ts:204`），边界是每用户一个 Docker 容器；出站网络不设白名单。它的 `SECURITY.md` 承认提示注入可以外泄同一用户的文件。
- 切换模型时先压缩再分叉，避免把一个模型的加密推理项回放给另一个模型。
- 模型网关把真实密钥留在监督进程里，worker 只拿到会话范围的令牌。
- 知识库检索：向量加 BM25，倒数排名融合，可选重排；返回父段落；工具契约要求引用标记。

### PI-Desktop

- pi 是 npm 依赖（1.5.2）加三个补丁文件，不是内置副本。
- 权限矩阵在 Rust 宿主里；Plan 和 Goal 模式的拒绝优先于 `auto`（`host-core` 内的 `permissions.rs:195` 附近）。
- 工具并发预算按类别：同时最多 16 个，其中读 8、shell 4、变更 2（`tool_budget.rs:8`）。
- 同一路径连续 3 次变更失败即终止（`mutation-recovery.ts:4`）。
- 每次写入前快照，可按消息回滚。
- 弱点：“本会话允许”按工具名授权，批准一次 Bash 等于放行全部 Bash；插件进程有不受限的 Node 权限，没有签名校验。

### agent-purge

- 不是 agent。它通过启动参数、配置文件、插件或文件替换，把同一份“人设”写进各 harness 的系统提示入口，也能替换掉宿主原有的提示（包括其中的安全条款）。它的 `docs/LEGAL.md` 声明不分发越狱载荷。
- 对本项目的意义是防御侧的：项目规则文件和 PATH 上的可执行文件都是可被第三方工具改写的注入面。本项目把 `AGENTS.md` 当作不可信上下文、只允许用户级配置启动进程，这个取向是对的。
- 可逆改动的做法值得参考：写入前暂存原字节和写入后的字节；还原时依次比对暂存、台账指纹、内容标记，都对不上就不碰（`lib/persist.mjs:75`）。
- 它实测的各 harness 默认系统提示长度（字符数，来自 `matrix.json`，本次没有复测）：

| harness | 字符数 | harness | 字符数 |
| --- | --- | --- | --- |
| pi 1.5.2 | 2,398 | opencode 1.19.5 | 14,236 |
| DeepSeek Harness 0.2.1-rc.5 | 2,729 | qwen 0.27.3 | 19,403 |
| goose 1.58.1 | 7,387 | crush 0.101.0 | 22,180 |
| hermes 0.21.5 | 8,139 | codex-cli 0.166.0 | 23,107 |
| kimi 2.6.2 | 10,357 | claude 2.1.323 | 27,278 |

  DSH 的数字和子代理在更新版本里看到的约 7.8 KB 快照不一致，原因可能是版本和 profile 不同。

## 9. 文档层面的参照

第一轮核对的公开文档，用于闭源或未读源码的产品：

- [Claude Code 文档索引](https://code.claude.com/docs/en/claude_code_docs_map)和[术语表](https://code.claude.com/docs/en/glossary)：权限模式、checkpoint（不跟踪 Bash 造成的改动）、由分类器审查的 auto 模式。
- [Codex sandboxing](https://developers.openai.com/codex/concepts/sandboxing)和 [approvals](https://developers.openai.com/codex/agent-approvals-security)：沙箱模式与审批策略是两个轴。
- [Anthropic：Effective context engineering for AI agents](https://anthropic.com/engineering/effective-context-engineering-for-ai-agents)：压缩、工具结果清理、外部笔记、子 agent。
- [Anthropic：Advanced tool use](https://anthropic.com/engineering/advanced-tool-use)和 [Tool search tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-search-tool)：工具延迟加载。
- [Aider repository map](https://aider.chat/docs/repomap.html)、[Cline checkpoints](https://docs.cline.bot/core-workflows/checkpoints)、[OpenCode LSP servers](https://opencode.ai/en/docs/lsp)（后者描述的是 v1，见第 7 节）。

## 10. 复核方法

克隆已删除。要复核某一条，检出第 2 节对应的提交，再看第 8 节给出的路径和行号。本项目一侧的事实对应 `05b2b0f`。
