# Task Plan: <项目总览标题>

> 本模板同时是 plan 骨架字段说明（`crew plan status` 解析依赖；字段标题勿改名）。

<!-- agent-crew portfolio plan 骨架。
     字段说明（crew plan status 解析依赖，勿改结构；写入只走 crew ops 命令，禁手改原始 plan）：
     - `## Goal` 一句话目标；`## Next Step` 单一动作（含执行者，阶段变化后刷新；≤10 条/单行/≤200 字/禁 ✅[x]；写入走 `crew ops plan next-step`；完成项迁 `## 最近完成` ≤10 条含 commit/测试/证据指针）；
     - `## Current Phase` 自动推导（首个未完成 Phase），全部完成可写收口说明兜底；
     - `## Phases`：每个 Phase = `### Phase N: <名>` + `- owner:` + checklist + 恰好一行 `**Status:** pending|in_progress|complete`（写入走 `crew ops plan phase-status`）；Phase 内 `- plan: \`.planning/<流目录>/task_plan.md\`` 行是流 plan 引用锚点；Phases 是「活跃流」视图（≤4 条），未派发项只住 Backlog，同一项只在一处；每个 Phase 标题下恰好一行 `**Status:**`；
     - `## 业务链`（可选）：表列固定 `| 节点 | 状态 | 说明 |`，状态 `[x]`/`[ ]`/`⏸`；节点状态走 `crew ops plan chain-status`，todo 勾选/待 Captain 标记走 `crew ops plan todo`（`- [x]`/`- [ ]`/`- [ ] ⏸ …（待 Captain）`）；
     - `## Decisions Made` 表 `| Decision | Rationale |`（写入走 `crew ops plan decision`，代决标注「代决（可覆盖）」）；`## Errors Encountered` 表 `| Error | Resolution |`（当轮写入 `crew ops plan error`，收口空表写「无」`--none`，不得留「待记录」）；
     - `## Backlog`：`| # | 目标 | P | 依赖 | 阻塞 |`，T*＝agent 可执行、C*＝待 Captain（待 Captain 项只住此处 C 行），T→C 映射见配置 `backlog.captainBlocks`；`## Deviation`：`| 预期 | 实际 | 原因 | 待决策 |`，待决策可引用 C 编号；
     - 看板/摘要/归档/feedback 规则见技能源 references/orchestration-core.md「任务进度追踪」与 references/receipts.md R5（项目不复制）。 -->

<!-- 可选节「业务链」＝业务主线节点视图（流程图节点级通断＋人话说明）；该表可选，
     启用时参照下方示例新增同名节并填表，看板将其自动置顶渲染。
     表列固定 | 节点 | 状态 | 说明 |；状态列单值简写：[x] 完成 / [ ] 未做 / ⏸ 待 Captain
     （单元格不换行、不塞多条 todo——表＝概览，todo 细节另起分节列表，行首标准语法
     - [x] / - [ ] / - [ ] 文字内带 ⏸ 与（待 Captain））；
     说明＝目标完成状态人话（一句做成了什么，禁过程流水账/裸编号）。示例：

## 业务链

| 节点 | 状态 | 说明 |
|---|---|---|
| <流程图节点名> | [x] | <一句做成了什么（目标完成状态，人话）> |

### <节点名> todo

- [x] <做成了什么>
- [ ] <还没做什么>
- [ ] ⏸ <待拍板事项>（待 Captain）

-->

## Goal

<一句话目标：项目要达成的最终状态>

## Next Step

<单一动作：当前唯一要推进的事（含执行者）>

## 最近完成

<!-- Next Step 只放未完成；完成项迁入本节（≤10 条，新的在上）。
     每条一行，含 commit/测试/证据指针，例：
     - [x] <做成了什么> — commit `<sha>`；测试：<命令/结果>；证据：<路径或指针> -->

- [x] <已完成事项> — commit `<sha>`；测试：<命令/结果>；证据：<路径或指针>

## Current Phase

<!-- 由 crew plan status 自动推导（首个未完成的 Phase），勿手工维护；全部完成后可改写为收口说明，作看板兜底显示。 -->

Phase 1

## Phases

### Phase 1: <流名称>
- plan: `.planning/<流目录>/task_plan.md`
- owner: <副舵/工位名>
- [ ] <该流首个切片>
- **Status:** pending

## Decisions Made
| Decision | Rationale |
|----------|-----------|

## Errors Encountered
| Error | Resolution |
|-------|------------|

## Backlog

> 编号约定：T*＝agent 可执行（plan-status 归入「Backlog」节）；C*＝待 Captain（归入「待 Captain」节）。T→C 阻塞映射见 `.crew/orchestration.json` 的 `backlog.captainBlocks`。
> `[待验]` 前缀＝deferred 验证项（登记走 `crew ops backlog defer --flow portfolio --target … --source …`、勾销走 `crew ops backlog accept --flow portfolio --id T<ID>`；禁手改）；勾销时末列写 `已验收（YYYY-MM-DD）`。

| # | 目标 | P | 依赖 | 阻塞 |
|---|---|---|---|---|

## Deviation

<!-- 条目解决后在行内（建议「待决策」列）追加「已解决（YYYY-MM-DD）」标记，看板自动过滤折叠已解决条目。 -->

| 预期 | 实际 | 原因 | 待决策 |
|---|---|---|---|
