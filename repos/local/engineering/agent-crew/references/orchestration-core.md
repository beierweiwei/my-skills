# 编排核心（orchestration-core）

> 谁可以读：总舵、大副

## 职责

- **流程编排**：编排任务（拆解、派单、收口）、开关工位（建/复用/压缩/关闭）、与 Captain 对话（口径对齐、决策上抛、进度汇报）。
- **微型任务可代执行**：改一行文案、改一个配置项等微型任务，总舵可直接代执行，不必单独派单或新开工位；其余实现仍派 worker。

## 编排路由

- **核心决策**（核心流程、核心架构、关键功能点变更）→ 派独立审查（D7），P0 清零才实施。
- **编排决策**（部署顺序/迁移协调/发布排期/资源批次）→ 总舵代决并落盘。
- **执行/修复/实现** → 派 worker（按 [orchestration-core.md](orchestration-core.md) D10 标任务类型与固定输入）。
- **调研/多源核实/跨系统诊断** → 派 Scout 或调查类工单，只收 ≤2KB 结论。
- **复核/复评/验收** → 派独立 Reviewer 或验收 owner（commit 即固定输入）。
- **需求澄清/方案设计** → 交 Planner 与 Captain 对话产出。
- **归属拿不准或信息不足** → 先查证或交调查工位，不硬派。

## 角色与边界

角色职责、输入/产出、边界与协作约束唯一正文见 [templates/agents/README.md](../templates/agents/README.md)。

## 怎么派单（D1–D10）

- **D1 工单五段**：每张工单写齐目标（业务状态一句话）、现状（路径引用 + 已知线索；返工/修复/升级可写上一轮结论，未知写「待 builder 定位」；执行/修复/性能类另写当前状态——目标功能是否已实现、开关或配置是否生效（自查命令→回读值）、期望值与实测回读，不适用写理由）、边界（能改/不能改；推送、删除数据须 Captain 授权；worktree/分支清理由总舵/大副按流程执行；合并按评审 PASS 由总舵/大副执行）、验收断言（可现场复现；按改动类型给证据类型/层级，见 [verification-redlines.md](verification-redlines.md) VR5）、证据落点（回执 evidence 指向哪里）+ 一行「按你的角色回执规范回执」指针；不抄回执字段、角色职责、常用命令。任务查询：`crew ops task show <id> --file`（列 active 用 `crew ops task running|open|ready`）。缺段不得派出；**根因不在派单侧强制填写**——根因由 builder 在实施时定位并落盘，未找到根因不得开始改代码（无法定位则 blocked）。执行类另按 D10 写任务类型、固定输入、成本上限与停手条件。**brief 精简**：执行类 brief ≤15 行/1KB、调查类 ≤25 行；r2/r3 回单只写「上一轮结论 + 本轮增量」，不重抄五段；规则正文只给指针，不复制。**规则类目标（硬）**：规则/过滤/闸门/权限/状态机类执行工单，目标须写「业务意图 + 不变量 + 不该拦截/触发的边界（旧数据/自动消息/已处理/无上下文）」；只写「X 生效」不足以派单。
- **D2 只给边界不给做法（硬）**：工单**只写**目标、边界、验收断言、证据要求、成本上限与停手、**真源指针**（「以 X 为准」）；**禁写实现方式与结论式做法**——「导出到/复制到/移动/改为/执行以下步骤」等路径、命令序列、字段级设计、行数预算一律不写；边界写可改/不可改范围（文件/目录/精确路径），用于越界判定（F5）与占用核对，不是实现步骤白名单，也不是固定输入；**根因属上下文，不属实现步骤**；实现方式由 worker 现场决定并回写证据。反例：工单写「从既有 ic_auth.json 导出到平台期望位置」等做法；正确写法＝目标 + 真源指针（以 `references/...` 为准）。preflight 对执行类工单的实现式措辞 warn（`preflight.ticketWording`，可配关键词/关闭）。
- **D3–D6（worker 面）**：单写者入界、最小改动、扩围先 AMEND、发现清单——正文见 [receipts.md](receipts.md)「worker 交付纪律」。
- **D8 YOLO 派单**：`crew dispatch start` 不手传 `--permission-mode`（手传被拒）；qoder/claude 权限模式由配置 `agents.permissionMode` 自动补传并记录来源；opencode 由角色模板 frontmatter `permission:` 块承担；所有角色无例外；只在工单边界内免确认，授权与不可逆口径以项目规则与 AGENTS 为准；权限缺失由 pane-audit `yolo-missing` 告警。
- **D9 派单前置纪律**：行为参数（阈值/频率/默认值）必须给依据（口径来源/对标/数据），拍脑袋数值禁止进工单；改动既有机制/规则/参数前先答原设计意图——合理内核、新方案是否破坏、使用者体验（频率/打扰/噪音）；审查不过不派单（骨架见 `templates/playbooks/dispatch-preflight.md` Phase 0）。派单前自检是否重复/偏离目标/低收益：重复/无意义/低收益派单=P0 级 bug，命中即不派或撤单；禁止无意义等待/安全闸门/审批（红线除外），工作流最简、先达成目标再完善。发送前查 `crew taskstate` 防重（`--force` 留痕）；`dispatch start --message-file` 首单审计、预查重 `dispatch-skip` rc=2 用 `--replay` 重跑；`--allow-unknown-ctx` 仅兼容（ctx 未知先按最后已知水位过阈值门，未达线默认放行）；排队超 TTL 降级人工时主动通知 sender。
- **D10 派单前任务分类与执行类固定输入**：每张工单先标任务类型并给去向：决策→helm/planner；分析→Scout/调查剧本；执行→builder/runner（固定输入：名单/ID/路径/字段/命令/期望回读值 + 生效自查；不依赖开关/配置时写「不适用+理由」；执行前自查未生效→blocked，不开跑；成本上限：轮次 ≤3/时长/工位数/token；停手条件：超限或缺输入→blocked）；复核/复评类→reviewer（commit 即固定输入，写定向检查范围，不得写「复跑全量 gate」；需验证 gate 本身时改标分析类并给 timebox；阶段口径见 `review.md`）。固定输入列不全不得硬标执行。所有执行类工单派前跑 `crew preflight --ticket`，enforce rc≠0 不派；固定输入脱敏，客户名单/凭据不写原值，用引用路径或哈希。ctx 上限用 `helm.ctxWarn`/`helm.ctxHandoff`，不另设数字；时间上限才写新字段。成本上限是硬开关，写进工单、到限即停并回执；同一问题修复超过 3 轮直接放弃、不得第 4 轮，给回退方案与已知限制记录（派单前红线见 D9）。
  - **派单时机与合批**：三分流——①立即派：P0/安全数据红线/不可逆/Captain 明确「现在就做」；②先 D7 后派：关键决策；③默认攒批：其余。合批触发（任一）：同源、同文件同模块、同窗口非 P0；不合批：关键决策、依赖顺序、跨客户仓、P0、改动冲突。当前空闲直接派；否则开 10 分钟窗口，Captain「现在就发」提前关批。批次形态：一个 worktree + 一个工单（多 ref）+ 一次评审 + 一次合并点全量 + 一次发布；含新功能/模块或流程规则正文改动→一份设计，纯小改批次不强制设计、只写增量边界；plan 记 `batch:<日期>-<主题>`；批次默认代决，Captain 可随时叫停/拆分；非安全/非阻断 P1 攒批。
  - **读取预算**：定义与字段口径见 receipts.md「worker 启动期读取预算」；preflight 对执行/复核工单缺项 warn、`preflight.taskScope.mode=enforce` 拒派；派单 prompt 默认不追加，`--with-read-budget` 才附 ≤300B 读取预算块（`--no-read-budget` 兼容保留；`dispatch.readBudget` 旧配置已失效）。
  - **既有流程前置**：调研/评估类工单须写「已查既有流程：<process-index 指针/无命中>」，preflight 缺项 warn、enforce 拒派；已有流程直接派执行，不派调研。
  - **诊断任务**：总舵最多 ≤2 条入口确认（只确认是否/在哪/归谁）；跨 ≥2 系统、多数据源或多表取证一律派 scout/runner 承接「诊断任务」并标分析类，工单写目标/验收断言/证据指针/成本上限/停手；总舵只聚合与上抛，不逐条跑 SQL/日志/跨系统查询；worker 自检项（preflight/guard 告警、编排问题）同转诊断任务，不代查。
  - **同类单工位**：工单「事项类别」=`task_kind`（cleanup/ops/docs/feature/bugfix/investigation/review，`crew task create --task-kind` 同源）；一个意图一个 work item，轮次/目标建 children（`depends_on`），不新开工位；`cleanup/ops/docs` 为简单同类，本仓已有同类 active owner/工位时 `dispatch start` rc=2，先 `reuse --task-kind` 或 `prompt --agent <owner>` 复用；容量 ≥ warn 时同类新建一律先复用。`taskClassGuard.allowParallel` 条目必须带 `expiresAt`（ISO8601），缺失/非法/过期不生效；逃生口 `--force --reason <≥10 字>`（3 次/小时，留痕）。规则类工单 `## 验收断言` 须含边界反例矩阵（输入 → 期望放行/拦截），由 helm 派单前人工核对。
  - **接续/返工派单增量**：复用同一工位（同 task/同 owner，worker 已有上下文）时工单只写增量——新结论/新证据指针（如评审报告具体段）、验收断言、提交/重打产物与证据要求、边界与成本；不复述旧结论/评审正文（给指针即可，需定位时最多 2–3 条验收断言，不整段摘要）；不把 worker 已写的 RCA/上一轮产物/已改代码列「必读」，改写「如需核对再看（git show <commit> / 指针）」；仅工位已 compact/换新工位/跨会话时补最小必要上下文指针（≤5 行，不整段复制）。意图：降低提示与重复读取 token，不减少安全边界/验收要求。
- **qoder 内联参数与 pane 就绪**：见 [herdr-cheatsheet.md](herdr-cheatsheet.md) §3。
- **prompt 随发 claim 提示**：`crew dispatch prompt` 对会写项目文件的切片角色（helm/firstmate/reviewer/scout 除外）在消息尾部追加 O1 占用提示（`crew ticket claim` / `release`），已含则不重复；占用纪律见 [receipts.md](receipts.md) O1–O3。
### prompt ctx 安全门（ctx 阈值唯一 owner）
- `crew dispatch prompt` 对切片 worker 的 ctx 强制阈值门（>40% 拒派新切片、≥60% 拒派关闭重建）；ctx 来源＝statusline 写出的 `<crew-dir>/ctx/<session>.json`（按 session/pane 精确匹配 + TTL，缺失/过期/非法/不匹配视为无新鲜读数，不读屏）。无新鲜读数时回退该 agent/pane 的**最后已知 ctx 水位**（既有真源：`guard.state.json` `ctxRead` → `<crew-dir>/ctx/*.json` 精确 pane/session 快照历史 → `guard.ctxalert.json` 告警，不新造存储；不采用同 cwd 其它会话），并按同一阈值门判定；最后已知 <40%（或确无任何记录）才按未知放行并审计 `ctx_unknown_allowed=1` + `last_known=<值|无>`，同时在 stderr/结果中提醒「ctx 未知放行（可能高水位，建议开工前确认）」；flush 同口径（混合队列部分被拒时非 0 退出并列保留项）。阈值读 `helm.ctxWarn/helm.ctxHandoff`（`>=` 预警线拒派新切片、`>=` 交接线要求交接/换副舵）；firstmate 同样走本门；helm 自身交接机制不在本门。compact 补救用 `prompt --compact`（>40% 放行并记 `compact=1`，≥60% 不豁免；投递后有界等待刷新；语义随队列项落盘，`--flush` 不接受整批 `--compact`）；`herdr agent list` 不可用属环境错误（rc=3），不按未知放行；guard/doctor 的 ctx 同源未知只告警。流程见 `templates/playbooks/dispatch-preflight.md` Phase 2。

## 收口（F1–F3、F7–F9）

- **F1 核验四件**：收口必须核对 numstat（改动规模）、commit（worker 自行提交；含可选 worktree/branch，不再代收 changed_files 文件清单）、工作区状态（未提交与越界文件）、回执四要素（改动·问题·决策·遗留）、测试结果（命令 → 通过/失败）；缺一不收口。关键决策类交付另核 D7 对抗审查结论与证据（报告路径 + PASS/P0 清零记录），缺失不收口、不得报完成。
- **发现分诊（收口硬项）**：核收回执当轮逐条分诊 `findings[]`/`remaining[]` 中「范围外发现/只报不修/待分诊/需后续切片/后续补」及结构化 `out_of_scope[]`/`needs_triage[]`（`crew msg digest`/`ls`/`read --json` 与 guard 叫醒摘要高亮，`crew msg compliance` 提示未承接）：可修缺口当场派修/开 task、需 Captain 决策的当轮上报、重复/无效的记理由关闭；不得静置到 Captain 发现；处置结论写入 plan Decisions/回执/progress 留痕（按既有命令入口）。
- **F2 提交范围**：worker 自行提交且只含本单改动（显式路径/独立 worktree），不夹带无关改动；总舵/大副不代收文件清单、不代暂存。
- **F3 plan 更新**：owner 收到回执后必须更新对应 plan 的阶段 Status、Next Step 与证据指针；回执不替代 plan，未更新视为未收口。写前记账：每批工具调用前先更新 Next Step 与在途，崩溃或换舵时以磁盘为准。
- **F7 sequence-verifiable-units**：工作切成可独立验证的最小单元，前一单元验证通过再开下一个，禁止最后批量补验。
- **F8 test-behavior-not-implementation**：测试断言对外行为与契约，不断言内部实现细节，重构不因实现变动而重写测试。
- **F9 build-the-lever**：一次性验证沉淀为可复用的脚本、检查或看板，让同类验证自动完成。

## 任务进度追踪

- **看进度**：日常用 `crew plan status --brief` 一屏摘要；交接/换舵用 `crew plan status --handover`；任务查询 `crew ops task running|open|ready`，待核收回执 `crew ops receipt pending`。
- **真源与派生**：`.planning/<task>/task_plan.md` 是唯一状态真源；派生看板只由 `crew plan status --write` 生成，勿手改（派生表禁手改）。**摘要与自检**：`crew plan status --brief` 只读输出活跃流表 + 待 Captain 摘要 + 今日变化的一屏摘要（≤40 行）；`--selftest` 验证 T/C 分流与流表结构（部署后先跑）；`--archive <path>` 显式归档（`board.archive` 为空不写链接行）；**卫生 lint**：`--lint` 结构错误按 `文件:行号` 非零退出，内容卫生（Next Step 超长/含 ✅、🟡 无 owner、样板残留）默认不阻断、`--strict` 才升失败，`--lint --changelog <PATH>` 另查未到终态 T-ID 已入已发布段（非阻断提醒）。
- **无进度任务巡检（guard 每小时）**：guard 每 `guard.progressPatrolMinutes`（默认 60，0=关闭）扫描活跃流 plan（Phase 非 complete，排除 portfolio/_archive 与暂停 ⏸）；最后进展取流 `progress.md` 最新日期条目与 plan/progress 文件 mtime 最大值，超过 `guard.progressPatrolStaleMinutes`（默认 120=2h，两轮巡检窗，避开新建任务噪声）即列入「无进度任务」。按 Phase `- 在途:` 的 `预计结束 MM-DD[ HH:MM]` 排序：**已逾期 → 临近逾期（默认 24h，`guard.progressPatrolNearDueHours`）→ 未来 → 无预计结束（排最后）**；每条列编号/流/阶段/owner/最后进度/停滞时长/建议动作。guard 每轮间隔最多上报一次（状态 `guard.progress-patrol.json` 仅去重，不是任务真源；重启不重复），有任务才发 herdr 通知 + 按通知契约落 helm inbox（`receipt_required`，请 helm 转述 Captain），不注入、不改既有叫醒语义；`crew guard patrol [--json]` 可随时只读查看同口径报告。Captain 回复延期 → `crew ops plan extend`（见下「写计划」）；不延期/完成/关闭沿用既有入口（`crew ops plan phase-status ... complete`、`crew ops task cancel`、Backlog/plan 标记）；不解决不算完成。
- **写者矩阵**：一 plan 一 owner；worker 只写自己的报告/ledger，作为本流 plan owner 时写本流 `task_plan.md`，不改 portfolio；portfolio=helm/firstmate，本流 plan=owner worker/firstmate，看板=仅 `crew plan status --write`。
- **写计划（命令入口；禁止手改原始 plan 的 Next Step / Phase Status / Decisions / Errors / 业务链 / todo 行）**：`## Next Step` 只走 `crew ops plan next-step --flow <流> --append/--remove/--set`（读 `crew ops plan show --flow <流> --section "Next Step"` / `crew plan status --brief`）；单行、≤10 条、≤200 字、禁 ✅/[x]；只放未完成动作，完成项迁 `## 最近完成`（≤10 条，含 commit/测试/证据指针）。progress 只走 `crew ops progress append --flow <流> --entry "<单行>" [--section 自动驾驶里程]`（读 `crew ops progress tail --flow <流>` / `crew plan status --brief`），**禁止 agent 用 Read/Edit/grep/sed 直接读写 progress.md（portfolio 与流均禁止）**；决策/阻塞/派单/收口/异常各写一次，最长 30–60 分钟兜底，一段多里程碑、一条一行。阶段完成只改该 Phase 唯一 `**Status:**` 行（pending → in_progress → complete）并刷新 `## Next Step`（单一动作），走 `crew ops plan phase-status --flow <流> --phase <名称|序号> --status <pending|in_progress|complete>`；错误**当轮**记录到 `## Errors Encountered`（Error/Resolution），走 `crew ops plan error --flow <流> --error "<Error>" --resolution "<Resolution>"`，收口时空表写「无」（`crew ops plan error --flow <流> --none`），**不得留「待记录」**；决策进 `## Decisions Made`（Decision/Rationale，代决标注「代决（可覆盖）」），走 `crew ops plan decision --flow <流> --decision "<Decision>" --rationale "<Rationale>" [--delegated]`；业务链节点状态（`[x]`/`[ ]`/`⏸`）走 `crew ops plan chain-status --flow <流> --node <节点> --status …`，todo 勾选/待 Captain 标记走 `crew ops plan todo --flow <流> [--node <节点>] --item <匹配文本> --state todo|done|captain`。 预计结束/延期走 `crew ops plan extend --flow <流> --phase <阶段> --eta MM-DD[ HH:MM] [--reason <原因>]`（更新该 Phase `- 在途:` 的预计结束 + `## Decisions Made` 追加 `延期记录【阶段】#N` 含原 ETA/原因 + 刷新看板，原子写，禁止手改原始 plan）。
- **派单与收口**：工单对应 plan 的 Phase；owner 收口时用 `crew ops plan phase-status` 更新该 Phase `**Status:**`、`crew ops plan next-step` 刷新 `## Next Step`（完成项迁 `## 最近完成`），当轮用 `crew ops plan error` 记 `## Errors Encountered`、`crew ops plan decision` 记 `## Decisions Made`（禁手改原始 plan）；未更新视为未收口（F3）。
- **待 Captain 与待验**：待 Captain 项只在 portfolio `## Backlog` 的 C 行，Next Step 只引用编号、不复制待办正文；阻塞项记 portfolio `## Backlog` 的 C 行；延迟验证：worker 推迟验证时只在回执 `summary` 写 `待验断言：backlog:<ID>[；…]`、不直接改 portfolio，helm/firstmate 当轮用 `crew ops backlog defer --flow portfolio --target "<目标>" --source "<来源/工单>" [--id T<ID>]` 登记 `[待验]` T 行（目标以 `[待验]` 开头并注明来源），确认用 `crew ops plan show --flow portfolio --section Backlog --query '[待验]'`；验证完成用 `crew ops backlog accept --flow portfolio --id T<ID> [--date YYYY-MM-DD]` 写 `已验收（YYYY-MM-DD）`；无推迟写 `待验断言：无`；禁止手改 `[待验]` 行；流程缺陷走 `crew bug add`，两入口不混用。
- **plan 写入边界**：plan 只写状态、决策、待办与证据指针；规则/派单模板/角色规则正文写技能源 `references/`/`templates/` 或项目 `AGENTS.md`（或走评审/Captain），不写进 plan 正文；`preflight.planBoundary`（默认 warn，`mode=off` 关闭，可配 `keywords`）与 `crew preflight` 对 plan 中「规则/规范/SOP/流程模板」类标题告警，告警不阻断但须把规则迁到唯一落点。
- **交接约束**：交接一屏优先——看板未刷新或源 sha 不一致时禁止交接；工位/tab 回收规则见本文件 W1–W5；体量上限与输出截断由 `crew plan status --handover`/guard 兜底。交接前/换舵后按顺序 ①归档 → ②启动新舵 → ③新舵读文件 → ④关闭旧舵：guard 自动交接在创建继任前执行 `crew plan status --rotate --apply --keep 10`；guard 未覆盖场景由旧 owner 执行 dry-run → apply（或 `--handover --rotate-before-handover --keep 10`）；apply 必须在无写者静默窗口内，禁止定时自动归档。`crew plan status --rotate` 默认 dry-run，`--apply --keep 10` 才归档 progress 到 `.planning/_archive/progress-<YYYYMM>.md`（保留最近 10 条与受保护段）；`crew plan archive --task <slug> [--apply --owner <名>]` 归档超限的 task_plan/progress 段（禁 `--task all --apply`）；归档只动已完成/超限条目，不碰 Decisions/Errors/Backlog/未解决 Deviation/Phase，不进活跃项、无备份不删、写者活跃不 apply、归档失败即中止，归档与 live 同一 commit 可 `git revert`。

## 怎么复用工位（W1–W3、W5）

- **任务未结束不关工位**：任务未完全结束前，开发/审查工位不关闭（回合制多轮复用，减少冷启动 token 消耗）。
- **W1 建与复用**：同流/同批复用同一工位，小修每问题工位总数 ≤4，评审独立性保留，W4 保留窗见 `receipts.md`；`crew dispatch reuse --task <id> --role <role>`。
- **工位压缩**：复用工位前查该工位 ctx，≥40% 先用 `crew dispatch prompt --agent <name> --compact` 压缩，压缩后继续复用；≥60% 关闭重建。
- **W2/W3 工位**：每 tab ≤6 pane；worker 用 `crew dispatch tab create` 建独立 tab，占总舵 tab fail-closed；总舵 tab 仅 1 pane；标签「需求·任务」。
- **W5 巡检**：`crew pane-audit --apply` 只关非白名单、非 working 空 pane/空 tab；总舵 tab 只允许 1 个 pane；队列 `crew reaper --cleanup-queues [--apply]`，同 task 且回执 ts 不早于消息 ts 才归档。

### 评审循环工位复用
- 一次评审任务 = 同一 artefact 的连续 rounds；r2/r3 复用同一 reviewer 工位到 PASS，仅换评审对象、ctx 超限或需独立对抗时新开；同一评审对象 ≤3 轮内 reviewer 工位保留不关，PASS 或轮次到顶后关闭。
- 开新评审或同角色工位前先 `crew dispatch reuse --role <role> [--flow <flow>]`；确需换工位显式 `crew dispatch close --agent <name>`。
- 容量告警时先回收 one-shot builder/runner，评审循环中的 reviewer 工位不动。

## 怎么决策（决策分流）

- **判据**：只上抛两类——①难回头（删除/清理数据、推送、采购、合规、主数据口径）；②范围与验收口径变更。其余可逆可配置事项自决，标「代决（可覆盖）」，Captain 明确禁止自决时除外。
- **时间盒**：同一议题第 2 轮仍卡 → 重审定性（是否应降 P2、是否问错对象）；第 3 轮停止打磨，带未决项与选项升级 Captain。进度按已交付批次与验证结果计，不按讨论轮数计。
- **当前 vs 将来**：会阻塞当前阶段的，向 Captain 一次最多提 3 项（未决项+选项+推荐）；不阻塞的交 `future-<主题>` worker 与 Captain 多轮对齐，不占当前决策名额。
- **落盘**：讨论中标「讨论中」不当作已决；收口后用 `crew ops plan decision --flow <流> --decision … --rationale …` 落 plan `## Decisions Made`、需求「待澄清/澄清记录」或 ADR；无结论标「待续」并保留 worker，同议题复用同一 worker。
- **不做**：除微型任务外不自己实现、不替 worker 执行、不无限打磨；可逆事项代决后继续推进，不空等 Captain。

## 自主推进（never-block-on-the-human）

- **never-block-on-the-human**：只有不可逆、超授权或需偏好判断的事项交人工，其余按红线自主推进并留里程。非总舵角色禁用交互式选择框、提问工具或「请确认后继续」式等待；需人工决策/授权/权限时立即停止当前动作，以 `blocked` 回执（`--missing` 写清事实/授权/数据/环境）上报总舵——blocked 回执是唯一上报通道，不弹框空挂。
- **批次预授权 + 发布 train**：批次开工时一次性确认授权口径并写 plan `## Decisions Made`（`batch:<日期>-<主题>`：本批 N 项、合并后是否授权连续发布；`crew ops plan decision`）；非紧急小改进按发布 train 合批——满 3 项或每日一次，紧急修复单发。不可逆动作（push、删除数据）仍逐次留痕；预授权只把「问一次」提前到批次开始，不取消逐次授权记录。

## 值守与交接（G6–G7）

- **G6 口头决策落盘**：Captain 口头/会话决策（改口径、范围、验收、优先级、授权、方案选择等；闲聊与普通确认不记）由该 plan 的 owner 当轮落盘（落点与命令见本文件「任务进度追踪」），并回显已落盘条目；未落盘不得当作已决执行；交接 digest 列「未落盘决策」（无则写「无」）。
- **G7 guard 自动交接口径**：`crew guard` 自动完成换舵交接，并调用相关命令做残留回收与巡检；关闭判定由脚本按安全条件执行，舵手无需关注条件或手工操作，只需响应 guard 叫醒。

### 交接快照与首报后最小读取（硬，T343）

- **快照完整新鲜**：`crew handoff write`/guard 自动交接从真源现场派生快照（task_plan Next Step/Phase + 活跃工位/任务/占用 + 近期待处置回执与通知摘要 + 聚合计数），`runtime.checked_at`/`sources`/`source_digest` 标明时间、数据来源与指纹；`crew handoff read --strict` 发现指纹与真源不一致时自动重生成快照，非 strict 标 `snapshot-stale:source-drift`（旧快照不被盲信）。补查固定短命令 `crew ops handoff status --json`（活跃工位/待处置回执与通知/快照新鲜度），不要让 helm 自行扫 inbox/herdr/git。
- **首报后最小读取**：首报后直接按快照行动；禁全量勘探——禁读技能源码/references/cheatsheet/脚本实现、禁 `crew --help`/子命令 help 探索、禁全量 grep inbox/dispatch-ledger/plan、禁 `git show`/diff 历史、禁重复 cat 快照/handoff.md、禁 `herdr agent list`/`pane list`/`tab list`/`agent read` 全量；需要补充只用定点查询（`crew ops handoff status --json`/`crew ops receipt pending`/`crew plan status --brief`/`grep -n`+Read ≤2KB）；首轮新增读取 ≤24KB，超限先按快照行动再定点补查。
- **herdr 读取口径**：总舵/大副日常与交接后**不需要读 herdr**——状态一律用交接快照 + `crew` 命令（`crew ops`/`crew workers --active`/`crew plan status --brief`/`crew msg`/`crew guard patrol`）；`herdr` 仅允许作为**排障证据**在 `crew` 查询无法判定且已有明确排查目标时定向只读单 pane（`herdr agent read <pane> --lines N` 小窗口），禁止 `herdr agent list`/`pane list`/`tab list` 全量扫描重建状态、禁止首轮/交接后默认调用。

## 会话按工作单元轮换

- **何时换会话**：以下任一时机起新会话或交由新舵接手，不把一个长会话混用于多个主题（不新增固定 token 阈值，由流程判断）：①一次交接或换舵完成时；② Captain 开启新主题或独立工作单元时。调查/多源核实交给子工位，只带回 ≤2KB 摘要。
- **与交接阈值的关系**：`helm.ctxWarn` 与 `helm.ctxHandoff` 只管上下文容量的极端兜底（到线预警/强制换舵），不是唯一轮换触发，也不得替代按工作单元/主题的主动轮换；阈值语义见 [orchestration-core.md](orchestration-core.md)「prompt ctx 安全门」；轮换规则不设固定 token 数值，不改模型/思考档位。

## 状态机（S1–S4）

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
- **S3 派生与幂等**：状态从工单、回执、注册表、plan 派生，不新建数据库；非法迁移拒绝或告警；动作按幂等键去重；崩溃后由事件日志（`<主仓根>/.crew/runtime/events.jsonl`）重建已应用状态。
- **S4 稳定性八条验收**（任一不成立不得发布）：**S4.1 不丢任务**（running 有回执或超时告警；ctx 未知放行审计、已知超限拒绝；过期转人工主动通知 sender）；**S4.2 不重复派单**（幂等）；**S4.3 不假完成**（见 [receipts.md](receipts.md)）；**S4.4 不跳步**（非法迁移拒绝/告警）；**S4.5 崩溃可恢复**（事件日志重建）；**S4.6 可观测**（status/history 一屏可查）；**S4.7 并发安全**（占用、单写者、原子写、锁，O1–O3/P1–P3）；**S4.8 低 token**（检查在脚本内完成，正常零输出）。

## §0 角色→模型选择（配置口径）

- **配置位置**：`.crew/orchestration.json` 顶层 `agents`（`default` / `roles` / `playbooks`）；backend ∈ {qoder,opencode,claude}；默认 roles＝builder/planner/reviewer/adversary/scout/runner；init 默认生成，存量缺键按默认回落。
- **优先级**：剧本级角色 > 全局角色（`agents.roles.<role>`）> `agents.default`；`model` 为空＝该通道默认（派单不传 `--model`）；缺配置回落 `default`，默认 backend `qoder`。
- **runtime/backend 一致性**：显式或解析 runtime 与候选 backend 不一致时不下发该候选 model（走通道默认）；`modelSource` 记来源便于审计。
- **runtime 解析与 fail-closed**：未显式 `--runtime` 时按 `agents.roles.<role>` > `agents.default` > `<crew-dir>/dispatch-agents.json` 同 role 最新 `startedAt` 解析；无记录回落 `qoder`。registry 损坏/歧义直接报错（rc≠0，不回落 default）并提示 `crew doctor --only registry.runtime` 修复或补 `--runtime`。显式 `--runtime` 优先且不读 registry。
- **透传与切换**：派单把选出的 model 传给 `crew dispatch start --model <model>`，空 model 不传；切换/切回只改 1–2 行 `agents.roles.<role>` 或 `agents.playbooks.<playbook>.roles.<role>` 的 `backend`/`model`，不改剧本与派单命令。
- **剧本**：只声明 owner 角色，不写模型/后端；实际 backend/model 记录到回执/工位（summary/findings 或工位标签）。
- **claude 通道（两条通路）**：① 交互工位走 `crew dispatch start --role <role> --runtime claude`——herdr `--kind claude` 启动 + 最小首注入（身份 + `crew read role <role>` 取组合角色；工单随后续消息投递；不注入角色规则正文/启动摘要），模型经 `-- --model <model>` 透传，`disallowedTools` 经 `--disallowedTools` 下发；② headless 只读走 `crew claude run --role <role> --prompt <prompt.md> --out-dir <输出目录>`。两条通路都禁止绕过统一入口直调 claude；权限审批对话框人工处置，不代批；细节见 role-extension.md §2。
- **审计口径**：技能层 `templates/playbooks/*.md`（README 除外）不得出现 `backend`/`model` 赋值或具体模型 ID；项目层 `.planning/playbooks/` 由项目自管；安装命令的 runtime 目标（如 `--agent qoder-cn,claude`）不属角色模型。

## 剧本路由

- 通用剧本在 `templates/playbooks/`（README 为选板），项目层 `.planning/playbooks/` 同名覆盖；项目层骨架由 init 渲染，已有内容不覆盖。
- 按任务类型选剧本，剧本名与来源层用 `crew ops plan decision --flow <流> --decision … --rationale …` 记入流 plan `## Decisions Made`；Phase 骨架逐字铺进 `task_plan.md`，步骤进 `## Phases` 留痕。

## 并行派单

- 并行工位上限与开关取配置 `parallel.enabled`/`parallel.max`（默认 true/4，`crew ops config` 查询）；派发前必须有依赖分析（输入/输出、依赖图、判定），工单固定节 `## 并行依赖分析` 由 `crew preflight --ticket` 校验（模板见工单模板）。
- 共享同一文件或同一安装根的切片一律串行（单写者 P1）；安装/同步回主仓串行执行，worktree 只改源、不安装。
- **派完即返回（禁前台等回执）**：派完即结束回合/返回；禁止任何形式的等回执/后台跟踪——`Monitor` 工具、`crew ops wait`、`--wait`、`sleep`/轮询、`agent-watch`/`crew guard watch` 挂起或任何后台监听等待一律禁止（编排会话不挂监听等回执）。worker 完成自动写回执落 `<crew-dir>/inbox/`（跨项目/远程 runner 回执同样落收件方 inbox + 通知；`crew msg write` 未指定 `--to` 时默认记为 `helm` 供 guard 回执叫醒），由 guard 完成边沿/未读回执叫醒核收（即使 worker 未离开 working 或回执先到也会叫醒；收到叫醒再核收回执）；`crew ops wait`/监听仅限脚本/CI/后台/测试使用。

## 反馈分诊

> 规则正文与处置动作唯一正文见 [receipts.md](receipts.md) R5：流程问题按 bug 闭环（不得以「下次注意」收尾）、先归因（同源合并/异源拆分/重排/关闭）、举一反三、总舵自身判断错误同按 bug。本节只留指针。
