# Herdr 命令速查（agent-crew）
> 读者：总舵、大副；本页只讲按键与命令。角色分工/编排契约见 [orchestration-core.md](orchestration-core.md)，派活/状态机/收口见 [orchestration-core.md](orchestration-core.md)。

## 1. 基础
- Herdr 是终端多 Agent 运行时：workspace（项目）→ tab（视角）→ pane（终端格）→ agent；server 后台常驻，断客户端/SSH 后 agent 继续跑。
- 状态：`working / blocked / idle / done / unknown`；安装 integration 后由 agent 上报，更准。
- 派活走 `crew dispatch prompt`，读结果用只读 `herdr agent read/get`；不前台 `--wait`、禁前台 `crew ops wait`、禁 `Monitor`/后台监听（`crew guard watch`/`agent-watch` 仅脚本/CI/后台/测试用；编排会话派完即返回，结束回合由 guard 完成边沿/未读回执叫醒，见 orchestration-core.md「派完即返回（禁前台等回执）」）。

## 2. 开局与建 tab
```bash
herdr status   # server: running
herdr          # 进入 TUI（已在 Herdr 内跳过）；Ctrl+B 再 Q detach
```
新建 tab 只走 `crew dispatch tab create`（`--root` 指向项目根，`--no-focus` 不抢焦点），返回 `{"tab","pane"}`。
**工位来源硬门**：worker 一律先 `crew dispatch tab create` 建独立 tab（命名 `<流>·<角色>`），再 `crew dispatch start --role <角色> --pane <新pane>`；与总舵同 tab 启动 fail-closed（仅 `--allow-helm-tab` 显式放行并留痕），规则见 orchestration-core.md W2。

## 3. 启动 Agent（只走 dispatch）
Agent 生命周期与工位变更唯一入口是 `crew dispatch`（`crew start-agent`/`crew start-helm` 为薄包装）；只读查看用 `herdr agent list`/`tab list`/`pane list`。
```bash
crew dispatch --root . compose --role builder --runtime qoder --json
crew dispatch --root . start --role builder --runtime qoder --pane <pane_id>
printf '读工单 <路径>，执行。\n' > /tmp/msg.md && crew dispatch --root . prompt --agent <task>-builder --message-file /tmp/msg.md
crew dispatch --root . close --agent <task>-builder
crew dispatch --root . status --json
```
- **角色与权限**：角色文件组织、frontmatter/权限继承与三栈差异见 [role-extension.md](role-extension.md) §2。
- **pane 就绪**：启动前轮询 `herdr pane read --source visible` 识别真正 shell 提示符（zsh/bash 常见样式；`oh-my-zsh` 更新提示自动回 `n`+Enter 后继续等；`Password:`/确认等其它交互/认证提示 fail-loud 拒绝注入，避免命令截字）；`dispatch.paneReadyTimeoutMs`/`CREW_PANE_READY_TIMEOUT_MS` 可配（`0`=跳过）；失败/超时附 pane 可见输出摘要与下一步，细节见 `crew dispatch start --help`。
- **首报**：首报判定口径见 [receipts.md](receipts.md)「首报口径」；15 分钟首报窗口见 `crew guard --help`（guard 行为口径以命令帮助为准）。
- **backend=claude 通道**：交互工位走 `--runtime claude`（herdr `--kind claude` + 最小首注入：身份 + `crew read role <role>` 入口、工单随后续消息投递；`disallowedTools` 下发、模型透传）；headless 只读走 `crew claude run ...`；两条通路见 orchestration-core.md §0 / role-extension.md §2；权限审批对话框 guard 检测不到，注入前人工确认。
- **YOLO 模式**：权限模式来源、免确认边界与授权红线见 orchestration-core.md D8。
- **总舵与 opencode**：总舵用 `crew start-helm`（内部走 dispatch）；agent 名取配置 `helm.agentName`（默认 `helm-<项目名>`）；opencode 改 agent/skill/config 后必须重启会话（不热重载）。

## 4. 派活、等待、读结果
```bash
herdr agent read <task>-builder --source recent-unwrapped --lines 200
herdr agent get <task>-builder
```
- 提示投递只走 dispatch（写 agent-log）；被拒明细看 agent-log `result=refused`，重投用 `crew dispatch prompt --agent <name> --message-file <工单文件>`（可带 `--task`），不重复盲投；排障只读日志/status，不改生命周期。
- **聚焦守卫**：直推/通知/叫醒注入前查目标 pane `focused`（`herdr pane list`）；目标聚焦或无法判定时不注入，回执/通知落 inbox（`delivery=inbox_fallback`），`dispatch prompt` 直接拒绝 rc=2；同项目 herdr 目标 `crew msg write` 默认直推（`delivery=herdr`），跨项目/不可达只写文件 + 通知（`delivery=notification`），`--target-runtime herdr` 保持通知；`--via herdr` 同此口径。
- **聚焦且输入区空（`guard.focusedEmptyInject` 默认 true）**：先过审批硬门，再由 `crew_cli.core.prompt_box` 双采样判定输入区为空；异常/`unknown` 回退 inbox + 通知；注入带 `[guard 叫醒]` 前缀。
- **目标不可达 ≠ 聚焦回退**：①显式 `--target-runtime qoder` 且目标不在本机 agent list 或调用失败 → 不注入，`ok=false` + `rc=3`；②默认 auto 且目标从一开始不在列表 → 只写文件 + 通知，`delivery=notification`、`ok=true`；③默认 auto 已判定同项目、随后检查失败 → 聚焦或不可判定为 `inbox_fallback`（ok=true），二次列表失败或目标消失则 `ok=false` + rc=3。已知限制：focused 判定与注入是两次独立 CLI 调用，只能收窄不能归零。
- **回执游标（R1）**：`crew msg ls --unread` 按 `<crew-dir>/inbox-read-cursor.json` 扣减未读；标读只记进度，不改回执状态、不删文件；legacy 文件名回执会被 `--mark-read --all` 跳过并 warning（rc=0），显式 `--mark-read <id>` 拒绝（rc=1），确认后重命名为 `<receipt_id>.json` 或确认已处置后删除。
- 超时不等于没送到，不盲目重投；编排会话内禁前台 `--wait`、`crew ops wait`、`Monitor` 与后台监听（仅脚本/CI/后台/测试），派完即返回，guard 完成边沿/未读回执叫醒核收。

## 5. 遇到 blocked
先 `herdr agent read <task>-builder --source visible --lines 80` 看清是权限确认、选择项还是提问；仅人类恢复时可用 `herdr agent send-keys <task>-builder enter`（默认 Allow once）或 `esc`/`ctrl+c` 取消；`send-keys` 仅人工恢复，不作派活或日常主路径。

## 6. 日常操作
```bash
herdr agent list; herdr tab list; herdr pane list
crew dispatch --root . tab close --tab <tab_id>
crew dispatch --root . pane close --pane <pane_id>
```
- 不裸跑 `herdr` 做命令发现（会起 TUI）；用 `herdr <命令组>` 看帮助。
- guard 值守（G6–G7）：`crew guard` 长驻（零参数，读配置 `helm.agentName`）；「在跑」三源现场取证跑 `crew workers --active`（`--json` 全量；口径见 `crew guard --help`）。
- guard 自检/拉起：`crew guard --self-check`（alive rc=0 / not-running rc=1）；`crew guard watchdog --root <项目> [--dry-run]` 供定时拉起（详见 `crew guard --help`）。
- guard 运维（`.crew/orchestration.json` `guard` 段）：日志轮转 `guard.logMaxMB`/`guard.logKeepMB`（guard.log 超阈值删早留新，无 .1/.gz 备份）。
- guard 状态 TTL：`guard.stateTtlHours`/`guard.ctxAlertArchiveMaxLines`（过期状态清理、ctx 告警归档保留行数上限）。
- guard watchdog：systemd oneshot 必须 `KillMode=process`（否则退出连带杀掉 guard）；参数见 `crew guard watchdog --help`。
- 窗口与队列清理：`crew reaper --apply --json` 回收残留旧总舵/旧 helm；`crew reaper --cleanup-queues [--apply]` 清理失效工位 `prompt-queue` 残留（默认 dry-run；条件见 orchestration-core.md W5）；关闭工位或冒烟 runner 收口后先 dry-run 再 `--apply`。
- 列表默认 active：查全量 `--all`、跨仓 `--cross-repo`、解除字节帽 `--full`，三者不混用。
- 上下文：运行中的会话不压缩；阈值/compact/交接门见 orchestration-core.md「prompt ctx 安全门」；Herdr 只保活进程，不保存对话上下文。
- 后台监听：`crew guard watch --interval 15`（可加 `--workspace`/`--agent`）轮询状态变化发通知；`crew worktree-watch` 只监控 worktree（仅脚本/CI/后台/测试使用；编排会话禁用这些监听/Monitor 来等回执）。
- worktree：命令与规则（WT1–WT5）见 [parallel-worktree.md](parallel-worktree.md)；worktree/分支清理由总舵/大副按流程执行，合并按评审 PASS 由总舵/大副执行。
- 批量切模型：`crew model settings|panes --runtime qoder|claude --model <id> [--apply]`（默认 dry-run）。

## 7. 工位与技能配合（可选）
工位常配：主控 Captain+副舵、需求探讨 Captain+Planner、Builder、Reviewer、Scout、杂活 Runner。派活只给路径、验收点、任务类型、固定输入与停手条件；回执交副舵，里程写入走 `crew ops progress append --flow <流> --entry "<单行>"` 统一入口（禁直接读写 progress.md；规则见 [orchestration-core.md](orchestration-core.md)「任务进度追踪」）。

## 8. 常见问题
- `agent not found`：先 `herdr agent list`；opencode 确认 `.opencode/agent/<role>.md` 并重启会话；模型不对看 `opencode debug config`；技能不出现确认 `.opencode/skills/<name>/SKILL.md`。
- 状态 `unknown` ≠ 完成：用 `agent get`/`agent read` 确认；历史读不全让她写文件再读。
- 不默认分屏，一个角色一个 tab；Windows 仍 beta，优先 Linux/macOS。
