# 剧本：派单前置检查（dispatch-preflight）
> 用途：派单前置检查｜何时读：排计划/派单/续派/攒批前｜下一跳：`references/dispatch.md` D1/D2/D10
> 总舵/副舵每次排计划前逐 Phase 过一遍；跳过按 `README.md`「通用约定与解析契约」留痕；项目层同名剧本可加特有段。
## Phases
### Phase 0: 原设计意图审查（改既有机制时必做）
- owner: helm/firstmate
- [ ] 改动既有机制/规则/参数前先陈述：原设计意图与合理内核、新方案是否破坏该内核、使用者视角体验
- [ ] 行为参数（阈值/频率/默认值）须给依据（口径来源/对标/数据），拍脑袋数值禁止进工单
- **Status:** pending
### Phase 1: 依赖与优先级两轴核对
- owner: helm/firstmate
- [ ] 依赖方向：上游未定不派下游；优先级：[P0]–[P3] 记工单首行与看板，同一时点 P0 优先，冲突按资产归属串行
- **Status:** pending
### Phase 2: 可自动运行性与派单自检
- owner: helm/firstmate
- [ ] 判定能否全自动跑完（无中途人工决策/凭据/窗口依赖）；不能时派前一次性告知 Captain 需什么、找谁、何时要
- [ ] 派前查目标 worker ctx 并记读数（阈值/门见 `references/dispatch.md`「prompt ctx 安全门」）；达线先 `/compact` 或关闭重建；compact 保真清单写全 plan/progress/findings
- [ ] 工单要素完整：目标/现状线索（根因由 builder 定位）/边界/验收断言（含改动类型与证据类型/层级）/回执要求/证据要求；任务查看用 `crew ops task show <id> --file`
- [ ] 派单只写目标+真源指针：执行类无「导出到/复制到/改为/执行以下步骤」等实现式措辞；`ticket_wording` 校验；工单默认端到端（仅行为变更/新授权/轮次到顶才 blocked）
- [ ] 执行/修复/性能类现状含「当前状态」：是否已实现、开关/配置是否生效（自查命令→回读）、期望值与实测回读；不适用写理由
- [ ] 调研/评估类写「已查既有流程：<指针|无命中>」并先查 `process-index.md`；任务类型（决策/分析/执行/复核）与去向对应
- [ ] 诊断类跨 ≥2 系统或多源取证派 scout/runner，写目标/验收断言/证据指针/成本上限/停手；总舵只聚合上抛
- [ ] 审查方式按影响面判定（两轴）：feature/流程规则正文→四项或增量设计+两轴；纯 bugfix/文案/配置/UI→只核 diff+定向证据；D7 五类仍对抗
- [ ] 自检「是否重复/偏离目标/低收益」：命中不派或撤单
- [ ] **所有执行类工单**派前跑 `crew preflight --ticket <工单>`：enforce 模式 rc≠0 不派；warn 模式按输出补齐固定输入/停手；并行依赖分析不合法恒 rc=1
- [ ] 同源/同文件问题合批，批次标识 `batch:<日期>-<主题>` 或「不适用」（D10）
- [ ] 复核/复评类写固定评审对象 commit 与定向检查范围，不写「复跑全量 gate」；需验证 gate 本身时改标分析类并给 timebox（`references/review.md`）
- [ ] 执行类固定输入列全（名单/ID/路径/字段/命令/期望值）含「生效自查」（命令→期望回读值）；未生效→blocked 不得开跑；done 回执带命令与回读
- [ ] 成本上限（轮次 ≤3/时长/工位数/token）与停手条件；同一问题修复满 3 轮直接放弃
- [ ] 证据可执行：可复跑写「命令 → 结果」；证据文件按 `templates/evidence-template.md`；证据类型/层级按 `references/verification-redlines.md` VR5
- **Status:** pending
### Phase 3: 决策前置告知
- owner: helm/firstmate
- [ ] 需 Captain 决策事项派单前一次性列清（≤3 项/次，三段式+推荐），不挤牙膏
- **Status:** pending
### Phase 4: 攒批规则（与 D10 一致）
- owner: helm/firstmate
- [ ] 三分流：P0/安全数据红线/不可逆/Captain 明确立即派；关键决策先 D7 后派；其余默认攒批
- [ ] 合批触发：同源、同文件同模块、同窗口非 P0；不合批：关键决策、依赖顺序、跨客户仓、P0、改动冲突
- [ ] 关批：空闲直接派；有工位在跑时开 10 分钟窗口；非安全/阻断 P1 攒批，安全/阻断 P1 立即派
- **Status:** pending
