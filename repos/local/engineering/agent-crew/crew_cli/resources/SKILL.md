---
name: agent-crew
description: 多 agent 编排体系一键启用与日常编排（Herdr 运行时 + 角色船员 + plan 工作记忆 + 派生看板）。Use when 需要在目标项目启用多 agent 协作编排、初始化角色与总舵、拆任务派活收口、维护 portfolio 多流 plan、生成进度看板，或搭建 Captain/总舵/大副/船员分工体系；触发词：编排、总舵、大副、副舵、船员、crew、herdr、派活、看板、portfolio。
version: 2.2.115
---

# agent-crew：多 Agent 编排体系（v2.2.115）

把「一人 + 多 Agent 船员」的协作编排放进目标项目：7 个核心角色的技能基类（Qoder / opencode / claude 三套 runtime）、唯一 dispatcher、Herdr 运行时封装、plan 工作记忆与派生看板、安装/升级/体检脚本。安装后项目只保留配置、指针与项目自有文件；通用规则/验收/机制只在技能源一份。

**读哪里**：先看规则索引 `references/crew-rules.md`（编号→唯一正文文档）。全员必读回执与写入纪律 `references/receipts.md`（R1–R6、D3–D6、O/P、W4、F4/F6、S4.3）；总舵/大副另读 `references/reporting.md`（进度汇报）与 `references/orchestration-core.md`、`references/dispatch.md`、`references/parallel-worktree.md`、`references/review.md`（编排核心/派活/并行/审查）；验收与呈报 `references/crew-acceptance.md`（A1–A5）；验证红线 `references/verification-redlines.md`（VR1–VR6）；plan 纪律 `references/plan-discipline.md`；Herdr 速查 `references/herdr-cheatsheet.md`；剧本库（派活选板）`templates/playbooks/README.md`（项目层 `.planning/playbooks/` 同名覆盖）。角色基类在 `templates/agents/<runtime>/`；按角色矩阵取所需文档，不要求全员读全量；项目不复制这些正文。

## 何时用 / 不适用

**用**：一个仓库里要多 Agent 分工（实现/评审/调研/杂活）+ 红线与授权 + 进度看板；新项目从零启用，或既有项目接入编排。**不用**：单 Agent 能完成的简单任务，或只需要个人工作流、没有多角色分工的场景。

## 启用（≤3 步）

| 步 | 谁操作 | 做什么 | 成功判据 |
|---|---|---|---|
| 1 | Captain（一次性） | 安装 my-skills（`bash scripts/update-all.sh`，已装则跳过） | 技能目录出现本 `SKILL.md` |
| 2 | Captain → 对主 agent 说：「在本项目启用 agent-crew 编排」 | agent 执行 `python3 <skillRoot>/scripts/init.py`；需要定制先改 `.crew/orchestration.json` 再重跑 | init 逐产物标注新建/跳过/冲突；无 ERROR |
| 3 | Captain：「启动总舵」 | agent 执行 `bash <项目>/scripts/start-helm.sh`（内部走 dispatch） | Herdr 出现总舵 tab，总舵 agent 就绪并首报 |

`init` 行为契约（详见 `--help`）：只读检测 git/worktree、角色目录、脚本、`.planning/`、`AGENTS.md`、术语文档与 python3 版本；只写清单内路径（配置、缺失时的角色 stub、受管脚本、AGENTS 编排引用行、`docs/crew/AGENTS-orchestration.md`、portfolio 三文件、术语文档骨架）；不写规则/验收/机制副本、第二份角色文件或组合产物。编排正文落独立文件，AGENTS.md 只维护一行引用；无引用自动追加、旧受管块原位迁移为引用行（块外字节保留），旧标记多对/嵌套/围栏内/缺半 fail closed；幂等，不一致默认不覆盖并列出冲突，`--force` 仅限 `kind:file` 受管文件。技能资产来自已安装 CLI 包内同 commit `resources/`，`init` 离线物化项目技能目录（默认 `.qoder/skills/agent-crew/`）；配置写 `skillVersion` 不写 `skillRoot`；`upgrade` 重物化技能目录并迁移旧 `skillRoot`；`doctor skill.source` 校验项目技能目录、版本与资产完整性。

## 角色与继承

| 核心角色 | capabilities | 默认 lifecycle |
|---|---|---|
| helm | read, dispatch | persistent |
| firstmate | read, write-docs, dispatch | persistent |
| builder | read, write-code, run-commands | keep-until |
| planner | read, write-docs | one-shot |
| reviewer | read, report（`disallowedTools: [Write, Edit]`） | one-shot |
| runner | read, run-commands | one-shot |
| scout | read, report | one-shot |

- **角色 = 技能基类 + 项目角色文件**：项目文件只放发现字段 + 一个 `crew-role` 描述符（`extends: skill:<role>`、`managed:false`）+ 项目自有正文；运行权限/frontmatter 只取基类。dispatch 启动时 base 先、项目后 append-only 拼接；受保护标题冲突、残留 token、项目 frontmatter 权限键 → 拒绝启动（rc=1）。升级只改基类，下次 dispatch 自动生效。
- **组合产物**不写项目发现目录，只落 `<git-common-dir>/crew/compose/<run-id>/`（可丢弃）。项目可在 `.qoder/agents/custom/<id>.md` 或 `.opencode/agent/custom-<id>.md` 追加自定义角色，能力为基类子集，禁止 `dispatch`/`merge`/`push`。

## 脚本与唯一入口

| 命令 | 作用 |
|---|---|
| `python3 scripts/dispatch.py compose/start/prompt/close/status/list/tab/pane/worktree` | **唯一** Agent 生命周期、工位与 worktree 创建入口；`start-*.sh` 只是薄包装 |
| `python3 scripts/init.py` / `upgrade.py` / `doctor.py --root . --profile release --strict --json` | 安装与受管块重渲染 / 受管脚本升级与回滚 / 只读体检（manifest/AGENTS/指针/角色/发现/运行时） |
| `python3 scripts/crew_paths.py --print` / `crew-state.py` / `crew-msg.py` / `crew-ticket.py` / `crew-guard.py` | 状态目录解析 / 状态机 / 回执 / 占用与收口 / 值守叫醒 |
| `python3 scripts/plan-status.py --write/--check-fresh/--selftest/--lint/--digest/--reports/--decisions/--promises/--rotate-scope` | 派生看板 / 结构校验 / 交接摘要 / 回执与承诺视图 / 台账轮转 |
| `python3 scripts/crew-ops.py plan show/next-step --flow <流> [--append T \| --remove T \| --set T]` / `progress tail/append --flow <流>` | 计划/进度只读摘录与统一写入口（Next Step 节 / 自动驾驶里程；原子写、格式校验） |
| `python3 scripts/pane-audit.py` / `worktree-watch.py` / `crew-lint.py --root <技能仓> [--purity]` | 工位巡检 / worktree 告警与合并三验 / 技能资产自检（不安装到项目） |

禁止在角色文件、项目文档、项目脚本里直写 `herdr agent start/prompt/close`、`herdr tab/pane` 变更或 runtime `--agent` 直启；只读 `agent list`/`tab list`/`pane list`/`status` 允许。退出码统一：0 成功；1 校验/授权拒绝；2 待人工；3 环境缺失。

## 项目侧布局

项目侧只保留配置、指针与自有文件：`AGENTS.md`（一行编排引用）、`docs/crew/AGENTS-orchestration.md`（受管正文）、`docs/crew/`、`.planning/`、项目角色 stub 与 `<git-common-dir>/crew/` 运行时状态（可丢弃），完整骨架见 init 产物。项目内**不应存在** `docs/crew-rules.md`、`docs/crew-acceptance.md`、`orchestration-guide.md`、`plan-discipline.md` 等技能源副本；AGENTS/角色只用 `{{skill_root}}` 与技能 references 指针。

## 环境与已知边界

| 异常/边界 | 检测 | 提示与下一步 |
|---|---|---|
| herdr 未安装 / server 未运行 | `command -v herdr` 失败 / `herdr status` 非 running | 先安装（见 herdr-cheatsheet 开局）；init 不阻断、start 阻断；终端执行 `herdr` 打开 TUI 后重试 |
| herdr < 0.9.5 / AGENT_ARG 编码拒绝或 pane 未就绪 | `dispatch start` rc=1 `invalid_agent_argument` 或 `pane wait-output` 失败 | 升级 herdr ≥0.9.5；dispatch 已自动单行化控制字符并等 pane 可见输出（`dispatch.paneReadyTimeoutMs` / `CREW_PANE_READY_TIMEOUT_MS`，0=跳过），按错误提示检查版本/参数长度/pane 后重试，勿立即重复 start |
| agent 名撞名 | dispatch 启动前 `herdr agent list` 预检 | 三选一：关闭旧 agent / 改 `projectId` / 改自定义 alias；不自动改名 |
| qodercli 缺失 / opencode 角色未加载 | `command -v qodercli` 失败 / `opencode agent list` 无该角色 | 确认安装与 PATH，或先用另一栈；确认角色文件与 `mode: primary`，改完重启会话（不热重载） |
| 目标仓非 git / python3 < 3.10 / Windows / 既有结构差异 | `git rev-parse` 失败 / 版本检测 / 平台检测 / init 检测 | 可 `git init` 后重跑 init；升级 python3；Herdr Windows 为 beta，建议 Linux/macOS；缺目录自动创建，文档名/路径可映射 |

## 提交与发布边界

- 本技能是项目基础设施安装器；init 只写清单内路径，清单外零写入。原始数据不全量读取；init/upgrade/doctor/dispatch 不读取、不迁移业务数据，不执行项目脚本。版本以 `SKILL.md` frontmatter 的 `version` 为准（`crew-lint.py --version` 可解析），与 `CHANGELOG.md` 同步，安装版记录在项目 `docs/crew/manifest.json`。
- 推送、花钱采购、客户数据与对接人（含删除/清理数据）、法律合规与风险确认、主数据/架构口径、范围与验收口径变更属 Captain 决策，Agent 不得自批；worktree/分支清理由总舵/大副按流程执行；合并按评审 PASS 由总舵/大副执行。
- 各流收口由总舵按独立验证证据判定（A3.5），不设 Captain 签认环节；不可逆/对外动作（推送、删除数据等）与关键决策（D7 五类）仍按原授权；worktree/分支清理按流程执行。
