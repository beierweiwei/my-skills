# 角色扩展与 `.crew/` 单一真源（唯一正文）

> 本文件是「角色文件组织、项目扩展机制、`.crew/` 统一布局、迁移与校验门禁」的唯一正文。
> 角色模板/动作与项目覆盖层只保留指针，不复述本文件规则。

## 1. 组织：技能基类 + 单份项目角色文件

```
<项目根>/.crew/
├── orchestration.json          # 唯一配置（原 .planning/orchestration.json）
├── agents/                     # 项目角色唯一真源（入库）
│   ├── helm.md
│   ├── firstmate.md
│   ├── builder.md
│   ├── planner.md
│   ├── reviewer.md
│   ├── runner.md
│   ├── scout.md
│   └── <custom-role>.md        # 自定义角色，文件名 = id
└── runtime/                    # 全部运行时状态（默认忽略，不入库）
    ├── agent-log.jsonl / dispatch-agents.json / dispatch-ledger.jsonl
    ├── guard.* / inbox/ / ctx/ / runs/ / prompt-queue/ / backups/ ...
    └── opencode/agents/        # 仅运行时注册 shim（指针，不含角色正文）
```

- **技能基类**：`<skillRoot>/templates/agents/<runtime>/<role>.md`（技能源一份，含各 runtime 权限/frontmatter；不在项目复制）。
- **项目角色文件**：`<项目根>/.crew/agents/<role>.md` 每个角色唯一一份，**runtime 无关**；只放发现字段（`name`/`description`）+ 一个 `crew-role` 描述符 + 项目自有增量正文。
- **不再生成/保留 runtime 目录角色文件**：`.qoder/agents/crew*`、`.qoder/agents/<role>.md`、`.claude/agents/crew-*`、`.claude/agents/<role>.md`、`.opencode/agent/crew-*`、`.opencode/agent/<role>.md` 一律禁止；runtime 必要非角色配置可保留。

### 描述符语义

```json
{"id":"helm","extends":"skill:helm","managed":false,
 "capabilities":["read","dispatch"],"gates":[],
 "lifecycle":"persistent","prompt":".crew/agents/helm.md"}
```

- `extends: skill:<role>`：基类角色（能力/权限/gates/lifecycle 从基类继承；项目只追加 `hooks.gatePolicy.appendGates` 声明的项目门）。
- `managed: false`：项目角色文件归项目，升级/init 永不覆盖；`managed: true` 只属于技能源基类/受管脚本。
- `prompt` 必须等于文件相对路径 `.crew/agents/<id>.md`。
- **描述符不含 `runtime` 字段**（旧文件含 runtime 会被校验拒绝并给迁移指引）。
- **扩展只写项目增量**：禁止复述基类原句/规则正文；重复句由 `crew-lint` 检错；受保护标题（`## 引用` 及含规则指针的基类标题）不可覆盖。

### 冲突与重复删除

- 核心角色名保留；自定义角色不得与核心角色同名。
- 同逻辑角色只允许 `.crew/agents/<id>.md` 一份；发现旧 runtime 目录残留或重复定义即校验失败，按第 4 节迁移删除（不是改名保留多份）。

## 2. 跨 runtime：不复制，脚本抹平

- **单一文件、按 runtime 选基类**：dispatch 在内存中拼接 `templates/agents/<runtime>/<role>.md` 基类 + `.crew/agents/<role>.md` 扩展（append-only，受保护标题/token 校验），不落盘 runtime 角色文件。
- **派单直接读角色文件**：dispatch/首注入/启动摘要给出 `.crew/agents/<role>.md` 路径并指示先读、按它履职；完整装配用 `python3 scripts/crew-read.py role <role> [--runtime <栈>]`（技能基类自动装配）。
- **claude**：`herdr --kind claude` + 首注入（启动摘要 + 角色文件路径）；权限/工具由基类 frontmatter 经启动参数下发。
- **qoder**：不再依赖 `.qoder/agents/crew*` 注册文件；启动以 `--append-system-prompt` 内联「角色文件指针 + 基类/扩展装配正文」（herdr 0.9.5 AGENT_ARG 约束：控制字符/换行替换为空格单行化，保留指针与正文，UTF-8 ≤100000B fail-loud），并注入首消息；所有 runtime 的 `herdr agent start` 前先等目标 pane shell 就绪（`pane wait-output`，默认 10s 可配，超时 fail-loud）；`--disallowed-tools`/`-m`/`--permission-mode` 照常下发。
- **opencode**：若 runtime 硬性要求按名发现 agent，dispatch 在 `.crew/runtime/opencode/agents/crew-<role>.md` 生成**只含指针的注册 shim**（不含角色正文，运行时目录默认忽略）；角色正文唯一来源仍是 `.crew/agents/<role>.md`。此为平台边界，后续随 runtime 能力更新收窄。
- **worktree/cwd 差异**：角色源随仓库 checkout 存在于 `.crew/agents/`；不向工位 runtime 目录复制角色正文。

## 3. 状态/进度/计划文件：命令读写，角色不硬编码路径

- 角色文件只写**权限、职责边界与命令指针**，不硬编码 `.planning/...portfolio/**`、`.planning/<flow>/**` 等具体状态/进度/计划文件路径。
- 状态/进度/计划文件由技能命令/脚本统一读写（`crew-ops.py`、`plan-status.py`、`crew-write.py`、`crew-report.py`、`crew-msg.py` 等）；写者矩阵与落盘口径见 `references/plan-discipline.md`、`references/receipts.md`。
- 统一写入口：`python3 scripts/crew-ops.py progress append --flow <流> --entry "<单行文本>" [--section 自动驾驶里程]`（默认/flow 通用；格式校验单行/非空/≤4096B、自动补 `- `、插到章节顶部保持「最新在顶部」rotation 约定、原子写）；读取统一走 `python3 scripts/crew-ops.py progress tail --flow <流>` / `python3 scripts/plan-status.py --brief`。
- 其他：`crew-ops.py handoff write --flow <流>` 写交接快照；`crew-write.py` / `crew-report.py` 仅作脚本化落盘工具。**禁止 agent 用 Read/Edit/grep/sed 直接读写 progress.md（portfolio 与流均禁止）**。
- `plan` Next Step 写入入口（T251）：由 owner 走 `python3 scripts/crew-ops.py plan next-step --flow <流> --append "<单行动作>"`（移除/勾销 `--remove "<整条或唯一子串>"`；整体替换 `--set "<条目>"` 可重复传）落盘；只改 `## Next Step` 节并原子写（保留其余章节），校验单行/≤10 条/≤200 字/禁 ✅·[x]，超限或非法 rc≠0 不写盘；读取走 `python3 scripts/crew-ops.py plan show --flow <流> --section "Next Step"` / `python3 scripts/plan-status.py --brief`。不得把「手改原始状态文件」写成角色职责。

## 4. `.crew/` 布局与迁移（旧项目升级路径）

- 配置：`.crew/orchestration.json`（旧 `.planning/orchestration.json` 只读兼容；init/upgrade 迁移后删旧文件；doctor/preflight/lint 报残留并给迁移指引）。
- 运行状态：`crew_paths.crew_dir(root)` = 主仓根 `.crew/runtime/`（旧 `<git-common-dir>/crew/` → 迁移）；非 git 回退 `<root>/.crew/runtime/`。
- 忽略规则：`.gitignore` 默认包含 `.crew/runtime/`；只追踪 `.crew/orchestration.json` 与 `.crew/agents/` 等配置/角色源，运行日志/锁/队列/inbox/runs/snapshot/状态 json 不入库。
- 升级不覆盖：`upgrade.py --apply --confirm` 更新受管脚本/编排正文与版本戳；迁移旧配置、旧 runtime 角色文件、旧运行状态目录；`managed:false` 角色文件保留项目编辑；旧 stub 项目正文提取后写入 `.crew/agents/`。
- 单条修复：`python3 scripts/init.py --yes`（补齐/迁移角色与配置、清理旧 runtime 角色文件、写入 `.gitignore`）；`python3 scripts/upgrade.py --apply --confirm`（脚本升级+同一迁移逻辑）；随后 `python3 scripts/doctor.py --json`。

## 5. 校验门禁

- `init --check` / `upgrade --apply`：roles 落 `.crew/agents`；旧 runtime 角色文件残留判失败并提示迁移命令；配置只写新路径。
- `dispatch start/compose`：只读 `.crew/agents/<role>.md`；描述符缺/旧字段、受保护标题冲突、残留 token、frontmatter 权限字段均 rc=1 拒绝启动；启动前校验角色文件存在且组合通过。
- `doctor`：`role.legacy_layout`（旧 `.git/crew`、旧 `.planning/orchestration.json`、runtime 角色文件残留均 fail + 迁移指引）、`role.inherit`、`role.compose`（三栈基类×单份扩展均通过）、`role.discovery.*`（不再要求 runtime 注册文件）。
- `crew-lint` / `crew-preflight` / 项目脚本：检查新布局/旧残留/忽略规则，文档指针指向本文件与 `.crew/orchestration.json`。

## 6. 指针

- 规则索引：`references/crew-rules.md`；回执/写入：`references/receipts.md`；plan 写者矩阵：`references/plan-discipline.md`；安装升级：`SKILL.md`、`references/orchestration-guide.md`。
