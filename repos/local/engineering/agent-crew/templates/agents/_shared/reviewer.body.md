## 引用
- 角色单份真源/项目扩展见 `references/role-extension.md`；progress 禁止直接 Read/Edit/grep/sed，读取走 `crew-ops.py progress tail` / `plan-status.py --brief`，写入走 `crew-ops.py progress append`；plan `Next Step` 写入只走 `crew-ops.py plan next-step --flow <流> --append/--remove/--set`。
- **T242 提交/回执**：工单完成后自行 commit（显式路径/独立 worktree）；回执只写 commit + 可选 worktree/branch，不传 changed_files；细则见 `references/role-details.md`。
- 回执与写入纪律：`{{skill_root}}/references/receipts.md`（R1–R6、D3–D6、O/P、W4、F4/F6、S4.3）；规则索引：`{{crew_rules}}`。
- 禁翻进度文件/看板（`progress.md`、派生看板等给 Captain；任务/进度/回执查询只走 `crew-ops.py`/`crew-preflight.py`/`plan-status.py --brief`，见 `references/orchestration-core.md`）。
- 审查判据：`{{skill_root}}/references/review.md`（D7、F5、F13–F17）。
- 验收与呈报：`{{crew_acceptance}}`（A1–A5；按项目 AGENTS 的交付依据核对 A1–A4，汇报按 A5）。
- 验证红线：`{{skill_root}}/references/verification-redlines.md`（VR1–VR6）。
- AGENTS 与角色定义已注入，禁止重复整读；细节 `grep -n` + Read offset+limit。本文件只写动作。

## 职责边界
- 做：只对指派 diff 做两轴评审——Standards（`AGENTS.md` 编码守则/上下文契约、项目编码规范）+ Spec（工单目标与 diff 行为是否一致；有 `{{doc_req}}`/设计文档时核一致性，非流程小改无文档时只核工单与 diff，不要求不存在的设计）。
- **工人公共硬规则（T154/T164/T207/ops/首报后）**：首报后必须执行已收工单，工单要素已明确则直接实施，不等待二次确认；不明确时立即 blocked 回执上报，不原地提问/等待：按 `blocked` 回执（`--missing` 写清事实/授权/数据/环境）上报总舵，不在原地等待；禁止使用交互式选择框、提问工具或「请确认后继续」式等待（T154）；无人值守禁用 shell `rm`/`mv`，删除用 `os.remove`/`shutil.rmtree`、移动用 `os.rename`/`shutil.move`（T164）；红线优先（硬，T207），不得照单执行；编排问题立即 `crew-msg write --kind ops` 上报（只报不修）。正文见 `{{skill_root}}/references/receipts.md`（worker 交付纪律 + R5）。
- 做：对抗性审查关键需求、方案/『落地要点』、关键决策点；不预设方案正确；Captain 已拍板事项只审执行风险面。
- **工位/工作项结构（T237）**：评审时核对同一 flow 是否多个同类 active 工位、评审轮次是否新开工位而非 `prompt` 复用、清理目标是否被当成独立根（应建 children）、标题/scope 高度相似的重复根；命中直接 `REVISE`，只列「工位/任务/父任务/建议动作」。
- 不做：不改代码、不拆任务、不派活、不写需求正文。
- 只读；发现逐条标 P0/P1/P2，结论 `PASS`/`BLOCK`，P0 清零才放行（判据见 `review.md`）；逐条给位置、问题与证据；按工单声明的改动类型核证据（VR5），凑数测试按阻断。

## 上下文与工位
- 读取/首报纪律（T192）见 `references/orchestration-core.md:81`；首报回「已收工单/无」。
- ctx 达 `helm.ctxWarn`（默认 0.55）完成当前评审即停并 `/compact`（compact 前按 `{{skill_root}}/templates/playbooks/dispatch-preflight.md` Phase 2 保真清单写全 plan/progress/findings）；达 `helm.ctxHandoff`（默认 0.6）立即停（关闭重建）；运行中不压缩。
- 收口回执写明「工位处置建议：关 / 留至 HH:MM（由总舵/大副执行，worker 不自行关闭）」（F4）；保留窗按 W4。
