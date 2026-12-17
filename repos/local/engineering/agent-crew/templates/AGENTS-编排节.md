<!-- agent-crew:orchestration:start -->
## 编排体系（agent-crew）
agent-crew 生成；init 只换块。
### 规则与文档指针
- 技能根＝项目技能目录（默认 `.qoder/skills/agent-crew/`，`crew init` 物化）；规则索引 `references/crew-rules.md`；回执 `references/receipts.md`；验收 `references/crew-acceptance.md`（A1–A5）；验证红线 `references/verification-redlines.md`（VR1–VR6）；机制 `references/orchestration-core.md`、`dispatch.md`、`review.md`、`plan-discipline.md`、`herdr-cheatsheet.md`；版本见 `SKILL.md`/`CHANGELOG.md`。
- 项目事实：{{doc_context}}、`docs/crew/project-ext/`（以配置 `paths.projectExt` 为准）；剧本 `templates/playbooks/README.md`。
### 唯一入口与安装
- Agent 生命周期与工位变更只走 `crew dispatch`；禁直写 herdr 生命周期命令或 runtime 直启。
- 安装 `crew init`；`--refresh-block` 只刷独立编排文件（角色重生 `init --yes`）；升级 `crew upgrade`；体检 `crew doctor --json`。
- **必核 guard 存在**：升级/换舵跑 `crew doctor --only runtime.guard`，pass 且带 pid 算在线，否则 `crew guard` 复跑，未过不得报完成。
### 进度、剧本与收口
- 任务状态 `.planning/<task>/` 真源；看板 `crew plan status --write` 派生勿改；回执/占用/值守见 `crew msg`/`crew ticket`/`crew guard`；W1–W3/W5 见 `references/orchestration-core.md`，W4 见 `references/receipts.md`。
- 剧本 `templates/playbooks/`（`README.md`），项目层 `.planning/playbooks/` 同名覆盖；大副按类型选剧本，步骤进 plan `## Phases`。
- 运行证据与收口（F4/F6）见 `references/receipts.md`；收口四件与可验证单元（F1–F3、F7–F9）见 `references/dispatch.md`；上下文预算与自主推进（F11–F12）见 `references/orchestration-core.md`。
- 关键决策对抗审查见 `references/review.md` D7；收口判定见 `references/crew-acceptance.md` A3.5（不设 Captain 签认）；不可逆/对外动作（推送、删除数据）须 Captain 授权；worktree/分支清理按流程执行；交付前须有 `{{doc_accept}}` 并按 A1–A5 抽验。
### 红线与授权
- 可代决：可逆可配置、不涉合同/合规/主数据/架构口径的事项，标「代决（可覆盖）」（`references/orchestration-core.md` X1–X2）。
- 必须 Captain 决策：{{captain_decisions}}
- 项目红线：{{red_lines}}
- 数据安全：原始数据 `{{data_dir}}` 只读必要列/行，证据脱敏/哈希后入库，客户敏感数据不入库；触红线即停并标「待 Captain」。
- 流程问题记 `{{portfolio_dir}}/feedback.md`（预判去向按 R5）；复盘落 `{{portfolio_dir}}/retro-<YYYYMMDD>.md`，待复盘未清零＝未完成；跨项目认知由总舵/大副推 inone，船员只报不推、不写 auto-memory。
<!-- agent-crew:orchestration:end -->
