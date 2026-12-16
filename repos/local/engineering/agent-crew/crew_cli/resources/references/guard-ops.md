# guard 运维：日志滑动窗口、状态 TTL 与外部 watchdog（T227）

> 适用 2.2.87+。guard 正常零 stdout；事件写 `<crew-dir>/guard.log`。
> `<crew-dir>` 默认 `<git-common-dir>/crew`，非 git 仓回落 `<root>/.crew`。

## 1. 日志滑动窗口

- **默认**：`guard.log` 超过 **50MB** 时删除最早部分，只保留最新约 **10MB**；
  **不生成 `.1`/`.gz` 备份**（Captain 2026-12-10 口径：日志备份无意义）。
- **对齐与安全**：按换行字节对齐（UTF-8 多字节字符不含 `0x0A`，中文不截断）；
  同目录临时文件 + `os.replace` 原子替换；写者与轮转共用 `guard.log.lock`，
  轮转期间的追加等待锁，不丢尾部数据。
- **记录**：轮转动作写在新文件首行，并追加一条 guard.log 摘要。
- **配置**（`.crew/orchestration.json` → `guard`）：

  | 键 | 默认 | 夹取 | 说明 |
  |---|---|---|---|
  | `logMaxMB` | 50 | 1–10240 | 触发阈值（MB） |
  | `logKeepMB` | 10 | 1–`logMaxMB` | 轮转后保留的最新数据（MB） |

- **触发时机**：每轮 `run_once` 的 `_round_prelude` 开头检查，不需要外部 cron。

### 手动验证（临时目录，不碰现网）

```bash
tmp="$(mktemp -d)"
mkdir -p "$tmp/.crew"
crew_dir="$(git -C /path/to/project rev-parse --path-format=absolute \
  --git-common-dir)/crew"
cp "$crew_dir/guard.log" "$tmp/.crew/guard.log"
crew guard --root "$tmp" --crew-dir "$tmp/.crew" --once --json >/dev/null 2>&1 || true
ls -lh "$tmp/.crew/guard.log"
ls "$tmp/.crew" | grep -E '\.1$|\.gz$' || echo "无 .1/.gz 备份"
head -1 "$tmp/.crew/guard.log"   # 应看到「日志轮转」记录
rm -rf "$tmp"
```

## 2. 状态文件 TTL

每 30 轮（约 1 小时，`interval=120s`）清理一次；只命中已知前缀，按 mtime /
条目时间判断，**活跃状态不删**：

| 文件 | 清理规则 |
|---|---|
| `guard.ctxfail-*.txt` | 历史抓屏快照（T253 起不再生成）；mtime 超过 `stateTtlHours`（默认 24h）删除 |
| `guard.wake_digest.json` | 同上（正常叫醒后会主动删除） |
| `guard.content_streak.json` | 同上（无 pending 时主动删除） |
| `guard.degraded-notify.json` | 逐条删除超过 TTL 的目标；空则删文件 |
| `guard.ctxalert.archive` | 超过 `ctxAlertArchiveMaxLines`（默认 2000 行）保留尾部 |

`guard.ctxalert.json` 的活跃告警仍由既有 `_prune_ctx_alerts` 按 2h TTL / pane
消失规则归档，不在本清理重复处理。guard/doctor/crew-ops/dispatch/preflight 的 ctx
统一读 statusline 文件源（`<crew-dir>/ctx/*.json`，session/pane 精确匹配 + TTL），
不读屏；文件缺失/过期/schema 非法/不匹配一律按未知：guard/doctor 只记录/告警、不自动
动作，dispatch 未知放行并审计 `ctx_unknown_allowed=1`。

配置键（`guard`）：`stateTtlHours`（默认 24，夹取 1–720）、
`ctxAlertArchiveMaxLines`（默认 2000，夹取 100–100000）。

## 3. 自检 `--self-check`

```bash
crew guard --root /path/to/project --self-check
# alive: guard 运行中（单实例锁被持有） pid=12345   → rc=0
# not-running: guard 未运行（单实例锁空闲）          → rc=1
```

以 `guard.lock` 的 flock 为准（pid 仅展示，避免 pid 复用误判）。`--crew-dir`
可显式覆盖运行时目录。

## 4. 外部 watchdog（guard 无法自启）

脚本：`crew guard watchdog`。逻辑：`--self-check` 失败 → `nohup`
拉起 `crew guard`；guard 自身单实例锁兜底，不会重复拉起第二个实例。

```bash
crew guard watchdog --root /path/to/project
crew guard watchdog --root /path/to/project --dry-run   # 只打印将执行的命令
```

环境变量：`CREW_ROOT`（缺省项目根）、`CREW_GUARD_PYTHON`（默认 `python3`）、
`CREW_GUARD_WATCHDOG_LOG`（默认 `<crew-dir>/guard.watchdog.log`）。

### systemd timer（推荐）

`/etc/systemd/system/crew-guard-watchdog.service`：

```ini
[Unit]
Description=crew guard watchdog
After=network.target

[Service]
Type=oneshot
# 必须：oneshot 默认 KillMode=control-group，unit 退出会连带杀掉
# watchdog 刚拉起的 guard；只杀主脚本，保留 guard 进程。
KillMode=process
crew guard watchdog --root /path/to/project
```

> 也可改用 `Type=simple` + 脚本自身循环常驻（本脚本当前是一次性探测，
> 因此使用 `KillMode=process`）。

`/etc/systemd/system/crew-guard-watchdog.timer`：

```ini
[Unit]
Description=Run crew guard watchdog every minute

[Timer]
OnBootSec=2min
OnUnitActiveSec=1min

[Install]
WantedBy=timers.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now crew-guard-watchdog.timer
systemctl list-timers crew-guard-watchdog.timer
```

### cron（无 systemd 时）

```cron
* * * * * crew guard watchdog --root /path/to/project >>/var/log/crew-guard-watchdog.log 2>&1
```

guard 存活时脚本立即退出（一次 self-check），每分钟执行无额外负担。

## 5. handoff 命名、失败自愈、清理队列与首报（T230）

### 5.1 扁平递增命名

- 继任名规则：`helm-<project-slug>-r<seq>`，例 `helm-case_zhiwan-r1`。
  `project-slug` 取配置 `projectName`（无配置时从现役旧名剥离尾部代际段）。
- `seq` 持久化在 `<crew-dir>/helm.name-seq`；每次生成避开 agent list / registry
  现有名并递增。旧代名（如 `…-15-1-4-11-b3-2`）仍可原样路由，迁移期不破。
- 生成前按 herdr 硬约束 `^[a-z][a-z0-9_-]{0,31}$`（≤32 字符）校验；超长时截断
  基准名，仍非法则退回 `helm-r<seq>`。
- `helm.agentName` 仍由既有 `_sync_helm_agent_name` 同步，start-helm 继续消费。

### 5.2 failed 交接自愈

- 顺序：显式 `reset=1` → 首报回执自愈（FB-104）→ registry 唯一现役自愈 →
  原有界重试/停手。
- registry 自愈条件：`pick_registry_helm` 唯一最新、agent list 同名唯一、
  pane/tab 可定位且与 registry pane 一致；满足则把 handoff 改写
  `phase=done result=ok`，记 `recoveredAt`/`recoveredFrom=failed`、清 `error`。
- `crew-reaper` 读侧同步：failed 不再直接 unknown；registry 唯一最新且可三源定位
  时按 `registry:<name>` 继续（与 T204 phase=done 权威口径一致），否则仍 unknown。
  T292：phase=done 时同名 handoff pane/tab 漂移同样取 registry 权威并记
  `handoff_stale`；现役 unknown 时零关闭只报告；herdr `done` 不等于进程退出
  （旧 helm done 只报告，仅 idle/closed 可回收）；`--assume-current-helm` 仍
  排除并留痕保护 registry 最新唯一 helm；跨 workspace/归属 scope 外动作只报告。
- 显式 reset：人工在 `guard.handoff` 写 `reset=1`，下一轮清失败状态为 `ok`。
- 成功交接（`_handoff_finish`）清空 `error`/`recoveredFrom`/`reset`。

### 5.3 清理队列 `guard.cleanup.queue`

- 旧 tab/pane 关闭失败按 `kind:target`（如 `tab:t12`）幂等入队；每轮处理，
  单目标最多 `CLEANUP_MAX_ATTEMPTS=3` 次，达上限标 `exhausted` 不再自动重试。
- 永不自动关：当前 helm pane/tab、聚焦目标、仍有剩余 pane 的 tab，以及 label 含
  `总舵` 的 tab（仅 handoff 旧 tab 入队时带 `allowHelm=true` 例外）。
- 队列上限 `CLEANUP_QUEUE_MAX_ITEMS=20`，超额淘汰最旧；`exhausted` 条目 7 天后
  清理。文件损坏按空队列 fail-safe。
- 成功关闭会同时移除同目标历史队列条目。

### 5.4 首报可观测

- 新舵首次满足首报判据（回执 done/带 `handoff_read_bytes`，或状态 done/idle 接手）
  时写 handoff：
  - `firstReportAt`：优先回执 `ts`，无回执取检测时刻；
  - `firstReportSec`：`startedAt → firstReportAt` 秒数（缺失时留空）。
- 同时追加 `agent-log.jsonl` 事件 `action=handoff-first-report`（含 `startedAt`、
  `firstReportAt`、`durationSec`、`source`），幂等只记一次。
- 交接 brief 路径写入 handoff `briefFile`（`<crew-dir>/handoff-message-<ts>.md`），
  便于直接读取证据。

## 6. 排障

- `crew doctor --only runtime.guard --json`：看 pid 存活与启动命令提示。
- 拉起失败：看 `<crew-dir>/guard.watchdog.log`；确认 `python3` 可用、
  `crew guard` 路径正确、`guard.lock` 未被其它进程长期占用。
- 不要手工删除 `guard.lock`（运行中的锁被删会破坏单实例保护）；确认进程
  退出后由 doctor/运维流程处理。
