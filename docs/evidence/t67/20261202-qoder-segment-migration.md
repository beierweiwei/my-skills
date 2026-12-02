# T67 收口：qoder 审批数据链迁移到 segment 事件

- 任务：T67（`backlog:T67`）收口——通用检测取消，只修 qoder 旧数据链
- 日期：2026-12-02
- 工位：crew-builder-t67（claude，`slice/t67-approvals`）
- 边界：仅本 worktree 提交；未安装、未重启 guard、未合并、未 push

## 改动

| 文件 | 内容 |
|---|---|
| `scripts/crew_approvals.py` | 新增 segment 适配：解析 `permission.requested` / `permission.resolved`，按 `tool_call_id` + `seq/ts` 配对；segment 有权限事件即以其为准，无事件/不可读回退旧 `[permission-ask]` 日志；缺 session 时 pid → run_id → 同名 segment；CLI 支持 `.jsonl` 段文件 |
| `scripts/tests/test_t67_approval_segment.py` | 10 个用例：未解决/已解决/乱序多请求/坏行/不可读 fail-soft/segment 优先/旧日志回退/pid 映射/CLI rc |
| `scripts/tests/fixtures/approval-segment-20261202.jsonl` | 脱敏 segment 夹具（真实事件字段，无敏感内容） |

未改 guard 叫醒逻辑、未加 pane 兜底、未改注入阻断策略；文档头删除 claude transcript TODO，写清 claude 由 T154 源头治理、不做 exact 检测。

## 验证（命令 → 结果）

| 检查 | 命令 | 结果 |
|---|---|---|
| 新增用例 | `python3 scripts/tests/test_t67_approval_segment.py` | 10 tests OK |
| 既有审批回归 | `python3 scripts/tests/test_2221_stuck_detect.py` | 29 tests OK |
| 既有审批残留回归 | `python3 scripts/tests/test_2228_fb054_approval_residual.py` | 11 tests OK |
| 函数长度 | `python3 scripts/tests/test_s12f_function_lengths.py` | 1 test OK（无 >80 行函数） |
| lint 默认 | `python3 scripts/crew-lint.py` | ok (29 files) |
| lint 纯净度 | `python3 scripts/crew-lint.py --purity` | purity ok (115 files) |
| lint 链接 | `python3 scripts/crew-lint.py --strict-links` | ok (29 files) |
| py3.14 入口 | `python3.14 scripts/crew_approvals.py scripts/tests/fixtures/approval-segment-20261202.jsonl` | rc=0，输出 pending 2 条 |

## 真实 qoder 会话只读回放（脱敏）

样本：crew-orchestrator 2026-11-10 会话 segment（真实文件，只读）。

| 版本 | 输入 | 结果 |
|---|---|---|
| 改前（HEAD 旧实现） | 真实 segment | `pending: []`（只找 `[permission-ask]`，段内 0 命中） |
| 改后 | 真实 segment | requested=9 / resolved=579，`parsed_events=True`，pending=0（全部已解决） |
| 改前（HEAD 旧实现） | 从真实 segment 脱敏截取、移除 1 条 resolve 的副本 | `pending: []`（漏检） |
| 改后 | 同上脱敏副本 | pending=1（`call_00_2EAk2Coo8hM4IxsghOKm4566`，tool=AskUserQuestion） |

说明：脱敏副本仅保留 `ts/seq/type/tool_call_id/tool_name`，未打印或落盘任何命令/提问正文；真实回放只统计计数与字段名。

## 复跑

```bash
# 新增与既有审批测试
python3 scripts/tests/test_t67_approval_segment.py
python3 scripts/tests/test_2221_stuck_detect.py
python3 scripts/tests/test_2228_fb054_approval_residual.py

# 真实 segment 人工抽查（只读）
python3 scripts/crew_approvals.py ~/.qoder-cn/logs/sessions/*/*/segments/<segment>.jsonl
```
