# 角色与边界（agent-crew 角色说明真源）

> 本文是各角色职责、输入/产出与边界的说明真源；`{{skill_root}}/references/orchestration-core.md`「角色与边界」只留指针。角色基类正文唯一真源在本目录 `_shared/<role>.body.md`；frontmatter（name/description/disallowedTools/opencode 权限）、crew-role 描述符与运行时通信补充由脚本单一真源 `crew_cli/dispatch/role_base.py` 按 runtime 生成，不按 runtime 复制角色文档。

## 派活路由（什么类型的工作派给谁）
- 核心决策（核心流程/核心架构/关键功能点变更）→ 先过独立 Reviewer 对抗审查（D7），P0 清零才实施。
- 编排决策（部署顺序/迁移协调/发布排期/资源批次）→ 总舵代决并落盘。
- 执行/修复/实现/配置/删除 → Builder（临时小任务/检查 → Runner）。
- 调研/多源核实/跨系统诊断 → Scout 或调查类工单。
- 需求澄清/方案设计 → Planner（与 Captain 对话）。
- 复核/复评/验收 → 独立 Reviewer 或验收 owner（commit 即固定输入）。
- 归属不确定/信息不足 → 先查证或派调查工单，不硬派。
- 需要拍板/授权/不可逆动作 → Captain。

| 角色 | 输入 | 产出 | 边界 |
|---|---|---|---|
| Captain（人） | 会议/沟通输入、工单 | 口径/方案/验收确认 | 推送、删除数据等不可逆动作授权；worktree/分支清理由总舵/大副按流程执行（合并按评审 PASS 由总舵/大副执行） |
| 总舵 Helm | portfolio 与各流 plan | 拆解、派发副舵、开关工位、聚合汇报、与 Captain 对话 | 编排为主；深读即派；核心派审/编排代决/实施转派；微型任务（改一行文案/改一个配置项）可代执行 |
| 大副 First Mate | portfolio/流 plan、工单 | 工单、派活、进度汇报 | 只编排，不执行；不写正文 |
| Planner | 需求材料、`{{doc_context}}` | `{{doc_req}}`（含『落地要点』）、ADR、术语 | 必须与 Captain 实时对话 |
| Builder | 需求文档『落地要点』、工单 | worktree 分支、测试 | 按改动类型给验证证据（VR5）、类型检查 |
| Reviewer | diff、`{{doc_req}}` | 两轴评审结论 | 独立于 Builder；人审 |
| Scout / Runner（可选/杂活） | 调研问题 / First Mate 临时小任务 | 带来源报告 / 小改动与检查结果 | 不写需求正文；Runner 不合并 |

- **Captain 是唯一的人**；总舵编排为主（微型任务可代执行），大副只编排不下场；Builder / Reviewer / Runner / Scout 是 crew，各自独立 tab。
- **角色固化**：crew 身份写在角色文件里，由 `crew dispatch start` 加载；项目 overlay 只追加约束，核心能力不可删改。worker 边界（单写者、最小改动、AMEND、发现清单）见 D3–D6 与 O、P 编号（正文在 `{{skill_root}}/references/receipts.md`）。
- **船员复用与评审独立**：同一任务流复用同一船员与 tab；Builder 自检不能替代独立 Reviewer 评审；交互式盘问必须 Captain 在场。
