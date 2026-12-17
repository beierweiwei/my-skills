# Herdr 命令速查（agent-crew）
> 日常操作手册。角色分工、红线与授权、编排契约以 [orchestration-core.md](orchestration-core.md) 为准；派活/状态机/收口见 [dispatch.md](dispatch.md)；本页只讲怎么按键、怎么发命令。

## 1. 原理（够用版）
Herdr 是**终端里的多 Agent 运行时**，不是模型，也不是任务规划器。

- **四层模型**：workspace（项目）→ tab（视角）→ pane（终端格）→ agent（跑在 pane 里的编码 Agent）。
- **后台 server + 前台 TUI**：关掉客户端或断 SSH，server 里的 Agent 继续跑；重连后用 `herdr` 回到现场。
- **状态识别**：Herdr 识别 pane 里的 Agent，标记 `working / blocked / idle / done / unknown`；装 integration 后靠 Agent 上报生命周期，状态更准。
- **Agent 互调**：派活走 `crew dispatch prompt`（写 agent-log）；读结果用只读 `herdr agent read/get`；等待用后台 `agent-watch`，不前台 `--wait`。布局与 tab-per-role 见 [orchestration-core.md](orchestration-core.md)「Herdr 拓扑」。

## 2. 开局与建 tab
```bash
cd <项目根目录>
herdr status          # 确认 server: running
herdr                 # 进入 TUI；已在 Herdr 内则跳过
```

workspace 按 cwd 识别；日常布局建议：主控（Captain + 编排者）、需求探讨（Captain + Planner）、各角色 tab（实现阶段才开）、「杂活」tab（Runner 临时任务）。新建 tab 只走 `crew dispatch tab create`（`--root` 指向项目根，`--no-focus` 不抢焦点），返回 `{"tab": <tab_id>, "pane": <pane_id>}`。

**工位来源硬门**：worker 一律先 `crew dispatch tab create` 建独立 tab（命名 `<流>·<角色>`），再 `crew dispatch start --role <角色> --pane <新pane>`；与总舵同 tab 的启动 fail-closed（仅 `--allow-helm-tab` 显式放行并留痕），规则见 orchestration-core.md W2。

## 3. 启动 Agent（只走 dispatch）
Agent 生命周期与工位变更的唯一入口是 `crew dispatch`；`crew start-agent` / `crew start-helm` 只是薄包装。只读查看仍用 `herdr agent list` / `tab list` / `pane list`。

```bash
crew dispatch --root . compose --role builder --runtime qoder --json   # dry-run
crew dispatch --root . start --role builder --runtime qoder --pane <pane_id>
printf '读工单 <路径>，执行。\n' > /tmp/msg.md && crew dispatch --root . prompt --agent <task>-builder --message-file /tmp/msg.md
crew dispatch --root . close --agent <task>-builder
crew dispatch --root . status --json
```

- **角色与权限**：角色文件组织、frontmatter/权限继承与三栈差异见 [role-extension.md](role-extension.md) §2。
- **herdr 0.9.5 参数与 pane 就绪约束（唯一正文）**：`dispatch start` 下发的 AGENT_ARG 拒绝 Unicode Cc 控制字符（换行/CR/制表/C0/C1/DEL → `invalid_agent_argument`，rc=1）；其余引号/`$`/反引号/反斜杠/Unicode 与 ≤130KB 单参数可通过编码。dispatch 对 qoder `--append-system-prompt` 单行化（控制字符→空格，保留角色指针与正文，UTF-8 ≤100000B fail-loud）；所有 runtime 在启动 agent 前执行 `herdr pane wait-output --source visible --regex '\S' --timeout <ms> <pane>`（默认 10000ms，优先级 `CREW_PANE_READY_TIMEOUT_MS` > `.crew/orchestration.json` 的 `dispatch.paneReadyTimeoutMs` > 默认，`0`=跳过），新 tab shell 约 1–2s 就绪，超时或 pane 不存在 fail-loud 并提示下一步；要求 herdr ≥0.9.5。
- **首报与任务级首报**：首报判定口径（首注入后第一条回执＝首报、首报后收紧交付判据、任务级首报标记与窗口、重复投递内容关联排除）见 [receipts.md](receipts.md)「首报口径」；新工位首报窗口（15 分钟内 prompt 先入队、首报变 idle 后自动 `--flush` 重投）与首报可观测字段见 [guard-ops.md](guard-ops.md) §5.4。
- **backend=claude 通道**：交互工位（`--runtime claude`、首注入 `.claude/agents/crew-<role>.md`、`disallowedTools` 下发）与 headless 只读（`crew claude run ...`）两条通路、模型透传与权限审批口径见 dispatch.md §0 / role-extension.md §2；claude 工位的权限审批对话框 guard 检测不到，注入前人工确认（过渡口径见 orchestration-core.md G4）。
- **YOLO 模式**：权限模式来源、免确认边界与授权红线见 dispatch.md D8（仅隔离 worktree 与明确工单边界内，推送/删除数据须 Captain 授权）。
- **总舵与 opencode**：总舵用 `crew start-helm`（内部走 dispatch）；agent 名取配置 `helm.agentName`，默认派生 `helm-<项目名>`，同机全局唯一。opencode 技能源带 7 个 `mode: primary` 基类，项目 stub 由 init 生成；dispatch 以 `OPENCODE_CONFIG_DIR` 指向组合目录启动，改 agent/skill/config 后必须重启会话（不热重载）。

## 4. 派活、等待、读结果
```bash
printf '读 <需求文档路径>，执行工单 <工单路径>；只改指定文件。\n' > /tmp/msg.md && crew dispatch --root . prompt --agent <task>-builder --message-file /tmp/msg.md
herdr agent read <task>-builder --source recent-unwrapped --lines 200
herdr agent get <task>-builder
```

- 提示走 dispatch（写 agent-log）；`herdr agent read/get` 只读；派活/重发只走 dispatch，排障先看 dispatch 日志，不把手工生命周期命令当主路径。
- **guard 叫醒/派单被拒排障**：被拒明细看 agent-log 的 `result=refused`（含 reason/ctx）；重投用 `crew dispatch prompt --agent <name> --message-file <工单文件>`（可带 `--task`），不重复盲投；排障只读 agent-log 与 `status --json`，不改生命周期。
- **聚焦守卫**：直推/通知/叫醒注入前查目标 pane `focused`（`herdr pane list`）；目标聚焦（Captain 正在输入）或无法判定时不注入，回执/通知落 inbox（`delivery=inbox_fallback`），`dispatch prompt` 直接拒绝 rc=2。同项目 herdr 目标 `crew msg write` 默认直推（`delivery=herdr`）；跨项目/不可达只写文件 + 通知（`delivery=notification`），`--target-runtime herdr` 保持通知；`--via herdr` 同此口径。
- **聚焦且输入区空（`guard.focusedEmptyInject` 默认 true，所有注入目标生效）**：先过审批硬门，再由 `crew_cli.core.prompt_box` 以 `herdr agent explain` 主判据 + `pane read --source visible` 交叉校验 + 双采样（≥1.5s、`revision/state_change_seq` 不变）判定输入区为空（须 `state=idle`、`matched_rule.id=live_prompt_box`、`visible_blocker/visible_working=false`、`warning=null`、`manifest_version=2026.10.11.1`）；异常/`unknown` 回退 inbox + 通知；注入带 `[guard 叫醒]` 前缀。完整口径、安全矩阵与残余风险见 orchestration-core.md G4。
- **目标不可达 ≠ 聚焦回退**：①显式 `--target-runtime qoder` 且目标不在本机 agent list 或调用失败 → 不注入，`ok=false` + rc=3；②默认 auto 且目标从一开始不在列表 → 只写文件 + 通知，`delivery=notification`、`ok=true`；③默认 auto 已判定同项目、随后焦点/可达性检查失败 → 聚焦或不可判定为 `inbox_fallback`（ok=true），二次列表失败或目标消失则 `ok=false` + rc=3。已知限制：focused 判定与注入是两次独立 CLI 调用，herdr 无原子 `--if-unfocused`，只收窄不归零。
- **回执游标（R1）**：`crew msg ls --unread` 按 `<crew-dir>/inbox-read-cursor.json` 扣减未读；标记已读只记进度，不改回执状态、不删文件。文件名 ≠ `receipt_id` 的 legacy 文件名回执会被 `--mark-read --all` 跳过并汇总 warning（rc=0），显式 `--mark-read <id>` 仍拒绝（rc=1）；处置路径＝确认后重命名为 `<receipt_id>.json`，或确认已处置后删除。
- 超时不等于 prompt 没送到，不要盲目重复提交；编排会话内禁止前台 `--wait` 占住主控，改用后台 `crew guard watch --interval 15` 或完成通知。

## 5. 遇到 blocked
先 `herdr agent read <task>-builder --source visible --lines 80` 看清是权限确认、选择项还是提问。只读且与任务相关时再允许 `herdr agent send-keys <task>-builder enter`（仅人工恢复：默认选中 Allow once）；`send-keys` 只用于人工恢复卡住的会话，不作派活或日常主路径。拿不准就用 `esc` 或 `ctrl+c` 取消，再人工处理。

## 6. 日常操作
```bash
herdr agent list                      # 所有 Agent 状态（只读）
herdr tab list                        # 当前 workspace 的 tab
herdr pane list                       # pane 清单（focused 字段为聚焦守卫真源）
crew dispatch --root . tab close --tab <tab_id>
crew dispatch --root . pane close --pane <pane_id>
```

- TUI 里 `Ctrl+B` 然后 `Q` detach；Agent 继续后台跑，重新 `herdr` 回来。不要裸跑 `herdr` 做命令发现（会启动 TUI）；用 `herdr <命令组>` 看帮助。
- guard 值守（G1–G7）：`crew guard` 长驻（零参数，读配置 `helm.agentName`）；「在跑」三源与单一口径见 orchestration-core.md G4，现场取证跑 `crew workers --active`（`--json` 全量）。
- 窗口与队列清理：`crew reaper --apply --json` 回收残留旧总舵/旧 helm；`crew reaper --cleanup-queues [--apply]` 清理失效工位的 `prompt-queue` 残留与失效 dispatch 登记（默认 dry-run；条件与口径见 orchestration-core.md W5）；工位关闭或冒烟 runner 收口后先 dry-run 核对再 `--apply`。
- 上下文：运行中的会话**不压缩**；阈值、compact 与交接门见 dispatch.md「prompt ctx 安全门」与 orchestration-core.md F11；Herdr 只保活进程，不保存对话上下文。
- 后台监听：`crew guard watch --interval 15`（可加 `--workspace`/`--agent`）轮询 `herdr agent list`，状态变化发 Herdr 通知；`crew worktree-watch` 只监控 worktree。状态去重默认 `.git/agent-watch.state`（键 `workspace/agent`，`--state-file` 可另指）；手工抽查用 `--once --no-notify --state-file /tmp/aw-check.state`；通知只在 `HERDR_ENV=1` 生效。
- worktree：创建/检查/清理命令与规则（WT1–WT5、`crew dispatch worktree create`、`crew worktree-watch`、`--cleanup --apply`、合并三验）见 [parallel-worktree.md](parallel-worktree.md)；worktree/分支清理由总舵/大副按流程执行，合并按评审 PASS 由总舵/大副执行。
- 批量切模型：`crew model settings|panes --runtime qoder|claude --model <id> [--apply]`（默认 dry-run；panes 只处理本 workspace，`working` 跳过、未见提示符不硬切）。

## 7. 工位与技能配合（可选）
工位常配（可选，需另装对应上游技能）：主控 Captain+副舵（firstmate-dispatch/拆单类）、需求探讨 Captain+Planner（盘问/规格类）、Builder（实现+按改动类型验证类）、Reviewer（评审类）、Scout（调研类）、杂活 Runner。派活时只给路径、验收点、任务类型、固定输入与停手条件，不贴正文；每个 Agent 写完把回执交给副舵，里程写入走 plan-discipline.md §1 的统一入口（禁止直接读写 progress.md）。完整流程见 [dispatch.md](dispatch.md) 与 [orchestration-core.md](orchestration-core.md)。

## 8. 常见问题
- **`agent not found`**：先 `herdr agent list`；opencode `--agent` 报 not found 时确认 `.opencode/agent/<role>.md` 存在并 `opencode agent list`，改完重启会话。
- **opencode 模型不对**：`opencode debug config` 看最终 `model`；全局模型由用户级配置决定，不在项目里改。**技能不出现**：确认 `.opencode/skills/<name>/SKILL.md`，`opencode debug skill` 检查并重启。
- **状态 `unknown`**：Herdr 认不出界面，不等于完成；用 `agent get`/`agent read` 确认。**读不到完整历史**：alternate-screen 有限，让它把结论写到文件再读。
- **分屏太窄**：不要默认分屏，一个角色一个 tab。**Windows**：Herdr Windows 仍是 beta；遇到问题优先 Linux/macOS。
