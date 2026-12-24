# Task Plan: <流名称>

> 本模板同时是 plan 骨架字段说明（`crew plan status` 解析依赖；字段标题勿改名）。

<!-- agent-crew 流 plan 骨架（portfolio 之下的一条流，或独立任务 plan）。
     字段说明（crew plan status 解析依赖，勿改结构；写入只走 crew ops 命令，禁手改原始 plan）：
     - `## Goal` 一句话目标；`## Next Step` 单一动作（含执行者，阶段变化后刷新；≤10 条/单行/≤200 字/禁 ✅[x]；写入走 `crew ops plan next-step`；完成项迁 `## 最近完成` ≤10 条含 commit/测试/证据指针）；
     - `## Current Phase` 自动推导（首个未完成 Phase），全部完成可写收口说明兜底；
     - `## Phases`：每个 Phase = `### Phase N: <名>` + `- owner:` + checklist + 恰好一行 `**Status:** pending|in_progress|complete`（写入走 `crew ops plan phase-status`；阶段完成只改 Status 并刷新 Next Step）；`- 在途: 开始 MM-DD，更新 MM-DD，预计结束 MM-DD[ HH:MM]` 提供 guard 无进度巡检的 ETA（延期走 `crew ops plan extend --flow <流> --phase <阶段> --eta MM-DD --reason <原因>`，勿手改）；Backlog/Deviation 收敛在 portfolio plan，流 plan 不建这两节；
     - `## 业务链`（可选）：表列固定 `| 节点 | 状态 | 说明 |`，状态 `[x]`/`[ ]`/`⏸`；节点状态走 `crew ops plan chain-status`，todo 勾选/待 Captain 标记走 `crew ops plan todo`；
     - `## Decisions Made` 表 `| Decision | Rationale |`（写入走 `crew ops plan decision`，代决标注「代决（可覆盖）」）；`## Errors Encountered` 表 `| Error | Resolution |`（当轮写入 `crew ops plan error`，收口空表写「无」`--none`，不得留「待记录」）；
     - 看板/摘要/归档规则见技能源 references/orchestration-core.md「任务进度追踪」与 references/receipts.md R5（项目不复制）。 -->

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

<一句话目标：该流要达成的最终状态>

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

### Phase 1: <阶段名称>
- owner: <工位/执行者名>
- [ ] <首个切片>
- **Status:** pending

## Decisions Made
| Decision | Rationale |
|----------|-----------|

## Errors Encountered
| Error | Resolution |
|-------|------------|
