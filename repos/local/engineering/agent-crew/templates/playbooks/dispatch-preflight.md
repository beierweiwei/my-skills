# 剧本：派单前置检查（dispatch-preflight）

> 用途：派单前置检查｜何时读：排计划/派单/续派/攒批前｜体量：≈7.7KB｜章节：Phase 0–4｜下一跳：references/dispatch.md D1/D2/D10
> 用途：总舵/副舵每次排计划（派单/续派/攒批）前逐 Phase 过一遍；跳过的步骤按 `README.md`「剧本通用约定」留痕。
> 来源：FB-055（2026-11-13，T63 行为参数无依据进工单 + 跳过对抗审查的复盘）；项目层同名剧本可加本项目特有段。

## Phases

### Phase 0: 原设计意图审查（改既有机制时必做）
- owner: helm/firstmate
- [ ] 改动既有机制/规则/参数前，先陈述：原设计为什么这样（意图与合理内核）、新方案是否破坏该内核、使用者视角体验（频率/打扰/噪音）
- [ ] 行为参数（阈值/频率/默认值）须给依据（口径来源/对标/数据），拍脑袋数值禁止进工单；依据写进工单现状段
- **Status:** pending

### Phase 1: 依赖与优先级两轴核对
- owner: helm/firstmate
- [ ] 依赖方向核对：上游未定不派下游（决策/真源/契约类上游项未闭环时，下游实现单不开工）
- [ ] 优先级标注：每单在工单首行与看板记 [P0]/[P1]/[P2]/[P3]；同一时点 P0 优先，冲突按资产归属串行
- **Status:** pending

### Phase 2: 可自动运行性判断
- owner: helm/firstmate
- [ ] 判定该单能否全自动跑完不阻断（无中途人工决策/凭据/窗口依赖）
- [ ] 派前查目标 worker ctx 并记录读数（T69）：达 `helm.ctxWarn`（默认 0.55）先 `/compact`（投递用 `--compact`，见下），达 `helm.ctxHandoff`（默认 0.6）关闭重建；firstmate（T169）由 guard 扫描与 dispatch 门自动覆盖，阈值同按 `helm.ctxWarn`/`helm.ctxHandoff`（`>=` 语义、等值先判 handoff），达线时停止接新切片并按交接通道移交，ctx 未知放行并落 agent-log；helm 自身交接机制不走该门。`dispatch.py prompt` 已内置 ctx 硬性限制（ctx 唯一来源 statusline 文件，不读屏；文件缺失/过期/schema 非法即未知，未知放行并审计 `ctx_unknown_allowed=1`，`--allow-unknown-ctx` 仅保留兼容）
- [ ] **compact 保真清单（Captain 硬要求，compact 前确保 plan/progress/findings 写全）**：目标、当前 Phase、Next Step、Decisions、Deviation、在途任务三时间戳、待回执/待核收、不可复跑现场入口（如有）、占用/工位、验收断言；compact 后先读回 plan/progress/findings 再继续
- [ ] **compact 操作口径**：worker 不能自 compact（CLI 命令需外部注入）——由 firstmate/helm 经 `dispatch.py prompt --agent <worker> --compact` 注入（T144/FB-092：实测 worker ctx 超过 `helm.ctxWarn` 时 ctx 门连 `/compact` 投递也拒，补救无入口；现 `--compact` 在超过 `helm.ctxWarn` 时豁免 ctx 门并落 agent-log `compact=1`，达 `helm.ctxHandoff` 不豁免、仍关闭重建；投递内容固定为裸 `/compact`，不追加回执行、不产生 R1 回执、不接受 `--message/--message-file`）；流程=compact 前 handoff/plan 保真落盘 → 注入 → 复核 ctx 读数（statusline ctx 文件 + agent-log `compact=1` 行，不读屏）确认压缩生效（仍超 `helm.ctxWarn`/达 `helm.ctxHandoff` 则关闭重建）→ 读回 handoff/plan → 再派下一片
- [ ] 工单要素完整：目标/现状线索（根因由 builder 定位，T183）/边界/验收断言（含改动类型与对应证据类型/层级）/**回执要求（R1 文件回执段必写——dispatch prompt 自动附加回执行（2.2.28 FB-057②），`--no-require-receipt` 可显式关闭）**/证据要求；任务查看用 `crew-ops.py task show <id> --file`（列 active：`task running|open|ready`）
- [ ] **派单只写目标+真源指针（T207）**：执行类工单无「导出到/复制到/改为/执行以下步骤」等实现式措辞；改写成目标 + 「以 X 为准」；preflight 第 13 项 `ticket_wording` warn（`preflight.ticketWording.mode=off` 可关）
- [ ] **工单默认端到端（T194）**：内部 gate 自行推进；仅业务行为变更/需新增授权/轮次到顶才 blocked；禁止「做完第一段等指令」式分片。启动可用 `dispatch.py start --message-file <工单>` 一次完成组合+启动+首单入队，首报后 guard 自动重投。
- [ ] 执行/修复/性能类现状含「当前状态」：目标功能是否已实现、开关/配置是否生效（自查命令→回读）、期望值与实测回读；不适用写理由（T179）
- [ ] 调研/评估类已写「已查既有流程：<指针/无命中>」并先查 `process-index.md`；已有流程直接派执行，不派调研（T201）
- [ ] 任务类型已标（决策/分析/执行/复核）且去向正确：决策→helm/planner、分析→Scout/调查剧本、执行→builder/runner、复核→reviewer；分析类误派执行位不派
- [ ] 诊断任务（T196）：跨 ≥2 系统或多数据源/多表取证一律派 scout/runner，工单写目标/验收断言/证据指针/成本上限/停手；总舵只聚合上抛、不代查；worker 自检项同转诊断任务
- [ ] 审查方式按影响面判定（T179）：feature/流程规则正文→四项或增量设计+两轴；纯 bugfix/文案/配置/UI→只核 diff+定向证据；D7 五类仍对抗
- [ ] 派单前自检「是否重复/偏离目标/低收益」（T180）：命中不派或撤单；禁止无意义等待/安全闸门/审批（红线除外）
- [ ] **所有执行类工单**（不只并行/多切片）派前跑 `python3 scripts/crew-preflight.py --ticket <工单>`：enforce 模式 rc≠0 不派；warn 模式按输出补齐固定输入/停手；并行依赖分析不合法恒 rc=1
- [ ] 同源/同文件问题是否已合批；批次标识（`batch:<日期>-<主题>` 或「不适用」），依据 D10「派单时机与合批」
- [ ] 复核/复评类写固定评审对象 commit 与定向检查范围，不写「复跑全量 gate」；需验证 gate 本身时改标分析类并给 timebox（依据 `review.md` 阶段口径）
- [ ] 执行类固定输入列全（名单/ID/路径/字段/命令/期望值，不含敏感原值）；列不出即非执行类，不得硬标执行
- [ ] 固定输入含「生效自查」（命令/入口→期望回读值）；执行方开跑前自查，未生效→blocked 不得开跑；done 回执带命令与回读（T179）
- [ ] 执行类写成本上限（轮次 ≤3/时长/工位数/token 可观测时）与停手条件（ctx 引用 `helm.ctxWarn`/`helm.ctxHandoff`）；缺固定输入、成本上限或停手条件不派；同一问题修复满 3 轮直接放弃、不得第 4 轮（T181）
- [ ] 证据要求可执行：可复跑写「命令 → 结果」；工单确需证据文件时写明按 `templates/evidence-template.md`（结论先行 + 原始输出附录），不得只写「原样证据」；改动类型对应的证据类型/层级按 `verification-redlines.md` VR5
- [ ] 不能全自动时：把「提前需要什么决策、找谁、什么时候要」在派单前告知 Captain，且标为最紧急事项上抛；不派了再等
- **Status:** pending

### Phase 3: 决策前置告知
- owner: helm/firstmate
- [ ] 需 Captain 决策事项（AGENTS 必须清单 + 难回头/验收口径变更两类）派单前一次性列清（≤3 项/次，三段式+推荐），不挤牙膏
- **Status:** pending

### Phase 4: 攒批规则（与 D10「派单时机与合批」一致）
- owner: helm/firstmate
- [ ] 三分流：P0/安全数据红线/不可逆/Captain 明确「现在就做」立即派；关键决策先 D7 后派；其余默认攒批
- [ ] 合批触发（任一）：同源、同文件同模块、同窗口非 P0；不合批：关键决策、依赖顺序、跨客户仓、P0、改动冲突
- [ ] 关批：空闲直接派；有工位在跑时开 10 分钟窗口，能合则合、到点即动手；批次默认代决可叫停；非安全/阻断 P1 攒批，安全/阻断 P1 立即派
- **Status:** pending
