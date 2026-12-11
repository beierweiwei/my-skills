#!/usr/bin/env python3
"""编排值守（guard）：待办存在且无在跑 worker 时，连续 2 轮后叫醒总舵。

正常路径零 stdout；事件与异常写 <crew-dir>/guard.log。
单实例锁：<crew-dir>/guard.lock（第二实例静默退出）。
叫醒：优先 `herdr agent prompt <helm>`；总舵 pane 聚焦（T37：按 agent 的 pane_id
查 `herdr pane list` 的 focused）或聚焦状态无法判定（fail-safe）时改为写
<crew-dir>/guard.wake + Herdr 通知。每 5 分钟顺带执行 plan-status.py --write；
叫醒时执行 plan-status.py --check-fresh 并把结果带进叫醒消息。
叫醒统一走 inject（`interrupt`）：每 120s 一轮，忙/安全门（working、审批中、
聚焦且输入区非空、聚焦未知）不注入，延后到下一轮；空闲即注入。旧配置
`wakeMode: notify|silent` 按 interrupt 执行并在 guard.log 记一次迁移告警；
非法值同样 fail-safe 到 interrupt。blocked/等待审批恒注入，不受配置影响。
guard.wake 首行 `generated_at: <ISO8601 Z>`（兼容旧格式裸 ISO 首行）；超过 2h
（7200s）或首行无法解析的遗留 wake 在每轮开始时删除并记 guard.log（fail-safe），
新鲜文件保留不动；T47 起过期不再只删——同时发 herdr 通知并按既有跨项目通知
契约（`kind=notification` / `notification_id`，收件人 helm，可 `notify --ack`
闭环）落 inbox，正文带真实 wake 正文首行与生成时间，同内容幂等去重；wake 读写
异常不中断值守。

待办口径（decisions §1）：
- 活跃流 plan 中 Phase Status ≠ complete 的未勾选 `[ ]`（排除含 ⏸ / 待 Captain / 留 Captain）；
- portfolio Backlog 的 T 行按 `backlog_doc` 状态词表（设计 v0.7 §7.1）分桶：
  仅 todo 进待办；paused/blocked/review/done 等不叫醒（映射见 `_parse_backlog`）；
- T104：词表含 🔁（返工/并入）、❌/🔴（失败/阻塞）、待排期；未知形态同一状态
  只告警一次；状态变化增量补发前与当前快照对齐，已完成/旧状态不重复带出；
- T161：口语排队词 等排期/等窗口/等批 与 待排期/下批/待窗口 同义（唯一词表在
  backlog_doc）；等批准/等批示/等批复 仍归 Captain 侧，不按排队吞掉；
- 已完成 Phase 的残留 `[ ]` 只记日志，不叫醒。
在跑口径（T130 起三源同刻，唯一实现在 `crew_workers.py`）：Herdr
agent_status == working + `<crew-dir>/runs/` 存活注册 + 非 working 在途工位
（done/idle 但 pane 后台 shell 仍在跑 / 有未消费回执 / prompt-queue 有在途任务）；
任一项命中即不算空闲，读不到状态标 unknown 不默认 idle。空闲叫醒与 `crew-workers.py`
共用同一判定，总舵回答「有无工位在跑」必须现场跑该命令。`runs/` 存活注册
（`crew-claude.py run` 写入；死 pid/坏 JSON/缺 pid 忽略并记日志；存活注册需进程
身份/年龄核验——cmdline 不含 crew-claude 视为 pid 复用、按死删除，cmdline 不可读
且 started_at >24h 忽略并保留取证，缺 started_at 按存活计入 fail-safe），排除
总舵自身与 Captain*；blocked 单独叫醒。
cwd 隔离：统计 cwd 在本仓或 `git worktree list --porcelain` 列出的 linked worktree
内的 agent，以及 `dispatch-agents.json` 托管（按 pane/名字命中，role=helm 除外）
的工位——dispatch 可把切片工位启在外部仓 worktree，只看 cwd 会误报「无在跑」；
外部项目（其他仓）的非托管 agent 不参与 running/blocked/快速叫醒。cwd 缺失或
不可解析时沿用旧口径包含（无法确认归属时不改变既有行为）。
快速叫醒（FB-057①）：完成差集边沿——任一 worker 从 working 消失（herdr 或
claude runs 口径，探针排除）即叫醒核收，不要求全部转 idle、不要求有待办；
受全局冷却 `guard.wakeCooldownMinutes`（默认 10 分钟）；T47 起被冷却吞掉的
边沿不再丢弃——持久化到 `<crew-dir>/guard.wake_queue.json` 待发队列，冷却
期满补发一次（跨重启/跨夜保留，按 worker+completion_seq 去重）；工位重新开工
则视为过期移除；不受 pending 心跳间隔压制；消息带完成名单与核收指引。
T140 补强：fast_wake 边沿一律先入队（含 blocked/等待审批并存与早退通道）；补发前
按 inbox 游标与任务起点核对消费——已消费丢弃留痕，无法判定照常补发但保留队列
待再核；待发边沿不受全局冷却门限制，重复叫醒轮（blockedRepeat < wakeCooldown）
也能按期带出；任一叫醒通道仅在正文覆盖时出队（blocked/审批轮未到期边沿留到
nextAt）。
T141 停滞重投：注册表托管的 worker 处于 done、本任务无「工作回执」、`completion_seq`
连续 `STALL_MIN_SECONDS`（180s）未变时，自动重投「继续执行」（最多 2 次，间隔同
阈值）；仍未响应则 notify 升级一次并停止。T143：首注入后的第一条回执＝首报，
只认 commit 或非证据路径 changed_files（报告类 evidence 不在首报生效，真实首报
会把首报文件写进证据目录）；首报之后的回执按收紧判据——status=done 且 commit/
非证据 changed_files，报告类 kind（review/audit/scout/investigation/ops）的
evidence 须落在项目 docs//.planning/ 内且存在才计交付；无标记的 qoder/opencode
旧派单沿用证据优先（claude 自 2.2.44 起首注入即带标记）；最近回执 blocked/
captain 的工位不催（P2-3）。
重投前复用未消费唤醒的聚焦/审批安全门（被延后不注入、不耗重试），审计落
agent-log（stall-detect/skip/inject/escalate）。新输出/working/编排角色及有
排队派单的工位不介入；状态进程内记忆，重启保守重计时。
interrupt 档补发注入失败时按 `guard.pendingHeartbeatMinutes` 心跳重试，3 次仍
失败按通知契约落 helm inbox 兜底并停止重试，不单次失败后静默。
blocked 年龄与重复叫醒：按 agent 身份（name，缺省 pane_id）记录首次 blocked 时间；
首次叫醒沿用全局冷却（`guard.wakeCooldownMinutes`，默认 10，夹取 1–240）；仍 blocked
且距该 agent 上次 blocked 叫醒 ≥ config `guard.blockedRepeatMinutes`（默认 15，夹取
1–240）再叫醒，该重复叫醒不受全局冷却压制；blocked 累计 ≥
`guard.blockedGraceMinutes`（默认 30，夹取 1–240）时叫醒消息提示「按 R6 处置
（re-task / close / escalate），应关闭工位或升级 Captain」；guard 不自动关闭/杀
agent；agent 不再 blocked 或消失即清除年龄。
等待审批（awaiting_approval）：qoder worker 等待权限对话框时 herdr 仍算 working，
guard 另有「卡住」来源——`crew_approvals.pending_approvals` 从 qoder run 日志按
callId 配对 `[permission-ask] prompt/settle`，未闭合且年龄 ≥
`guard.approvalWaitMinutes`（默认 15，夹取 1–240）即叫醒；重复叫醒按
agent+callId 去重，间隔 `guard.approvalRepeatMinutes`（默认 30，夹取 1–240）；
≥ `guard.approvalGraceMinutes`（默认 60，夹取 1–240）附「A 人工批准 / B 关闭重派
（close + 新 start）/ C 继续等待」建议；≥ `guard.approvalMaxAgeMinutes`（默认 240，
夹取 1–1440）停止重复并记日志。安全矩阵：helm 自身有未闭合审批时只写 guard.wake +
通知、不注入；绝不向等待审批的 worker pane 注入任何文本/按键；不自动 close。
周期心跳：pending 且真 idle（无 working/blocked/awaiting_approval）持续时，按
`guard.pendingHeartbeatMinutes`（默认 15，夹取 1–240）重复叫醒，仍受全局冷却约束；
与 blocked/awaiting_approval 同轮只发一条叫醒（reason 合并）。
空闲兜底（2.2.26 T63，2.2.31 改版）：无待办、无在跑、无卡住且总舵 idle/done 时，
`guard.idleWakeRounds=0`（默认）走状态变化驱动——仅兜底盲区两桶（Backlog 暂停
⏸/⛔ 与排队到期）逐轮集合 diff（指纹落 <crew-dir>/guard.state.json，跨重启
可比较），变化 → 下一轮叫醒一次只含增量；无变化完全静默（guard.log 每 30 轮
存活心跳行）；被全局冷却吞掉的增量持久化、冷却期满补发一次；⏸ 排队条目文本含
YYYY-MM-DD 且今天 ≥ 到期日视为变化（一次性叫醒）。`idleWakeRounds>0` 恢复旧口径：
安静期连续 N 轮报平安 + Backlog 全量清单（不含已完成；可派/⏸ 排队/⏸ 待外部/⛔
阻塞全列），受全局冷却去重、触发后计数清零，总舵 working/blocked/缺失不累计。
Backlog ⏸ 两态（AMEND）：含外部条件语义
（待 Captain/待 C/留 Captain/待拍板/待评审/待授权/待批/待定/等批准）→ 暂停桶
「⏸ 待外部」不计待办；其余 ⏸（排队/定时语义：待排期/下批/待窗口/等排期/等窗口/
等批/评估中/攒批/排队）→ 暂停桶「⏸ 排队」（文本带阻塞列全文），计入待办数据但不
触发即时叫醒。
自动交接：每轮读总舵 pane 的 `ctx Nk/1M`（T119：先读 statusline 原子写的
<crew-dir>/ctx/<session>.json，未命中再走多源长窗口：recent×3 → visible →
detection → recent，总延迟 ≥4s，失败落 <crew-dir>/guard.ctxfail-<pane>.txt 快照；
不可观测按「连续 3 轮 / 近 10 轮 ≥3 次 / 最后已知 ctx ≥ 阈值」告警，30 分钟去重、
持久化 guard.state.json 跨重启保留，恢复后复位，告警/预警写 <crew-dir>/guard.ctxalert.json
（T117：pane 键控多条目、过期/失联归档）留痕），
兼容小数与百分比（`ctx 75.4k/1M`、`ctx 62.3%`）；pane 先按 agent 名解析，
名字缺失/漂移时回退 <crew-dir>/dispatch-agents.json（按名或最近 role=helm 条目反查，
反查关系不可解释时 fail-safe），解析不到则 fail-safe 不动作。按 config
`helm.ctxWarn`（默认 0.40）/`helm.ctxHandoff`（默认 0.60）写 <crew-dir>/guard.handoff
并通知；≥交接阈值一次性新建 tab/扁平递增继任（`helm-<slug>-r<seq>`，T230）/首报后
关旧 pane 与旧 tab；关闭失败入 <crew-dir>/guard.cleanup.queue 有界重试（T230）。
`tab create` 后按 pane list 校验新 tab pane 数=1，多出的明确空 pane 经
`dispatch pane close` 关闭并记 guard.log（FB-038）；取数/关闭失败只告警不中断交接。
旧舵一律按 handoff `old` 身份判定，working 不杀；继任缺失/blocked/unknown 或旧舵
持续未收口连续 HANDOFF_STALL_ROUNDS 轮后记 failed 并通知人工；继任已产出首报/回执
即视为接手（blocked 除外，旧舵保留；idle 属可达，不累计失败轮次，长窗提醒一次；
FB-104），首报时间写 handoff `firstReportAt`/`firstReportSec` 与 agent-log（T230）；
failed 后先按 startedAt 基准的回执自愈，其次按 registry 唯一现役自愈（T230），
仍不可判定才按 config helm 有界重试（仅首报等待阶段且失败继任已不在册）。交接操作前以 oldPane
反查 pane/tab（pane list 权威、agent list 兜底，FB-045）：oldTab 缺失/不一致以反查为准
并写回 handoff；反查不到（pane/agent 消失）不按未验证 oldTab 操作。交接完成（phase=done）后
继续监控继任总舵，不因 done 永久短路；并对残留旧 helm 做一次有界回收（idle/done 且
非现役/非聚焦/非白名单才关，handoff `reclaim` 标记幂等）。每 REAPER_EVERY_ROUNDS 轮
调用 `crew-reaper.py --apply --json`，失败只记日志不阻断值守（D-7）。交接启动前先执行
`plan-status.py --rotate --apply --keep ROTATE_KEEP`（默认 10）归档 progress；
rotate 失败或异常只写 guard.log 告警，继续原交接流程（不阻断、不回落 split）。
回执返工提醒：每轮扫描 <crew-dir>/inbox/*.json 中带 `task` 的回执并分组，
同一 task ≥3 条时写一行 guard.log「返工提醒」（同一进程每 task 只记一次）；
不叫醒、不改 plan、不阻断、不删回执；--once --json 输出 `rework` 数组。
helm 未读回执叫醒（T148/FB-096）：每轮扫 helm 收件箱，未读且
status ∈ {done,blocked,captain}、龄期 ≥ `guard.helmReceiptWakeMinutes`（默认
5，夹取 1–60）、非 helm 自身发出的回执，在总舵 idle/done 时注入叫醒；
注入内容附 ≤2KB 回执摘要（T209，`guard.wakeDigest` 可关）。按 receipt_id
成功注入一次即止；安全门延后/失败保留 pending，下一轮继续重试，不设退避
或冷却；回执标读后停止。叫醒/延后/停止均落 agent-log
（`wake-receipt` / `wake-receipt-defer` / `wake-receipt-clear`）。
连续 content 强制兜底（T219）：qoder 聚焦空输入偶被误判 content 时，guard 在
存在待送达叫醒（helm 未读回执 / pending_idle / due_edges / ctx 告警）且目标聚焦
的前提下每轮独立采样 helm 输入区；连续 `guard.focusedContentFallbackRounds`
（默认 10，interval=120 → 约 20–25 分钟）均判 content 且审批/working 等安全门
全过时，先写 guard.wake 保底，再 `herdr pane send-keys <pane> ctrl+a ctrl+k`，
读屏确认 empty 后注入叫醒。仅 `outcome=prompt` 清零；清空后注入失败持久化
retry_pending 绕过冷却重试，连续 3 次失败暂停（TTL 或下个待办 episode 恢复）。
状态文件 `guard.content_streak.json`；首版仅 qodercli，审计只落长度/哈希。

用法：
  python3 scripts/crew-guard.py                 # 零参数长驻：helm 取配置
                                                # helm.agentName（缺省派生），120s 一轮
  python3 scripts/crew-guard.py --once          # 单轮（测试/人工抽查）
  python3 scripts/crew-guard.py --root <仓根> --helm <agent名> --crew-dir <目录>
                                                # 以上参数均可选，仅排障/换舵时显式覆盖

兜底：建议另配 30–60 分钟 cron 只检查 guard 进程存活（如 pgrep -f crew-guard.py），
本脚本不自动创建 cron。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable

sys.dont_write_bytecode = True  # 不在项目 scripts/ 留 __pycache__
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:  # 审批等待检测器缺失时仍保留旧值守能力（fail-soft，启动不崩）。
    from crew_approvals import pending_approvals  # noqa: E402
except Exception:  # noqa: BLE001
    pending_approvals = None
from crew_paths import CrewPathsError, crew_dir as resolve_crew_dir  # noqa: E402
import crew_identity  # noqa: E402  # T199：收件人解析唯一实现
import crew_gitops  # noqa: E402  # worktree roots 唯一实现
import crew_util  # noqa: E402  # ctx 解析 / 原子写唯一实现
import plan_doc  # noqa: E402  # plan 文档解析唯一实现
import backlog_doc  # noqa: E402  # Backlog 状态词表/表解析唯一实现（v0.7 §7.1）
import herdr_cli  # noqa: E402  # herdr 调用/解析唯一实现
import crew_workers  # noqa: E402  # T130：在跑工位三源判定唯一实现
import helm_agent_name  # noqa: E402  # T102：换舵写 helm.agentName（唯一实现）
import crew_prompt_box  # noqa: E402  # 聚焦且输入区空才注入（唯一检测实现）
import guard_core  # noqa: E402  # 检测规则唯一实现
import guard_wake_digest  # noqa: E402  # T176：叫醒聚合缓冲唯一实现
from plan_digest import BOOT_BUDGET_ITEMS  # noqa: E402  # T107：读取预算唯一措辞
from crew_util import ANSI_RE, CTX_RE, parse_ctx_k  # noqa: E402,F401

PHASE_RE = re.compile(r"^### Phase\s+\d+\s*[:：]\s*(.+?)\s*$")
STATUS_RE = re.compile(r"\*\*Status:\*\*\s+(pending|in[ _]progress|complete)")
TODO_RE = re.compile(r"^\s*-\s*\[\s\]\s*(.+)$")
PAUSE_MARKS = ("⏸", "待 Captain", "留 Captain")
WRITE_INTERVAL_SECONDS = 300
# T83：feedback 长期未转 T 提醒阈值（天）；每进程每 FB 只记一次 warn。
FEEDBACK_STALE_DAYS = 7
# 存活 claude 运行注册的进程身份/年龄核验（互检建议-2）：pid 复用按死处理
CLAUDE_PROCESS_MARKER = "crew-claude"
CLAUDE_RUN_MAX_AGE_SECONDS = 24 * 3600
# os.kill 的 pid_t 为 32 位有符号；超出范围（如 2**63）报 OverflowError，按无效 pid 处理
PID_MAX_VALID = 2 ** 31 - 1
# 交接启动前 progress 轮转保留条数（与 plan-status.py --rotate 默认一致；显式常量便于审计）
ROTATE_KEEP = 10
PROBE_NAME_PREFIXES = ("s9-", "probe-", "test-")
DEFAULT_CTX_WARN = 0.40
DEFAULT_CTX_HANDOFF = 0.60
# 交接等待有界：继任缺失/blocked/unknown，或旧舵持续未收口满 N 轮
# → phase=done result=failed（idle 属可达不累计，FB-104）
HANDOFF_STALL_ROUNDS = 3
# FB-104/T162：failed 后按 config helm 自动重试上限（不含首次尝试）；防无限
# 新建继任/重复通知，达上限后停手等人工。
HANDOFF_MAX_RETRIES = 2
# P2-4：继任 idle 无首报时判定口径不变（可达），长窗后提醒人工一次，防
# prompt 丢失导致交接无限挂起（120s × 15 = 30 分钟）。
HANDOFF_IDLE_REMIND_ROUNDS = 15
# D-7：guard 每 N 轮调用一次 crew-reaper（--apply --json）；失败只记日志不阻断
REAPER_EVERY_ROUNDS = 15
# 残留回收白名单：Captain 个人窗口 / 流程优化专用 tab 不自动关
RECLAIM_WHITELIST_PREFIXES = ("Captain·", "流程优化·")
# T230：herdr agent 名硬约束 `[a-z][a-z0-9_-]{0,31}`（≤32 字符）。
# 旧实现每代在现名后追加 `-2`，深层名超长触发 invalid_agent_name。
HERDR_AGENT_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
HELM_NAME_MAX = 32
# 旧代名尾部代际段：`-15-1-4-11-b3-2`、`-r3`；用于迁移期取扁平基准名。
LEGACY_HELM_SUFFIX_RE = re.compile(r"(?:-(?:\d+|[a-z]\d+))+$")
HELM_NAME_SEQ_FILE = "helm.name-seq"
# T230 P1-1：failed 自愈只接受健康继任；blocked/unknown/审批中保持 failed。
SELF_HEAL_HEALTHY_STATUSES = ("idle", "working")
# T230：旧 tab/pane 关闭失败队列（JSON，key=kind:target，幂等）。
CLEANUP_QUEUE_FILE = "guard.cleanup.queue"
CLEANUP_MAX_ATTEMPTS = 3
CLEANUP_QUEUE_MAX_ITEMS = 20
CLEANUP_QUEUE_TTL_SECONDS = 7 * 24 * 3600
HELM_TAB_LABEL_MARK = "总舵"
# 创建阶段失败的 newPane/newTab 是孤儿资源；其它失败步骤下继任可能仍可用，提示保留。
HANDOFF_CREATE_FAILURE_STEPS = ("tab create", "dispatch start", "dispatch prompt", "state")
DEFAULT_TAB_LABEL = "总舵"
RETRO_SECTION = "流程反馈（复盘信箱）"
RETRO_OPEN_STATUS = "待复盘"
RETRO_MARKER_NAME = "retro.wake"
RETRO_FILE_RE = re.compile(r"^retro-(\d{8})\.md$")
DEFAULT_RETRO_PERIOD_DAYS = 7
DEFAULT_BLOCKED_REPEAT_MINUTES = 15
DEFAULT_BLOCKED_GRACE_MINUTES = 30
BLOCKED_MINUTES_MIN = 1
BLOCKED_MINUTES_MAX = 240
# awaiting_approval（等待权限对话框）阈值：分钟，全部可经 orchestration.json 覆盖。
DEFAULT_APPROVAL_WAIT_MINUTES = 15
DEFAULT_APPROVAL_REPEAT_MINUTES = 30
DEFAULT_APPROVAL_GRACE_MINUTES = 60
DEFAULT_APPROVAL_MAX_AGE_MINUTES = 240
APPROVAL_MAX_AGE_MAX = 1440
# pending 真 idle 周期心跳与全局叫醒冷却（原硬编码 600s 配置化）。
DEFAULT_WAKE_COOLDOWN_MINUTES = 10
DEFAULT_PENDING_HEARTBEAT_MINUTES = 15
# T176：普通叫醒按窗口聚合成一条 digest（多事件合并，不逐条叫）。
DEFAULT_WAKE_DIGEST_MINUTES = 5
# 0 = 关闭聚合（立即叫醒，兼容既有夹具/回退）；1–60 为聚合窗口分钟数。
WAKE_DIGEST_MINUTES_MIN = 0
WAKE_DIGEST_MINUTES_MAX = 60
# T148/FB-096：helm 未读回执叫醒。回执龄期达到阈值才叫（避开正常回合间隙），
# T209：按 receipt_id 成功注入一次即止；pending 每轮重试，不设退避/冷却。
# 龄期阈值可经 orchestration.json 的 guard.helmReceiptWakeMinutes 覆盖。
DEFAULT_HELM_RECEIPT_WAKE_MINUTES = 5
HELM_RECEIPT_WAKE_MINUTES_MIN = 1
HELM_RECEIPT_WAKE_MINUTES_MAX = 60

HELM_RECEIPT_WAKE_STATUSES = ("done", "blocked", "captain")
# T208：叫醒统一 inject。wakeMode 仅接受 interrupt；旧值 notify/silent 与非法值
# 一律按 interrupt 执行，guard.log 记一次迁移告警（不再有 30 分钟兜底注入）。
DEFAULT_WAKE_MODE = "interrupt"
WAKE_MODES = ("interrupt",)
# T209：叫醒注入附带 ≤2KB 回执摘要；inbox 仍为真源，摘要只作提醒。
DEFAULT_WAKE_DIGEST = True
# P1-1：同一延后状态（集合+原因）最多每 10 分钟记一次 audit/guard.log。
WAKE_DEFER_LOG_MIN_SECONDS = 600
WAKE_DIGEST_MAX_BYTES = 2048
WAKE_DIGEST_SUMMARY_BYTES = 80
WAKE_DIGEST_EVIDENCE_BYTES = 60
WAKE_DIGEST_IDS_BYTES = 400
# D7 2026-11-28 / T132：目标 pane 聚焦且输入区为空才注入（独立全局开关，默认开；
# 不复用/新增 wakeMode 语义）。判定实现唯一在 crew_prompt_box。
DEFAULT_FOCUSED_EMPTY_INJECT = True
# 2.2.26 T63 空闲兜底叫醒：连续 N 轮全仓安静（无 pending/无在跑/无卡住）且 helm
# idle/done → 报平安 + Backlog 全量清单（含 ⏸ 条目）。2.2.31（guard-noise 流）：
# 默认 0＝状态变化驱动接管（盲区两桶 Backlog 暂停/排队到期指纹 diff，安静期变化
# 才叫醒一次只含增量，无变化完全静默）；>0＝恢复旧口径（安静期固定轮次报平安）。
DEFAULT_IDLE_WAKE_ROUNDS = 0
IDLE_WAKE_ROUNDS_MAX = 240
# 2.2.34 工单 13：连续 N 轮找不到 --helm agent → 记日志并以 rc=0 退出，防长期
# 空转；任一轮找到即清零；换舵窗口（guard.handoff phase=warn/started）豁免。
# 夹取 1–60；非整数非法值 fail-safe 到 3 并记日志。
DEFAULT_HELM_MISSING_ROUNDS = 3
HELM_MISSING_ROUNDS_MIN = 1
HELM_MISSING_ROUNDS_MAX = 60
# T219：qoder 聚焦空输入被误判 content 时，guard 每轮独立采样。连续 N 次 content
# （默认 10，interval=120 → 约 20–25 分钟）且安全门全过时，强制清空输入框并注入
# 叫醒；失败路径见 retry_pending/暂停。首版仅 qodercli。
CONTENT_STREAK_FILE = "guard.content_streak.json"
# T226 P2-4：degraded/unknown 升级通知独立去重（不污染 streak，也不因无 streak 重发）。
DEGRADED_NOTIFY_FILE = "guard.degraded-notify.json"
DEFAULT_CONTENT_FALLBACK = True
# T226：默认不做「按轮次提前清空草稿」；0 = 关闭，可信 content 等 1h 强制注入。
DEFAULT_CONTENT_FALLBACK_ROUNDS = 0
CONTENT_FALLBACK_ROUNDS_MIN = 3
CONTENT_FALLBACK_ROUNDS_MAX = 60
DEFAULT_CONTENT_CLEAR_RETRIES = 2
CONTENT_CLEAR_RETRIES_MAX = 3
DEFAULT_CONTENT_STREAK_MAX_GAP = 360
CONTENT_STREAK_GAP_MIN = 120
CONTENT_STREAK_GAP_MAX = 1800
CONTENT_FALLBACK_SUPPORTED_AGENTS = ("qodercli",)
CONTENT_FALLBACK_CLEAR_KEYS = ("ctrl+a", "ctrl+k")
# T226：degraded/unknown 兜底逐方法尝试，逐次读屏校验；记录方法与耗时。
DEGRADED_CLEAR_METHODS = (("ctrl+a", "ctrl+k"), ("ctrl+u",))
# 连续 3 次清空/注入失败后的暂停窗；下一个 wake_pending episode 或 TTL 到期恢复。
CONTENT_FALLBACK_PAUSE_SECONDS = 3600
CONTENT_FALLBACK_MAX_FAILURES = 3
# T226：wake_pending 下连续无法注入（content/degraded/unknown/clear-failed/读屏
# 不可用）累计达到阈值 → 最后一次 best-effort 清空后强制注入。跨 guard 重启
# 用 first_blocked_at 续算；成功送达或 pending 消失清零。默认 3600s，可配置。
DEFAULT_FORCE_INJECT_AFTER_SECONDS = 3600
FORCE_INJECT_AFTER_MIN = 60
FORCE_INJECT_AFTER_MAX = 86400
# T226：degraded/unknown 是「不可信读屏」，清空兜底失败后短退避 300–600s，
# 不复用 content 兜底的 1h 暂停。
DEFAULT_DEGRADED_BACKOFF_SECONDS = 480
DEGRADED_BACKOFF_MIN = 300
DEGRADED_BACKOFF_MAX = 600
# 2.2.31 状态变化驱动：指纹/待补发增量落 <crew-dir>/guard.state.json（原子写，
# 跨进程/重启可比较）；安静期每 30 轮写 guard.log 存活心跳行（存活证明=看板 mtime
# 300s 心跳 + 本心跳行 + doctor pid 判活，不新建 cron）。
IDLE_CHANGE_STATE_FILE = "guard.state.json"
IDLE_CHANGE_STATE_VERSION = 1
IDLE_HEARTBEAT_EVERY_ROUNDS = 30
# 2.2.32/T76/B2 未消费唤醒桶：idle/done 工位名下有未消费回执/被拒派单时，guard
# 注入固定消费模板（只清单拼接，禁自由文本）。minIdleSeconds=300：CASE 实测
# 6 次 40+ 分钟空转，5 分钟避开正常回合间隙；队列/重试上限（S2）防风暴，重试
# 3 次失败升级通知后不再注入；状态持久化 guard.state.json unconsumedWake 键
# （S1：旧文件无该键视为空队列，跨重启恢复）。
# P1/B2 补口：`to == helm` 的未读回执不再因 helm 被排除而永远「无在册归属」——
# 总舵 idle/done 时作为叫醒理由走 `_wake`（_wake 聚焦/审批矩阵不变），
# 同一回执只叫一次。
UNCONSUMED_MIN_IDLE_SECONDS = 300
UNCONSUMED_QUEUE_MAX = 20
UNCONSUMED_RETRY_MAX = 3
UNCONSUMED_LOG_WINDOW = 400
UNCONSUMED_WAKE_TEMPLATE = (
    "[guard 未消费唤醒] 你名下有 {count} 项未消费回执/被拒派单：\n{items}\n"
    "请运行 `python3 scripts/crew-msg.py ls --unread` 消费并处置；"
    "被拒派单明细见 <crew>/agent-log.jsonl 的 result=refused 行"
    "（重投：`dispatch.py prompt --message-file <文件>`）。")
# T141：工位接单后停滞——done 且本任务无回执、completion_seq 连续
# STALL_MIN_SECONDS 未变（无新输出）→ 重投「继续执行」最多 STALL_RETRY_MAX 次；
# 仍未响应则 notify 升级一次，不无限重投。有回执/输出变化/working/编排角色不介入。
STALL_MIN_SECONDS = 180
STALL_RETRY_MAX = 2
STALL_REINJECT_TEMPLATE = (
    "[guard 停滞重投] 你的工位处于 done、本任务尚无回执且输出未变化，"
    "请直接继续执行工单：工单要素已明确则直接实施，不等待二次确认；"
    "禁止使用交互式选择框、提问工具或「请确认后继续」式等待，"
    "遇阻立即停止并按 blocked 回执（--missing 写清事实/授权/数据/环境）上报总舵。"
    "完成后按 R2 回执（`python3 scripts/crew-msg.py write ...`）。")
# ⏸ 排队条目到期语义（要件 5）：文本中 YYYY-MM-DD 取最小值为到期日，今天 ≥ 到期日
# 视为状态变化触发一次性叫醒。
DUE_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
# FB-054（2.2.28 S0 裁定，不得改数）：①agent idle/done 即视为审批结束、从卡住
# 集合移除（只在 guard 叫醒判定层；crew_approvals 公共返回不动）；超龄残留按
# 30 分钟记去重日志（与 approvalRepeatMinutes/blockedGraceMinutes 同量级）。
APPROVAL_RESIDUAL_MINUTES = 30
# B2：callId 形态异常只标注不抑制（保守性不倒退）；正常形态 = call_ 开头且
# 紧跟数字（call_01 / call_00_<随机> 均合法，call_x 为日志侧产物）。
CALL_ID_NORMAL_RE = re.compile(r"call_\d")
# T69②（2.2.28 Captain 口径，与 dispatch.py 同值同清单）：worker ctx 扫描阈值——
# >40% 收进 reason（唤醒只留原因，动作见 ctxalert/派单门）。helm 由 _excluded
# 排除；firstmate 纳入扫描（T169/FB-106），阈值读 helm.ctxWarn/helm.ctxHandoff
# （默认 0.40/0.60，`>=` 语义、等值先判 handoff），告警写独立 kind=firstmate_ctx。
WORKER_CTX_COMPACT = 0.40
WORKER_CTX_REBUILD = 0.60
# T192/FB-124：worker 开工前 ctx 预警线（可配 guard.preEditCtxWarn）。
DEFAULT_PRE_EDIT_CTX_WARN = 0.40
PRE_EDIT_CTX_WARN_MIN = 0.05
PRE_EDIT_CTX_WARN_MAX = 0.95
# T114（FB-084）：ctx 读取失败告警——多源长窗口读取在 crew_util.read_ctx_k；
# 失败计数持久化 guard.state.json（跨重启保留），触发条件满足任一即告警：
# 连续 3 轮 / 最近 10 轮失败 ≥3 次 / 任一失败且最后已知 ctx ≥ 阈值（临近交接线
# 一次都不放过）。同 pane 30 分钟去重，恢复可读后计数复位。
CTX_FAIL_ALERT_ROUNDS = 3
CTX_FAIL_WINDOW = 10
CTX_FAIL_WINDOW_COUNT = 3
CTX_FAIL_ALERT_DEDUPE_SECONDS = 1800
# T114 round-2：告警/预警落独立 `guard.ctxalert`（不占用 guard.wake 单槽，
# 避免顶掉未消费的新鲜叫醒）；plan-status digest 与 crew-preflight 合并展示。
# T117：改为按 pane 键控的结构化文件（多 pane 并存，不再单槽覆盖）；旧
# 单文件只读兼容，首次写入时迁移/归档。过期或 pane 消失自动归档，preflight
# 不再因过期告警失败。
CTX_ALERT_FILE = "guard.ctxalert"  # 旧格式（只读兼容）
CTX_ALERT_JSON_FILE = "guard.ctxalert.json"
CTX_ALERT_ARCHIVE_FILE = "guard.ctxalert.archive"
CTX_ALERT_TTL_SECONDS = 7200  # 与 preflight 默认 TTL 一致；活跃告警每轮刷新
CTX_ALERT_PANE_GONE_SECONDS = 600  # pane 连续消失超过 10 分钟即归档
# T227：guard.log 滑动窗口——超过 max 时删除最早部分，只保留最新 keep；不备份。
DEFAULT_GUARD_LOG_MAX_MB = 50
DEFAULT_GUARD_LOG_KEEP_MB = 10
GUARD_LOG_MB_MIN = 1
GUARD_LOG_MB_MAX = 10240
GUARD_LOG_LOCK_FILE = "guard.log.lock"
# T227：状态文件 TTL / 归档份数（只处理已知前缀，活跃文件按 mtime 保护）。
DEFAULT_STATE_TTL_HOURS = 24
STATE_TTL_HOURS_MIN = 1
STATE_TTL_HOURS_MAX = 720
DEFAULT_CTX_ALERT_ARCHIVE_LINES = 2000
CTX_ALERT_ARCHIVE_LINES_MIN = 100
CTX_ALERT_ARCHIVE_LINES_MAX = 100000
STATE_PRUNE_EVERY_ROUNDS = 30
# 失败快照只留状态行邻域（最多 2 行、每行 160 字符），并打码凭据样长串。
CTX_SNAPSHOT_MAX_LINES = 2
CTX_SNAPSHOT_LINE_MAX = 160
CTX_SNAPSHOT_REDACT_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{10,}|ghp_[A-Za-z0-9]{20,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}"
    r"|[A-Za-z0-9_-]{32,})")
# T114：40% 预警后每 +5%（50k）或 30 分钟重提醒一次，文案带当前值与距交接线差值。
CTX_WARN_REMIND_STEP_K = 50.0
CTX_WARN_REMIND_SECONDS = 1800
WAKE_FILE_NAME = "guard.wake"
DEFAULT_WAKE_TTL_SECONDS = 7200
# T47：被全局冷却吞掉的完成边沿入待发队列（持久化 crew 目录），冷却期满补发
# 一次；interrupt 档注入失败按心跳重试，WAKE_EDGE_RETRY_MAX 次仍失败落 inbox
# 兜底并停止重试。队列与过期升级状态独立落盘，避免与 guard.state.json 的
# 空闲指纹/未消费唤醒写路径互相覆盖。
WAKE_QUEUE_FILE = "guard.wake_queue.json"
WAKE_QUEUE_VERSION = 1
WAKE_EDGE_RETRY_MAX = 3
# T233 M2：edge 引擎连续异常熔断（回退旧路径，可自动恢复）。
EDGE_ENGINE_ERROR_LIMIT = 3
EDGE_ENGINE_CIRCUIT_SECONDS = 600
# T111/FB-082：新工位排队派单的重投节奏（首报完成即 idle；失败后按该间隔重试）。
PROMPT_QUEUE_FLUSH_RETRY_SECONDS = 600
# T111/P2-4：排队派单自动重投的最长年龄；超龄降级人工，不重复投旧工单。
# 比首报窗口宽（1h），避免慢首报被误判过期。
PROMPT_QUEUE_MAX_AGE_SECONDS = 3600
WAKE_GENERATED_RE = re.compile(r"^generated_at:\s*(\S+)\s*$")
# 同一 task 回执达到该数量时写一条非阻断「返工提醒」（不叫醒、不改 plan、不删回执）
REWORK_RECEIPT_THRESHOLD = 3

# —— 承诺漂移巡检（2.2.34 工单 08）：只报两类，不自动改 C 行、不新增叫醒逻辑 ——
# ① status=captain 回执无对应 portfolio Backlog C 行；
# ② C 行（未完成/未搁置）48h 无 ticket 且无状态变化（回执/工位/行内日期均无）。
PROMISE_STALE_HOURS = 48
PROMISE_DRIFT_CAPTAIN = "captain-receipt-without-promise"
PROMISE_DRIFT_STALE = "promise-stale"
PROMISE_DONE_MARKS = ("已完成", "已验收", "✅")
PROMISE_PAUSED_MARKS = ("⏸", "待 Captain", "待 C", "留 Captain")
PROMISE_DONE_RE = re.compile(r"(?<![a-z])(?:complete|completed|done)(?![a-z])")
PROMISE_ID_RE = re.compile(r"(?<![A-Za-z0-9])(C\d+)(?![A-Za-z0-9])")
PROMISE_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}))?")


def _promise_cell_rows(lines: list[str], prefix: str) -> list[list[str]]:
    """Backlog 行中首列前缀命中的行（复用 _table_rows 的 header/分隔行跳过）。"""
    return [cells for cells in _table_rows(lines)
            if cells and cells[0].startswith(prefix) and len(cells) >= 2]


_promise_row_done = plan_doc.promise_row_done

_promise_row_paused = plan_doc.promise_row_paused

def _promise_stamp(value: str) -> float | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _float_or_none(value: object) -> float | None:
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def _int_or_zero(value: object) -> int:
    try:
        return max(0, int(str(value)))
    except (TypeError, ValueError):
        return 0


def _promise_day_stamp(value: str) -> float | None:
    match = PROMISE_DATE_RE.search(value or "")
    if not match:
        return None
    text = match.group(1) + (f" {match.group(2)}" if match.group(2) else "")
    try:
        return datetime.strptime(
            text, "%Y-%m-%d %H:%M" if match.group(2) else "%Y-%m-%d"
        ).replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def _promise_receipt_text(data: dict) -> str:
    parts = [str(data.get(key) or "")
             for key in ("task", "summary", "work_slot", "phase")]
    for key in ("evidence", "findings"):
        value = data.get(key)
        if isinstance(value, list):
            parts += [str(item) for item in value]
    return "\n".join(parts)

# T57：runtime 三栈；交接 start_args 按现役舵 runtime 组装（R2）
HANDOFF_RUNTIMES = ("qoder", "opencode", "claude")
# 2.2.32/T79/D：继任 helm 接手窗口 ctx 观测（只观测不叫醒）。15 分钟＝工程默认
# （无行为影响；标定素材 n=4 不足，样本 ≥10 后再随阈值一并复审走 D7——S6）。
# 窗口起点=guard.handoff doneAt（写出 phase=done 时补记）；样本落
# <crew>/guard.ctxobserve.jsonl（append-only，最小字段 ts/helm/ctx_k/phase）。
HANDOFF_CTX_OBSERVE_MINUTES = 15
CTX_OBSERVE_FILE = "guard.ctxobserve.jsonl"


def effective_helm_runtime(info: object) -> str:
    """dispatch registry 记录的有效 runtime；R7 backwards：旧过渡记录
    （runtime=qoder + actualRuntime=claude 双轨）在新语义下读作 claude。
    actualRuntime 仅此读取点兼容存量（close 后自然淘汰，doctor 提示清理）；
    新启动一律写如实 runtime。非法/缺失返回 ""。"""
    if not isinstance(info, dict):
        return ""
    actual = info.get("actualRuntime")
    if actual in HANDOFF_RUNTIMES:
        return str(actual)
    runtime = info.get("runtime")
    return runtime if runtime in HANDOFF_RUNTIMES else ""


def handoff_start_args(runtime: str, pane: str, name: str) -> list[str]:
    """交接继任舵的 dispatch start 实参（R2：继承现役舵 runtime，非单值假设）。

    2.2.32/T76/C2：不再手传 --permission-mode（dispatch start 已拒绝手传，
    rc=2；权限模式由 orchestration.json agents.permissionMode/模板解析）；
    runtime 已知时显式带 --runtime（多栈消歧语义保留）。"""
    args = ["start", "--role", "helm", "--pane", pane]
    if runtime:
        args += ["--runtime", runtime]
    args += ["--name", name, "--json"]
    return args


@dataclass(frozen=True)
class Todo:
    plan: str
    phase: str
    text: str

    @property
    def label(self) -> str:
        return f"{self.plan} · {self.phase}: {self.text}"


utc_now = crew_util.utc_now


def parse_iso_ts(value: object) -> float | None:
    """解析 `YYYY-MM-DDTHH:MM:SSZ` 为 epoch 秒；缺失/非法返回 None。"""
    try:
        ts = datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return None
    return ts.replace(tzinfo=timezone.utc).timestamp()


def parse_wake_generated_at(text: str) -> datetime | None:
    """解析 guard.wake 首行生成时间：新格式 `generated_at: <ISO>` 或旧格式裸 ISO。

    缺失、空白或无法解析返回 None（调用方按过期处理，fail-safe 不抛异常）。
    """
    lines = text.splitlines()
    if not lines:
        return None
    head = lines[0].strip()
    match = WAKE_GENERATED_RE.match(head)
    raw = (match.group(1) if match else head).strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        generated = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if generated.tzinfo is None:
        generated = generated.replace(tzinfo=timezone.utc)
    return generated.astimezone(timezone.utc)


def wake_expired(generated: datetime | None, now: float) -> bool:
    """生成时间缺失/不可解析，或距今超过 DEFAULT_WAKE_TTL_SECONDS（2h）视为过期。"""
    if generated is None:
        return True
    return now - generated.timestamp() > DEFAULT_WAKE_TTL_SECONDS


def is_probe_agent(agent: dict) -> bool:
    """测试探针：按 agent 名或 cwd 判定（4c⑥ 更新用途清单）。

    现用于：blocked 叫醒排除（原始用途）、fast_wake working 集合过滤
    （FB-057① S0 A1）、worker ctx 扫描排除（T69②）。三者动机一致：
    探针会话的短暂状态不构成编排事件，误报即 FB-002 刷屏形态。
    """
    name = str(agent.get("name") or "").strip().lower()
    if name.startswith(PROBE_NAME_PREFIXES):
        return True
    cwd = agent.get("cwd")
    if not isinstance(cwd, str) or not cwd.strip():
        return False
    try:
        path = Path(cwd).expanduser()
        if not path.is_absolute():
            return False
        path = path.resolve()
        tmp = Path("/tmp").resolve()
        return path == tmp or tmp in path.parents
    except (OSError, RuntimeError):
        return False


pid_alive = crew_util.pid_alive

def proc_cmdline(pid: int) -> str:
    """读 /proc/<pid>/cmdline（NUL 分隔转空格）；不可读时抛 OSError。

    pid 复用核验用（建议-2）：只认 cmdline 含 crew-claude 的进程。
    """
    return (
        Path(f"/proc/{pid}/cmdline")
        .read_bytes()
        .replace(b"\0", b" ")
        .decode("utf-8", "replace")
        .strip()
    )


def registry_age_seconds(started_at: str, now: float) -> float | None:
    """运行注册 started_at（UTC ISO Z）→ 已运行秒数；缺失/不可解析返回 None。"""
    text = str(started_at or "").strip()
    if not text:
        return None
    try:
        started = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    return (datetime.fromtimestamp(now, timezone.utc) - started).total_seconds()


# ctx 解析 / worktree roots 均为共享唯一实现（crew_util / crew_gitops）；
# 保留模块级名字供既有调用与测试使用。
parse_worktree_paths = crew_gitops.parse_worktree_paths
git_worktree_roots = crew_gitops.git_worktree_roots


def _config_defaults() -> dict:
    return {
        "portfolioDir": ".planning/portfolio",
        "backlog": {"agentPrefix": "T", "captainPrefix": "C"},
        "helm": {
            "ctxWarn": DEFAULT_CTX_WARN,
            "ctxHandoff": DEFAULT_CTX_HANDOFF,
            "tabLabel": DEFAULT_TAB_LABEL,
        },
        "retro": {"enabled": True, "periodDays": DEFAULT_RETRO_PERIOD_DAYS},
        "guard": {
            "blockedRepeatMinutes": DEFAULT_BLOCKED_REPEAT_MINUTES,
            "blockedGraceMinutes": DEFAULT_BLOCKED_GRACE_MINUTES,
            "approvalWaitMinutes": DEFAULT_APPROVAL_WAIT_MINUTES,
            "approvalRepeatMinutes": DEFAULT_APPROVAL_REPEAT_MINUTES,
            "approvalGraceMinutes": DEFAULT_APPROVAL_GRACE_MINUTES,
            "approvalMaxAgeMinutes": DEFAULT_APPROVAL_MAX_AGE_MINUTES,
            "wakeCooldownMinutes": DEFAULT_WAKE_COOLDOWN_MINUTES,
            "pendingHeartbeatMinutes": DEFAULT_PENDING_HEARTBEAT_MINUTES,
            "wakeDigestMinutes": DEFAULT_WAKE_DIGEST_MINUTES,
            "helmReceiptWakeMinutes": DEFAULT_HELM_RECEIPT_WAKE_MINUTES,
            "idleWakeRounds": DEFAULT_IDLE_WAKE_ROUNDS,
            "wakeMode": DEFAULT_WAKE_MODE,
            "wakeDigest": DEFAULT_WAKE_DIGEST,
            "focusedEmptyInject": DEFAULT_FOCUSED_EMPTY_INJECT,
            "helmMissingRounds": DEFAULT_HELM_MISSING_ROUNDS,
            "preEditCtxWarn": DEFAULT_PRE_EDIT_CTX_WARN,
            "focusedContentFallback": DEFAULT_CONTENT_FALLBACK,
            "focusedContentFallbackRounds": DEFAULT_CONTENT_FALLBACK_ROUNDS,
            "focusedContentFallbackAgents":
                list(CONTENT_FALLBACK_SUPPORTED_AGENTS),
            "focusedContentClearRetries": DEFAULT_CONTENT_CLEAR_RETRIES,
            "contentStreakMaxGapSeconds": DEFAULT_CONTENT_STREAK_MAX_GAP,
            "focusedContentFallbackDryRun": False,
            "forceInjectAfterSeconds": DEFAULT_FORCE_INJECT_AFTER_SECONDS,
            "degradedBackoffSeconds": DEFAULT_DEGRADED_BACKOFF_SECONDS,
            "logMaxMB": DEFAULT_GUARD_LOG_MAX_MB,
            "logKeepMB": DEFAULT_GUARD_LOG_KEEP_MB,
            "stateTtlHours": DEFAULT_STATE_TTL_HOURS,
            "ctxAlertArchiveMaxLines": DEFAULT_CTX_ALERT_ARCHIVE_LINES,
        },
    }


def _config_backlog(config: dict, backlog: dict) -> None:
    prefix = backlog.get("agentPrefix")
    if isinstance(prefix, str) and prefix:
        config["agentPrefix"] = prefix
    cap_prefix = backlog.get("captainPrefix")
    if isinstance(cap_prefix, str) and cap_prefix:
        config["captainPrefix"] = cap_prefix


def _config_helm(config: dict, helm: dict) -> None:
    for key in ("ctxWarn", "ctxHandoff"):
        value = helm.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value <= 1:
            config[key] = float(value)
    label = helm.get("tabLabel")
    if isinstance(label, str) and label.strip():
        config["tabLabel"] = label.strip()


def _config_retro(config: dict, retro: dict) -> None:
    enabled = retro.get("enabled")
    if isinstance(enabled, bool):
        config["enabled"] = enabled
    period = retro.get("periodDays")
    if isinstance(period, int) and not isinstance(period, bool):
        config["periodDays"] = max(1, min(30, period))


def _config_content_fallback(config: dict, guard: dict) -> None:
    """T219：破坏性兜底的开关只认严格布尔（非法值 fail-closed）；白名单只收窄。"""
    fallback = guard.get("focusedContentFallback")
    if isinstance(fallback, bool):
        config["focusedContentFallback"] = fallback
    elif "focusedContentFallback" in guard:
        config["focusedContentFallback"] = False
        config["focusedContentFallbackInvalid"] = fallback
    dry_run = guard.get("focusedContentFallbackDryRun")
    if isinstance(dry_run, bool):
        config["focusedContentFallbackDryRun"] = dry_run
    elif "focusedContentFallbackDryRun" in guard:
        config["focusedContentFallbackDryRun"] = True
        config["focusedContentFallbackDryRunInvalid"] = dry_run
    # 首版仅 qodercli；配置可缩小但不能放宽（claude/opencode 待 E2E 后再开）。
    agents_cfg = guard.get("focusedContentFallbackAgents")
    if isinstance(agents_cfg, list):
        names = {
            str(item).strip().lower() for item in agents_cfg
            if isinstance(item, str) and str(item).strip()}
        config["focusedContentFallbackAgents"] = sorted(
            names & set(CONTENT_FALLBACK_SUPPORTED_AGENTS))
    elif "focusedContentFallbackAgents" in guard:
        config["focusedContentFallbackAgents"] = []


def _config_guard(config: dict, guard: dict) -> None:
    for key, low, high in (
        ("blockedRepeatMinutes", BLOCKED_MINUTES_MIN, BLOCKED_MINUTES_MAX),
        ("blockedGraceMinutes", BLOCKED_MINUTES_MIN, BLOCKED_MINUTES_MAX),
        ("approvalWaitMinutes", BLOCKED_MINUTES_MIN, BLOCKED_MINUTES_MAX),
        ("approvalRepeatMinutes", BLOCKED_MINUTES_MIN, BLOCKED_MINUTES_MAX),
        ("approvalGraceMinutes", BLOCKED_MINUTES_MIN, BLOCKED_MINUTES_MAX),
        ("approvalMaxAgeMinutes", BLOCKED_MINUTES_MIN, APPROVAL_MAX_AGE_MAX),
        ("wakeCooldownMinutes", BLOCKED_MINUTES_MIN, BLOCKED_MINUTES_MAX),
        ("pendingHeartbeatMinutes", BLOCKED_MINUTES_MIN, BLOCKED_MINUTES_MAX),
        ("wakeDigestMinutes", WAKE_DIGEST_MINUTES_MIN, WAKE_DIGEST_MINUTES_MAX),
        ("helmReceiptWakeMinutes", HELM_RECEIPT_WAKE_MINUTES_MIN,
         HELM_RECEIPT_WAKE_MINUTES_MAX),
        ("idleWakeRounds", 0, IDLE_WAKE_ROUNDS_MAX),
        ("helmMissingRounds", HELM_MISSING_ROUNDS_MIN, HELM_MISSING_ROUNDS_MAX),
        ("focusedContentFallbackRounds", 0, CONTENT_FALLBACK_ROUNDS_MAX),
        ("focusedContentClearRetries", 0, CONTENT_CLEAR_RETRIES_MAX),
        ("contentStreakMaxGapSeconds", CONTENT_STREAK_GAP_MIN,
         CONTENT_STREAK_GAP_MAX),
        ("forceInjectAfterSeconds", FORCE_INJECT_AFTER_MIN,
         FORCE_INJECT_AFTER_MAX),
        ("degradedBackoffSeconds", DEGRADED_BACKOFF_MIN,
         DEGRADED_BACKOFF_MAX),
        ("logMaxMB", GUARD_LOG_MB_MIN, GUARD_LOG_MB_MAX),
        ("logKeepMB", GUARD_LOG_MB_MIN, GUARD_LOG_MB_MAX),
        ("stateTtlHours", STATE_TTL_HOURS_MIN, STATE_TTL_HOURS_MAX),
        ("ctxAlertArchiveMaxLines", CTX_ALERT_ARCHIVE_LINES_MIN,
         CTX_ALERT_ARCHIVE_LINES_MAX),
    ):
        value = guard.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            config[key] = max(low, min(high, value))
    # T227：保留量不得超过触发阈值，否则轮转后仍会立即再次触发。
    config["logKeepMB"] = min(config["logKeepMB"], config["logMaxMB"])
    # T226：0 = 关闭旧轮次提前清空；显式 1–2 仍按旧下限 3 夹取。
    rounds = config.get("focusedContentFallbackRounds")
    if (isinstance(rounds, int) and 0 < rounds < CONTENT_FALLBACK_ROUNDS_MIN):
        config["focusedContentFallbackRounds"] = CONTENT_FALLBACK_ROUNDS_MIN
    # T192/FB-124：preEditCtxWarn 浮点夹取；非法值回落默认 0.40。
    pre_edit = guard.get("preEditCtxWarn")
    if (isinstance(pre_edit, (int, float)) and not isinstance(pre_edit, bool)
            and 0 < pre_edit <= 1):
        config["preEditCtxWarn"] = max(
            PRE_EDIT_CTX_WARN_MIN, min(PRE_EDIT_CTX_WARN_MAX, float(pre_edit)))
    # wakeMode（T208）：只接受 interrupt；notify/silent 旧值与非法值均按
    # interrupt 执行，原值留给 guard 首见记一次迁移告警（不静默吞配置错误）。
    mode = guard.get("wakeMode")
    if isinstance(mode, str) and mode.strip().lower() in WAKE_MODES:
        config["wakeMode"] = mode.strip().lower()
    elif "wakeMode" in guard:
        config["wakeModeInvalid"] = mode
    # T209：wakeDigest 严格布尔；缺失/非法回落默认开（只关不误伤）。
    digest = guard.get("wakeDigest")
    if isinstance(digest, bool):
        config["wakeDigest"] = digest
    elif "wakeDigest" in guard:
        config["wakeDigest"] = DEFAULT_WAKE_DIGEST
    # P0（D7 2026-11-28 / T132）：聚焦且输入区空才注入的全局开关；只认严格布尔，
    # 缺失默认开。非法值 fail-closed 按关闭处理（与 crew_prompt_box 一致），并留
    # 标记供 guard 首见记一次日志（不静默吞配置错误）。
    flag = guard.get("focusedEmptyInject")
    if isinstance(flag, bool):
        config["focusedEmptyInject"] = flag
    elif "focusedEmptyInject" in guard:
        config["focusedEmptyInject"] = False
        config["focusedEmptyInjectInvalid"] = flag
    # T219：content 连续兜底开关/白名单。
    _config_content_fallback(config, guard)
    # helmMissingRounds（2.2.34/13）：整数夹取；非整数非法值 fail-safe 到
    # 默认 3，原值留给 guard 首见记一次日志（不静默吞配置错误）。
    rounds = guard.get("helmMissingRounds")
    if not (isinstance(rounds, int) and not isinstance(rounds, bool)):
        if "helmMissingRounds" in guard:
            config["helmMissingRoundsInvalid"] = rounds


def load_config(root: Path) -> dict:
    config = _config_defaults()
    path = root / ".planning" / "orchestration.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return config
    if not isinstance(data, dict):
        return config
    portfolio = data.get("portfolioDir")
    if isinstance(portfolio, str) and portfolio.strip():
        config["portfolioDir"] = portfolio
    backlog = data.get("backlog")
    if isinstance(backlog, dict):
        _config_backlog(config["backlog"], backlog)
    helm = data.get("helm")
    if isinstance(helm, dict):
        _config_helm(config["helm"], helm)
    retro = data.get("retro")
    if isinstance(retro, dict):
        _config_retro(config["retro"], retro)
    guard = data.get("guard")
    if isinstance(guard, dict):
        _config_guard(config["guard"], guard)
    return config


def resolve_root(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).resolve()
    current = Path.cwd().resolve()
    for candidate in [current, *current.parents]:
        if (candidate / ".planning").is_dir():
            return candidate
    return Path(__file__).resolve().parent.parent


def default_crew_dir(root: Path) -> Path:
    try:
        return resolve_crew_dir(root)
    except CrewPathsError as exc:
        raise SystemExit(f"crew-guard: 运行时目录解析失败：{exc}") from exc


def resolve_helm_name(root: Path, explicit: str | None) -> str:
    if explicit:
        return explicit
    configured = ""
    try:
        cfg = json.loads((root / ".planning" / "orchestration.json").read_text(encoding="utf-8"))
        if isinstance(cfg, dict) and isinstance(cfg.get("helm"), dict):
            configured = str(cfg["helm"].get("agentName") or "").strip()
    except (OSError, ValueError):
        pass
    if configured:
        return configured
    slug = re.sub(r"[^a-z0-9_-]+", "-", root.name.strip().lower()).strip("-")
    return f"helm-{slug or 'project'}"


def helm_name_base(name: str, project_name: str = "") -> str:
    """T230：继任名前缀基准。配置 projectName 优先，否则剥离旧代名尾部代际段。"""
    slug = helm_agent_name.slugify(project_name or "")
    if slug:
        return f"helm-{slug}"
    stripped = LEGACY_HELM_SUFFIX_RE.sub("", str(name or "").strip().lower())
    stripped = stripped.strip("-_")
    if stripped:
        return stripped
    return "helm-project"


def fit_helm_name(base: str, seq: int) -> str:
    """T230：生成 `base-r<seq>`，按 herdr 32 字符上限截 base 并校验合法性。"""
    suffix = f"-r{seq}"
    base = str(base or "").strip().lower()
    if not base:
        base = "helm"
    if not ("a" <= base[0] <= "z"):
        base = f"helm-{base}"
    max_base = HELM_NAME_MAX - len(suffix)
    if max_base < 1:
        return f"helm-r{seq}"[:HELM_NAME_MAX]
    candidate = base[:max_base].rstrip("-_") or "helm"
    if not ("a" <= candidate[0] <= "z"):
        candidate = "helm"
    candidate = (candidate + suffix)[:HELM_NAME_MAX]
    if not HERDR_AGENT_NAME_RE.match(candidate):
        candidate = f"helm-r{seq}"[:HELM_NAME_MAX]
    return candidate


def parse_helm_seq(name: str) -> int:
    """T230：从 `…-r<seq>` 解析持久序号；旧名/无序号返回 0。"""
    match = re.search(r"-r(\d+)$", str(name or ""))
    return int(match.group(1)) if match else 0


def _strip_comments(lines: list[str]):
    """逐行产出非 HTML 注释行（与 plan-status.py 同口径）。"""
    in_comment = False
    for raw in lines:
        line = raw.rstrip()
        if in_comment:
            if "-->" in line:
                in_comment = False
            continue
        if line.strip().startswith("<!--"):
            if "-->" not in line:
                in_comment = True
            continue
        yield line


def _plan_phase_statuses(text: str) -> list[str]:
    """按 `### Phase` 分段取 Status；HTML 注释先剥离，非法值记 pending（plan_doc 统一）。"""
    phases, _warnings = plan_doc.parse_phases(_strip_comments(text.splitlines()))
    return [status for _, status in phases]


def _table_rows(lines: list[str]) -> list[list[str]]:
    return plan_doc.parse_tables(lines)


def _section_lines(path: Path, section: str) -> list[str]:
    lines, current = [], None
    for line in _strip_comments(path.read_text(encoding="utf-8").splitlines()):
        if line.startswith("## "):
            current = line[3:].strip()
            continue
        if current == section:
            lines.append(line)
    return lines


def _parse_plan_todos(path: Path, rel: str, pending: list[Todo], residual: list[Todo]) -> None:
    phases: list[dict] = []
    current: dict | None = None
    for line in _strip_comments(path.read_text(encoding="utf-8").splitlines()):
        if line.startswith("## "):
            current = None
            continue
        head = PHASE_RE.match(line)
        if head:
            current = {"name": head.group(1), "status": "pending", "todos": []}
            phases.append(current)
            continue
        if current is None:
            continue
        status = STATUS_RE.search(line)
        if status:
            current["status"] = status.group(1)
            continue
        todo = TODO_RE.match(line)
        if todo:
            text = todo.group(1).strip()
            if any(mark in text for mark in PAUSE_MARKS):
                continue
            current["todos"].append(text)
    for phase in phases:
        bucket = residual if phase["status"] == "complete" else pending
        for text in phase["todos"]:
            bucket.append(Todo(rel, phase["name"], text))


def _parse_backlog(root: Path, path: Path, rel: str, pending: list[Todo],
                   paused: list[Todo],
                   note: Callable[[str], None] | None = None,
                   warn: Callable[[str], None] | None = None) -> None:
    """Backlog 行解析：状态判定唯一实现改由 `backlog_doc`（设计 v0.7 §7.1）。

    本函数只做桶映射，不重写状态规则（禁止 guard 另写一套）：
    - pending（仅 todo）→ 可派，触发既有叫醒通道；
    - 「⏸ 待外部：」paused(external/captain)——不计待办、不叫醒；
    - 「⏸ 排队：」paused(queued/scheduled)/doing——计入待办数据但不即时叫醒
      （文本带状态列全文：到期语义 YYYY-MM-DD 常在 ⏸ 后，_due_entries 依赖）；
    - 「⛔ 阻塞：」blocked；「❓ 待复核：」review——均不叫醒；
    - done/accepted/archived/archived(duplicate)/handed 全部排除。
    未知状态按 todo + 告警（backlog_doc 给出 warning，经 note 落 guard.log）。
    """
    config = load_config(root)
    prefix = config["backlog"]["agentPrefix"]
    doc = backlog_doc.parse_backlog(path, prefix=prefix)
    # T104：warn 供调方按「同状态只报一次」去重；未提供时保持旧口径逐轮记录。
    sink = warn if warn is not None else note
    if sink is not None:
        for warning in doc.warnings:
            sink(f"Backlog 状态告警：{warning}")
    for item in doc.items:
        bucket = item.bucket
        text = item.text
        if bucket == backlog_doc.BUCKET_PENDING:
            pending.append(Todo(rel, "Backlog", text))
        elif bucket == backlog_doc.BUCKET_EXTERNAL:
            paused.append(Todo(rel, "Backlog", f"⏸ 待外部：{text}"))
        elif bucket == backlog_doc.BUCKET_QUEUE:
            paused.append(Todo(rel, "Backlog", f"⏸ 排队：{text}（{item.status_cell}）"))
        elif bucket == backlog_doc.BUCKET_BLOCKED:
            paused.append(Todo(rel, "Backlog", f"⛔ 阻塞：{text}"))
        elif bucket == backlog_doc.BUCKET_REVIEW:
            paused.append(Todo(rel, "Backlog", f"❓ 待复核：{text}"))
        # BUCKET_EXCLUDED：done/accepted/archived/handed 一律跳过


def scan_todos(root: Path, *,
               note: Callable[[str], None] | None = None,
               warn: Callable[[str], None] | None = None
               ) -> tuple[list[Todo], list[Todo], list[Todo]]:
    planning = root / ".planning"
    pending: list[Todo] = []
    residual: list[Todo] = []
    paused: list[Todo] = []
    if not planning.is_dir():
        return pending, residual, paused
    config = load_config(root)
    portfolio = (root / config["portfolioDir"] / "task_plan.md").resolve()
    for path in sorted(planning.glob("*/task_plan.md")):
        rel = path.relative_to(root).as_posix()
        try:
            _parse_plan_todos(path, rel, pending, residual)
            if path.resolve() == portfolio:
                _parse_backlog(root, path, rel, pending, paused, note=note,
                               warn=warn)
        except (OSError, UnicodeDecodeError, ValueError):
            # S1：坏 plan（非 UTF-8/不可读）跳过，不拖垮整轮值守
            continue
    return pending, residual, paused


def parse_feedback_open(path: Path, log: Callable[[str], None] | None = None) -> int | None:
    """统计「流程反馈（复盘信箱）」表 `状态=待复盘` 行数；缺失或损坏返回 None（fail-safe）。"""
    def note(message: str) -> None:
        if log is not None:
            log(message)

    try:
        lines = _section_lines(path, RETRO_SECTION)
    except (OSError, ValueError) as exc:
        note(f"feedback.md 读取失败，跳过复盘提醒：{exc}")
        return None
    table = [line for line in lines if line.strip().startswith("|")]
    if not table:
        note("feedback.md 缺「流程反馈（复盘信箱）」表，跳过复盘提醒")
        return None
    header = [cell.strip() for cell in table[0].strip().strip("|").split("|")]
    if "状态" not in header:
        note("feedback.md 复盘信箱表头缺「状态」列，跳过复盘提醒")
        return None
    status_idx = header.index("状态")
    open_rows = 0
    for raw in table[1:]:
        cells = [cell.strip() for cell in raw.strip().strip("|").split("|")]
        if all(set(cell) <= set("-: ") for cell in cells):
            continue
        if len(cells) != len(header):
            note(f"feedback.md 复盘信箱行格式损坏，跳过复盘提醒：{raw.strip()[:80]}")
            return None
        if cells[status_idx] == RETRO_OPEN_STATUS:
            open_rows += 1
    return open_rows


def latest_retro_date(portfolio: Path) -> date | None:
    """扫描 `<portfolio>/retro-YYYYMMDD.md`，返回最大有效日期；无报告返回 None。"""
    latest: date | None = None
    try:
        names = [entry.name for entry in portfolio.iterdir()]
    except OSError:
        return None
    for name in names:
        match = RETRO_FILE_RE.match(name)
        if not match:
            continue
        try:
            value = datetime.strptime(match.group(1), "%Y%m%d").date()
        except ValueError:
            continue
        if latest is None or value > latest:
            latest = value
    return latest


def herdr_agents() -> list[dict]:
    try:
        return herdr_cli.agents()
    except herdr_cli.HerdrError as exc:
        raise RuntimeError(str(exc)) from exc


def herdr_panes() -> list[dict]:
    try:
        return herdr_cli.panes()
    except herdr_cli.HerdrError as exc:
        raise RuntimeError(str(exc)) from exc


def herdr_tabs() -> list[dict]:
    try:
        return herdr_cli.tabs()
    except herdr_cli.HerdrError as exc:
        raise RuntimeError(str(exc)) from exc


def herdr_prompt(name: str, message: str) -> bool:
    try:
        herdr_cli.prompt(name, message, timeout=60)
        return True
    except (herdr_cli.HerdrError, OSError):
        return False


def herdr_pane_send_keys(pane: str, keys: tuple[str, ...] = ()) -> bool:
    """T219：向 pane 发送按键（清空兜底）；失败返回 False，由调用方 fail-closed。"""
    if not pane or not keys:
        return False
    try:
        herdr_cli.run(["pane", "send-keys", pane, *keys], timeout=5)
        return True
    except (herdr_cli.HerdrError, OSError):
        return False


def herdr_pane_read(pane: str, lines: int = 80) -> str:
    try:
        return herdr_cli.pane_read(pane, lines)
    except herdr_cli.HerdrError as exc:
        raise RuntimeError(str(exc)) from exc


def herdr_process_info(pane: str) -> dict:
    """T130：pane 前台进程信息（crew_workers 判后台 shell 用；失败抛 RuntimeError）。"""
    try:
        return herdr_cli.pane_process_info(pane)
    except herdr_cli.HerdrError as exc:
        raise RuntimeError(str(exc)) from exc


def run_dispatch(root: Path, args: list[str]) -> tuple[int, str, str]:
    script = Path(__file__).resolve().parent / "dispatch.py"
    proc = subprocess.run(
        [sys.executable, str(script), "--root", str(root), *args],
        text=True,
        capture_output=True,
        check=False,
        timeout=120,
    )
    return proc.returncode, proc.stdout, proc.stderr


def run_reaper_apply(root: Path, crew_dir: Path) -> tuple[int, str]:
    """周期调用 crew-reaper（B 单交付）：`--apply --json`，失败由调用方记日志。

    脚本缺失/异常返回非 0（-1 表示不可用）；不抛异常、不阻断值守。
    """
    script = Path(__file__).resolve().parent / "crew-reaper.py"
    if not script.is_file():
        return -1, "crew-reaper.py 不存在（跳过周期回收）"
    proc = subprocess.run(
        [sys.executable, str(script), "--root", str(root),
         "--crew-dir", str(crew_dir), "--apply", "--json"],
        text=True,
        capture_output=True,
        check=False,
        timeout=120,
    )
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def herdr_notify(title: str, body: str) -> bool:
    """返回通知是否真实送达；非 0 退出按失败返回 False（A-3 审计真实性）。"""
    if os.environ.get("HERDR_ENV") != "1":
        return False
    try:
        herdr_cli.notify(title, body, timeout=5)
        return True
    except (herdr_cli.HerdrError, OSError):
        return False

def run_plan_status_args(root: Path, args: list[str]) -> tuple[int, str]:
    """按 argv 列表调用 plan-status.py（多参数逐个成元素，禁止拼成单个参数串）。"""
    script = Path(__file__).resolve().parent / "plan-status.py"
    proc = subprocess.run(
        [sys.executable, str(script), *args, "--root", str(root)],
        text=True,
        capture_output=True,
        check=False,
        timeout=60,
    )
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def run_plan_status(root: Path, flag: str) -> tuple[int, str]:
    return run_plan_status_args(root, [flag])


def acquire_lock(crew_dir: Path):
    """单实例锁；拿不到返回 None（第二实例静默退出）。"""
    crew_dir.mkdir(parents=True, exist_ok=True)
    handle = (crew_dir / "guard.lock").open("a+", encoding="utf-8")
    try:
        crew_util.flock(handle, blocking=False)
    except OSError:
        handle.close()
        return None
    handle.seek(0)
    handle.truncate()
    handle.write(f"{os.getpid()}\n")
    handle.flush()
    return handle


atomic_write_text = crew_util.atomic_write_text
atomic_write_json = crew_util.atomic_write_json


def rotate_log_locked(path: Path, max_bytes: int, keep_bytes: int,
                      *, stamp: str) -> dict | None:
    """T227：日志滑动窗口（调用方必须持有 guard.log.lock 排他锁）。

    超过 max_bytes 时删除最早部分、保留最新 keep_bytes；按换行字节对齐
    （UTF-8 多字节字符不含 0x0A，中文不会截断）；原子替换、不留 .1/.gz 备份。
    返回 {before, after, removed}；未触发返回 None。
    """
    try:
        before = path.stat().st_size
    except FileNotFoundError:
        return None
    if before <= max_bytes:
        return None
    keep = max(0, min(keep_bytes, before))
    offset = before - keep
    tmp = path.with_name(path.name + ".rotate.tmp")
    try:
        with path.open("rb") as handle:
            if offset > 0:
                handle.seek(offset - 1)
                prev = handle.read(1)
                handle.seek(offset)
                tail = handle.read()
                if prev != b"\n":
                    # 起点落在行中：丢弃该残行，从下一行行首开始。
                    newline = tail.find(b"\n")
                    tail = tail[newline + 1:] if newline >= 0 else b""
            else:
                tail = handle.read()
        mode = path.stat().st_mode & 0o777
        note = (f"{stamp} 日志轮转：原 {before} 字节，删除最早 "
                f"{before - len(tail)} 字节，保留 {len(tail)} 字节\n").encode()
        with tmp.open("wb") as handle:
            handle.write(note)
            handle.write(tail)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        try:
            os.chmod(path, mode)
        except OSError:
            pass  # 权限继承失败不影响轮转结果
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return {"before": before, "after": len(note) + len(tail),
            "removed": before - len(tail)}


def _remove_if_stale(path: Path, now: float, ttl_seconds: float) -> bool:
    try:
        stale = now - path.stat().st_mtime > ttl_seconds
    except OSError:
        return False
    if not stale:
        return False
    try:
        path.unlink()
    except OSError:
        return False
    return True


def prune_runtime_state(crew_dir: Path, now: float, ttl_seconds: float,
                        archive_max_lines: int) -> dict:
    """T227：清理过期状态文件；只命中已知前缀，活跃文件按 mtime 保护。"""
    removed: list[str] = []
    trimmed: list[str] = []
    for path in crew_dir.glob("guard.ctxfail-*.txt"):
        if _remove_if_stale(path, now, ttl_seconds):
            removed.append(path.name)
    for name in (CONTENT_STREAK_FILE, guard_wake_digest.DIGEST_FILE):
        path = crew_dir / name
        if path.exists() and _remove_if_stale(path, now, ttl_seconds):
            removed.append(name)
    notify = crew_dir / DEGRADED_NOTIFY_FILE
    if notify.exists():
        data = None
        try:
            data = json.loads(notify.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict):
            kept = {
                str(key): value for key, value in data.items()
                if isinstance(value, (int, float))
                and not isinstance(value, bool)
                and now - float(value) <= ttl_seconds}
            if kept != data:
                try:
                    if kept:
                        atomic_write_json(notify, kept)
                    else:
                        notify.unlink()
                    removed.append(
                        f"{DEGRADED_NOTIFY_FILE}({len(data) - len(kept)} 条)")
                except OSError:
                    pass
        elif _remove_if_stale(notify, now, ttl_seconds):
            removed.append(DEGRADED_NOTIFY_FILE)
    archive = crew_dir / CTX_ALERT_ARCHIVE_FILE
    if archive.exists():
        try:
            lines = archive.read_text(encoding="utf-8").splitlines()
            if len(lines) > archive_max_lines:
                atomic_write_text(
                    archive,
                    "\n".join(lines[-archive_max_lines:]) + "\n", mode=0o600)
                trimmed.append(
                    f"{CTX_ALERT_ARCHIVE_FILE}({len(lines)}→{archive_max_lines})")
        except OSError:
            pass
    return {"removed": removed, "trimmed": trimmed}


def guard_self_check(crew_dir: Path) -> tuple[bool, str, int | None]:
    """T227：guard 存活探测（供 watchdog/doctor 使用，退出码可判定）。

    以单实例锁为准：锁被持有=运行中；锁空闲/缺失=未运行。pid 仅作展示。
    """
    path = Path(crew_dir) / "guard.lock"
    if not path.exists():
        return False, "guard.lock 缺失", None
    pid: int | None = None
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        if lines and lines[0].strip():
            pid = int(lines[0].strip())
    except (OSError, ValueError):
        pid = None
    held, error = crew_util.lock_held(path)
    if error:
        return False, f"guard.lock 探测失败：{error}", pid
    if held:
        return True, "guard 运行中（单实例锁被持有）", pid
    return False, "guard 未运行（单实例锁空闲）", pid


def read_handoff_state(crew_dir: Path) -> dict[str, str]:
    return plan_doc.parse_handoff(crew_dir / "guard.handoff")


def pane_tab_lookup(
    pane_id: str,
    agents: list[dict] | None,
    panes: list[dict] | None,
) -> tuple[str, str]:
    """以 pane 反查所在 tab：返回 (tab_id, source)，source ∈ {"panes","agents",""}。

    pane list 是 pane→tab 的权威来源，agent list 兜底；都查不到返回 ("","")。
    FB-045：手工 handoff 的 oldTab 可能沿用上一轮旧值，必须以 oldPane 反查为准。
    """
    if not pane_id:
        return "", ""
    for pane in panes or []:
        if not isinstance(pane, dict):
            continue
        if str(pane.get("pane_id") or "") != pane_id:
            continue
        tab_id = str(pane.get("tab_id") or "").strip()
        if tab_id:
            return tab_id, "panes"
    for agent in agents or []:
        if not isinstance(agent, dict):
            continue
        value = agent.get("pane_id") or agent.get("pane")
        if str(value or "").strip() != pane_id:
            continue
        tab_id = str(agent.get("tab_id") or "").strip()
        if tab_id:
            return tab_id, "agents"
    return "", ""


def pane_present(
    pane_id: str,
    agents: list[dict] | None,
    panes: list[dict] | None,
) -> bool:
    """pane 是否仍存在于 pane list 或 agent list（两路任一命中即算存在）。

    两路都没有才判定「pane/agent 消失」；仅一路有（如 registry 残留或 pane list
    过滤）时仍按存在处理，交给 dispatch 关闭结果做最终裁决（失败转人工）。
    """
    if not pane_id:
        return False
    for pane in panes or []:
        if isinstance(pane, dict) and str(pane.get("pane_id") or "") == pane_id:
            return True
    for agent in agents or []:
        if not isinstance(agent, dict):
            continue
        value = agent.get("pane_id") or agent.get("pane")
        if str(value or "").strip() == pane_id:
            return True
    return False


@dataclass(frozen=True)
class HandoffTabCheck:
    """手工 handoff 字段校验结果（独立可测，不依赖 Guard/main 循环）。"""

    status: str  # ok | missing_handoff_tab | mismatch | unresolved | unresolved_data | pane_gone
    old_tab: str  # 校正后的 oldTab（沿用或反查值）
    resolved_tab: str = ""
    source: str = ""
    pane_exists: bool = False
    note: str = ""


def validate_handoff_fields(
    fields: dict[str, str],
    agents: list[dict] | None,
    panes: list[dict] | None,
) -> HandoffTabCheck:
    """校验 handoff `oldTab` 必须属于 `oldPane` 所在 tab。

    - 反查到 tab：缺失则纠正（missing_handoff_tab）、不一致则以反查为准（mismatch）；
    - 反查不到但 pane/agent 仍在：unresolved，沿用 handoff oldTab（不静默）；
    - 反查不到且 pane/agent 消失：pane_gone，fail-soft（不清空、不按 oldTab 操作）；
    - panes=None（pane list 不可用）：unresolved_data，保持 legacy 兜底。
    """
    old_pane = str(fields.get("oldPane") or "").strip()
    handoff_tab = str(fields.get("oldTab") or "").strip()
    if panes is None:
        return HandoffTabCheck(
            "unresolved_data", handoff_tab, pane_exists=bool(old_pane),
            note="pane list 不可用，沿用 handoff oldTab",
        )
    if not old_pane:
        return HandoffTabCheck(
            "pane_gone", handoff_tab,
            note="handoff 缺 oldPane，无法反查",
        )
    resolved, source = pane_tab_lookup(old_pane, agents, panes)
    exists = pane_present(old_pane, agents, panes)
    if resolved:
        if not handoff_tab:
            return HandoffTabCheck(
                "missing_handoff_tab", resolved, resolved, source, True,
                f"handoff 缺 oldTab，按 {old_pane} 反查纠正为 {resolved}",
            )
        if handoff_tab != resolved:
            return HandoffTabCheck(
                "mismatch", resolved, resolved, source, True,
                f"handoff oldTab={handoff_tab} 与 {old_pane} 反查 {resolved} 不一致",
            )
        return HandoffTabCheck("ok", handoff_tab, resolved, source, True)
    if exists:
        return HandoffTabCheck(
            "unresolved", handoff_tab, "", "", True,
            f"未反查到 {old_pane} 所在 tab，沿用 handoff oldTab={handoff_tab or '空'}",
        )
    return HandoffTabCheck(
        "pane_gone", handoff_tab, "", "", False,
        f"旧 pane {old_pane} 已不存在",
    )


def resolve_guard_helm(root: Path, crew_dir: Path, explicit: str | None) -> str:
    """交接后重启 guard 时按 handoff 状态识别现役总舵（显式 --helm 不覆盖）。

    phase=warn → old（当前现役总舵）；phase=started / done(result≠failed)
    → new（继任）；done(result=failed) 或其它 → 配置 helm，不采用失败继任名。
    """
    current = resolve_helm_name(root, explicit)
    if explicit:
        return current
    state = read_handoff_state(crew_dir)
    phase = state.get("phase")
    if phase == "warn":
        return state.get("old") or current
    if phase == "started":
        return state.get("new") or current
    if phase == "done" and state.get("result") != "failed":
        return state.get("new") or current
    return current


def _clip_embedded_json(message: str, limit: int = 500) -> str:
    """T204-E：把日志行里超过 limit 的 JSON 片段截断，避免单行撑爆上下文。"""
    if limit <= 0 or len(message) <= limit:
        return message
    out: list[str] = []
    i, n = 0, len(message)
    while i < n:
        if message[i] not in "{[":
            out.append(message[i])
            i += 1
            continue
        opener = message[i]
        closer = "}" if opener == "{" else "]"
        depth, j, in_str, escape = 0, i, False, False
        while j < n:
            ch = message[j]
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    break
            j += 1
        if j >= n:  # 未闭合：按普通文本处理
            out.append(message[i])
            i += 1
            continue
        fragment = message[i:j + 1]
        if len(fragment) > limit:
            out.append(fragment[:limit] + f"…(JSON截断{len(fragment) - limit}字符)")
        else:
            out.append(fragment)
        i = j + 1
    return "".join(out)


def _clip_log_message(message: str, json_limit: int = 500,
                      line_limit: int = 1200) -> str:
    text = _clip_embedded_json(message, json_limit)
    if len(text) > line_limit:
        text = text[:line_limit] + f"…(行截断{len(text) - line_limit}字符)"
    return text


@dataclass
class Guard:
    root: Path
    crew_dir: Path
    helm: str
    interval: int = 120
    clock: Callable[[], float] = time.time
    list_agents: Callable[[], list[dict]] = herdr_agents
    list_panes: Callable[[], list[dict]] = herdr_panes
    list_tabs: Callable[[], list[dict]] = herdr_tabs
    prompt: Callable[[str, str], bool] = herdr_prompt
    notify: Callable[[str, str], bool] = herdr_notify
    pane_read: Callable[[str, int], str] = herdr_pane_read
    # T219：单次输入区判定（连续 content 采样）与强制清空按键（可注入便于单测）。
    prompt_box_state: Callable[[str], dict] = crew_prompt_box.prompt_box_state
    # T226：_wake 的双采样判定（可注入便于单测；None 用真实实现）。
    focused_verdict_fn: Callable[[str], dict] | None = None
    send_keys: Callable[[str, tuple[str, ...]], bool] = herdr_pane_send_keys
    # T130：pane 前台进程信息（在跑三源判定；可注入便于单测）。
    process_info: Callable[[str], dict] = herdr_process_info
    # T92/T114：面板重绘瞬间快照可能缺状态行；多源长窗口回退（可注入免真睡）。
    pane_read_visible: Callable[[str, int], str] = herdr_cli.pane_read_visible
    pane_read_detection: Callable[[str, int], str] = herdr_cli.pane_read_detection
    pause: Callable[[float], None] = time.sleep
    dispatch: Callable[[Path, list[str]], tuple[int, str, str]] = run_dispatch
    run_status: Callable[[Path, str], tuple[int, str]] = run_plan_status
    run_rotate: Callable[[Path], tuple[int, str]] | None = None
    run_reaper: Callable[[Path, Path], tuple[int, str]] | None = None
    log_fn: Callable[[str], None] | None = None
    # awaiting_approval 检测器：None = crew_approvals.pending_approvals（可注入便于单测）。
    stuck_detect: Callable[[list[dict], float], list[dict]] | None = None
    consecutive: int = field(default=0, init=False)
    # FB-057①（2.2.28 S0 A1）：上一轮 working 名单集合（herdr + claude runs 口径，
    # 探针排除）；差集边沿替代旧「全部清零」总数边沿，部分完成也触发快速叫醒。
    prev_working: set[str] = field(default_factory=set, init=False)
    # T130：因非 working 在途工位（后台 shell/未消费回执/排队任务/unknown）而
    # 不判空闲的日志指纹（同一集合只记一次，防每轮刷屏）。
    active_block_logged: set[tuple] = field(default_factory=set, init=False)
    # 2.2.26 T63：空闲兜底计数——无 pending/无在跑/无卡住且 helm idle/done 的连续轮数
    idle_quiet_rounds: int = field(default=0, init=False)
    last_wake_at: float | None = field(default=None, init=False)
    last_pending_wake_at: float | None = field(default=None, init=False)
    # T208：叫醒恒 interrupt（旧值迁移后模式不再变化）。
    wake_mode: str = field(default="", init=False)
    # T209：注入附回执摘要（默认开；wakeDigest=false 只回计数）。
    wake_digest: bool = field(default=DEFAULT_WAKE_DIGEST, init=False)
    # T219：本轮是否已由普通通道 prompt 送达（仅 prompt 清零 content streak）。
    wake_prompt_this_round: bool = field(default=False, init=False)
    # T228：本轮 `_wake` 的输入区判定缓存，供未消费唤醒求原因时复用（不重复采样）。
    wake_input_verdict: dict | None = field(default=None, init=False)
    # T233 P1-3：本轮 guard 配置缓存，供 content 引擎可接管门复算（不重复读配置）。
    content_guard_cfg: dict | None = field(default=None, init=False)
    # T233 M3：本轮已真实注入的主动唤醒 event（同轮单决策源，不跨轮）。
    round_wake_owner: dict | None = field(default=None, init=False)
    # P1-1：延后日志节流（key=状态指纹，value=上次记录时间）。
    wake_defer_logged: dict[str, float] = field(default_factory=dict, init=False)
    # D7 2026-11-28 / T132：聚焦且输入区空才注入（每轮从配置热读；默认开）。
    focused_empty_inject: bool = field(default=False, init=False)
    # T226 复审 P2-2：dry-run 只审计，不清空/不注入（含 degraded/force 新路径）。
    content_fallback_dry_run: bool = field(default=False, init=False)
    focused_empty_invalid_logged: set[str] = field(default_factory=set, init=False)
    wake_mode_invalid_logged: set[str] = field(default_factory=set, init=False)
    last_write_at: float | None = field(default=None, init=False)
    blocked_since: dict[str, float] = field(default_factory=dict, init=False)
    blocked_last_wake: dict[str, float] = field(default_factory=dict, init=False)
    approval_last_wake: dict[str, float] = field(default_factory=dict, init=False)
    approval_max_logged: set[str] = field(default_factory=set, init=False)
    approval_logged: set[str] = field(default_factory=set, init=False)
    # 4c①：审批残留日志按 agent|callId keyed 去重（消息含时变年龄，按文本去重
    # 永不命中——subA 实证 4 轮 4 条）；随 _track_approvals 按 ask 存活集清理。
    residual_logged: set[str] = field(default_factory=set, init=False)
    # 4c②：worker ctx 解析失败已告警过的 agent（恢复可读时移除，防每轮刷屏）。
    ctx_unresolved_logged: set[str] = field(default_factory=set, init=False)
    # T119：statusline ctx 文件源不可用的日志去重（过期/损坏/无匹配按文本键）。
    ctx_file_notes: set[str] = field(default_factory=set, init=False)
    handoff_attempted: bool = field(default=False, init=False)
    handoff_failed_noted: bool = field(default=False, init=False)
    # 2.2.34/13：连续找不到总舵的轮数（找到清零；换舵窗口不累计）。
    helm_missing_rounds: int = field(default=0, init=False)
    helm_missing_invalid_logged: set[str] = field(default_factory=set, init=False)
    # 2.2.32/T76/B2：工位 idle/done 起始时间表（回 working/blocked 清除；重启后从
    # 重启时刻保守起算）与未消费唤醒状态 {key: {done, retries, pending}}——
    # key=receipt|<id> 或 refused|<agent>|<ts>；持久化 guard.state.json。
    agent_idle_since: dict[str, float] = field(default_factory=dict, init=False)
    unconsumed_woken: dict[str, dict] = field(default_factory=dict, init=False)
    unconsumed_restored: bool = field(default=False, init=False)
    # T228：未消费唤醒的聚焦状态仅审计；按 agent 记录上次状态，变化才落一行。
    unconsumed_focus_audit: dict[str, str] = field(
        default_factory=dict, init=False)
    # T47：完成边沿待发队列 {worker|seq: {worker, seq, queuedAt, nextAt, attempts}}
    # 持久化 guard.wake_queue.json；outbox 通知按 notification_id 文件幂等去重。
    pending_edges: dict[str, dict] = field(default_factory=dict, init=False)
    pending_edges_restored: bool = field(default=False, init=False)
    # T140：消费判定「无法判定」日志按边沿去重，避免 blocked 持续时每轮刷日志。
    edge_unknown_logged: set[str] = field(default_factory=set, init=False)
    # T86：完成边沿去重——{worker: {seq, at}}；同一 completion_seq 已叫过且该
    # worker 回执已全部标读时不重复叫（进程内记忆；重启后无 prev_working 边沿）。
    woken_completion: dict[str, dict] = field(default_factory=dict, init=False)
    prev_completion_seq: dict[str, int] = field(default_factory=dict, init=False)
    # T176 A1：聚合窗口内累积的 finished_seqs（flush 叫醒时回写 woken_completion）。
    digest_finished_seqs: dict[str, int] = field(default_factory=dict, init=False)
    _digest_consume_seqs: dict[str, int] = field(default_factory=dict, init=False)
    # T111/FB-082：排队派单重投上次尝试时间（防失败后每轮刷日志/刷子进程）。
    prompt_flush_last: dict[str, float] = field(default_factory=dict, init=False)
    # T111/P2-4：转人工的队列签名（mtime:size）；队列变化前不再自动重投。
    prompt_flush_manual: dict[str, str] = field(default_factory=dict, init=False)
    # T104：Backlog 告警日志去重（同一告警文本只记一次；状态变化/复发再记）。
    backlog_warnings_logged: set[str] = field(default_factory=set, init=False)
    # T141：停滞观察表 {name: {fingerprint, since, last_at, retries, escalated}}；
    # 进程内记忆（重启从重启时刻保守重新计时，不误催正常回合间隙）。
    stall_watch: dict[str, dict] = field(default_factory=dict, init=False)
    # T114：ctx 读取失败历史（持久化 guard.state.json ctxRead，跨重启保留）；
    # ctx_last_known 为进程内最近一次成功读取，失败时并入持久记录用于临近判定。
    ctx_read_state: dict[str, dict] = field(default_factory=dict, init=False)
    ctx_read_restored: bool = field(default=False, init=False)
    ctx_last_known: dict[str, float] = field(default_factory=dict, init=False)
    # T192/FB-124：开工前 ctx 告警按 pane 去重（降到阈值下复位，避免每轮刷屏）。
    pre_edit_ctx_alerted: set[str] = field(default_factory=set, init=False)
    handoff_wait_rounds: int = field(default=0, init=False)
    handoff_close_rounds: int = field(default=0, init=False)
    # FB-104：上次已记录的等待状态（idle 可达不累计轮次，只在状态变化时记日志）。
    handoff_wait_note: str = field(default="", init=False)
    # P2-4：idle 无首报的连续轮数与长窗提醒去重（判定口径不变）。
    handoff_idle_rounds: int = field(default=0, init=False)
    handoff_idle_notified: bool = field(default=False, init=False)
    reaper_rounds: int = field(default=0, init=False)
    # T227：状态 TTL 清理轮次计数（每 STATE_PRUNE_EVERY_ROUNDS 轮执行一次）。
    state_prune_rounds: int = field(default=0, init=False)
    # T204-C：phase=done 后 handoff.new 与 registry 最新 helm 不一致的连续轮数。
    handoff_stale_rounds: int = field(default=0, init=False)
    # 2.2.31 工单 07B：容量叫醒签名（清单不变不重复叫醒）+ >hard 首见时间戳；
    # 工单 08 B-2：升级通知按签名一次性（同 episode 不重发，签名变化复位）。
    capacity_wake_signature: str = field(default="", init=False)
    capacity_first_hard_at: float | None = field(default=None, init=False)
    capacity_escalated_signature: str = field(default="", init=False)
    rework_logged: set[str] = field(default_factory=set, init=False)
    rework_skipped: set[str] = field(default_factory=set, init=False)
    # T83：已提醒过的长期未转 FB（进程内去重，防每轮刷屏）。
    feedback_stale_logged: set[str] = field(default_factory=set, init=False)
    promise_logged: set[str] = field(default_factory=set, init=False)
    project_roots: set[Path] | None = None
    roots_cache: set[Path] | None = field(default=None, init=False)

    def log(self, message: str) -> None:
        if self.log_fn is not None:
            self.log_fn(message)
            return
        line = f"{utc_now()} {_clip_log_message(message)}\n"
        path = self.crew_dir / "guard.log"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                # T227：与轮转共用一把锁；轮转期间等待，避免写旧 inode 丢行。
                with crew_util.file_lock(self.crew_dir / GUARD_LOG_LOCK_FILE,
                                         blocking=True):
                    with path.open("a", encoding="utf-8") as handle:
                        handle.write(line)
                return
            except OSError:
                pass
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line)
        except OSError:
            pass

    def _read_handoff(self) -> dict[str, str]:
        return read_handoff_state(self.crew_dir)

    def _check_feedback_aging(self) -> None:
        """T83：`待复盘` 且无去向超阈值仍挂着的 FB 记 warn（每进程每 ID 一次）。

        只写 guard.log，不叫醒/不通知；立项动作由总舵用 crew-bug.py 完成。
        """
        try:
            config = load_config(self.root)
            path = (self.root
                    / str(config.get("portfolioDir") or ".planning/portfolio")
                    / "feedback.md")
            text = path.read_text(encoding="utf-8")
            stale = backlog_doc.stale_feedback(
                backlog_doc.parse_feedback_text(text), FEEDBACK_STALE_DAYS)
        except Exception:  # noqa: BLE001 - 提醒失败不影响值守
            return
        for row in stale:
            if row.id in self.feedback_stale_logged:
                continue
            self.feedback_stale_logged.add(row.id)
            self.log(f"反馈老化：{row.id} 待复盘 {row.age_days} 天未转 T"
                     f"（用 python3 scripts/crew-bug.py add 立项）")

    def _ctx_observe(self, agents: list[dict], now: float) -> None:
        """2.2.32/T79/D：继任 helm 接手窗口 ctx 观测（只观测不叫醒）。

        guard.handoff phase=done（result=ok，继任实际接手）且带 doneAt 时，对
        继任（handoff new）在 doneAt 起 HANDOFF_CTX_OBSERVE_MINUTES 分钟内每轮
        采样一次 pane ctx（parse_ctx_k），追加 <crew>/guard.ctxobserve.jsonl
        （最小字段 ts/helm/ctx_k/phase，不加推测字段——S6）+ guard.log 一行摘要。
        本批不设阈值/不分类/不告警（n=4 不足标定，样本 ≥10 后随阈值复审）；
        不 wake/不通知/不阻断/不改 ctxWarn/ctxHandoff 既有行为。窗口外/缺
        doneAt（旧文件升级残留）/继任不在册/ctx 解析失败 → 静默跳过本轮。
        重启按 doneAt 续窗不重采（JSONL append-only 时间序列，幂等天然成立）。"""
        state = self._read_handoff()
        if (state.get("phase") != "done" or state.get("result") != "ok"
                or not state.get("new") or not state.get("doneAt")):
            return
        try:
            done_at = datetime.fromisoformat(
                str(state["doneAt"]).replace("Z", "+00:00"))
        except ValueError:
            return
        elapsed = now - done_at.timestamp()
        window = HANDOFF_CTX_OBSERVE_MINUTES * 60
        if elapsed < 0 or elapsed > window:
            return
        successor = str(state["new"])
        agent = next((a for a in agents
                      if isinstance(a, dict)
                      and str(a.get("name") or "") == successor), None)
        if agent is None:
            return
        pane = str(agent.get("pane_id") or "").strip()
        if not pane:
            return
        try:
            text = self.pane_read(pane, 80)
        except Exception:  # noqa: BLE001 - 读失败不记样本、不中断值守
            return
        ctx_k = parse_ctx_k(text)
        if ctx_k is None:
            return
        sample = {"ts": utc_now(), "helm": successor,
                  "ctx_k": ctx_k, "phase": state.get("phase", "")}
        try:
            with open(self.crew_dir / CTX_OBSERVE_FILE, "a",
                      encoding="utf-8") as handle:
                handle.write(json.dumps(sample, ensure_ascii=False) + "\n")
        except OSError as exc:
            self.log(f"ctx 观测写入失败：{type(exc).__name__}: {exc}")
            return
        self.log(f"继任 helm 接手 ctx={ctx_k:g}k"
                 f"（+{int(elapsed // 60)} 分钟，观测窗 {HANDOFF_CTX_OBSERVE_MINUTES} 分钟内）")

    @staticmethod
    def _valid_task_key(task: str) -> bool:
        """task 作为 plan 目录前缀匹配键：拒绝空、NUL、绝对路径与 `..` 段。"""
        if not task or "\x00" in task:
            return False
        if task.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", task):
            return False
        return ".." not in re.split(r"[\\/]", task)

    def _plan_dir_for_task(self, task: str) -> str | None:
        """最长前缀匹配流 plan 目录：task == dir 或 task.startswith(dir + "-" / "/")。
        本仓回执用切片式 task（如 patch-2213-code），需映射回流目录（patch-2213）。"""
        planning = self.root / ".planning"
        try:
            candidates = [path.name for path in planning.iterdir()
                          if path.is_dir() and (path / "task_plan.md").is_file()]
        except OSError:
            return None
        matches = [name for name in candidates
                   if task == name or task.startswith(name + "-")
                   or task.startswith(name + "/")]
        return max(matches, key=len) if matches else None

    def _log_rework_skip(self, task: str, reason: str) -> None:
        if task in self.rework_skipped:
            return
        self.rework_skipped.add(task)
        display = task.replace("\x00", "\\0")
        self.log(f"返工提醒跳过：task={display}（{reason}）")

    def _rework_task_active(self, task: str) -> bool:
        """仅有活跃流 plan 的 task 才做返工提醒：task 按最长前缀映射到
        `.planning/<流>/task_plan.md`，plan 的 Phase 状态未全部 complete 才算活跃。
        无匹配 plan、已收口 plan、非法 task 名与坏 plan 文件都不提醒（S3/A-S5 降噪；
        非法/坏输入记日志一次并跳过，不拖垮整轮）。"""
        if not self._valid_task_key(task):
            self._log_rework_skip(task, "非法 task 名（绝对路径 / .. / NUL）")
            return False
        plan_dir = self._plan_dir_for_task(task)
        if plan_dir is None:
            return False
        plan = self.root / ".planning" / plan_dir / "task_plan.md"
        try:
            text = plan.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            self._log_rework_skip(task, f"plan 读取失败：{type(exc).__name__}: {exc}")
            return False
        statuses = _plan_phase_statuses(text)
        return not statuses or any(status != "complete" for status in statuses)

    def _scan_rework(self) -> list[dict]:
        """统计 <crew-dir>/inbox/*.json 的回执 task；同一活跃 task ≥3 条写一次提醒。
        回执按 receipt_id 去重（缺失回退文件名，R3）；只读回执，不叫醒、不改 plan、
        不删文件；同一 guard 进程内每个 task 只记一次日志。task 按最长前缀映射到
        `.planning/<流>/task_plan.md`；无匹配或 plan 已全部 complete 的 task 不计数
        （历史噪声过滤，S3/A-S5）。"""
        counts: dict[str, int] = {}
        seen: set[str] = set()
        try:
            paths = sorted((self.crew_dir / "inbox").glob("*.json"))
        except OSError:
            paths = []
        for path in paths:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            receipt_id = data.get("receipt_id")
            receipt_key = (receipt_id.strip()
                           if isinstance(receipt_id, str) and receipt_id.strip() else path.name)
            if receipt_key in seen:
                continue
            seen.add(receipt_key)
            task = data.get("task")
            if isinstance(task, str) and task.strip():
                task_key = task.strip()
                counts[task_key] = counts.get(task_key, 0) + 1
        rework = [{"task": task, "receipts": count}
                  for task, count in sorted(counts.items())
                  if count >= REWORK_RECEIPT_THRESHOLD
                  and self._rework_task_active(task)]
        for row in rework:
            if row["task"] in self.rework_logged:
                continue
            self.rework_logged.add(row["task"])
            self.log(f"返工提醒：task={row['task']} 回执 {row['receipts']} 条，"
                     "建议评估是否触发 rework-reset（需人签）")
        return rework

    # —— 承诺漂移巡检（2.2.34 工单 08）：只报两类，不自动改 C 行、不改叫醒逻辑 ——

    def _promise_receipts(self) -> list[tuple[str, dict]]:
        """inbox 回执全量（文件真源，已读不回执状态，不进游标）。"""
        out: list[tuple[str, dict]] = []
        try:
            paths = sorted((self.crew_dir / "inbox").glob("*.json"))
        except OSError:
            return out
        for path in paths:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if (isinstance(data, dict)
                    and str(data.get("kind") or "receipt") != "notification"):
                out.append((path.name, data))
        return out

    def _promise_tickets(self) -> list[dict]:
        """`.scratch/<topic>/issues/*.md` 工单文件（C 行↔ticket 的「工单文件」来源）。"""
        tickets: list[dict] = []
        try:
            paths = sorted((self.root / ".scratch").glob("*/issues/*.md"))
        except OSError:
            return tickets
        for path in paths:
            try:
                text = path.read_text(encoding="utf-8")
                stamp = path.stat().st_mtime
            except (OSError, UnicodeDecodeError):
                continue
            tickets.append({
                "rel": path.relative_to(self.root).as_posix(),
                "topic": path.parent.parent.name,
                "text": text,
                "time": stamp,
            })
        return tickets

    def _promise_registry(self) -> list[dict]:
        try:
            data = json.loads((self.crew_dir / "dispatch-agents.json")
                              .read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if isinstance(data, dict):
            entries = list(data.values())
        elif isinstance(data, list):
            entries = data
        else:
            return []
        return [entry for entry in entries if isinstance(entry, dict)]

    def _promise_in_progress_phases(self) -> list[tuple[str, float]]:
        """所有 plan 中 Status=in_progress 的 Phase 块正文 + plan mtime（相关 Phase 证据）。"""
        phases: list[tuple[str, float]] = []
        try:
            paths = sorted((self.root / ".planning").glob("*/task_plan.md"))
        except OSError:
            return phases
        for path in paths:
            try:
                text = path.read_text(encoding="utf-8")
                mtime = path.stat().st_mtime
            except (OSError, UnicodeDecodeError):
                continue
            for chunk in re.split(r"(?m)^###\s+[Pp]hase\s+\d+", text)[1:]:
                status = STATUS_RE.search(chunk)
                if status and status.group(1) in ("in_progress", "in progress"):
                    phases.append((chunk, mtime))
        return phases

    def _promise_last_activity(self, ident: str, cells: list[str],
                               tickets: list[dict],
                               receipts: list[tuple[str, dict]],
                               t_rows: list[list[str]],
                               registry: list[dict],
                               phases: list[tuple[str, float]]) -> float | None:
        """C 行最近活动时间（epoch）：行内日期 / 关联 ticket mtime / 关联回执 ts /
        引用该 C 编号的 T 行日期 / 关联 topic 的现役工位 startedAt / 相关
        in_progress Phase 的 plan mtime；全无返回 None。"""
        id_re = re.compile(rf"(?<![A-Za-z0-9]){re.escape(ident)}(?![A-Za-z0-9])")
        stamps: list[float] = []
        for cell_text in cells:
            stamp = _promise_day_stamp(cell_text)
            if stamp is not None:
                stamps.append(stamp)
                break
        for body, mtime in phases:
            if id_re.search(body):
                stamps.append(mtime)
        topics: set[str] = set()
        for ticket in tickets:
            if id_re.search(ticket["rel"]) or id_re.search(ticket["text"]):
                stamps.append(ticket["time"])
                topics.add(ticket["topic"])
        for _name, data in receipts:
            if id_re.search(_promise_receipt_text(data)):
                stamp = _promise_stamp(str(data.get("ts") or ""))
                if stamp is not None:
                    stamps.append(stamp)
        for row in t_rows:
            if any(id_re.search(cell_text) for cell_text in row):
                for cell_text in row:
                    stamp = _promise_day_stamp(cell_text)
                    if stamp is not None:
                        stamps.append(stamp)
                        break
        for entry in registry:
            name = str(entry.get("agent") or entry.get("name") or "")
            if not name:
                continue
            if id_re.search(name) or any(topic and topic in name for topic in topics):
                stamp = _promise_stamp(str(entry.get("startedAt") or ""))
                if stamp is not None:
                    stamps.append(stamp)
        return max(stamps) if stamps else None

    def _scan_promise_drifts(self, now: float) -> list[dict]:
        """只报两类承诺漂移（不自动改 C 行、不叫醒、不进 reason）：

        ① `status=captain` 回执引用的 C 编号在 portfolio Backlog 无对应 C 行；
           未引用 C 编号也报（无法核对登记）；
        ② 未完成且未搁置的 C 行 48h 无 ticket/无状态变化（行内日期、ticket mtime、
           关联回执 ts、现役工位 startedAt 全无或均超窗）。

        同一进程每项只记一次 guard.log；返回结构进 `--once --json` 的 `promiseDrifts`。
        """
        config = load_config(self.root)
        cap_prefix = config["backlog"]["captainPrefix"]
        agent_prefix = config["backlog"]["agentPrefix"]
        portfolio = (self.root / config["portfolioDir"] / "task_plan.md").resolve()
        try:
            backlog_lines = _section_lines(portfolio, "Backlog")
        except (OSError, UnicodeDecodeError, ValueError):
            return []
        rows = _promise_cell_rows(backlog_lines, cap_prefix)
        if not rows:
            return []
        by_id = {cells[0]: cells for cells in rows}
        receipts = self._promise_receipts()
        tickets = self._promise_tickets()
        t_rows = _promise_cell_rows(backlog_lines, agent_prefix)
        registry = self._promise_registry()
        phases = self._promise_in_progress_phases()
        drifts: list[dict] = []
        for path_name, data in receipts:
            if str(data.get("status")) != "captain":
                continue
            ids = sorted(set(PROMISE_ID_RE.findall(_promise_receipt_text(data))))
            if ids and all(ident in by_id for ident in ids):
                continue
            receipt_id = str(data.get("receipt_id") or path_name)
            drifts.append({
                "kind": PROMISE_DRIFT_CAPTAIN,
                "receipt": receipt_id,
                "promises": ids,
                "detail": (f"回执 {receipt_id}（status=captain）引用 C 编号无对应 C 行："
                           + "/".join(ids)) if ids else
                          (f"回执 {receipt_id}（status=captain）未引用 C 编号，无法核对登记"),
            })
        for ident, cells in by_id.items():
            if _promise_row_done(cells) or _promise_row_paused(cells):
                continue
            last = self._promise_last_activity(
                ident, cells, tickets, receipts, t_rows, registry, phases)
            if last is not None and now - last <= PROMISE_STALE_HOURS * 3600:
                continue
            if last is None:
                detail = f"C 行 {ident} 48h 无 ticket/无状态变化（无任何活动记录）"
            else:
                hours = max(1, int((now - last) / 3600))
                detail = f"C 行 {ident} 48h 无 ticket/无状态变化（最近 {hours}h 前）"
            drifts.append({
                "kind": PROMISE_DRIFT_STALE,
                "id": ident,
                "hours": None if last is None else max(1, int((now - last) / 3600)),
                "detail": detail,
            })
        for drift in drifts:
            key = f"{drift['kind']}|{drift.get('receipt') or drift.get('id')}"
            if key in self.promise_logged:
                continue
            self.promise_logged.add(key)
            self.log(f"承诺漂移：{drift['detail']}")
        return drifts

    # —— 2.2.32/T76/B2 未消费唤醒桶（兜底：refused 复投 / unrouted 后建 /
    # done 残留未读；跨项目不注入为既定安全取舍，由收件方舵轮询兜底） ——

    def _track_agent_idle(self, agents: list[dict], now: float) -> None:
        """维护工位 idle/done 起始时间表；状态回 working/blocked 或工位消失时清除。
        重启后从重启时刻保守起算（多等一个观察窗，不误叫正常回合间隙）。"""
        seen: set[str] = set()
        for agent in agents:
            name = str(agent.get("name") or "")
            if not name:
                continue
            seen.add(name)
            if str(agent.get("agent_status") or "") in ("idle", "done"):
                self.agent_idle_since.setdefault(name, now)
            else:
                self.agent_idle_since.pop(name, None)
        for name in list(self.agent_idle_since):
            if name not in seen:
                del self.agent_idle_since[name]

    def _read_cursor_ids(self) -> set[str]:
        """已读游标 id 集合；缺失/损坏按全量未读处理（fail-safe，与 crew-msg 同口径）。"""
        try:
            cursor = json.loads(
                (self.crew_dir / "inbox-read-cursor.json").read_text(encoding="utf-8"))
            return {str(k) for k in (cursor.get("read") or {})}
        except (OSError, ValueError, AttributeError):
            return set()

    def _inbox_receipts(self) -> list[dict]:
        try:
            paths = sorted((self.crew_dir / "inbox").glob("*.json"))
        except OSError:
            return []
        out: list[dict] = []
        for path in paths:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                out.append(data)
        return out

    def _unread_inbox_receipts(self) -> list[dict]:
        """本 crew inbox 未消费回执（按 crew-msg 只读游标判定；guard 不代标读）。"""
        read_ids = self._read_cursor_ids()
        return [data for data in self._inbox_receipts()
                if str(data.get("receipt_id") or "") not in read_ids]

    def _worker_task_starts(self, names: set[str]) -> dict[str, float]:
        """各 worker 当前任务起点（agent-log 最近一次 start / 成功派单 ts）。

        T141 残余：队列重投（`queuedFlush`）不推进任务起点——它只是把首报窗口
        内已派单的同一工单补投，若算新起点会把已完成回执挤到起点之前而误催。
        新工单的起点仍由入队行（result=queued）或正常派单行给出。
        """
        wanted = {name for name in names if name}
        found: dict[str, float] = {}
        if not wanted:
            return found
        try:
            lines = (self.crew_dir / "agent-log.jsonl").read_text(
                encoding="utf-8").splitlines()
        except OSError:
            return found
        for line in reversed(lines):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            name = str(row.get("agent") or "")
            if name not in wanted or name in found:
                continue
            if not (row.get("action") == "start"
                    or (row.get("action") == "prompt"
                        and row.get("result") in ("ok", "queued")
                        and not row.get("queuedFlush"))):
                continue
            ts = parse_iso_ts(row.get("ts"))
            if ts is not None:
                found[name] = ts
            if len(found) == len(wanted):
                break
        return found

    def _worker_has_current_receipt(self, name: str,
                                    since: float | None) -> bool:
        """该 worker 对本轮任务是否有回执（T111/P1-2）。

        判定：任一未读回执，或 ts ≥ 本轮任务起点（start/成功派单）的回执。
        历史已读回执不算，避免复用工位的旧回执掩盖本次无回执。
        """
        read_ids = self._read_cursor_ids()
        for data in self._inbox_receipts():
            if str(data.get("from") or "") != name:
                continue
            receipt_id = str(data.get("receipt_id") or "")
            if receipt_id and receipt_id not in read_ids:
                return True
            if since is not None:
                ts = parse_iso_ts(data.get("ts"))
                if ts is not None and ts >= since:
                    return True
        return False

    @staticmethod
    def _is_evidence_path(path: str) -> bool:
        """T143：证据落点路径（任一 `evidence/` 目录段）不是交付改动。

        覆盖 receipts.md 的证据落点：`.planning/**/evidence/**`、
        `docs/evidence/**`；首报常把首报文件列进 changed_files。
        """
        parts = str(path or "").strip().replace("\\", "/").split("/")
        return "evidence" in [part for part in parts if part]

    @staticmethod
    def _receipt_is_done(receipt: dict) -> bool:
        return str(receipt.get("status") or "") == "done"

    REPORT_RECEIPT_KINDS = ("review", "audit", "scout", "investigation", "ops")
    EVIDENCE_ALLOWED_DIRS = ("docs", ".planning")

    def _evidence_file_exists(self, ref: object,
                              cwd: str | None = None) -> bool:
        """T143/P2-1：报告类 evidence 须指向项目内 `docs/`/`.planning/` 文件。

        支持 `report:<路径>` 前缀与「（N 行 / M 字节）」注记；按项目根与工位
        cwd 解析并 resolve，穿越后越出允许目录（或目录不存在）不算交付。
        收窄自证面：任意路径/常量串不能算报告交付。
        """
        text = str(ref or "").strip()
        for prefix in ("report:", "evidence:", "commit:", "receipt:",
                       "changelog:"):
            if text.startswith(prefix):
                text = text[len(prefix):].strip()
                break
        text = re.split(r"[\s（(]", text, maxsplit=1)[0]
        if not text:
            return False
        path = Path(text)
        bases = [self.root] + ([Path(cwd)] if cwd else [])
        for base in bases:
            try:
                base = base.resolve()
                candidate = (path if path.is_absolute()
                             else base / path).resolve()
            except (OSError, RuntimeError):
                continue
            if not candidate.is_file():
                continue
            for allowed in self.EVIDENCE_ALLOWED_DIRS:
                allowed_root = (base / allowed).resolve()
                if (candidate == allowed_root
                        or allowed_root in candidate.parents):
                    return True
        return False

    def _is_first_report_review_delivery(self, receipt: dict) -> bool:
        """T172/FB-109：首条 review 完工回执——completion=complete 且有固定评审 commit。

        只收 review；ops/audit/scout/investigation 首报仍按首报（T143）。无
        review_commit/commit 的 review 首报同样按首报，避免把「刚就位」当交付。
        """
        return (str(receipt.get("kind") or "") == "review"
                and str(receipt.get("completion") or "") == "complete"
                and bool(str(receipt.get("review_commit") or "").strip()
                         or str(receipt.get("commit") or "").strip()))

    def _is_first_report_delivery(self, receipt: dict) -> bool:
        """T143/P1-1：首注入后第一条回执＝首报，只认 commit/非证据 changed_files。

        仅 evidence 路径（含报告类 kind）不能让首报计交付——真实首报常把首报
        文件写进证据目录且 evidence 指向它。报告类交付只在首报之后成立。
        """
        if not self._receipt_is_done(receipt):
            return False
        if str(receipt.get("commit") or "").strip():
            return True
        for path in receipt.get("changed_files") or []:
            text = str(path).strip()
            if text and not self._is_evidence_path(text):
                return True
        return False

    def _is_work_receipt(self, receipt: dict,
                         cwd: str | None = None) -> bool:
        """T143 新派单判据：status=done 且（commit 或非证据路径 changed_files）。

        `evidence[]` 与 `evidence/` 目录段路径不算交付（p2 两工位首报带证据
        路径被当成已交付、停住后不催）。报告类回执（review/audit/scout/
        investigation/ops）的交付物就是报告本身，evidence 指向存在的文件时
        计交付；work/design 仍须 commit/changed_files。
        """
        if not self._receipt_is_done(receipt):
            return False
        if str(receipt.get("commit") or "").strip():
            return True
        for path in receipt.get("changed_files") or []:
            text = str(path).strip()
            if text and not self._is_evidence_path(text):
                return True
        if str(receipt.get("kind") or "") in self.REPORT_RECEIPT_KINDS:
            return any(self._evidence_file_exists(ref, cwd)
                       for ref in receipt.get("evidence") or [])
        return False

    @classmethod
    def _is_legacy_work_receipt(cls, receipt: dict) -> bool:
        """T143 兼容：无首注入标记的旧派单沿用证据优先（不误催已完成）。

        兼容路径只覆盖 qoder/opencode 旧派单与更早日志——claude 自 2.2.44
        起首注入即记 `focus=first-inject`，旧 claude 工位同样走收紧判据。
        """
        if not cls._receipt_is_done(receipt):
            return False
        if receipt.get("changed_files"):
            return True
        if str(receipt.get("commit") or "").strip():
            return True
        return bool(receipt.get("evidence"))

    def _latest_first_inject_ts(self, name: str) -> float | None:
        """T143/P1-1：该工位最近一次派单首注入时间（无标记返回 None）。

        首注入行由 dispatch 写 agent-log（focus=first-inject；T143 起带
        kind=first-report，兼容 task=first-report）。用它锁定首注入后的
        第一条回执＝首报，不做时间窗口丢弃（完工回执可能早于首条实际投递）。
        """
        try:
            lines = (self.crew_dir / "agent-log.jsonl").read_text(
                encoding="utf-8").splitlines()
        except OSError:
            return None
        for line in reversed(lines):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("agent") != name:
                continue
            if row.get("action") != "prompt":
                continue
            if not (str(row.get("focus") or "") == "first-inject"
                    or str(row.get("kind") or "") == "first-report"
                    or str(row.get("task") or "") == "first-report"):
                continue
            ts = parse_iso_ts(row.get("ts"))
            if ts is not None:
                return ts
        return None

    # T145/P1-1：flush 投递行与其（修复前落盘/合成）标记行的秒级偏差容忍。
    TASK_MARKER_FLUSH_TOLERANCE = 2.0

    def _latest_task_dispatch(self, name: str) -> tuple[float | None, str]:
        """T145：该工位最近一次「直投」任务级派单标记（ts, task）。

        dispatch 实际投递带 task 的提示后落 `action=task-marker`/
        `focus=task-inject`/`kind=task-dispatch` 行；复用工位（同名重派、不重新
        start）没有新的 first-inject，用该行作为任务级首报窗口起点。

        P1-1：flush/queuedFlush 是首报窗口内重投，不构成任务级起点（与
        `_worker_task_starts` 排除 queuedFlush 同口径）。dispatch 已不在 flush
        路径落新标记；对修复前落盘或外部合成的「与 queuedFlush 投递同刻
        （≤2s、同 task）」标记，同样跳过——否则窗口会被推到重投时刻，已完工
        报告类工位的完工回执会被误判为首报。
        """
        try:
            lines = (self.crew_dir / "agent-log.jsonl").read_text(
                encoding="utf-8").splitlines()
        except OSError:
            return None, ""
        flush_rows: list[tuple[float, str]] = []
        markers: list[tuple[float, str]] = []
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("agent") != name:
                continue
            ts = parse_iso_ts(row.get("ts"))
            if ts is None:
                continue
            task = str(row.get("task") or "").strip()
            if row.get("action") == "prompt" and row.get("queuedFlush"):
                flush_rows.append((ts, task))
            elif (row.get("action") == "task-marker"
                    and str(row.get("focus") or "") == "task-inject"):
                markers.append((ts, task))
        for ts, task in reversed(markers):
            if not task:
                continue
            if any(
                    abs(ts - flush_ts) <= self.TASK_MARKER_FLUSH_TOLERANCE
                    and (not flush_task or flush_task == task
                         or self._receipt_task_matches(task, flush_task)
                         or self._receipt_task_matches(flush_task, task))
                    for flush_ts, flush_task in flush_rows):
                continue
            return ts, task
        return None, ""

    @staticmethod
    def _receipt_task_matches(receipt_task: str, task_id: str) -> bool:
        """回执 task 是否归属当前任务（等值或带分隔后缀，避免 T1 误配 T145）。"""
        text = str(receipt_task or "").strip()
        task = str(task_id or "").strip()
        if not text or not task:
            return False
        if text == task:
            return True
        if not text.startswith(task):
            return False
        rest = text[len(task):len(task) + 1]
        return bool(rest) and not rest.isalnum()

    @staticmethod
    def _first_report_fingerprint(receipt: dict) -> tuple[str, tuple[str, ...]]:
        """T145/P2-2：回执内容指纹（summary + evidence 集合），用于确认重复投递。

        evidence 容错归一：数组按元素、字符串按单条、None/缺失为空集合
        （T150/P2-3：旧码对字符串逐字符迭代，指纹失真）。
        """
        summary = str(receipt.get("summary") or "").strip()
        raw = receipt.get("evidence")
        if isinstance(raw, str):
            items = [raw]
        elif isinstance(raw, (list, tuple)):
            items = list(raw)
        elif raw is None:
            items = []
        else:
            items = [raw]
        evidence = tuple(sorted(str(item).strip() for item in items))
        return summary, evidence

    def _is_duplicate_first_report(self, receipt: dict, first_report: dict | None,
                                   task_id: str) -> bool:
        """T145/P2-2：仅当与窗口首报内容一致时判为重复投递（不计交付）。

        评审第 2 轮指出：按 summary 含「首报」文本单向判定会反向误伤
        report-kind 完工回执（无 commit、仅带有效 evidence）。改为内容关联：
        同 task、同 summary、同 evidence 且双方都无 commit/非证据路径
        changed_files 才排除；report-kind 完工回执即使 summary 含「首报」
        也优先按交付（`_is_work_receipt`）。
        """
        if not task_id or not isinstance(first_report, dict):
            return False
        if not self._receipt_task_matches(
                str(receipt.get("task") or ""), task_id):
            return False
        if (self._is_first_report_delivery(receipt)
                or self._is_first_report_delivery(first_report)):
            return False
        return (self._first_report_fingerprint(receipt)
                == self._first_report_fingerprint(first_report))

    def _worker_receipt_state(self, name: str, since: float | None,
                              cwd: str | None = None) -> tuple[bool, bool]:
        """T143/T145：一次扫描返回（本任务有工作回执, 最近回执 blocked/captain）。

        首报窗口起点＝工位首注入与「直投」任务级派单标记（`focus=task-inject`，
        flush 重投不算，见 `_latest_task_dispatch`）的较晚者；有任务级标记时
        首报候选须归属当前 task（P2-2）。窗口内第一条回执＝首报：只认 commit/
        非证据 changed_files，报告类 evidence 不在首报生效（真实首报会把首报
        文件写进证据目录）。首报之后的回执按收紧判据（`_is_work_receipt`，含
        报告类 evidence），仅当与窗口首报内容一致（同 task/summary/evidence）
        时才按重复投递排除（`_is_duplicate_first_report`，report-kind 完工
        回执即使 summary 含「首报」也按交付）；首条 review 完工回执（显式
        completion=complete 且带 review_commit/commit）即使位于首报位也按
        工作回执认报告交付（T172）；其余报告类/无 commit 首报维持首报语义。
        无标记的旧派单（qoder/opencode）沿用证据优先。P2-3：最近一条回执（本任务起点后）为
        blocked/captain 的工位不再收停滞催办。
        """
        if since is None:
            return False, False
        task_inject_at, task_id = self._latest_task_dispatch(name)
        inject_marks = [ts for ts in (self._latest_first_inject_ts(name),
                                      task_inject_at) if ts is not None]
        inject_at = max(inject_marks) if inject_marks else None
        receipts = [data for data in self._inbox_receipts()
                    if str(data.get("from") or "") == name]
        first_report_rid = ""
        first_report: dict | None = None
        if inject_at is not None:
            candidates = []
            for index, data in enumerate(receipts):
                # P2-2：有任务级标记时首报候选须归属当前 task；否则并行多任务
                # 时旧任务回执会占住「首报位」，把新任务首报误当工作回执。
                if task_id and not self._receipt_task_matches(
                        str(data.get("task") or ""), task_id):
                    continue
                ts = parse_iso_ts(data.get("ts"))
                if ts is not None and ts >= inject_at:
                    candidates.append((ts, index, data))
            if candidates:
                _, _, first = min(candidates, key=lambda item: item[:2])
                first_report_rid = str(first.get("receipt_id") or "")
                first_report = first
        has_work = False
        latest_ts = None
        latest_status = ""
        for data in receipts:
            ts = parse_iso_ts(data.get("ts"))
            if ts is None:
                continue
            if latest_ts is None or ts > latest_ts:
                latest_ts, latest_status = ts, str(data.get("status") or "")
            if ts < since:
                continue
            if inject_at is None:
                matched = self._is_legacy_work_receipt(data)
            elif (first_report_rid
                    and str(data.get("receipt_id") or "") == first_report_rid):
                # T172/FB-109：仅 review 完工回执（显式 completion=complete
                # 且带 review_commit/commit）在任务窗口首条也按工作回执认交付；
                # 其余报告类首报（ops/audit/scout/investigation）与无 commit 的
                # review 首报维持首报语义，停摆仍催（T143）。
                if self._is_first_report_review_delivery(data):
                    matched = self._is_work_receipt(data, cwd)
                else:
                    matched = self._is_first_report_delivery(data)
            else:
                matched = self._is_work_receipt(data, cwd)
                if matched and self._is_duplicate_first_report(
                        data, first_report, task_id):
                    matched = False
            if matched:
                has_work = True
        blocked = (latest_ts is not None and latest_ts >= since
                   and latest_status in ("blocked", "captain"))
        return has_work, blocked

    def _audit_agent_log(self, action: str, name: str, **fields) -> None:
        """T141：停滞判定审计行落 agent-log（stall-detect/skip/inject/escalate）。"""
        row = {"ts": utc_now(), "action": action, "agent": name,
               "caller": "guard", **fields}
        try:
            path = self.crew_dir / "agent-log.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError as exc:
            self.log(f"agent-log 审计写入失败（{action}/{name}）：{exc}")

    def _worker_output_fingerprint(self, agent: dict) -> str | None:
        """T141：输出指纹优先 herdr completion_seq；无 seq 返回 None 不重投。

        不用 pane 文本：提示框/时钟等易变内容会让指纹每轮变化，导致永不触发
        或误触发；无 seq 时保守放弃（少催无害）。
        """
        seq = agent.get("completion_seq")
        if isinstance(seq, int):
            return f"seq:{seq}"
        return None

    def _scan_stalled_workers(self, workers: list[dict], registry: dict,
                              now: float) -> None:
        """T141：done 且本任务无工作回执、输出未变 ≥ 阈值 → 限次重投/升级。

        判定顺序：done → 非探针、非编排角色 → 有任务起点 → 本任务无工作回执
        （首报不计）→ completion_seq 连续未变。到点后先复用未消费唤醒的
        聚焦/审批 defer 门：被延后只审计、不注入、不耗重试。重投间隔同为
        STALL_MIN_SECONDS，最多 STALL_RETRY_MAX 次；仍未响应 notify 升级一次。
        """
        queued = self._queued_prompt_agents()
        for agent in workers:
            name = str(agent.get("name") or "").strip()
            if not name:
                continue
            if (str(agent.get("agent_status") or "") != "done"
                    or name in queued):
                self.stall_watch.pop(name, None)
                continue
            info = registry.get(name) if isinstance(registry, dict) else None
            role = (str(info.get("role") or "").strip().lower()
                    if isinstance(info, dict) else "")
            if role in ("helm", "firstmate") or is_probe_agent(agent):
                self.stall_watch.pop(name, None)
                continue
            start = self._worker_task_starts({name}).get(name)
            # T143：首报不算交付，停住仍要催；工作回执按收紧判据免催。
            # P2-3：最近回执 blocked/captain 的工位不再收「继续执行/升级」。
            has_work, receipt_blocked = (
                self._worker_receipt_state(name, start, agent.get("cwd")))
            if start is None or receipt_blocked or has_work:
                self.stall_watch.pop(name, None)
                continue
            fingerprint = self._worker_output_fingerprint(agent)
            if fingerprint is None:
                continue
            entry = self.stall_watch.get(name)
            if entry is None or entry.get("fingerprint") != fingerprint:
                # 新输出或首次观察：静默重置计时（不逐轮记日志，避免回合间隙刷屏）。
                self.stall_watch[name] = {
                    "fingerprint": fingerprint, "since": now, "last_at": now,
                    "retries": 0, "escalated": False,
                    "detected": False, "skipReason": ""}
                continue
            self._advance_stalled_worker(agent, name, entry, fingerprint, now)
        seen = {str(agent.get("name") or "").strip() for agent in workers}
        for name in list(self.stall_watch):
            if name not in seen:
                self.stall_watch.pop(name, None)

    def _stall_owned(self) -> bool:
        """T233 M2：stall 通道是否由引擎接管；熔断期内回退旧路径。"""
        until = float(getattr(self, "_stall_circuit_until", 0) or 0)
        if until:
            if time.time() < until:
                return False
            self._stall_circuit_until = 0
            self.log("stall 引擎熔断恢复，重新接管")
        try:
            import crew_wake_stall
            return crew_wake_stall.owns(self.root)
        except Exception:  # noqa: BLE001 - 模块/配置异常按未接管
            return False

    def _stall_engine_step(self, agent: dict, name: str, entry: dict,
                           fingerprint: str, defer_reason: str | None,
                           now: float) -> None:
        """旧动作完全让位；引擎每工位至多一次注入。异常审计+告警。"""
        try:
            import crew_wake_stall
            crew_wake_stall.process(
                self, name=name, agent=agent, entry=entry,
                fingerprint=fingerprint, defer_reason=defer_reason, now=now)
            self._stall_error_streak = 0
            return
        except Exception as exc:  # noqa: BLE001 - 不得静默丢停滞重投
            self._stall_error_streak = int(
                getattr(self, "_stall_error_streak", 0)) + 1
            self.log(f"stall 引擎异常：{type(exc).__name__}: {exc}")
            message = (f"stall 引擎异常（{type(exc).__name__}），"
                       f"{name} 停滞重投本轮跳过")
            try:
                import crew_wake_edge
                crew_wake_edge.audit_event(self.crew_dir, {
                    "ts": now, "kind": "wake-engine-error",
                    "channel": "stall-reinject", "event_id":
                    f"stall:{name}|{fingerprint}", "error": type(exc).__name__})
                self._write_notification(message, receipt_required=True)
                self._notify_logged("guard 停滞引擎异常", message,
                                    "stall-engine-error")
            except Exception:  # noqa: BLE001
                pass
            if self._stall_error_streak >= EDGE_ENGINE_ERROR_LIMIT:
                self._stall_circuit_until = time.time() + EDGE_ENGINE_CIRCUIT_SECONDS
                streak = self._stall_error_streak
                self._stall_error_streak = 0
                self.log(f"stall 引擎连续 {streak} 轮异常，"
                         f"熔断回退旧路径 {EDGE_ENGINE_CIRCUIT_SECONDS}s")
                try:
                    import crew_wake_edge
                    crew_wake_edge.audit_event(self.crew_dir, {
                        "ts": now, "kind": "wake-engine-circuit-open",
                        "channel": "stall-reinject",
                        "event_id": f"stall:{name}|{fingerprint}",
                        "streak": streak})
                except Exception:  # noqa: BLE001
                    pass

    def _advance_stalled_worker(self, agent: dict, name: str, entry: dict,
                                fingerprint: str, now: float) -> None:
        """T141：单个停滞工位到点处置（defer 安全门 → 限次重投 → 升级）。"""
        if entry.get("escalated"):
            return
        due_at = max(float(entry.get("since") or now),
                     float(entry.get("last_at") or 0.0)) + STALL_MIN_SECONDS
        if now < due_at:
            return
        retries = int(entry.get("retries") or 0)
        if not entry.get("detected"):
            entry["detected"] = True
            self._audit_agent_log(
                "stall-detect", name, fingerprint=fingerprint, retries=retries,
                elapsed=int(now - float(entry.get("since") or now)))
        # P1-1/T228：复用未消费唤醒的审批/输入区安全门；被延后不注入、不耗重试。
        defer_reason = self._unconsumed_defer_reason(agent, now)
        if self._stall_owned():
            self._stall_engine_step(
                agent, name, entry, fingerprint, defer_reason, now)
            return
        if defer_reason:
            if entry.get("skipReason") != defer_reason:
                entry["skipReason"] = defer_reason
                self.log(f"停滞重投延后（{name}：{defer_reason}，"
                         "不注入、不耗重试）")
                self._audit_agent_log(
                    "stall-skip", name, reason=defer_reason,
                    retries=retries, fingerprint=fingerprint)
            return
        entry["skipReason"] = ""
        if retries < STALL_RETRY_MAX:
            entry["retries"] = retries + 1
            entry["last_at"] = now
            try:
                prompted = bool(self.prompt(name, STALL_REINJECT_TEMPLATE))
            except Exception as exc:  # noqa: BLE001 - 注入失败按限次继续
                prompted = False
                self.log(f"停滞重投注入异常（{name}）："
                         f"{type(exc).__name__}: {exc}")
            self.log(f"停滞重投 {entry['retries']}/{STALL_RETRY_MAX}"
                     f"（{name}，{'已注入' if prompted else '注入失败'}）："
                     f"输出 {fingerprint} 连续 "
                     f"{int(now - float(entry.get('since') or now))}s 未变")
            self._audit_agent_log(
                "stall-inject", name, retry=entry["retries"],
                max=STALL_RETRY_MAX, prompted=prompted,
                fingerprint=fingerprint)
            return
        entry["escalated"] = True
        self.log(f"停滞重投 {STALL_RETRY_MAX} 次仍未响应（{name}），"
                 "升级通知后停止")
        self._audit_agent_log(
            "stall-escalate", name, retries=STALL_RETRY_MAX,
            fingerprint=fingerprint)
        try:
            self.notify(
                "guard 停滞升级",
                f"{name} 接单后已重投 {STALL_RETRY_MAX} 次仍无新输出/回执，"
                "请人工查看 pane 或重派。")
        except Exception as exc:  # noqa: BLE001 - 通知失败不阻断值守
            self.log(f"guard 通知失败：{type(exc).__name__}: {exc}")

    def _log_backlog_warnings(self, warnings: list[str]) -> None:
        """T104：同一告警文本只记一次；消失后复发再记（状态变化重新告警）。"""
        current = set(warnings)
        for message in warnings:
            if message not in self.backlog_warnings_logged:
                self.log(message)
        self.backlog_warnings_logged = current

    def _worker_receipts_all_read(self, name: str) -> bool:
        """该 worker 名下回执全部已标读（无回执时返回 False，不据此抑制叫醒）。"""
        read_ids = self._read_cursor_ids()
        total = unread = 0
        for data in self._inbox_receipts():
            if str(data.get("from") or "") != name:
                continue
            total += 1
            if str(data.get("receipt_id") or "") not in read_ids:
                unread += 1
        return total > 0 and unread == 0

    def _unread_done_receipts(self) -> list[dict]:
        """未读 `status=done` 且收件方为现役 helm 的回执（T205）。

        精确匹配 `to=现役 helm`（复用 `resolve_recipient_names`，泛化 `helm`
        解析为当前实例），排除 `from=自己` 与旧代际 helm 名；无 `to` 的回执
        不再计入（此前会误含旧舵/自发回执）。silent 档「未读完成 N」与升级
        判定共用本口径。
        """
        try:
            registry_roles = self._dispatch_registry()
        except Exception:  # noqa: BLE001 - 注册表不可读按配置名兜底
            registry_roles = {}
        return [
            receipt for receipt in self._unread_inbox_receipts()
            if str(receipt.get("status") or "") == "done"
            and str(receipt.get("from") or "").strip() != self.helm
            and self._receipt_targets_helm(receipt, registry_roles)
        ]

    @staticmethod
    def _match_unconsumed_owner(receipt: dict, name: str) -> bool:
        """保守归属（2.2.32 补强）：优先 receipt['to'] == name 精确命中
        （crew-msg write 落的收件方字段）；无 to 才回退 work_slot/task/findings
        正文匹配；发送方自己排除（D7 B2-①：匹配不上跳过＋记日志，宁可漏叫
        不叫错）。"""
        if str(receipt.get("from") or "") == name:
            return False
        to = str(receipt.get("to") or "").strip()
        if to:
            return to == name
        findings = receipt.get("findings")
        hay = " ".join(filter(None, [
            str(receipt.get("work_slot") or ""),
            str(receipt.get("task") or ""),
            " ".join(str(x) for x in findings) if isinstance(findings, list) else "",
        ]))
        return name in hay

    def _refused_prompts(self) -> list[dict]:
        """agent-log.jsonl 近窗口内 result=refused 的 prompt 行（含目标 agent 名），
        供 dispatch prompt 聚焦/审批拒后的兜底复投提醒。"""
        path = self.crew_dir / "agent-log.jsonl"
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        rows: list[dict] = []
        for line in lines[-UNCONSUMED_LOG_WINDOW:]:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if (isinstance(row, dict) and row.get("action") == "prompt"
                    and row.get("result") == "refused"):
                rows.append(row)
        return rows

    def _persist_unconsumed(self) -> None:
        """unconsumedWake 并入 guard.state.json（合并读改写，不覆盖其它键；写失败
        只记日志）。_write_idle_state 亦恒带该键，两写入路径互不丢。

        首轮护栏：state 文件不存在且队列为空时直接 return——主流程 idle 基线
        以「文件是否存在」判首轮（首轮建基线静默），此处预创建空文件会让首轮
        被当成 diff 误叫醒（IdleChangeWakeTest 10 例回归实证）。"""
        state = self._read_idle_state()
        if state is None and not self.unconsumed_woken:
            return
        if state is None:
            state = {"version": IDLE_CHANGE_STATE_VERSION,
                     "buckets": {}, "pendingNotify": None}
        state["unconsumedWake"] = self.unconsumed_woken
        try:
            atomic_write_text(
                self.crew_dir / IDLE_CHANGE_STATE_FILE,
                json.dumps(state, ensure_ascii=False, indent=1))
        except OSError as exc:
            self.log(f"guard.state.json 写入失败（unconsumed）：{type(exc).__name__}: {exc}")

    def _restore_unconsumed(self) -> None:
        """跨重启恢复未消费唤醒状态（S1：旧文件无 unconsumedWake 键=空队列）。"""
        state = self._read_idle_state()
        saved = state.get("unconsumedWake") if isinstance(state, dict) else None
        if isinstance(saved, dict):
            self.unconsumed_woken = {
                str(k): dict(v) for k, v in saved.items() if isinstance(v, dict)}

    def _collect_unconsumed_candidates(
            self, agents: list[dict],
            unread: list[dict]) -> tuple[dict, set[str]]:
        candidates: dict[str, list[tuple[str, str]]] = {}
        matched_keys: set[str] = set()
        try:
            registry_roles = self._dispatch_registry()
        except Exception:  # noqa: BLE001 - 注册表不可读按精确匹配
            registry_roles = {}
        for receipt in unread[:UNCONSUMED_QUEUE_MAX]:
            # T86：已 herdr 直投的回执不再列入未消费清单（避免重复提醒）
            if str(receipt.get("delivery") or "") == "herdr":
                continue
            rid = str(receipt.get("receipt_id") or "")
            to = str(receipt.get("to") or "").strip()
            sender = str(receipt.get("from") or "").strip()
            for agent in agents:
                name = str(agent.get("name") or "")
                matched = self._match_unconsumed_owner(receipt, name)
                if (not matched and to in crew_identity.GENERIC_RECIPIENT_ROLES
                        and sender != name):
                    # P2-1：泛化收件人也不唤醒发送方，防自我唤醒。
                    matched = name in crew_identity.resolve_recipient_names(
                        self.root, to, registry_roles)
                if name and matched:
                    match_key = f"receipt|{rid}"
                    matched_keys.add(match_key)
                    # P2-3：多实例泛化按实例去重唤醒——同一回执对每个归属实例
                    # 各叫一次；唤醒状态键带实例名，避免首实例 done 后其余
                    # 实例被全局 key 吞掉。
                    candidates.setdefault(name, []).append(
                        (f"{match_key}|{name}",
                         f"回执 {rid}（task={receipt.get('task') or '—'}）"))
        for row in self._refused_prompts()[:UNCONSUMED_QUEUE_MAX]:
            target = str(row.get("agent") or "")
            if not target:
                continue
            key = f"refused|{target}|{row.get('ts')}"
            matched_keys.add(key)
            candidates.setdefault(target, []).append(
                (key, f"被拒派单（task={row.get('task') or '—'}）"))
        return candidates, matched_keys

    def _unconsumed_eligible(self, name: str, agent: dict,
                             registry_roles: dict, now: float) -> bool:
        if (str(agent.get("agent_status") or "") not in ("idle", "done")
                or is_probe_agent(agent) or self._excluded(agent)):
            return False
        info = registry_roles.get(name) if isinstance(registry_roles, dict) else None
        role = (str(info.get("role")) if isinstance(info, dict)
                else "").strip().lower()
        if role == "helm" or name.startswith("helm"):
            return False
        idle_since = self.agent_idle_since.get(name)
        return idle_since is not None and now - idle_since >= UNCONSUMED_MIN_IDLE_SECONDS

    def _unconsumed_focus_audit(self, name: str, focused: bool | None,
                                reason: str) -> None:
        """T228：聚焦只记审计（状态变化时一行），不再作为注入门。"""
        if not name:
            return
        state = ("focused" if focused is True
                 else "unfocused" if focused is False
                 else f"unknown:{reason}")
        if self.unconsumed_focus_audit.get(name) == state:
            return
        if len(self.unconsumed_focus_audit) >= 200:
            self.unconsumed_focus_audit.clear()
        self.unconsumed_focus_audit[name] = state
        self._audit_agent_log(
            "unconsumed-focus", name, focused=focused, reason=reason)

    def _unconsumed_defer_reason(self, agent: dict, now: float) -> str | None:
        """T228：与主 wake 通道对齐——聚焦只审计，按输入区 verdict 判定。

        可信 content 才延后保护草稿；empty/unknown/degraded 均放行
        （未知读屏不当内容拒绝，可靠性优先）。
        """
        name = str(agent.get("name") or "").strip()
        if self._detect_stuck([agent], now):
            return "目标有未闭合审批"
        focused, focus_reason = self._pane_focus_state(agent)
        self._unconsumed_focus_audit(name, focused, focus_reason)
        if name == self.helm and self.wake_input_verdict is not None:
            # 本轮 `_wake` 已判定过，直接复用，避免同一轮重复读屏。
            verdict = self.wake_input_verdict
        else:
            verdict = self._input_verdict(name) if name else {
                "verdict": "unknown", "reason": "agent_name_missing",
                "evidence": {}}
        vstate = str(verdict.get("verdict") or "")
        degraded = self._verdict_degraded(verdict)
        if self._content_engine_eligible(agent) and (
                vstate in ("content", "unknown", "degraded") or degraded):
            crew_prompt_box.audit(
                self.crew_dir, self.helm, verdict, "skip",
                {"entry": "guard", "role": "helm",
                 "content_owned_by_engine": True})
            return "wake-file"
        if vstate == "empty":
            return None
        if vstate == "content" and not degraded:
            self._audit_agent_log(
                "unconsumed-defer", name, reason="trusted-content",
                focused=focused, **self._content_meta(verdict))
            return "目标输入区有可信草稿"
        # T228/P2-4：unknown/degraded 不可信，清空复核后放行；helm 本轮
        # _wake 已做过清空复核（失败才写 wake-file），不重复按键。
        if name == self.helm and self.wake_input_verdict is not None:
            return "输入区不可信（本轮清空复核未通过）"
        if self.content_fallback_dry_run:
            self._audit_agent_log(
                "unconsumed-clear-dry-run", name, reason="dry-run",
                focused=focused, verdict=verdict.get("verdict"),
                **self._content_meta(verdict))
            return "输入区不可信（dry-run 不清空）"
        pane = self._agent_pane(agent)
        if not pane:
            return "输入区不可信且 pane 无法解析"
        cleared, clear_meta = self._clear_input_attempts(pane, target=name)
        if cleared:
            self._audit_agent_log(
                "unconsumed-clear", name, pane_id=pane,
                verdict=verdict.get("verdict"),
                reason=verdict.get("reason"), focused=focused,
                clear_attempts=clear_meta.get("attempts"))
            return None
        self._audit_agent_log(
            "unconsumed-clear-failed", name, pane_id=pane,
            cleared=False, verdict=verdict.get("verdict"),
            reason=verdict.get("reason"), focused=focused,
            clear_attempts=clear_meta.get("attempts"),
            **self._content_meta(verdict))
        return "输入区不可信且清空复核未通过"

    def _unconsumed_wake_one(self, name: str, pending: list[tuple[str, str]],
                             keys: list[str], now: float) -> None:
        message = UNCONSUMED_WAKE_TEMPLATE.format(
            count=len(pending),
            items="\n".join(f"- {label}" for _, label in pending))
        try:
            prompted = bool(self.prompt(name, message))
        except Exception as exc:  # noqa: BLE001 - 注入异常按失败重试
            prompted = False
            self.log(f"未消费唤醒注入异常（{name}）：{type(exc).__name__}: {exc}")
        for key in keys:
            entry = self.unconsumed_woken.setdefault(key, {"retries": 0})
            entry["pending"] = False
            entry["at"] = now
            if prompted:
                entry["done"] = True
                continue
            entry["retries"] = int(entry.get("retries") or 0) + 1
            if entry["retries"] >= UNCONSUMED_RETRY_MAX:
                entry["done"] = True  # 停止重试，升级通知一次
                self.log(f"未消费唤醒重试 {entry['retries']} 次未成功（{name}，"
                         f"{key}），升级通知后停止注入")
                try:
                    self.notify("guard 未消费唤醒升级",
                                f"{name} 的未消费项 {key} 连续 "
                                f"{UNCONSUMED_RETRY_MAX} 次注入失败，请人工查看。")
                except Exception as exc:  # noqa: BLE001
                    self.log(f"guard 通知失败：{exc}")
        if prompted:
            self.log(f"未消费唤醒（herdr agent prompt {name}）：{len(pending)} 项")

    def _receipt_targets_helm(self, receipt: dict,
                              registry_roles: dict | None = None) -> bool:
        """回执收件方是否总舵（配置名或 dispatch 注册表 role=helm）。"""
        target = str(receipt.get("to") or "").strip()
        if not target:
            return False
        if target == self.helm:
            return True
        return self.helm in crew_identity.resolve_recipient_names(
            self.root, target, registry_roles)

    @staticmethod
    def _receipt_wake_age(receipt: dict, now: float) -> float | None:
        """回执龄期（秒）；ts 缺失/不可解析返回 None（按已到龄处理，宁叫不漏）。"""
        stamp = _promise_stamp(str(receipt.get("ts") or ""))
        if stamp is None:
            return None
        return max(0.0, now - stamp)

    def _helm_wake_settings(self) -> float:
        """T148/T209：helm 未读回执叫醒的龄期阈值（秒）；不设重试冷却。"""
        try:
            guard_cfg = load_config(self.root)["guard"]
        except Exception:  # noqa: BLE001 - 配置不可读用默认值
            guard_cfg = _config_defaults()["guard"]
        return float(guard_cfg.get(
            "helmReceiptWakeMinutes", DEFAULT_HELM_RECEIPT_WAKE_MINUTES)) * 60

    def _helm_target_receipts(self, unread: list[dict],
                              registry_roles: dict) -> tuple[list[dict], set[str]]:
        """T148：筛出 `to=helm` 的未读回执与记账键（排除 herdr 直投）。"""
        helm_receipts = [
            receipt for receipt in unread
            if str(receipt.get("delivery") or "") != "herdr"
            and self._receipt_targets_helm(receipt, registry_roles)]
        keys = {f"receipt|{receipt.get('receipt_id')}"
                for receipt in helm_receipts if receipt.get("receipt_id")}
        return helm_receipts, keys

    def _clear_stale_helm_wakes(self, keys: set[str]) -> None:
        """T148：曾由 helm 桶叫醒、现已离开未读集合的条目清理并留痕。"""
        stale = [key for key, entry in self.unconsumed_woken.items()
                 if entry.get("via") == "helm-receipt" and key not in keys]
        for key in stale:
            self.unconsumed_woken.pop(key, None)
        if stale:
            self._audit_agent_log(
                "wake-receipt-clear", self.helm, cleared=len(stale))
            self.log(f"未消费唤醒（helm {self.helm}）：{len(stale)} 条回执已"
                     "核收，停止重叫")

    def _helm_wake_due(self, helm_receipts: list[dict], now: float,
                       age_limit: float) -> list[tuple[str, dict, float | None]]:
        """T148/T209：按 status/龄期筛出本轮应叫醒的回执。

        已成功注入（done）的不再重叫；安全门延后的 pending 每轮重试，
        不设退避/冷却（Captain 2026-12-08：投递可靠性优先）。
        """
        due: list[tuple[str, dict, float | None]] = []
        for receipt in helm_receipts:
            rid = receipt.get("receipt_id")
            if not rid:
                continue
            if str(receipt.get("from") or "").strip() == self.helm:
                continue  # 自身发出的回执不叫醒
            if str(receipt.get("status") or "").strip().lower() not in (
                    HELM_RECEIPT_WAKE_STATUSES):
                continue
            age = self._receipt_wake_age(receipt, now)
            if age is not None and age < age_limit:
                continue
            key = f"receipt|{rid}"
            if (self.unconsumed_woken.get(key) or {}).get("done"):
                continue  # 每 receipt_id 只成功注入一次
            due.append((key, receipt, age))
        return due

    @staticmethod
    def _clip_digest(value: object, limit: int) -> str:
        """按字节截断摘要字段（不切坏 UTF-8），超限加省略号。"""
        data = str(value or "").replace("\n", " ").strip().encode("utf-8")
        if len(data) <= limit:
            return data.decode("utf-8", "ignore")
        return data[:limit].decode("utf-8", "ignore").rstrip() + "…"

    def _helm_wake_digest(self, receipts: list[dict], budget: int) -> str:
        """T209：≤budget 字节的回执摘要（时间倒序、receipt_id 去重）。"""
        seen: set[str] = set()
        ordered: list[tuple[str, dict]] = []
        for receipt in sorted(
                receipts,
                key=lambda item: _promise_stamp(str(item.get("ts") or "")) or 0,
                reverse=True):
            rid = str(receipt.get("receipt_id") or "").strip()
            if not rid or rid in seen:
                continue
            seen.add(rid)
            ordered.append((rid, receipt))
        if not ordered:
            return ""
        intro = "回执摘要（时间倒序，inbox 为真源）：\n"
        used = len(intro.encode("utf-8"))
        lines: list[str] = []
        omitted = 0
        for index, (rid, receipt) in enumerate(ordered):
            status = self._clip_digest(receipt.get("status"), 12) or "?"
            sender = self._clip_digest(receipt.get("from"), 40) or "?"
            task = self._clip_digest(receipt.get("task"), 40) or "—"
            summary = self._clip_digest(
                receipt.get("summary"), WAKE_DIGEST_SUMMARY_BYTES) or "—"
            evidence = receipt.get("evidence")
            evidence = evidence if isinstance(evidence, list) else []
            ev_text = self._clip_digest(
                "; ".join(str(item) for item in evidence[:2]),
                WAKE_DIGEST_EVIDENCE_BYTES)
            line = f"- [{status}] {sender} | task={task} | {summary}"
            if ev_text:
                line += f" | 证据={ev_text}"
            line += f" | id={rid}\n"
            if used + len(line.encode("utf-8")) > budget:
                omitted = len(ordered) - index
                break
            lines.append(line)
            used += len(line.encode("utf-8"))
        note = ""
        if omitted:
            note = (f"…另有 {omitted} 条见 inbox"
                    "（`crew-msg.py ls --unread`）。\n")
            while lines and used + len(note.encode("utf-8")) > budget:
                used -= len(lines.pop().encode("utf-8"))
                omitted += 1
                note = (f"…另有 {omitted} 条见 inbox"
                        "（`crew-msg.py ls --unread`）。\n")
        if used + len(note.encode("utf-8")) > budget:
            return ""
        return intro + "".join(lines) + note

    def _helm_wake_message(self, receipts: list[dict],
                           include_ids: bool | None = None) -> str:
        """T148/T205/T209：helm 未读回执叫醒正文（写 guard.wake 与刷新共用）。"""
        ids = ""
        if include_ids is None:
            include_ids = self.wake_digest
        if include_ids:
            ids_all = [str(receipt.get("receipt_id") or "?")
                       for receipt in receipts]
            ids = ", ".join(ids_all)
            ids_data = ids.encode("utf-8")
            if len(ids_data) > WAKE_DIGEST_IDS_BYTES:
                ids = (ids_data[:WAKE_DIGEST_IDS_BYTES]
                       .decode("utf-8", "ignore").rstrip(" ,") + "…")
        header = (f"guard 叫醒：你名下有 {len(receipts)} 项未消费回执"
                  " | worker=-")
        if include_ids:
            header += f" | receipt={ids}"
        header += "\n"
        footer = ("请逐条 `crew-msg.py read --mark-read <id>` 核收并标读；"
                  "被拒派单明细见 agent-log.jsonl 的 result=refused 行"
                  "（重投：`dispatch.py prompt --message-file <文件>`）。"
                  "inbox 仍真源，本摘要只作提醒。")
        if not self.wake_digest:
            return header + footer
        budget = WAKE_DIGEST_MAX_BYTES - len((header + footer).encode("utf-8"))
        if budget <= 0:
            return header + footer
        return header + self._helm_wake_digest(receipts, budget) + footer

    @staticmethod
    def _wake_receipt_ids(text: str) -> set[str]:
        """从 guard.wake 正文提取 `receipt=<id, ...>` 集合（T205）。"""
        match = re.search(r"receipt=([^\n|]+)", text)
        if not match:
            return set()
        return {part.strip() for part in match.group(1).split(",")
                if part.strip()}

    def _sync_helm_wake_file(self, receipts: list[dict]) -> None:
        """T205：未读集合变化/清空时重写或删除 helm 回执类 guard.wake。

        只处理本链写出的正文（`guard 叫醒：你名下有 …`），其他叫醒理由的
        wake 原样保留；集合一致不触碰，避免每轮重写。
        """
        path = self.crew_dir / WAKE_FILE_NAME
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError as exc:
            self.log(f"guard.wake 读取失败，跳过回执文案同步：{exc}")
            return
        body = "\n".join(text.splitlines()[1:])
        if not body.startswith("guard 叫醒：你名下有"):
            return
        actionable = [
            receipt for receipt in receipts
            if str(receipt.get("status") or "").strip().lower()
            in HELM_RECEIPT_WAKE_STATUSES
            and str(receipt.get("from") or "").strip() != self.helm
        ]
        current = {str(receipt.get("receipt_id"))
                   for receipt in actionable if receipt.get("receipt_id")}
        if current == self._wake_receipt_ids(body):
            return
        if not current:
            try:
                path.unlink()
            except FileNotFoundError:
                return
            except OSError as exc:
                self.log(f"guard.wake 回执文案清空失败：{exc}")
                return
            self._audit_agent_log("wake-receipt-clear-wake", self.helm)
            self.log(f"未消费唤醒（helm {self.helm}）：未读集合已清空，"
                     "删除旧 guard.wake 文案")
            return
        # guard.wake 需保留 receipt=… 供集合同步；注入侧才按 wakeDigest 收敛。
        self._write_wake_file(self._helm_wake_message(actionable, include_ids=True))
        self._audit_agent_log(
            "wake-receipt-rewrite", self.helm, count=len(current))
        self.log(f"未消费唤醒（helm {self.helm}）：未读集合变化，"
                 f"guard.wake 改写为 {len(current)} 项")

    def _defer_log_allowed(self, key: str, now: float) -> bool:
        """P1-1：同一延后状态 10 分钟内只记一次，避免每轮刷屏。"""
        last = self.wake_defer_logged.get(key)
        if isinstance(last, (int, float)) and now - float(last) < WAKE_DEFER_LOG_MIN_SECONDS:
            return False
        self.wake_defer_logged[key] = now
        if len(self.wake_defer_logged) > 200:
            for stale in sorted(self.wake_defer_logged,
                                key=self.wake_defer_logged.get)[:100]:
                self.wake_defer_logged.pop(stale, None)
        return True

    def _log_wake_defer(self, state_key: str, now: float, message: str, *,
                        receipt_ids: str = "", count: int = 0,
                        reason: str = "", outcome: str = "wake-file") -> None:
        """P1-1/P2-3：延后只记计数/原因/receipt_id，不记摘要正文。"""
        if not self._defer_log_allowed(state_key, now):
            return
        self._audit_agent_log(
            "wake-receipt-defer", self.helm, receipt_ids=receipt_ids,
            count=count, reason=reason, outcome=outcome)
        self.log(message)

    def _deliver_helm_wake(self, due: list[tuple[str, dict, float | None]],
                           agents: list[dict], now: float) -> bool:
        """T148/T209：对 due 批次走 `_wake`；成功才标 done，延后保留 pending。

        成功以 `_wake` 返回 prompt 为准（herdr 返回 + agent-log）。
        安全门延后/注入失败不丢弃、不记冷却，下一轮继续重试。
        """
        message = self._helm_wake_message(
            [receipt for _key, receipt, _age in due])
        try:
            outcome = self._wake(message, agents, now)
        except Exception as exc:  # noqa: BLE001 - 失败保留待下一轮
            self.log(f"未消费唤醒（helm {self.helm}）叫醒失败："
                     f"{type(exc).__name__}: {exc}")
            outcome = "error"
        delivered = outcome == "prompt"
        if delivered:
            self.last_wake_at = now
        defer_reason = ""
        if not delivered:
            helm_agent = self._find_agent(agents, self.helm)
            defer_reason = (
                self._unconsumed_defer_reason(helm_agent, now)
                if helm_agent is not None else "helm-missing") or "safety-gate"
            if outcome == "error":
                defer_reason = "inject-error"
        for key, receipt, age in due:
            entry = self.unconsumed_woken.setdefault(key, {})
            entry.update({"via": "helm-receipt", "pending": not delivered})
            if delivered:
                entry.update({"done": True, "at": now, "skipLogged": False,
                              "deferReason": None})
                self._audit_agent_log(
                    "wake-receipt", self.helm,
                    receipt_id=receipt.get("receipt_id"), count=len(due),
                    ageMinutes=(int(age // 60) if age is not None else None),
                    outcome=outcome)
            else:
                entry.pop("done", None)
                entry.pop("at", None)
                entry.pop("skipLogged", None)
                entry["deferReason"] = defer_reason
        if delivered:
            self.log(f"未消费唤醒（helm {self.helm}）：{len(due)} 条 to=helm "
                     f"未读回执，outcome={outcome}")
        else:
            rids = ", ".join(sorted(
                str(receipt.get("receipt_id") or "")
                for _key, receipt, _age in due if receipt.get("receipt_id")))
            self._log_wake_defer(
                f"defer|{defer_reason}|{rids}", now,
                f"未消费唤醒（helm {self.helm}）延后 {len(due)} 条："
                f"原因={defer_reason}，下一轮重试",
                receipt_ids=rids, count=len(due), reason=defer_reason,
                outcome=outcome)
        return delivered

    def _wake_helm_unconsumed(self, agents: list[dict], unread: list[dict],
                              now: float) -> set[str]:
        """T148/FB-096：`to == helm` 的未读回执在总舵空闲时作为叫醒理由走 `_wake`。

        只认配置总舵名 / dispatch 注册表 role=helm；排除 helm 自身发出的回执与
        herdr 直投回执。actionable = status ∈ {done,blocked,captain} 且龄期 ≥
        `guard.helmReceiptWakeMinutes`（默认 5 分钟；ts 不可解析按已到龄）。
        helm 非 idle/done（working 等）延后并记原因，下一轮继续。按
        receipt_id 成功注入一次即止；安全门延后/失败保留 pending、不设冷却。
        叫醒走 `_wake`（聚焦/审批安全矩阵不变），成功以 prompt 返回为准并更新
        全局冷却 `last_wake_at`；agent-log 记 `wake-receipt`（成功）或
        `wake-receipt-defer`（延后，含原因）；回执标读或离开收件集合后清理
        记账并记 `wake-receipt-clear`。
        """
        try:
            registry_roles = self._dispatch_registry()
        except Exception:  # noqa: BLE001 - 注册表不可读按配置名兜底
            registry_roles = {}
        age_limit = self._helm_wake_settings()
        helm_receipts, keys = self._helm_target_receipts(unread, registry_roles)
        self._clear_stale_helm_wakes(keys)
        # T205：未读集合变化/清空时同步 guard.wake 旧文案（先于早退）。
        self._sync_helm_wake_file(helm_receipts)
        if not keys:
            return keys
        helm_agent = self._find_agent(agents, self.helm)
        if helm_agent is None:
            self._log_wake_defer(
                "helm-status|missing", now,
                f"未消费唤醒（helm {self.helm}）延后：helm 不存在，下一轮重试",
                receipt_ids=", ".join(sorted(keys)), count=len(keys),
                reason="helm-missing", outcome="deferred")
            return keys
        # T233 M2：含 unconsumed 时旧 `_deliver_helm_wake` 不执行，由引擎统一
        # 决策（含 busy/approval/verdict/force）；异常审计+告警后回退旧路径，
        # 已注入则不回退，避免同一回执双投递。
        if self._unconsumed_owned():
            state = {"injected": False}
            try:
                import crew_wake_unconsumed
                crew_wake_unconsumed.process(
                    self, helm_receipts=helm_receipts, agents=agents,
                    now=now, state=state)
                return keys
            except Exception as exc:  # noqa: BLE001 - 回退旧路径并留痕
                if state.get("injected"):
                    return keys
                self.log(f"unconsumed 引擎异常：{type(exc).__name__}: {exc}")
                try:
                    import crew_wake_unconsumed
                    crew_wake_unconsumed.audit_error(
                        self.crew_dir, exc, now)
                    message = (f"unconsumed 引擎异常（{type(exc).__name__}），"
                               "已回退旧路径")
                    self._write_notification(message, receipt_required=True)
                    self._notify_logged("guard 未消费引擎异常", message,
                                        "unconsumed-engine-error")
                except Exception:  # noqa: BLE001
                    pass
        status = str(helm_agent.get("agent_status") or "")
        if status not in ("idle", "done"):
            self._log_wake_defer(
                f"helm-status|{status}", now,
                f"未消费唤醒（helm {self.helm}）延后：helm 状态={status}，"
                "下一轮重试",
                receipt_ids=", ".join(sorted(keys)), count=len(keys),
                reason=f"helm-{status}", outcome="deferred")
            return keys
        due = self._helm_wake_due(helm_receipts, now, age_limit)
        if due:
            self._deliver_helm_wake(due, agents, now)
        self._shadow_unconsumed(due, status)  # 旧动作完成后旁路审计
        return keys

    def _scan_unconsumed_wake(self, agents: list[dict], now: float,
                              all_agents: list[dict] | None = None) -> None:
        """兜底桶主扫描：idle/done ≥300s 的在册工位名下有未消费回执/被拒派单 →
        注入固定消费模板。守卫链（安全矩阵不放松）：working/blocked 不叫；
        probe/排除名单跳过；审批挂起或输入区有可信草稿 → 延后（不注入、不计数；
        聚焦只审计，unknown/degraded 不放行拒绝）；
        注入失败按重试计，UNCONSUMED_RETRY_MAX 次后升级通知并停叫；
        按条目 key 只成功叫一次；候选上限 UNCONSUMED_QUEUE_MAX。
        P1/B2：额外接受 `all_agents`（含总舵），用于 `to==helm` 未读回执叫醒。"""
        # P2-3：kind=notification 走 notify --ack 未处理口径，不参与回执未消费扫描。
        unread = [receipt for receipt in self._unread_inbox_receipts()
                  if str(receipt.get("kind") or "receipt") != "notification"]
        candidates, matched_keys = self._collect_unconsumed_candidates(agents, unread)
        matched_keys |= self._wake_helm_unconsumed(
            all_agents if all_agents is not None else agents, unread, now)
        # 编排角色排除（对齐 _scan_worker_ctx 口径）：总舵不进兜底桶（guard 只叫
        # helm 的既有拓扑不变；叫 helm 走 _wake 各通道）；registry role=helm 漂移
        # 名与 helm 前缀测试名都命中；firstmate 仍可被叫。
        try:
            registry_roles = self._dispatch_registry()
        except Exception:  # noqa: BLE001 - registry 不可读按名字前缀兜底
            registry_roles = {}
        for name, items in sorted(candidates.items()):
            agent = next((a for a in agents if str(a.get("name") or "") == name), None)
            if agent is None:
                continue
            if not self._unconsumed_eligible(name, agent, registry_roles, now):
                continue
            pending = [(key, label) for key, label in items[:UNCONSUMED_QUEUE_MAX]
                       if not self.unconsumed_woken.get(key, {}).get("done")]
            if not pending:
                continue
            keys = [key for key, _ in pending]
            defer_reason = self._unconsumed_defer_reason(agent, now)
            if defer_reason:
                for key in keys:
                    self.unconsumed_woken.setdefault(key, {})["pending"] = True
                state_key = f"generic|{name}|{defer_reason}"
                if self._defer_log_allowed(state_key, now):
                    self.log(f"未消费唤醒延后（{name}：{defer_reason}，"
                             f"不注入）：{len(pending)} 项")
                continue
            self._unconsumed_wake_one(name, pending, keys, now)
        # 无主未读回执只记日志（宁可漏叫不叫错）
        unmatched = [r for r in unread
                     if f"receipt|{r.get('receipt_id')}" not in matched_keys]
        if unmatched:
            self.log(f"未消费唤醒：{len(unmatched)} 条未读回执无在册归属（跳过）")
        self._persist_unconsumed()

    def _write_handoff(self, **updates: object) -> None:
        fields = self._read_handoff()
        fields.update({key: str(value).replace("\n", " ") for key, value in updates.items()})
        order = ("phase", "old", "oldPane", "oldTab", "tabCheck", "new", "newPane",
                 "newTab", "reclaim", "time", "reason", "result", "error",
                 "successorWasWorking", "doneAt")
        lines = [f"{key}={fields[key]}" for key in order if key in fields]
        lines.extend(f"{key}={value}" for key, value in fields.items() if key not in order)
        atomic_write_text(self.crew_dir / "guard.handoff", "\n".join(lines) + "\n")

    def _notify_handoff(self, title: str, body: str) -> None:
        try:
            self.notify(title, body)
        except Exception as exc:  # noqa: BLE001 - 通知失败不影响值守
            self.log(f"guard 交接通知失败：{exc}")

    def _handoff_fail(self, step: str, detail: str, base: dict[str, str]) -> dict:
        error = f"{step}: {detail}".strip()
        fields = dict(base)
        fields.setdefault("time", utc_now())
        self._write_handoff(**fields, phase="done", result="failed", error=error,
                            doneAt=utc_now())
        old = str(base.get("old") or self.helm)
        body = f"{old} 自动交接失败（{step}），旧舵未关闭；请 Captain 人工接手。\n{detail}"
        resources = [
            f"{label} {base[key]}"
            for key, label in (("newPane", "pane"), ("newTab", "tab"))
            if base.get(key)
        ]
        if resources:
            if step in HANDOFF_CREATE_FAILURE_STEPS:
                body += (f"\n已创建资源：{'，'.join(resources)}；"
                         "请人工确认后清理（dispatch.py pane close / tab close）。")
            else:
                body += (f"\n继任资源：{'，'.join(resources)}；"
                         "请保留，人工确认后处置（不要当作孤儿资源）。")
        self._notify_handoff("guard 交接失败", body)
        self.log(f"交接失败（{step}）：{detail}")
        return {"action": "failed", "reason": f"交接失败：{error}", "error": error}

    def _find_agent(self, agents: list[dict], name: str) -> dict | None:
        return next(
            (agent for agent in agents if str(agent.get("name") or "") == name),
            None,
        )

    def _agent_pane(self, agent: dict | None) -> str:
        if not isinstance(agent, dict):
            return ""
        for key in ("pane_id", "pane"):
            value = agent.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    @staticmethod
    def _agent_cwd(agent: dict | None) -> str:
        """agent 工作目录（statusline ctx 文件的 cwd 兜底匹配用）。"""
        if not isinstance(agent, dict):
            return ""
        for key in ("cwd", "foreground_cwd"):
            value = agent.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    @staticmethod
    def _agent_session(agent: dict | None) -> str:
        """agent 会话 id（herdr `agent_session.value`，ctx 文件最可靠匹配键）。"""
        if not isinstance(agent, dict):
            return ""
        info = agent.get("agent_session")
        if isinstance(info, dict):
            value = info.get("value")
            if isinstance(value, str) and value.strip():
                return value.strip()
        for key in ("session_id", "sessionId"):
            value = agent.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    def _dispatch_registry(self) -> dict:
        try:
            data = json.loads(
                (self.crew_dir / "dispatch-agents.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _registry_pane(info: object) -> str:
        if not isinstance(info, dict):
            return ""
        for key in ("pane", "pane_id"):
            value = info.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    def _resolve_helm_pane(self, agents: list[dict], *,
                           log: bool = True) -> tuple[str, str] | None:
        """总舵 pane 解析：agent name → dispatch registry（按名/最近 helm 条目反查）。

        名字漂移时以 registry pane 在 agent list 中的实际名字为准；解析不到
        返回 None（fail-safe：本轮不动作、不误交接）。`log=False` 供在场判定
        静默复用（2.2.34/14：_track_helm_missing 不重复写「ctx 检查跳过」）。
        """
        agent = self._find_agent(agents, self.helm)
        pane = self._agent_pane(agent)
        if pane:
            return pane, self.helm

        registry = self._dispatch_registry()
        candidates: list[tuple[str, str]] = []
        direct_info = registry.get(self.helm)
        if isinstance(direct_info, dict) and direct_info.get("role") == "helm":
            direct = self._registry_pane(direct_info)
            if direct:
                candidates.append((self.helm, direct))
        helm_entries = []
        for name, info in registry.items():
            if not isinstance(info, dict) or info.get("role") != "helm":
                continue
            entry_pane = self._registry_pane(info)
            if entry_pane:
                helm_entries.append(
                    (str(info.get("startedAt") or ""), str(name), entry_pane))
        for _, name, entry_pane in sorted(helm_entries, reverse=True):
            if all(entry_pane != pane for _, pane in candidates):
                candidates.append((name, entry_pane))

        for name, entry_pane in candidates:
            actual = next(
                (item for item in agents if self._agent_pane(item) == entry_pane),
                None,
            )
            if actual is None:
                continue
            actual_name = str(actual.get("name") or "").strip() or name
            if actual_name != name and not actual_name.startswith(self.helm):
                if log:
                    self.log(
                        f"registry 反查关系不可解释：条目 {name} 指向 pane {entry_pane}，"
                        f"实际 agent {actual_name}；fail-safe 不动作"
                    )
                continue
            if actual_name != self.helm and log:
                self.log(
                    f"helm 名漂移：guard 记录 {self.helm}，实际 agent "
                    f"{actual_name}（pane {entry_pane}，来源 dispatch registry）"
                )
            return entry_pane, actual_name
        if log:
            self.log(
                f"ctx 检查跳过：未找到总舵 agent {self.helm}"
                "（dispatch registry 未解析到可用 pane）"
            )
        return None

    def _read_ctx_retry(self, pane: str, *, cwd: str = "",
                        session: str = "") -> tuple[float | None, str]:
        """T119/T114：先读 statusline 原子写的 ctx 文件，未命中再走多源抓屏。

        文件匹配 session → pane → cwd（仅 pane 为空且唯一）；文件过期/损坏/
        不匹配时记一次日志后回退（recent×3 → visible → detection → recent）。
        抓屏仍失败时把最近一次原始输出（截断、剥 ANSI）落
        `guard.ctxfail-<pane>.txt` 供取证。
        """
        ctx_k, file_note = crew_util.read_ctx_file(
            self.crew_dir, pane=pane, cwd=cwd, session=session,
            now=self.clock())
        if ctx_k is not None and ctx_k > 0:
            return ctx_k, ""
        if file_note and file_note != "ctx 文件目录不存在":
            self._note_ctx_file_fallback(file_note)
        ctx_k, reason, last_text = crew_util.read_ctx_k(
            pane, self._ctx_source_read, sleep=self.pause)
        if ctx_k is None:
            self._save_ctx_failure_snapshot(pane, reason, last_text)
        return ctx_k, reason

    def _ctx_source_read(self, source: str, pane: str) -> str:
        if source == "visible":
            return self.pane_read_visible(pane, 40)
        if source == "detection":
            return self.pane_read_detection(pane, 80)
        return self.pane_read(pane, 80)

    def _save_ctx_failure_snapshot(self, pane: str, reason: str,
                                   text: str) -> None:
        """失败快照：只留状态行邻域（≤2 行×160 字符），剥 ANSI 并打码长串。

        落 crew-dir（0600，不落仓库）；避免把 pane 原始长文本/凭据样串写入磁盘。
        """
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", pane) or "pane"
        clean = ANSI_RE.sub("", text or "")
        lines = [line.rstrip() for line in clean.splitlines() if line.strip()]
        picked = [line for line in lines if "ctx" in line.lower()
                  ][-CTX_SNAPSHOT_MAX_LINES:]
        if not picked:
            picked = lines[-CTX_SNAPSHOT_MAX_LINES:]
        body = "\n".join(
            CTX_SNAPSHOT_REDACT_RE.sub("<redacted>", line)[:CTX_SNAPSHOT_LINE_MAX]
            for line in picked)
        payload = (f"ts: {utc_now()}\npane: {pane}\nreason: {reason}\n"
                   "source: 状态行邻域（已脱敏/截断）\n----\n" + body + "\n")
        try:
            atomic_write_text(self.crew_dir / f"guard.ctxfail-{safe}.txt",
                              payload, mode=0o600)
        except OSError as exc:
            self.log(f"ctx 失败快照写入失败：{type(exc).__name__}: {exc}")

    def _ensure_ctx_read_restored(self) -> None:
        if self.ctx_read_restored:
            return
        self.ctx_read_restored = True
        state = self._read_idle_state()
        saved = state.get("ctxRead") if isinstance(state, dict) else None
        if isinstance(saved, dict):
            self.ctx_read_state = {
                str(key): dict(value) for key, value in saved.items()
                if isinstance(value, dict)}

    def _persist_ctx_read(self) -> None:
        """ctxRead 并入 guard.state.json（合并读改写，与 unconsumedWake 同款）。"""
        state = self._read_idle_state()
        if state is None:
            state = {"version": IDLE_CHANGE_STATE_VERSION,
                     "buckets": {}, "pendingNotify": None}
        state["ctxRead"] = self.ctx_read_state
        try:
            atomic_write_text(self.crew_dir / IDLE_CHANGE_STATE_FILE,
                              json.dumps(state, ensure_ascii=False, indent=1))
        except OSError as exc:
            self.log(f"guard.state.json 写入失败（ctxRead）："
                     f"{type(exc).__name__}: {exc}")

    def _record_ctx_success(self, pane: str, ctx_k: float,
                            *, threshold: float | None = None,
                            kinds: set[str] | None = None) -> None:
        """成功读取：记录最后已知 ctx；失败过的 pane 计数复位（告警去重窗保留）。

        T114 round-2：无失败历史时，若已到阈值线也建一条 consecutive=0 条目并
        持久化——否则重启后首轮失败会丢失「最后已知 ctx」，临近阈值告警失效。
        T117：成功读只清「不可观测」类告警；交接预警按自身生命周期（ctx 降到
        预警线以下才清，仍在线上则刷新时间戳保持新鲜），不被普通成功读清掉。
        T169：`kinds` 指定阈值告警类型（默认 warn 给 helm/worker；firstmate 传
        firstmate_ctx），降低到阈值下必须清除，防止告警滞留到 TTL。
        """
        self._ensure_ctx_read_restored()
        self.ctx_last_known[pane] = ctx_k
        self._clear_ctx_alert(pane, kinds={"alert"})
        warn_kinds = {"warn"} if kinds is None else set(kinds)
        ratio = ctx_k / 1000.0
        if threshold is not None and ratio < threshold:
            self._clear_ctx_alert(pane, kinds=warn_kinds)
        else:
            self._refresh_ctx_alert(pane, kinds=warn_kinds)
        entry = self.ctx_read_state.get(pane)
        if entry is None:
            if threshold is None or ratio < threshold:
                return
            self.ctx_read_state[pane] = {
                "consecutive": 0, "history": [], "lastKnownCtx": float(ctx_k)}
            self._persist_ctx_read()
            return
        history = [int(item) for item in entry.get("history") or []]
        entry.update(consecutive=0,
                     history=(history + [0])[-CTX_FAIL_WINDOW:],
                     lastKnownCtx=float(ctx_k))
        self._persist_ctx_read()

    def _track_ctx_read(self, pane: str, reason: str,
                        *, threshold: float | None = None,
                        name: str = "") -> None:
        """记录一次失败；触发条件任一成立且 30 分钟去重窗已过 → 告警（不注入）。"""
        self._ensure_ctx_read_restored()
        now = self.clock()
        prev = self.ctx_read_state.get(pane) or {}
        history = [int(item) for item in prev.get("history") or []]
        history = (history + [1])[-CTX_FAIL_WINDOW:]
        known = self.ctx_last_known.get(pane)
        if known is None and prev.get("lastKnownCtx") is not None:
            known = float(prev["lastKnownCtx"])
        entry = {
            "consecutive": int(prev.get("consecutive") or 0) + 1,
            "history": history,
            "lastFailAt": now,
            "lastKnownCtx": known,
        }
        if "lastAlertAt" in prev:
            entry["lastAlertAt"] = float(prev["lastAlertAt"])
        self.ctx_read_state[pane] = entry
        triggers: list[str] = []
        if entry["consecutive"] >= CTX_FAIL_ALERT_ROUNDS:
            triggers.append(f"连续 {entry['consecutive']} 轮")
        if sum(history) >= CTX_FAIL_WINDOW_COUNT:
            triggers.append(f"最近 {CTX_FAIL_WINDOW} 轮 {sum(history)} 次")
        if (threshold is not None and known is not None
                and known / 1000.0 >= threshold):
            triggers.append(f"最后已知 ctx {known:g}k/1M ≥ {threshold:.0%}")
        if triggers and ("lastAlertAt" not in entry
                         or now - entry["lastAlertAt"]
                         >= CTX_FAIL_ALERT_DEDUPE_SECONDS):
            entry["lastAlertAt"] = now
            self._ctx_alert(pane, triggers, reason, name=name)
        self._persist_ctx_read()

    def _read_legacy_ctx_alert(self) -> dict | None:
        """旧单文件（T114）→ 一条内存条目；缺失/坏格式返回 None。"""
        path = self.crew_dir / CTX_ALERT_FILE
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return None
        generated = next((line.split(":", 1)[1].strip() for line in lines
                          if line.startswith("generated_at:")), "")
        pane = next((line.split(":", 1)[1].strip() for line in lines
                     if line.startswith("pane:")), "")
        body = "\n".join(line for line in lines
                         if not line.startswith(("generated_at:", "pane:"))).strip()
        if not pane or not body:
            return None
        epoch = crew_util.parse_iso_epoch(generated) or 0.0
        return {"pane": pane,
                "kind": "warn" if "交接预警" in body else "alert",
                "line": body.splitlines()[0][:500],
                "generated_at": generated,
                "generated_epoch": epoch}

    def _read_ctx_alerts(self) -> dict[str, dict[str, dict]]:
        """读结构化告警：`{pane: {kind: entry}}`。

        P2-1：按 pane+kind 键控，warn 与 alert 并存到各自生命周期。兼容
        v1（pane → entry，单条）与旧单文件（T114）。
        """
        path = self.crew_dir / CTX_ALERT_JSON_FILE
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = None
        except (OSError, ValueError) as exc:
            self._log_ctx_alert_bad(
                f"无法解析（{type(exc).__name__}: {exc}）")
            raw = None
        alerts: dict[str, dict[str, dict]] = {}
        if isinstance(raw, dict):
            items = raw.get("alerts")
            if isinstance(items, dict):
                for pane, value in items.items():
                    if not isinstance(value, dict):
                        continue
                    if "kind" not in value and all(
                            isinstance(item, dict) for item in value.values()):
                        # v2：{pane: {kind: entry}}
                        kinds = {
                            str(kind): dict(entry)
                            for kind, entry in value.items()
                            if isinstance(entry, dict)}
                        if kinds:
                            alerts[str(pane)] = kinds
                    elif "kind" in value or "line" in value:
                        # v1：{pane: entry}；同 pane+kind 已存在时不覆盖新条目
                        kind = str(value.get("kind") or "alert")
                        alerts.setdefault(str(pane), {}).setdefault(
                            kind, dict(value))
        elif raw is not None:
            self._log_ctx_alert_bad("结构非法（非对象）")
        # P2-3：旧单文件只补缺失的 pane+kind（不覆盖 v2 新条目），且无论
        # JSON 是否非空都要合并，避免 prune 删旧文件时丢另一 pane 的告警。
        legacy = self._read_legacy_ctx_alert()
        if legacy:
            legacy_pane = str(legacy.get("pane") or "")
            legacy_kind = str(legacy.get("kind") or "alert")
            legacy["pane"] = legacy_pane
            alerts.setdefault(legacy_pane, {}).setdefault(legacy_kind, legacy)
        return alerts

    def _log_ctx_alert_bad(self, note: str) -> None:
        """结构化告警文件损坏：按文本去重记一次，忽略并按无告警处理。"""
        key = f"ctxalert:{note}"[:200]
        if key in self.ctx_file_notes:
            return
        if len(self.ctx_file_notes) >= 100:
            self.ctx_file_notes.clear()
        self.ctx_file_notes.add(key)
        self.log(f"{CTX_ALERT_JSON_FILE} {note}，按空处理（忽略）")

    def _save_ctx_alerts(self, alerts: dict[str, dict[str, dict]]) -> None:
        try:
            atomic_write_json(
                self.crew_dir / CTX_ALERT_JSON_FILE,
                {"version": 2, "alerts": alerts}, mode=0o600)
        except OSError as exc:
            self.log(f"{CTX_ALERT_JSON_FILE} 写入失败："
                     f"{type(exc).__name__}: {exc}")

    def _drop_legacy_ctx_alert(self) -> None:
        try:
            (self.crew_dir / CTX_ALERT_FILE).unlink()
        except FileNotFoundError:
            return
        except OSError as exc:
            self.log(f"{CTX_ALERT_FILE} 清理失败：{type(exc).__name__}: {exc}")

    def _update_ctx_alert(self, pane: str, *, kind: str, line: str,
                          name: str = "") -> None:
        """写入/刷新该 pane 该类型告警（多 pane、多类型并存，不互相覆盖）。"""
        alerts = self._read_ctx_alerts()
        entries = alerts.setdefault(pane, {})
        entry = entries.get(kind) or {}
        entry.update(
            pane=pane, kind=kind, line=line,
            name=(name or str(entry.get("name") or "")),
            generated_at=utc_now(), generated_epoch=self.clock())
        entries[kind] = entry
        self._save_ctx_alerts(alerts)
        self._drop_legacy_ctx_alert()

    def _refresh_ctx_alert(self, pane: str,
                           *, kinds: set[str] | None = None) -> None:
        """已有告警条目只更新时间戳（活跃告警不因 TTL 被归档）。"""
        alerts = self._read_ctx_alerts()
        entries = alerts.get(pane)
        if not entries:
            return
        targets = [kind for kind in entries
                   if kinds is None or kind in kinds]
        if not targets:
            return
        for kind in targets:
            entries[kind].update(generated_at=utc_now(),
                                 generated_epoch=self.clock())
        self._save_ctx_alerts(alerts)
        self._drop_legacy_ctx_alert()

    def _clear_ctx_alert(self, pane: str, *, kinds: set[str] | None = None) -> bool:
        """清理该 pane 的告警；kinds 限定只清指定类型。返回是否清理。"""
        alerts = self._read_ctx_alerts()
        entries = alerts.get(pane)
        if not entries:
            return False
        targets = [kind for kind in list(entries)
                   if kinds is None or kind in kinds]
        if not targets:
            return False
        for kind in targets:
            del entries[kind]
            self.log(f"guard.ctxalert 已清理（{pane}，{kind}）")
        if not entries:
            del alerts[pane]
        if alerts:
            self._save_ctx_alerts(alerts)
        else:
            try:
                (self.crew_dir / CTX_ALERT_JSON_FILE).unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                self.log(f"{CTX_ALERT_JSON_FILE} 清理失败："
                         f"{type(exc).__name__}: {exc}")
        self._drop_legacy_ctx_alert()
        return True

    def _archive_ctx_alerts(self, entries: list[dict], reason: str = "") -> None:
        """过期/失联告警归档到 guard.ctxalert.archive（保留可查，不破 strict）。"""
        if not entries:
            return
        path = self.crew_dir / CTX_ALERT_ARCHIVE_FILE
        try:
            with open(path, "a", encoding="utf-8") as handle:
                for entry in entries:
                    record = {"archived_at": utc_now(), **entry}
                    record.setdefault("reason", reason)
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            os.chmod(path, 0o600)
        except OSError as exc:
            self.log(f"{CTX_ALERT_ARCHIVE_FILE} 写入失败："
                     f"{type(exc).__name__}: {exc}")

    def _prune_ctx_alerts(self, active_panes: set[str]) -> None:
        """归档过期告警与消失 pane 的告警；顺带把旧单文件迁移到新结构。"""
        alerts = self._read_ctx_alerts()
        if not alerts:
            self._drop_legacy_ctx_alert()
            return
        now = self.clock()
        kept: dict[str, dict[str, dict]] = {}
        archived: list[dict] = []
        for pane, entries in alerts.items():
            kept_kinds: dict[str, dict] = {}
            for kind, entry in entries.items():
                epoch = _float_or_none(entry.get("generated_epoch"))
                if epoch is None:
                    epoch = crew_util.parse_iso_epoch(
                        entry.get("generated_at")) or 0.0
                age = max(0.0, now - epoch) if epoch else CTX_ALERT_TTL_SECONDS + 1
                gone = pane not in active_panes
                if age > CTX_ALERT_TTL_SECONDS or (
                        gone and age > CTX_ALERT_PANE_GONE_SECONDS):
                    archived.append({
                        **entry, "pane": pane, "kind": kind,
                        "reason": "pane 消失" if gone else "过期"})
                    continue
                kept_kinds[kind] = entry
            if kept_kinds:
                kept[pane] = kept_kinds
        if archived:
            self._archive_ctx_alerts(archived)
            self.log(f"guard.ctxalert 归档 {len(archived)} 条"
                     f"（{'；'.join(str(e.get('pane')) + '/' + str(e.get('kind'))
                                   for e in archived)}）")
        legacy_exists = (self.crew_dir / CTX_ALERT_FILE).exists()
        if archived or legacy_exists or kept != alerts:
            self._save_ctx_alerts(kept)
        if legacy_exists:
            # P2-3：legacy 条目已在上面的 kept/archived 中落定（合并或归档），
            # 删除旧文件不会丢告警。
            self.log("guard.ctxalert legacy 单文件已合并/归档后删除")
        self._drop_legacy_ctx_alert()

    def _note_ctx_file_fallback(self, note: str) -> None:
        """ctx 文件源不可用（过期/损坏/无匹配）时记一次日志，防每轮刷屏。"""
        key = note[:200]
        if key in self.ctx_file_notes:
            return
        if len(self.ctx_file_notes) >= 100:
            self.ctx_file_notes.clear()
        self.ctx_file_notes.add(key)
        self.log(f"ctx 文件源不可用，回退抓屏：{note}")

    def _ctx_alert(self, pane: str, triggers: list[str], reason: str,
                   *, name: str = "") -> None:
        """ctx 告警：通知记投递结果 + guard.ctxalert 持久留痕 + guard.log（不注入）。"""
        line = f"guard ctx 告警：{pane} 不可观测（{'；'.join(triggers)}；{reason}）"
        sent = self._notify_logged("guard ctx 告警", line, "ctx 不可观测")
        self._update_ctx_alert(pane, kind="alert", line=line, name=name)
        self.log(f"{line}（通知={'成功' if sent else '失败'}，guard.ctxalert 留痕，"
                 "不注入总舵）")

    def _ctx_for_helm(self, agents: list[dict]) -> tuple[float, str, str] | None:
        resolved = self._resolve_helm_pane(agents)
        if resolved is None:
            return None
        pane, helm_name = resolved
        try:
            threshold: float | None = load_config(self.root)["helm"]["ctxWarn"]
        except Exception:  # noqa: BLE001 - 配置不可读时不启用临近判定
            threshold = None
        agent = self._find_agent(agents, helm_name)
        ctx_k, reason = self._read_ctx_retry(
            pane, cwd=self._agent_cwd(agent),
            session=self._agent_session(agent))
        if ctx_k is None:
            self._track_ctx_read(pane, reason, threshold=threshold,
                                 name=helm_name)
            self.log(f"ctx 不可观测（{pane}）：{reason}；本轮不动作")
            return None
        self._record_ctx_success(pane, ctx_k, threshold=threshold)
        return ctx_k, pane, helm_name

    def _helm_runtime(self) -> str:
        try:
            registry = json.loads(
                (self.crew_dir / "dispatch-agents.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return ""
        info = registry.get(self.helm) if isinstance(registry, dict) else None
        return effective_helm_runtime(info)

    def _read_helm_name_seq(self) -> int:
        """T230：读持久序号；缺失/损坏时从现役 `-r<seq>` 兼容解析。"""
        path = self.crew_dir / HELM_NAME_SEQ_FILE
        try:
            return max(0, int(path.read_text(encoding="utf-8").strip()))
        except (OSError, ValueError):
            return parse_helm_seq(self.helm)

    def _write_helm_name_seq(self, seq: int) -> None:
        try:
            crew_util.atomic_write_text(
                self.crew_dir / HELM_NAME_SEQ_FILE, f"{seq}\n")
        except OSError as exc:
            self.log(f"helm 命名序号写入失败：{type(exc).__name__}: {exc}")

    def _successor_name(self, agents: list[dict]) -> str:
        """T230：扁平递增命名 `helm-<slug>-r<seq>`；seq 持久化并校验 herdr 约束。

        先按配置 projectName（无则剥离旧代名尾部代际段）取基准名，再递增序号并
        避开 agent/registry 现有名。生成结果必须匹配 `[a-z][a-z0-9_-]{0,31}`。
        """
        names = {str(agent.get("name") or "") for agent in agents}
        names.add(self.helm)
        try:
            registry = json.loads(
                (self.crew_dir / "dispatch-agents.json").read_text(encoding="utf-8")
            )
            if isinstance(registry, dict):
                names.update(str(name) for name in registry)
        except (OSError, ValueError):
            pass
        project_name = ""
        try:
            project_name = str(
                helm_agent_name.load_config(self.root).get("projectName") or "")
        except (OSError, ValueError):
            pass
        base = helm_name_base(self.helm, project_name)
        seq = self._read_helm_name_seq()
        for _ in range(1000):
            seq += 1
            candidate = fit_helm_name(base, seq)
            if (candidate not in names
                    and HERDR_AGENT_NAME_RE.match(candidate)):
                break
        else:
            # 极端撞名：退回最短合法名，仍保持扁平递增。
            seq += 1
            while f"helm-r{seq}" in names:
                seq += 1
            candidate = fit_helm_name("helm", seq)
        self._write_helm_name_seq(seq)
        self.log(
            f"继任命名：{self.helm} → {candidate}"
            f"（base={base}，seq={seq}，长度={len(candidate)}）")
        return candidate

    @staticmethod
    def _extract_id(output: str, keys: tuple[str, ...]) -> str:
        try:
            data = json.loads(output)
        except ValueError:
            return ""

        def walk(value: object) -> str:
            if isinstance(value, dict):
                for key in keys:
                    item = value.get(key)
                    if isinstance(item, str) and ":" in item:
                        return item
                for item in value.values():
                    found = walk(item)
                    if found:
                        return found
            elif isinstance(value, list):
                for item in value:
                    found = walk(item)
                    if found:
                        return found
            return ""

        return walk(data)

    @staticmethod
    def _extract_pane(output: str) -> str:
        return Guard._extract_id(output, ("pane_id", "pane"))

    @staticmethod
    def _extract_tab(output: str) -> str:
        return Guard._extract_id(output, ("tab_id", "tab"))

    def _rotate_progress_before_handoff(self) -> None:
        """交接前 progress 归档（`--rotate --apply --keep ROTATE_KEEP`）：
        成功记日志；失败/异常只告警，不阻断交接、不回落 split。"""
        try:
            if self.run_rotate is not None:
                code, output = self.run_rotate(self.root)
            else:
                code, output = run_plan_status_args(
                    self.root,
                    ["--rotate", "--apply", "--keep", str(ROTATE_KEEP)],
                )
        except Exception as exc:  # noqa: BLE001 - 归档失败不得中断交接
            self.log(f"交接前 progress rotate 异常：{type(exc).__name__}: {exc}（继续交接）")
            return
        detail = " / ".join(line.strip() for line in output.splitlines() if line.strip())
        if code == 0:
            if "无需轮转" in output:
                self.log(f"交接前 progress 无需轮转（零写入）：{detail or 'ok'}")
            else:
                self.log(f"交接前 progress 已归档（rotate --apply --keep {ROTATE_KEEP}）："
                         f"{detail or 'ok'}")
        else:
            self.log(f"交接前 progress rotate 失败（退出码 {code}，继续交接）：{detail}")

    def _ensure_handoff_tab_single_pane(self, new_tab: str, new_pane: str) -> None:
        """FB-038：`tab create` 后校验新 tab pane 数=1，多出的空 pane 关闭。

        只关「非 new_pane、无 agent 字段、状态非 working/blocked」的明确空 pane；
        pane list 取数/解析失败、多余 pane 非空或关闭失败一律只记 guard.log 告警，
        不中断交接（fail-safe：宁可留告警，不误杀）。
        """
        try:
            panes = self.list_panes()
        except Exception as exc:  # noqa: BLE001 - 校验失败不得中断交接
            self.log(f"交接 tab pane 数校验失败：{type(exc).__name__}: {exc}"
                     f"（继续交接，请人工核查 tab {new_tab}）")
            return
        tab_panes = [
            pane for pane in panes
            if isinstance(pane, dict) and str(pane.get("tab_id") or "") == new_tab
        ]
        if not tab_panes:
            self.log(f"交接 tab pane 数校验：pane list 未返回 tab {new_tab} 的 pane"
                     "（继续交接，请人工核查）")
            return
        pane_ids_in_tab = {str(pane.get("pane_id") or "") for pane in tab_panes}
        if new_pane not in pane_ids_in_tab:
            # 返回的 new_pane 与 pane list 对不上（解析漂移）：无法判断哪个是继任 pane，
            # 一律不关闭，避免误杀唯一 pane。
            self.log(f"交接 tab pane 数校验：pane list 未包含新 pane {new_pane}"
                     f"（tab {new_tab}），仅告警不关闭（继续交接，请人工核查）")
            return
        extras = [
            pane for pane in tab_panes
            if str(pane.get("pane_id") or "") != new_pane
        ]
        if not extras:
            return
        for pane in extras:
            pane_id = str(pane.get("pane_id") or "?")
            status = str(pane.get("agent_status") or "")
            if pane.get("agent") or status in ("working", "blocked"):
                self.log(f"交接 tab 多余 pane {pane_id} 非空或 {status or '有 agent'}，"
                         f"未关闭（请人工核查 tab {new_tab}）")
                continue
            code, output, error = self.dispatch(
                self.root, ["pane", "close", "--pane", pane_id,
                "--caller", "guard"]
            )
            if code == 0:
                self.log(f"交接 tab 多余 pane 已关闭：{pane_id}（tab {new_tab}）")
            else:
                detail = (error or output).strip().splitlines()
                reason = detail[0] if detail else f"退出码 {code}"
                self.log(f"交接 tab 多余 pane {pane_id} 关闭失败（退出码 {code}）：{reason}"
                         f"（继续交接，请人工核查 tab {new_tab}）")

    def _handoff_init(self, agents: list[dict], ctx_k: float,
                      old_pane: str,
                      retry: int = 0) -> tuple[dict | None, dict | None]:
        if self.handoff_attempted:
            return None, {"action": "wait", "reason": "交接已尝试，等待继任首报"}
        self.handoff_attempted = True
        self.handoff_failed_noted = False
        self.handoff_wait_rounds = 0
        self.handoff_close_rounds = 0
        self.handoff_wait_note = ""
        self.handoff_idle_rounds = 0
        self.handoff_idle_notified = False
        if retry:
            self.log(
                f"上次交接失败后按 config helm 恢复自动交接"
                f"（重试 {retry}/{HANDOFF_MAX_RETRIES}）"
            )
        pct = ctx_k / 1000.0
        helm_cfg = load_config(self.root)["helm"]
        reason = f"ctx {ctx_k:g}k/1M ≥ {helm_cfg['ctxHandoff']:.0%} 交接阈值"
        old_agent = self._find_agent(agents, self.helm)
        old_tab = str(old_agent.get("tab_id") or "") if old_agent else ""
        workspace = str(old_agent.get("workspace_id") or "") if old_agent else ""
        if not workspace and ":" in old_pane:
            workspace = old_pane.split(":", 1)[0]
        started_at = utc_now()
        base = {
            "old": self.helm,
            "oldPane": old_pane,
            "oldTab": old_tab,
            # P1-1：time 会被后续失败重写为失败时刻，自愈基准固定用 startedAt。
            "startedAt": started_at,
            "time": started_at,
            "reason": reason,
            # 每次新交接重置；failed 后重试时保留递增计数（FB-104）。
            "retry": str(retry),
        }
        if not workspace:
            return None, self._handoff_fail(
                "tab create",
                "无法确定 workspace（agent 无 workspace_id 且旧 pane 无冒号前缀）",
                base,
            )
        return {
            "base": base,
            "workspace": workspace,
            "successor": self._successor_name(agents),
            "tab_label": helm_cfg["tabLabel"],
            "reason": reason,
            "ctx_k": ctx_k,
            "pct": pct,
        }, None

    def _handoff_create_tab(self, ctx: dict) -> tuple[str, str, dict | None]:
        base = ctx["base"]
        # 交接前置：先归档 progress（失败只告警），再做任何 tab/pane 变更。
        self._rotate_progress_before_handoff()
        code, output, error = self.dispatch(
            self.root,
            ["tab", "create", "--workspace", ctx["workspace"], "--cwd", str(self.root),
             "--label", ctx["tab_label"], "--no-focus"],
        )
        if code != 0:
            return "", "", self._handoff_fail("tab create", error or output, base)
        new_pane = self._extract_pane(output)
        new_tab = self._extract_tab(output)
        base.update({"new": ctx["successor"], "newPane": new_pane, "newTab": new_tab})
        if not new_pane:
            return "", "", self._handoff_fail(
                "tab create", f"未返回 pane：{output.strip()}", base)
        if not new_tab:
            return "", "", self._handoff_fail(
                "tab create", f"未返回 tab：{output.strip()}", base)

        # FB-038：tab create 后确认新 tab 只有一个 pane（多出空 pane 关闭，失败只告警）。
        self._ensure_handoff_tab_single_pane(new_tab, new_pane)
        return new_pane, new_tab, None

    def _handoff_start_successor(self, ctx: dict, new_pane: str) -> dict | None:
        runtime = self._helm_runtime()
        start_args = handoff_start_args(runtime, new_pane, ctx["successor"])
        code, output, error = self.dispatch(self.root, start_args)
        if code != 0:
            return self._handoff_fail("dispatch start", error or output, ctx["base"])
        return None

    def _handoff_send_brief(self, ctx: dict) -> dict | None:
        base = ctx["base"]
        portfolio = load_config(self.root)["portfolioDir"]
        message = (
            f"交接接手：原总舵 {self.helm} 的 ctx 已达 {ctx['ctx_k']:g}k/1M（{ctx['pct']:.0%}）。\n"
            "按「交接读取范围（硬）」读取：`python3 scripts/plan-status.py --digest --boot` 一屏"
            "（≤8KB；`## 0. BOOT` 已含首报信息，末尾 `<!-- digest_bytes=N -->` 为机器测量字节，"
            "首报引用该 N，不自报）；缺项时按编号/关键词一次 grep"
            f"（活跃流 Next Step / {portfolio}/feedback.md 待复盘 / 未读回执）。\n"
            "禁整读 看板/progress/task_plan/feedback/findings/历史流 plan/共识；"
            "单文件 >20KB 禁 Read；看板仅按关键词 grep。\n"
            f"读取预算（硬）：{BOOT_BUDGET_ITEMS}。\n"
            "完成接手首报（当前进度/在跑 agent/待办/下一步，须带 handoff_read_bytes=<n>），"
            "首报后 guard 会确认并关闭旧舵 pane 与旧 tab。"
        )
        # 2.2.32/T76/B3：交接 prompt 走文件（dispatch --message 只收文件路径，
        # 内联文本被拒；先落 <crew>/handoff-message-<ts>.md 再传 --message-file）。
        message_file = self.crew_dir / f"handoff-message-{int(time.time())}.md"
        try:
            message_file.write_text(message, encoding="utf-8")
        except OSError as exc:
            return self._handoff_fail(
                "handoff message file", f"写入失败：{exc}", base)
        # T230：brief 路径写回 handoff，交接证据可直接读取。
        base["briefFile"] = str(message_file)
        code, output, error = self.dispatch(
            self.root, ["prompt", "--agent", ctx["successor"],
                        "--message-file", str(message_file)]
        )
        if code != 0:
            return self._handoff_fail("dispatch prompt", error or output, base)
        return None

    def _sync_helm_agent_name(self, successor: str) -> str:
        """T102：把配置 helm.agentName 同步为继任名；返回需附在通知里的失败说明。"""
        try:
            changed = helm_agent_name.write_agent_name(self.root, successor)
        except Exception as exc:  # noqa: BLE001 - 配置写失败不阻断交接
            self.log(f"helm.agentName 更新失败：{type(exc).__name__}: {exc}")
            return f"；helm.agentName 未更新（{type(exc).__name__}: {exc}）"
        if changed:
            self.log(f"helm.agentName 已更新为 {successor}")
        return ""

    def _handoff_finish(self, ctx: dict, new_pane: str, new_tab: str) -> dict:
        base = ctx["base"]
        # 新一轮交接：清掉上一轮 handoff 的校验/回收标记，避免误抑制本轮残留回收。
        self._write_handoff(
            **base, phase="started", result="ok", successorWasWorking="0",
            tabCheck="", reclaim="", error="", recoveredAt="",
            recoveredFrom="", reset="", firstReportAt="", firstReportSec="",
        )
        name_note = self._sync_helm_agent_name(ctx["successor"])
        self._notify_handoff(
            "guard 交接",
            f"交接已启动：继任总舵 {ctx['successor']}（pane {new_pane}，tab {new_tab}），"
            f"旧舵 {self.helm} 待首报后关闭；请 Captain 知悉{name_note}。",
        )
        self.log(f"交接已启动：{self.helm} → {ctx['successor']}（pane {new_pane}，tab {new_tab}）")
        return {"action": "started", "reason": ctx["reason"], "new": ctx["successor"],
                "newPane": new_pane, "newTab": new_tab}

    def _start_handoff(self, agents: list[dict], ctx_k: float, old_pane: str,
                       retry: int = 0) -> dict:
        ctx, early = self._handoff_init(agents, ctx_k, old_pane, retry=retry)
        if early is not None:
            return early
        new_pane, new_tab, early = self._handoff_create_tab(ctx)
        if early is not None:
            return early
        early = self._handoff_start_successor(ctx, new_pane)
        if early is not None:
            return early
        early = self._handoff_send_brief(ctx)
        if early is not None:
            return early
        return self._handoff_finish(ctx, new_pane, new_tab)

    def _continue_handoff_wait(
            self, fields: dict[str, str],
            agents: list[dict]) -> tuple[dict | None, dict | None]:
        successor = fields.get("new", "")
        old_pane = fields.get("oldPane", "")
        if not successor:
            return None, self._handoff_fail("state", "guard.handoff 缺 new", fields)
        # 旧舵身份一律取 handoff old：guard 重启后 self.helm 可能已是继任。
        old_name = fields.get("old") or self.helm
        base = {
            "old": old_name,
            "oldPane": old_pane,
            "oldTab": fields.get("oldTab", ""),
            "new": successor,
            "newPane": fields.get("newPane", ""),
            "newTab": fields.get("newTab", ""),
            # T163：旧格式无 startedAt；失败会改写 time，此处补齐交接起始基准。
            "startedAt": fields.get("startedAt") or fields.get("time", ""),
            "time": utc_now(),
            "reason": fields.get("reason", ""),
        }

        agent = self._find_agent(agents, successor)
        status = str(agent.get("agent_status") or "") if agent else ""
        if status == "working" and fields.get("successorWasWorking") != "1":
            self._write_handoff(successorWasWorking="1")
            fields["successorWasWorking"] = "1"
            self.log(f"继任 {successor} 正在接手")
        # FB-104：继任已产出首报/回执即视为接手成功——交互式继任可能在做完首报
        # 后立即回到 idle，采样永远等不到 working（successorWasWorking 未置 1）。
        # P2-3：blocked 继任不能靠回执直接关旧舵（唯一总舵可能 blocked），
        # 继续按 blocked 走有界等待，旧舵保留并最终失败通知。
        since = fields.get("startedAt") or fields.get("time", "")
        report_at = ""
        if status != "blocked":
            report_at = self._successor_first_report_at(successor, since)
        reported = bool(report_at)
        if reported:
            self._record_first_report(
                successor, fields, report_at, reason="receipt")
            if fields.get("successorWasWorking") != "1":
                self._write_handoff(successorWasWorking="1")
                fields["successorWasWorking"] = "1"
                self.log(f"继任 {successor} 已有首报回执，视为已接手")
        ready = status == "done" or (
            status == "idle" and fields.get("successorWasWorking") == "1"
        ) or reported
        if ready and not fields.get("firstReportAt"):
            # T230：无回执但状态已 done/idle 接手，按“首轮处理完成”记录一次。
            self._record_first_report(
                successor, fields, utc_now(), reason=f"status={status or 'unknown'}")
        if not ready:
            outcome = self._handoff_wait_round(successor, agent, status, base)
            if outcome is not None:
                return None, outcome
            return None, {"action": "wait", "reason": f"等待继任 {successor} 首报"}
        return {"base": base, "successor": successor,
                "old_pane": old_pane, "old_name": old_name}, None

    def _handoff_wait_round(
            self, successor: str, agent: dict | None, status: str,
            base: dict[str, str]) -> dict | None:
        """未就绪的一轮等待（FB-104/P2-4）：返回 None=继续等待，dict=本轮结论。

        - 缺失/blocked/unknown：连续 HANDOFF_STALL_ROUNDS 轮 → failed；
        - idle 等可达状态：不累计失败轮次；idle 无首报长窗提醒人工一次。
        """
        stalled = agent is None or status in ("blocked", "unknown")
        state_text = "不存在" if agent is None else (status or "未知")
        if stalled:
            self.handoff_wait_rounds += 1
            self.handoff_wait_note = state_text
            if self.handoff_wait_rounds >= HANDOFF_STALL_ROUNDS:
                return self._handoff_fail(
                    "首报等待",
                    f"继任 {successor} {state_text}"
                    f"（连续 {self.handoff_wait_rounds} 轮）",
                    base,
                )
            self.log(
                f"继任 {successor} {state_text}，等待首报"
                f"（{self.handoff_wait_rounds}/{HANDOFF_STALL_ROUNDS} 轮）"
            )
            return None
        if status == "idle":
            self.handoff_idle_rounds += 1
        if self.handoff_wait_note != state_text:
            self.handoff_wait_note = state_text
            self.log(
                f"继任 {successor} {state_text}"
                "（可达，不累计失败轮次），等待首报"
            )
        if (status == "idle"
                and self.handoff_idle_rounds >= HANDOFF_IDLE_REMIND_ROUNDS
                and not self.handoff_idle_notified):
            self.handoff_idle_notified = True
            self._notify_handoff(
                "guard 交接等待",
                f"继任 {successor} 连续 {self.handoff_idle_rounds} 轮空闲且无首报；"
                "交接仍在等待、旧舵保留。请人工核查继任是否收到交接 prompt。",
            )
            self.log(
                f"继任 {successor} 空闲无首报 "
                f"{self.handoff_idle_rounds} 轮，已提醒人工核查"
            )
        return None

    def _successor_first_report_at(self, successor: str, since: str = "") -> str:
        """继任首报回执的 ts；未找到返回空串（FB-104/T230）。

        只认 from=继任 且（status=done 或带 `handoff_read_bytes`）的回执；handoff
        带起始时间时要求回执 ts 不早于该时间，避免旧任务回执误判。状态口径与
        runtime 无关（qoder/opencode/claude 共用 inbox 真源）。
        """
        since_epoch = crew_util.parse_iso_epoch(since)
        for receipt in self._inbox_receipts():
            if str(receipt.get("from") or "") != successor:
                continue
            receipt_status = receipt.get("status")
            # P2-3：blocked 回执不算接手成功（唯一总舵可能 blocked，须保留旧舵）。
            if receipt_status == "blocked":
                continue
            if receipt_status != "done" and "handoff_read_bytes" not in receipt:
                continue
            receipt_ts = str(receipt.get("ts") or "").strip()
            if since_epoch is not None:
                ts_epoch = crew_util.parse_iso_epoch(receipt_ts)
                if ts_epoch is None or ts_epoch < since_epoch:
                    continue
            return receipt_ts or utc_now()
        return ""

    def _successor_first_report(self, successor: str, since: str = "") -> bool:
        return bool(self._successor_first_report_at(successor, since))

    def _record_first_report(self, successor: str, fields: dict[str, str],
                             report_at: str = "", reason: str = "") -> str:
        """T230：记录新舵首报时间/耗时（幂等），并写 agent-log 事件。"""
        existing = str(fields.get("firstReportAt") or "").strip()
        if existing:
            return existing
        first_at = report_at or utc_now()
        started_at = str(fields.get("startedAt") or fields.get("time") or "")
        start_epoch = crew_util.parse_iso_epoch(started_at)
        end_epoch = crew_util.parse_iso_epoch(first_at)
        duration = ""
        if start_epoch is not None and end_epoch is not None:
            duration = str(max(0, round(end_epoch - start_epoch)))
        self._write_handoff(
            firstReportAt=first_at, firstReportSec=duration,
            successorWasWorking="1",
        )
        fields["firstReportAt"] = first_at
        fields["firstReportSec"] = duration
        fields["successorWasWorking"] = "1"
        self._audit_agent_log(
            "handoff-first-report", successor,
            startedAt=started_at, firstReportAt=first_at,
            durationSec=duration, source=reason or "receipt",
        )
        self.log(
            f"继任 {successor} 首报完成：{first_at}"
            f"（startedAt={started_at or '缺失'}，耗时={duration or '未知'}s）"
        )
        return first_at

    def _self_heal_target_healthy(
            self, agent: dict, agents: list[dict], pane: str) -> bool:
        """P1-1：自愈目标必须 idle/working、在册且非审批中；blocked/unknown 拒绝。"""
        if str(agent.get("agent_status") or "").strip() \
                not in SELF_HEAL_HEALTHY_STATUSES:
            return False
        try:
            pending = self._detect_stuck(agents, self.clock())
        except Exception:  # noqa: BLE001 - 审批状态无法确认时保守不自愈
            return False
        name = str(agent.get("name") or "")
        for item in pending or []:
            if (str(item.get("agent") or "") == name
                    or (pane and str(item.get("pane") or "") == pane)):
                return False
        return True

    def _registry_live_helm(
            self, agents: list[dict]) -> tuple[str, str, str] | None:
        """T230：registry 唯一最新 helm 且在 agent list 可唯一定位 → (name,pane,tab)。

        P1-1：只接受健康继任（idle/working、在册唯一、非审批中）；blocked/unknown
        或无可用状态一律返回 None，保持 failed，不得关闭旧舵 pane/tab。
        """
        try:
            registry = self._dispatch_registry()
        except Exception:  # noqa: BLE001 - 注册表不可读时不自愈
            return None
        registry_helm, note = crew_identity.pick_registry_helm(registry)
        if registry_helm is None and note.startswith("registry 无 role=helm"):
            # T230：registry 无 helm 记录时回退配置 helm.agentName（唯一现役口径）。
            configured = ""
            try:
                raw_cfg = helm_agent_name.load_config(self.root)
                helm_cfg = raw_cfg.get("helm") if isinstance(raw_cfg, dict) else None
                if isinstance(helm_cfg, dict):
                    configured = str(helm_cfg.get("agentName") or "").strip()
            except (OSError, ValueError):
                configured = ""
            if configured:
                registry_helm = crew_identity.RegistryHelm(configured, {})
        if registry_helm is None:
            return None
        matches = [
            agent for agent in agents
            if str(agent.get("name") or "") == registry_helm.name
        ]
        if len(matches) != 1:
            return None
        pane = str(matches[0].get("pane_id") or "").strip()
        tab = str(matches[0].get("tab_id") or "").strip()
        registry_pane = str(registry_helm.info.get("pane") or "").strip()
        if not pane or not tab:
            return None
        if registry_pane and registry_pane != pane:
            return None
        if not self._self_heal_target_healthy(matches[0], agents, pane):
            # blocked/unknown/审批中：保持 failed，等人工或下次成功交接。
            return None
        return registry_helm.name, pane, tab

    def _reset_failed_handoff(self, fields: dict[str, str]) -> dict:
        """T230：显式 reset 清除失败状态（人工写 reset=1 到 guard.handoff）。"""
        self._write_handoff(
            phase="done", result="ok", error="", reset="",
            recoveredAt=utc_now(), recoveredFrom="explicit-reset",
            successorWasWorking=fields.get("successorWasWorking", "0"),
        )
        self.log("handoff 失败状态已按显式 reset 清除")
        return {"action": "none"}

    def _recover_failed_handoff_via_registry(
            self, fields: dict[str, str], agents: list[dict]) -> bool:
        """T230：failed 时按 registry 唯一现役自愈（与 T204 phase=done 权威一致）。"""
        target = self._registry_live_helm(agents)
        if target is None:
            return False
        name, pane, tab = target
        self._write_handoff(
            phase="done", result="ok", new=name, newPane=pane, newTab=tab,
            successorWasWorking="1", doneAt=utc_now(), recoveredAt=utc_now(),
            recoveredFrom="failed", error="", reclaim="", reset="",
        )
        self.helm = name
        self.handoff_failed_noted = False
        self.handoff_attempted = False
        self.handoff_wait_rounds = 0
        self.handoff_close_rounds = 0
        self.handoff_wait_note = ""
        self.handoff_idle_rounds = 0
        self.handoff_idle_notified = False
        self._notify_handoff(
            "guard 交接",
            f"交接失败已按 registry 唯一现役自愈：{name}"
            f"（pane {pane}，tab {tab}）；请 Captain 知悉。",
        )
        self.log(
            f"交接失败自愈（registry 唯一现役）：{fields.get('new') or '(空)'}"
            f" → {name}（pane {pane}，tab {tab}）")
        return True

    def _recover_failed_handoff(self, fields: dict[str, str],
                                agents: list[dict]) -> bool:
        """failed 交接自愈（FB-104）：继任已有首报回执 → 改写 done/ok。

        失败可能发生在 guard 采样空窗（继任已完成首报又回到 idle）。此时按
        实际接手处理：清 reclaim 标记让旧舵残留回收照常执行一次。blocked/
        unknown/审批中继任不自愈（旧舵保留，P1-1/P2-3）；自愈成功后复位
        attempted 等等待字段（P1-2），同进程内可再次交接。
        """
        successor = str(fields.get("new") or "").strip()
        matches = [
            agent for agent in agents
            if successor and str(agent.get("name") or "") == successor
        ] if successor else []
        if len(matches) != 1:
            return False
        agent = matches[0]
        # P1-1：仅健康继任（idle/working、在册唯一、非审批中）可自愈。
        if not self._self_heal_target_healthy(
                agent, agents, self._agent_pane(agent)):
            return False
        # P1-1：失败会把 time 重写为失败时刻，自愈基准用交接起始 startedAt。
        since = fields.get("startedAt") or fields.get("time", "")
        report_at = self._successor_first_report_at(successor, since)
        if not report_at:
            return False
        self._record_first_report(
            successor, fields, report_at, reason="recovered-receipt")
        self._write_handoff(
            phase="done", result="ok", successorWasWorking="1",
            doneAt=utc_now(), recoveredAt=utc_now(), error="", reclaim="",
            reset="",
        )
        self.helm = successor
        self.handoff_failed_noted = False
        # P1-2：与 _continue_handoff_finish 同口径复位，同进程内可再次交接。
        self.handoff_attempted = False
        self.handoff_wait_rounds = 0
        self.handoff_close_rounds = 0
        self.handoff_wait_note = ""
        self.handoff_idle_rounds = 0
        self.handoff_idle_notified = False
        self._notify_handoff(
            "guard 交接",
            f"交接失败已恢复：继任 {successor} 已有首报回执，按实际接手处理；"
            "请 Captain 知悉。",
        )
        self.log(f"交接失败已恢复：继任 {successor} 已有首报回执（FB-104）")
        return True

    def _continue_handoff_prepare(self, ctx: dict, fields: dict[str, str],
                                  agents: list[dict]) -> tuple[str, object]:
        base = ctx["base"]
        old_agent = self._find_agent(agents, ctx["old_name"])
        old_status = str(old_agent.get("agent_status") or "") if old_agent else ""
        # FB-045：操作前用 oldPane 反查真实 tab；手工 handoff 的 oldTab 可能沿用
        # 上一轮旧值。反查到就以反查为准并写回纠正；反查不到时 fail-soft。
        try:
            panes: list[dict] | None = self.list_panes()
        except Exception as exc:  # noqa: BLE001 - pane list 不可用时保持 legacy 兜底
            panes = None
            self.log(f"旧舵 pane/tab 反查失败（pane list）：{type(exc).__name__}: {exc}")
        check = validate_handoff_fields(fields, agents, panes)
        base["oldTab"] = check.old_tab
        base["tabCheck"] = f"{check.status}:{check.note}"
        if check.status == "mismatch":
            self.log(f"交接 oldTab 不一致：{check.note}；以反查为准并写回 handoff")
            self._write_handoff(oldTab=check.old_tab, tabCheck=base["tabCheck"])
        elif check.status == "missing_handoff_tab":
            self.log(f"交接 oldTab 缺失：{check.note}；已写回 handoff")
            self._write_handoff(oldTab=check.old_tab, tabCheck=base["tabCheck"])
        return old_status, check

    def _continue_handoff_close_pane(
            self, ctx: dict, old_status: str,
            check: object) -> tuple[bool, str, dict | None]:
        base = ctx["base"]
        old_name, old_pane = ctx["old_name"], ctx["old_pane"]
        close_note = f"旧舵 {old_name} 仍在运行（{old_status or 'working'}），未关闭"
        pane_closed = False
        if check.status == "pane_gone":
            close_note = (f"旧舵 {old_name} 的 pane {old_pane or '未知'} 已不存在；"
                          "旧 tab 未验证、未关闭")
            self.log(f"残留收敛：{close_note}")
        elif old_pane and old_status in ("", "idle", "done", "unknown"):
            code, output, error = self.dispatch(
                self.root, ["pane", "close", "--pane", old_pane,
                    "--caller", "guard"]
            )
            if code != 0:
                return False, "", self._handoff_fail("pane close", error or output, base)
            pane_closed = True
            close_note = "旧舵 pane 已关闭"
        elif not old_pane:
            close_note = "旧舵 pane 未知，未关闭"
        else:
            # 旧舵仍在 working/blocked：不杀，有界等待后转 failed 交人工。
            self.handoff_close_rounds += 1
            if self.handoff_close_rounds >= HANDOFF_STALL_ROUNDS:
                return False, "", self._handoff_fail(
                    "旧舵收口",
                    f"旧舵 {old_name} 连续 {self.handoff_close_rounds} 轮"
                    f"仍为 {old_status}，不自动关闭",
                    base,
                )
            self.log(
                f"{close_note}（{self.handoff_close_rounds}/{HANDOFF_STALL_ROUNDS} 轮）"
            )
            return False, "", {"action": "wait", "reason": close_note}
        return pane_closed, close_note, None

    def _continue_handoff_close_tab(self, old_tab: str, pane_closed: bool,
                                    close_note: str) -> str:
        if pane_closed and old_tab:
            remaining = None
            try:
                remaining = [
                    pane for pane in self.list_panes()
                    if isinstance(pane, dict)
                    and str(pane.get("tab_id") or "") == old_tab
                ]
            except Exception as exc:  # noqa: BLE001 - 无法确认剩余 pane 时不关旧 tab
                self.log(
                    f"旧 tab {old_tab} 剩余 pane 检查失败：{type(exc).__name__}: {exc}"
                )
            if remaining is None:
                close_note += f"；旧 tab {old_tab} 未关闭（无法确认剩余 pane）"
            elif remaining:
                close_note += (
                    f"；旧 tab {old_tab} 仍有 {len(remaining)} 个 pane，未关闭"
                )
            else:
                code, output, error = self.dispatch(
                    self.root, ["tab", "close", "--tab", old_tab,
                    "--caller", "guard"]
                )
                if code != 0:
                    detail = (error or output).strip()
                    close_note += f"；旧 tab {old_tab} 关闭失败（{detail}），已入清理队列重试"
                    self.log(f"旧 tab {old_tab} 关闭失败：{detail}")
                    self._cleanup_enqueue(
                        "tab", old_tab, detail, allow_helm=True)
                else:
                    close_note += f"；旧 tab {old_tab} 已关闭"
                    self._cleanup_remove("tab", old_tab)
        return close_note

    def _continue_handoff_finish(self, ctx: dict, close_note: str) -> dict:
        base, successor = ctx["base"], ctx["successor"]
        self._write_handoff(
            **base, phase="done", result="ok", successorWasWorking="1",
            doneAt=utc_now(), error="", recoveredFrom="", reset="",
        )
        self.helm = successor
        # 一次交接已完成；新 helm 后续再达阈值时允许再次交接（防同进程永久短路）。
        self.handoff_attempted = False
        self.handoff_wait_rounds = 0
        self.handoff_close_rounds = 0
        self.handoff_wait_note = ""
        self.handoff_idle_rounds = 0
        self.handoff_idle_notified = False
        # T102：交接完成再兜底同步一次（guard 重启跨过 started 写配置窗口时补写）。
        close_note += self._sync_helm_agent_name(successor)
        self._notify_handoff(
            "guard 交接",
            f"交接完成：{base['old']} → {successor}；{close_note}；请 Captain 知悉。",
        )
        self.log(f"交接完成：{base['old']} → {successor}；{close_note}")
        return {"action": "done", "reason": f"交接完成（{close_note}）",
                "new": successor, "newPane": base["newPane"]}

    def _continue_handoff(self, fields: dict[str, str], agents: list[dict]) -> dict:
        ctx, early = self._continue_handoff_wait(fields, agents)
        if early is not None:
            return early
        old_status, check = self._continue_handoff_prepare(ctx, fields, agents)
        pane_closed, close_note, early = self._continue_handoff_close_pane(
            ctx, old_status, check)
        if early is not None:
            return early
        close_note = self._continue_handoff_close_tab(
            ctx["base"]["oldTab"], pane_closed, close_note)
        return self._continue_handoff_finish(ctx, close_note)

    def _cleanup_queue_path(self) -> Path:
        return self.crew_dir / CLEANUP_QUEUE_FILE

    def _load_cleanup_queue(self) -> dict:
        path = self._cleanup_queue_path()
        if not path.exists():
            return {"version": 1, "items": {}}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self.log(f"清理队列读取失败（按空队列继续）：{type(exc).__name__}: {exc}")
            return {"version": 1, "items": {}}
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, dict):
            return {"version": 1, "items": {}}
        return {
            "version": 1,
            "items": {str(key): value for key, value in items.items()
                      if isinstance(value, dict)},
        }

    def _save_cleanup_queue(self, data: dict) -> None:
        try:
            crew_util.atomic_write_json(self._cleanup_queue_path(), data)
        except (OSError, TypeError, ValueError) as exc:
            self.log(f"清理队列写入失败：{type(exc).__name__}: {exc}")

    def _cleanup_enqueue(self, kind: str, target: str, reason: str = "",
                         allow_helm: bool = False) -> None:
        """T230：关闭失败入队（key=kind:target 幂等，队列有界）。"""
        target = str(target or "").strip()
        if not target:
            return
        key = f"{kind}:{target}"
        data = self._load_cleanup_queue()
        items = data["items"]
        now = utc_now()
        item = items.get(key)
        if isinstance(item, dict):
            item["reason"] = str(reason or item.get("reason") or "")[:300]
            item["lastAt"] = now
            if allow_helm:
                item["allowHelm"] = True
        else:
            items[key] = {
                "kind": kind, "target": target,
                "reason": str(reason or "")[:300],
                "attempts": 0, "firstAt": now, "lastAt": now,
                "exhausted": False, "allowHelm": bool(allow_helm),
            }
            self.log(f"清理队列入队：{key}（{reason or '关闭失败'}）")
        if len(items) > CLEANUP_QUEUE_MAX_ITEMS:
            overflow = len(items) - CLEANUP_QUEUE_MAX_ITEMS
            oldest = sorted(
                items, key=lambda k: str(items[k].get("firstAt") or ""))
            for drop in oldest[:overflow]:
                items.pop(drop, None)
            self.log(f"清理队列超过 {CLEANUP_QUEUE_MAX_ITEMS} 项，淘汰最旧 {overflow} 项")
        self._save_cleanup_queue(data)

    def _cleanup_remove(self, kind: str, target: str) -> None:
        key = f"{kind}:{str(target or '').strip()}"
        data = self._load_cleanup_queue()
        if key in data["items"]:
            data["items"].pop(key, None)
            self._save_cleanup_queue(data)

    def _cleanup_mark_failure(self, data: dict, key: str, reason: str) -> bool:
        item = data["items"].get(key)
        if not isinstance(item, dict):
            return False
        attempts = int(item.get("attempts") or 0) + 1
        item["attempts"] = attempts
        item["lastAt"] = utc_now()
        item["reason"] = str(reason or item.get("reason") or "")[:300]
        if attempts >= CLEANUP_MAX_ATTEMPTS:
            item["exhausted"] = True
            self.log(
                f"清理队列：{key} 重试 {attempts} 次仍失败，停止自动重试"
                f"（{reason}）")
        else:
            self.log(
                f"清理队列：{key} 第 {attempts}/{CLEANUP_MAX_ATTEMPTS} 次"
                f"关闭失败（{reason}）")
        return True

    def _cleanup_prune(self, data: dict, now_epoch: float) -> bool:
        """清理 7 天未动作的过期条目；返回是否有改动。"""
        items = data["items"]
        changed = False
        for key, item in list(items.items()):
            last_epoch = crew_util.parse_iso_epoch(item.get("lastAt"))
            if (last_epoch is not None
                    and now_epoch - last_epoch > CLEANUP_QUEUE_TTL_SECONDS):
                items.pop(key, None)
                changed = True
        return changed

    def _cleanup_tab_allowed(self, item: dict, tab: dict | None,
                             panes: list[dict],
                             current_tab: str) -> tuple[bool, str]:
        """T230：清理队列的 tab 保护；返回 (可关闭, 跳过原因)。"""
        target = str(item.get("target") or "")
        if tab is None:
            return False, "gone"
        label = str(tab.get("label") or "")
        if target == current_tab:
            return False, "current-tab"
        if HELM_TAB_LABEL_MARK in label and not item.get("allowHelm"):
            return False, "helm-label"
        if tab.get("focused") is True:
            return False, "focused"
        remaining = [
            pane for pane in panes
            if isinstance(pane, dict)
            and str(pane.get("tab_id") or "") == target
        ]
        if remaining:
            return False, "remaining-panes"
        return True, ""

    def _cleanup_pane_allowed(self, item: dict, pane: dict | None,
                              tabs: dict[str, dict], current_pane: str,
                              current_tab: str) -> tuple[bool, str]:
        target = str(item.get("target") or "")
        if pane is None:
            return False, "gone"
        if target == current_pane:
            return False, "current-pane"
        tab_id = str(pane.get("tab_id") or "")
        tab = tabs.get(tab_id)
        if tab_id and tab_id == current_tab:
            return False, "current-tab"
        label = str(tab.get("label") or "") if tab is not None else ""
        if HELM_TAB_LABEL_MARK in label and not item.get("allowHelm"):
            return False, "helm-label"
        if pane.get("focused") is not False:
            return False, "focused"
        return True, ""

    def _process_cleanup_queue(self, agents: list[dict]) -> None:
        """T230：每轮有界重试旧 tab/pane 关闭；总舵/现役/聚焦一律不自动关。"""
        if not self._cleanup_queue_path().exists():
            return
        data = self._load_cleanup_queue()
        items = data["items"]
        if not items:
            return
        try:
            tabs = self._tabs_by_id()
            panes = self.list_panes()
        except Exception as exc:  # noqa: BLE001 - 取数失败本轮不动作
            self.log(f"清理队列：tab/pane 取数失败：{type(exc).__name__}: {exc}")
            return
        if tabs is None:
            return
        panes = [pane for pane in panes if isinstance(pane, dict)]
        panes_by_id = {
            str(pane.get("pane_id")): pane
            for pane in panes if pane.get("pane_id")
        }
        current_agent = self._find_agent(agents, self.helm)
        if current_agent is None:
            # 交接窗口内 self.helm 可能尚未切到继任；以 handoff.new 兜底保护现役。
            try:
                state = self._read_handoff()
            except Exception:  # noqa: BLE001 - 读不到时按 self.helm 口径
                state = {}
            if state.get("phase") in ("started", "done"):
                current_agent = self._find_agent(
                    agents, str(state.get("new") or "").strip())
        current_pane = self._agent_pane(current_agent) if current_agent else ""
        current_tab = str(current_agent.get("tab_id") or "") if current_agent else ""
        changed = self._cleanup_prune(data, self.clock())
        for key, item in sorted(items.items()):
            if not isinstance(item, dict) or item.get("exhausted"):
                continue
            kind, target = str(item.get("kind") or ""), str(item.get("target") or "")
            if kind == "tab":
                allowed, note = self._cleanup_tab_allowed(
                    item, tabs.get(target), panes, current_tab)
                if note in ("gone", "current-tab", "current-pane", "helm-label"):
                    items.pop(key, None)
                    changed = True
                    self.log(f"清理队列：{key} 不再自动关闭（{note}）")
                    continue
                if not allowed:
                    continue
                code, output, error = self.dispatch(
                    self.root, ["tab", "close", "--tab", target,
                                "--caller", "guard"])
            elif kind == "pane":
                allowed, note = self._cleanup_pane_allowed(
                    item, panes_by_id.get(target), tabs, current_pane, current_tab)
                if note in ("gone", "current-pane", "current-tab", "helm-label"):
                    items.pop(key, None)
                    changed = True
                    self.log(f"清理队列：{key} 不再自动关闭（{note}）")
                    continue
                if not allowed:
                    continue
                code, output, error = self.dispatch(
                    self.root, ["pane", "close", "--pane", target,
                                "--caller", "guard"])
            else:
                items.pop(key, None)
                changed = True
                self.log(f"清理队列：未知类型 {kind}，已丢弃 {target}")
                continue
            if code == 0:
                items.pop(key, None)
                changed = True
                self.log(f"清理队列：{key} 已关闭")
            else:
                detail = (error or output).strip().splitlines()
                reason = detail[0] if detail else f"退出码 {code}"
                if self._cleanup_mark_failure(data, key, reason):
                    changed = True
        if changed:
            self._save_cleanup_queue(data)

    def _tabs_by_id(self) -> dict[str, dict] | None:
        """tab_id → tab（含 label/focused）；取数失败返回 None（调用方按无法判定处理）。"""
        try:
            tabs = self.list_tabs()
        except Exception as exc:  # noqa: BLE001 - tab list 故障按无法判定处理
            self.log(f"tab list 不可用（残留回收无法确认白名单/聚焦）："
                     f"{type(exc).__name__}: {exc}")
            return None
        return {
            str(tab["tab_id"]): tab
            for tab in tabs
            if isinstance(tab, dict) and tab.get("tab_id")
        }

    def _reclaim_context(
            self, fields: dict[str, str],
            agents: list[dict]) -> tuple[dict | None, str | None]:
        if fields.get("reclaim"):
            return None, ""
        old_name = str(fields.get("old") or "").strip()
        current = str(fields.get("new") or self.helm).strip() or self.helm
        if not old_name:
            self._write_handoff(reclaim="skipped:no-old")
            return None, "skipped"
        if old_name == current:
            self._write_handoff(reclaim="skipped:current")
            return None, "skipped"
        old_agent = self._find_agent(agents, old_name)
        if old_agent is None:
            self._write_handoff(reclaim="gone")
            self.log(f"残留回收：旧 helm {old_name} 已不存在（reclaim=gone）")
            return None, "gone"
        if not self._in_project(old_agent):
            self._write_handoff(reclaim="skipped:out-of-project")
            self.log(f"残留回收：旧 helm {old_name} cwd 不在本仓/worktree，"
                     "不关闭")
            return None, "skipped"
        status = str(old_agent.get("agent_status") or "")
        if not guard_core.reclaim_status_allowed(status):
            self._write_handoff(reclaim=f"skipped:status={status or 'unknown'}")
            self.log(f"残留回收：旧 helm {old_name} 状态 {status or 'unknown'}，"
                     "不关闭（仅记录一次）")
            return None, "skipped"
        pane_id = self._agent_pane(old_agent)
        if not pane_id:
            self._write_handoff(reclaim="skipped:no-pane")
            self.log(f"残留回收：旧 helm {old_name} 无 pane 信息，不关闭")
            return None, "skipped"
        try:
            panes = self.list_panes()
        except Exception as exc:  # noqa: BLE001 - 无法确认 pane/tab 时不动作
            self._write_handoff(reclaim="skipped:pane-list")
            self.log(f"残留回收：pane list 不可用（{type(exc).__name__}: {exc}），"
                     "不关闭")
            return None, "skipped"
        return {"old_name": old_name, "current": current, "old_agent": old_agent,
                "pane_id": pane_id, "panes": panes}, None

    def _reclaim_tab_target(
            self, ctx: dict, fields: dict[str, str],
            agents: list[dict]) -> tuple[str | None, dict | None, str | None]:
        old_name, pane_id = ctx["old_name"], ctx["pane_id"]
        panes = ctx["panes"]
        pane_entry = next(
            (pane for pane in panes
             if isinstance(pane, dict)
             and str(pane.get("pane_id") or "") == pane_id),
            None,
        )
        if pane_entry is None:
            self._write_handoff(reclaim="gone")
            self.log(f"残留回收：旧 helm {old_name} 的 pane {pane_id} 已不存在"
                     "（reclaim=gone）")
            return None, None, "gone"
        current = ctx["current"]
        current_agent = self._find_agent(agents, current)
        # 现役 pane/tab 以 agent list 为准，handoff newPane/newTab 兜底（保护面更大）。
        current_pane = (self._agent_pane(current_agent)
                        or str(fields.get("newPane") or "").strip())
        current_tab = ""
        if current_agent is not None:
            current_tab = str(current_agent.get("tab_id") or "")
            if not current_tab and current_pane:
                current_tab, _ = pane_tab_lookup(current_pane, agents, panes)
        if not current_tab:
            current_tab = str(fields.get("newTab") or "").strip()
        if pane_id == current_pane:
            self._write_handoff(reclaim="skipped:current-pane")
            self.log(f"残留回收：旧 helm {old_name} pane 与现役 pane 相同，不关闭")
            return None, None, "skipped"
        tab_id = (str(pane_entry.get("tab_id") or "")
                  or str(ctx["old_agent"].get("tab_id") or ""))
        if not tab_id:
            self._write_handoff(reclaim="unresolved:tab")
            self.log(f"残留回收：旧 helm {old_name} 的 tab 无法确认（pane list/agent "
                     "list 均无 tab 信息），未关闭")
            return None, None, "unresolved"
        if tab_id == current_tab:
            self._write_handoff(reclaim="skipped:current-tab")
            self.log(f"残留回收：旧 helm {old_name} 与现役总舵同一 tab，不关闭")
            return None, None, "skipped"
        if pane_entry.get("focused") is not False:
            self._write_handoff(reclaim="skipped:focused")
            self.log(f"残留回收：旧 helm {old_name} pane {pane_id} 聚焦或聚焦无法判定，"
                     "未关闭")
            return None, None, "skipped"
        tabs = self._tabs_by_id()
        if tabs is None:
            self._write_handoff(reclaim="unresolved:tab-list")
            self.log(f"残留回收：tab list 不可用，未关闭旧 helm {old_name}")
            return None, None, "unresolved"
        tab = tabs.get(tab_id)
        if tab is None:
            self._write_handoff(reclaim="unresolved:tab-missing")
            self.log(f"残留回收：tab {tab_id} 不在 tab list 中（无法确认白名单），"
                     f"未关闭旧 helm {old_name}")
            return None, None, "unresolved"
        label = str(tab.get("label") or "")
        if label.startswith(RECLAIM_WHITELIST_PREFIXES):
            self._write_handoff(reclaim="skipped:whitelist")
            self.log(f"残留回收：旧 helm {old_name} 所在 tab {tab_id}（{label}）"
                     "属白名单，未关闭")
            return None, None, "skipped"
        if tab.get("focused") is True:
            self._write_handoff(reclaim="skipped:focused")
            self.log(f"残留回收：旧 helm {old_name} 所在 tab {tab_id} 当前聚焦，"
                     "未关闭")
            return None, None, "skipped"
        return tab_id, pane_entry, None

    def _reclaim_close(self, ctx: dict, tab_id: str) -> str:
        old_name, pane_id, panes = ctx["old_name"], ctx["pane_id"], ctx["panes"]
        code, output, error = self.dispatch(
            self.root, ["pane", "close", "--pane", pane_id,
                "--caller", "guard"]
        )
        if code != 0:
            detail = (error or output).strip().splitlines()
            reason = detail[0] if detail else f"退出码 {code}"
            self._write_handoff(reclaim="skipped:close-failed")
            self.log(f"残留回收：旧 helm {old_name} pane {pane_id} 关闭失败"
                     f"（{reason}），已入清理队列重试")
            self._cleanup_enqueue("pane", pane_id, reason, allow_helm=True)
            return "skipped"
        self._cleanup_remove("pane", pane_id)
        remaining = [
            pane for pane in panes
            if isinstance(pane, dict)
            and str(pane.get("tab_id") or "") == tab_id
            and str(pane.get("pane_id") or "") != pane_id
        ]
        note = f"pane {pane_id} 已关闭"
        if remaining:
            note += f"；旧 tab {tab_id} 仍有 {len(remaining)} 个 pane，未关闭"
        else:
            tcode, tout, terr = self.dispatch(
                self.root, ["tab", "close", "--tab", tab_id,
                    "--caller", "guard"]
            )
            if tcode == 0:
                note += f"；旧 tab {tab_id} 已关闭"
                self._cleanup_remove("tab", tab_id)
            else:
                detail = (terr or tout).strip().splitlines()
                reason = detail[0] if detail else f"退出码 {tcode}"
                note += f"；旧 tab {tab_id} 关闭失败（{reason}），已入清理队列重试"
                self.log(f"残留回收：旧 tab {tab_id} 关闭失败，已入清理队列重试")
                self._cleanup_enqueue("tab", tab_id, reason, allow_helm=True)
        self._write_handoff(reclaim="done")
        self.log(f"残留回收：旧 helm {old_name}（{note}）")
        return "done"

    def _reclaim_residual_old_helm(
        self, fields: dict[str, str], agents: list[dict]
    ) -> str:
        """phase=done 后回收残留旧 helm（FB-045）：每份 handoff 只尝试/记录一次。

        仅当旧 helm agent_status ∈ {idle, done}、pane 存在且非现役 pane、tab 非现役
        tab、pane/tab 非聚焦、tab 非白名单时才经 `dispatch pane close` 关闭，tab
        无剩余 pane 再关 tab；其余情况只记日志。结果写入 handoff `reclaim=` 标记，
        guard 重启后不重复动作；不循环、不阻断主流程。
        """
        ctx, early = self._reclaim_context(fields, agents)
        if early is not None:
            return early
        tab_id, _pane_entry, early = self._reclaim_tab_target(ctx, fields, agents)
        if early is not None:
            return early
        return self._reclaim_close(ctx, tab_id)

    def _track_helm_missing(self, agents: list[dict], handoff_phase: str,
                            guard_cfg: dict) -> bool:
        """2.2.34/13：总舵缺失收敛——连续 N 轮找不到总舵 agent 时请求退出。

        在场判定复用交接同口径反查（2.2.34/14）：名字精确匹配 → dispatch
        registry role=helm 且 pane 在 agent list；名字漂移但 registry 能解析时
        不算缺失。任一轮找到即清零；`guard.handoff` phase=warn/started（换舵
        窗口）不累计、不退出；phase 缺失/done 正常累计。返回 True 表示本轮达到
        上限，run_forever 收到 guardExit 后正常返回（rc=0，guard.lock 由 main
        的 finally 释放，不留死锁）。
        """
        if "helmMissingRoundsInvalid" in guard_cfg:
            raw = json.dumps(guard_cfg.get("helmMissingRoundsInvalid"),
                             ensure_ascii=False)
            if raw not in self.helm_missing_invalid_logged:
                self.helm_missing_invalid_logged.add(raw)
                self.log(f"helmMissingRounds 非法值 {raw}，"
                         f"fail-safe 到 {DEFAULT_HELM_MISSING_ROUNDS}")
        if guard_core.is_handoff_window(handoff_phase):
            self.helm_missing_rounds = 0
            return False
        # 在场判定复用交接同口径反查（名字 → registry role=helm pane），名字漂移
        # 但 registry 能解析到实际 pane 时不算缺失；静默调用避免重复日志。
        if self._resolve_helm_pane(agents, log=False) is not None:
            self.helm_missing_rounds = 0
            return False
        self.helm_missing_rounds += 1
        limit = guard_cfg["helmMissingRounds"]
        if self.helm_missing_rounds < limit:
            self.log(f"未找到总舵 agent {self.helm}"
                     f"（{self.helm_missing_rounds}/{limit} 轮）")
            return False
        self.log(f"连续 {limit} 轮未找到总舵，值守退出（agent {self.helm}）")
        return True

    def _resolve_failed_handoff(
            self, fields: dict[str, str],
            agents: list[dict]) -> tuple[dict[str, str], int, bool, dict | None]:
        """failed 交接裁决（FB-104）：自愈 → 有界重试 → 停手等人工。

        返回 (fields, retry_next, failed_retry, early)；early 非空表示本轮直接返回。
        """
        if str(fields.get("reset") or "").strip().lower() in ("1", "true", "yes"):
            return fields, 0, False, self._reset_failed_handoff(fields)
        if self._recover_failed_handoff(fields, agents):
            return self._read_handoff(), 0, False, None
        if self._recover_failed_handoff_via_registry(fields, agents):
            return self._read_handoff(), 0, False, None
        retry = _int_or_zero(fields.get("retry"))
        # 只对「首报等待」失败自动重试——创建/关闭阶段失败重试会重复建资源
        # 或反复关同一个 pane（既有防循环口径保持不变）。
        retryable = str(fields.get("error", "")).startswith("首报等待")
        if not retryable or retry >= HANDOFF_MAX_RETRIES:
            if not self.handoff_failed_noted:
                self.handoff_failed_noted = True
                if retryable:
                    self.log(
                        f"上次交接失败（{fields.get('error', '')}）已达自动重试"
                        f"上限 {HANDOFF_MAX_RETRIES}，不再自动重试，等待人工处置"
                    )
                else:
                    self.log(
                        f"上次交接失败（{fields.get('error', '')}），"
                        "不再自动重试，等待人工处置"
                    )
            return fields, 0, False, {"action": "none"}
        # P2-2：失败继任仍在册时不新建继任（避免孤儿/双活总舵），保留现场
        # 等人工；仅当其已消失（agent 不在册）才允许新建。
        successor = str(fields.get("new") or "").strip()
        if successor and self._find_agent(agents, successor) is not None:
            if not self.handoff_failed_noted:
                self.handoff_failed_noted = True
                self.log(
                    f"上次交接失败（{fields.get('error', '')}）后失败继任 "
                    f"{successor} 仍在册，保留其 pane/tab 现场不自动重试"
                    "（避免孤儿/双活），等待人工处置"
                )
            return fields, 0, False, {"action": "none"}
        retry_next = retry + 1
        self.handoff_attempted = False
        self.handoff_wait_rounds = 0
        self.handoff_close_rounds = 0
        self.handoff_wait_note = ""
        self.handoff_idle_rounds = 0
        self.handoff_idle_notified = False
        self.handoff_failed_noted = False
        return fields, retry_next, True, None

    def _check_handoff(self, agents: list[dict]) -> dict:
        fields = self._read_handoff()
        phase = fields.get("phase")
        retry_next = 0
        failed_retry = False
        if phase == "started":
            return self._continue_handoff(fields, agents)
        if phase == "done" and fields.get("result") == "failed":
            fields, retry_next, failed_retry, early = self._resolve_failed_handoff(
                fields, agents)
            if early is not None:
                return early
            phase = fields.get("phase")
        if phase == "done" and not failed_retry:
            # done 不得永久短路：交接完成后继续监控继任总舵（handoff new）。
            successor = fields.get("new", "")
            if successor and successor != self.helm:
                self.log(f"交接已完成，改监控继任总舵 {successor}")
                self.helm = successor
            # FB-045：交接完成后回收残留旧 helm（一次有界，失败不阻断）。
            try:
                self._reclaim_residual_old_helm(fields, agents)
            except Exception as exc:  # noqa: BLE001 - 回收失败不阻断值守
                self.log(f"残留回收异常：{type(exc).__name__}: {exc}（不阻断值守）")

        ctx = self._ctx_for_helm(agents)
        if ctx is None:
            return {"action": "none"}
        ctx_k, pane, helm_name = ctx
        if helm_name != self.helm:
            self.helm = helm_name
        ratio = ctx_k / 1000.0
        cfg = load_config(self.root)["helm"]
        if ratio >= cfg["ctxHandoff"]:
            return self._start_handoff(agents, ctx_k, pane, retry=retry_next)
        if ratio >= cfg["ctxWarn"]:
            # T114：warn 不再一次性——每 +5%（50k）或 30 分钟重提醒一次；60%
            # 交接判断在此分支之前，phase=warn 不阻断交接。
            now_epoch = self.clock()
            last_warn_ctx = _float_or_none(fields.get("warnCtx"))
            last_warn_at = _float_or_none(fields.get("warnAtEpoch"))
            remind = (phase not in ("warn", "done") or last_warn_ctx is None
                      or last_warn_at is None
                      or ctx_k - last_warn_ctx >= CTX_WARN_REMIND_STEP_K
                      or now_epoch - last_warn_at >= CTX_WARN_REMIND_SECONDS)
            if not remind:
                # 仍在预警线以上：只刷新 warn 时间戳，保持告警新鲜，不重复通知。
                self._refresh_ctx_alert(pane, kinds={"warn"})
                return {"action": "none"}
            reason = f"ctx {ctx_k:g}k/1M ≥ {cfg['ctxWarn']:.0%} 预警阈值"
            if phase == "done":
                # T114 round-2：交接完成后只更新 warn 独立字段，绝不把
                # phase=done/result/doneAt 改回 warn（否则继任 30 分钟观察窗提前终止）。
                self._write_handoff(warnCtx=f"{ctx_k:g}",
                                    warnAtEpoch=f"{now_epoch:.0f}")
            else:
                helm_agent = self._find_agent(agents, self.helm)
                old_tab = str(helm_agent.get("tab_id") or "") if helm_agent else ""
                self._write_handoff(
                    phase="warn", old=self.helm, oldPane=pane, oldTab=old_tab,
                    time=utc_now(), reason=reason, tabCheck="", reclaim="",
                    warnCtx=f"{ctx_k:g}", warnAtEpoch=f"{now_epoch:.0f}",
                )
            gap_k = max(0.0, cfg["ctxHandoff"] * 1000.0 - ctx_k)
            body = (f"总舵 {self.helm} ctx 已达 {ctx_k:g}k/1M（{ratio:.0%}），"
                    f"距 {cfg['ctxHandoff']:.0%} 交接线还差 {gap_k:g}k"
                    f"（{max(0.0, cfg['ctxHandoff'] - ratio):.0%}），该准备交接。")
            self._notify_logged("guard 交接预警", body, "交接预警")
            self._update_ctx_alert(
                pane, kind="warn", line=f"guard 交接预警：{body}", name=self.helm)
            self.log(f"交接预警：{self.helm} ctx {ctx_k:g}k/1M")
            return {"action": "warn", "reason": reason}
        return {"action": "none"}

    def _retro_due(self, running: list[dict], handoff: dict) -> str:
        """返回周复盘提醒文案；不满足（未到期/有在跑/交接中/同日已提醒）返回空串。"""
        if running or handoff.get("action") in ("started", "wait"):
            return ""
        config = load_config(self.root)
        retro = config["retro"]
        if not retro["enabled"]:
            return ""
        portfolio_rel = str(config["portfolioDir"])
        portfolio = self.root / portfolio_rel
        open_count = parse_feedback_open(portfolio / "feedback.md", self.log)
        if not open_count:
            return ""
        today = datetime.fromtimestamp(self.clock()).date()
        latest = latest_retro_date(portfolio)
        if latest is not None and (today - latest).days <= retro["periodDays"]:
            return ""
        marker = self.crew_dir / RETRO_MARKER_NAME
        try:
            last = marker.read_text(encoding="utf-8").strip()
        except OSError:
            last = ""
        except ValueError as exc:
            self.log(f"retro.wake 读取失败，跳过复盘提醒：{exc}")
            return ""
        if last == today.isoformat():
            return ""
        latest_text = latest.strftime("%Y%m%d") if latest else "无"
        report = f"{portfolio_rel}/retro-{today.strftime('%Y%m%d')}.md"
        return (f"周复盘到期：feedback 待复盘 {open_count} 条，最近复盘 {latest_text}；"
                f"请按 helm 模板「复盘」执行，报告 {report}。")

    def _mark_retro_wake(self) -> None:
        today = datetime.fromtimestamp(self.clock()).date()
        try:
            atomic_write_text(
                self.crew_dir / RETRO_MARKER_NAME, today.isoformat() + "\n")
        except OSError as exc:
            self.log(f"retro.wake 写入失败：{exc}")

    def _roots(self) -> set[Path]:
        if self.project_roots is not None:
            return {Path(root).expanduser().resolve() for root in self.project_roots}
        if self.roots_cache is None:
            self.roots_cache = {self.root.resolve()} | git_worktree_roots(self.root)
        return self.roots_cache

    def _in_project(self, agent: dict) -> bool:
        """只统计本仓 / linked worktree 的 agent；cwd 缺失或不可解析时沿用旧口径包含。"""
        cwd = agent.get("cwd")
        if not isinstance(cwd, str) or not cwd.strip():
            return True
        try:
            path = Path(cwd).expanduser().resolve()
        except (OSError, RuntimeError):
            return True
        return any(path == root or root in path.parents for root in self._roots())

    def _in_scope(self, agent: dict, registry: dict) -> bool:
        """T130/FB-088：本仓 cwd 或本 dispatch 注册表托管的工位都算本仓工位。

        dispatch 可把工位启在外部仓的 worktree（如技能源切片树）；只看 cwd 会把
        这类 working 工位过滤掉，导致 guard 误报「无在跑 worker」。按 pane/名字
        命中 `dispatch-agents.json`（role=helm 除外）即纳入，来源精确、不误收邻居。
        """
        if self._in_project(agent):
            return True
        if not isinstance(registry, dict) or not registry:
            return False
        pane = self._agent_pane(agent)
        name = str(agent.get("name") or "").strip()
        for key, info in registry.items():
            if not isinstance(info, dict):
                continue
            if str(info.get("role") or "").strip().lower() == "helm":
                continue
            if pane and self._registry_pane(info) == pane:
                return True
            if name and (str(key) == name
                         or str(info.get("agent") or "") == name):
                return True
        return False

    def _claude_runs(self) -> list[dict]:
        """读 `<crew-dir>/runs/*.json` 的存活注册（FB-040）。

        `crew-claude.py run` 用普通子进程跑 claude，不在 herdr 注册；这里按 os.kill
        判活计入在跑 worker。死 pid 顺手删除；坏 JSON / 缺 pid 忽略并记一行日志；
        超出 pid_t 范围的 pid 视为无效并删除（不因 OverflowError 中断整轮）。
        存活注册再做进程身份/年龄核验（互检建议-2）：cmdline 可读且不含 crew-claude
        （含空串，如僵尸进程）视为 pid 复用，删除注册并按死处理；cmdline 不可读时
        started_at 超龄（>24h）忽略但保留取证，started_at 缺失/不可解析按存活计入
        （fail-safe，宁可误等不误叫醒）。
        """
        runs_dir = self.crew_dir / "runs"
        try:
            paths = sorted(runs_dir.glob("*.json"))
        except OSError:
            return []
        alive: list[dict] = []
        for path in paths:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                self.log(f"claude 运行注册读取失败，忽略：{path.name}"
                         f"（{type(exc).__name__}: {exc}）")
                continue
            pid = data.get("pid") if isinstance(data, dict) else None
            if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
                self.log(f"claude 运行注册缺少有效 pid，忽略：{path.name}")
                continue
            if pid > PID_MAX_VALID:
                self.log(f"claude 运行注册 pid={pid} 为无效/超范围 pid，"
                         f"忽略并删除：{path.name}")
                try:
                    path.unlink()
                except OSError as exc:
                    self.log(f"claude 运行注册删除失败：{path.name}（{exc}）")
                continue
            if not pid_alive(pid):
                self.log(f"claude 运行注册 pid={pid} 已死，忽略：{path.name}")
                try:
                    path.unlink()
                except OSError as exc:
                    self.log(f"claude 运行注册删除失败：{path.name}（{exc}）")
                continue
            try:
                cmdline: str | None = proc_cmdline(pid)
            except OSError:
                cmdline = None
            if cmdline is not None and CLAUDE_PROCESS_MARKER not in cmdline:
                self.log(
                    f"claude 运行注册 pid={pid} 的进程 cmdline 不含 "
                    f"{CLAUDE_PROCESS_MARKER}（pid 复用/非 crew-claude 进程），"
                    f"按死处理并删除：{path.name}")
                try:
                    path.unlink()
                except OSError as exc:
                    self.log(f"claude 运行注册删除失败：{path.name}（{exc}）")
                continue
            if cmdline is None:
                age = registry_age_seconds(
                    str(data.get("started_at") or ""), self.clock())
                if age is not None and age > CLAUDE_RUN_MAX_AGE_SECONDS:
                    self.log(
                        f"claude 运行注册 pid={pid} 超龄（{age / 3600:.1f}h）且无法"
                        f"核验进程，忽略：{path.name}")
                    continue
                if age is None:
                    self.log(
                        f"claude 运行注册 pid={pid} 无法读取 cmdline 且缺 started_at"
                        f"（或不可解析），按存活计入（fail-safe）：{path.name}")
            alive.append({
                "pid": pid,
                "role": str(data.get("role") or ""),
                "started_at": str(data.get("started_at") or ""),
                "out_dir": str(data.get("out_dir") or ""),
            })
        return alive

    def _active_workers(self, registry: dict, agents: list[dict]) -> dict | None:
        """T130：三源在跑快照（working / 后台 shell / 未消费回执+在途任务）。

        与 `crew-workers.py` 共用 `crew_workers.evaluate` 唯一实现；取数失败返回
        None（不额外阻断既有叫醒路径，异常记日志）。
        """
        try:
            return crew_workers.evaluate(
                registry=registry,
                agents=agents,
                receipts=self._inbox_receipts(),
                read_ids=self._read_cursor_ids(),
                queue_counts=crew_workers.read_queue_counts(self.crew_dir),
                process_info=self.process_info,
            )
        except Exception as exc:  # noqa: BLE001 - 判定异常不阻断值守
            self.log(f"在跑工位判定异常：{type(exc).__name__}: {exc}")
            return None

    def _scan_worker_ctx(self, workers: list[dict], now: float) -> list[dict]:
        """T69②/T169：逐 worker/firstmate 扫 ctx；失败可见不静默。

        helm 按 dispatch registry role 排除（交接机制另走 `_ctx_for_helm`）。
        firstmate 纳入扫描（T169/FB-106）：阈值读 helm.ctxWarn/ctxHandoff
        （默认 0.40/0.60，`>=` 语义、等值先判 handoff），>预警线写独立
        kind=firstmate_ctx 告警（不混用 helm 的 warn）；降到阈值下由
        `_record_ctx_success` 清除。worker 保持 >40% 收进 reason 的既有口径。
        发布门修复（2026-11-14 guard.log 17:19 事故）：helm 工位名带代号漂移
        （如 crew-orchestrator-helm-10 ≠ 配置名）时 workers 名单按配置名排除
        失效——这里统一以 registry 最新 role 记录为准，漂移名同样命中
        role=helm 排除，不止比配置名。探针 agent 不扫（无编排意义）。
        pane 缺失或 ctx 解析不出：不误报，但**必须可见**（4c②）——按 agent
        去重记一行日志；读取失败沿用统一告警语义（连续 3 轮 / 近 10 轮 ≥3 次 /
        最后已知 ctx ≥ 对应角色预警线），30 分钟去重、guard.ctxalert 留痕、
        恢复后复位。返回 [{name, pane, ratio, role[, action]}]。
        """
        try:
            registry = self._dispatch_registry()
        except Exception:  # noqa: BLE001 - registry 不可读不阻断扫描
            registry = {}
        alerts: list[dict] = []
        unresolved: dict[str, list[str]] = {"worker": [], "firstmate": []}
        fm_warn = fm_handoff = None
        try:
            pre_edit_warn = float(
                load_config(self.root)["guard"]["preEditCtxWarn"])
        except Exception:  # noqa: BLE001 - 配置不可读按默认线
            pre_edit_warn = DEFAULT_PRE_EDIT_CTX_WARN
        for agent in workers:
            if is_probe_agent(agent):
                continue
            name = self._blocked_label(agent)
            info = registry.get(name) if isinstance(registry, dict) else None
            role = (str(info.get("role")) if isinstance(info, dict)
                    else "").strip().lower()
            if role == "helm":
                continue
            is_firstmate = role == "firstmate"
            if is_firstmate and fm_warn is None:
                cfg_helm = load_config(self.root)["helm"]
                fm_warn = float(cfg_helm["ctxWarn"])
                fm_handoff = float(cfg_helm["ctxHandoff"])
            threshold = fm_warn if is_firstmate else pre_edit_warn
            role_key = "firstmate" if is_firstmate else "worker"
            pane = self._agent_pane(agent)
            if not pane:
                unresolved[role_key].append(f"{name}（缺 pane_id）")
                continue
            ctx_k, reason = self._read_ctx_retry(
                pane, cwd=self._agent_cwd(agent),
                session=self._agent_session(agent))
            if ctx_k is None:
                unresolved[role_key].append(f"{name}（pane {pane}）")
                self._track_ctx_read(pane, reason,
                                     threshold=threshold, name=name)
                continue
            self._record_ctx_success(
                pane, ctx_k, threshold=threshold,
                kinds={"firstmate_ctx"} if is_firstmate else None)
            self.ctx_unresolved_logged.discard(name)
            ratio = ctx_k / 1000.0
            if is_firstmate:
                alert = self._firstmate_ctx_alert(
                    name, pane, ratio, fm_warn, fm_handoff)
                if alert:
                    alerts.append(alert)
            else:
                alert = self._pre_edit_ctx_alert(
                    name, pane, ratio, pre_edit_warn)
                if alert:
                    alerts.append(alert)
        self._report_ctx_unresolved(unresolved)
        return alerts

    def _pre_edit_ctx_alert(self, name: str, pane: str, ratio: float,
                            threshold: float) -> dict | None:
        """T192：worker 开工前 ctx 达线时告警一次（按 pane 去重，降到线下复位）。

        判定口径：daemon 读不到 worker 工具调用记录，按 ctx 口径近似「开工前」，
        在告警正文注明；ctx ≥ 阈值即写 ctxalert 并交给 helm 通知。
        """
        if ratio < threshold:
            self.pre_edit_ctx_alerted.discard(pane)
            return None
        if pane in self.pre_edit_ctx_alerted:
            return None
        self.pre_edit_ctx_alerted.add(pane)
        line = (f"guard worker ctx 告警：{name}（pane {pane}）"
                f"ctx {ratio:.0%} ≥ 开工前预警线 {threshold:.0%}"
                "（按 ctx 口径）")
        self._update_ctx_alert(pane, kind="warn", line=line, name=name)
        return {"name": name, "pane": pane, "ratio": ratio,
                "role": "worker", "action": "pre_edit_warn"}

    def _firstmate_ctx_alert(self, name: str, pane: str, ratio: float,
                             warn: float, handoff: float) -> dict | None:
        """T169：firstmate 超线写独立 ctxalert 并返回 reason 条目；未超线 None。"""
        if ratio >= handoff:
            action = "handoff"
            line = (f"guard firstmate ctx 告警：{name} ctx {ratio:.0%}"
                    f"（≥交接线 {handoff:.0%}）：停止接新切片，"
                    "完成当前切片后交接/换副舵")
        elif ratio >= warn:
            action = "warn"
            line = (f"guard firstmate ctx 告警：{name} ctx {ratio:.0%}"
                    f"（≥预警线 {warn:.0%}）：停止接新切片，"
                    "准备 compact 或交接")
        else:
            return None
        self._update_ctx_alert(pane, kind="firstmate_ctx", line=line, name=name)
        return {"name": name, "pane": pane, "ratio": ratio,
                "role": "firstmate", "action": action}

    def _report_ctx_unresolved(self, unresolved: dict[str, list[str]]) -> None:
        """ctx 解析失败按角色去重记日志（不误报，但必须可见，恢复后复位）。"""
        for role_key, items in unresolved.items():
            fresh = [item for item in items
                     if item.split("（")[0] not in self.ctx_unresolved_logged]
            if not fresh:
                continue
            for item in fresh:
                self.ctx_unresolved_logged.add(item.split("（")[0])
            self.log(f"{role_key} ctx 解析失败（不误报、本轮不可见，恢复后复位）："
                     + "；".join(sorted(fresh)))

    def _working_keys(self, running: list[dict], claude_runs: list[dict]) -> set[str]:
        """FB-057①：working 名单集合（herdr `_blocked_key` + claude runs pid）。

        探针 agent（is_probe_agent）不进集合——S0 A1 并入修法：cwd 在本仓的
        探针结束时不得触发快速叫醒（FB-002 刷屏教训）。
        """
        keys: set[str] = set()
        for agent in running:
            if is_probe_agent(agent):
                continue
            key = self._blocked_key(agent)
            if key:
                keys.add(key)
        for run in claude_runs:
            pid = run.get("pid")
            if pid:
                # 4c⑤：带 role——总舵看到「刚完成待核收」能对应到工位。
                role = str(run.get("role") or "").strip() or "?"
                keys.add(f"claude:{role}:{pid}")
        return keys

    def _excluded(self, agent: dict) -> bool:
        name = str(agent.get("name") or "")
        return name == self.helm or name.startswith("Captain")

    @staticmethod
    def _blocked_key(agent: dict) -> str:
        """blocked 年龄身份：name，缺省 pane_id；两者皆空返回空串（不计数）。"""
        name = str(agent.get("name") or "").strip()
        if name:
            return name
        return str(agent.get("pane_id") or agent.get("pane") or "").strip()

    @staticmethod
    def _blocked_label(agent: dict) -> str:
        return Guard._blocked_key(agent) or "?"

    def _track_blocked(self, now: float, blocked: list[dict]) -> dict[str, float]:
        """更新 blocked 年龄表；agent 不再 blocked 或消失时清除（含上次叫醒时间）。"""
        active: dict[str, float] = {}
        for agent in blocked:
            key = self._blocked_key(agent)
            if key:
                active[key] = self.blocked_since.get(key, now)
        for key in list(self.blocked_since):
            if key not in active:
                del self.blocked_since[key]
                self.blocked_last_wake.pop(key, None)
        self.blocked_since.update(active)
        return active

    def _blocked_minutes(self, now: float, agent: dict,
                         since_map: dict[str, float]) -> int:
        key = self._blocked_key(agent)
        since = since_map.get(key, now) if key else now
        return max(0, int((now - since) // 60))

    def _blocked_ages(self, now: float, blocked: list[dict],
                      since_map: dict[str, float]) -> dict[str, int]:
        return {self._blocked_label(agent): self._blocked_minutes(now, agent, since_map)
                for agent in blocked}

    def _blocked_due(self, now: float, blocked: list[dict],
                     repeat_seconds: int) -> tuple[list[dict], bool]:
        """返回（到期叫醒的 agent，是否含重复叫醒）；重复叫醒不受全局冷却压制。"""
        due: list[dict] = []
        repeat_due = False
        for agent in blocked:
            key = self._blocked_key(agent)
            last = self.blocked_last_wake.get(key) if key else None
            if last is None:
                due.append(agent)
            elif now - last >= repeat_seconds:
                due.append(agent)
                repeat_due = True
        return due, repeat_due

    def _approval_log(self, message: str) -> None:
        """检测原因按消息去重，避免每轮为同一 agent 重复写 guard.log。"""
        if message in self.approval_logged:
            return
        self.approval_logged.add(message)
        self.log(message)

    def _detect_stuck(self, agents: list[dict], now: float) -> list[dict]:
        """检测未闭合 permission-ask（awaiting_approval）；失败 fail-soft 返回空。"""
        try:
            if self.stuck_detect is not None:
                items = self.stuck_detect(agents, now)
            elif pending_approvals is None:
                self._approval_log(
                    "审批等待检测器不可用（crew_approvals.py 缺失），跳过检测")
                return []
            else:
                items = pending_approvals(agents, now, log=self._approval_log)
        except Exception as exc:  # noqa: BLE001 - 检测失败不得中断值守
            self.log(f"审批等待检测失败：{type(exc).__name__}: {exc}")
            return []
        return [item for item in items or [] if isinstance(item, dict)]

    @staticmethod
    def _approval_key(entry: dict) -> str:
        agent = str(entry.get("agent") or entry.get("pane") or "?").strip()
        call_id = str(entry.get("call_id") or "?").strip()
        return f"{agent}|{call_id}"

    @staticmethod
    def _approval_label(entry: dict) -> str:
        return str(entry.get("agent") or entry.get("pane") or "?").strip() or "?"

    @staticmethod
    def _approval_age(entry: dict) -> int:
        try:
            return max(0, int(entry.get("age_seconds") or 0))
        except (TypeError, ValueError):
            return 0

    def _track_approvals(self, approvals: list[dict],
                         extra_active: set[str] | None = None) -> None:
        """ask 消失即清除年龄/去重状态（只保留本轮仍存在的 agent+callId）。

        extra_active：被抑制的残留项键（4c①）——并入存活集参与清理，使
        residual_logged 在 ask 消失（settle 补写）后复位、复现为新事件。
        """
        active = {self._approval_key(item) for item in approvals}
        if extra_active:
            active |= extra_active
        for key in list(self.approval_last_wake):
            if key not in active:
                del self.approval_last_wake[key]
        for key in list(self.approval_max_logged):
            if key not in active:
                self.approval_max_logged.discard(key)
        for key in list(self.residual_logged):
            if key not in active:
                self.residual_logged.discard(key)

    @staticmethod
    def _agent_status_index(agents: list[dict]) -> tuple[dict[str, str], dict[str, str]]:
        """herdr agent 状态索引（name / pane_id → 归一化 status）。"""
        by_name: dict[str, str] = {}
        by_pane: dict[str, str] = {}
        for agent in agents or []:
            if not isinstance(agent, dict):
                continue
            status = str(agent.get("agent_status") or "").strip().lower()
            if not status:
                continue
            name = str(agent.get("name") or "").strip()
            if name:
                by_name[name] = status
            pane = str(agent.get("pane_id") or agent.get("pane") or "").strip()
            if pane:
                by_pane[pane] = status
        return by_name, by_pane

    def _suppress_finished_stuck(
        self, agents: list[dict], stuck: list[dict],
    ) -> tuple[list[dict], list[tuple[dict, str]]]:
        """FB-054 ①：agent idle/done 即视为审批结束，从卡住集合移除。

        只作用于 guard 叫醒判定层（S0 B1）：crew_approvals.pending_approvals
        公共返回不动（crew-msg/dispatch 注入前安全检查依赖它）；helm 走
        `_helm_has_pending_ask` 独立路径，不受影响。agent↔entry 匹配失配时
        fail-open 照常保留叫醒（S7，宁可误报不漏报）。
        """
        if not stuck:
            return stuck, []
        by_name, by_pane = self._agent_status_index(agents)
        kept: list[dict] = []
        suppressed: list[tuple[dict, str]] = []
        for entry in stuck:
            name = str(entry.get("agent") or "").strip()
            pane = str(entry.get("pane") or "").strip()
            status = by_name.get(name) if name else None
            if status is None and pane:
                status = by_pane.get(pane)
            if status is None:
                kept.append(entry)
            elif status in ("idle", "done"):
                suppressed.append((entry, status))
            else:
                kept.append(entry)
        return kept, suppressed

    def _log_residual_approvals(self, suppressed: list[tuple[dict, str]]) -> None:
        """S6（4c① keyed 去重）：超龄（>APPROVAL_RESIDUAL_MINUTES）被抑制项记残留日志。

        按 agent|callId keyed 去重（消息含时变年龄，按文本去重永不命中——
        subA 实证 4 轮 4 条）；键随 _track_approvals 的 ask 存活集清理。
        """
        for entry, status in suppressed:
            age = self._approval_age(entry)
            if age < APPROVAL_RESIDUAL_MINUTES * 60:
                continue
            key = (f"{self._approval_label(entry)}|{entry.get('call_id') or '?'}")
            if key in self.residual_logged:
                continue
            self.residual_logged.add(key)
            self.log(
                f"审批残留（已抑制叫醒，agent {status}）："
                f"{self._approval_label(entry)} callId {entry.get('call_id') or '?'}，"
                f"ask 开口 {age // 60} 分钟无 settle——疑日志未写 settle/滚出窗口，"
                "审批数据链缺陷待排查（FB-054）；同键不重复记录")

    def _note_abnormal_call_ids(self, stuck: list[dict]) -> None:
        """B2：callId 非 call_数字 形态只标注不抑制（叫醒判定照常）。"""
        for entry in stuck:
            call_id = str(entry.get("call_id") or "").strip()
            if call_id and not CALL_ID_NORMAL_RE.match(call_id):
                self._approval_log(
                    f"callId 形态异常（{call_id}，非 call_N）："
                    f"{self._approval_label(entry)}——疑审批数据链缺陷，"
                    "叫醒判定照常（FB-054 S0 B2）")

    @staticmethod
    def _call_id_note(entry: dict) -> str:
        call_id = str(entry.get("call_id") or "").strip()
        if call_id and not CALL_ID_NORMAL_RE.match(call_id):
            return f"；callId 形态异常（{call_id}），疑数据链缺陷"
        return ""

    def _approval_due(
        self,
        now: float,
        approvals: list[dict],
        guard_cfg: dict,
    ) -> tuple[list[dict], bool]:
        """返回（到期叫醒项，是否含重复叫醒）；≥max 停止重复并记日志。"""
        wait = guard_cfg["approvalWaitMinutes"] * 60
        repeat = guard_cfg["approvalRepeatMinutes"] * 60
        max_age = guard_cfg["approvalMaxAgeMinutes"] * 60
        due: list[dict] = []
        repeat_due = False
        for entry in approvals:
            age = self._approval_age(entry)
            if age < wait:
                continue
            key = self._approval_key(entry)
            last = self.approval_last_wake.get(key)
            if age >= max_age and last is not None:
                if key not in self.approval_max_logged:
                    self.approval_max_logged.add(key)
                    self.log(
                        f"审批等待超过上限（{guard_cfg['approvalMaxAgeMinutes']} 分钟），"
                        f"停止重复叫醒：{key}（age={age // 60} 分钟）")
                continue
            if last is None:
                due.append(entry)
            elif now - last >= repeat:
                due.append(entry)
                repeat_due = True
        return due, repeat_due

    @staticmethod
    def _stuck_payload(approvals: list[dict]) -> list[dict]:
        payload: list[dict] = []
        for entry in approvals:
            age = Guard._approval_age(entry)
            payload.append({
                "agent": str(entry.get("agent") or ""),
                "pane": str(entry.get("pane") or ""),
                "callId": str(entry.get("call_id") or ""),
                "tool": str(entry.get("tool") or ""),
                "ageSeconds": age,
                "ageMinutes": age // 60,
                "commandPreview": str(entry.get("command_preview") or ""),
            })
        return payload

    def _helm_has_pending_ask(self, helm_agent: dict, now: float) -> bool:
        return bool(self._detect_stuck([helm_agent], now))

    def _periodic_write(self, now: float) -> None:
        if self.last_write_at is not None and now - self.last_write_at < WRITE_INTERVAL_SECONDS:
            return
        self.last_write_at = now
        try:
            code, output = self.run_status(self.root, "--write")
        except Exception as exc:  # noqa: BLE001 - 值守不能因刷新失败崩溃
            self.log(f"plan-status --write 失败：{type(exc).__name__}: {exc}")
            return
        if code != 0:
            self.log(f"plan-status --write 退出码 {code}：{output}")
        elif "建议交接时 --rotate" in output:
            self.log(f"plan-status --write 体量告警：{output}")

    def _sync_handoff_registry(self) -> None:
        """T204-C：done 后 registry 前进而 handoff 仍旧 → guard 单写者自愈。

        只在 phase=done/result=ok 时生效；连续 ≥2 轮观察到 registry 唯一最新
        helm 与 handoff.new 不一致，才把 handoff 改写为 registry 权威，避免
        瞬时竞态。dispatch.start 仍只写 registry，handoff 由本方法下一轮同步，
        保持 handoff 单写者。
        """
        try:
            state = self._read_handoff()
        except Exception:  # noqa: BLE001 - 自愈失败不影响值守
            return
        if state.get("phase") != "done" or state.get("result") != "ok":
            self.handoff_stale_rounds = 0
            return
        try:
            registry = self._dispatch_registry()
        except Exception:  # noqa: BLE001
            return
        from crew_identity import pick_registry_helm
        registry_helm, _note = pick_registry_helm(registry)
        if registry_helm is None:
            self.handoff_stale_rounds = 0
            return
        handoff_new = str(state.get("new") or "").strip()
        if registry_helm.name == handoff_new:
            self.handoff_stale_rounds = 0
            return
        self.handoff_stale_rounds += 1
        if self.handoff_stale_rounds < 2:
            self.log(
                f"handoff stale 观察：registry={registry_helm.name} "
                f"与 handoff.new={handoff_new or '(空)'} 不一致"
                f"（连续 {self.handoff_stale_rounds} 轮，暂不改写）")
            return
        # P1-1：newTab 必须显式写空（不能沿用旧 helm 的 tab），唯一匹配时再填；
        # newPane 缺失时同样留空，由读侧回退 agent/pane list。
        updates: dict[str, object] = {
            "new": registry_helm.name,
            "time": utc_now(),
            "newPane": str(registry_helm.info.get("pane") or "").strip(),
            "newTab": "",
        }
        try:
            matches = [a for a in self.list_agents()
                       if str(a.get("name") or "") == registry_helm.name]
            if len(matches) == 1:
                tab_id = str(matches[0].get("tab_id") or "").strip()
                if tab_id:
                    updates["newTab"] = tab_id
                agent_pane = str(matches[0].get("pane_id") or "").strip()
                if not updates["newPane"] and agent_pane:
                    updates["newPane"] = agent_pane
        except Exception:  # noqa: BLE001 - 拿不到 tab 时 newTab 保持空，读侧回退
            pass
        self._write_handoff(**updates)
        self.log(
            f"handoff 自愈：registry 权威 {registry_helm.name}"
            f"（原 handoff.new={handoff_new or '(空)'}）")
        self.handoff_stale_rounds = 0

    def _maybe_run_reaper(self) -> None:
        """D-7：按固定轮次间隔调用 `crew-reaper.py --apply --json`。

        脚本不存在/退出非 0/异常只记 guard.log，不阻断值守、不影响待办与叫醒。
        """
        self.reaper_rounds += 1
        if self.reaper_rounds % REAPER_EVERY_ROUNDS != 0:
            return
        runner = self.run_reaper or run_reaper_apply
        try:
            code, output = runner(self.root, self.crew_dir)
        except Exception as exc:  # noqa: BLE001 - 周期回收失败不影响值守
            self.log(f"周期回收调用异常：{type(exc).__name__}: {exc}（不阻断值守）")
            return
        detail = " / ".join(line.strip() for line in output.splitlines()
                            if line.strip())[:300]
        if code == 0:
            self.log(f"周期回收完成：{detail or 'ok'}")
        elif code < 0:
            self.log(f"周期回收跳过：{detail or '脚本不可用'}")
        else:
            self.log(f"周期回收失败（退出码 {code}）：{detail or '无输出'}"
                     "（不阻断值守）")

    def _maintain_runtime(self, guard_cfg: dict, now: float) -> None:
        """T227：每轮检查日志体量；每 N 轮清理过期状态（失败只记日志）。"""
        self._maybe_rotate_log(guard_cfg)
        self.state_prune_rounds += 1
        if (self.state_prune_rounds == 1
                or self.state_prune_rounds % STATE_PRUNE_EVERY_ROUNDS == 0):
            self._prune_runtime_state_files(guard_cfg, now)

    def _maybe_rotate_log(self, guard_cfg: dict) -> None:
        """T227：>logMaxMB 时删最早部分、保留最新 logKeepMB，不生成备份。"""
        path = self.crew_dir / "guard.log"
        if not path.exists():
            return
        max_mb = int(guard_cfg.get("logMaxMB") or DEFAULT_GUARD_LOG_MAX_MB)
        keep_mb = int(guard_cfg.get("logKeepMB") or DEFAULT_GUARD_LOG_KEEP_MB)
        max_bytes = max(1, max_mb) * 1024 * 1024
        keep_bytes = max(0, min(keep_mb, max_mb)) * 1024 * 1024
        lock = self.crew_dir / GUARD_LOG_LOCK_FILE
        try:
            with crew_util.file_lock(lock, blocking=True):
                info = rotate_log_locked(
                    path, max_bytes, keep_bytes, stamp=utc_now())
        except OSError as exc:  # noqa: BLE001 - 轮转失败不阻断值守
            self.log(f"guard.log 轮转失败：{type(exc).__name__}: {exc}")
            return
        if info:
            self.log(
                f"guard.log 轮转完成：{info['before']} → {info['after']} 字节"
                f"（删除最早 {info['removed']} 字节，无备份）")

    def _prune_runtime_state_files(self, guard_cfg: dict, now: float) -> None:
        """T227：状态文件 TTL/份数清理（只动已知前缀，活跃文件按 mtime 保护）。"""
        ttl_seconds = int(
            guard_cfg.get("stateTtlHours") or DEFAULT_STATE_TTL_HOURS) * 3600
        max_lines = int(guard_cfg.get("ctxAlertArchiveMaxLines")
                        or DEFAULT_CTX_ALERT_ARCHIVE_LINES)
        try:
            result = prune_runtime_state(
                self.crew_dir, now, ttl_seconds, max_lines)
        except Exception as exc:  # noqa: BLE001 - 清理失败不影响值守
            self.log(f"状态清理异常：{type(exc).__name__}: {exc}")
            return
        removed, trimmed = result["removed"], result["trimmed"]
        if removed or trimmed:
            parts = []
            if removed:
                parts.append(f"删除 {len(removed)} 项（{'；'.join(removed)}）")
            if trimmed:
                parts.append(f"裁剪 {'；'.join(trimmed)}")
            self.log("状态清理：" + "，".join(parts))

    def _freshness_note(self) -> str:
        """看板新鲜时返回空串（T86：不写「看板新鲜」噪声），仅过期/失败入正文。"""
        try:
            code, output = self.run_status(self.root, "--check-fresh")
        except Exception as exc:  # noqa: BLE001
            return f"--check-fresh 失败：{type(exc).__name__}: {exc}"
        if code == 0:
            return ""
        detail = " / ".join(line for line in output.splitlines()[:3] if line.strip())
        return f"看板已过期（--check-fresh）{('：' + detail) if detail else ''}"

    def _write_wake_file(self, message: str) -> None:
        atomic_write_text(
            self.crew_dir / WAKE_FILE_NAME,
            f"generated_at: {utc_now()}\n{message}\n",
        )

    # —— T47：叫醒可靠性（待发队列 / 过期升级 / inbox 兜底）——

    def _wake_queue_path(self) -> Path:
        return self.crew_dir / WAKE_QUEUE_FILE

    def _restore_pending_edges(self) -> None:
        """跨重启恢复待发边沿；文件缺失=空队列，损坏只记日志不阻断值守。"""
        path = self._wake_queue_path()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            self.log(f"guard.wake_queue.json 读取失败（按空队列继续）："
                     f"{type(exc).__name__}: {exc}")
            return
        edges = data.get("edges") if isinstance(data, dict) else None
        if not isinstance(edges, dict):
            return
        for key, edge in edges.items():
            if not isinstance(edge, dict):
                continue
            worker = str(edge.get("worker") or "").strip()
            if not worker:
                continue
            try:
                restored = {
                    "worker": worker,
                    "seq": edge.get("seq"),
                    "queuedAt": float(edge.get("queuedAt") or 0.0),
                    "nextAt": float(edge.get("nextAt") or 0.0),
                    "attempts": int(edge.get("attempts") or 0),
                }
                if "notifyCount" in edge:
                    restored["notifyCount"] = int(edge.get("notifyCount") or 0)
                if "notifiedAt" in edge:
                    restored["notifiedAt"] = float(edge.get("notifiedAt") or 0.0)
                self.pending_edges[str(key)] = restored
            except (TypeError, ValueError):
                continue

    def _persist_pending_edges(self) -> None:
        payload = {"version": WAKE_QUEUE_VERSION, "edges": self.pending_edges}
        try:
            atomic_write_json(self._wake_queue_path(), payload)
        except OSError as exc:
            self.log(f"guard.wake_queue.json 写入失败：{type(exc).__name__}: {exc}")

    @staticmethod
    def _edge_key(worker: str, seq: object) -> str:
        return f"{worker}|{seq}"

    def _prune_superseded_edges(self, working_keys: set[str]) -> None:
        """工位已开始新任务：旧的完成边沿不再补发（过时提醒即噪声）。"""
        stale = [key for key, edge in self.pending_edges.items()
                 if str(edge.get("worker") or "") in working_keys]
        if not stale:
            return
        names: list[str] = []
        for key in stale:
            edge = self.pending_edges.pop(key)
            worker = str(edge.get("worker") or "?")
            if worker not in names:
                names.append(worker)
        self._persist_pending_edges()
        self.log(f"待发完成边沿被新任务覆盖，移除（{'、'.join(names)}）")

    def _queue_pending_edges(self, finished_seqs: dict, now: float,
                             cooldown_seconds: int) -> None:
        """完成边沿入队（持久化），冷却期满后补发一次；无冷却历史则立即到期。"""
        if self.last_wake_at is None:
            next_at = now
        else:
            next_at = max(now, self.last_wake_at + cooldown_seconds)
        added: list[str] = []
        for worker, seq in (finished_seqs or {}).items():
            key = self._edge_key(str(worker), seq)
            if key in self.pending_edges:
                continue
            self.pending_edges[key] = {
                "worker": str(worker), "seq": seq, "queuedAt": now,
                "nextAt": next_at, "attempts": 0}
            added.append(str(worker))
        if not added:
            return
        self._persist_pending_edges()
        if next_at > now:
            self.log(f"快速叫醒冷却中，完成边沿入待发队列（{len(added)} 条："
                     f"{'、'.join(added)}），冷却期满后补发")
        else:
            self.log(f"完成边沿入待发队列（{len(added)} 条："
                     f"{'、'.join(added)}），本轮叫醒送达后出队")

    def _queue_edges_pre_wake(self, ctx: dict, fast_wake: bool,
                              finished: set[str], finished_seqs: dict,
                              now: float, guard_cfg: dict) -> None:
        """T140：fast_wake 一律先入队，任何后续分支（含早退）都不丢边沿。

        冷却/blocked/审批并存时按冷却补发；本轮其它叫醒通道送达后出队。
        """
        if not fast_wake or self._edge_owned():
            return
        self._queue_pending_edges(
            {key: finished_seqs.get(key) for key in finished}, now,
            guard_cfg["wakeCooldownMinutes"] * 60)

    def _edge_consumed_state(self, edge: dict) -> bool | None:
        """该边沿对应的回执是否已被消费（T140）。

        True=已消费（该 worker 本任务回执全部标读），False=未消费（仍有未读，
        或本任务尚无回执），None=无法判定（无任务起点且仅有已读历史回执）。
        task 起点取 agent-log 最近一次 start/成功派单，排除上一任务旧回执误判；
        无起点时留队列待可判定后再处理。
        """
        worker = str(edge.get("worker") or "").strip()
        if not worker:
            return None
        start = self._worker_task_starts({worker}).get(worker)
        receipts = [receipt for receipt in self._inbox_receipts()
                    if str(receipt.get("from") or "") == worker]
        read_ids = self._read_cursor_ids()
        if start is None:
            # 无任务起点：有未读回执/无回执=未消费；只剩已读历史回执=无法判定。
            if not receipts:
                return False
            if any(str(receipt.get("receipt_id") or "") not in read_ids
                   for receipt in receipts):
                return False
            return None
        relevant: list[dict] = []
        for receipt in receipts:
            ts = parse_iso_ts(receipt.get("ts"))
            if ts is not None and ts < start:
                continue
            relevant.append(receipt)
        if not relevant:
            return False  # 本任务无回执 → 未消费，照常提醒核收
        return all(str(receipt.get("receipt_id") or "") in read_ids
                   for receipt in relevant)

    def _filter_consumed_edges(
            self, edges: list[tuple[str, dict]]) -> list[tuple[str, dict]]:
        """补发前核对消费：已消费丢弃留痕；无法判定照常补发但保留边沿。"""
        if not edges:
            return edges
        deliverable: list[tuple[str, dict]] = []
        consumed: list[tuple[str, dict]] = []
        for key, edge in edges:
            state = self._edge_consumed_state(edge)
            if state is True:
                edge.pop("consumedUnknown", None)
                self.pending_edges.pop(key, None)
                consumed.append((key, edge))
                continue
            if state is None:
                # 无法判定：标记后仍补发（可靠性优先），送达时保留队列待再核。
                edge["consumedUnknown"] = True
                if key not in self.edge_unknown_logged:
                    self.edge_unknown_logged.add(key)
                    self.log(
                        f"待发边沿无法判定回执是否已消费，按保守策略保留："
                        f"{edge.get('worker')}#{edge.get('seq')}")
            else:
                edge.pop("consumedUnknown", None)
            deliverable.append((key, edge))
        if consumed:
            self._persist_pending_edges()
            self.log(f"待发完成边沿已消费，丢弃不补发（{len(consumed)} 条："
                     f"{self._edge_names(consumed)}）")
        return deliverable

    def _due_pending_edges(self, now: float) -> list[tuple[str, dict]]:
        """本轮到期的待发边沿（T140：不受全局冷却门限制，补发前核对消费）。"""
        if not self.pending_edges:
            return []
        due = [(key, edge) for key, edge in self.pending_edges.items()
               if float(edge.get("nextAt") or 0.0) <= now]
        return self._filter_consumed_edges(due)

    def _display_due_edges(self, due_edges: list[tuple[str, dict]],
                           fast_wake: bool, finished: set[str],
                           finished_seqs: dict, blocked: list[dict],
                           stuck: list[dict],
                           approval_due: list[dict]) -> list[tuple[str, dict]]:
        """T140：本轮 fast_wake 由「完成待核收」正文宣布时不再重复播报补发条。"""
        if not (fast_wake and not blocked and not stuck and not approval_due):
            return due_edges
        fresh_keys = {
            self._edge_key(str(worker), seq)
            for worker, seq in finished_seqs.items() if worker in finished}
        return [(key, edge) for key, edge in due_edges
                if key not in fresh_keys]

    @staticmethod
    def _edge_names(edges: list[tuple[str, dict]]) -> str:
        names: list[str] = []
        for _key, edge in edges:
            worker = str(edge.get("worker") or "?")
            if worker not in names:
                names.append(worker)
        return "、".join(names)

    def _wake_delivered(self, outcome: str) -> bool:
        """叫醒是否真正送达：统一 inject，必须注入成功。"""
        return outcome == "prompt"

    def _fresh_edge_keys(self, ctx: dict) -> set[str]:
        return {self._edge_key(str(worker), seq)
                for worker, seq in (ctx.get("finished_seqs") or {}).items()}

    def _drop_pending_keys(self, keys: set[str], reason: str) -> None:
        """本轮叫醒通道已覆盖的完成边沿出队（T140：任一通道送达后出队）。

        消费无法判定的边沿保留在队列（P2-1：保守保留，待再核）。
        """
        if self._edge_owned():
            return
        removed: list[dict] = []
        for key in keys:
            edge = self.pending_edges.get(key)
            if edge is None or edge.get("consumedUnknown"):
                continue
            self.pending_edges.pop(key, None)
            removed.append(edge)
        if not removed:
            return
        self._persist_pending_edges()
        self.log(f"{reason}，清空待发边沿（{len(removed)} 条："
                 f"{self._edge_names([(None, edge) for edge in removed])}）")

    def _finish_pending_edges(self, edges: list[tuple[str, dict]], outcome: str,
                              now: float, guard_cfg: dict) -> None:
        """补发成功则出队；interrupt 档注入失败按心跳重试，耗尽落 inbox 兜底。"""
        if not edges or self._edge_owned():
            return
        if self._wake_delivered(outcome):
            held = 0
            for key, edge in edges:
                if edge.get("consumedUnknown"):
                    # P2-1：无法判定消费，已补发但保留边沿，按冷却节奏再核。
                    edge["nextAt"] = now + guard_cfg["wakeCooldownMinutes"] * 60
                    held += 1
                    continue
                self.pending_edges.pop(key, None)
            self._persist_pending_edges()
            tail = f"，消费无法判定保留 {held} 条待再核" if held else ""
            self.log(f"待发完成边沿已补发（{len(edges)} 条："
                     f"{self._edge_names(edges)}{tail}），outcome={outcome}")
            return
        heartbeat = guard_cfg["pendingHeartbeatMinutes"] * 60
        retry: list[tuple[str, dict]] = []
        exhausted: list[tuple[str, dict]] = []
        for key, edge in edges:
            edge["attempts"] = int(edge.get("attempts") or 0) + 1
            if edge["attempts"] >= WAKE_EDGE_RETRY_MAX:
                exhausted.append((key, edge))
            else:
                edge["nextAt"] = now + heartbeat
                retry.append((key, edge))
        for key, _edge in exhausted:
            self.pending_edges.pop(key, None)
        self._persist_pending_edges()
        if retry:
            self.log(f"待发完成边沿注入失败（outcome={outcome}），"
                     f"{len(retry)} 条按心跳重试（{int(heartbeat // 60)} 分钟后）")
        if exhausted:
            names = self._edge_names(exhausted)
            detail = "、".join(f"{edge.get('worker')}#{edge.get('seq')}"
                               for _key, edge in exhausted)
            message = (f"guard 叫醒兜底：完成边沿 {len(exhausted)} 条连续 "
                       f"{WAKE_EDGE_RETRY_MAX} 次注入失败，已落 inbox：{detail}")
            status, ident = self._write_notification(message)
            if status == "written":
                self._notify_logged("guard 叫醒兜底", message, "叫醒兜底")
            self.log(f"待发完成边沿重试 {WAKE_EDGE_RETRY_MAX} 次未成功（{names}），"
                     f"已落 inbox 兜底（{ident}，{status}）并停止重试")
        self._shadow_edges(edges, outcome)  # 出队/重试/兜底完成后旁路审计

    def _project_identity(self) -> str:
        try:
            data = json.loads((self.root / ".planning" / "orchestration.json")
                              .read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self.root.name
        project_id = (str(data.get("projectId") or "").strip()
                      if isinstance(data, dict) else "")
        return project_id or self.root.name

    @staticmethod
    def _notification_ident(source: str, target: str, message: str,
                            receipt_required: bool = False) -> str:
        """与 dispatch.notification_id_for 同口径：同来源/目标/正文幂等。"""
        material = "\x1f".join(
            [source, target, message, "1" if receipt_required else "0"])
        return "notify-" + hashlib.sha256(
            material.encode("utf-8")).hexdigest()[:16]

    def _write_notification(self, message: str,
                            *, receipt_required: bool = False) -> tuple[str, str]:
        """按 dispatch notify 契约落 pending 通知（kind=notification/notification_id）。

        同来源/目标/正文幂等：文件已存在即 dedup；收件方 `notify --ack <id>`
        可标记 processed，形成可闭环的未处理口径。
        """
        project = self._project_identity()
        source = f"{project}:guard"
        ident = self._notification_ident(
            source, self.helm, message, receipt_required)
        path = self.crew_dir / "inbox" / f"{ident}.json"
        if path.exists():
            return "dedup", ident
        payload = {
            "kind": "notification",
            "notification_id": ident,
            "from": source,
            "from_project": project,
            "from_agent": "guard",
            "from_root": str(self.root),
            "target": self.helm,
            "target_project": str(self.root),
            "target_inbox": str(self.crew_dir / "inbox"),
            "ts": utc_now(),
            "message": message,
            "receipt_required": bool(receipt_required),
            "status": "pending",
        }
        try:
            atomic_write_json(path, payload)
        except OSError as exc:
            self.log(f"guard 通知写入失败：{type(exc).__name__}: {exc}")
            return "failed", ident
        return "written", ident

    def _escalate_stale_wake(self, stamp: str, wake_line: str) -> None:
        """过期 wake 不再只删：herdr 通知 + 通知契约落 helm inbox，按 id 去重。"""
        message = f"guard.wake 已过期未消费（生成于 {stamp}）：{wake_line[:300]}"
        status, ident = self._write_notification(message)
        if status == "dedup":
            self.log(f"guard.wake 过期升级通知已存在（{ident}），跳过重复轰炸")
            return
        if status == "failed":
            self.log(f"guard.wake 过期升级：通知写入失败（{ident}）")
            return
        self._notify_logged("guard.wake 过期升级", message, "guard.wake 过期升级")
        self.log(f"guard.wake 过期升级：已通知 helm 并写 inbox 通知（{ident}）")

    def _consume_stale_wake(self, now: float) -> None:
        """每轮开始先消费遗留 guard.wake：过期/不可解析删除并升级通知，新鲜保留。"""
        path = self.crew_dir / WAKE_FILE_NAME
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except UnicodeDecodeError:
            text = ""  # 编码损坏按不可解析处理（fail-safe 过期）
        except OSError as exc:
            self.log(f"guard.wake 读取失败，跳过过期检查：{exc}")
            return
        generated = parse_wake_generated_at(text)
        if not wake_expired(generated, now):
            return
        stamp = generated.isoformat().replace("+00:00", "Z") if generated else "无法解析"
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        # P2-2：通知带真实 wake 正文首行，而非恒为 generated_at 元数据行。
        wake_line = next(
            (line for line in lines if not WAKE_GENERATED_RE.match(line)), "")
        try:
            path.unlink()
        except FileNotFoundError:
            return
        except OSError as exc:
            self.log(f"guard.wake 过期但删除失败：{exc}")
            return
        self.log(f"guard.wake 已过期/已忽略（generated_at={stamp}，"
                 f"阈值 {DEFAULT_WAKE_TTL_SECONDS}s）：已删除")
        self._escalate_stale_wake(stamp, wake_line or (lines[0] if lines else ""))

    # —— 2.2.31 工单 07B：周期容量检查（Captain 直令 7/10）——
    CAPACITY_HARD_ESCALATE_MINUTES = 60

    def _capacity_persist(self, first_hard_at: float | None) -> None:
        """>hard 首见时间戳落 <crew-dir>/guard.capacity.json（原子写）；重启丢失
        则重计时（少发无害，help 已注明）。"""
        payload = {"version": 1, "capacityFirstHardAt": first_hard_at}
        try:
            atomic_write_text(self.crew_dir / "guard.capacity.json",
                              json.dumps(payload, ensure_ascii=False))
        except OSError:
            pass

    def _capacity_within_limit(self, total: int, cfg: dict, names: str) -> None:
        # 合法稳态（含满编 hard，工单 08 建议 1）：清 >hard 计时与升级标记
        if self.capacity_first_hard_at is not None:
            self.capacity_first_hard_at = None
            self._capacity_persist(None)
        self.capacity_escalated_signature = ""
        if total > cfg["warn"]:
            if self.capacity_wake_signature != f"warn:{names}":
                self.log(f"容量警告：crew 工位 {total} 超 warn={cfg['warn']}"
                         f"（hard={cfg['hard']}）：{names}；"
                         "先回收 one-shot builder/runner，评审循环中的 reviewer 工位保留")
                self.capacity_wake_signature = f"warn:{names}"
        elif self.capacity_wake_signature:
            self.capacity_wake_signature = ""  # 回落 ok：签名复位

    def _capacity_force_reclaim(self) -> None:
        # >hard：先按既有安全规则回收（pane-audit --apply；working/blocked/
        # unknown 永不关、非白名单、非聚焦、idle/done、完成流）
        audit_script = Path(__file__).resolve().parent / "pane-audit.py"
        proc = None
        try:
            proc = subprocess.run(
                [sys.executable, str(audit_script), "--root", str(self.root),
                 "--apply", "--caller", "guard"],
                capture_output=True, text=True, check=False, timeout=120)
        except (OSError, subprocess.SubprocessError) as exc:
            self.log(f"容量强制回收调用 pane-audit 失败：{exc}")
        if proc is not None and proc.returncode != 0:
            # 工单 08 B-1：rc≠0 不得静默——记 guard.log 后继续告警链路
            lines = (proc.stderr or proc.stdout or "").strip().splitlines()
            self.log(f"容量强制回收 pane-audit 退出码 {proc.returncode}："
                     f"{lines[-1][:200] if lines else '无输出'}")

    def _capacity_recovered(self, total: int, total2: int, cfg: dict) -> None:
        self.log(f"容量强制回收完成：{total} → {total2}（hard={cfg['hard']}）")
        self.capacity_wake_signature = ""
        self.capacity_first_hard_at = None
        self.capacity_escalated_signature = ""
        self._capacity_persist(None)

    def _capacity_escalate(self, now: float, agents: list[dict], cap2: dict,
                           cfg: dict, total2: int) -> None:
        signature = f"hard:{sorted(cap2['names'])}"
        if self.capacity_wake_signature and signature != self.capacity_wake_signature:
            # 状态变化＝新 episode：60 分钟重新计时、升级标记复位（工单 08 B-2）
            self.capacity_first_hard_at = now
            self.capacity_escalated_signature = ""
            self._capacity_persist(now)
        if self.capacity_first_hard_at is None:
            self.capacity_first_hard_at = now
            try:
                stored = json.loads((self.crew_dir / "guard.capacity.json")
                                    .read_text(encoding="utf-8"))
            except (OSError, ValueError):
                stored = {}
            if isinstance(stored, dict) and stored.get("capacityFirstHardAt"):
                self.capacity_first_hard_at = float(stored["capacityFirstHardAt"])
            self._capacity_persist(self.capacity_first_hard_at)
        escalate = (self.capacity_first_hard_at is not None
                    and now - self.capacity_first_hard_at
                    >= self.CAPACITY_HARD_ESCALATE_MINUTES * 60)
        should_wake = signature != self.capacity_wake_signature
        should_escalate = escalate and self.capacity_escalated_signature != signature
        if should_wake or should_escalate:
            listing = "\n".join(f"- {name}" for name in cap2["names"][:20])
            message = (
                f"guard 容量超限：crew 工位 {total2} > hard={cfg['hard']}，"
                "安全回收后仍超限，dispatch start 已拒建新工位。必须关闭清单：\n"
                f"{listing}\n"
                "处置：逐个 `python3 scripts/dispatch.py close <agent>`（working/"
                "blocked 先人工处置），或人工评估后 `dispatch start --force`。")
            if should_escalate:
                message += ("\n超限已持续 ≥60 分钟，升级通知 Captain。")
                try:
                    self.notify("guard 容量超限升级", message)
                except Exception as exc:  # noqa: BLE001
                    self.log(f"容量升级通知失败：{exc}")
                self.capacity_escalated_signature = signature
            # T233 M3：guard-main 已切时走统一引擎（event 幂等 + owner + 硬门）。
            self._active_engine_wake(
                event_id=f"capacity:{signature}", reason="capacity-overlimit",
                message=message, agents=agents, now=now)
            self.capacity_wake_signature = signature

    def _capacity_check(self, now: float, agents: list[dict]) -> None:
        """每轮容量检查：>warn 记 guard.log；>hard（工单 08 建议 1：严格大于，
        满编 hard 是合法稳态，不空跑回收）先调 pane-audit --apply 强制回收
        （复用既有安全判定与 caller 留痕，禁新写目标选择器/直调裸 herdr）→
        重取 live 计数 → 仍 >hard → _wake 叫醒「必须关闭清单」（签名去重，
        清单不变不重复）；拒建持续 60 分钟升级 herdr_notify 通知 Captain——
        同一签名 episode 只升级一次，签名变化＝新 episode 重新计时（工单 08
        B-2）。全在跑（无可安全回收）只告警+拒建，不杀在跑任务。"""
        try:
            import crew_capacity
        except ImportError:
            return
        cap = crew_capacity.count_crew_agents(agents, self.root, self.helm)
        cfg = crew_capacity.load_capacity_config(self.root)
        total = cap["total"]
        names = ", ".join(cap["names"])
        if total <= cfg["hard"]:
            self._capacity_within_limit(total, cfg, names)
            return
        self._capacity_force_reclaim()
        live = self.list_agents()
        cap2 = crew_capacity.count_crew_agents(live, self.root, self.helm)
        total2 = cap2["total"]
        if total2 <= cfg["hard"]:
            self._capacity_recovered(total, total2, cfg)
            return
        self._capacity_escalate(now, agents, cap2, cfg, total2)

    # —— 2.2.31 状态变化驱动（guard-noise 流要件 1–7）——

    def _read_idle_state(self) -> dict | None:
        """读 guard.state.json（基线指纹 + 待补发增量）；缺/坏/版本不符返回 None。"""
        try:
            data = json.loads((self.crew_dir / IDLE_CHANGE_STATE_FILE)
                              .read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if (not isinstance(data, dict)
                or data.get("version") != IDLE_CHANGE_STATE_VERSION
                or not isinstance(data.get("buckets"), dict)):
            return None
        return data

    def _write_idle_state(self, buckets: dict[str, list[str]],
                          pending_notify: dict | None, *,
                          idle_quiet_epoch: int | None | str = "keep") -> None:
        if idle_quiet_epoch == "keep":
            prev = self._read_idle_state() or {}
            idle_quiet_epoch = prev.get("idleQuietEpoch")
        payload = {
            "version": IDLE_CHANGE_STATE_VERSION,
            "ts": utc_now(),
            "digest": hashlib.sha256(
                json.dumps(buckets, ensure_ascii=False, sort_keys=True)
                .encode("utf-8")).hexdigest(),
            "buckets": buckets,
            "pendingNotify": pending_notify,
            # 2.2.32/T76/B2：未消费唤醒状态恒随写（两写入路径互不丢；S1 向后兼容）
            "unconsumedWake": self.unconsumed_woken,
            # T114：ctx 失败计数恒随写（同款两写入路径互不丢）
            "ctxRead": self.ctx_read_state,
            # T233 M3：idle-quiet 主动唤醒 epoch（同安静期稳定，送达后清空）
            "idleQuietEpoch": idle_quiet_epoch,
        }
        try:
            atomic_write_text(self.crew_dir / IDLE_CHANGE_STATE_FILE,
                              json.dumps(payload, ensure_ascii=False, indent=1))
        except OSError as exc:
            self.log(f"guard.state.json 写入失败：{type(exc).__name__}: {exc}")

    def _activity_buckets(self, pending: list[Todo], paused: list[Todo],
                          working_keys: set[str], blocked: list[dict],
                          stuck: list[dict], now: float) -> dict[str, list[str]]:
        """状态变化驱动的指纹桶（要件 1）：仅兜底盲区两桶——Backlog 暂停（⏸/⛔）
        与排队到期。

        收窄依据（guard-noise 流实现取舍）：pending/在跑/blocked/审批的变化会打断
        安静期（idle_quiet=False）且由既有叫醒通道承载（D7 报告 a 项六通道独立、
        cfg=0 下照常触发，E3/E4 运行复现），进指纹会与旧通道叠加并改变 2.2.30
        已验收行为（test_2221 两例回归实证）；paused/due 恰不打断安静期——兜底
        在安静语境触达即覆盖真盲区（审查建议 1 的敞口）。审批残留（FB-054 开口）
        同口径不进指纹。
        """
        return {
            "paused": sorted(todo.text for todo in paused),
            "due": sorted(self._due_entries(paused, now)),
        }

    @staticmethod
    def _due_entries(paused: list[Todo], now: float) -> list[str]:
        """⏸ 排队条目到期检测（要件 5）：文本含 YYYY-MM-DD 且今天 ≥ 最小日期。"""
        today = datetime.fromtimestamp(now).date()
        due: list[str] = []
        for todo in paused:
            if not todo.text.startswith("⏸ 排队："):
                continue
            dates = []
            for match in DUE_DATE_RE.findall(todo.text):
                try:
                    dates.append(datetime.strptime(match, "%Y-%m-%d").date())
                except ValueError:
                    continue  # 形如 2026-13-45 的假日期忽略
            if dates and today >= min(dates):
                due.append(todo.text)
        return due

    @staticmethod
    def _bucket_diff(old: dict,
                     new: dict[str, list[str]]) -> dict[str, dict[str, list[str]]]:
        """逐桶集合 diff：产出新增/移除增量（要件 2 的消息来源）。"""
        changes: dict[str, dict[str, list[str]]] = {}
        for bucket in sorted(set(old) | set(new)):
            old_set = set(old.get(bucket) or [])
            new_set = set(new.get(bucket) or [])
            added = sorted(new_set - old_set)
            removed = sorted(old_set - new_set)
            if added or removed:
                changes[bucket] = {"added": added, "removed": removed}
        return changes

    @staticmethod
    def _merge_notify(pending_notify: dict | None,
                      changes: dict[str, dict[str, list[str]]]) -> dict:
        """被冷却吞掉的增量合并持久化（要件 7）：同桶 added/removed 取并集。"""
        sources: list[dict] = []
        if pending_notify:
            sources.append(pending_notify.get("changes") or {})
        sources.append(changes)
        merged: dict[str, dict[str, list[str]]] = {}
        for bucket in sorted({key for source in sources for key in source}):
            added: set[str] = set()
            removed: set[str] = set()
            for source in sources:
                entry = source.get(bucket) or {}
                added |= set(entry.get("added") or [])
                removed |= set(entry.get("removed") or [])
            merged[bucket] = {"added": sorted(added), "removed": sorted(removed)}
        return {"changes": merged}

    @staticmethod
    def _reconcile_notify(pending_notify: dict | None,
                          changes: dict[str, dict[str, list[str]]],
                          buckets: dict[str, list[str]]) -> dict | None:
        """T104：补发前与当前快照对齐，丢弃已完成/旧状态增量。

        pendingNotify 是「被冷却吞掉待补发」的旧增量；条目完成（离开快照）或
        重新出现后，旧 added/removed 已不代表当前状态——只保留与当前快照一致
        的增量，避免已完成项被当成「新增」重复叫醒（FB-080）。
        """
        merged = Guard._merge_notify(pending_notify, changes)
        current = {key: set(value or [])
                   for key, value in (buckets or {}).items()}
        reconciled: dict[str, dict[str, list[str]]] = {}
        for bucket, entry in merged["changes"].items():
            present = current.get(bucket, set())
            added = [item for item in entry.get("added") or []
                     if item in present]
            removed = [item for item in entry.get("removed") or []
                       if item not in present]
            if added or removed:
                reconciled[bucket] = {"added": added, "removed": removed}
        return {"changes": reconciled} if reconciled else None

    def _idle_change_message(self, notify: dict) -> str:
        lines = ["guard 状态变化：值守范围内状态发生变化，增量如下。"]
        changes = notify.get("changes") or {}
        titles = {"pending": "待办", "paused": "Backlog 暂停",
                  "workers": "在跑 worker", "blocked": "blocked worker",
                  "stuck": "等待审批", "due": "排队条目到期"}
        for bucket in sorted(changes):
            title = titles.get(bucket, bucket)
            for arrow, key, verb in (("+", "added", "新增"),
                                     ("-", "removed", "移除")):
                items = changes[bucket].get(key) or []
                if not items:
                    continue
                lines.append(f"- {title}{verb}：")
                lines.extend(f"  {arrow} {item}" for item in items[:10])
                if len(items) > 10:
                    lines.append(f"  …等 {len(items)} 条")
        lines.append("状态变化驱动模式（idleWakeRounds=0）：无变化时保持静默；"
                     "请按增量评估分派/核收。")
        freshness = self._freshness_note()
        if freshness:
            lines.append(freshness)
        lines.append("请接手编排。")
        return "\n".join(lines)

    def _idle_change_wake(self, agents: list[dict], now: float,
                          cooldown_seconds: int,
                          pending_notify: dict | None) -> str | None:
        """状态变化兜底（idleWakeRounds=0 新口径，要件 2/7）：送达待补发增量。

        变化属强信号，只受全局冷却、不受 pending 心跳间隔压制；被冷却吞掉的
        增量已持久化在 guard.state.json，冷却期满后的首个无既有叫醒轮次补发
        一次。返回消息或 None（不叫/失败）。
        """
        if not pending_notify or not (pending_notify.get("changes") or {}):
            return None
        if (self.last_wake_at is not None
                and now - self.last_wake_at < cooldown_seconds):
            self.log(f"状态变化叫醒冷却中，增量留待补发"
                     f"（{len(pending_notify['changes'])} 桶）")
            return None
        message = self._idle_change_message(pending_notify)
        epoch = pending_notify.get("epoch")
        if not isinstance(epoch, (int, float)):
            epoch = int(now)
        result = self._active_engine_wake(
            event_id=f"idle-change:{int(epoch)}", reason="idle-change",
            message=message, agents=agents, now=now)
        if result.get("outcome") == "error":
            self.log("状态变化叫醒失败：引擎与旧路径均异常")
            return None
        self.last_wake_at = now
        return message

    def _pane_focus_state(self, agent: dict) -> tuple[bool | None, str]:
        """目标 agent 的 pane 是否聚焦（T37）；None=无法判定，按 fail-safe 不注入。"""
        pane_id = str(agent.get("pane_id") or "").strip()
        if not pane_id:
            return None, "agent list 缺 pane_id"
        try:
            panes = self.list_panes()
        except Exception as exc:  # noqa: BLE001 - pane list 故障按无法判定处理
            return None, f"herdr pane list 不可用：{type(exc).__name__}: {exc}"
        pane = next((item for item in panes
                     if isinstance(item, dict)
                     and str(item.get("pane_id") or "") == pane_id), None)
        if pane is None:
            return None, f"pane list 未找到 {pane_id}"
        focused = pane.get("focused")
        if not isinstance(focused, bool):
            return None, f"pane {pane_id} 缺 focused 字段"
        return focused, ""

    def _apply_wake_mode(self, guard_cfg: dict) -> None:
        """T208：叫醒恒 interrupt；旧值/非法值首见记一次迁移告警。"""
        if "wakeModeInvalid" in guard_cfg:
            raw = json.dumps(guard_cfg.get("wakeModeInvalid"), ensure_ascii=False)
            if raw not in self.wake_mode_invalid_logged:
                self.wake_mode_invalid_logged.add(raw)
                self.log(
                    f"wakeMode 旧值/非法值 {raw}，按 {DEFAULT_WAKE_MODE} 执行"
                    "（迁移告警）")
        mode = DEFAULT_WAKE_MODE
        if mode == self.wake_mode:
            return
        previous = self.wake_mode or "（初始）"
        self.wake_mode = mode
        self.log(f"wakeMode 生效/切换：{previous} → {mode}")

    def _focused_empty_verdict(self) -> dict:
        """输入区双采样检测（异常一律 unknown → 走兜底，不直接拒绝）。"""
        try:
            if self.focused_verdict_fn is not None:
                return self.focused_verdict_fn(self.helm)
            return crew_prompt_box.focused_empty_inject(self.helm)
        except Exception as exc:  # noqa: BLE001 - 检测器异常回退不注入
            return {"verdict": "unknown",
                    "reason": f"detector_error:{type(exc).__name__}",
                    "evidence": {}}

    # —— T219：连续 content 后强制清空输入并注入兜底 ——

    def _content_streak_path(self) -> Path:
        return self.crew_dir / CONTENT_STREAK_FILE

    def _load_content_streak(self) -> dict:
        try:
            data = json.loads(
                self._content_streak_path().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            self.log(f"{CONTENT_STREAK_FILE} 读取失败（按空计数继续）："
                     f"{type(exc).__name__}: {exc}")
            return {}
        return data if isinstance(data, dict) else {}

    def _save_content_streak(self, state: dict | None) -> None:
        """写/删计数文件；失败只记日志，不影响叫醒主流程。"""
        path = self._content_streak_path()
        try:
            if not state:
                path.unlink(missing_ok=True)
                return
            crew_util.atomic_write_json(path, state)
        except OSError as exc:
            self.log(f"{CONTENT_STREAK_FILE} 写入失败（不影响叫醒）：{exc}")

    def _content_reset(self, reason: str, *, keep_retry: bool = False) -> None:
        state = self._load_content_streak()
        if not state:
            return
        if keep_retry and (state.get("retry_pending") or state.get("paused_at")):
            state.update({"count": 0, "first_at": None,
                          "last_reason": reason})
            self._save_content_streak(state)
        else:
            self._save_content_streak(None)
        self._audit_agent_log("content-streak-reset", self.helm, reason=reason)

    def _input_verdict(self, target: str) -> dict:
        """单次输入区判定；检测器异常/结构非法一律 unknown（不动作）。"""
        try:
            verdict = self.prompt_box_state(target)
        except Exception as exc:  # noqa: BLE001 - 检测器异常按 unknown 不动作
            return {"verdict": "unknown",
                    "reason": f"detector_error:{type(exc).__name__}",
                    "evidence": {}}
        return verdict if isinstance(verdict, dict) else {
            "verdict": "unknown", "reason": "schema_not_object", "evidence": {}}

    def _content_sample(self) -> dict:
        return self._input_verdict(self.helm)

    @staticmethod
    def _content_meta(verdict: dict) -> dict:
        """审计只落 preview 长度/哈希，不落草稿原文。"""
        preview = str((verdict.get("evidence") or {}).get("preview") or "")
        return {
            "preview_len": len(preview),
            "preview_hash": hashlib.sha256(
                preview.encode("utf-8", "replace")).hexdigest()[:12],
            "region_bytes": (verdict.get("evidence") or {}).get("region_bytes"),
        }

    def _content_wake_pending(self, ctx: dict, agents: list[dict],
                              reason: str, ctx_alerts: list[dict],
                              now: float) -> tuple[bool, str, set[str]]:
        """复用叫醒待办口径：helm 未读回执 / pending_idle / due_edges / ctx 告警。

        第三个返回值是 helm 回执待叫醒 key：兜底注入成功后要标 done，避免下一轮
        同一 pending 再次触发重复 prompt（P1-1）。
        """
        try:
            registry = self._dispatch_registry()
        except Exception:  # noqa: BLE001 - 注册表不可读按配置名兜底
            registry = {}
        unread = [receipt for receipt in self._unread_inbox_receipts()
                  if str(receipt.get("kind") or "receipt") != "notification"]
        receipts, _keys = self._helm_target_receipts(unread, registry)
        due = self._helm_wake_due(receipts, now, self._helm_wake_settings())
        if due:
            return True, self._helm_wake_message(
                [receipt for _key, receipt, _age in due]), {
                    key for key, _receipt, _age in due}
        if ctx.get("pending_idle") or ctx.get("due_edges") or ctx_alerts:
            if not reason:
                parts = []
                if ctx.get("pending_idle"):
                    parts.append(
                        f"有待办 {len(ctx.get('pending') or [])} 条且无在跑 worker")
                if ctx.get("due_edges"):
                    parts.append(
                        f"补发完成待核收 {len(ctx.get('due_edges') or [])} 条")
                if ctx_alerts:
                    parts.append("worker ctx 超阈值")
                reason = "；".join(parts)
            return True, self._wake_message(
                ctx, reason or "guard 兜底叫醒", ctx_alerts, now), set()
        return False, "", set()

    def _content_fallback_step(self, ctx: dict, guard_cfg: dict,
                               agents: list[dict], reason: str,
                               ctx_alerts: list[dict], now: float) -> bool:
        """每轮一次：采样并维护 content streak；命中阈值执行兜底。

        返回 True = 本轮已处置（调用方直接返回，不再走普通 _wake）。
        早退门（handoff/retro/idle_fallback）已在 run_once 中先行，不绕过。
        """
        helm_agent = self._find_agent(agents, self.helm)
        if not (guard_cfg.get("focusedContentFallback")
                and self.focused_empty_inject):
            self._content_reset("fallback-disabled")
            return False
        kind = str((helm_agent or {}).get("agent") or "").strip().lower()
        pane = self._agent_pane(helm_agent)
        if (helm_agent is None
                or kind not in (guard_cfg.get("focusedContentFallbackAgents")
                                or ())
                or not pane):
            self._content_reset("target-unsupported")
            return False
        status = str(helm_agent.get("agent_status") or "")
        if status not in ("idle", "done"):
            self._content_reset("helm-status")
            return False
        pending, message, receipt_keys = self._content_wake_pending(
            ctx, agents, reason, ctx_alerts, now)
        if not pending:
            self._content_reset("no-pending")
            return False
        if self.wake_prompt_this_round:
            # 仅普通通道 prompt 成功算送达；wake-file/通知不清零（P0-2）。
            self._content_reset("delivered")
            return False
        if self._helm_has_pending_ask(helm_agent, now):
            self._content_reset("pending-ask")
            return False
        # T226：focused 不参与判定，未聚焦同样累计并由同一兜底处置。
        state, _force_due, skip = self._content_state_ready(
            guard_cfg, pane, now)
        if skip:
            return False
        return self._content_accumulate(
            state, message, helm_agent, guard_cfg, pane, now, receipt_keys)

    def _content_state_ready(self, guard_cfg: dict, pane: str,
                             now: float) -> tuple[dict, bool, bool]:
        """T226：校正 streak 并判定本轮是否因短退避跳过。

        返回 (state, force_due, skip)；skip=True 表示退避窗内不采样。
        """
        state = self._load_content_streak()
        gap_limit = max(
            int(guard_cfg.get("contentStreakMaxGapSeconds")
                or DEFAULT_CONTENT_STREAK_MAX_GAP),
            3 * self.interval)
        if state and (str(state.get("helm") or "") != self.helm
                      or str(state.get("pane_id") or "") != pane):
            self._save_content_streak(None)
            self._audit_agent_log("content-streak-reset", self.helm,
                                  reason="target-changed")
            state = {}
        first_blocked = state.get("first_blocked_at") if state else None
        force_after = int(guard_cfg.get("forceInjectAfterSeconds")
                          or DEFAULT_FORCE_INJECT_AFTER_SECONDS)
        force_due = (isinstance(first_blocked, (int, float))
                     and now - float(first_blocked) >= force_after)
        # T226：短退避窗内不采样、不动作；1h 强制注入优先于退避。
        backoff_until = state.get("degraded_backoff_until") if state else None
        if (isinstance(backoff_until, (int, float))
                and now < float(backoff_until) and not force_due):
            return state, force_due, True
        # 暂停先于窗口判定：暂停期不采样，不能让 max-gap 提前解除暂停。
        # T226：1h 强制注入优先，暂停窗不得阻断兜底计时。
        if state and state.get("paused_at") is not None and not force_due:
            paused_at = state.get("paused_at")
            if (isinstance(paused_at, (int, float))
                    and now - float(paused_at) < CONTENT_FALLBACK_PAUSE_SECONDS):
                return state, force_due, True
            self._save_content_streak({
                "helm": self.helm, "pane_id": pane,
                "first_blocked_at": first_blocked})
            self._audit_agent_log("content-streak-reset", self.helm,
                                  reason="pause-expired")
            state = self._load_content_streak()
        elif state and force_due:
            state.pop("paused_at", None)
            state.pop("pause_reason", None)
        if state and not force_due:
            last_at = state.get("last_at")
            if (not isinstance(last_at, (int, float))
                    or now - float(last_at) > gap_limit):
                # 跨重启/慢轮询只重置计数，保留 first_blocked_at 续算 1h。
                self._save_content_streak({
                    "helm": self.helm, "pane_id": pane,
                    "first_blocked_at": first_blocked})
                self._audit_agent_log("content-streak-reset", self.helm,
                                      reason="window-expired")
                state = self._load_content_streak()
        return state, force_due, False

    @staticmethod
    def _verdict_degraded(verdict: dict) -> bool:
        return crew_prompt_box.is_degraded(verdict)

    def _clear_input_attempts(self, pane: str, *, verify: bool = True,
                              target: str | None = None) -> tuple[bool, dict]:
        """T226：逐方法清空输入并（默认）逐次读屏校验。

        target 指定复核对象（默认 helm）；未消费唤醒对 worker 清空时传入其名。
        返回 (cleared, meta)；meta 记录每次方法的 keys/sent/耗时/verdict，
        便于定位 web 客户端下 ctrl+a/ctrl+k 或 ctrl+u 是否生效。
        """
        if not pane:
            return False, {"attempts": [], "reason": "pane 不可解析"}
        attempts: list[dict] = []
        for keys in DEGRADED_CLEAR_METHODS:
            started = time.monotonic()
            try:
                sent = bool(self.send_keys(pane, keys))
                error = None
            except Exception as exc:  # noqa: BLE001 - 按键失败不阻断值守
                sent, error = False, f"{type(exc).__name__}: {exc}"
                self.log(f"清空输入按键异常：{error}")
            elapsed_ms = int((time.monotonic() - started) * 1000)
            verdict: dict = {}
            cleared = False
            if sent and verify:
                self.pause(0.3)
                verdict = self._input_verdict(target or self.helm)
                # T226 返工：清空后 empty（即便 degraded）即确认已清空。
                cleared = verdict.get("verdict") == "empty"
            elif sent:
                cleared = True
            attempts.append({
                "keys": "+".join(keys), "sent": sent,
                "elapsed_ms": elapsed_ms,
                "verdict": verdict.get("verdict"),
                "reason": verdict.get("reason"), "error": error,
            })
            if cleared:
                return True, {"attempts": attempts,
                              "keys": "+".join(keys), "cleared": True}
        return False, {"attempts": attempts, "cleared": False}

    def _content_accumulate(self, state: dict, message: str,
                            helm_agent: dict, guard_cfg: dict, pane: str,
                            now: float, receipt_keys: set[str]) -> bool:
        """T226：累计阻塞时长；可信 content 保护草稿，degraded/unknown 立即
        清空复核；达到 forceInjectAfterSeconds 后 best-effort 清空并强制注入。
        """
        if state and state.get("retry_pending"):
            # T226：1h 强制注入优先于 retry_pending，保证审计带 force_after_60m。
            first_blocked = state.get("first_blocked_at")
            force_after = int(guard_cfg.get("forceInjectAfterSeconds")
                              or DEFAULT_FORCE_INJECT_AFTER_SECONDS)
            if (isinstance(first_blocked, (int, float))
                    and now - float(first_blocked) >= force_after):
                return self._force_inject_after_threshold(
                    state, message, helm_agent, guard_cfg,
                    str(state.get("pane_id") or ""), now, receipt_keys,
                    self._content_sample())
            # P0-1：清空成功后输入可能仍被误判 content。retry 轮不看 verdict、
            # 不再清空、不清零 attempts，直接 prompt 一次（绕过冷却）。
            return self._content_retry_inject(
                state, message, helm_agent, guard_cfg, now, receipt_keys)
        verdict = self._content_sample()
        vstate = str(verdict.get("verdict") or "")
        reason = str(verdict.get("reason") or "")
        degraded = self._verdict_degraded(verdict)
        if vstate == "empty":
            # T226 返工：empty（即便 degraded）就是“输入为空”，交给 _wake 注入；
            # degraded 只用于阻止 degraded content 被当成可信内容拒绝。
            if state:
                self._save_content_streak(state)
            return False
        first_blocked = state.get("first_blocked_at")
        if not isinstance(first_blocked, (int, float)):
            first_blocked = now
        count = int(state.get("count") or 0) + 1
        state = {
            **state, "helm": self.helm, "pane_id": pane, "count": count,
            "first_at": state.get("first_at") or now,
            "first_blocked_at": first_blocked, "last_at": now,
            "retry_pending": False, "attempts": 0,
            "last_verdict": vstate, "last_reason": reason,
            "last_degraded": bool(degraded),
        }
        self._save_content_streak(state)
        elapsed = max(0, int(now - float(first_blocked)))
        force_after = int(guard_cfg.get("forceInjectAfterSeconds")
                          or DEFAULT_FORCE_INJECT_AFTER_SECONDS)
        if elapsed >= force_after:
            return self._force_inject_after_threshold(
                state, message, helm_agent, guard_cfg, pane, now,
                receipt_keys, verdict)
        if vstate != "content" or degraded:
            # T226 复审 P1：所有 unknown（preview_hint/visible_gate/
            # cross_check_error 等）与 degraded 一样按不可信处理，立即清空复核；
            # 不得落入可信 content 分支等到 1h。
            return self._degraded_fallback(
                state, message, helm_agent, guard_cfg, pane, now,
                receipt_keys, verdict)
        # 可信 content：默认不注入（保护真实草稿）；仅显式配置旧轮次阈值
        # （兼容 T219）时提前清空。
        rounds = int(guard_cfg.get("focusedContentFallbackRounds") or 0)
        self._audit_agent_log(
            "content-streak", self.helm, count=count, threshold=rounds,
            blocked_seconds=elapsed, pane_id=pane, interval=self.interval,
            verdict=vstate, reason=reason, degraded=False,
            **self._content_meta(verdict))
        self.log(f"输入区连续 content 第 {count} 轮（{reason}），"
                 f"阻塞 {elapsed}s/{force_after}s")
        if rounds > 0 and count >= rounds:
            return self._content_fallback_trigger(
                state, message, helm_agent, guard_cfg, now, receipt_keys)
        return True

    def _degraded_fallback(self, state: dict, message: str,
                           helm_agent: dict, guard_cfg: dict, pane: str,
                           now: float, receipt_keys: set[str],
                           verdict: dict) -> bool:
        """degraded/unknown：清空 → 复核 empty → 注入；失败短退避 + 升级通知。

        不可信读屏不得当成 content 直接拒绝；清空失败不暂停 1h，按 300–600s
        短退避后继续重试，直到 1h 强制注入阈值。
        """
        if guard_cfg.get("focusedContentFallbackDryRun"):
            self._audit_agent_log(
                "content-degraded-dry-run", self.helm, pane_id=pane,
                verdict=verdict.get("verdict"),
                reason=verdict.get("reason"),
                degraded=bool(self._verdict_degraded(verdict)),
                **self._content_meta(verdict))
            self.log("degraded 兜底 dry-run：只审计，不清空/不注入")
            return True
        backoff = int(guard_cfg.get("degradedBackoffSeconds")
                      or DEFAULT_DEGRADED_BACKOFF_SECONDS)
        backoff = max(DEGRADED_BACKOFF_MIN, min(DEGRADED_BACKOFF_MAX, backoff))
        until = state.get("degraded_backoff_until")
        if isinstance(until, (int, float)) and now < float(until):
            self._save_content_streak(state)
            self._audit_agent_log(
                "content-degraded-backoff", self.helm, pane_id=pane,
                verdict=verdict.get("verdict"),
                reason=verdict.get("reason"), degraded=True,
                remaining_seconds=int(float(until) - now),
                **self._content_meta(verdict))
            return True
        cleared, clear_meta = self._clear_input_attempts(pane)
        if cleared:
            state["clear_failures"] = 0
            state.pop("degraded_backoff_until", None)
            state.pop("degraded_notified_at", None)
            return self._content_prompt_after_clear(
                state, message, now, receipt_keys)
        state["degraded_backoff_until"] = now + backoff
        state["clear_failures"] = int(state.get("clear_failures") or 0) + 1
        state["degraded_reason"] = str(verdict.get("reason") or "")
        final = verdict
        self._audit_agent_log(
            "content-degraded-clear-failed", self.helm, pane_id=pane,
            cleared=False, failures=state["clear_failures"],
            backoff_seconds=backoff, verdict=final.get("verdict"),
            reason=final.get("reason"), degraded=True,
            clear_attempts=clear_meta.get("attempts"),
            screen_sample=(final.get("evidence") or {}).get("screen_sample"),
            **self._content_meta(final))
        if not state.get("degraded_notified_at"):
            state["degraded_notified_at"] = now
            self._save_content_streak(state)
            self._notify_logged(
                "guard 输入区判定不可信",
                f"输入区读屏 degraded/unknown 且清空兜底未通过"
                f"（{final.get('reason') or final.get('verdict')}）；"
                f"pane={pane}，已短退避 {backoff}s，累计 1h 后强制注入；"
                "清空方法与 screen_sample 见 content-degraded-clear-failed 审计。",
                "degraded-clear-failed")
        else:
            self._save_content_streak(state)
        self.log(f"degraded 清空兜底失败（第 {state['clear_failures']} 次），"
                 f"短退避 {backoff}s，保留 wake_pending")
        return True

    def _force_inject_after_threshold(
            self, state: dict, message: str, helm_agent: dict,
            guard_cfg: dict, pane: str, now: float,
            receipt_keys: set[str], verdict: dict) -> bool:
        """T226：累计 ≥ 阈值后最后一次 best-effort 清空并强制 prompt。

        安全硬门（未闭合审批）仍不注入；working/blocked/awaiting_approval
        已在 step 入口拦截。force 之后不得再以 content/unknown/clear-failed 拒绝。
        """
        if guard_cfg.get("focusedContentFallbackDryRun"):
            self._audit_agent_log(
                "content-force-dry-run", self.helm, force_after_60m=1,
                pane_id=pane, verdict=verdict.get("verdict"),
                reason=verdict.get("reason"),
                pending_age_seconds=self._pending_age(state, now),
                **self._content_meta(verdict))
            self.log("force 兜底 dry-run：只审计，不清空/不注入")
            return True
        retry_at = state.get("force_retry_at")
        if isinstance(retry_at, (int, float)) and now < float(retry_at):
            self._save_content_streak(state)
            self._audit_agent_log(
                "content-force-backoff", self.helm, pane_id=pane,
                remaining_seconds=int(float(retry_at) - now),
                pending_age_seconds=self._pending_age(state, now))
            return True
        if self._helm_has_pending_ask(helm_agent, now):
            self._save_content_streak(state)
            self._audit_agent_log(
                "content-force-abort", self.helm, pane_id=pane,
                reason="approval", pending_age_seconds=self._pending_age(state, now))
            return True
        # 最后一次 best-effort 清空，失败也不阻断强制注入。
        cleared, clear_meta = self._clear_input_attempts(pane, verify=False)
        try:
            prompted = bool(self.prompt(
                self.helm, crew_prompt_box.prefixed(message)))
        except Exception as exc:  # noqa: BLE001
            prompted = False
            self.log(f"强制注入异常：{type(exc).__name__}: {exc}")
        pending_age = self._pending_age(state, now)
        self._write_wake_file(message)
        self._audit_agent_log(
            "content-force-inject", self.helm, force_after_60m=1,
            verdict=verdict.get("verdict"), reason=verdict.get("reason"),
            degraded=bool(self._verdict_degraded(verdict)),
            cleared=cleared, pane_id=pane,
            clear_attempts=clear_meta.get("attempts"),
            screen_sample=(verdict.get("evidence") or {}).get("screen_sample"),
            pending_age_seconds=pending_age, prompted=prompted,
            **self._content_meta(verdict))
        if not state.get("force_notified_at"):
            state["force_notified_at"] = now
            self._save_content_streak(state)
            self._notify_logged(
                "guard 强制注入",
                f"wake_pending 持续 {pending_age}s 无法正常注入"
                f"（{verdict.get('reason') or verdict.get('verdict')}），"
                f"已执行最后一次清空并强制注入（cleared={cleared}, "
                f"prompted={prompted}）。",
                "force-inject")
        else:
            self._save_content_streak(state)
        if prompted:
            self.wake_prompt_this_round = True
            self._content_success(state, message, now, receipt_keys)
            self.log(f"累计 {pending_age}s 无法注入，强制注入成功")
            return True
        backoff = int(guard_cfg.get("degradedBackoffSeconds")
                      or DEFAULT_DEGRADED_BACKOFF_SECONDS)
        backoff = max(DEGRADED_BACKOFF_MIN, min(DEGRADED_BACKOFF_MAX, backoff))
        state["force_retry_at"] = now + backoff
        self._save_content_streak(state)
        self.log(f"强制注入失败，退避 {backoff}s 后重试，保留 wake_pending")
        return True

    @staticmethod
    def _pending_age(state: dict, now: float) -> int:
        first = state.get("first_blocked_at")
        if isinstance(first, (int, float)):
            return max(0, int(now - float(first)))
        return 0

    def _content_fallback_trigger(self, state: dict, message: str,
                                  helm_agent: dict, guard_cfg: dict,
                                  now: float, receipt_keys: set[str]) -> bool:
        count = int(state.get("count") or 0)
        pane = str(state.get("pane_id") or "")
        if guard_cfg.get("focusedContentFallbackDryRun"):
            if count == int(guard_cfg.get("focusedContentFallbackRounds")
                            or DEFAULT_CONTENT_FALLBACK_ROUNDS):
                self._audit_agent_log(
                    "content-fallback-dry-run", self.helm, count=count,
                    pane_id=pane)
                self.log("content 兜底 dry-run：达到阈值，只审计不动作")
            return False
        # 1) 先写 wake-file 保底（崩溃也留痕）；后续成功注入再删除。
        self._write_wake_file(message)
        # 2) 发送按键前复核审批硬门（T226：focused 不参与判定）。
        if self._helm_has_pending_ask(helm_agent, now):
            self._audit_agent_log(
                "content-fallback-abort", self.helm, count=count,
                pane_id=pane, reason="approval")
            self.log("content 兜底复核未过（审批），保留 guard.wake")
            return False
        retries = int(guard_cfg.get("focusedContentClearRetries") or 0)
        cleared = False
        verdict: dict = {}
        for attempt in range(retries + 1):
            started = time.monotonic()
            try:
                sent = bool(self.send_keys(pane, CONTENT_FALLBACK_CLEAR_KEYS))
            except Exception as exc:  # noqa: BLE001 - 按键失败 fail-closed
                sent = False
                self.log(f"content 兜底清空按键异常："
                         f"{type(exc).__name__}: {exc}")
            self._audit_agent_log(
                "content-fallback-clear", self.helm, attempt=attempt + 1,
                sent=sent, pane_id=pane,
                keys="+".join(CONTENT_FALLBACK_CLEAR_KEYS),
                elapsed_ms=int((time.monotonic() - started) * 1000))
            if not sent:
                break
            self.pause(0.5)
            verdict = self._content_sample()
            if verdict.get("verdict") == "empty":
                cleared = True
                break
            if verdict.get("verdict") == "unknown":
                break
        if not cleared:
            failures = int(state.get("clear_failures") or 0) + 1
            state["clear_failures"] = failures
            self._audit_agent_log(
                "content-clear-failed", self.helm, failures=failures,
                pane_id=pane, verdict=verdict.get("verdict"),
                reason=verdict.get("reason"),
                degraded=self._verdict_degraded(verdict),
                keys="+".join(CONTENT_FALLBACK_CLEAR_KEYS),
                screen_sample=(verdict.get("evidence") or {}).get(
                    "screen_sample"),
                **self._content_meta(verdict))
            self.log(f"content 兜底清空失败（第 {failures} 次）：不注入，"
                     "保留 guard.wake")
            if failures >= CONTENT_FALLBACK_MAX_FAILURES:
                self._content_pause(
                    state, "clear-failed", now,
                    backoff_seconds=guard_cfg.get("degradedBackoffSeconds"))
            else:
                self._save_content_streak(state)
            return True
        state["clear_failures"] = 0
        return self._content_prompt_after_clear(
            state, message, now, receipt_keys)

    def _content_prompt_after_clear(self, state: dict, message: str,
                                    now: float,
                                    receipt_keys: set[str]) -> bool:
        try:
            prompted = bool(self.prompt(
                self.helm, crew_prompt_box.prefixed(message)))
        except Exception as exc:  # noqa: BLE001
            prompted = False
            self.log(f"content 兜底注入异常：{type(exc).__name__}: {exc}")
        if prompted:
            self._content_success(state, message, now, receipt_keys)
            return True
        attempts = int(state.get("attempts") or 0) + 1
        state.update({"retry_pending": True, "attempts": attempts,
                      "last_at": now})
        self._audit_agent_log(
            "content-inject-failed", self.helm, attempts=attempts,
            pane_id=state.get("pane_id"), **self._content_meta({}))
        self.log(f"content 兜底注入失败（第 {attempts} 次）：保留 retry_pending，"
                 "下一轮绕过冷却重试")
        if attempts >= CONTENT_FALLBACK_MAX_FAILURES:
            self._content_pause(state, "inject-failed", now)
        else:
            self._save_content_streak(state)
        return True

    def _content_retry_inject(self, state: dict, message: str,
                              helm_agent: dict, guard_cfg: dict,
                              now: float, receipt_keys: set[str]) -> bool:
        """清空后的重试：不看 verdict，只 prompt 一次；不重复清空。"""
        focused, _reason = self._pane_focus_state(helm_agent)
        if focused is not True or self._helm_has_pending_ask(helm_agent, now):
            self._save_content_streak(state)
            return False
        try:
            prompted = bool(self.prompt(
                self.helm, crew_prompt_box.prefixed(message)))
        except Exception as exc:  # noqa: BLE001
            prompted = False
            self.log(f"content 兜底重试注入异常：{type(exc).__name__}: {exc}")
        if prompted:
            self._content_success(state, message, now, receipt_keys)
            return True
        attempts = int(state.get("attempts") or 0) + 1
        state.update({"retry_pending": True, "attempts": attempts,
                      "last_at": now})
        self._audit_agent_log(
            "content-inject-failed", self.helm, attempts=attempts,
            pane_id=state.get("pane_id"), retry=True)
        self.log(f"content 兜底重试失败（第 {attempts} 次）")
        if attempts >= CONTENT_FALLBACK_MAX_FAILURES:
            self._content_pause(state, "inject-failed", now)
        else:
            self._save_content_streak(state)
        return True

    def _content_success(self, state: dict, message: str, now: float,
                         receipt_keys: set[str]) -> None:
        self._save_content_streak(None)
        self.last_wake_at = now
        # P1-1：兜底注入成功即视为这批 helm 回执已送达，标 done 持久化，
        # 否则下一轮 _helm_wake_due 仍 due，会对同一 pending 重复 prompt。
        for key in receipt_keys:
            entry = self.unconsumed_woken.setdefault(key, {})
            entry.update({"via": "helm-receipt", "pending": False,
                          "done": True, "at": now, "skipLogged": False,
                          "deferReason": None})
        if receipt_keys:
            self._persist_unconsumed()
        try:
            (self.crew_dir / WAKE_FILE_NAME).unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            self.log(f"content 兜底成功但 guard.wake 删除失败：{exc}")
        self._audit_agent_log(
            "content-clear-inject", self.helm,
            count=state.get("count"), pane_id=state.get("pane_id"),
            receipt_keys=len(receipt_keys))
        self.log("content 兜底：清空输入并注入叫醒成功"
                 f"：{message.splitlines()[0] if message else ''}")

    def _content_pause(self, state: dict, reason: str, now: float,
                       *, backoff_seconds: int | None = None) -> None:
        """T226：连续清空/注入失败改为 300–600s 短退避，不再暂停 1h。

        退避后继续尝试；累计 1h 由 _force_inject_after_threshold 强制注入。
        """
        seconds = int(backoff_seconds or DEFAULT_DEGRADED_BACKOFF_SECONDS)
        seconds = max(DEGRADED_BACKOFF_MIN, min(DEGRADED_BACKOFF_MAX, seconds))
        state.update({
            "count": 0, "first_at": None, "last_at": now,
            "retry_pending": False, "attempts": 0,
            "degraded_backoff_until": now + seconds,
            "pause_reason": reason,
        })
        state.pop("paused_at", None)
        self._save_content_streak(state)
        self._audit_agent_log(
            "content-fallback-backoff", self.helm, reason=reason,
            pane_id=state.get("pane_id"), backoff_seconds=seconds,
            ttl_seconds=seconds)
        self._notify_logged(
            "guard 内容兜底短退避",
            f"连续 {CONTENT_FALLBACK_MAX_FAILURES} 次{reason}，已短退避 "
            f"{seconds}s（不再暂停 1h）；退避后继续尝试，累计 1h 强制注入。"
            "保留 guard.wake，请人工检查目标 pane。",
            "content-fallback-backoff")

    def _notify_logged(self, title: str, body: str, tag: str) -> bool:
        """通知并记一行结果（P2：横幅成功/失败事后可核验）。"""
        try:
            sent = bool(self.notify(title, body))
        except Exception as exc:  # noqa: BLE001 - 通知失败不阻断值守
            self.log(f"{tag} 通知失败：{type(exc).__name__}: {exc}")
            return False
        self.log(f"{tag} 通知结果：{'成功' if sent else '失败'}")
        return sent

    def _prompt_wake(self, message: str, verdict: dict | None = None) -> bool:
        """T226：注入叫醒并审计；成功即清零阻塞计时。"""
        try:
            prompted = bool(self.prompt(
                self.helm, crew_prompt_box.prefixed(message)))
        except Exception as exc:  # noqa: BLE001
            prompted = False
            self.log(f"输入区空注入异常：{type(exc).__name__}: {exc}")
        if verdict is not None:
            crew_prompt_box.audit(
                self.crew_dir, self.helm, verdict,
                "inject" if prompted else "inject_failed",
                {"entry": "guard", "role": "helm"})
        if prompted:
            self.wake_prompt_this_round = True
            self._content_reset("delivered")
            self.log(f"叫醒（输入区空，双采样通过，注入）："
                     f"{message.splitlines()[0]}")
        return prompted

    def _degraded_notify_once(self, target: str, now: float, body: str,
                              tag: str) -> bool:
        """T226 P2-4：同目标 600s 内只发一次升级通知，跨轮/跨重启持久。"""
        path = self.crew_dir / DEGRADED_NOTIFY_FILE
        data: dict = {}
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            data = {}
        last = data.get(target)
        if (isinstance(last, (int, float))
                and now - float(last) < DEGRADED_BACKOFF_MAX):
            return False
        data[target] = now
        try:
            crew_util.atomic_write_json(path, data)
        except OSError as exc:
            self.log(f"{DEGRADED_NOTIFY_FILE} 写入失败：{exc}")
        return self._notify_logged("guard 输入区判定不可信", body, tag)

    def _wake_input_box(self, message: str, helm_agent: dict,
                        now: float) -> str | None:
        """T226：只看输入区的叫醒判定（focused 仅审计）。

        返回 "prompt"（已注入）/ "wake-file"（不注入，调用方落 guard.wake）/
        None（开关关闭，调用方走旧口径直接 prompt）。
        """
        if not self.focused_empty_inject:
            return None
        verdict = self._focused_empty_verdict()
        # T228：缓存本轮判定，未消费回执求 defer 原因时复用（不重复读屏）。
        self.wake_input_verdict = verdict
        vstate = str(verdict.get("verdict") or "")
        degraded = self._verdict_degraded(verdict)
        if vstate == "empty":
            # T226 返工：degraded empty 同样视为输入为空，直接注入。
            return "prompt" if self._prompt_wake(message, verdict) else "wake-file"
        if vstate == "content" and not degraded:
            crew_prompt_box.audit(
                self.crew_dir, self.helm, verdict, "skip",
                {"entry": "guard", "role": "helm"})
            warning = crew_prompt_box.drift_warning(self.crew_dir, verdict)
            if warning:
                self.log(warning)
            self._notify_logged("guard 叫醒", message, "叫醒(输入区草稿)")
            self.log(f"叫醒（聚焦但不注入：输入区有可信草稿，"
                     f"{verdict.get('reason')}）：{message.splitlines()[0]}")
            return "wake-file"
        # degraded/unknown 不可信：审计 skip 后走清空复核兜底。
        crew_prompt_box.audit(
            self.crew_dir, self.helm, verdict, "skip",
            {"entry": "guard", "role": "helm", "degraded": True})
        pane = self._agent_pane(helm_agent)
        if self.content_fallback_dry_run:
            self._audit_agent_log(
                "content-degraded-dry-run", self.helm, pane_id=pane,
                verdict=verdict.get("verdict"),
                reason=verdict.get("reason"), degraded=degraded,
                **self._content_meta(verdict))
            return "wake-file"
        streak = self._load_content_streak()
        until = (streak or {}).get("degraded_backoff_until")
        if isinstance(until, (int, float)) and now < float(until):
            self._audit_agent_log(
                "content-degraded-backoff", self.helm, pane_id=pane,
                remaining_seconds=int(float(until) - now),
                reason=verdict.get("reason"), degraded=True)
            return "wake-file"
        cleared, clear_meta = self._clear_input_attempts(pane)
        if cleared and self._prompt_wake(message, verdict):
            return "prompt"
        self._audit_agent_log(
            "content-degraded-clear-failed", self.helm, pane_id=pane,
            cleared=cleared, verdict=verdict.get("verdict"),
            reason=verdict.get("reason"), degraded=True,
            clear_attempts=clear_meta.get("attempts"),
            screen_sample=(verdict.get("evidence") or {}).get("screen_sample"))
        self._degraded_notify_once(
            pane or self.helm, now,
            f"输入区读屏 degraded/unknown（"
            f"{verdict.get('reason') or vstate}），pane={pane}，"
            "清空兜底未通过，已保留 guard.wake；清空方法与 "
            "screen_sample 见 content-degraded-clear-failed 审计。",
            "degraded-wake-clear-failed")
        self.log(f"叫醒（输入区不可信且清空未通过："
                 f"{verdict.get('reason') or vstate}，写 guard.wake）："
                 f"{message.splitlines()[0]}")
        return "wake-file"

    def _wake(self, message: str, agents: list[dict],
              now: float | None = None) -> str:
        current = self.clock() if now is None else now
        helm_agent = next(
            (agent for agent in agents if str(agent.get("name") or "") == self.helm),
            None,
        )
        if helm_agent is not None:
            if self._helm_has_pending_ask(helm_agent, current):
                # 安全矩阵：注入会被权限对话框消费为「批准」，只通知不注入。
                self._write_wake_file(message)
                self._notify_logged("guard 叫醒", message, "叫醒(审批拦截)")
                self.log(
                    f"叫醒（helm 自身有未闭合审批，只写 guard.wake + 通知，不注入）："
                    f"{message.splitlines()[0]}")
                return "wake-file"
            outcome = self._wake_input_box(message, helm_agent, current)
            if outcome is not None:
                if outcome == "prompt":
                    return "prompt"
                self._write_wake_file(message)
                return "wake-file"
            # 开关关闭：保留旧口径（聚焦/未知保守落 wake-file，失焦直接注入）。
            focused, focus_reason = self._pane_focus_state(helm_agent)
            if focused is not False:
                self._write_wake_file(message)
                self._notify_logged("guard 叫醒", message, "叫醒(聚焦拦截)")
                state = ("总舵 pane 聚焦" if focused
                         else f"聚焦状态无法判定（{focus_reason}）")
                self.log(f"叫醒（{state}，写 guard.wake）："
                         f"{message.splitlines()[0]}")
                return "wake-file"

        try:
            prompted = bool(self.prompt(self.helm, message))
        except Exception as exc:  # noqa: BLE001
            prompted = False
            self.log(f"herdr agent prompt 异常：{exc}")
        if prompted:
            self.wake_prompt_this_round = True
            self.log(f"叫醒（herdr agent prompt {self.helm}）：{message.splitlines()[0]}")
            return "prompt"

        self._write_wake_file(message)
        self._notify_logged("guard 叫醒", message, "叫醒(prompt 失败回退)")
        self.log(f"prompt 失败，回退 guard.wake：{message.splitlines()[0]}")
        return "wake-file"

    def _round_prelude(self, now: float):
        """每轮前置：配置/巡检/清理，返回 (guard_cfg, rework, promises, agents, error)。"""
        guard_cfg = load_config(self.root)["guard"]  # 每轮重读（wakeMode 热切换）
        self._apply_wake_mode(guard_cfg)
        self._maintain_runtime(guard_cfg, now)
        self.wake_digest = guard_cfg.get("wakeDigest") is not False
        self.focused_empty_inject = guard_cfg.get("focusedEmptyInject") is True
        self.content_fallback_dry_run = (
            guard_cfg.get("focusedContentFallbackDryRun") is True)
        if "focusedEmptyInjectInvalid" in guard_cfg:
            raw = json.dumps(guard_cfg.get("focusedEmptyInjectInvalid"),
                             ensure_ascii=False)
            if raw not in self.focused_empty_invalid_logged:
                self.focused_empty_invalid_logged.add(raw)
                self.log(f"focusedEmptyInject 非法值 {raw}，按关闭处理")
        for key, label in (
                ("focusedContentFallbackInvalid", "按关闭处理"),
                ("focusedContentFallbackDryRunInvalid", "按 dry-run 处理")):
            if key not in guard_cfg:
                continue
            raw = json.dumps(guard_cfg.get(key), ensure_ascii=False)
            dedupe = f"{key}:{raw}"
            if dedupe not in self.focused_empty_invalid_logged:
                self.focused_empty_invalid_logged.add(dedupe)
                self.log(f"{key} 非法值 {raw}，{label}")
        rework = self._scan_rework()
        try:
            promise_drifts = self._scan_promise_drifts(now)
        except Exception as exc:  # noqa: BLE001 - 巡检失败不阻断值守
            self.log(f"承诺漂移巡检异常：{type(exc).__name__}: {exc}")
            promise_drifts = []
        self._consume_stale_wake(now)
        self._periodic_write(now)
        self._sync_handoff_registry()
        self._maybe_run_reaper()
        # 2.2.33/A4/FB-063：破坏性 git 操作观测（只观测不阻断；import 失败静默降级）。
        try:
            import crew_gitops
            crew_gitops.observe_once(self)
        except Exception as exc:  # noqa: BLE001 - 观测失败不影响值守
            self.log(f"gitops 观测异常：{type(exc).__name__}: {exc}")
        try:
            agents = self.list_agents()
        except Exception as exc:  # noqa: BLE001 - Herdr 故障时不误判“无在跑”
            self.log(f"herdr agent list 失败：{type(exc).__name__}: {exc}")
            error = {"error": str(exc), "woke": False, "rework": rework,
                     "promises": promise_drifts}
            return guard_cfg, rework, promise_drifts, [], error
        try:
            self._process_cleanup_queue(agents)
        except Exception as exc:  # noqa: BLE001 - 清理重试失败不阻断值守
            self.log(f"清理队列处理异常：{type(exc).__name__}: {exc}")
        return guard_cfg, rework, promise_drifts, agents, None

    def _collect_round(self, agents: list[dict], guard_cfg: dict, now: float) -> dict:
        """采集本轮 agent/待办/审批/未消费唤醒等事实到 ctx（不改叫醒判定）。"""
        self._ensure_ctx_read_restored()
        try:
            registry = self._dispatch_registry()
        except Exception as exc:  # noqa: BLE001 - 注册表不可读按既有 cwd 口径
            self.log(f"dispatch 注册表读取异常：{type(exc).__name__}: {exc}")
            registry = {}
        workers = [agent for agent in agents
                   if not self._excluded(agent) and self._in_scope(agent, registry)]
        active_workers = self._active_workers(registry, agents)
        running = [agent for agent in workers
                   if str(agent.get("agent_status")) == "working"]
        blocked = [agent for agent in workers
                   if str(agent.get("agent_status")) == "blocked"
                   and not is_probe_agent(agent)]
        self._track_agent_idle(workers, now)
        if not self.unconsumed_restored:
            self.unconsumed_restored = True
            self._restore_unconsumed()
        if not self.pending_edges_restored:
            self.pending_edges_restored = True
            self._restore_pending_edges()
        try:
            self._scan_unconsumed_wake(workers, now, all_agents=agents)
        except Exception as exc:  # noqa: BLE001
            self.log(f"未消费唤醒扫描异常：{type(exc).__name__}: {exc}")
        try:
            self._scan_stalled_workers(workers, registry, now)
        except Exception as exc:  # noqa: BLE001
            self.log(f"停滞检测异常：{type(exc).__name__}: {exc}")
        try:
            self._ctx_observe(agents, now)
        except Exception as exc:  # noqa: BLE001
            self.log(f"ctx 观测异常：{type(exc).__name__}: {exc}")
        try:
            self._capacity_check(now, agents)
        except Exception as exc:  # noqa: BLE001
            self.log(f"容量检查异常：{type(exc).__name__}: {exc}")
        claude_runs = self._claude_runs()
        blocked_since = self._track_blocked(now, blocked)
        stuck = self._detect_stuck(workers, now)
        stuck, residual_approvals = self._suppress_finished_stuck(agents, stuck)
        residual_keys = {
            f"{self._approval_label(entry)}|{entry.get('call_id') or '?'}"
            for entry, _status in residual_approvals}
        self._log_residual_approvals(residual_approvals)
        self._note_abnormal_call_ids(stuck)
        self._track_approvals(stuck, extra_active=residual_keys)
        approval_due, approval_repeat_due = self._approval_due(now, stuck, guard_cfg)
        backlog_warnings: list[str] = []
        pending, residual, paused = scan_todos(
            self.root, note=self.log, warn=backlog_warnings.append)
        self._log_backlog_warnings(backlog_warnings)
        for todo in residual:
            self.log(f"已完成 Phase 残留 [ ]（仅记日志）：{todo.label}")
        return {
            "workers": workers, "running": running, "blocked": blocked,
            "claude_runs": claude_runs, "blocked_since": blocked_since,
            "stuck": stuck, "approval_due": approval_due,
            "approval_repeat_due": approval_repeat_due,
            "pending": pending, "residual": residual, "paused": paused,
            "active_workers": active_workers,
        }

    def _update_signals(self, ctx: dict, guard_cfg: dict, now: float) -> None:
        """更新完成边沿/连续轮数/安静期/状态指纹（原 run_once 中段逻辑）。"""
        pending, running = ctx["pending"], ctx["running"]
        claude_runs, blocked, stuck = ctx["claude_runs"], ctx["blocked"], ctx["stuck"]
        working_keys = self._working_keys(running, claude_runs)
        seqs = {
            key: seq for agent in running
            if (key := self._blocked_key(agent))
            and isinstance(seq := agent.get("completion_seq"), int)}
        finished = self.prev_working - working_keys
        finished_seqs = {key: self.prev_completion_seq.get(key) for key in finished}
        # T86：同一 completion_seq 已叫过且该 worker 回执已全部标读 → 不重复叫。
        suppressed = {
            key for key in finished
            if (entry := self.woken_completion.get(key) or {})
            and entry.get("seq") == finished_seqs.get(key)
            and self._worker_receipts_all_read(key)}
        if suppressed:
            self.log(f"完成边沿已叫且回执已标读，跳过：{sorted(suppressed)}")
            finished -= suppressed
        # 完成后再出现同一 seq 的边沿时仍需可比对：保留历史 seq（T176：聚合窗口
        # 会让叫醒轮与边沿轮错开，中间轮无 finished 时不得清掉去重依据）。
        carry = {key: value for key, value in self.prev_completion_seq.items()
                 if key not in seqs}
        self.prev_completion_seq = {**carry, **seqs}
        fast_wake = bool(finished)
        self.prev_working = working_keys
        active_extra = self._active_extra_workers(ctx, running, pending, claude_runs)
        condition = guard_core.wake_condition(
            bool(pending), running, claude_runs, active_extra)
        self.consecutive = guard_core.next_consecutive(self.consecutive, condition)
        pending_idle = condition and not blocked and not stuck
        idle_wake_cfg = guard_cfg["idleWakeRounds"]
        helm_agent = self._find_agent(ctx["agents"], self.helm)
        helm_status = str(helm_agent.get("agent_status") or "") if helm_agent else ""
        idle_quiet = (not pending and not running and not claude_runs
                      and not active_extra
                      and not blocked and not stuck
                      and helm_status in ("idle", "done"))
        if idle_quiet:
            self.idle_quiet_rounds += 1
            if (idle_wake_cfg == 0
                    and self.idle_quiet_rounds % IDLE_HEARTBEAT_EVERY_ROUNDS == 0):
                self.log(f"存活心跳：安静 {self.idle_quiet_rounds} 轮（约 "
                         f"{self.idle_quiet_rounds * self.interval // 60} 分钟），"
                         f"状态无变化，值守在线")
        else:
            self.idle_quiet_rounds = 0
        buckets = self._activity_buckets(pending, ctx["paused"], working_keys,
                                         blocked, stuck, now)
        idle_state = self._read_idle_state()
        pending_notify = None
        if idle_state is None:
            self._write_idle_state(buckets, None)
        elif idle_wake_cfg == 0:
            idle_changes = self._bucket_diff(idle_state.get("buckets") or {}, buckets)
            # T104：补发队列与当前快照对齐，已完成/旧状态增量不重复带出。
            pending_notify = self._reconcile_notify(
                idle_state.get("pendingNotify"), idle_changes, buckets)
            self._write_idle_state(buckets, pending_notify)
        else:
            self._write_idle_state(buckets, None)
        self._prune_superseded_edges(working_keys)
        edge_owned = self._edge_owned()
        if edge_owned:
            edge_facts = {"finished": set(finished),
                          "finished_seqs": {key: finished_seqs.get(key)
                                            for key in finished}}
            due_edges: list[tuple[str, dict]] = []
            display_due_edges: list[tuple[str, dict]] = []
            fast_wake = False
        else:
            edge_facts = None
            self._queue_edges_pre_wake(ctx, fast_wake, finished, finished_seqs,
                                       now, guard_cfg)
            due_edges = self._due_pending_edges(now)
            display_due_edges = self._display_due_edges(
                due_edges, fast_wake, finished, finished_seqs,
                blocked, stuck, ctx["approval_due"])
        ctx.update({"working_keys": working_keys, "finished": finished,
                    "finished_seqs": {key: finished_seqs.get(key)
                                      for key in finished},
                    "fast_wake": fast_wake, "pending_idle": pending_idle,
                    "due_edges": due_edges,
                    "display_due_edges": display_due_edges,
                    "edge_facts": edge_facts,
                    "active_extra": active_extra,
                    "idle_wake_cfg": idle_wake_cfg, "idle_quiet": idle_quiet,
                    "pending_notify": pending_notify, "buckets": buckets})

    def _active_extra_workers(self, ctx: dict, running: list[dict],
                              pending: list, claude_runs: list) -> list[dict]:
        """T130：非 working 但在途的工位（后台 shell/未消费回执/排队任务/unknown）。

        只参与空闲判定，不改完成边沿与快速叫醒；同一集合只记一次日志（防刷屏）。
        """
        running_names = {key for agent in running if (key := self._blocked_key(agent))}
        active_extra = [
            worker for worker in (ctx.get("active_workers") or {}).get("workers", [])
            if worker.get("active")
            and worker.get("name") not in running_names
            and worker.get("name") != self.helm
        ]
        if active_extra and pending and not running and not claude_runs:
            signature = tuple(sorted(
                (str(worker.get("name") or ""),
                 ",".join(worker.get("reasons") or []))
                for worker in active_extra))
            if signature not in self.active_block_logged:
                self.active_block_logged.add(signature)
                detail = "；".join(
                    f"{worker.get('name')}（{','.join(worker.get('reasons') or [])}）"
                    for worker in active_extra[:5])
                self.log(f"在跑口径：{len(active_extra)} 个工位非 working 但在途，"
                         f"不判空闲：{detail}")
        elif not active_extra:
            self.active_block_logged.clear()
        return active_extra

    def _queued_prompt_agents(self) -> set[str]:
        """主队列与中断残留 inflight 的 agent 名（T111 round-3）。"""
        try:
            paths = list((self.crew_dir / "prompt-queue").iterdir())
        except OSError:
            return set()
        names: set[str] = set()
        for path in paths:
            name = path.name
            if name.endswith(".json"):
                names.add(path.stem)
            elif ".json.inflight-" in name:
                names.add(name.split(".json.inflight-", 1)[0])
        return names

    def _prompt_queue_files(self, name: str) -> list[Path]:
        base = self.crew_dir / "prompt-queue" / f"{name}.json"
        try:
            inflights = sorted(base.parent.glob(base.name + ".inflight-*"))
        except OSError:
            inflights = []
        return ([base] if base.is_file() else []) + inflights

    def _prompt_queue_state(self, path: Path, now: float) -> str:
        """队列状态：fresh / stale / empty / corrupt（P2-2/P2-4 前置校验）。"""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return "corrupt"
        messages = data.get("messages") if isinstance(data, dict) else None
        if not isinstance(messages, list):
            return "empty"
        valid = [item for item in messages
                 if isinstance(item, dict) and item.get("message")]
        if not valid:
            return "empty"
        try:
            fallback = path.stat().st_mtime
        except OSError:
            fallback = now
        for item in valid:
            ts = parse_iso_ts(item.get("ts"))
            if ts is None:
                ts = fallback
            if now - ts <= PROMPT_QUEUE_MAX_AGE_SECONDS:
                return "fresh"
        return "stale"

    def _flush_prompt_queues(self, agents: list[dict], finished: set[str],
                             now: float) -> None:
        """T111/FB-082：首报后重投排队派单。

        dispatch 对「start 窗口内、尚无成功 prompt」的新工位派单先入队；worker
        首报完成变 idle 后由 guard 调 `dispatch.py prompt --agent <n> --flush`
        走既有 ctx/聚焦/审批安全门重投。失败按 10 分钟重试，不每轮刷日志；
        过期/空/非法队列不自动投递（P2-2/P2-4：空清掉，过期转人工）。
        """
        queued = self._queued_prompt_agents()
        if not queued:
            return
        idle = {
            str(agent.get("name") or "") for agent in agents
            if str(agent.get("agent_status") or "") in ("idle", "done")
        }
        finished_names = {str(key) for key in finished
                          if not str(key).startswith("claude:")}
        for name in sorted((queued & idle) | (queued & finished_names)):
            if not name or name == self.helm:
                continue
            files = self._prompt_queue_files(name)
            if not files:
                continue
            try:
                signature = "|".join(
                    f"{path.name}:{path.stat().st_mtime_ns}:{path.stat().st_size}"
                    for path in files)
            except OSError:
                continue
            if self.prompt_flush_manual.get(name) == signature:
                continue
            # 有 inflight 残留：交给 dispatch 先恢复再投（at-least-once）；
            # 无则按主队列新鲜度决定是否自动重投。
            has_inflight = any(".inflight-" in path.name for path in files)
            if has_inflight:
                self.log(f"检测到中断残留 inflight，按 at-least-once 恢复"
                         f"（可能重复投递）：{name}")
            else:
                state = self._prompt_queue_state(files[0], now)
                if state == "empty":
                    files[0].unlink(missing_ok=True)
                    self.log(f"排队队列为空/非法，已清理：{name}")
                    continue
                if state == "stale":
                    self.prompt_flush_manual[name] = signature
                    self.log(f"排队派单已过期，转人工（{name}）：{files[0]}")
                    continue
            last = self.prompt_flush_last.get(name)
            if last is not None and now - last < PROMPT_QUEUE_FLUSH_RETRY_SECONDS:
                continue
            self.prompt_flush_last[name] = now
            try:
                code, output, error = self.dispatch(
                    self.root, ["prompt", "--agent", name, "--flush"])
            except Exception as exc:  # noqa: BLE001 - 单次失败不中断值守
                self.log(f"排队任务重投异常（{name}）：{type(exc).__name__}: {exc}")
                continue
            if code == 0:
                self.prompt_flush_manual.pop(name, None)
                self.log(f"排队任务已重投：{name}")
                continue
            detail = (error or output).strip().splitlines()
            reason = detail[0] if detail else f"退出码 {code}"
            if code == 2:
                self.prompt_flush_manual[name] = signature
                self.log(f"排队任务重投转人工（{name}，退出码 2）：{reason}")
            else:
                self.log(f"排队任务重投失败（{name}，退出码 {code}）：{reason}")

    def _build_reason(self, ctx: dict, now: float) -> tuple[str, list[dict]]:
        """reason 与 worker ctx 告警（ctx 告警在 reason 定型后追加）。"""
        reason_parts: list[str] = []
        blocked, stuck = ctx["blocked"], ctx["stuck"]
        if blocked:
            def _blocked_label(agent: dict) -> str:
                label = str(agent.get("name") or agent.get("pane_id") or "?")
                since = ctx["blocked_since"].get(self._blocked_key(agent))
                if since is None:
                    return label
                return f"{label}（已 blocked {int(max(0, now - since) // 60)} 分钟）"
            names = ", ".join(_blocked_label(agent) for agent in blocked)
            reason_parts.append(f"worker 卡住（blocked）：{names}")
        if stuck:
            detail = ", ".join(
                f"{self._approval_label(item)}（callId {item.get('call_id') or '?'}，"
                f"{self._approval_age(item) // 60} 分钟）{self._call_id_note(item)}"
                for item in stuck)
            reason_parts.append(f"worker 等待审批（awaiting_approval）：{detail}")
        if not reason_parts:
            if ctx["fast_wake"]:
                # T86：有回执时只报计数，细节去 inbox 查；T111/FB-082：无回执
                # 时点名工位，总舵据此读 pane 催办（不能只看 inbox 判 stale）。
                finished = ctx.get("finished") or set()
                names = sorted(str(key) for key in finished
                               if not str(key).startswith("claude:"))
                starts = self._worker_task_starts(set(names))
                no_receipt = [
                    name for name in names
                    if not self._worker_has_current_receipt(
                        name, starts.get(name))]
                if no_receipt:
                    reason_parts.append(
                        f"worker 完成待核收（{len(finished)} 条，"
                        f"无回执：{'、'.join(no_receipt)}）")
                else:
                    reason_parts.append(
                        f"worker 完成待核收（{len(finished)} 条）")
            elif ctx["pending_idle"] and self.consecutive >= 2:
                reason_parts.append(
                    f"有待办 {len(ctx['pending'])} 条且无在跑 worker"
                    f"（连续 {self.consecutive} 轮）")
        due_edges = ctx.get("display_due_edges") or []
        if due_edges:
            reason_parts.append(
                f"补发完成待核收（{len(due_edges)} 条）："
                f"{self._edge_names(due_edges)}")
        ctx_alerts = self._scan_worker_ctx(ctx["workers"], now)
        if ctx_alerts:
            for role_key, label in (
                    ("firstmate", "firstmate ctx 超阈值"),
                    ("worker", "worker ctx 超阈值（开工前口径，按 ctx）")):
                parts = []
                for item in ctx_alerts:
                    if item.get("role") != role_key:
                        continue
                    pane = str(item.get("pane") or "")
                    suffix = (f"（pane {pane}）"
                              if role_key == "worker" and pane else "")
                    parts.append(f"{item['name']} {item['ratio']:.0%}{suffix}")
                if parts:
                    reason_parts.append(label + "：" + "；".join(parts))
        return "；".join(reason_parts), ctx_alerts

    def _build_result(self, ctx: dict, reason: str, rework: list,
                      promises: list, now: float) -> dict:
        pending = ctx["pending"]
        plan_path = pending[0].plan if pending else ""
        if plan_path and not Path(plan_path).is_absolute():
            plan_path = str((self.root / plan_path).resolve())
        return {
            "pending": len(pending), "residual": len(ctx["residual"]),
            "running": len(ctx["running"]), "blocked": len(ctx["blocked"]),
            "blockedAges": self._blocked_ages(now, ctx["blocked"], ctx["blocked_since"]),
            "stuck": self._stuck_payload(ctx["stuck"]),
            "consecutive": self.consecutive,
            "backlogPaused": len(ctx["paused"]),
            "idleQuietRounds": self.idle_quiet_rounds,
            "idleWake": False, "woke": False, "reason": reason,
            "planPath": plan_path, "rework": rework, "promises": promises,
            "workers": [{"name": str(agent.get("name") or ""),
                         "status": str(agent.get("agent_status") or "")}
                        for agent in ctx["workers"]],
            "claudeRuns": ctx["claude_runs"],
        }

    def _handoff_gate(self, result: dict, ctx: dict, agents: list[dict],
                      guard_cfg: dict) -> bool:
        """handoff 检测 + 总舵缺失退出；True=本轮已收口（调用方直接返回）。"""
        handoff_phase = self._read_handoff().get("phase", "")
        try:
            handoff = self._check_handoff(agents)
        except Exception as exc:  # noqa: BLE001 - 交接检测失败不终止值守
            self.log(f"交接检测异常：{type(exc).__name__}: {exc}")
            handoff = {"action": "none"}
        result["handoff"] = handoff
        if self._track_helm_missing(agents, handoff_phase, guard_cfg):
            self._content_reset("handoff")
            result["guardExit"] = True
            result["helmMissingRounds"] = self.helm_missing_rounds
            return True
        if handoff.get("action") in ("started", "wait", "done"):
            # P1-2：换舵是明确 episode 边界，旧 helm 的 content streak 必须清零。
            self._content_reset("handoff")
            result["reason"] = handoff.get("reason", "")
            return True
        return False

    def _retro_gate(self, result: dict, ctx: dict, agents: list[dict],
                    now: float) -> bool:
        if ctx["blocked"] or ctx["stuck"]:
            return False
        retro_reason = self._retro_due(ctx["running"], result["handoff"])
        if not retro_reason:
            return False
        result["reason"] = retro_reason
        result["retro"] = True
        date = datetime.fromtimestamp(now).date().isoformat()
        event_id = f"retro:{date}"
        if "；" in retro_reason or "\n" in retro_reason:
            # 同日多类复盘：同类批次同键，类别变化才新 event。
            event_id += ":" + hashlib.sha256(
                retro_reason.encode("utf-8")).hexdigest()[:8]
        engine_result = self._active_engine_wake(
            event_id=event_id, reason="retro-due", message=retro_reason,
            agents=agents, now=now)
        outcome = str(engine_result.get("outcome") or "error")
        if outcome != "error":
            self._mark_retro_wake()
            self.last_wake_at = now
            result["woke"] = True
            # T140：早退通道送达后，本轮 fast_wake 边沿出队（否则永不再发）。
            if self._wake_delivered(outcome):
                self._drop_pending_keys(
                    self._fresh_edge_keys(ctx), "复盘叫醒通道已送达")
        return True

    def _idle_quiet_epoch(self, ctx: dict, now: float) -> int:
        """T233 M3：同一安静期稳定 epoch（持久化 guard.state.json，送达后清空）。"""
        state = self._read_idle_state() or {}
        epoch = state.get("idleQuietEpoch")
        if isinstance(epoch, (int, float)) and epoch > 0:
            return int(epoch)
        epoch = int(now)
        self._write_idle_state(
            ctx.get("buckets") or {}, ctx.get("pending_notify"),
            idle_quiet_epoch=epoch)
        return epoch

    def _idle_fallback_gate(self, result: dict, ctx: dict, agents: list[dict],
                            guard_cfg: dict, now: float) -> bool:
        if not (ctx["idle_wake_cfg"] > 0
                and self.idle_quiet_rounds >= ctx["idle_wake_cfg"]):
            return False
        cooldown = guard_cfg["wakeCooldownMinutes"] * 60
        if self.last_wake_at is not None and now - self.last_wake_at < cooldown:
            self.log(f"空闲兜底叫醒冷却中，跳过（连续安静 "
                     f"{self.idle_quiet_rounds} 轮）")
            return True
        backlog_rows = list(ctx["pending"]) + list(ctx["paused"])
        lines = [f"guard 空闲兜底：无待办且无在跑 worker，安静期已连续 "
                 f"{self.idle_quiet_rounds} 轮（约 "
                 f"{self.idle_quiet_rounds * self.interval // 60} 分钟），报平安。"]
        if backlog_rows:
            lines.append("Backlog 清单（不含已完成，前 20 条）：")
            lines.extend(f"- {todo.text}" for todo in backlog_rows[:20])
            if len(backlog_rows) > 20:
                lines.append(f"- …等 {len(backlog_rows)} 条")
        else:
            lines.append("Backlog 清单：无条目。")
        lines.append("如 Backlog 有可派/排队条目，请评估续派；否则无需动作。")
        freshness = self._freshness_note()
        if freshness:
            lines.append(freshness)
        lines.append("请接手编排。")
        epoch = self._idle_quiet_epoch(ctx, now)
        engine_result = self._active_engine_wake(
            event_id=f"idle-quiet:{epoch}", reason="idle-quiet",
            message="\n".join(lines), agents=agents, now=now)
        outcome = str(engine_result.get("outcome") or "error")
        if outcome != "error":
            self._write_idle_state(
                ctx.get("buckets") or {}, ctx.get("pending_notify"),
                idle_quiet_epoch=None)
        if self._wake_delivered(outcome):
            self._drop_pending_keys(
                self._fresh_edge_keys(ctx), "空闲兜底叫醒通道已送达")
        self.last_wake_at = now
        self.idle_quiet_rounds = 0
        result["woke"] = True
        result["idleWake"] = True
        result["idleQuietRounds"] = 0
        return True

    def _idle_change_gate(self, result: dict, ctx: dict, agents: list[dict],
                          guard_cfg: dict, now: float) -> bool:
        if not (ctx["idle_wake_cfg"] == 0 and ctx["idle_quiet"]):
            return False
        pending = ctx["pending_notify"]
        if pending and not isinstance(pending.get("epoch"), (int, float)):
            # T233 M3：同一批增量稳定 epoch；旧状态首见补写。
            pending["epoch"] = int(now)
            self._write_idle_state(ctx["buckets"], pending)
        message = self._idle_change_wake(
            agents, now, guard_cfg["wakeCooldownMinutes"] * 60,
            ctx["pending_notify"])
        if message is None:
            return False
        self._write_idle_state(ctx["buckets"], None)
        result["woke"] = True
        result["idleChangeWake"] = True
        return True

    def _main_owned(self) -> bool:
        """T233 M2：主 wake 是否由引擎接管。"""
        try:
            import crew_wake_main
            return crew_wake_main.owns(self.root)
        except Exception:  # noqa: BLE001
            return False

    def _main_engine_step(self, ctx: dict, agents: list, message: str,
                          reason: str, now: float, state: dict) -> str:
        import crew_wake_main
        return crew_wake_main.process(
            self, ctx=ctx, agents=agents, message=message, reason=reason,
            now=now, state=state)

    def _active_engine_wake(self, *, event_id: str, reason: str,
                            message: str, agents: list, now: float) -> dict:
        """T233 M3：4 处主动唤醒统一入口；未切 guard-main 时回退旧 `_wake`。"""
        state: dict = {}
        if self._main_owned():
            try:
                import crew_wake_main
                return crew_wake_main.process_active(
                    self, event_id=event_id, reason=reason, message=message,
                    agents=agents, now=now, state=state)
            except Exception as exc:  # noqa: BLE001 - 回退旧路径并留痕
                if state.get("injected"):
                    return {"action": "inject", "outcome": "prompt",
                            "injected": 1}
                self._main_engine_error(exc, now)
        outcome = "error"
        try:
            outcome = self._wake(message, agents, now)
        except Exception as exc:  # noqa: BLE001
            self.log(f"主动唤醒失败：{type(exc).__name__}: {exc}")
        return {"action": "inject" if outcome == "prompt" else "inbox",
                "outcome": outcome,
                "injected": 1 if outcome == "prompt" else 0}

    def _main_engine_error(self, exc: Exception, now: float) -> None:
        """异常审计+告警；调用方决定是否回退旧路径。"""
        self.log(f"主 wake 引擎异常：{type(exc).__name__}: {exc}")
        try:
            import crew_wake_main
            crew_wake_main.audit_error(self.crew_dir, exc, now)
            message = (f"主 wake 引擎异常（{type(exc).__name__}），"
                       "已回退旧路径")
            self._write_notification(message, receipt_required=True)
            self._notify_logged("guard 主 wake 引擎异常", message,
                                "main-engine-error")
        except Exception:  # noqa: BLE001
            pass

    def _unconsumed_owned(self) -> bool:
        """T233 M2：unconsumed 通道是否由引擎接管。"""
        try:
            import crew_wake_unconsumed
            return crew_wake_unconsumed.owns(self.root)
        except Exception:  # noqa: BLE001
            return False

    def _content_fallback_owned(self) -> bool:
        """T233 M2：content-fallback 是否由引擎接管。"""
        try:
            import crew_wake_content
            return crew_wake_content.owns(self.root)
        except Exception:  # noqa: BLE001
            return False

    def _content_engine_eligible(self, agent: dict) -> bool:
        """P1-3：复算 content 引擎本轮是否真会接管该目标（同 process 入口门）。

        仅凭配置 ≠ 本轮已处置；config 开关、目标身份、kind、status、pane
        任一不满足时，unconsumed 必须按原口径注入，不得被全局短路。
        """
        if not self._content_fallback_owned():
            return False
        if str(agent.get("name") or "").strip() != self.helm:
            return False
        guard_cfg = self.content_guard_cfg
        if guard_cfg is None:
            try:
                guard_cfg = load_config(self.root)["guard"]
            except Exception:  # noqa: BLE001 - 配置不可读按未接管
                return False
        if not (guard_cfg.get("focusedContentFallback")
                and self.focused_empty_inject):
            return False
        kind = str(agent.get("agent") or "").strip().lower()
        if kind not in (guard_cfg.get("focusedContentFallbackAgents") or ()):
            return False
        if str(agent.get("agent_status") or "") not in ("idle", "done"):
            return False
        # P2-1（content 复审）：本轮确有 helm 回执 due 才延后 unconsumed，
        # 避免两通道数据源短暂不一致时被全局短路。
        return bool(self._agent_pane(agent)) and self._content_receipt_due()

    def _content_receipt_due(self) -> bool:
        """content 引擎本轮是否有 helm 回执待叫醒（与 `_helm_wake_due` 同源）。"""
        try:
            registry = self._dispatch_registry()
            unread = [receipt for receipt in self._unread_inbox_receipts()
                      if str(receipt.get("kind") or "receipt")
                      != "notification"]
            receipts, _keys = self._helm_target_receipts(unread, registry)
            return bool(self._helm_wake_due(
                receipts, self.clock(), self._helm_wake_settings()))
        except Exception:  # noqa: BLE001 - 读失败按可接管（保守延后）
            return True

    def _content_engine_step(self, ctx: dict, guard_cfg: dict,
                             agents: list, reason: str,
                             ctx_alerts: list, now: float) -> bool:
        """引擎单轮处置；异常审计+ack 告警并视为已处置（不回退旧注入）。"""
        try:
            import crew_wake_content
            if not crew_wake_content.owns(self.root):
                return False
            result = crew_wake_content.process(
                self, ctx=ctx, agents=agents, reason=reason,
                ctx_alerts=ctx_alerts, now=now, guard_cfg=guard_cfg)
            return bool(result.get("handled"))
        except Exception as exc:  # noqa: BLE001 - 不得静默丢 content 兜底
            self.log(f"content 引擎异常：{type(exc).__name__}: {exc}")
            message = (f"content-fallback 引擎异常（{type(exc).__name__}），"
                       "本轮未处置，下轮重试")
            try:
                import crew_wake_edge
                crew_wake_edge.audit_event(self.crew_dir, {
                    "ts": now, "kind": "wake-engine-error",
                    "channel": "guard-content-fallback",
                    "event_id": "content-episode",
                    "error": type(exc).__name__})
                self._write_notification(message, receipt_required=True)
                self._notify_logged("guard content 引擎异常", message,
                                    "content-engine-error")
            except Exception:  # noqa: BLE001
                pass
            return True

    def _edge_owned(self) -> bool:
        """本轮统一门控：run_once 开头算一次，避免冷却边界一旧一引擎。"""
        cached = getattr(self, "_edge_owned_round", None)
        return cached if cached is not None else self._edge_owned_fresh()

    def _edge_owned_fresh(self) -> bool:
        """T233 M2：edge 通道是否由引擎接管；熔断期内回退旧路径。"""
        until = float(getattr(self, "_edge_circuit_until", 0) or 0)
        if until:
            if time.time() < until:
                return False
            self._edge_circuit_until = 0
            self.log("edge 引擎熔断恢复，重新接管")
        try:
            import crew_wake_edge
            return crew_wake_edge.owns(self.root)
        except Exception:  # noqa: BLE001 - 配置/模块异常按未接管
            return False

    def _edge_engine_step(self, ctx: dict, guard_cfg: dict,
                          agents: list, now: float) -> None:
        """T233 M2：edge 引擎每轮一次；熔断期与旧路径同门控，避免双处理。"""
        if not self._edge_owned():
            return
        try:
            import crew_wake_edge
            crew_wake_edge.process(self, ctx.get("edge_facts") or {},
                                   now, agents, guard_cfg)
            self._edge_error_streak = 0
        except Exception as exc:  # noqa: BLE001 - 引擎异常不得静默丢边沿
            self._edge_engine_error(exc, ctx)

    def _edge_engine_error(self, exc: Exception, ctx: dict) -> None:
        """异常：写审计 + ack 通知；连续 N 轮熔断回退旧路径（可恢复）。"""
        self._edge_error_streak = int(
            getattr(self, "_edge_error_streak", 0)) + 1
        self.log(f"edge 引擎异常：{type(exc).__name__}: {exc}")
        event_id = "edge-episode"
        try:
            seqs = ((ctx.get("edge_facts") or {}).get("finished_seqs") or {})
            if seqs:
                worker, seq = next(iter(seqs.items()))
                event_id = f"edge:{worker}|{seq}"
        except Exception:  # noqa: BLE001
            pass
        record = {"ts": time.time(), "kind": "wake-engine-error",
                  "channel": "edge", "event_id": event_id,
                  "error": type(exc).__name__}
        try:
            import crew_wake_edge
            crew_wake_edge.audit_event(self.crew_dir, record)
        except Exception:  # noqa: BLE001
            pass
        message = (f"edge 引擎异常（{type(exc).__name__}），"
                   "边沿保留待重试/回退旧路径")
        try:
            self._write_notification(message, receipt_required=True)
            self._notify_logged("guard 边沿引擎异常", message,
                                "edge-engine-error")
        except Exception:  # noqa: BLE001
            pass
        if self._edge_error_streak >= EDGE_ENGINE_ERROR_LIMIT:
            self._edge_circuit_until = time.time() + EDGE_ENGINE_CIRCUIT_SECONDS
            streak = self._edge_error_streak
            self._edge_error_streak = 0  # 恢复后重新计数，避免首次异常再熔断
            self.log(f"edge 引擎连续 {streak} 轮异常，"
                     f"熔断回退旧路径 {EDGE_ENGINE_CIRCUIT_SECONDS}s")
            try:
                import crew_wake_edge
                crew_wake_edge.audit_event(self.crew_dir, {
                    "ts": time.time(), "kind": "wake-engine-circuit-open",
                    "channel": "edge", "event_id": event_id,
                    "streak": streak})
            except Exception:  # noqa: BLE001
                pass

    def _shadow_guard_main(self, ctx: dict, reason: str, agents: list,
                           outcome: str) -> None:
        """T233 M1：主 wake 影子决策（旧动作完成后），只审计。"""
        try:
            import crew_wake_shadow_guard as shadow
            from crew_wake import PendingView
            state = shadow.settings(self.root)
            if not state.enabled:
                return
            helm_agent = next(
                (agent for agent in agents
                 if str(agent.get("name") or "") == self.helm), None)
            streak = self._load_content_streak() or {}
            blocked_at = streak.get("first_blocked_at")
            receipt_ids: list[str] = []
            registry_missing = False
            try:
                try:
                    registry = self._dispatch_registry()
                except Exception:  # noqa: BLE001
                    registry = {}
                    registry_missing = True
                unread = self._unread_inbox_receipts()
                _receipts, keys = self._helm_target_receipts(unread, registry)
                receipt_ids = sorted(keys)
            except Exception:  # noqa: BLE001 - 事实采集失败按空集合并标记
                receipt_ids = []
                registry_missing = True
            blocked_keys = [key for agent in (ctx.get("blocked") or [])
                            if (key := self._blocked_key(agent))]
            approval_keys = [key for entry in (ctx.get("approval_due") or [])
                             if (key := self._approval_key(entry))]
            status = str((helm_agent or {}).get("agent_status") or "unknown")
            verdict = self.wake_input_verdict
            vstate = str((verdict or {}).get("verdict") or "")
            if outcome == "prompt":
                legacy = "inject"
            elif (ctx.get("approval_due") or status in
                  ("working", "blocked", "awaiting_approval")):
                legacy = "inbox"
            else:
                legacy = ("wait-retry" if vstate in
                          ("content", "unknown", "degraded") else "inbox")
            ctx_value = (helm_agent or {}).get("ctx")
            shadow.main(
                self.root, self.crew_dir, target=self.helm,
                reason=reason or "guard-wake", agent_status=status,
                verdict=verdict,
                approval_open=bool(ctx.get("approval_due")),
                pending=PendingView(
                    attempts=int(streak.get("attempts") or 0),
                    first_blocked_at=(float(blocked_at)
                                      if isinstance(blocked_at, (int, float))
                                      else None)),
                edges=ctx.get("due_edges") or (),
                legacy_action=legacy,
                receipt_ids=receipt_ids, blocked_keys=blocked_keys,
                approval_keys=approval_keys, registry_missing=registry_missing,
                ctx=(int(ctx_value) if isinstance(ctx_value, (int, float))
                     else None),
                pane=self._agent_pane(helm_agent) if helm_agent else None,
                settings_obj=state)
        except Exception:  # noqa: BLE001 - 影子失败不得影响旧路径
            pass

    def _shadow_unconsumed(self, due: list[dict], helm_status: str) -> None:
        if not due:
            return
        try:
            import crew_wake_shadow_guard as shadow
            state = shadow.settings(self.root)
            if not state.enabled:
                return
            for receipt in due:
                rid = str(receipt.get("receipt_id")
                          or receipt.get("id") or "")
                if not rid:
                    continue
                shadow.unconsumed(
                    self.root, self.crew_dir, target=self.helm,
                    receipt_id=rid,
                    receipt_status=str(receipt.get("status") or "") or None,
                    agent_status=helm_status,
                    verdict=self.wake_input_verdict, settings_obj=state)
        except Exception:  # noqa: BLE001
            pass

    def _shadow_edges(self, edges: list[tuple[str, dict]],
                      outcome: str) -> None:
        try:
            import crew_wake_shadow_guard as shadow
            state = shadow.settings(self.root)
            if not state.enabled:
                return
            delivered = self._wake_delivered(outcome)
            for key, edge in edges:
                attempts = int(edge.get("attempts") or 0)
                # 失败路径旧逻辑已 +1；影子用输入快照，避免早一次 escalate。
                shadow_attempts = attempts if delivered else max(0, attempts - 1)
                if delivered:
                    legacy = "inject"
                elif attempts >= WAKE_EDGE_RETRY_MAX:
                    legacy = "inbox"  # 旧路径耗尽后弹出并落 inbox
                else:
                    legacy = "wait-retry"
                queued = edge.get("queuedAt")
                shadow.edge(
                    self.root, self.crew_dir, target=self.helm, key=key,
                    worker=str(edge.get("worker") or ""), seq=edge.get("seq"),
                    attempts=shadow_attempts,
                    verdict=self.wake_input_verdict,
                    legacy_action=legacy,
                    first_blocked_at=(float(queued)
                                      if isinstance(queued, (int, float))
                                      else None),
                    first_failure_at=(float(queued)
                                      if isinstance(queued, (int, float))
                                      else None),
                    settings_obj=state)
        except Exception:  # noqa: BLE001
            pass

    def _wake_or_skip(self, result: dict, ctx: dict, reason: str,
                      ctx_alerts: list[dict], guard_cfg: dict,
                      agents: list[dict], now: float) -> dict:
        blocked, stuck = ctx["blocked"], ctx["stuck"]
        cooldown = guard_cfg["wakeCooldownMinutes"] * 60
        blocked_due: list[dict] = []
        blocked_repeat_due = False
        if blocked or ctx["approval_due"]:
            if blocked:
                blocked_due, blocked_repeat_due = self._blocked_due(
                    now, blocked, guard_cfg["blockedRepeatMinutes"] * 60)
            if not blocked_due and not ctx["approval_due"]:
                self.log(f"卡住未到重复叫醒间隔，跳过叫醒：{reason}")
                return result
            if (not blocked_repeat_due and not ctx["approval_repeat_due"]
                    and self.last_wake_at is not None
                    and now - self.last_wake_at < cooldown):
                self.log(f"冷却中，跳过叫醒：{reason}")
                return result
        else:
            due_edges = ctx.get("due_edges") or []
            if not (ctx["pending_idle"] or ctx["fast_wake"]
                    or due_edges or ctx_alerts):
                return result
            if self.last_wake_at is not None and now - self.last_wake_at < cooldown:
                if not ctx["fast_wake"]:
                    self.log(f"冷却中，跳过叫醒：{reason}")
                return result
            heartbeat = guard_cfg["pendingHeartbeatMinutes"] * 60
            if (not (ctx["fast_wake"] or due_edges or ctx_alerts)
                    and self.last_pending_wake_at is not None
                    and now - self.last_pending_wake_at < heartbeat):
                self.log(f"pending 心跳未到间隔，跳过叫醒：{reason}")
                return result
        # T176 A1：普通叫醒入 5 分钟聚合缓冲；urgent 即时并清空缓冲。
        message = self._select_wake_message(
            ctx, reason, ctx_alerts, guard_cfg, bool(blocked), now)
        if message is None:
            return result
        woke_ok = True
        outcome = "error"
        # T233 M2：含 guard-main 时旧 `_wake`（含输入区判定）不执行，引擎单次
        # 决策；异常审计+告警后回退旧路径，已注入则不回退，避免双投递。
        if self._main_owned():
            state = {"injected": False}
            try:
                outcome = self._main_engine_step(
                    ctx, agents, message, reason, now, state)
            except Exception as exc:  # noqa: BLE001
                if state.get("injected"):
                    outcome = "prompt"
                else:
                    self._main_engine_error(exc, now)
                    try:
                        outcome = self._wake(message, agents, now)
                    except Exception as fallback:  # noqa: BLE001
                        self.log(f"叫醒失败：{type(fallback).__name__}: "
                                 f"{fallback}")
                        woke_ok = False
        else:
            try:
                outcome = self._wake(message, agents, now)
            except Exception as exc:  # noqa: BLE001
                self.log(f"叫醒失败：{type(exc).__name__}: {exc}")
                woke_ok = False
            self._shadow_guard_main(ctx, reason, agents, outcome)
        if woke_ok:
            seq_source = dict(ctx.get("finished_seqs") or {})
            seq_source.update(self._digest_consume_seqs)
            self._digest_consume_seqs = {}
            for key, seq in seq_source.items():
                if isinstance(seq, int):
                    self.woken_completion[key] = {"seq": seq, "at": now}
        # T47：待发边沿补发成功出队；注入失败按心跳重试，耗尽落 inbox 兜底。
        self._finish_pending_edges(
            ctx.get("due_edges") or [], outcome, now, guard_cfg)
        # T140：任一通道送达后出队——仅当正文确实覆盖本轮 fast_wake 边沿
        # （非 blocked/stuck/审批轮）；blocked/审批轮未到期的边沿留到 nextAt。
        if (self._wake_delivered(outcome)
                and not (blocked or stuck or ctx["approval_due"])):
            self._drop_pending_keys(
                self._fresh_edge_keys(ctx), "叫醒通道已送达")
        self.last_wake_at = now
        for agent in blocked_due:
            key = self._blocked_key(agent)
            if key:
                self.blocked_last_wake[key] = now
        for entry in ctx["approval_due"]:
            self.approval_last_wake[self._approval_key(entry)] = now
        if not blocked and not ctx["approval_due"]:
            self.last_pending_wake_at = now
        result["woke"] = True
        return result

    def _select_wake_message(self, ctx: dict, reason: str, ctx_alerts: list,
                             guard_cfg: dict, blocked: bool,
                             now: float) -> str | None:
        """T176 A1：选择叫醒正文；普通事件窗口未满返回 None（本轮暂不叫）。"""
        if blocked or ctx["approval_due"]:
            cleared = guard_wake_digest.clear(self.crew_dir, "urgent 叫醒优先")
            if cleared:
                self.log(f"urgent 叫醒优先，清空聚合缓冲 {cleared} 条")
            return self._wake_message(ctx, reason, ctx_alerts, now)
        window = int(guard_cfg.get(
            "wakeDigestMinutes", DEFAULT_WAKE_DIGEST_MINUTES))
        if window <= 0:
            return self._wake_message(ctx, reason, ctx_alerts, now)
        digest = self._digest_hold(ctx, reason, now, guard_cfg)
        if digest is None:
            self.log(f"叫醒聚合窗口内，暂不叫：{reason}")
        return digest

    def _digest_hold(self, ctx: dict, reason: str, now: float,
                     guard_cfg: dict) -> str | None:
        """T176 A1：普通叫醒入聚合缓冲；窗口未满返回 None，满返回 digest 正文。

        窗口内各轮的 finished_seqs 累积到 digest_finished_seqs，flush 时回写
        woken_completion（保持 T86 同 completion_seq 去重）。
        """
        window = int(guard_cfg.get(
            "wakeDigestMinutes", DEFAULT_WAKE_DIGEST_MINUTES)) * 60
        for key, seq in (ctx.get("finished_seqs") or {}).items():
            if isinstance(seq, int):
                self.digest_finished_seqs[key] = seq
        digest = guard_wake_digest.hold(
            self.crew_dir, [(reason, reason)], now, window)
        if digest is not None:
            self._digest_consume_seqs = dict(self.digest_finished_seqs)
            self.digest_finished_seqs.clear()
        return digest

    def _wake_message(self, ctx: dict, reason: str,
                      ctx_alerts: list[dict], now: float) -> str:
        """T86 追加（Captain 2026-11-29）：正文**恰好一句话**。

        只留 `guard 叫醒：<一句话原因>`；回执编号、操作指示、看板新鲜、
        「请接手编排」等固定尾巴一律删除，细节去 inbox（`ls --unread`）查。
        """
        return f"guard 叫醒：{reason}"

    def run_once(self) -> dict:
        now = self.clock()
        self.wake_prompt_this_round = False
        self.wake_input_verdict = None
        self.round_wake_owner = None
        self._edge_owned_round = self._edge_owned_fresh()
        guard_cfg, rework, promises, agents, error = self._round_prelude(now)
        if error is not None:
            return error
        self.content_guard_cfg = guard_cfg
        self._check_feedback_aging()
        ctx = self._collect_round(agents, guard_cfg, now)
        ctx["agents"] = agents
        ctx["guard_cfg"] = guard_cfg
        self._edge_engine_step(ctx, guard_cfg, agents, now)
        # T117：先归档过期/失联 pane 的告警，再进入本轮交接/扫描（本轮的活跃
        # pane 不会被误清；旧单文件在此迁移到结构化文件）。
        self._prune_ctx_alerts({
            self._agent_pane(agent) for agent in agents
            if self._agent_pane(agent)})
        self._update_signals(ctx, guard_cfg, now)
        self._flush_prompt_queues(agents, ctx["finished"], now)
        reason, ctx_alerts = self._build_reason(ctx, now)
        result = self._build_result(ctx, reason, rework, promises, now)
        if self._handoff_gate(result, ctx, agents, guard_cfg):
            return result
        if self._retro_gate(result, ctx, agents, now):
            return result
        if self._idle_fallback_gate(result, ctx, agents, guard_cfg, now):
            return result
        # T219：早退门之后、普通叫醒之前，每轮一次 content 采样/兜底。
        # 命中触发轮直接返回，避免同轮再走 _wake_or_skip 造成双注入。
        if self._content_fallback_owned():
            handled = self._content_engine_step(
                ctx, guard_cfg, agents, reason, ctx_alerts, now)
        else:
            handled = self._content_fallback_step(
                ctx, guard_cfg, agents, reason, ctx_alerts, now)
        if handled:
            result["contentFallback"] = True
            return result
        if not reason:
            self._idle_change_gate(result, ctx, agents, guard_cfg, now)
            return result
        return self._wake_or_skip(result, ctx, reason, ctx_alerts,
                                  guard_cfg, agents, now)

    def run_forever(self) -> None:
        while True:
            try:
                result = self.run_once()
            except Exception as exc:  # noqa: BLE001 - 单轮异常不终止值守
                self.log(f"轮次异常：{type(exc).__name__}: {exc}")
            else:
                # 2.2.34/13：连续找不到总舵达上限 → 正常返回（rc=0，
                # main 的 finally 释放 guard.lock）。
                if result.get("guardExit"):
                    return
            time.sleep(self.interval)


GUARD_EPILOG = """\
零参数长驻：helm 取配置 helm.agentName（缺省派生 helm-<project slug>），轮询默认
120s；--root/--helm/--interval 均可选，仅在排障或换舵后显式覆盖。

叫醒口径：有待办 + 无在跑 worker 连续 2 轮（在跑三源见 crew-workers.py：working
+ 后台 shell 在跑 + 未消费回执/在途任务；非 working 在途同样不算空闲）；完成差集边沿（FB-057①）——任一
worker 从 working 消失（探针排除）即叫醒核收（不要求全部转 idle/有待办；受
guard.wakeCooldownMinutes 全局冷却，默认 10 分钟；被吞边沿持久化待发队列
（guard.wake_queue.json），冷却期满补发一次（blocked/审批并存与早退通道同样先入队；
任一叫醒通道仅在正文覆盖时出队，blocked/审批轮未到期边沿留到 nextAt；重复叫醒轮
不受全局冷却门限制；补发前核对回执已消费则丢弃，无法判定照常补发但保留待再核），
interrupt 档注入失败按心跳重试、3 次后按通知契约落 helm inbox 兜底）；无回执
的完成在叫醒正文点名工位（总舵据此读 pane 催办），有回执只报计数；新工位排队
派单（<crew-dir>/prompt-queue）在 worker idle 后自动 `dispatch.py prompt --flush`
重投（失败 10 分钟重试）；中断残留 `.inflight-*` 在下次 flush 恢复并重投
（at-least-once，损坏转人工）；
blocked 与 awaiting_approval 单独叫醒；pending 真 idle 按
guard.pendingHeartbeatMinutes 心跳；helm 未读回执叫醒（T148/FB-096）：未读
status∈{done,blocked,captain} 的回执龄期 ≥ guard.helmReceiptWakeMinutes
（默认 5 分钟）时注入叫醒（附 ≤2KB 回执摘要，`guard.wakeDigest` 可关）；
按 receipt_id 成功一次即止，安全门延后保留 pending 下轮重试、无退避；
agent-log 记 wake-receipt / wake-receipt-defer / wake-receipt-clear；
空闲兜底（2.2.26 T63，2.2.31 改版）：idleWakeRounds=0（默认）为状态变化驱动——
仅兜底盲区两桶（Backlog 暂停 ⏸/⛔ 与排队到期）逐轮集合 diff（指纹落
<crew-dir>/guard.state.json），安静期（idle_quiet）下变化 → 下一轮叫醒一次只含
增量；无变化零叫醒（guard.log 每 30 轮存活心跳行）；被冷却吞掉的增量持久化、
冷却期满补发一次；⏸ 排队条目「今天 ≥ 文本中 YYYY-MM-DD」视为变化一次性叫醒。
pending/在跑/blocked/审批变化打断安静期、由既有通道承载（不进指纹）。idleWakeRounds>0
恢复旧口径：安静期连续 N 轮报平安 + Backlog 清单（不含已完成；可派/⏸/⛔ 全列）；
Backlog ⏸ 两态：含外部条件语义（待 Captain/待 C/留 Captain/待拍板/待评审/待授权/
待批/待定/等批准）→「⏸ 待外部」不计待办；其余 ⏸（排队/定时语义：待排期/下批/
待窗口/等排期/等窗口/等批 等）→「⏸ 排队」计入待办数据但不触发即时叫醒
（文本带阻塞列全文，供到期解析）；
在跑 worker = Herdr agent_status == working + `<crew-dir>/runs/` 存活注册 +
非 working 在途工位（后台 shell 在跑 / 未消费回执 / prompt-queue 在途；唯一实现
`crew_workers.py`，CLI `crew-workers.py --active`；读不到标 unknown 不默认 idle）
（`crew-claude.py run` 写入；死 pid/坏 JSON/缺 pid 忽略并记日志；存活注册需进程
身份/年龄核验，pid 复用按死处理并删除注册）；
排除总舵自身与 Captain*（按 agent 名）；blocked 判定排除测试探针（agent 名
s9-/probe-/test- 前缀，或 cwd 在 /tmp 下），真实 blocked 仍叫醒。cwd 隔离：统计
cwd 在本仓或 linked worktree（git worktree list --porcelain）内的 agent，以及
dispatch-agents.json 托管（按 pane/名字命中，role=helm 除外）的工位；外部项目
非托管 agent 忽略；cwd 缺失/不可解析时沿用旧口径包含。优先 herdr agent prompt <helm>；总舵 pane
聚焦时写 <crew-dir>/guard.wake + 通知。叫醒时执行 plan-status.py --check-fresh；
每 5 分钟顺带执行 plan-status.py --write。正常零 stdout，事件写 <crew-dir>/guard.log。

guard.wake 过期：首行 `generated_at: <ISO8601 Z>`（兼容旧格式裸 ISO 首行）；
超过 7200s 或首行无法解析的遗留 wake 在每轮开始时删除并记 guard.log（fail-safe），
新鲜文件保留不动；过期同时发 herdr 通知 + 按通知契约（kind=notification /
notification_id，可 notify --ack 闭环）落 helm inbox（带真实正文首行与生成
时间，同内容幂等去重）；wake 读写异常不中断值守。

blocked 年龄与重复叫醒：按 agent 身份（name，缺省 pane_id）记录首次 blocked 时间；
首次叫醒沿用 guard.wakeCooldownMinutes（默认 10，夹取 1–240）全局冷却；仍 blocked
且距该 agent 上次 blocked 叫醒 ≥ guard.blockedRepeatMinutes（默认 15，夹取 1–240）
再叫醒，不受全局冷却压制；累计 ≥ guard.blockedGraceMinutes（默认 30，夹取 1–240）
时叫醒消息提示「按 R6 处置（re-task / close / escalate），应关闭工位或升级
Captain」；guard 不自动关闭/杀 agent。配置位于 .planning/orchestration.json。

等待审批（awaiting_approval）：按 callId 配对 qoder run 日志
`[permission-ask] prompt/settle`；未闭合且年龄 ≥ guard.approvalWaitMinutes
（默认 15，夹取 1–240）叫醒，重复间隔 guard.approvalRepeatMinutes（默认 30，
夹取 1–240），≥ guard.approvalGraceMinutes（默认 60，夹取 1–240）附 A/B/C 处置
建议，≥ guard.approvalMaxAgeMinutes（默认 240，夹取 1–1440）停止重复并记日志。
安全矩阵：helm 自身有未闭合审批时只写 guard.wake + 通知、不注入；绝不向等待审批
的 worker pane 注入任何文本/按键；不自动 close。--once --json 输出 stuck 列表与年龄。
周期心跳：pending 且真 idle（无 working/blocked/awaiting_approval）时按
guard.pendingHeartbeatMinutes（默认 15，夹取 1–240）重复叫醒，受全局冷却约束；
与 blocked/awaiting_approval 同轮只发一条叫醒。

叫醒统一 inject（guard.wakeMode 仅接受 interrupt）：
每 120s 一轮，忙/安全门（working、审批中、聚焦且输入区非空、聚焦未知）不注入，
延后到下一轮；空闲即注入。旧值 notify/silent 与非法值按 interrupt 执行并记一次
迁移告警；blocked/等待审批恒注入，不受配置影响。注入附 ≤2KB 回执摘要
（`guard.wakeDigest=false` 仅回计数）；安全门延后保留 pending，下一轮重试，无冷却。

自动交接：每轮多源读取总舵 pane（recent×3 → visible → detection → recent，
总延迟 ≥4s；不可观测告警写 guard.ctxalert 并持久化计数）解析 `ctx`，兼容
`ctx (412k/1M)`、`ctx 75.4k/1M`（小数）、`ctx 62.3%`（百分比折算），多行取最后；
pane 先按 agent 名解析，名字缺失/漂移时回退 <crew-dir>/dispatch-agents.json
（按名或最近 role=helm 条目反查；关系不可解释或解析不到时 fail-safe 不动作）。
ctxWarn（默认 40%）写 <crew-dir>/guard.handoff phase=warn 并通知，此后每 +5%（50k）
或 30 分钟重提醒一次（文案带当前值与距交接线差值），同步 guard.wake 留痕；
ctxHandoff（默认 60%）一次性 `dispatch.py tab create` 新 tab（配置 helm.tabLabel
默认「总舵」）→ `start --name <继任>` → `prompt` → 首报后 close 旧 pane，确认旧 tab
无剩余 pane 后 close 旧 tab；guard.handoff 记录 oldTab/newTab（旧文件缺字段时只关旧 pane）；
总舵 tab 永不 split。旧舵按 handoff old 身份判定且不杀：working 时保持 started 等待；
继任缺失/blocked/unknown 或旧舵持续未收口连续 3 轮则记 phase=done result=failed + 通知人工，
不回落 pane split；失败通知带出 newPane/newTab：创建阶段失败按孤儿资源提示清理，
首报等待/旧舵收口失败提示保留待人工处置。继任已产出首报/回执（inbox 有 from=继任
的 done 回执或 handoff_read_bytes）即视为接手，采样 idle 不判未接手；blocked 继任
不据此关闭旧舵（保留 + 失败通知）；idle 属可达，不累计失败轮次，无首报长窗提醒
人工一次（P2-4）。交接完成（phase=done, result=ok）后继续监控继任总舵（handoff
new），不因 done 永久短路；done(result=failed) 先按 startedAt 基准的首报回执自愈
为 ok（并复位 attempted），否则对首报等待失败且失败继任已不在册时按 config helm
有界重试，最多 HANDOFF_MAX_RETRIES 次后停手等人工。
旧 tab 有剩余 pane/无法确认或关闭失败只记 note，由人工或 pane-audit --apply 兜底。
FB-045 反查：交接操作前以 oldPane 反查 pane/tab（pane list 权威、agent list 兜底）；
oldTab 缺失/不一致时以反查为准关闭并写回 handoff（tabCheck 字段记
mismatch / missing_handoff_tab），反查不到（pane/agent 消失）不按未验证 oldTab
操作——只关确认存在的 pane 或只报告。
残留回收：phase=done 后若 handoff old agent 仍在且非现役总舵，仅当 idle/done、
pane/tab 非现役、非聚焦、非白名单时经 dispatch 关 pane（tab 无剩余 pane 再关 tab）；
其余只记日志；每份 handoff 只尝试/记录一次（handoff reclaim 标记，重启不重复）。
周期回收（D-7）：每 REAPER_EVERY_ROUNDS（默认 15）轮调用
`crew-reaper.py --apply --json`；脚本不存在/失败只记 guard.log，不阻断值守。

周复盘兜底：仅当 feedback 复盘信箱 `待复盘` >0、无在跑 worker 且最近 retro 报告超期
（config retro.periodDays，默认 7，夹取 1–30）时叫醒，每日最多一次
（<crew-dir>/retro.wake 记 YYYY-MM-DD）；与普通待办叫醒分开判定。

总舵缺失收敛：连续 guard.helmMissingRounds（默认 3，夹取 1–60；非整数非法值
fail-safe 到 3 并记日志）轮找不到 --helm agent 时，guard.log 记「连续 N 轮未找到
总舵，值守退出」并以 rc=0 退出；任一轮找到即清零；guard.handoff phase 为
warn/started（换舵窗口）不累计、不退出，phase 缺失/done 正常累计。退出走正常
返回流程，guard.lock 由 main 的 finally 释放。

兜底建议：30–60 分钟 cron 只检查 guard 进程存活（如 pgrep -f crew-guard.py），
本脚本不自动创建 cron。
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crew-guard.py",
        description="编排值守：待办存在且无在跑 worker 时叫醒总舵（单实例，正常零输出）。",
        epilog=GUARD_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--root", help="目标仓根目录（默认：cwd 向上找 .planning）")
    parser.add_argument("--crew-dir", help="crew 运行时目录（默认 <git-common-dir>/crew）")
    parser.add_argument("--helm", help="总舵 herdr agent 名（默认读配置 helm.agentName 或派生）")
    parser.add_argument("--interval", type=int, default=120, help="轮询秒数（默认 120）")
    parser.add_argument("--once", action="store_true", help="只跑一轮（测试/人工抽查）")
    parser.add_argument(
        "--self-check", action="store_true",
        help="T227：只探测 guard 是否运行（锁判定；rc=0 存活，rc=1 未运行），"
             "供 watchdog/doctor 使用")
    parser.add_argument("--json", action="store_true",
                        help="配合 --once 输出 JSON"
                             "（crewDir/planPath/pending/workers/claudeRuns/stuck/"
                             "wake/handoff/rework）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.interval <= 0:
        print("error: --interval 必须为正数", file=sys.stderr)
        return 1
    root = resolve_root(args.root)
    crew_dir = Path(args.crew_dir) if args.crew_dir else default_crew_dir(root)
    if args.self_check:
        alive, detail, pid = guard_self_check(crew_dir)
        suffix = f" pid={pid}" if pid is not None else ""
        print(f"{'alive' if alive else 'not-running'}: {detail}{suffix}")
        return 0 if alive else 1
    try:
        lock = acquire_lock(crew_dir)
    except OSError as exc:
        print(f"error: 无法创建单实例锁：{exc}", file=sys.stderr)
        return 1
    if lock is None:
        return 0
    guard = Guard(
        root=root,
        crew_dir=crew_dir,
        helm=resolve_guard_helm(root, crew_dir, args.helm),
        interval=args.interval,
        list_agents=herdr_agents,
        prompt=herdr_prompt,
        notify=herdr_notify,
        run_status=run_plan_status,
    )
    try:
        if args.once:
            result = guard.run_once()
            if args.json:
                payload = {
                    "crewDir": str(crew_dir),
                    "planPath": result.get("planPath", ""),
                    "pending": result.get("pending", 0),
                    "workers": result.get("workers", []),
                    "claudeRuns": result.get("claudeRuns", []),
                    "stuck": result.get("stuck", []),
                    "wake": bool(result.get("woke")),
                    "handoff": result.get("handoff", {}),
                    "rework": result.get("rework", []),
                    "promiseDrifts": result.get("promises", []),
                }
                print(json.dumps(payload, ensure_ascii=False))
            return 0
        guard.run_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        lock.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
