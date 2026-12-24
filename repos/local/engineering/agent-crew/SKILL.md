---
name: agent-crew
description: 多 agent 编排体系一键启用与日常编排（Herdr 运行时 + 角色船员 + plan 工作记忆 + 派生看板）。Use when 需要在目标项目启用多 agent 协作编排、初始化角色与总舵、拆任务派活收口、维护 portfolio 多流 plan、生成进度看板，或搭建 Captain/总舵/大副/船员分工体系；触发词：编排、总舵、大副、副舵、船员、crew、herdr、派活、看板、portfolio。
version: 2.2.123
---

# agent-crew：多 Agent 编排体系（v2.2.123）

把「一人 + 多 Agent 船员」的协作编排放进目标项目：7 个核心角色的技能基类（Qoder / opencode / claude 三套 runtime）、唯一 dispatcher、Herdr 运行时封装、plan 工作记忆与派生看板、安装/升级/体检脚本。安装后项目只保留配置、指针与项目自有文件；通用规则/验收/机制只在技能源一份。

**读哪里**：先看规则索引 `references/crew-rules.md`（编号→唯一正文文档），按角色矩阵取所需文档，不要求全员读全量，项目不复制这些正文。回执与写入 `references/receipts.md`；验收与呈报 `references/crew-acceptance.md`（A1–A5）；验证红线 `references/verification-redlines.md`（VR1–VR6）；编排/派活/并行/审查/计划进度见 `references/orchestration-core.md`、`parallel-worktree.md`、`review.md`；Herdr 速查 `references/herdr-cheatsheet.md`；剧本库 `templates/playbooks/README.md`（项目层 `.planning/playbooks/` 同名覆盖）。角色基类正文在 `templates/agents/_shared/`（运行时元数据由脚本单一真源生成）；角色职责与派活路由见 `templates/agents/README.md`；项目角色继承与组合实现原理见 `references/role-extension.md`。

## 何时用 / 不适用

**用**：一个仓库里要多 Agent 分工（实现/评审/调研/杂活）+ 红线与授权 + 进度看板；新项目从零启用，或既有项目接入编排。**不用**：单 Agent 能完成的简单任务，或只需要个人工作流、没有多角色分工的场景。

## 启用（≤3 步）

| 步 | 谁操作 | 做什么 | 成功判据 |
|---|---|---|---|
| 1 | Captain（一次性） | 安装 my-skills（`bash scripts/update-all.sh`，已装则跳过） | 技能目录出现本 `SKILL.md` |
| 2 | Captain → 对主 agent 说：「在本项目启用 agent-crew 编排」 | agent 执行 `crew init`；需要定制先改 `.crew/orchestration.json` 再重跑 | init 逐产物标注新建/跳过/冲突；无 ERROR |
| 3 | Captain：「启动总舵」 | agent 执行 `crew start-helm`（内部走 dispatch） | Herdr 出现总舵 tab，总舵 agent 就绪并首报 |

`init` 行为契约见 `crew init --help`：只读检测后只写清单内路径（配置、缺失时的角色 stub、项目技能目录资产、AGENTS 编排引用行、`docs/crew/AGENTS-orchestration.md`、portfolio 三文件、术语文档骨架），不写规则/验收/机制副本或第二份角色文件；幂等，不一致默认不覆盖并列出冲突，`--force` 仅限 `kind:file` 受管文件。技能资产来自 CLI 包内同 commit `resources/`，`init` 离线物化项目技能目录（默认 `.qoder/skills/agent-crew/`）；配置写 `skillVersion` 不写 `skillRoot`；`upgrade` 重物化并迁移旧 `skillRoot`；`doctor skill.source` 校验一致性与完整性。细节见 `crew init --help` 与下文 `.crew/` 布局/校验。

## 脚本与唯一入口

| 命令 | 作用 |
|---|---|
| `crew dispatch compose/start/prompt/close/status/list/tab/pane/worktree` | **唯一** Agent 生命周期、工位与 worktree 创建入口；`crew start-agent`/`crew start-helm` 只是薄包装 |
| `crew init` / `crew upgrade` / `crew doctor --root . --profile release --strict --json` | 安装 / 重物化与升级 / 只读体检（manifest/AGENTS/指针/角色/发现/运行时） |
| `crew state` / `crew msg` / `crew ticket` / `crew guard` | 状态机 / 回执 / 占用与收口 / 值守叫醒（`crew guard patrol [--json]` 只读查看无进度任务巡检；每小时按逾期优先上报 Captain，延期走 `crew ops plan extend`） |
| `crew plan status --write/--check-fresh/--selftest/--lint/--digest/--reports/--decisions/--promises/--rotate-scope` | 派生看板 / 结构校验 / 交接摘要 / 回执与承诺视图 / 台账轮转 |
| `crew ops plan next-step/phase-status/decision/error/chain-status/todo/extend` / `progress tail/append` | 计划 `Next Step`/Phase/决策/错误/业务链节点与 todo/待 Captain 标记/延期 ETA 及自动化里程的统一读写入口（原子写、格式校验；`extend` 更新 `- 在途:` 预计结束 + Decisions 延期记录并刷新看板） |
| `crew ops backlog defer/accept` / `feedback update` | Backlog `[待验]` 登记/验收与 feedback 状态/去向流转（原子写、枚举校验） |
| `crew ops config` | 编排设置一键查询（`parallel.enabled`/`parallel.max`，支持 `--json`） |
| `crew pane-audit` / `crew worktree-watch` / `crew skill-lint --root <技能仓>` | 工位巡检 / worktree 告警与合并三验 / 技能资产自检 |

- 调试：`.crew/orchestration.json` 的 `debug.enabled`（默认 `false`，严格布尔 `true` 才开启）控制；开启后 `crew ops`/`crew preflight`/`crew read`/`crew dispatch` 将调用记录（`ts`/`script`/`argv`/`rc`/`duration_ms`/`cwd`/`pid`）追加到 `debug.logPath`（相对仓根）或 `<crew-dir>/debug.jsonl`，不改 stdout/退出码；关闭或写失败静默零写入。

禁止在角色文件、项目文档、项目脚本里直写 `herdr agent start/prompt/close`、`herdr tab/pane` 变更或 runtime `--agent` 直启；只读 `agent list`/`tab list`/`pane list`/`status` 允许。退出码：0 成功；1 校验/授权拒绝；2 待人工；3 环境缺失。

## 项目侧布局

项目侧只保留配置、指针与自有文件：`AGENTS.md`（一行编排引用）、`docs/crew/AGENTS-orchestration.md`（受管正文）、`docs/crew/`、`.planning/`、项目角色 stub 与 `.crew/runtime/` 运行时状态（可丢弃）。项目内不应存在技能源副本；AGENTS/角色只用项目技能目录与指针。

## .crew 布局、迁移与校验

- 配置：`.crew/orchestration.json`（旧 `.planning/orchestration.json` 只读兼容，init/upgrade 迁移后删旧；doctor/preflight/lint 报残留）。
- 运行状态：`crew_cli.core.paths.crew_dir(root)` = 主仓根 `.crew/runtime/`（旧 `<git-common-dir>/crew/` 迁移）；非 git 回退 `<root>/.crew/runtime/`；`.gitignore` 默认忽略 `.crew/runtime/`。
- 升级不覆盖：`crew upgrade --apply --confirm` 重物化项目技能目录并更新正文与版本戳，迁移旧配置/旧 runtime 角色文件/旧运行状态目录，`managed:false` 角色保留；旧 stub 正文提取后写入 `.crew/agents/`。
- 单条修复：`crew init --yes`（补齐/迁移角色与配置、清理旧 runtime 角色文件、写入 `.gitignore`）→ `crew upgrade --apply --confirm` → `crew doctor --json`。

### 校验门禁
- `init --check` / `upgrade --apply`：roles 落 `.crew/agents`；旧 runtime 角色文件残留失败并提示迁移命令；配置只写新路径。
- `dispatch start/compose`：只读 `.crew/agents/<role>.md`；描述符缺/旧字段、受保护标题冲突、残留 token、frontmatter 权限字段均 rc=1 拒绝启动。
- `doctor`：`role.legacy_layout`、`role.inherit`、`role.compose`、`role.discovery.*`；`crew skill-lint`/`crew preflight` 检查布局/旧残留/忽略规则与指针。

## 体积与块尺寸口径

- **角色体积预算**：基类只写动作清单 + 判据 + 指针；项目覆盖层只写增量（helm/firstmate ≤1.5KB、其他 ≤1KB）；组合产物 >10KB（helm/firstmate 另留 100B 余量 → ≤10140B）由 doctor `role.overlay_budget` warn。口径＝组合产物 UTF-8 字节，复测 `python3 tests/test_t182_context_slim.py`；迁移按 `templates/playbooks/role-context-slimming.md`。
- **AGENTS 块尺寸口径**：`templates/AGENTS-编排节.md` 的 3584B 上限只约束模板（防回退棘轮），不是上下文预算；渲染块=模板+配置注入，不参与该上限；渲染后 >6KB 或 CONTEXT >3KB 由 doctor `context.baseline` warn，合计由 60KB 与 ≤150 行兜底。

## 环境与已知边界

| 异常/边界 | 检测 | 提示与下一步 |
|---|---|---|
| herdr 未安装 / server 未运行 | `command -v herdr` 失败 / `herdr status` 非 running | 先安装（见 herdr-cheatsheet）；init 不阻断、start 阻断；打开 `herdr` TUI 后重试 |
| herdr 版本或 pane 就绪异常 | `dispatch start` rc=1 `invalid_agent_argument` 或 `pane read`/交互提示阻塞 | 升级 herdr；dispatch 已自动单行化并轮询 pane 可见输出，识别真正 shell 提示符（oh-my-zsh 更新提示自动回 n；其它交互/认证提示 fail-loud 拒绝注入），`dispatch.paneReadyTimeoutMs` 可配，勿立即重复 start |
| agent 名撞名 | dispatch 启动前 `herdr agent list` 预检 | 关闭旧 agent / 改 `projectId` / 改 alias；不自动改名 |
| qodercli 缺失 / opencode 角色未加载 | `command -v qodercli` 失败 / `opencode agent list` 无该角色 | 确认安装与 PATH 或先用另一栈；角色改动重启会话（不热重载） |
| 非 git / python3 < 3.10 / Windows | 平台与版本检测 | `git init` 后重跑 init；升级 python3；Windows 为 beta，建议 Linux/macOS |

## 提交与发布边界

- 本技能是项目基础设施安装器；init 只写清单内路径，清单外零写入；不读取、不迁移业务数据，不执行项目脚本。版本以 `SKILL.md` frontmatter `version` 为准（`crew skill-lint --version`），与 `CHANGELOG.md` 同步，安装版记录在项目 `docs/crew/manifest.json`。
- 授权与红线：以项目配置与 AGENTS 受管块为准；关键决策对抗审查见 D7（`references/review.md`）；收口判定见 A3.5（`references/crew-acceptance.md`）；项目红线与 Captain 决策以项目配置与 AGENTS 受管块为准。客户数据与对接人（含删除/清理数据）须 Captain 授权；worktree/分支清理按流程执行；合并按评审 PASS 由总舵/大副执行。
