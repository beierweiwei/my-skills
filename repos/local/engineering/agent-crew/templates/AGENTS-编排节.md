<!-- agent-crew:orchestration:start -->
## 编排体系（agent-crew）

本节由 agent-crew 生成：init 只换块内容。

### 规则与文档指针

- 技能根＝`.planning/orchestration.json` 的 `skillRoot`；用相对名。
- 规则索引：`references/crew-rules.md`（编号→文档）；回执与写入纪律：`references/receipts.md`；验收：`references/crew-acceptance.md`（A1–A5）；验证红线：`references/verification-redlines.md`（VR1–VR6）；机制：`references/orchestration-guide.md`（兼容指针）、`references/plan-discipline.md`、`references/herdr-cheatsheet.md`。
- 项目事实：{{doc_context}}、`docs/crew/project-ext/`（默认路径，以配置 `paths.projectExt` 为准）；剧本 `templates/playbooks/real-action-verification.md`。

### 唯一入口

- Agent 生命周期与工位变更只走 `python3 scripts/dispatch.py`；禁直写 herdr 生命周期命令或 runtime 直启。

### 安装升级体检

- 安装 `python3 scripts/init.py`；`--refresh-block` 只刷 AGENTS 块，角色重生 `init --yes`；升级/回滚 `python3 scripts/upgrade.py`；体检 `python3 scripts/doctor.py --json`。
- **必核 guard 存在**：升级/换舵后跑 `python3 scripts/doctor.py --only runtime.guard`，pass 且带 pid 算在线，否则 `python3 scripts/crew-guard.py` 复跑，未过不得报完成。

### 进度与协同

- 任务状态 `.planning/<task>/` 三文件唯一真源；看板 `plan-status.py --write` 派生勿手改，交接前 `--check-fresh`；状态/回执/占用/值守见 `crew-*.py`，容量按 W2/W5（`references/orchestration-core.md`）、工位处置按 W4（`references/receipts.md`）。

### 剧本库（playbook 路由）

- 通用剧本 `templates/playbooks/`（见 `templates/playbooks/README.md`），项目层 `.planning/playbooks/` 同名覆盖。
- 大副按类型选剧本，步骤进 task_plan `## Phases` 留痕。

### 收口与验证原则

- 运行证据与收口（F4/F6）见 `references/receipts.md`；收口四件与可验证单元（F1–F3、F7–F9）见 `references/dispatch.md`；上下文预算与自主推进（F11–F12）见 `references/orchestration-core.md`。

### 红线与授权

- 可逆可配置、不涉合同/合规/主数据/架构口径的事项可代决，标「代决（可覆盖）」。
- **关键决策对抗审查（硬要求）**：主数据/架构口径/验收口径/数据安全/范围变更决策实施前交独立 Reviewer 对抗；Captain 直令不豁免、P0 清零（阻断清零）才实施；规则见 `references/review.md` D7，流程骨架 `templates/playbooks/adversarial-review.md`。
- 必须 Captain 决策：{{captain_decisions}}
- **收口判定**：各流收口由总舵按独立验证证据判定（A3.5），不设 Captain 签认环节；不可逆/对外仍须授权。
- 项目红线：{{red_lines}}
- **红线与授权**：触项目红线即停并上抛 Captain；不可逆/对外动作须 Captain 授权。
- **交付依据**：交付前须有 `{{doc_accept}}` 并按 A1–A5 抽验；作为验收依据。

### 数据安全

- 原始数据 `{{data_dir}}`：只读必要列/行，证据脱敏/哈希后入库，客户敏感数据不入库；遇红线即停并标「待 Captain」。

### 版本与反馈

- 版本见 `SKILL.md`/`CHANGELOG.md`；流程问题记 `{{portfolio_dir}}/feedback.md`（预判去向按 R5）；复盘落 `{{portfolio_dir}}/retro-<YYYYMMDD>.md`，待复盘未清零＝未完成；跨项目认知由总舵/大副推 inone，船员只报不推、不写 auto-memory。
<!-- agent-crew:orchestration:end -->
