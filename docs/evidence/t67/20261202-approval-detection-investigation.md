# T67 审批卡住检测：只读取证报告

- 任务：T67（`backlog:T67`）审批卡住检测通用化——实施前前提取证
- 日期：2026-12-02
- 工位：crew-builder-t67（claude，`slice/t67-approvals`）
- 性质：只读；未改代码、未安装、未重启 guard、未合并、未 push
- 证据层级：真实日志全量回放（qoder segment / claude transcript 本机实盘），无模拟数据

## 结论

**前提只成立一半，建议把 T67 降级，不按原 B 方案写检测代码。**

- **qoder 侧：基本不再发生（选②）**。近 30 天 74 次权限请求全部已解决，集中在 11-02～11-14；**11-14 之后 18 天为 0**。历史最长等待 34,540 秒（约 9.6 小时，11-13 一次 Bash 危险命令安全拦截）。另发现：现有 `crew_approvals.py` 依赖的 `[permission-ask]` 运行日志格式在保留期内命中为 0，真实事件已迁到 segment 结构化事件——即使审批再出现，现检测器也读不到。
- **claude 侧：会偶发，但 transcript 无法判断「正在等待」（选③）**。30 天内 142 次用户临时授权：131 次是 `AskUserQuestion`（agent 主动提问，不是权限对话框），11 次真实工具审批（8 Bash / 1 Read / 1 Write / 1 MCP）；2 次多小时等待都发生在 subagent（5.2h、6.1h，均为危险命令安全拦截）。**crew worktree 内 0 次工具审批**，与全局 `bypass_permissions` 一致。
- **环境确认**：`agents.permissionMode=bypass_permissions` 全局生效；205 条 `dispatch start` 记录全部为 `bypass_permissions`（184 claude / 21 qoder），本工位 `crew-builder-t67` 的 start 记录亦同。

**建议**：T67 改为「pane 只读兜底 + 只叫醒」的最小方案：
1. `herdr pane read` 末尾若干行匹配审批对话框特征，低置信度（heuristic）；
2. 命中只发叫醒/告警，**默认不阻断 dispatch 注入**（原工单要求「强 heuristic 拒绝注入」在无 exact 数据时容易误伤）；
3. 开关、行数、模式表可配置；
4. 不为 claude 写 exact adapter（transcript 无 pending 事件），transcript 只留事后复盘；
5. qoder 检测若保留，需改用 segment 的 `permission.requested`/`permission.resolved`，但当前零发生，优先级可降。

或直接关闭 T67（qoder 已零发生、claude 仅在个人交互会话的安全拦截里偶发）。

## 一、qoder：30 天全量回放

数据源：`~/.qoder-cn/logs/sessions/*/*/segments/*.jsonl`（近 30 天，2,017 个文件、3,872,134 行）。

| 指标 | 数值 |
|---|---|
| `permission.requested` | 74 |
| 未闭合（无对应 resolved） | 0 |
| `permission.resolved` 总数 | 159,979 |
| 其中 policy 自动放行 | 159,905 |
| 其中用户决策 | 59 |
| 其中 system 决策 | 15 |
| 被拒绝（allowed=false） | 24 |
| 按日期 | 11-02:10、11-04:3、11-05:8、11-06:2、11-07:1、11-08:1、11-09:4、11-10:15、11-11:12、11-12:6、11-13:9、11-14:3 |
| 11-15 之后 | **0** |

请求类型：Bash 41、AskUserQuestion 33。最长等待：

| 等待 | 日期 | 场景 | 结果 |
|---|---|---|---|
| 34,540s（9.6h） | 2026-11-13 | Bash「203 处命令替换，无法自动判定危险删除」 | 最终放行 |
| 729s | 2026-11-11 | Bash「216 处命令替换」 | 拒绝 |
| 729s | 2026-11-12 | Bash 普通命令 | system 拒绝 |

### 现有检测链路的缺口（重要）

- 保留的 1,134 份 `qodercli.log` 中 `[permission-ask]` 命中 **0**。
- segment 中 146 次字符串命中，逐一甄别为工具参数/提示词里的自引用文本（例如 agent 自己 grep `permission-ask`），**不是真实事件**。
- 当前 qoder 的真实审批事件是 `permission.requested` / `permission.resolved`（JSON 事件，含 `duration_ms`、`source`、`allowed`），不是 `crew_approvals.py` 解析的 `[permission-ask] prompt/settle` 行。
- 结论：数据链已随 qoder 版本漂移，现有实现处于「静默零命中」状态；因 11-14 后本就没有审批，暂未暴露。

## 二、claude：30 天 transcript 抽样

数据源：`~/.claude/projects/**/*.jsonl`（近 30 天，1,248 个文件）。

### 真实用户授权（`permissionDecision.source=user_temporary`）

共 142 次：

| 工具 | 次数 | 说明 |
|---|---|---|
| AskUserQuestion | 131 | agent 主动向人提问，不是权限对话框 |
| Bash | 8 | 真实权限审批 |
| Read | 1 | 工作目录外读取 |
| Write | 1 | 工作目录外写入 |
| MCP analyze_image | 1 | classifier 拦截 |

真实工具审批（11 次）的分布：

- 全部在个人交互会话（CASE_ZHIWAN / FDE-CASE / SempFlow / 本机 home），**crew worktree 为 0**。
- 两个多小时等待均在 subagent：
  - 18,803s（5.2h，11-18，`safetyCheck/dangerousRemoval`）；
  - 22,069s（6.1h，11-26，`safetyCheck/dangerousRemoval`）。
- 其余 9 次等待 6–220s，多为 `dangerousRemoval` 安全拦截或工作目录外读写。
- 3 个 crew worktree 的 `user_temporary` 记录 `reasonCode=unknown`，均为 AskUserQuestion，非权限审批。

### transcript 的事件格式（回答「格式是否支持判断」）

- 顶层 `type` 枚举（30 天）：`assistant`、`user`、`system`、`attachment`、`api-request`、`queue-operation`、`permission-mode`、`mode`、`atis-latch` 等。
- 审批结果记录在 **`user` 事件的顶层字段 `permissionDecision`**：
  - 自动放行：`{"decision":"accept","source":"config","reasonType":"mode"}`（bypass 下绝大多数）；
  - 真实人工：`{"decision":"accept","source":"user_temporary","grantScope":"once","reasonCode":"unknown|safetyCheck|workingDir|classifier:auto-mode"}`。
- **没有「审批弹出/等待中」事件**：transcript 只在用户做出决定后，随 tool_result 一起写入 `permissionDecision`。等待中的审批对话框不在 transcript 里。
- 因此「assistant 有 tool_use、暂未出现 tool_result」无法区分「等待人工审批」与「命令长跑/进程挂起/会话中断」。30 天内此类未闭合 tool_use 共 14 个，其中多为 AskUserQuestion 或长命令，不可作为 exact 判据。
- 结论：**ClaudeTranscriptAdapter 做不了「pending 审批」的 exact 检测**（选③）；只能做事后统计（某次审批等了多久）。

## 三、执行环境核对

- `crew-orchestrator/.planning/orchestration.json`：`agents.permissionMode = "bypass_permissions"`，角色只覆盖 backend/model，无逐角色权限覆盖。
- `crew-orchestrator/.git/crew/agent-log.jsonl`：205 条 `start` 记录，`permissionMode` 全部为 `bypass_permissions`（claude 184、qoder 21）。
- 本工位记录：`crew-builder-t67`，runtime=claude，`permissionMode=bypass_permissions`（2026-12-02T11:21:53Z）。
- 本会话自身 transcript：`permissionDecision` 均为 `source=config/reasonType=mode`，未触发人工审批。

## 四、决策选项与建议

| 选项 | 适用侧 | 依据 |
|---|---|---|
| ① 确实会发生，继续 B | 不适用于 qoder；claude 仅个人会话偶发 | qoder 11-14 后 0；claude 11 次/30 天且 crew 工位 0 |
| ② 基本不发生/仅历史，关闭或降级 | **qoder 适用** | 74 次全在 11-02～11-14；之后零发生 |
| ③ 格式不支持判断，给最小可行方案 | **claude exact 适用** | transcript 无 pending 事件，只有事后 `permissionDecision` |

**推荐落地（降级）**：

1. 新增 `PaneHeuristicAdapter`：只读 `herdr pane read` 末尾 N 行，匹配常见对话框（`Do you want to proceed?`、`Allow?`、`❯ 1. Yes`、`Esc to cancel`、`允许/拒绝`），`confidence=heuristic`；
2. guard 命中只叫醒 helm，标注 heuristic，默认开启、可配置关闭/阈值；
3. dispatch 注入前：heuristic **不硬拒绝**，只告警/提示人工；exact 数据缺失时不阻断；
4. 不写 claude exact adapter；qoder 检测如保留，改接 segment 结构化事件并标为低优先；
5. 退避/去重、agent-log `action=approval-pending` 可按原工单执行（若继续）。

## 五、复跑命令

```bash
# qoder 请求/解决配对与日期（只读）
python3 - <<'EOF'
import json,glob,os,time,collections
cut=time.time()-30*86400
files=[p for p in glob.glob(os.path.expanduser('~/.qoder-cn/logs/sessions/*/*/segments/*.jsonl')) if os.path.getmtime(p)>=cut]
rows=[]
for p in files:
    for line in open(p,encoding='utf-8',errors='replace'):
        if '"permission.requested"' not in line: continue
        e=json.loads(line)
        if e.get('type')=='permission.requested': rows.append(e.get('ts'))
print(len(rows), sorted(collections.Counter(r[:10] for r in rows).items()))
EOF

# qoder 旧格式命中数（当前应为 0）
find ~/.qoder-cn/logs/runs -maxdepth 2 -name qodercli.log -print0 | xargs -0 grep -hc '\[permission-ask\]' | awk '{s+=$1} END{print s}'

# claude 真实工具审批（排除 AskUserQuestion）
grep -rl 'user_temporary' ~/.claude/projects --include='*.jsonl' | wc -l
```

## 六、取证缺口

1. 11-13 之前的 `qodercli.log` 已随日志清理删除，无法直接复核 `[permission-ask]` 历史格式；segment 结构化事件是当前唯一可读真源。
2. claude transcript 无 pending 审批事件，pane 文本是唯一「现场可见」来源；pane 文本在不同 TUI 版本的文案差异需另取样校准。
3. 2 次多小时等待均在 subagent，无法从 transcript 判断父会话当时是否空闲、是否有人值守；只能确认「等待真实存在且可能很长」。
