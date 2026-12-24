"""guard 域常量与编译正则（自 crew-guard 迁入）。"""

from __future__ import annotations

import re

from ..core import gitops as crew_gitops
from ..core import util as crew_util
from ..docmodel import plan_doc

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

# 交接启动前 progress 轮转保留条数（与 crew plan status --rotate 默认一致；显式常量便于审计）
ROTATE_KEEP = 10

PROBE_NAME_PREFIXES = ("s9-", "probe-", "test-")

DEFAULT_CTX_WARN = 0.55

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

# T341：无进度任务巡检（guard 每小时一轮；状态仅存 guard 去重，不是任务真源）。
DEFAULT_PROGRESS_PATROL_MINUTES = 60
PROGRESS_PATROL_MINUTES_MIN = 0
PROGRESS_PATROL_MINUTES_MAX = 1440
DEFAULT_PROGRESS_PATROL_STALE_MINUTES = 120
PROGRESS_PATROL_STALE_MINUTES_MIN = 5
PROGRESS_PATROL_STALE_MINUTES_MAX = 10080
DEFAULT_PROGRESS_PATROL_NEAR_DUE_HOURS = 24
PROGRESS_PATROL_NEAR_DUE_HOURS_MIN = 1
PROGRESS_PATROL_NEAR_DUE_HOURS_MAX = 168
PROGRESS_PATROL_STATE_FILE = "guard.progress-patrol.json"
PROGRESS_PATROL_MAX_ITEMS = 10

# T148/FB-096：helm 未读回执叫醒。回执龄期达到阈值才叫（避开正常回合间隙），
# T209：按 receipt_id 成功注入一次即止；pending 每轮重试，不设退避/冷却。
# done 龄期阈值可经 guard.helmReceiptWakeMinutes 覆盖；blocked/captain 固定
# 1 分钟（2.2.94 按 status 分级，不新增配置键）。
DEFAULT_HELM_RECEIPT_WAKE_MINUTES = 2

HELM_RECEIPT_WAKE_MINUTES_MIN = 1

HELM_RECEIPT_WAKE_MINUTES_MAX = 60

HELM_RECEIPT_WAKE_URGENT_MINUTES = 1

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
# T226 P2-4：degraded/unknown 升级通知独立去重（不污染 streak，也不因无 streak 重发）。
DEGRADED_NOTIFY_FILE = "guard.degraded-notify.json"

DEFAULT_CONTENT_FALLBACK = True

# T226：默认不做「按轮次提前清空草稿」；0 = 关闭，可信 content 等 1h 强制注入。
DEFAULT_CONTENT_FALLBACK_ROUNDS = 0

CONTENT_FALLBACK_ROUNDS_MIN = 3

CONTENT_FALLBACK_ROUNDS_MAX = 60

DEFAULT_CONTENT_CLEAR_RETRIES = 2

CONTENT_CLEAR_RETRIES_MAX = 3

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

# T332：无在册归属未读回执日志去重限频（秒）；避免每轮刷屏。
UNMATCHED_RECEIPT_LOG_SECONDS = 1800

UNCONSUMED_WAKE_TEMPLATE = (
    "[guard 未消费唤醒] 你名下有 {count} 项未消费回执/被拒派单：\n{items}\n"
    "请运行 `crew msg ls --unread` 消费并处置；"
    "被拒派单明细见 <crew>/agent-log.jsonl 的 result=refused 行"
    "（重投：`crew dispatch prompt --message-file <文件>`）。")

# T141：工位接单后停滞——done 且本任务无回执、completion_seq 连续
# STALL_MIN_SECONDS 未变（无新输出）交由引擎决策（重投/升级）。
STALL_MIN_SECONDS = 180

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

# T69②（2.2.28 Captain 口径，与 crew dispatch 同值同清单）：worker ctx 扫描阈值——
# >40% 收进 reason（唤醒只留原因，动作见 ctxalert/派单门）。helm 由 _excluded
# 排除；firstmate 纳入扫描（T169/FB-106），阈值读 helm.ctxWarn/helm.ctxHandoff
# （默认 0.55/0.60，`>=` 语义、等值先判 handoff），告警写独立 kind=firstmate_ctx。
WORKER_CTX_COMPACT = 0.40

WORKER_CTX_REBUILD = 0.60

# T192/FB-124：worker 开工前 ctx 预警线（可配 guard.preEditCtxWarn）。
DEFAULT_PRE_EDIT_CTX_WARN = 0.40

PRE_EDIT_CTX_WARN_MIN = 0.05

PRE_EDIT_CTX_WARN_MAX = 0.95

# T114/T253：ctx 未知告警——唯一来源是 statusline ctx 文件（不读屏）；缺失/过期/
# schema 非法按未知记录/告警、不自动动作。失败计数持久化 guard.state.json（跨重启
# 保留），触发条件满足任一即告警：连续 3 轮 / 最近 10 轮失败 ≥3 次 / 任一失败且
# 最后已知 ctx ≥ 阈值（临近交接线一次都不放过）。同 pane 30 分钟去重，恢复可读后复位。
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

# T114：55% 预警后每 +5%（50k）或 30 分钟重提醒一次，文案带当前值与距交接线差值。
CTX_WARN_REMIND_STEP_K = 50.0

CTX_WARN_REMIND_SECONDS = 1800

WAKE_FILE_NAME = "guard.wake"

DEFAULT_WAKE_TTL_SECONDS = 7200

# T47：被全局冷却吞掉的完成边沿入待发队列（持久化 crew 目录），冷却期满补发
# 一次；interrupt 档注入失败按心跳重试，WAKE_EDGE_RETRY_MAX 次仍失败落 inbox
# 兜底并停止重试。队列与过期升级状态独立落盘，避免与 guard.state.json 的
# 空闲指纹/未消费唤醒写路径互相覆盖。
WAKE_EDGE_RETRY_MAX = 3

# T111/FB-082：新工位排队派单的重投节奏（首报完成即 idle；失败后按该间隔重试）。
PROMPT_QUEUE_FLUSH_RETRY_SECONDS = 600

# T111/P2-4：排队派单自动重投的最长年龄；超龄降级人工，不重复投旧工单。
# 比首报窗口宽（1h），避免慢首报被误判过期。
PROMPT_QUEUE_MAX_AGE_SECONDS = 3600

# P0/FB-032：排队首单 flush 失败的 fail-loud 升级阈值（连续次数 / 首次失败时长）。
PROMPT_FLUSH_ESCALATE_FAILURES = 3

PROMPT_FLUSH_ESCALATE_SECONDS = 600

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

_promise_row_done = plan_doc.promise_row_done

_promise_row_paused = plan_doc.promise_row_paused

# T57：runtime 三栈；交接 start_args 按现役舵 runtime 组装（R2）
HANDOFF_RUNTIMES = ("qoder", "opencode", "claude")

# 2.2.32/T79/D：继任 helm 接手窗口 ctx 观测（只观测不叫醒）。15 分钟＝工程默认
# （无行为影响；标定素材 n=4 不足，样本 ≥10 后再随阈值一并复审走 D7——S6）。
# 窗口起点=guard.handoff doneAt（写出 phase=done 时补记）；样本落
# <crew>/guard.ctxobserve.jsonl（append-only，最小字段 ts/helm/ctx_k/phase）。
HANDOFF_CTX_OBSERVE_MINUTES = 15

CTX_OBSERVE_FILE = "guard.ctxobserve.jsonl"

utc_now = crew_util.utc_now

pid_alive = crew_util.pid_alive

# ctx 解析 / worktree roots 均为共享唯一实现（crew_util / crew_gitops）；
# 保留模块级名字供既有调用与测试使用。
parse_worktree_paths = crew_gitops.parse_worktree_paths

git_worktree_roots = crew_gitops.git_worktree_roots
