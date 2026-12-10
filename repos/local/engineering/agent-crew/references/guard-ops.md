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
- **配置**（`.planning/orchestration.json` → `guard`）：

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
python3 scripts/crew-guard.py --root "$tmp" --crew-dir "$tmp/.crew" --once --json >/dev/null 2>&1 || true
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
| `guard.ctxfail-*.txt` | mtime 超过 `stateTtlHours`（默认 24h）删除 |
| `guard.wake_digest.json` | 同上（正常叫醒后会主动删除） |
| `guard.content_streak.json` | 同上（无 pending 时主动删除） |
| `guard.degraded-notify.json` | 逐条删除超过 TTL 的目标；空则删文件 |
| `guard.ctxalert.archive` | 超过 `ctxAlertArchiveMaxLines`（默认 2000 行）保留尾部 |

`guard.ctxalert.json` 的活跃告警仍由既有 `_prune_ctx_alerts` 按 2h TTL / pane
消失规则归档，不在本清理重复处理。

配置键（`guard`）：`stateTtlHours`（默认 24，夹取 1–720）、
`ctxAlertArchiveMaxLines`（默认 2000，夹取 100–100000）。

## 3. 自检 `--self-check`

```bash
python3 scripts/crew-guard.py --root /path/to/project --self-check
# alive: guard 运行中（单实例锁被持有） pid=12345   → rc=0
# not-running: guard 未运行（单实例锁空闲）          → rc=1
```

以 `guard.lock` 的 flock 为准（pid 仅展示，避免 pid 复用误判）。`--crew-dir`
可显式覆盖运行时目录。

## 4. 外部 watchdog（guard 无法自启）

脚本：`scripts/crew-guard-watchdog.sh`。逻辑：`--self-check` 失败 → `nohup`
拉起 `crew-guard.py`；guard 自身单实例锁兜底，不会重复拉起第二个实例。

```bash
scripts/crew-guard-watchdog.sh --root /path/to/project
scripts/crew-guard-watchdog.sh --root /path/to/project --dry-run   # 只打印将执行的命令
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
ExecStart=/path/to/project/scripts/crew-guard-watchdog.sh --root /path/to/project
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
* * * * * /path/to/project/scripts/crew-guard-watchdog.sh --root /path/to/project >>/var/log/crew-guard-watchdog.log 2>&1
```

guard 存活时脚本立即退出（一次 self-check），每分钟执行无额外负担。

## 5. 排障

- `doctor.py --only runtime.guard --json`：看 pid 存活与启动命令提示。
- 拉起失败：看 `<crew-dir>/guard.watchdog.log`；确认 `python3` 可用、
  `crew-guard.py` 路径正确、`guard.lock` 未被其它进程长期占用。
- 不要手工删除 `guard.lock`（运行中的锁被删会破坏单实例保护）；确认进程
  退出后由 doctor/运维流程处理。
