# Changelog

## Unreleased

- Skill 加载失败不再静默清空：此前 `default_skills` 里只要有一个名字加载不了，`run_once` 就把包括内置 Skill 在内的全部 Skill 丢掉，且没有任何提示。现在逐个加载，加载不了的（不存在、被禁用）只跳过它自己，其余照常加载；每个失败的 Skill 发一条 `capability_warning`（CLI 打印 `capability warning: skill <name> unavailable; falling back to <实际加载的 Skill>`，Workbench 显示同一条提示），`summary.md` 的 Skills 段记录 `skill_not_loaded` 和原因。同名冲突、任一 `SKILL.md` 损坏这类让整个目录失败的问题仍然 fail closed，但每个请求的 Skill 都会被报告而不再无声。显式 `--skill` 和 Automation 的 `skills` 照旧在运行前失败；`agent eval live` 的警告只列真正没加载的名字。

- 真实模型基线评测：新增 `agent eval live`，用工作区当前生效的 provider 和模型跑 10 个自包含小用例（默认各 3 次），记录终态、判定结果、模型与 Tool 调用数、token 用量（含缓存）和耗时，报告写到 `.agent/evals/live_<id>/report.json`。会产生费用，每次调用都必须显式 `--yes`，缺少时只打印计划并退出 2、不写任何文件。这是对“不自动批准高风险动作”的一个显式例外：评测只在一次性尝试工作区里自动批准文件写入和 `run_command`（后者仍由默认准入策略过滤，只有 `pytest`、`python -m pytest`、`python -c`、`rg`、只读 git 能执行），不开 MCP 和联网搜索；但模型写的代码以用户的 OS 权限运行、没有沙箱，能读写当前用户可访问的任何文件，包括工作区的 `.agent/secrets.env`，也能自行发起网络连接（进程只从自身环境移除工作区 `secrets.env` 的键和配置里的两个密钥变量，这挡不住读文件；shell 环境里原有的其他凭据不会被移除，模型运行的代码会继承它们），README 的 Safety Model 已如实写明。预检和判定用的是启动 `python` 得到的解释器（和模型命令用的同一个），报告头记录它和 pytest 的版本、选中的用例及其定义摘要；报告在每次尝试后重写，运行结束前标记 `incomplete`；token 总数只统计有用量的尝试（`usage_attempts`）。OpenAI 兼容和 Anthropic 两个 provider client 新增 `last_usage`（非流式调用后记录响应里的 `usage`）。`run_once` 和 `agent eval run`（离线门禁）不变。

- 收紧默认命令准入（安全修复）：没有 allowlist 时，`run_command` 和 Workbench 终端此前把只读 git 子命令和 `rg` 的任何选项都放行，其中有几个并不只读。现在以 `POLICY_DENIED` 拒绝：`git diff/log/show --output[=]<file>`（能写文件，包括写保护沙箱挡住的 `.git/hooks/`）、`--ext-diff`、`--textconv`、`--show-signature` 以及 `--format=`/`--pretty=` 里的 `%G*` 签名占位符（启动 git 配置指定的 diff driver、textconv、gpg 程序），`rg --pre[=]<cmd>` 和 `rg --hostname-bin[=]<cmd>`（启动任意程序）。其余选项照常放行；显式写进 `allowed_commands` 的命令不受影响。未处理的部分：`git diff` 默认就会用仓库配置里的外部 diff driver 和 textconv，这由配置而不是选项决定，agent 的写工具写不了 `.git/config`。

- Windows 上裸 `python` 改为启动运行 agent 的解释器（行为变更）：`run_command` 和 Workbench 终端用 `shell=False` 启动命令，而 `CreateProcess` 先搜父进程映像所在的目录，所以在 venv 里模型发出的 `python -m pytest` 实际跑在 venv 的基础解释器上，用不到 venv 里装的包。现在 `argv[0]` 是裸 `python` 或 `python.exe` 时改用 `sys.executable` 启动，观察结果里的 `argv` 仍是原样；带路径的解释器、`py`、`python3` 以及非 Windows 平台不变。`agent eval live` 的预检和判定经同一个入口解析解释器，继续和模型的命令保持一致。

- Windows 上按裸名启动的程序不再搜当前目录（安全修复，行为变更）：`CreateProcess` 先搜调用进程自己的当前目录、再搜 PATH，所以在不可信仓库里启动 agent 时，仓库自带的 `git.exe`、`rg.exe`、`pytest.exe` 会顶替真实工具——包括 `run_command`、Workbench 终端和 agent 自己的 git 调用（命令的 `cwd=` 不影响这一点）。现在 `agent` 包被导入时在 Windows 上为本进程设置 `NoDefaultCurrentDirectoryInExePath=1`（已设置则不覆盖），覆盖 `agent` 命令、`python -m agent.cli`、`agent start` 和自动化 worker，子进程也继承它。MCP stdio 命令本来就解析成绝对路径并跳过工作区内的目录，不受影响；非 Windows 平台不变。

- 桌面窗口（可选依赖）：`agent start --window` 用 pywebview 把现有 React Workbench 开在原生窗口里，新增可选依赖组 `desktop = ["pywebview>=6.2,<7"]`（`pip install -e ".[desktop]"`），核心依赖不变、前端零改动。`serve_workbench` 新增 `window` 参数：服务放后台线程、窗口占调用线程，关窗即 `server.shutdown()` 并走原有清理（终端、MCP 子进程），不残留进程。Windows 下启动前检查渲染内核，缺 WebView2 时直接报错，而不是被 pywebview 静默退回 IE 内核显示白屏；显式开启文字选择（pywebview 默认禁止，聊天和代码会无法复制）并关闭 private mode，localStorage 跨启动保留。WebView2 关宿主窗口时不触发 `beforeunload`，所以关窗时先取消、再从工作线程派发一次 `beforeunload` 询问页面，复用 Files 编辑器已有的未保存拦截，有未保存修改就先弹确认（关窗回调跑在界面线程，同步取 JS 结果会卡死）。新增双击入口 `start-agent-window.cmd`：以隐藏控制台重跑 `start-agent.cmd --window`，agent 执行的命令继承这个隐藏控制台、不弹黑窗；窗口模式下 `start-agent.cmd` 不再 `pause`（隐藏控制台无法按键），失败时用记事本打开 `.agent\start-agent.log`。本机实测（Windows 10 19045、WebView2 155）：双击约 3 秒出窗，启动和运行 5 次 `git status` 期间控制台窗口均为 0，`/api/health` 200；关窗约 2 秒内 cmd、python、WebView2 进程全部退出、端口关闭；真实窗口里未保存拦截的取消与确认路径均正常。二进制打包仍按 v1.0 决定延后，Electron/Tauri 仍按 v0.7 决定延后，浏览器路径不变。

- 修复 agent 循环的上下文缺口：`run_once` 每步只回传观察结果，模型自己的回复从不进入 `messages`，下一步看不到上一步写的 `message` 和动作参数（读了哪个路径、写了什么），plan-first 模式要求写在第一条 `message` 里的计划第一步后就丢了。现在观察反馈消息（仍在 UNTRUSTED 区块内）一并回显上一步的 `message`（按 `observation_summary_chars` 截断）与参数 JSON（同样按 `observation_summary_chars` 截断：这条反馈会留到本次 run 结束，`write_file` 的整段内容不该在之后每次模型调用里重发），两者都先过 `redact_value` 脱敏。不引入 assistant/tool 角色，Anthropic 严格交替、原生工具调用与修复流程均不受影响。

- 对话上下文压缩（参考 Reflection Mirror 的 compactor）：多轮对话的历史预算从 8000 提到 16000 字符，并改为只按字符数判断（删除 `conversation_max_turns`）；放不下时先丢最旧的轮次、最新一轮总保留，修掉旧实现截断时保留开头、反而截掉最新几轮的问题。历史放不下时，下一轮开始前用一次独立的模型调用把较早轮次连同上次摘要折成结构化检查点摘要（目标 / 下一步 / 关键上下文 / 约束 / 进度 / 关键决定），只保留最近轮次原文；摘要与 `summarized_turns` 存进 `session.json`，原始轮次一条不删。摘要失败（Provider 错误、返回非文本或空串）时状态不变、本轮照常运行；压缩途中 Ctrl+C 记为本轮取消，不再让命令行对话退出。CLI 打印 `activity:` 提示行并在 `/status` 显示 `compacted_turns`，Workbench 只在 job 事件日志记 `context_compaction`，前端暂不展示。FakeLLM 直接应答摘要请求，不消耗脚本化动作。连带变化：`@文件` 引用上限随同一预算从 8000 涨到 16000 字符。

- Orb 状态自动化证据：新增 `renders a distinct orb per state`（dark / light 各一），9 个状态各开独立 browser context 驱动真实事件路径，断言 canvas 着色像素 > 20 且 9 个位图两两不同——把两个 phase 指向同一动画的映射回归会让该集合塌缩。原计划的 18 张像素基线**已验证不可用并全部废弃**：容器截图完全不合成 canvas（每模式只剩 6 个唯一哈希，恰好等于 6 种标签文字，orb 不渲染也照样通过），改夹 canvas 元素后仍有 5 个状态输出 113 字节空 PNG，而同一元素的 `getImageData` 明确报告有着色像素。证据与两个驱动陷阱（`breathing` 必须用非终态的 `error` 事件，`connecting` 的终端路由延迟不能加 `times: 1`）记于 `docs/verification/thinking-orbs-state-baselines.md`。

- 阶段指示器：引入 `thinking-orbs@0.2.0`（MIT，canvas，零运行时依赖，gzip +6,102 B），把后端早已区分、前端此前丢弃的活动语义显示出来。`resolveChatOrbState` 把 `ChatPhase` + `tool_start.action` + `model_stream_chunk.kind` 映射到 9 种 orb：思考 `solving`、思维链流式 `weaving`、正文流式 `composing`、读取/检索类工具 `searching`、写入类工具 `shaping`、命令与 MCP 工具 `working`、等待审批 `listening`、历史重建 `breathing`、连接中 `connecting`；`idle`/`final`/`error` 三个终态不显示 orb，按钮内 busy spinner 保持 `LoaderCircle` 不变。零后端与 schema 改动。主题不使用上游 `theme="auto"`（其检测的 `data-theme="dark|light"` 与本项目"`data-theme` 存主题名、深浅在 `data-mode`"不兼容，会退化为跟随系统而在应用内切换模式时画反），改为显式传 `resolvedMode`，并以系统深色 + 应用内浅色、系统浅色 + 应用内深色两组截图取证。canvas 一律 `aria-hidden`，既有 `role="status"` 文案全部保留、不新增 live region。视觉基线新增 `emulateMedia({ reducedMotion: "reduce" })`，因为 Playwright 的 `animations: "disabled"` 停不掉 canvas 的 `requestAnimationFrame`。并发帧开销实测后按设计约定收敛：Settings 五个区块同时 pending 时五球 48.9 FPS、单球 54.3 FPS，故只保留区块级单个 orb。

## 2.2.0 - 2026-07-27

- Anthropic 原生 Provider：新增 `provider = "anthropic"`，直连只提供 Anthropic Messages 协议（`/v1/messages`）的端点或中转站；复用共享传输/重试/错误原语与通用 `base_url`/`api_key_env` 配置（空 `base_url` 默认官方端点，空 key 不发 `x-api-key`）；system 消息合并进顶层参数、连续同角色消息自动合并以满足严格交替要求；支持流式与 `agent provider smoke anthropic`。本切片仅走 JSON 动作协议（`native_tools=false`），原生工具调用按需另开切片。

## 2.1.1 - 2026-07-26

- 缺陷修复轮（多代理深度审查 + 逐条实证复现驱动，8/8 确认后修复）：run 收尾先持久化审计日志再做 best-effort 副作用，memory 候选存储写满或锁超时不再吞掉成功 run 的 `tool_calls.jsonl`/`summary.md`（降级为 summary 内警告行）；工具执行新增 `INTERNAL_ERROR` 兜底观察值，意外异常（如合法 `\ud800` 输入触发的 UnicodeEncodeError）不再穿透 run_once 丢失全部记录；run 日志改为临时文件 + 原子替换写入。CLI 共享 Console 关闭 rich markup，模型输出含 `[/x]` 等标记不再崩溃或被重新染色；显式 `--skill` 现在跑前预校验（对齐 automation 先例），拼错立即报错而不是静默忽略，run loop 对默认技能的防注入容错保持不变。OpenAI 兼容 Provider 修复重试路径：429/5xx 错误响应先读净关闭再抛出，keep-alive 连接不再被未读响应毒化（此前重试必抛 `ResponseNotReady`）；裸 socket/协议异常映射入既有可重试错误分类。Workbench 审批事件新增服务端权威 `expires_in_ms`，倒计时不再用任务开始时钟推算，归零不再禁用批准/拒绝按钮（以服务端裁决为准）；SSE 对未知 job 返回合成终止事件而非 400，服务重启后浏览器输入框不再永久锁死。MCP 发现调度死线覆盖 initialize + list_tools 两阶段合法预算，慢但合规的 Server 不再被误判超时。Workbench 终端子进程注入 `PYTHONIOENCODING=utf-8`，非 UTF-8 区域设置下 Python 子进程中文输出不再乱码。

- Project vNext 阶段 0–3 核心目标完成：最终矩阵在修复 Python checkout/wheel 换行不确定性后整套复跑，源码与隔离 wheel 各 1165 个 Python 测试、前端类型/规范/构建/Vitest/Playwright/视觉/性能、源码与 wheel 实服、对话/生成、CLI、后端/API、真实 DeepSeek 和可见浏览器路径全部通过；阶段 4–5 继续仅按真实需求触发。
- Phase 3E 编辑器与工作区搜索完成：桌面端懒加载 Monaco 单 editor/多 model，移动端使用共享状态的原生 textarea fallback；最多 20 个标签，保留独立 buffer/dirty/view state，关闭、离开与刷新均保护未保存内容。新增独立有界 `/api/search`，复用现有 search Tool、sandbox 与错误语义，支持文本/路径/glob/Unicode 并跳到命中行；保存继续只走显式确认和 snapshot。源码、wheel、detached、真实服务与可见浏览器复验通过，包体和依赖审计满足门槛。
- Phase 3D 稳定 Eval 完成：4 个内置 FakeLLM case 复用真实 run loop，覆盖直接完成、读文件、错误恢复和审批拒绝；记录完成/错误/Tool/耗时指标，生成有界原子本地报告，并以稳定 CLI 退出码作为离线门禁。验收同时补齐 Automation/Eval 本地状态忽略规则，并修复 Windows 下拒绝 POST 时未消费有界 body 导致的 10053 连接中止；源码、D 盘全量、detached、wheel 与污染配置真实 CLI 复验通过。
- Phase 3C 可审计 Automation 完成：新增显式前台固定间隔 worker、定义启停、latest-slot 幂等 claim、durable attempt/notification、取消与崩溃恢复；复用同一 Provider/MCP/run lifecycle、workspace lease 与安全链，且不提供自动审批。验收修复缺失 Skill 静默降级、超长异常卡住 running、summary 路径未绑定 run 和多行 CLI 审计四类问题；源码、detached 全量、wheel 与真实 CLI 通过。
- Phase 3B 可审计 Memory 生命周期完成：保留旧 JSONL，复用共享文件锁与原子发布；candidate accept/reject 只有一个终态，entry revise/delete/history 保留来源与修订链，模型检索和 Workbench 只读取当前 active 叶节点。新增真实 CLI 命令并修复长 UUID 状态行被 Rich 自动折行；源码、wheel 与真实命令验收通过。
- Phase 3A 可恢复任务生命周期完成：CLI、HTTP/SSE 与 React 共用取消、整轮超时和单 workspace lease；job/event 持久化支持服务重启后的 `interrupted` 终态，异常回合用用户新消息安全 resume 且不重放旧 Tool；受控命令取消会终止父子进程树。源码、wheel、真实服务与可见浏览器验收均已通过。
- Project vNext 完成定义已按个人生产工具与完整作品重新收口：阶段 0–3 是核心目标，阶段 4–5 改为需求触发项；最终门禁覆盖对话、生成、前端、后端/API、CLI、打包与真实浏览器，并要求修复后整套复跑。
- 修复异步新会话首次详情读取竞态：`ChatRuntime.start()` 现在只对尚未持久化的 session 在发布 ID 前走既有原子保存路径，避免 React 紧接着读取 `/api/chats/<id>` 时因 `session.json` 尚未生成而短暂返回 500。
- Frontend vNext 默认入口已切换。Phase 3I 旧壳退役也已完成：根 `/` 与 `/preview/` 复用受版本控制并随 Python wheel 发布的 React runtime；14 个旧静态文件、`/legacy/` 与只供旧壳使用的同步 `/api/chat/turn` 已删除，现行 async HTTP/SSE、安全与数据语义不变。Frontend Phase 3 已通过最终全链路缺陷清零，Phase 4–5 为需求触发项。
- Frontend vNext 阶段 2 核心功能等价：`/preview/` React 工作台从单页聊天扩展为真实工作台，覆盖 Files（浏览、预览、截断只读、snapshot-backed 编辑保存）、Runs（列表过滤、Review/Workflow/Failure/Patch Review/Recovery/Replay 只读详情、diff、二次确认恢复）、System（readiness、workspace risk、memory review 只读，config 白名单受控写，Tool 目录，资源详情跨视图跳转），并加入 10 秒安全刷新与 dirty 编辑保护。后端 HTTP/SSE schema、sandbox、snapshot、run store、config write 零改动；根 `/` 仍是旧静态 Workbench，不切换默认入口、不删除旧资源。不含 Monaco、真实 terminal、递归搜索、Git 工作区与生态管理生命周期。

- Frontend vNext 阶段 1：新增 `/preview/` React/Vite App Shell 与真实 Chat 纵切，覆盖三主题深浅模式、REST/SSE Adapter、工具与审批状态、历史重建、响应式会话轨道、单层状态 Canvas、reduced-motion 和 Lucide-only 门禁；静态服务安全解析目录 index、对可压缩资源协商 gzip，CSP 仅对 style 放宽 inline 支持并继续严格禁止 inline script。旧 `/` Workbench 与 HTTP/SSE Interface 不变。
- 扩展管理面收尾：config 加载时对未知 hook 名与永不触发的 blocking hook 发警告，新增 `agent hooks list`；`agent mcp show` 静态显示单 Server 的来源、状态与解析配置（不起进程）；顶层 `agent doctor` 聚合 MCP/Skills 一行式摘要；新增 `agent config set/unset` 受控项目 config 写命令，与 Workbench 共用 `config_write` 的验证与原子发布路径，拒绝 `sandbox=danger-full-access` 与 `approval=never`。Workbench 写接口、自动重连、marketplace、registry 与远程来源仍不在范围。
- Provider Adapter 能力声明：`ProviderCapabilities` 类级声明 + `ProviderSpec` 注册表取代 runtime getattr 散点探测与 CLI provider 名字分支；能力只描述本地 streaming/native-tools 路径，不冒充 endpoint/模型能力；auth 元数据区分必需与可选 key，`config show` 与 doctor 统一读取 workspace secrets；`native_tools = true` 而 Adapter 不支持时发 `capability_warning` 并照旧降级 JSON 协议；`provider smoke` 由注册表准入。不含 reasoning/context 等模型级声明、模型选择与 Workbench 能力暴露。
- 整体健康修复：Workbench Provider 状态与 registry 对齐，可选 API key 不再误报；服务只允许 loopback 绑定并拒绝异常 Host/跨源写入，请求线程可随服务退出；同会话 turn、重命名与删除互斥，项目配置和会话 JSON 通过现有原子发布原语写入；Office 文档读取器补充可安装 extra。
- 可管理的本地扩展生命周期：MCP 增加 managed fragment、启停状态与 `agent mcp list/validate/set/enable/disable/remove/doctor`，手写 `mcp.toml` 保持只读兼容；Skills 增加用户级 store 与 `agent skills validate/install/enable/disable/update/package/remove/doctor`，支持目录与 `.skill.zip` 两种本地来源。共享的用户存储原语（文件锁、canonical path、原子发布、事务记录）收敛到一处，崩溃后只能观察到完整旧状态或完整新状态；静态命令从不启动 Server，`doctor` 是唯一 live probe；不含 Marketplace、registry、远程来源、Workbench 写接口或自动重连。
- Skill 文档兼容 UTF-8 BOM：Windows 编辑器保存的 `SKILL.md` 不再被误报为缺少 frontmatter，与用户 MCP 配置读取保持同一容忍度。
- MCP Server 故障隔离：`ready` 之后单台 Server 的 request timeout、进程退出或 transport 失败只淘汰该 Server，健康 Server 与内置 Tool 继续可用；首次 discovery 仍为全有或全无，且不自动重放或重连。原生工具调用的空 `arguments` 现在等价于 `{}`，不再进入 repair 通道。

- MCP 故障隔离与兼容性：Runtime ready 后单个 stdio Server 的 timeout、EOF、退出或 transport/protocol 故障只淘汰该 Server，其他 MCP 与内置 Tool 继续可用；OpenAI-compatible 空白 `arguments` 归一化为 `{}`，非空畸形 JSON 仍走 repair。
- 本地 stdio MCP Tool：新增用户级配置、官方 SDK 生命周期与动态 Tool Catalog；CLI、Chat 和 Workbench 共用现有 schema 校验、Skill、policy、逐次审批、observation、脱敏与 trace，并在退出或失败时关闭 Server 进程。
- Workbench 编码任务验收修复：流式模型碎片按小批次写入 SSE，设置页可切换 `mode`，`code-dev` 明确优先最简正确改动与标准库。
- 命令白名单:新增 `allowed_commands` argv 前缀配置;首 token 忽略大小写与 `.exe`,后续 token 精确匹配;shell/network/dangerous 硬拒绝、审批与路径沙箱保持不变;CLI、审计日志和 Workbench 可只读查看生效值。
- 错误恢复:可恢复的工具错误(TOOL_FAILED/TIMEOUT/SANDBOX_VIOLATION/INVALID_ARGUMENT/POLICY_DENIED)回喂模型自我纠正,新增 `max_consecutive_errors` 配置(默认 3),连续错误耗尽预算才终止;写操作成功结果同样回喂;迭代预算剩 2 次时提醒模型收尾。
- 移除 run loop 中的中文关键词短路(`_direct_chat_answer` / `_direct_external_list_path`),所有输入统一走模型路径。
- Provider 泛化:新增 `openai-compat` provider(可配 `base_url` / `api_key_env`,api key 可空),DeepSeek 变为薄预设层,现有配置零破坏;可直接接入 Ollama/vLLM 等本地 OpenAI 兼容端点。
- 原生 function calling:`native_tools = true` 时 deepseek/openai-compat 走原生工具调用(含流式分片拼装),所有动作皆工具,`tool_choice: "auto"`(thinking 模型不支持 `"required"`),无工具调用的纯文本回复走 repair 通道;JSON 协议保留为 fallback,fake provider 自动回落。
- Workbench 流式输出:模型思考(reasoning_content)/正文/工具参数分片打标(`model_stream_chunk` 事件含 kind/text)实时渲染;输入区精简为联网/电脑文件/原生工具三个可点开关与工作过程显示开关(localStorage 记忆);`native_tools` 开放 Web 配置写入;修正最大化窗口下用户消息贴左、回复居中的对齐问题。

## 2.1.0 - 2026-07-08

- 安全硬化：保护 `.agent/` 内部状态写入，收敛 Workbench 动态 HTML 注入面，并清理过期 SSE 聊天任务。
- 工程整理：同步项目版本、建立变更日志、清理重复文档和过时路线图表格。
