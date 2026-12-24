"""crew guard CLI：原 crew guard 参数/输出/退出码等价；子命令 night/watch/events/watchdog。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import default_crew_dir, resolve_root
from .engine import Guard
from .runtime import (
    acquire_lock,
    guard_self_check,
    herdr_agents,
    herdr_notify,
    herdr_prompt,
    resolve_guard_helm,
    run_plan_status,
)

_SUBCOMMANDS = ("patrol", "night", "watch", "events", "watchdog")


def _run_subcommand(name: str, rest: list[str]) -> int:
    if name == "patrol":
        from . import progress_patrol
        return int(progress_patrol.main(rest))
    if name == "night":
        from . import nightguard
        return int(nightguard.main(rest))
    if name == "watch":
        from . import watch
        return int(watch.main(rest))
    if name == "events":
        from . import events
        return int(events.main(rest))
    from . import watchdog
    return int(watchdog.main(rest))


GUARD_EPILOG = """\
零参数长驻：helm 取配置 helm.agentName（缺省派生 helm-<project slug>），轮询默认
120s；--root/--helm/--interval 均可选，仅在排障或换舵后显式覆盖。

叫醒口径：有待办 + 无在跑 worker 连续 2 轮（在跑三源见 crew workers：working
+ 后台 shell 在跑 + 未消费回执/在途任务；非 working 在途同样不算空闲）；完成差集边沿
（FB-057①）——任一
worker 从 working 消失（探针排除）即叫醒核收（不要求全部转 idle/有待办；受
guard.wakeCooldownMinutes 全局冷却，默认 10 分钟；被吞边沿持久化待发队列
（wake-state.json），冷却期满补发一次（blocked/审批并存与早退通道同样先入队；
任一叫醒通道仅在正文覆盖时出队，blocked/审批轮未到期边沿留到 nextAt；重复叫醒轮
不受全局冷却门限制；补发前核对回执已消费则丢弃，无法判定照常补发但保留待再核），
interrupt 档注入失败按心跳重试、3 次后按通知契约落 helm inbox 兜底）；无回执
的完成在叫醒正文点名工位（总舵据此读 pane 催办），有回执只报计数；未回执兜底
（T327）：离开 working（done/idle）且本任务无工作回执、输出未变 ≥180s 的 worker
自动补发「先按 R2 写回执（crew msg write）」提醒（最多 2 次，仍未响应升级一次；
首报不计、有工作回执/有排队派单/blocked·等待人工/编排角色/探针不催）；新工位排队
派单（<crew-dir>/prompt-queue）在 worker idle 后自动 `crew dispatch prompt --flush`
重投（失败 10 分钟重试）；中断残留 `.inflight-*` 在下次 flush 恢复并重投
（at-least-once，损坏转人工）；
blocked 与 awaiting_approval 单独叫醒；pending 真 idle 按
guard.pendingHeartbeatMinutes 心跳；helm 未读回执叫醒（T148/FB-096）：未读
status∈{done,blocked,captain} 的回执龄期按 status 分级（done ≥
guard.helmReceiptWakeMinutes，默认 2 分钟；blocked/captain 固定 1 分钟）
时注入叫醒（附 ≤2KB 回执摘要，`guard.wakeDigest` 可关）；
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
`crew_workers.py`，CLI `crew workers --active`；读不到标 unknown 不默认 idle）
（`crew claude run` 写入；死 pid/坏 JSON/缺 pid 忽略并记日志；存活注册需进程
身份/年龄核验，pid 复用按死处理并删除注册）；
排除总舵自身与 Captain*（按 agent 名）；blocked 判定排除测试探针（agent 名
s9-/probe-/test- 前缀，或 cwd 在 /tmp 下），真实 blocked 仍叫醒。cwd 隔离：统计
cwd 在本仓或 linked worktree（git worktree list --porcelain）内的 agent，以及
dispatch-agents.json 托管（按 pane/名字命中，role=helm 除外）的工位；外部项目
非托管 agent 忽略；cwd 缺失/不可解析时沿用旧口径包含。优先 herdr agent prompt <helm>；总舵 pane
聚焦时写 <crew-dir>/guard.wake + 通知。叫醒时执行 crew plan status --check-fresh；
每 5 分钟顺带执行 crew plan status --write。正常零 stdout，事件写 <crew-dir>/guard.log。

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
Captain」；guard 不自动关闭/杀 agent。配置位于 .crew/orchestration.json。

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

自动交接：每轮从 statusline ctx 文件读取总舵 ctx（T253：唯一来源，按 session/pane
精确匹配 + TTL，不读屏；文件缺失/过期/schema 非法一律未知；不可观测告警写
guard.ctxalert 并持久化计数）；pane 先按 agent 名解析，名字缺失/漂移时回退
<crew-dir>/dispatch-agents.json（按名或最近 role=helm 条目反查；关系不可解释或
解析不到时 fail-safe 不动作）。
ctxWarn（默认 55%）写 <crew-dir>/guard.handoff phase=warn 并通知/叫醒，此后每 +5%（50k）
或 30 分钟重提醒一次（文案带当前值与距交接线差值），同步 guard.wake 留痕；
ctxHandoff（默认 60%）一次性 `crew dispatch tab create` 新 tab（配置 helm.tabLabel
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
`crew reaper --apply --json`；脚本不存在/失败只记 guard.log，不阻断值守。

周复盘兜底：仅当 feedback 复盘信箱 `待复盘` >0、无在跑 worker 且最近 retro 报告超期
（config retro.periodDays，默认 7，夹取 1–30）时叫醒，每日最多一次
（<crew-dir>/retro.wake 记 YYYY-MM-DD）；与普通待办叫醒分开判定。

总舵缺失收敛：连续 guard.helmMissingRounds（默认 3，夹取 1–60；非整数非法值
fail-safe 到 3 并记日志）轮找不到 --helm agent 时，guard.log 记「连续 N 轮未找到
总舵，值守退出」并以 rc=0 退出；任一轮找到即清零；guard.handoff phase 为
warn/started（换舵窗口）不累计、不退出，phase 缺失/done 正常累计。退出走正常
返回流程，guard.lock 由 main 的 finally 释放。

任务进度巡检（T341；`crew guard patrol [--json]` 可随时只读查看同口径报告）：
每 `guard.progressPatrolMinutes`（默认 60，0=关闭，夹取 0–1440）检查活跃流
plan（Phase 非 complete，排除 portfolio/_archive/暂停⏸）的最后进展（流
progress.md 最新日期条目、plan/progress 文件 mtime 取最大）；超过
`guard.progressPatrolStaleMinutes`（默认 120=2h，两轮巡检窗，避开新建任务噪声，
夹取 5–10080）无进度列入报告；按 Phase `- 在途:` 的 `预计结束 MM-DD[ HH:MM]`
排序（逾期 → 临近逾期 `guard.progressPatrolNearDueHours` 默认 24h → 未来 → 无 ETA
最后），每条给流/阶段/最后进度/停滞时长/建议动作。到期每轮最多上报一次
（状态 `guard.progress-patrol.json` 持久化 lastRunAt/签名，重启不重复；有任务
才通知）：herdr 通知 + 按通知契约落 helm inbox（receipt_required），不注入、
不改变既有叫醒语义；Captain 决定延期用 `crew ops plan extend --flow <流>
--phase <阶段> --eta MM-DD [--reason ...]`（更新 `- 在途:` 预计结束 + Decisions
延期记录 #N + 刷新看板），完成/关闭用既有 `crew ops plan phase-status`/`crew ops
task cancel`。

兜底建议：30–60 分钟 cron 只检查 guard 进程存活（如 pgrep -f crew guard），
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
    parser.add_argument("--crew-dir", help="crew 运行时目录（默认主仓 .crew/runtime）")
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
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] in _SUBCOMMANDS:
        return _run_subcommand(raw[0], raw[1:])
    args = build_parser().parse_args(raw)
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
                    "progressPatrol": result.get("progressPatrol", {}),
                }
                print(json.dumps(payload, ensure_ascii=False))
            return 0
        guard.run_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        lock.close()
    return 0
