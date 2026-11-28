<!-- agent-crew:orchestration:start -->
## 编排体系（agent-crew）

本节由 agent-crew 生成：init 只换块内容。

### 规则与文档指针

- 技能根＝`.planning/orchestration.json` 的 `skillRoot`；用相对名。
- 规则：`references/crew-rules.md`（R 回执与反馈）、`references/crew-acceptance.md`、`references/verification-redlines.md`（VR1–VR6）；机制：`references/orchestration-guide.md`、`references/plan-discipline.md`、`references/herdr-cheatsheet.md`。
- 项目事实：{{doc_context}}、`docs/crew/project-ext/`（默认路径，以配置 `paths.projectExt` 为准）；剧本 `templates/playbooks/real-action-verification.md`。

### 唯一入口

- Agent 生命周期与工位变更只走 `python3 scripts/dispatch.py`；禁直写 herdr 生命周期命令或 runtime 直启。

### 安装升级体检

- 安装/重渲染 `python3 scripts/init.py`（升级后 `--refresh-block --confirm`）；升级/回滚 `python3 scripts/upgrade.py`；体检 `python3 scripts/doctor.py --json`。
- **必核 guard 存在**：升级/换舵后跑 `python3 scripts/doctor.py --only runtime.guard`，pass 且带 pid 算在线，否则跑 `python3 scripts/crew-guard.py --helm <当前舵> --interval 120` 复跑，未过不得报完成。

### 进度与协同

- 任务状态 `.planning/<task>/` 三文件唯一真源；看板 `plan-status.py --write` 派生勿手改，交接前 `--check-fresh`；状态/回执/占用/值守见 `crew-*.py`、容量按 W2/W4–W5。

### 剧本库（playbook 路由）

- 通用剧本 `templates/playbooks/`（见 `templates/playbooks/README.md`），项目层 `.planning/playbooks/` 同名覆盖。
- 大副按类型选剧本，步骤进 task_plan `## Phases` 留痕。

### 收口与验证原则

- F6–F12（真实证据、可验证单元）见 `references/crew-rules.md`。

### 决策与门禁

- 可逆可配置、不涉合同/合规/主数据/架构口径的事项可代决，标「代决（可覆盖）」。
- **关键决策对抗审查（硬门）**：主数据/架构口径/验收口径/数据安全/范围变更决策实施前交独立 Reviewer 对抗；Captain 直令不豁免、阻断清零才实施；见 `references/crew-rules.md` D7 / `templates/playbooks/adversarial-review.md`。
- 必须 Captain 决策：{{captain_decisions}}
- 项目红线：{{red_lines}}
- **项目门禁**：缺省模板为三道门，项目可改但不得静默无门；人工门不可由 Agent 自批，门禁签认属 Captain；验收门须持 `{{doc_accept}}` 并按 A1–A5 抽验。

### 数据安全

- 原始数据 `{{data_dir}}`：只读必要列/行，证据脱敏/哈希后入库，客户敏感数据不入库；遇红线即停并标「待 Captain」。

### 版本与反馈

- 版本见 `SKILL.md`/`CHANGELOG.md`；流程问题记 `{{portfolio_dir}}/feedback.md`（预判去向按 R5）；复盘落 `{{portfolio_dir}}/retro-<YYYYMMDD>.md`，待复盘未清零＝未完成；跨项目认知由总舵/大副推 inone，船员只报不推、不写 auto-memory。
<!-- agent-crew:orchestration:end -->
