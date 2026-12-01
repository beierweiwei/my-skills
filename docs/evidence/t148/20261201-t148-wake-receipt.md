# T148 证据：guard 叫醒 helm 未读回执（2026-12-01）

## 任务
T148 / FB-096：2026-12-01 07:00–08:23Z，2.2.47 发布与 T147 完成共 5 条 done 回执
躺在 helm inbox 未核收，80 分钟无任何叫醒；Captain 手动点破才恢复。guard 只做
worker 侧停滞催办，helm 侧「有未读回执」无持续唤醒机制。

## 根因
原有 `_wake_helm_unconsumed` 已能对未读 `to=helm` 回执叫一次，但：
1. 每个回执 `unconsumed_woken[key].done` 永久置位，叫醒被聚焦拦截（只写
   `guard.wake` + 通知）后不再重叫——helm 漏看即永久静默；
2. 无 status 过滤（非行动态回执也计入）、无龄期阈值（新回执下一轮即叫）；
3. 不落 agent-log，叫醒/退避/停止无法复盘；
4. 叫醒后不更新全局冷却，可能与空闲兜底同轮重复叫。

## 改动
- `scripts/crew-guard.py`
  - 新增常量与配置：`helmReceiptWakeMinutes`（默认 5，夹取 1–60）、
    `helmReceiptWakeRepeatMinutes`（默认 10，夹取 10–240，保证退避 ≥10 分钟）。
  - `_wake_helm_unconsumed` 重写：status ∈ {done,blocked,captain}、龄期阈值、
    排除 helm 自身回执与 herdr 直投；helm working 延后；同批未读按退避重叫
    （退避期只记一次 `wake-receipt-skip`）；叫醒成功更新 `last_wake_at`
    （与空闲兜底同轮去重）并逐条记 `wake-receipt`（receipt_id/count/ageMinutes）；
    回执标读或离开收件集合后清理记账并记 `wake-receipt-clear`。
  - 文件头 docstring 与 `--help` 尾注同步口径。
- `scripts/crew_config.py`：默认配置并集补两键（与 guard 同值）。
- `references/orchestration-core.md`：G2 补 helm 未读回执叫醒口径与默认值。
- `scripts/tests/test_2232_t76_c1_wakeup.py`：新增 7 用例（龄期阈值、status
  过滤、自身回执忽略、退避重叫、标读停止、agent-log 留痕、全局冷却去重），
  夹具 `write_receipt` 支持 status/龄期。
- `scripts/tests/test_crew_guard.py`：配置默认值与夹取断言同步。

## 验证
- 定向测试：`test_2232_t76_c1_wakeup.py` Ran 30 OK；`test_crew_guard.py`
  Ran 192 OK；`test_2217_fb039_wake_on_receipt.py` 27 OK；
  `test_2228_fb057a_fast_wake_diff_edge.py` 7 OK；`test_t86_wake_compact.py` 5 OK；
  `test_2234_wakemode.py` 22 OK；`test_2221_stuck_detect.py` 29 OK；
  `test_t47_wake_reliability.py` 22 OK（234.7s，最终代码复跑）；
  `test_2214_guard_presence.py` 13 OK（4 skipped）；`test_2215_t37_focused_guard.py`
  23 OK；`test_2234_guard_helm_exit.py` 13 OK；`test_2234_guard_zero_arg.py`
  12 OK；`test_s11a_guard_split.py` 4 OK。
- 静态：`python3 -m py_compile scripts/crew-guard.py` OK；
  `python3 scripts/crew-guard.py --help` rc=0；
  `crew-lint.py` ok、`--purity` ok、`--strict-links` ok。
- 完整链路模拟（夹具，5 条未读 done 回执）：

```text
== 5 条未读 done 回执（龄期 10 分钟）==
[第1轮] t=1000000 notify=1
[第2轮(+5min 退避内)] t=1000300 notify=1
[第3轮(+10min 退避期满)] t=1000900 notify=2
== 全部标读 ==
GUARD-LOG: 未消费唤醒（helm helm-e2e）：5 条回执已核收，停止重叫
[第4轮(标读后)] t=1001600 notify=2
== agent-log 片段 ==
{"action": "wake-receipt", "agent": "helm-e2e", "receipt_id": "e2e-receipt-0", "count": 5, "ageMinutes": 10, "outcome": "wake-file"}
{"action": "wake-receipt-skip", "agent": "helm-e2e", "receipt_id": "e2e-receipt-0", "reason": "backoff", "nextInSeconds": 300}
{"action": "wake-receipt", "agent": "helm-e2e", "receipt_id": "e2e-receipt-0", "count": 5, "ageMinutes": 25, "outcome": "wake-file"}
{"action": "wake-receipt-clear", "agent": "helm-e2e", "cleared": 5}
```

复跑入口：`python3 scripts/tests/test_2232_t76_c1_wakeup.py`

## 风险
- 退避 skip 按每条回执各记一行（5 条未读时每退避期 5 行）；不按轮刷屏。
- 叫醒后与空闲兜底共享 `wakeCooldownMinutes` 冷却；状态变化增量已持久化，
  冷却期满补发，不丢失。
- 龄期回执 `ts` 不可解析时按已到龄处理（宁叫不漏）；无 ts 的旧回执会立即叫。

## 未竟项
- 按工单边界：未安装、未重启 guard、未合并、未 push、未跑全量。
