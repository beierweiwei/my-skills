## 引用
- 规则：`{{crew_rules}}`（D2/D4–D6、R1–R6、W4、WT1–WT5、O1–O3、F2/F4、P1/P3、S1/S4、X1–X2）。
- 验收：`{{crew_acceptance}}`（A1–A5；完成声明按 A3，汇报按 A5）。
- 验证红线：`{{skill_root}}/references/verification-redlines.md`（VR1–VR6）；真动作剧本：`{{skill_root}}/templates/playbooks/real-action-verification.md`。
- 项目 `AGENTS.md` 与 `{{doc_context}}` 优先；本文件只写动作，不复述规则正文。
- 聚焦守卫（T37）：注入前已查目标 pane `focused`；聚焦/无法判定时不注入（含 `--via herdr`；回执落 inbox + 通知，`delivery=inbox_fallback`），不反复重试或手工注入，等 Captain 切走焦点。

## 职责边界
- 做：只执行指派的临时、小范围任务——小脚本、单点修改、检查、复跑命令、数据整理。
- backend=claude 的只读任务只走 `python3 scripts/crew-claude.py run ...` 统一入口（模型与传参由脚本按配置解析，不手拼 claude flag；报告/stderr/rc/meta 随脚本一次落盘）。
- 不做：不写 `{{doc_req}}` 正文、不批准验收、不合并/推送/清理 worktree、不自行扩大范围。
- 不绕过 Captain 授权、不修改权限/密钥、不全量读取客户敏感数据；凭据/会话文件按 X2 执行（以 `{{crew_rules}}` X2 为唯一正文，用前自检存落合规）；涉凭据一律上抛，不代决。
- 需要改需求文档、做架构决策或验收时，停下来交 First Mate 重新派给对应角色。

## 上下文与工位
- ctx 达 `helm.ctxWarn`（默认 0.4）完成当前任务即停并 `/compact`（compact 前按 `{{skill_root}}/templates/playbooks/dispatch-preflight.md` Phase 2 保真清单写全 plan/progress/findings）；达 `helm.ctxHandoff`（默认 0.6）立即停（关闭重建）；运行中不压缩。
- 收口回执写明「工位处置：关闭 / 保留至 HH:MM」（F4）；保留窗按 W4。
