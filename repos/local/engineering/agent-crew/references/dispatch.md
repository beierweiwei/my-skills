# 派活与收口（dispatch）

> 用途：派活/收口规则唯一正文｜何时读：派单、收口、状态机判定前｜体量：≈18KB｜章节：D1–D10、S1–S4、F1–F3/F7–F9、并行门槛｜下一跳：receipts.md（回执）、crew-rules.md（编号索引）
> 唯一正文：工单纪律 D1–D2/D8–D9、角色→模型选择（§0）、剧本路由、状态机 S1–S4（S4.3 除外）、收口 F1–F3、可验证单元 F7–F9、并行派单门槛。
> 读者：总舵、大副。worker 交付纪律正文在 [receipts.md](receipts.md)；回执字段在 [receipts.md](receipts.md) R2。编号索引见 [crew-rules.md](crew-rules.md)。

## D 派单

- **D1 工单五段**：每张工单写齐目标（业务状态一句话）、现状（路径引用 + 已知线索；返工/修复/升级可写上一轮结论，未知写「待 builder 定位」；执行/修复/性能类另写当前状态——目标功能是否已实现、开关或配置是否生效（自查命令→回读值）、期望值与实测回读，不适用写理由）、边界（能改/不能改；推送、删除数据须 Captain 授权；worktree/分支清理由总舵/大副按流程执行；合并按评审 PASS 由总舵/大副执行）、验收断言（可现场复现；按改动类型给证据类型/层级，见 `verification-redlines.md` VR5）、证据落点（回执 evidence 指向哪里）+ 一行「按你的角色回执规范回执」指针；不抄回执字段、角色职责、常用命令。**任务查询**：`crew-ops.py task show <id> --file`（列 active 用 `crew-ops.py task running|open|ready`），见 `orchestration-core.md`「公共操作单一入口」。缺段不得派出；**根因不在派单侧强制填写（T183）**——根因由 builder 在实施时定位并落盘，未找到根因不得开始改代码（无法定位则 blocked）。执行类另按 D10 写任务类型、固定输入、成本上限与停手条件。**brief 精简（T176）**：执行类 brief ≤15 行/1KB、调查类 ≤25 行；r2/r3 回单只写「上一轮结论 + 本轮增量」，不重抄五段；规则正文只给指针，不复制。**规则类目标（硬）**：规则/过滤/闸门/权限/状态机类执行工单，目标须写「业务意图 + 不变量 + 不该拦截/触发的边界（旧数据/自动消息/已处理/无上下文）」；只写「X 生效」不足以派单，helm 派单前补齐。
- **D2 只给边界不给做法（硬）**：工单**只写**目标、边界、验收断言、证据要求、成本上限与停手、**真源指针**（「以 X 为准」）；**禁写实现方式与结论式做法**——「导出到/复制到/移动/改为/执行以下步骤」等路径、命令序列、字段级设计、行数预算一律不写；边界写可改/不可改范围（文件/目录/精确路径），用于越界判定（F5）与占用核对，不是实现步骤白名单，也不是固定输入；根因属上下文，不属实现步骤；实现方式由 worker 现场决定并回写证据。**反例（FB-025/T34，2026-12-08 脱敏）**：工单写「从既有 ic_auth.json 导出到平台期望位置」，与 `references/login.md` 禁跨会话复用/复制 cookie 红线冲突，worker 照单执行致安装错误、多耗两轮；正确写法＝目标「平台能完成鉴权」+ 真源指针「以 `login.md` 为准」。preflight 对执行类工单的实现式措辞 warn（`preflight.ticketWording`，可配关键词/关闭）。
- **D3–D6（worker 面）**：单写者入界、最小改动、扩围先 AMEND、发现清单——正文见 [receipts.md](receipts.md)「worker 交付纪律」；本文件不重复。
- **D8 YOLO 派单**：`dispatch.py start` 不手传 `--permission-mode`（手传被拒）；qoder/claude 的权限模式由配置 `agents.permissionMode` 自动补传并记录来源；opencode 由角色模板 frontmatter `permission:` 块承担。所有角色无例外；派单记录与回执写明 permissionMode 及来源；只在工单边界内免确认，推送、删除数据须 Captain 授权；worktree/分支清理由总舵/大副按流程执行；合并按评审 PASS 由总舵/大副执行；数据安全红线不放宽。权限缺失由 pane-audit 的 `yolo-missing` 巡检告警。
- **D9 派单前置纪律**：行为参数（阈值/频率/默认值）必须给依据（口径来源/对标/数据），拍脑袋数值禁止进工单；改动既有机制/规则/参数前先答原设计意图——原设计的合理内核是什么、新方案是否破坏、使用者视角体验（频率/打扰/噪音）如何；审查不过不派单（流程骨架见 `templates/playbooks/dispatch-preflight.md` Phase 0，项目层同名剧本可扩展）。派单前自检是否重复/偏离目标/低收益（T180/T185）：重复/无意义/低收益派单=P0 级 bug，命中即不派或撤单；禁止无意义等待/安全闸门/审批（红线除外），工作流最简、先达成目标再完善。`dispatch.py prompt/notify` 发送前查任务状态表（`crew_taskstate.py`：同 task 或同目标+同正文命中在途/近 1 天完成即拒发并给回执引用；`--force` 留痕放行）；范围扩展指令显示已排队时先 `dispatch.py prompt --flush` 并核 pane，不得直接另起工位；确需新工位前确认原工位已关闭。**ctx 来源与未知放行（T223/FB-032/T253）**：ctx 唯一来源＝statusline 写出的 `<crew-dir>/ctx/<session>.json`（按 session/pane 精确匹配 + TTL；缺失/过期/schema 非法/不匹配一律未知，**不读屏**）；任何队列项/投递目标 ctx 未知一律放行并审计 `ctx_unknown_allowed=1`（含 task/source/pane）；ctx 有数值仍走正常阈值门，超限照拒。`start --message-file` 首单落 `source=start-message` 供审计；首单预查重命中幂等 `dispatch-skip` 时 fail-loud（rc=2，不创建空转工位，提示用 `--replay` 重跑并在台账记 attempts）；`--allow-unknown-ctx` 保留兼容（未知已默认放行）。flush 中已知高 ctx 被拒（全拒或混合队列部分被拒）必须非 0 退出并逐条列保留项与原因；未知 ctx 不再产生 `needs_allow_unknown_ctx`。排队消息超过 TTL（3600s）降级人工时主动通知 sender（本仓 inbox + Herdr），不等人工下一次 flush。
- **D10 派单前任务分类与执行类固定输入（T170/T181）**：每张工单先标任务类型并给去向：决策→helm/planner；分析→Scout/调查剧本；执行→builder/runner（固定输入：名单/ID/路径/字段/命令/期望回读值 + 生效自查；不依赖开关/配置时写「不适用+理由」；执行前自查未生效→blocked，不开跑；成本上限：轮次 ≤3/时长/工位数/token；停手条件：超限或缺输入→blocked）；复核/复评类→reviewer（commit 即固定输入，写定向检查范围，不写「复跑全量 gate」；需验证 gate 本身时改标分析类并给 timebox；阶段口径见 `review.md`）。固定输入列不全不得硬标执行。所有执行类工单派前跑 `crew-preflight.py --ticket`，enforce rc≠0 不派；固定输入脱敏，客户名单/凭据不写原值，用引用路径或哈希；凭据只放 `.scratch/` 或平台 env。ctx 上限用 `helm.ctxWarn`/`helm.ctxHandoff`，不另设数字；时间上限才写新字段。成本上限是硬开关，到限即停；同一问题超过 3 轮直接放弃（判据见 `plan-discipline.md` §1）。子条按 T 编号检索：T175 / T192 / T201 / T196 / T237 / T239（见 `review.md`）。
  - **T175 派单时机与合批（D10 子条）**：三分流——①立即派：P0/安全数据红线/不可逆/Captain 明确「现在就做」；②先 D7 后派：关键决策；③默认攒批：其余。合批触发（任一）：同源、同文件同模块、同窗口非 P0；不合批：关键决策、依赖顺序、跨客户仓、P0、改动冲突。关批口径：当前空闲直接派；有工位在跑且新任务不适合追加时开 10 分钟窗口，中间新增问题自动做合批判断、能合则合，10 分钟到即动手；Captain「现在就发」提前关批。批次形态：一个 worktree + 一个工单（多 ref）+ 一次评审 + 一次合并点全量 + 一次发布；设计按内容定——含新功能/模块或流程规则正文改动→一份设计，纯小改批次不强制设计、只写增量边界（T179）；plan 记 `batch:<日期>-<主题>`；批次默认代决（清单写 plan 可直接开工，Captain 可随时叫停/拆分）。非安全/非阻断 P1 攒批，安全/阻断 P1 立即派。brief 预算（T176）：执行类 ≤15 行/1KB、调查类 ≤25 行；返工/复审回单只写增量与上轮结论，不重抄五段。preflight Phase 2/4 按本子条勾选。
  - **T192 读取预算（D10 子条）**：正文见 `orchestration-core.md`「T192 worker 启动期读取预算」；preflight 对执行/复核工单缺项 warn、`preflight.taskScope.mode=enforce` 拒派；dispatch 给 worker 的 prompt 默认附 ≤300B 读取预算块（`--no-read-budget` 或 `dispatch.readBudget=false` 关闭），message 正文不变。
  - **T201 既有流程前置（D10 子条）**：调研/评估类工单须写「已查既有流程：<process-index 指针/无命中>」，preflight 缺项 warn、enforce 拒派；已有流程直接派执行，不派调研。
  - **T196 诊断任务（FB-128，D10 子条）**：总舵最多 ≤2 条入口确认（只确认是否/在哪/归谁）；跨 ≥2 系统、多数据源或多表取证一律派 scout/runner 承接「诊断任务」并标分析类，工单写目标/验收断言/证据指针/成本上限/停手；总舵只聚合与上抛，不逐条跑 SQL/日志/跨系统查询；worker 自检项（preflight/guard 告警、编排问题）同转诊断任务，不代查。
  - **T237 同类单工位（D10 子条）**：工单「事项类别」=`task_kind`（cleanup/ops/docs/feature/bugfix/investigation/review，`crew_task.py create --task-kind` 同源）；一个意图一个 work item，轮次/目标建 children（`depends_on`），不新开工位；`cleanup/ops/docs` 为简单同类，本仓已有同类 active owner/工位时 `dispatch start` rc=2，先 `reuse --task-kind` 或 `prompt --agent <owner>` 复用；容量 ≥ warn 时同类新建一律先复用。`taskClassGuard.allowParallel` 条目必须带 `expiresAt`（ISO8601），缺失/非法/已过期一律不生效。逃生口 `--force --reason <≥10 字>`（helm/firstmate/手工 CLI 或 `taskClassGuard.forceActors`；3 次/小时，留痕）。结构问题由 doctor `runtime.task_class`、preflight `taskclass`、`crew-lint.py --runtime` 只读列出，不自动 close。规则类工单的 `## 验收断言` 须含边界反例矩阵（输入 → 期望放行/拦截）；零脚本，由 helm 派单前人工核对，不新增 preflight 校验。
- **qoder 内联参数与 pane 就绪（T280/FB-161，herdr ≥0.9.5）**：`dispatch.py start` 对 qoder 的 `--append-system-prompt` 参数做 AGENT_ARG 安全单行化——Unicode Cc 控制字符（换行/CR/制表/C0/C1/DEL）替换为空格，保留角色真源指针与完整装配正文；非空与 UTF-8 字节上限（100000B）校验 fail-loud。herdr 0.9.5 的 AGENT_ARG 拒绝控制字符（`invalid_agent_argument`，rc=1），此类拒绝与 agent start timeout 均产出简明 rc≠0 错误与可执行提示（核对 `herdr --version ≥0.9.5`、参数编码/长度、pane 就绪），不静默/不 dump 长参数。所有 runtime 在 `herdr agent start` 前执行 `herdr pane wait-output --source visible --regex '\S' --timeout <ms> <pane>` 等待新 pane shell 可见输出就绪（消除新建 tab 后立即 start 的 30s timeout）：默认 10000ms，优先级 `CREW_PANE_READY_TIMEOUT_MS` > `.crew/orchestration.json` 的 `dispatch.paneReadyTimeoutMs` > 默认，`0`=跳过等待；超时或 pane 不存在 fail-loud 并提示调整配置/检查 pane/确认 herdr ≥0.9.5。
- **prompt 随发 claim 提示（T98/FB-076）**：`dispatch.py prompt` 对会写项目文件的切片角色（helm/firstmate/reviewer/scout 除外）在消息尾部、回执行之前追加 O1 占用提示（写前 `crew-ticket.py claim`、写完 `release`，已含则不重复）；已启动工位重载/派单同样生效。
- **prompt ctx 安全门（T69/T144/T169/T223）**：`dispatch.py prompt` 对切片 worker 的已知 ctx 强制阈值门（>40% 拒派新切片、≥60% 拒派关闭重建）；ctx 只从 statusline 文件读取（缺失/过期/schema 非法/不匹配即未知，不读屏），未知一律放行并审计 `ctx_unknown_allowed=1`，不再 fail-closed（`--allow-unknown-ctx` 仅保留兼容）。compact 补救用 `prompt --compact` 投递——>40% 放行并落 agent-log `compact=1`，≥60% 不豁免；compact 投递后有界等待 statusline 刷新（默认 12s，`CREW_COMPACT_REFRESH_TIMEOUT` 可配/0 关闭；刷新成功报前后读数，超时仍 rc=0 但明确提示勿立即重试并给重试/重投命令，`--json` 附 `compactRefresh`，agent-log 记 `compactRefresh`）；compact 语义随队列项落盘（`--flush` 不接受整批 `--compact`）。firstmate 同样走本门，阈值读 `helm.ctxWarn/helm.ctxHandoff`（`>=` 预警线拒派新切片、`>=` 交接线要求交接/换副舵）；helm 自身交接机制不在本门。flush 的 ctx 门与直投同口径：未知放行，已知高 ctx 被拒非 0 并给原因。阈值语义为 `>40%`（恰 40% 放行）与 `≥60%`。`herdr agent list` 本身不可用属环境错误（rc=3，`ctx-env-error` 留痕），不按 ctx 未知放行；guard/doctor 的 ctx 也读同一 statusline 文件源，未知只记录/告警、不自动动作。派前口径与流程见 `templates/playbooks/dispatch-preflight.md` Phase 2。

## §0 角色→模型选择（配置口径）

- 配置位置：`.crew/orchestration.json` 顶层 `agents`（`default` / `roles` / `playbooks`）；backend ∈ {qoder,opencode,claude}；默认 roles＝builder/planner/reviewer/adversary/scout/runner；init 默认生成，存量缺键按默认回落。
- 优先级：剧本级角色 > 全局角色（`agents.roles.<role>`）> `agents.default`；`model` 为空＝该通道默认模型（派单不传 `--model`）；缺配置回落 `default`，默认 backend 为 `qoder`。
- runtime/backend 一致性（T275/FB-158）：显式 `--runtime`（或实际解析 runtime）与候选条目声明 backend 不一致时，不下发该 backend 的 model（跳过该候选，走通道默认空 model；同 backend 级联不变；显式 model 最高优先）；`modelSource` 记 `roles.<role>`/`default`/`backend-mismatch(...)`/`default(skip ...)` 便于审计。
- runtime 解析与 fail-closed（T254）：`dispatch.py compose/start` 未显式 `--runtime` 时按 `agents.roles.<role>` > `agents.default` > `<crew-dir>/dispatch-agents.json` 同 role 最新 `startedAt` 记录解析现役 runtime；无现役记录回落默认 `qoder`。registry 损坏/不可读/顶层非 JSON 对象或最新记录并列歧义时 **直接报错（rc≠0，不回落 default qoder）**，错误文案区分「损坏」与「并列/歧义」并附文件路径、异常摘要与修复命令：先 `python3 scripts/doctor.py --only registry.runtime` 核对，修正/移走损坏或并列记录后重新 `python3 scripts/dispatch.py start --role <role>` 重建注册表（角色/配置缺失先 `python3 scripts/init.py --yes`），或显式补 `--runtime qoder|opencode|claude`；显式 `--runtime` 优先且不读 registry。
- 透传：派单时把选出的 model 传给 `python3 scripts/dispatch.py start --model <model>`；空 model 不传（走通道默认）。
- 切换/切回只改 1–2 行：改 `agents.roles.<role>` 或 `agents.playbooks.<playbook>.roles.<role>` 的 `backend`/`model`，不改剧本与派单命令。
- 剧本正文只声明 owner 角色，不写模型/后端；派单方按上述优先级解析，实际 backend/model 记录到回执/工位（summary/findings 或工位标签）。
- claude 通道（T57 起三栈一等公民，两条通路）：① 交互工位（长驻编排）走 `python3 scripts/dispatch.py start --role <role> --runtime claude`——herdr `--kind claude` 启动 + 首条消息注入 `.claude/agents/crew-<role>.md` 角色装配（缺失/过期拒绝 rc=1），模型经 `-- --model <model>` 透传，角色 frontmatter 的 `disallowedTools` 经 `--disallowedTools` 下发到工具层（T154：非总舵角色禁用 AskUserQuestion 等交互式选择框）；② headless 只读外部调用走 `python3 scripts/crew-claude.py run --role <role> --prompt <prompt.md> --out-dir <输出目录>`（报告/stderr/rc/meta 一次落盘）。两条通路都禁止绕过统一入口直调 claude；权限审批对话框由人工处置，不代批。
- 审计口径：技能层 `templates/playbooks/*.md` 随分发剧本（README 文档除外）不得出现角色/模型赋值（`backend`/`model` 键、具体模型 ID）；项目层 `.planning/playbooks/` 由项目自管。安装命令的 runtime 目标（如 `--agent qoder-cn,claude`）不属角色模型。

## 剧本路由

- 通用剧本在 `templates/playbooks/`（README 为选板），项目层 `.planning/playbooks/` 同名覆盖；项目层骨架由 init 渲染，已有内容不覆盖。
- 按任务类型选剧本，剧本名与来源层记入流 plan `## Decisions Made`；Phase 骨架逐字铺进 `task_plan.md`，步骤进 `## Phases` 留痕。

## S 状态机（S1–S4）

- **S1 任务状态放行条件**：

  | 迁移 | 放行条件 |
  |---|---|
  | "" → ready（创建） | helm/firstmate 写；D1 优先于本表；带 depends_on 时创建即检环 |
  | ready → running | owner 开始，或 helm/firstmate 指派；文件占用无冲突 |
  | running → done（work） | owner 带 evidence；无证据不得 done |
  | running → done（verification） | 验收 owner ≠ 实现任务 owner；带 verdict PASS\|FAIL |
  | owner 失联代标 done | helm；须已有 owner 回执，记 source=helm |
  | running → blocked | reason：dependency:<id> / need:<missing>；need:stalled 只能 guard |
  | blocked → running/ready | owner/helm；依赖满足自动 ready；依赖失败叫醒 helm |
  | 任意 → cancelled | helm/firstmate（或 owner） |

- **S2 工位状态**：`starting → working → blocked / done → closed`；`idle ≠ done`；`done` 必须有回执；`closed` 才可从注册表删除。
- **S3 派生与幂等**：状态从工单、回执、注册表、plan 派生，不新建数据库；非法迁移拒绝或告警；动作按幂等键去重；崩溃后由事件日志（`<git-common-dir>/crew/events.jsonl`）重建已应用状态。
- **S4 稳定性八条验收**（任意一条不成立即视为不稳定，不得发布）：
  - **S4.1 不丢任务**：running 任务必须有回执或超时告警，不因监控中断、重启或换舵而消失。ctx 未知一律放行并审计 `ctx_unknown_allowed=1`，任务不被 ctx 门静默滞留；已知 ctx 仍按 `>40%`/`≥60%` 阈值门，被拒（含混合队列部分被拒）flush 非 0 并给原因；排队过期转人工时主动通知队列项 sender（稳定 id 幂等，T223/FB-032）。
  - **S4.2 不重复派单**：同一工单/动作幂等，重复触发不产生第二份派单或第二次执行。
  - S4.3 不假完成：worker 面正文与证据要求见 [receipts.md](receipts.md)「worker 交付纪律」，本文件不重复。
  - **S4.4 不跳步**：非法状态迁移必须拒绝或告警，不得静默放行。
  - **S4.5 崩溃可恢复**：事件日志与派生状态可重建已应用状态；重启后不丢任务、不重复执行。
  - **S4.6 可观测**：任务状态与历史（status/history）一屏可查，不靠翻聊天记录或日志拼状态。
  - **S4.7 并发安全**：占用、单写者、原子写、锁共同成立（O1–O3、P1–P3），并发下不互相覆盖。
  - **S4.8 低 token**：检查在脚本内完成，正常零输出；不靠长提示词或人工逐项核对维持稳定。

## F 收口（F1–F3、F7–F9）

- **F1 核验四件**：收口必须核对 numstat（改动规模）、commit（T242 worker 自行提交；含可选 worktree/branch，不再代收 changed_files 文件清单）、工作区状态（未提交与越界文件）、回执四要素（改动·问题·决策·遗留）、测试结果（命令 → 通过/失败）；缺一不收口。关键决策类交付另核 D7 对抗审查结论与证据（报告路径 + PASS/P0 清零记录），缺失不收口、不得报完成。
- **F2 提交范围（T242）**：worker 自行提交且只含本单改动（显式路径/独立 worktree），不夹带无关改动；总舵/大副不代收文件清单、不代暂存。
- **F3 plan 更新**：owner 收到回执后必须更新对应 plan 的阶段 Status、Next Step 与证据指针；回执不替代 plan，未更新视为未收口。写前记账：每批工具调用前先更新 Next Step 与在途，崩溃或换舵时以磁盘为准。
- **F7 sequence-verifiable-units**：工作切成可独立验证的最小单元，前一单元验证通过再开下一个，禁止最后批量补验。
- **F8 test-behavior-not-implementation**：测试断言对外行为与契约，不断言内部实现细节，重构不因实现变动而重写测试。
- **F9 build-the-lever**：一次性验证沉淀为可复用的脚本、检查或看板，让同类验证自动完成，不重复手工操作。

## 并行派单

- 同一批并行工位 ≤4；派发前必须有依赖分析（输入/输出、依赖图、判定），落点与判定表见 [parallel-worktree.md](parallel-worktree.md) §5.6.1，工单固定节 `## 并行依赖分析` 由 preflight 校验。
- 共享同一文件或同一安装根的切片一律串行（单写者 P1）；安装/同步回主仓串行执行，worktree 只改源、不安装。
- **派完即返回**：不用前台 `--wait` 或轮询；监听走 `agent-watch`/guard，回执落 inbox 后按 G 叫醒核收。
