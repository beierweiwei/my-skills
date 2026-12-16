# Herdr 命令速查（agent-crew）

> 日常操作手册。角色分工、红线与授权、编排契约以 [orchestration-core.md](orchestration-core.md) 为准；派活/状态机/收口见 [dispatch.md](dispatch.md)；本页只讲怎么按键、怎么发命令。

## 1. 原理（够用版）

Herdr 是**终端里的多 Agent 运行时**，不是模型，也不是任务规划器。

- **四层模型**：workspace（项目）→ tab（视角）→ pane（终端格）→ agent（跑在 pane 里的编码 Agent）。
- **后台 server + 前台 TUI**：关掉客户端或断 SSH，server 里的 Agent 继续跑；重连后用 `herdr` 回到现场。
- **状态识别**：Herdr 识别 pane 里的 Agent，标记 `working / blocked / idle / done / unknown`；装 integration 后靠 Agent 上报生命周期，状态更准。
- **Agent 互调**：派活走 `python3 scripts/dispatch.py prompt`（写 agent-log）；读结果用只读 `herdr agent read/get`；等待用后台 `agent-watch`，不前台 `--wait`。**为什么 tab-per-role**：tab 是切换单位，一个 tab 一个 Agent，避免分屏过窄和误发到错误 pane；全局状态看侧边栏或 `herdr agent list`。

## 2. 开局与建 tab

```bash
cd <项目根目录>
herdr status          # 确认 server: running
herdr                 # 进入 TUI；已在 Herdr 内则跳过
```

workspace 按 cwd 识别；日常布局建议：主控（Captain + 编排者）、需求探讨（Captain + Planner）、各角色 tab（实现阶段才开）、「杂活」tab（Runner 临时任务）。新建 tab 只走 `dispatch.py tab create`（`--root` 指向项目根，`--no-focus` 不抢焦点），返回 `{"tab": <tab_id>, "pane": <pane_id>}`。

**工位来源硬门（T118/FB-087）**：worker 一律先 `dispatch.py tab create` 建独立 tab（命名 `<流>·<角色>`），再 `dispatch.py start --role <角色> --pane <新pane>`；`start` 对与总舵 agent 同 tab 的目标 fail-closed（rc=2，仅 `--allow-helm-tab` 显式放行并留痕）；`pane split` 在总舵 tab 仅告警不阻断（临时操作，worker 仍须独立 tab）。总舵 tab 识别按分隔符整段匹配，兼容 `【总舵】`/`crew总舵` 等装饰写法；`非总舵`/`总舵手` 不误判（T127）。

## 3. 启动 Agent（只走 dispatch）

Agent 生命周期与工位变更的唯一入口是 `python3 scripts/dispatch.py`；`start-agent.sh` / `start-helm.sh` 只是薄包装。只读查看仍用 `herdr agent list` / `tab list` / `pane list`。

```bash
python3 scripts/dispatch.py --root . compose --role builder --runtime qoder --json   # dry-run
python3 scripts/dispatch.py --root . start --role builder --runtime qoder --pane <pane_id>
printf '读工单 <路径>，执行。\n' > /tmp/msg.md && python3 scripts/dispatch.py --root . prompt --agent <task>-builder --message-file /tmp/msg.md
python3 scripts/dispatch.py --root . close --agent <task>-builder
python3 scripts/dispatch.py --root . status --json
```

- **角色与权限**：项目角色文件只放发现字段与 `extends: skill:<role>`；运行时 frontmatter/权限只取技能基类（Qoder `disallowedTools`→`--disallowed-tools`；opencode `permission`/`mode` 原样进入组合产物；claude `disallowedTools` 进入组合产物 frontmatter）。
- **herdr 0.9.5 参数与 pane 就绪约束（T280/FB-161）**：`dispatch start` 下发的 AGENT_ARG 拒绝 Unicode Cc 控制字符（换行/CR/制表/C0/C1/DEL → `invalid_agent_argument`，rc=1）；其余引号/`$`/反引号/反斜杠/Unicode 与 ≤130KB 单参数可通过编码。dispatch 对 qoder `--append-system-prompt` 已单行化（控制字符→空格，保留角色指针与正文，长度 ≤100000B fail-loud）；所有 runtime 在启动 agent 前执行 `herdr pane wait-output --source visible --regex '\S' --timeout <ms> <pane>`（默认 10000ms，`dispatch.paneReadyTimeoutMs` / `CREW_PANE_READY_TIMEOUT_MS` 可配，0=跳过），新 tab shell 约 1–2s 才就绪，超时/缺 pane 明确报错并提示下一步；要求 herdr ≥0.9.5（支持 `pane wait-output`）。
- **新工位首报窗口（T111/FB-082）**：start 后 15 分钟内、尚无成功 prompt 的新工位，`prompt` 先入队并输出「已排队（首报后重投）」；首报完成变 idle 后 guard 自动 `prompt --agent <n> --flush` 重投，总舵也可手动重投。避免工单与「读角色 + 首报」首轮并发被吞。首注入在 agent-log 记 `focus=first-inject`/`kind=first-report`（T143，三栈均记）。**首注入后的第一条回执＝首报**：只认 `commit`（T242 起 worker 自行提交）或旧回执非证据路径 `changed_files`，报告类 evidence 不在首报生效（真实首报会把首报文件写进证据目录）；首报之后的回执按收紧判据——`status=done` 且带 `commit`（或旧回执非证据路径 `changed_files`），报告类 kind（review/audit/scout/investigation/ops）的 evidence 须落在项目根/工位 cwd 的 `docs/` 或 `.planning/` 内且文件存在（含 `report:` 前缀），穿越越出/常量串/不存在路径不算交付。兼容只覆盖 qoder/opencode 无标记旧派单（claude 自 2.2.44 起首注入即记标记，旧 claude 工位同样走收紧判据）；最近回执 blocked/captain 的工位不收停滞催办。**任务级首报（T145）**：dispatch 每次**直投**带 `task` 的提示后，agent-log 记 `action=task-marker`/`focus=task-inject`/`kind=task-dispatch`（无 task 的提示如 `/compact` 不记；flush/`queuedFlush` 重投不记——它与 `_worker_task_starts` 排除重投同口径，否则窗口会被推到重投时刻）；guard 以「当前任务最近一次直投任务级标记」与工位首注入的较晚者为窗口起点，有标记时首报候选须归属当前 task（边界匹配，避免 T1 误配 T145），复用工位（同名重派、不重新 start）的新任务首条回执同样按首报排除。同一任务内重复投递的首报不计交付，但识别口径是内容关联：仅当与窗口首报**同 task、同 summary、同 evidence** 且双方都无 commit/非证据路径 changed_files 时才排除；report-kind 完工回执（无 commit、仅带有效 evidence）即使 `summary` 含「首报」也优先按交付（防反向误伤）。已知边界＝重复投递若 summary/evidence 与首报不一致仍按交付计（宁可少排除不误催）；同一任务每次直投带 task 会刷新窗口。对修复前落盘/外部合成的「与 `queuedFlush` 投递同刻（≤2s、同 task）」标记按重投跳过；无任务级标记的旧派单保持上一条证据优先口径。
- **backend=claude 两条通道**：① headless 只读外部调用走 `python3 scripts/crew-claude.py run ...`（模型按配置解析、经 `--model` 传参，不走 env；只读+超时，报告/stderr/rc/meta 一次落盘；不手拼 claude flag；落盘后校验报告完整性）；② 交互工位（长驻编排）走 `python3 scripts/dispatch.py start --role <role> --runtime claude`：herdr `--kind claude` 启动 + 首条消息注入 `.claude/agents/crew-<role>.md` 角色装配（缺失/过期拒绝 rc=1），模型经 `-- --model <model>` 透传。claude 工位的权限审批对话框 guard 检测不到，注入前人工确认（过渡口径见 orchestration-core G4）。
- **YOLO 模式**：`dispatch.py start` 不手传 `--permission-mode`（手传被拒 rc=2）；qoder/claude worker 的 `--permission-mode bypass_permissions` 由 dispatch 按配置 `agents.permissionMode` 自动补传；opencode 的 YOLO 由角色模板 frontmatter `permission:` 块承担；只在隔离 worktree 与明确工单边界内，推送、删除数据须 Captain 授权；worktree/分支清理由总舵/大副按流程执行；合并按评审 PASS 由总舵/大副执行；数据安全红线不放宽。
- **总舵**：`bash scripts/start-helm.sh`（内部走 dispatch）；agent 名取配置 `helm.agentName`，默认派生 `helm-<项目名>`，同机全局唯一。**opencode**：技能源已带 7 个 `mode: primary` 基类，项目 stub 由 init 生成；dispatch 以 `OPENCODE_CONFIG_DIR` 指向组合目录启动，改 agent/skill/config 后必须重启会话（不热重载）。

## 4. 派活、等待、读结果

```bash
printf '读 <需求文档路径>，执行工单 <工单路径>；只改指定文件。\n' > /tmp/msg.md && python3 scripts/dispatch.py --root . prompt --agent <task>-builder --message-file /tmp/msg.md
herdr agent read <task>-builder --source recent-unwrapped --lines 200
herdr agent get <task>-builder
```

- 提示走 dispatch（写 agent-log）；`herdr agent read/get` 只读；派活/重发只走 dispatch，排障先看 dispatch 日志，不把手工生命周期命令当主路径。
- **guard 叫醒/派单被拒排障**：被拒明细看 agent-log 的 `result=refused`（含 reason/ctx）；重投用 `python3 scripts/dispatch.py prompt --agent <name> --message-file <工单文件>`（可带 `--task`），不重复盲投；排障只读 agent-log 与 `status --json`，不改生命周期。
- **聚焦守卫**：qoder 直推、`dispatch notify`、guard 叫醒注入前都查目标 pane 的 `focused`（`herdr pane list`）。目标聚焦（Captain 正在输入）或无法判定时**不注入**：回执/通知落 inbox，输出 `delivery=inbox_fallback`；`dispatch prompt` 直接拒绝并返回 rc=2。**默认直推**：同项目 herdr 目标的 `crew-msg.py write` 默认直推收件方 pane（`delivery=herdr`）；跨项目/不可达只写文件 + 通知（`delivery=notification`），显式 `--target-runtime herdr` 保持通知。
  - **聚焦且输入区空（D7 2026-11-28，`guard.focusedEmptyInject` 默认 true）**：开关打开时对所有注入目标生效（T132 起不再限总舵），聚焦不再一律不注入。判定唯一实现 `scripts/crew_prompt_box.py`：`herdr agent explain <target> --json` 须 `state=idle`、`matched_rule.id=live_prompt_box`、`visible_blocker/visible_working=false`、`screen_detection_skipped=false`、`warning=null`、输入区去首个 `❯` 与空白后为空、`region_bytes≤8`、`manifest_version=2026.10.11.1`；双采样间隔 ≥1.5s 且 `revision/state_change_seq` 不变，并用 `pane read --source visible` 最后两条 `─` 边框之间的 body 交叉校验（不一致/含 `esc to cancel` 等提示词/任何异常 → `unknown`）。注入文本带固定前缀 `[guard 叫醒]`。残余风险（Captain 2026-11-28 接受）：检测→注入毫秒竞态、IME preedit 不可判；claude 审批检测缺口未补，安全性依赖 herdr manifest 版本，版本/格式漂移即 `unknown` 并一次性告警。开关关闭、非聚焦目标行为完全不变；开关非法值按关闭（fail-closed）处理，guard 与各注入入口一致。
  - **`--via herdr` 同此口径**：聚焦/不可判定同样不注入、落 inbox + 通知，结果仍是 `inbox_fallback`；只有 herdr 调用本身失败才回退 DELEGATE 并返回诊断错误。
  - **目标不可达 ≠ 聚焦回退（A-1）**：① 显式 `--target-runtime qoder` 且目标不在本机 agent list 或调用失败 → 不注入，`ok=false` + rc=3（`delegate ok=false`，不冒充 `inbox_fallback ok=true`）；② 默认 auto 且目标从一开始不在列表 → 只写文件 + 通知，`delivery=notification`、`ok=true`；③ 默认 auto 且已判定同项目、随后焦点/可达性检查失败 → 聚焦或不可判定为 `delivery=inbox_fallback`（ok=true），二次列表失败或目标消失则 `delegate ok=false` + rc=3。
  - **已知限制（A-4）**：focused 判定与注入是两次独立 CLI 调用，herdr 未提供原子 `--if-unfocused`；Captain 恰在两步之间切入时注入仍会发生，本守卫只收窄不归零。
- **回执游标（R1）**：`crew-msg.py ls --unread` 按 `<crew-dir>/inbox-read-cursor.json` 扣减未读；标记已读只记进度，不改回执状态、不删文件。文件名 ≠ `receipt_id` 的 legacy 文件名回执会被 `--mark-read --all` 跳过并汇总 warning（rc=0），显式 `--mark-read <id>` 仍拒绝（rc=1）；处置路径＝确认后重命名为 `<receipt_id>.json`，或确认已处置后删除。
- 超时不等于 prompt 没送到，不要盲目重复提交；编排会话内禁止前台 `--wait` 占住主控，改用后台 `python3 scripts/agent-watch.py --interval 15` 或完成通知。

## 5. 遇到 blocked

先 `herdr agent read <task>-builder --source visible --lines 80` 看清是权限确认、选择项还是提问。只读且与任务相关时再允许 `herdr agent send-keys <task>-builder enter`（仅人工恢复：默认选中 Allow once）；`send-keys` 只用于人工恢复卡住的会话，不作派活或日常主路径。拿不准就用 `esc` 或 `ctrl+c` 取消，再人工处理。

## 6. 日常操作

```bash
herdr agent list                      # 所有 Agent 状态（只读）
herdr tab list                        # 当前 workspace 的 tab
herdr pane list                       # pane 清单（focused 字段为聚焦守卫真源）
python3 scripts/dispatch.py --root . tab close --tab <tab_id>
python3 scripts/dispatch.py --root . pane close --pane <pane_id>
```

- TUI 里 `Ctrl+B` 然后 `Q` detach；Agent 继续后台跑，重新 `herdr` 回来。不要裸跑 `herdr` 做命令发现，它会启动 TUI；用 `herdr <命令组>` 看帮助。
- guard 值守（G1–G7）：`python3 scripts/crew-guard.py` 长驻（零参数，读配置 `helm.agentName`）；「在跑」三源与单一口径见 `references/orchestration-core.md` G4，现场取证跑 `python3 scripts/crew-workers.py --active`（`--json` 全量），`--once --json` 输出含 `claudeRuns`。
- 窗口与队列清理：`python3 scripts/crew-reaper.py --apply --json` 回收残留旧总舵/旧 helm；`python3 scripts/crew-reaper.py --cleanup-queues [--apply]` 清理失效工位的 `prompt-queue` 残留与失效 dispatch 登记（默认 dry-run；`--apply` 归档到 `_stale-queue-<日期>/` 并追写 `queue-cleanup.log.jsonl`；agent/pane 仍存活、helm、inflight 有存活 owner、新鲜消息无「同工位、同 task 且回执 ts 不早于消息 ts」的回执一律不动）。工位关闭或冒烟 runner 收口后先 dry-run 核对再 `--apply`。
- 上下文：看 CLI 状态栏的 `ctx` 用量。运行中的会话**不压缩**；worker（Builder/Reviewer/Scout）达 `helm.ctxWarn`（见配置）不再接新切片，先 `/compact`（compact 前按保真清单写全 plan/progress/findings）后停；达 `helm.ctxHandoff`（见配置）立即停止（关闭重建）；主控/Planner 交接阈值同按 `helm.ctxWarn`/`helm.ctxHandoff`。Herdr 只保活进程，不保存对话上下文。
- 后台监听：`python3 scripts/agent-watch.py --interval 15`（可加 `--workspace`/`--agent`）轮询 `herdr agent list`，状态变化发 Herdr 通知；`worktree-watch.py` 只监控 worktree。状态去重默认 `.git/agent-watch.state`（键 `workspace/agent`，`--state-file` 可另指）；手工抽查用 `--once --no-notify --state-file /tmp/aw-check.state`；通知只在 `HERDR_ENV=1` 生效。
- worktree：创建只走 `python3 scripts/dispatch.py worktree create --stream <流> --branch <分支> [--base <base>] [--expect-toplevel <根>] [--expect-remote <url>] [--expect-base <主分支>]`（输出 `baseCommit`）；检查用 `worktree-watch.py --status`/`--pre-merge`/`--cleanup --dry-run`/`--cleanup --apply`/`--whereami`/`--check-scope`/`--check-merge`/`--env-diff`，常驻 `--interval 60`。`--cleanup --apply` 先关空闲 herdr 工作区再删已合入 worktree/分支（非 force；工作区内 working/blocked agent、未合入或脏树跳过并报告）；分支删除按 `--base` 复核祖先关系后使用 `-D`（校验后删除，主 checkout 不必停在基线分支），绝不盲 force。worktree/分支清理由总舵/大副按流程执行；合并按评审 PASS 由总舵/大副执行。
- 批量切模型：`python3 scripts/crew-model.py settings|panes --runtime qoder|claude --model <id> [--apply]`（默认 dry-run；panes 只处理本 workspace，`working` 跳过、未见提示符不硬切）。

## 7. 工位与技能配合（可选）

工位常配（可选，需另装对应上游技能）：主控 Captain+副舵（firstmate-dispatch/拆单类）、需求探讨 Captain+Planner（盘问/规格类）、Builder（实现+按改动类型验证类）、Reviewer（评审类）、Scout（调研类）、杂活 Runner。派活时只给路径、验收点、任务类型、固定输入与停手条件，不贴正文；每个 Agent 写完把回执交给副舵，经 `crew-ops.py progress append --flow <流> --entry "<单行>"` 记入 progress（禁止直接读写 progress.md）。完整流程见 [dispatch.md](dispatch.md) 与 [orchestration-core.md](orchestration-core.md)。

## 8. 常见问题

- **`agent not found`**：先 `herdr agent list`；opencode `--agent` 报 not found 时确认 `.opencode/agent/<role>.md` 存在并 `opencode agent list`，改完重启会话。
- **opencode 模型不对**：`opencode debug config` 看最终 `model`；全局模型由用户级配置决定，不在项目里改。**技能不出现**：确认 `.opencode/skills/<name>/SKILL.md`，`opencode debug skill` 检查并重启。
- **状态 `unknown`**：Herdr 认不出界面，不等于完成；用 `agent get`/`agent read` 确认。**读不到完整历史**：alternate-screen 有限，让它把结论写到文件再读。
- **分屏太窄**：不要默认分屏，一个角色一个 tab。**Windows**：Herdr Windows 仍是 beta；遇到问题优先 Linux/macOS。

> 来源：本文是《Herdr 使用教程》（tab-per-role）的通用速查版，去掉机器路径、workspace id、业务 tab 布局与示例，机制内容与原教程一致。
