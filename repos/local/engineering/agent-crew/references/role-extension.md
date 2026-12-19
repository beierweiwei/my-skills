# 项目角色继承与组合（实现原理）

> 读者：技能维护者与角色系统实现者。总舵/大副派活只看 [templates/agents/README.md](../templates/agents/README.md)；worker 规则见 `references/crew-rules.md`；安装/升级/布局/体积等运维口径见 `SKILL.md`。

## 1. 组织：技能基类 + 单份项目角色文件
- **技能基类**：正文唯一真源 `<技能根>/templates/agents/_shared/<base_role>.body.md`；frontmatter（权限/mode/工具限制）、crew-role 描述符与运行时通信补充由脚本单一真源 `crew_cli/dispatch/role_base.py` 按 runtime 在内存生成（不按 runtime 复制文档）；不在项目复制。
- **项目角色文件**：`.crew/agents/<role_id>.md`，每个角色唯一一份、runtime 无关；结构：
  - frontmatter 只允许 `name`（必须等于 `id`）与 `description`（非空）；禁止 `tools`/`disallowedTools`/`permission` 等权限字段——权限只取基类。
  - 正文含且仅含一个 `<!-- crew-role {...} -->` JSON 描述符，schema 固定 7 字段：`id`、`extends`、`managed`、`capabilities`、`gates`、`lifecycle`、`prompt`；缺字段或未知字段拒绝。
  - `id` 匹配 `^[a-z][a-z0-9-]*$` 且等于文件名；`managed` 必须 `false`；`prompt` 必须等于 `.crew/agents/<id>.md`；禁止 `runtime` 字段；核心角色名保留，不得同名覆盖。
  - `extends` 必须 `skill:<base_role>` 且基类存在；`lifecycle` 必须等于基类；核心角色 `capabilities` 必须等于基类，自定义角色只能为基类子集且禁止 `dispatch`/`merge`/`push`。
  - `gates` 不得列核心 gate；只能列项目配置 `hooks.gatePolicy.appendGates` 中已声明的 gate；组合 gates = 基类 gates + 追加项目 gates。
- **runtime 解析**：显式 `--runtime` > 配置 `agents.roles.<role>.backend` > `agents.default.backend` > 注册表现役记录（按最新 `startedAt`；多 runtime 并列或注册表损坏 fail-closed）> 无记录回落默认 `qoder`。不按 runtime 拆分角色文件。
- **写盘边界**：项目角色文件只放发现字段、描述符与项目增量正文；不硬编码 `.planning/...` 路径，状态/进度/计划经 `crew ops`/`crew plan`/`crew write`/`crew msg` 命令读写（写者矩阵见 [orchestration-core.md](orchestration-core.md)「任务进度追踪」与 [receipts.md](receipts.md)）。

## 2. 组合与跨 runtime 装配
`build_compose(root, role, runtime)` 分阶段执行，全部在内存中完成，不落盘 runtime 角色文件：
1. **定位与校验**：`locate_role` 解析 runtime 与 `.crew/agents/<id>.md`；校验 frontmatter、描述符 schema、继承约束与 gates；产出 `ComposeOutcome`。
2. **加载基类**：按 runtime 取基类模板，拆分 frontmatter（权限以基类为准）；展开基类 `{{include:...}}` 并渲染注入 token（`{{crew_rules}}`/`{{crew_acceptance}}`/`{{skill_root}}` 等）；项目 overlay 正文 = 项目角色文件去掉描述符后的正文，同样渲染 token。
3. **append-only 拼接**：`base.rstrip + "\n\n<!-- agent-crew:project-overlay -->\n\n" + overlay.strip("\n") + "\n"`；项目只能追加，不能改写基类正文。
4. **标题与 token 校验**：基类 `## 引用` 及含规则指针的 H2–H6 属受保护标题，项目同名列 H2 直接拒绝；其他基类重复 H2 只 warn；渲染后基类必须含 `crew_rules`/`crew_acceptance` 实际路径；组合正文不得残留未解析 `{{...}}` 或 `{{skill_root}}`；未解析 token/指针缺失/受保护标题冲突均拒绝（rc=1）。
5. **产物与校验面**：生成组合正文与 `composedSha256`；`crew dispatch compose --role <role> --runtime <栈> --json` 可 dry-run；运行时完整装配用 `crew read role <role> [--runtime <栈>]`；`crew doctor` 的 `role.compose`/`role.composed`/`role.delivery` 核对组合 hash、体积与交付记录；`crew skill-lint` 校验角色模板/指针/三栈 parity。
- **运行装配差异**：claude 走 `herdr --kind claude` + 最小首注入（身份 + `crew read role <role>` 入口；工单随后续消息投递）、权限经启动参数下发；qoder 用 `--append-system-prompt` 内联装配正文并注入同一最小首消息；opencode 需按名发现时在 `.crew/runtime/opencode/agents/crew-<role>.md` 生成只含角色入口指针的注册 shim（不含正文）并注入同一最小首消息。worktree/cwd 不复制角色源（`.crew/agents/` 随 checkout）。
- **组合产物不落盘**（T242 起）：启动不再写 `<crew>/compose/<run-id>/` 快照；`.crew/runtime/compose` 仅用于清理历史残留。

## 3. 自定义角色
- 同样使用 `.crew/agents/<id>.md` 单份文件（旧 `.qoder/agents/custom/*`、`.opencode/agent/custom-*` 仅作迁移提示，不是当前写入路径）。
- `extends` 指向已有核心基类；`capabilities` 为基类子集且不含 `dispatch`/`merge`/`push`；`managed: false`；`prompt` 等于文件路径；`lifecycle` 等于基类；不得与核心角色同名。
- 自定义角色与核心角色走同一 `build_compose` 校验/装配链路；组合产物与基类权限不因自定义而放宽。
