"""Guard：值守循环核心对象（字段与 mixin 装配；自 crew-guard 迁入）。"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..core import prompt_box as crew_prompt_box
from .constants import DEFAULT_WAKE_DIGEST
from .content_gate import ContentGateMixin
from .ctx_state import CtxStateMixin
from .handoff import HandoffMixin
from .handoff_flow import HandoffFlowMixin
from .loop import LoopMixin
from .maintenance import MaintenanceMixin
from .observe import ObserveMixin
from .progress_patrol import ProgressPatrolMixin
from .runtime import (
    herdr_agents,
    herdr_notify,
    herdr_pane_send_keys,
    herdr_panes,
    herdr_process_info,
    herdr_prompt,
    herdr_tabs,
    run_dispatch,
    run_plan_status,
)
from .selfclean import SelfCleanMixin
from .signals import SignalsMixin
from .wake_gate import WakeGateMixin
from .wake_receipt import WakeReceiptMixin
from .worker_signals import WorkerSignalsMixin


@dataclass
class Guard(
    ObserveMixin, WorkerSignalsMixin, WakeReceiptMixin, ProgressPatrolMixin,
    HandoffMixin,
    CtxStateMixin, HandoffFlowMixin, SelfCleanMixin, SignalsMixin,
    MaintenanceMixin, ContentGateMixin, LoopMixin, WakeGateMixin,
):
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
    # T219：单次输入区判定（连续 content 采样）与强制清空按键（可注入便于单测）。
    prompt_box_state: Callable[[str], dict] = crew_prompt_box.prompt_box_state
    # T226：_wake 的双采样判定（可注入便于单测；None 用真实实现）。
    focused_verdict_fn: Callable[[str], dict] | None = None
    send_keys: Callable[[str, tuple[str, ...]], bool] = herdr_pane_send_keys
    # T130：pane 前台进程信息（在跑三源判定；可注入便于单测）。
    process_info: Callable[[str], dict] = herdr_process_info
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
    # T242：同轮多条 wake 写 guard.wake 时合并为一条摘要（run_once 内有效）。
    _round_wake_file_parts: list[str] | None = field(default=None, init=False)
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
    # T264/FB-155：blocked episode 重复 epoch——同一 blocked 状态每成功送达一次
    # 递增一代，供 wake 引擎生成新事件键，避免重复叫醒撞上已 resolved 的 episode。
    blocked_wake_epoch: dict[str, int] = field(default_factory=dict, init=False)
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
    # outbox 通知按 notification_id 文件幂等去重。
    # T140：消费判定「无法判定」日志按边沿去重，避免 blocked 持续时每轮刷日志。
    edge_unknown_logged: set[str] = field(default_factory=set, init=False)
    # T332：无在册归属回执日志上次记录时间（去重限频）。
    unmatched_receipts_logged_at: float | None = field(default=None, init=False)
    # T86：完成边沿去重——{worker: {seq, at}}；同一 completion_seq 已叫过且该
    # worker 回执已全部标读时不重复叫（进程内记忆；重启后无 prev_working 边沿）。
    woken_completion: dict[str, dict] = field(default_factory=dict, init=False)
    prev_completion_seq: dict[str, int] = field(default_factory=dict, init=False)
    # T278/RC1：完成边沿身份状态——每工位已发出的完成序号（不与旧 resolved 键
    # 撞键）、离开 working 后是否又回到 working（区分同工位二次完成）、
    # 连续非 working 确认计数（RC3 抖动滞回）与兜底单调 epoch。
    emitted_completion_seq: dict[str, int] = field(default_factory=dict, init=False)
    completion_rearmed: set[str] = field(default_factory=set, init=False)
    completion_candidates: dict[str, int] = field(default_factory=dict, init=False)
    completion_epoch: int = field(default=0, init=False)
    # T176 A1：聚合窗口内累积的 finished_seqs（flush 叫醒时回写 woken_completion）。
    digest_finished_seqs: dict[str, int] = field(default_factory=dict, init=False)
    _digest_consume_seqs: dict[str, int] = field(default_factory=dict, init=False)
    # T111/FB-082：排队派单重投上次尝试时间（防失败后每轮刷日志/刷子进程）。
    prompt_flush_last: dict[str, float] = field(default_factory=dict, init=False)
    # T111/P2-4：转人工的队列签名（mtime:size）；队列变化前不再自动重投。
    prompt_flush_manual: dict[str, str] = field(default_factory=dict, init=False)
    # P0/FB-032：flush 失败计数 {name: {signature,count,first,notified,escalated}}；
    # 首次写 helm inbox + 横幅，连续 3 次或 >600s 升级 Captain。
    prompt_flush_failures: dict[str, dict] = field(
        default_factory=dict, init=False)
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
