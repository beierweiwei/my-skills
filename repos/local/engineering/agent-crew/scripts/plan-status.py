#!/usr/bin/env python3
"""从 .planning/*/task_plan.md 派生进度看板（只读 .planning，标准库即可）。

用法:
    python3 scripts/plan-status.py            # 默认一屏摘要（同 --brief）
    python3 scripts/plan-status.py --board    # 打印 Markdown 全量看板
    python3 scripts/plan-status.py --write    # 渲染并写入看板文件（默认 docs/进度追踪.md，可配置）
    python3 scripts/plan-status.py --check-fresh
                                              # 校验看板是否落后于 plan/配置（过期列明来源并非零退出）
    python3 scripts/plan-status.py --lint [--strict]
                                              # create-time lint（Phase 标题/单 Status/Next Step/裸编号；
                                              # 另附内容卫生提醒：Next Step 超长/含 ✅ 或 [x]、
                                              # 🟡 无 owner、样板占位残留；默认只提醒 rc=0，
                                              # --strict 才把卫生提醒升为失败）
    python3 scripts/plan-status.py --lint --changelog CHANGELOG.md
                                              # 追加回填提醒（T151/FB-098）：Backlog 行未到终态
                                              # 但其 T-ID 已出现在 CHANGELOG 已发布版本段 →
                                              # 提示逐条回填状态；默认不扫，相对路径按 --root 解析
    python3 scripts/plan-status.py --brief    # 一屏摘要（≤40 行）：活跃流表（流/阶段/阶段完成数+健康/
                                              # 下一步/待 Captain）+ 待 Captain 摘要 + 今日变化
                                              # （progress 今日条目 ≤3 行）；只读不写
    python3 scripts/plan-status.py --reports  # 回执派生视图：每流一行（流/阶段/最新回执状态/
                                              # 结果摘要/待决策数）；inbox + plan 派生，只读不注入
    python3 scripts/plan-status.py --decisions
                                              # 待 Captain 决策清单（全量，复用「待 Captain」节）；
                                              # 只读，不新增数据源
    python3 scripts/plan-status.py --promises # 承诺视图（全量）：portfolio Backlog C 行逐行
                                              # 派生状态（已派/在跑/已实现/已验收/搁置/待派）
                                              # + 证据指针 + 最后更新；只读，不写回 C 行
    python3 scripts/plan-status.py --playbooks <path>
                                              # 剧本库结构校验：path 为文件或目录（目录取 *.md、
                                              # 跳过 README.md）；每剧本 ≥1 个 ### Phase N:，
                                              # 每 Phase 恰一行 **Status:** pending|in_progress|complete
    python3 scripts/plan-status.py --streams [--json] [--orphan-days N]
                                              # 流判定（active|orphan|uncertain）：Phase 非全完成或
                                              # 近 7 天 progress → active；全完成且最近活动超 N 天
                                              # （默认 30）→ orphan；只读
    python3 scripts/plan-status.py --selftest # 对当前 plan 跑一遍解析断言
    python3 scripts/plan-status.py --archive docs/历史/进度追踪-截至20260101.md --write
                                              # 一次性在看板头部写入归档链接（显式动作）
    python3 scripts/plan-status.py --digest
                                              # 交接摘要一屏（≤8KB，七部分）：brief + handover 摘要（含新鲜度告警）+
                                              # 未读回执 + guard.handoff + 待 Captain + 承诺 +
                                              # 未落盘决策；末尾 digest_bytes 机器测量；只读不写
    python3 scripts/plan-status.py --handover [--rotate-before-handover] [--keep N]
                                              # ≤49 行、≤8KB 交接摘要到 stdout（只读：Goal
                                              # ≤2 行/Next Step/活跃流一行/待 Captain ≤3 条+
                                              # 溢出/未处理通知/最近 3 条 progress 与完成/
                                              # 证据入口/看板新鲜；超限确定性截断并标注；
                                              # 预算封顶/超预算时另报封顶前原值，不低报必读）
                                              # --rotate-before-handover：先 apply 轮转 progress
                                              # 再输出摘要（T234，显式开关；rotate 正文不进摘要）
    python3 scripts/plan-status.py --rotate [--keep N] [--apply] [--rotate-scope SCOPE]
                                              [--entry-max-bytes B]
                                              # portfolio 三台账轮转（SCOPE=progress|task_plan|
                                              # feedback|all，缺省 progress 保持原行为）：默认
                                              # dry-run 只打印 before/after、保留区间与归档路径；
                                              # --apply 才写 `.planning/_archive/<台账>-<YYYYMMDD>.md`
                                              # （progress 按月分片 `<台账>-<YYYYMM>.md`）
                                              # （flock `.planning/.plan-rotate.lock` + 临时文件
                                              # + os.replace；只归档不删除）
                                              # progress：`## 自动驾驶里程` 节内 `- YYYY-MM-DD`
                                              # 块含缩进续行，保留最近 N 条与尾部非条目区块；
                                              # 无该节时（T234）通用兜底：`## YYYY-MM-DD` 小节
                                              # 到下一个 `## ` 标题、`- YYYY-MM-DD` 条目到下一个
                                              # 条目/空行边界；T229 保留集单条 >
                                              # --entry-max-bytes（默认 2KB）即截断为摘要，被截
                                              # 全文入归档（主文件只留摘要+指针）；
                                              # task_plan：`## 最近完成` 保留最近 N 条，已完成
                                              # Phase 只留标题/- plan:/- owner:/**Status:** 骨架，
                                              # Next Step/Backlog/Decisions/Deviation 永不动；
                                              # feedback：全文件 `| FB-` 表行（跳过围栏代码块）
                                              # 状态为已闭环/已改/已归档的移出，待复盘行永不归档

刷新时机：收口回执后立即 --write；guard 每 5 分钟 --write；
交接第 0 步 --write 后接 --check-fresh，再 --handover（必要时先 --rotate --apply）。
体量告警：--write 时 portfolio progress ≥40960 字节或 ≥100 条 → stderr 提示
「建议交接时 --rotate」（阈值见 PROGRESS_WARN_BYTES / PROGRESS_WARN_ENTRIES 常量）。

配置：`<仓根>/.crew/orchestration.json`（单一参数载体，键见 templates/project.config.json）。
可配置项：board.path / board.title / board.archive（空=不写归档链接行）/
portfolioMatch（portfolio 目录识别 glob）/ backlog.captainPrefix、agentPrefix（T/C 前缀分流，
T160 起待 Captain 只看状态列（末列）：done/accepted 优先（描述里的 ⏸ 不算）；
仅「状态列含 ⏸ 且非排队/定时」或「C 前缀未完成行」入选，待评审/待授权/⛔ 阻塞不入；
其余 T/N 等非 ⏸ → Backlog；T161 起看板「agent 待办」计数同走 backlog_doc.classify_status
（只计 pending/queued 桶，描述列 ⏸ 不参与；口语等排期/等窗口/等批 归排队））/
backlog.captainBlocks（T→C 阻塞映射）。
**兼容性**：配置文件不存在时全部取内置默认值；ROOT 解析顺序 = --root 参数
> 从 cwd 向上找含 .planning 的目录 > 脚本所在目录的上一级。

真源是各 plan 的 `### Phase N: Name` + `**Status:**`；本脚本不写 .planning。

剧本库校验（--playbooks）复用同一 Phase/Status 解析：Phase 必须位于 `## Phases`
节内且每剧本至少 1 个合法 `### Phase N:`；每 Phase 恰一行
`**Status:** pending|in_progress|complete`；Phase 条目只允许 `- [ ]` / `- [x]` /
`- owner:` / `- plan:` / `- 依赖:` / `- 在途:`；错误按 `rel:line: [rule] message` 输出（rc 1），路径不存在 rc 3。

看板布局（2.2.19 B「人类速读」）：现在状态一句（活跃流数/待立项数（无 plan、Backlog
承载，不计入活跃）/最差健康/待 Captain/今日变化）+ 健康图例一行（🟢 完成/🟡 进行中/
🔴 阻塞或偏差）+ 今日变化 ≤3 行 + 待 Captain 摘要
≤5 条（与流表前置，selftest 守护）+ 流表（流/阶段/
阶段完成数+健康/下一步一句话/待 Captain 数，与 --brief 同表头；排序＝活跃 → 待立项 →
已完成，已完成折叠为计数行，活跃/待立项不被体量上限挤出）+ 最近完成 ≤5 条 +
偏差/Backlog 计数 + 证据/plan 指针；不整段导出总舵 Next Step、业务链逐节点、各流 todo
与偏差/Backlog 明细（真源仍在各 plan，按指针 grep）；体量硬 ≤120 行/24KB，超限确定性
截断并给指针。todo 条目一律标准 md 语法：行首 `- [x]` / `- [ ]`；待 Captain 项
`- [ ] ⏸ 文字（待 Captain）`（⏸ 入文字，保持 checkbox 标准性）；状态灯口径
[x]✅ / [ ]🟡 / ⏸🔴。各流 plan 的 `## 业务链…` 节仍解析（chain 状态参与待 Captain
汇总与流表健康），但看板不再逐节点展开。
"""

from __future__ import annotations

import argparse
import contextlib
import fnmatch
import hashlib
import importlib.util
import io
import json
import os
import re
import stat
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from crew_paths import CrewPathsError, crew_dir  # noqa: E402
import crew_config  # noqa: E402  # helm.ctxWarn 默认值唯一来源
import plan_board  # noqa: E402  # 看板渲染
import plan_digest  # noqa: E402  # digest/摘要
import crew_util  # noqa: E402  # 原子写 / flock 唯一实现
import backlog_doc  # noqa: E402  # Backlog legacy 表状态解析唯一实现
import plan_doc  # noqa: E402  # plan 文档解析唯一实现
import plan_checks  # noqa: E402  # plan 结构 lint / 内容卫生唯一实现
from plan_checks import LintIssue  # noqa: E402

SCRIPT_ROOT = Path(__file__).resolve().parent.parent

PHASE_RE = plan_doc.PHASE_RE
STATUS_RE = plan_doc.STATUS_RE
STATUS_MARK_RE = plan_doc.STATUS_MARK_RE
PLAN_REF_RE = re.compile(r"^\s*-\s*plan:\s*`([^`]+)`")
# 派生看板源指纹（--check-fresh）：写入时把各 plan 内容哈希与配置哈希藏进 HTML 注释。
# v2（2.2.19 B）：看板结构升级为一屏速读（R-1 流表排序 / S1 健康图例）；旧 v1 看板在
# --check-fresh 下显式「过期」，--write 重渲后恢复新鲜。
BOARD_VERSION = "v2"
FINGERPRINT_RE = re.compile(r"^<!--\s*plan-sources:\s*(.*?)\s*-->$")
CONFIG_REL = ".crew/orchestration.json"
WRITE_HINT = "请运行 `python3 scripts/plan-status.py --write` 重刷看板"

# —— 交接瘦身（2.2.7）：--handover 摘要 / --rotate 归档 / --write 体量告警 ——
# rotate 归档集按条目时间戳排序决定（2.2.32/T77/FB-058）：日期 + 条目首行可解析的
# HH:MM（无时刻按 00:00；19:4x 等遮蔽写法不匹配，只按日期），同键按文件内相对顺序
# 稳定 tie-break；源文件保留最新 N 条、其余归档——与条目在文件中的行/块顺序无关
# （progress 约定最新在顶部，按块序切分会把最新条目归档、源文件反留最旧）。
# 阈值以常量落代码（--help 与模块 docstring 同步；单测直接构造边界夹具）：
#   progress ≥ PROGRESS_WARN_BYTES 字节或 ≥ PROGRESS_WARN_ENTRIES 条 → --write stderr 告警；
#   --handover 恒 ≤ HANDOVER_MAX_LINES 行且输出 ≤ HANDOVER_MAX_BYTES 字节（2.2.19：
#   Goal ≤2 行、活跃流一行/流、待 Captain 3 条+溢出、最近 progress 3 条；超限按
#   「最近完成 → 最近 progress → 活跃流条数 → portfolio Next Step → Goal」确定性截断并
#   追加「已截断，详情见 plan」）；--rotate 默认 dry-run；apply 走 flock + 临时文件 +
#   os.replace，只归档不删除。
HANDOVER_MAX_LINES = 49
HANDOVER_MAX_STREAMS = 8
HANDOVER_MAX_CAPTAIN = 3
HANDOVER_MAX_NOTIFICATIONS = 3
HANDOVER_RECENT = 3
# 交接预算（V2 / D-2 + S-1）：摘要（不含活跃流行）+ brief 一屏（--brief 同口径渲染）+
# 活跃流整行（流名/plan 路径/阶段/Next Step 首条 + 待 Captain 计数，S-1 起按整行字节
# 计入）+ feedback 待复盘命中（最多计 10 行）+ guard.handoff；整看板/整 plan 不整读、
# 不计入；超阈值只提示先摘要/grep。封顶/超预算时另输出封顶前原值（raw_total + 各分项
# 原值，B-1：不得让报告数字低于真实必读），handoff 原值过大给清理提示。
HANDOVER_MAX_BYTES = 8 * 1024  # S4：交接摘要 stdout 硬上限（必读预算 32KB 语义不变）
HANDOVER_BUDGET_BYTES = 32 * 1024
HANDOVER_BUDGET_HINT = (
    "- 超预算：先摘要/关键词 grep、写明只读段（Decisions/Deviation/Backlog 不整读），"
    "再按需定向补读")
HANDOVER_READONLY_NOTE = (
    "- 只读段：摘要 + brief + 活跃流一行（路径/阶段/Next Step 首条/待 Captain 计数）"
    " + feedback 待复盘命中 + handoff；看板与整 plan 不整读")
HANDOVER_STREAM_NEXT_STEP_MAX = 200  # 活跃流/portfolio Next Step 单条字符上限
HANDOVER_CAPTAIN_LINE_MAX = 120     # 待 Captain 单条标题字符上限
HANDOVER_GOAL_MAX_LINES = 2         # Goal 行数上限
HANDOVER_FIELD_CLIP = 200           # Goal/最近完成 单行字符上限
HANDOVER_PROGRESS_CLIP = 512        # 超限时最近 progress 单行字符上限
HANDOVER_STREAM_NAME_MAX = 60       # 活跃流名/阶段名单行字符上限
HANDOVER_FEEDBACK_MAX_LINES = 10    # feedback 待复盘命中最多计 10 行
HANDOVER_FEEDBACK_MAX_BYTES = 8 * 1024  # feedback 分项计入字节上限（A1：保证 total 可硬 ≤32KB）
HANDOVER_HANDOFF_WARN_BYTES = 4 * 1024  # guard.handoff 原值超过即提示先清理/精简再交接
# 封顶归因（B-1）：按实际被截分项动态表述，不再固定只归因 feedback。
HANDOVER_BUDGET_PART_NAMES = (
    ("feedback", "feedback 待复盘命中"),
    ("handoff", "handoff"),
    ("brief", "brief"),
    ("streams", "活跃流"),
    ("summary", "摘要"),
)
HANDOVER_TRUNCATED_MARK = "- …已截断，详情见 plan"
# —— 交接 digest（2.2.34 工单 01-B）：一条命令给全交接摘要，总 ≤8KB ——
# 五部分＝brief（速览）/ handover（摘要）/ 未读回执（inbox+游标）/ guard.handoff（phase+pid）/
# 待 Captain（数量+最近 3 条+指针）；各段独立字节封顶，合计硬 ≤DIGEST_MAX_BYTES；缺数据
# 降级标注、只读不写。角色模板 action 1 只读本输出，其余按编号/关键词 grep。
DIGEST_MAX_BYTES = 8 * 1024; BOOT_MAX_BYTES = 4 * 1024  # T182：BOOT 独立预算；整体 digest 仍 ≤8KB
DIGEST_BRIEF_MAX_BYTES = 2200
DIGEST_HANDOVER_MAX_BYTES = 2600
DIGEST_UNREAD_MAX_BYTES = 700
DIGEST_GUARD_MAX_BYTES = 400
DIGEST_CAPTAIN_MAX_BYTES = 1800
DIGEST_CAPTAIN_LINE_MAX = 60   # 待 Captain 单条一句（digest 详情）字符上限
DIGEST_CAPTAIN_DETAIL_MAX = 8  # 待 Captain 详情条数；超出列前 8 条 + 「其余编号」一行
DIGEST_PROMISE_MAX_BYTES = 400
DIGEST_SHOW = 3
DIGEST_HANDOVER_STREAMS = 3
DIGEST_RECEIPT_LINE_MAX = 100
DIGEST_TRUNCATED_MARK = "- …已截断，详情 grep plan"
DIGEST_DECISION_MAX_BYTES = 500
# 活跃流判定（S4）：Phase 非 complete 或 progress 近 N 天有记录；阈值用常量，
# 不新增配置键。
ACTIVE_PROGRESS_DAYS = 7
# S7：孤儿流判定——全部 Phase complete 且最近 progress（无则 plan mtime）超过 N 天。
STREAM_ORPHAN_DAYS = 30
STREAM_ORPHAN_DAYS_MIN = 1
STREAM_ORPHAN_DAYS_MAX = 365
# 新鲜度告警阈值：plan mtime 超过 N 天且 Next Step 未更新。
DIGEST_STALE_DAYS = 7
NEXT_STEP_TERMINAL_RE = re.compile(r"已收口|已发布并收口|已完成")
DECISION_PENDING_RE = re.compile(r"待确认|待 Captain|待 C|待拍板|未决|未落盘")
PROGRESS_TAIL_BYTES = 16384
PROGRESS_RECENT_WINDOWS = (PROGRESS_TAIL_BYTES, 65536, None)  # 头窗不足 3 条时逐级扩大
PROGRESS_SECTION = "自动驾驶里程"
PROGRESS_ENTRY_RE = re.compile(r"^- \d{4}-\d{2}-\d{2}")
PROGRESS_WARN_BYTES = 40960
PROGRESS_WARN_ENTRIES = 100
ROTATE_DEFAULT_KEEP = 10
# progress 归档保护：含下列标记的条目禁止归档，永远留在 live（未决事项不能随轮转消失）。
ROTATE_PROTECT_MARKERS = ("待 Captain", "未决", "⏸", "⚠")
# T229：rotate 对「保留集」单条瘦身——超过上限的条目截断为摘要，全文随归档落盘，
# 避免「只减条数、不减单条体量」（169KB→168.8KB）。默认每条约 2KB。
ROTATE_ENTRY_MAX_BYTES = 2048
ROTATE_ENTRY_MIN_BYTES = 512
ROTATE_TRIM_MARK = "…（全文见归档）"
ROTATE_SCOPES = ("progress", "task_plan", "feedback")
ROTATE_SCOPE_ALL = "all"
PROGRESS_NAME = "progress.md"
TASK_PLAN_NAME = "task_plan.md"
FEEDBACK_NAME = "feedback.md"
ARCHIVE_DIR = ".planning/_archive"
ROTATE_LOCK_REL = ".planning/.plan-rotate.lock"
# task_plan：`## 最近完成` 条目（`- [x]`/`- [ ]` + 缩进续行）保留文件前 N 条（最近在顶部）；
# 已完成 Phase 只留标题 + `- plan:`/`- owner:`/`- 依赖:`/`- 在途:` + `**Status:**` 骨架。
RECENT_DONE_SECTION = "最近完成"
PHASES_SECTION = "Phases"
_TASK_PLAN_ITEM_RE = re.compile(r"^- \[[ xX]\]")
_TASK_PLAN_SKELETON_RE = re.compile(r"^\s*-\s*(?:plan|owner|依赖|在途):\s*\S")
# feedback：轮转全文件 `| FB-` 表格行（跳过围栏代码块；真实台账存在追加在章节外的行）；
# 状态单元格精确命中闭环标记才归档，命中「待复盘」一律保留
# （即使去向/正文提到「已闭环」，未复盘条目永不移出）。
FEEDBACK_SECTION = "流程反馈"
FEEDBACK_PENDING_MARK = "待复盘"
# T231：已处理/已转单同样视为闭环（带去向即可归档；待复盘永远保留）。
FEEDBACK_CLOSED_MARKS = ("已闭环", "已改", "已归档", "已转", "已处理",
                         "已落地", "并入", "关闭")
_FEEDBACK_STATUS_RE = re.compile(
    r"^(待复盘|已闭环|已改|已归档|已转|已处理|已落地|并入|关闭)(?:\s.*)?$")
# T231：按年龄归档（默认 dry-run；--apply 才写）。
ARCHIVE_DONE_DEFAULT_DAYS = 30
ARCHIVE_DONE_DAYS_MAX = 3650
ARCHIVE_DONE_SCOPES = ("backlog", "feedback", "streams")
ARCHIVE_DONE_SCOPE_ALL = "all"
# T231 P1：完成与在途/阻塞标记同时命中时一律不归档（任一命中即保留）。
BACKLOG_ARCHIVE_HOLD_MARKS = ("在途", "working", "🔄", "blocked", "阻塞",
                              "待 Captain", "待 C", "留 Captain")
PORTFOLIO_ARCHIVE_SUBDIR = "_archive"
ARCHIVE_DONE_LOG = ".planning/_archive/cleanup-log.jsonl"

HEALTH_DONE, HEALTH_WIP, HEALTH_BLOCKED = "🟢", "🟡", "🔴"
# 看板「当前阶段」自动推导（S7-b1 缺陷1）：一律取 Phases 中首个 Status≠complete 的阶段名，
# 活跃期手工 ## Current Phase 不参与显示（防手工滞后误导）；全部 complete 时回落手工值作收口说明。
ALL_DONE_MARK = "全部完成"
# Deviation 生命周期（S7-b1 缺陷2）：行内任意列含「已解决」即视为已解决条目（与文档口径
# 「待决策列追加 已解决（YYYY-MM-DD）」一致——宽松子串匹配，覆盖文档定稿格式）；
# 看板默认只显示活跃行，节尾注折叠计数；health 偏差计数同步只数活跃行。
RESOLVED_MARK = "已解决"

# 业务链视图（S8-b1）：状态灯口径（Captain 2026-10-30 细化）[x]✅ / [ ]🟡 / ⏸🔴；
# todo 条目一律标准 md 语法（行首 - [x] / - [ ]；待 Captain 项 - [ ] ⏸ 文字（待 Captain））。
LIGHT_DONE, LIGHT_TODO, LIGHT_CAPTAIN = "✅", "🟡", "⏸"

# 内置默认 = 通用默认值（与 templates/project.config.json 保持一致；两者同源同改）。
DEFAULT_CONFIG: dict = {
    "portfolioDir": ".planning/portfolio",
    "board": {"path": "docs/进度追踪.md", "title": "进度追踪（派生看板）", "archive": ""},
    "portfolioMatch": "*portfolio*",
    "backlog": {"captainPrefix": "C", "agentPrefix": "T", "captainBlocks": {}},
}

# —— 看板人类可读（2.2.19 B）：一屏结构与体量上限（D-4）——
# 结构：现在状态一句 + 健康图例一行（S1）+ 今日变化 ≤3 行 + 待 Captain ≤5 条 +
# 流表（与 --brief 同表头；R-1 排序＝活跃 → 待立项 → 已完成，已完成折叠为计数行）+
# 最近完成 ≤5 条 + 偏差/Backlog 计数 + 证据/plan 指针；不整段导出 Next Step/业务链/明细。
# 体量：≤BOARD_MAX_LINES 行且 ≤BOARD_MAX_BYTES 字节；超限按行保留前缀 + 指针（确定性）。
BOARD_MAX_LINES = 120
BOARD_MAX_BYTES = 24 * 1024
BOARD_MAX_CAPTAIN = 5
BOARD_CAPTAIN_LINE_MAX = 120
BOARD_RECENT_MAX = 5
BOARD_RECENT_LINE_MAX = 160
BOARD_CELL_CLIP = 40
# 健康图例（S1）：与 Plan.health 口径一致（🟢 全完成 / 🟡 进行中 / 🔴 有偏差或阻塞）。
BOARD_HEALTH_LEGEND = "> 图例：🟢 完成 · 🟡 进行中 · 🔴 阻塞或偏差"

# —— --brief 一屏摘要（2.2.16 T44）：活跃流表 + 待 Captain 摘要 + 今日变化 ——
# 行数上限 40（流/待 Captain/今日变化各自截断并注溢出），单元格截断阈值见常量；
# 只读 .planning，不写文件；看板新鲜度与 lint 提醒各占一行。
BRIEF_MAX_LINES = 40
BRIEF_MAX_STREAMS = 8
BRIEF_MAX_CAPTAIN = 3
BRIEF_MAX_TODAY = 3
BRIEF_TODAY_SCAN = 20  # 今日变化最多回看的 progress 条目数（顶部最新）
BRIEF_NEXT_STEP_CELL_MAX = 60  # 表内「下一步」单元格字符上限
BRIEF_CAPTAIN_CELL_MAX = 120   # 待 Captain 摘要单行字符上限
BRIEF_TODAY_CELL_MAX = 120     # 今日变化单行字符上限
BRIEF_TABLE_HEADER = "| 流 | 阶段 | 阶段完成数/健康 | 下一步 | 待 Captain | 依赖 | 预计结束 |"
# 2.2.31 board-align：Phase 结构化字段——`- 依赖:` 整行文本 + `- 在途:` 行的
# 「预计结束 MM-DD」（容忍 `MM-DD HH:MM`）；lint 白名单与流表解析同口径。
STRUCT_DEPS_RE = re.compile(r"^-\s*依赖:\s*(.*)$")
STRUCT_ONGOING_RE = plan_doc.STRUCT_ONGOING_RE
ETA_FIELD_RE = plan_doc.ETA_FIELD_RE

# 2.2.26 T62-b：plan section 标题尾部括注归一——`## 最近完成（最近 5 条）` → 最近完成。
SECTION_PAREN_RE = re.compile(r"[（(][^）)]*[）)]\s*$")


def _normalize_section(title: str) -> str:
    """剥 section 标题尾部括注（全角/半角）并去空白；正文不受影响。"""
    return SECTION_PAREN_RE.sub("", title).strip()


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(root: Path) -> dict:
    """读 <root>/.crew/orchestration.json（兼容旧 .planning 只读）；缺失/损坏用默认。"""
    path = root / CONFIG_REL
    if not path.is_file() and (root / ".planning" / "orchestration.json").is_file():
        path = root / ".planning" / "orchestration.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return DEFAULT_CONFIG
    except ValueError:
        # 建议10：损坏配置显式警告（stderr，不污染看板输出），不再静默降级
        print(f"[警告] 配置文件损坏（{path}），已用内置默认值；请修复或删除后重跑。",
              file=sys.stderr)
        return DEFAULT_CONFIG
    if not isinstance(data, dict):
        print(f"[警告] 配置文件格式异常（{path}，应为 JSON 对象），已用内置默认值；请修复后重跑。",
              file=sys.stderr)
        return DEFAULT_CONFIG
    return _deep_merge(DEFAULT_CONFIG, data)


def resolve_root(explicit: str | None) -> Path:
    """--root 参数 > 从 cwd 向上找含 .planning 的目录 > 脚本目录的上一级。"""
    if explicit:
        return Path(explicit).resolve()
    cur = Path.cwd().resolve()
    for candidate in [cur, *cur.parents]:
        if (candidate / ".planning").is_dir():
            return candidate
    return SCRIPT_ROOT


@dataclass
class Plan:
    path: Path
    root: Path
    title: str = ""
    phases: list[tuple[str, str]] = field(default_factory=list)
    sections: dict[str, list[str]] = field(default_factory=dict)
    chain: list[tuple[str, str, str]] = field(default_factory=list)  # (节点, done|todo|captain, 说明)
    deviations: int = 0

    @property
    def rel(self) -> str:
        return self.path.relative_to(self.root).as_posix()

    @property
    def complete(self) -> int:
        return sum(1 for _, s in self.phases if s == "complete")

    @property
    def total(self) -> int:
        return len(self.phases)

    @property
    def health(self) -> str:
        if self.deviations or "blocked" in self.path.read_text(encoding="utf-8").lower():
            return HEALTH_BLOCKED
        if self.total and self.complete == self.total:
            return HEALTH_DONE
        return HEALTH_WIP


def _tables(lines: list[str]) -> list[list[str]]:
    return plan_doc.parse_tables(lines)


def _row_resolved(row: list[str]) -> bool:
    """Deviation 行内任意列含「已解决」即命中（宽松子串，兼容文档定稿的已解决（YYYY-MM-DD））。"""
    return any(RESOLVED_MARK in c for c in row)


def _agent_todo_rows(rows: list[list[str]],
                     cap_prefix: str | None) -> list[list[str]]:
    """agent 可执行待办行（T161/FB-103）：状态列 canonical 分类，只计 pending/queued 桶。

    描述列的 ⏸ 不参与判定；done/accepted 优先排除，external/blocked/review 不计；
    C 前缀行归 Captain 不计数。plan_board 计数与 selftest 共用（禁止另写一套）。
    未知 ⏸（classify→paused(scheduled) 但 is_queued_or_scheduled=False，如「⏸ 视情况」）
    归待 Captain 单侧，不计数——与 _row_is_captain 互斥，避免同一行双计。
    """
    out: list[list[str]] = []
    for row in rows:
        if len(row) < 5 or (cap_prefix and row[0].startswith(cap_prefix)):
            continue
        status = backlog_doc.classify_status(row[-1])
        if (status == backlog_doc.PAUSED_SCHEDULED
                and not backlog_doc.is_queued_or_scheduled(row[-1])):
            continue
        bucket = backlog_doc.bucket_of(status)
        if bucket in (backlog_doc.BUCKET_PENDING, backlog_doc.BUCKET_QUEUE):
            out.append(row)
    return out


def _row_is_captain(row: list[str], cap_prefix: str | None = None) -> bool:
    """待 Captain 判定（T160/FB-102）：只看状态列（末列），done/accepted 优先。

    - 终态（✅/已完成/已验收/已归档等）一律不入选，即使描述含 ⏸ 或 ID 带 C 前缀；
    - cap_prefix 给定时（portfolio Backlog），该前缀未完成行视为待 Captain；
    - 其余仅当状态列含 ⏸ 且未命中排队/定时词才入选（未知 ⏸ 默认 Captain 侧）。
      待评审/待授权/待 Captain 批、⛔ 阻塞均不入选（blocked 有独立桶）。"""
    if len(row) < 2:
        return False
    status_cell = row[-1]
    text = status_cell.replace("**", "").strip()
    canonical = backlog_doc.classify_status(status_cell)
    if canonical in backlog_doc.TERMINAL:
        return False
    if cap_prefix and row[0].startswith(cap_prefix):
        return True
    if "⏸" not in text:
        return False
    return not backlog_doc.is_queued_or_scheduled(status_cell)


def _todo_mark(text: str) -> str:
    """业务链状态列 todo 三元判定：[⏸] 或裸 ⏸（b2 文档定稿单值简写，S8R B1-fix）→captain、
    [x]/[X]→done、其余（含 [ ] 与非标写法）→todo。第三态两形态等价；
    裸 ⏸ 仅整格单值时命中（strip 相等），说明列/混合文本不参与判定故无误伤。"""
    if "[⏸]" in text or text.strip() == "⏸":
        return "captain"
    if "[x]" in text.lower():
        return "done"
    return "todo"


def _parse_chain(sections: dict[str, list[str]]) -> list[tuple[str, str, str]]:
    """业务链表解析（S8-b1）：节名含「业务链」即命中（兼容「业务链节点（…）」带后缀形态）；
    列按位置取（节点/状态/说明），列头名不参与解析（「说明」/「目标完成状态说明」均兼容）；
    状态列为准（说明列内嵌标记不翻转节点状态），缺说明列记空串，链序=表序。"""
    for name, lines in sections.items():
        if "业务链" not in name:
            continue
        chain = []
        for row in _tables(lines):
            if len(row) < 2:
                continue
            chain.append((row[0], _todo_mark(row[1]), row[2] if len(row) >= 3 else ""))
        return chain
    return []


def _todo_lights(text: str) -> str:
    """文本内 todo 三元标记转状态灯（[x]✅ / [ ]🟡 / [⏸]⏸），与图例口径一致。"""
    return (text.replace("[⏸]", LIGHT_CAPTAIN)
                .replace("[x]", LIGHT_DONE)
                .replace("[X]", LIGHT_DONE)
                .replace("[ ]", LIGHT_TODO))


def _cap_suffix(text: str) -> str:
    """待 Captain 项后缀：文字已含「待 Captain / 待 C」指引则不重复补注。"""
    return "" if ("待 Captain" in text or "待 C" in text) else "（待 Captain）"


def _todo_line(line: str) -> str:
    """todo 行转标准 md 语法：行首 - [x] / - [ ]；- [⏸] 转 - [ ] ⏸ 文字（待 Captain）；
    非 todo 行原样（兼容超集）。"""
    m = re.match(r"^-\s*\[(x|X| |⏸)\]\s*(.+)$", line.strip())
    if not m:
        return line.strip()
    mark, body = m.group(1), m.group(2).strip()
    if mark in ("x", "X"):
        return f"- [x] {body}"
    if mark == "⏸":
        return f"- [ ] ⏸ {body}{_cap_suffix(body)}"
    return f"- [ ] {body}"


def _next_step_lines(plan: Plan) -> list[str]:
    """流 plan Next Step 节的非空行（保持行序，供分节 todo 渲染）。"""
    return [l.strip() for l in plan.sections.get("Next Step", []) if l.strip()]


_DONE_STEP_RE = re.compile(r"^(?:-\s*\[[xX]\]\s*|-\s*✅\s*|✅\s*)")


def _pick_next_step(lines: list[str]) -> tuple[str, int]:
    """S5：Next Step 只取未完成首条（跳过 `- [x]`/`- ✅`/行首 `✅` 已完成项，
    容忍缩进与空行）；返回 (显示文本, 已完成折叠计数)。全完成/空返回 ("—", n)。"""
    done = 0
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if _DONE_STEP_RE.match(line):
            done += 1
            continue
        return _todo_line(line), done
    return "—", done


def _next_step_pick(plan: Plan) -> str:
    """S5：活跃流/流表共用的 Next Step 一句 = 未完成首条 + 已完成折叠计数。"""
    text, done = _pick_next_step(_next_step_lines(plan))
    if done:
        text = f"{text}（另有 {done} 条已完成）"
    return text


def _captain_lines(plans: list[Plan], portfolio: Plan, cap_prefix: str,
                   stream_names: dict[str, str]) -> list[str]:
    """待 Captain 汇总（S8-b1）：portfolio Backlog C 前缀行 + 各 plan Backlog [⏸] 行 +
    各流业务链表状态列 [⏸] 节点；标准 todo 语法（- [ ] ⏸ 文字），⏸ 入文字；
    流标注=流名优先（stream_names：plan 相对路径→portfolio 流名），plan title 兜底。"""
    lines = []
    for row in _tables(portfolio.sections.get("Backlog", [])):
        if (len(row) >= 5 and row[0].startswith(cap_prefix)
                and _row_is_captain(row, cap_prefix)):
            lines.append(f"- [ ] ⏸ **{row[0]}** {row[1]} — {row[4]}{_cap_suffix(row[4])}")
    for p in plans:
        label = stream_names.get(p.rel) or p.title
        for row in _tables(p.sections.get("Backlog", [])):
            if not _row_is_captain(row):
                continue
            if p is portfolio and len(row) >= 5 and row[0].startswith(cap_prefix):
                continue  # 已在上面 C 汇总，不重复
            lines.append(
                f"- [ ] ⏸ **{cell(row[0])}**（{label}）{_todo_lights(cell(row[1]))}"
                f" — {_todo_lights(cell(row[-1]))}{_cap_suffix(row[-1])}"
            )
        for node, mark, desc in p.chain:
            if mark != "captain":
                continue
            body = f"— {_todo_lights(cell(desc))}" if desc else ""
            lines.append(f"- [ ] ⏸ **{cell(node)}**（{label}）{body}"
                         + (_cap_suffix(desc) if desc else ""))
    return lines


# —— 承诺视图（2.2.34 工单 08）：portfolio Backlog C 行作登记，状态由证据派生 ——
# 不建台账/状态库、不新增配置键（复用 backlog.captainPrefix/agentPrefix）；不自动改 C 行。
# 派生优先级：已验收（C 行标记完成 + 签认记录）→ 搁置（⏸/待 Captain）→ 已实现
# （done 回执且 evidence 非空）→ 在跑（活工位或相关 Phase in_progress）→ 已派
# （ticket 工单文件或 T 行引用）→ 待派（兜底）。兼容 3–5 列：首列 ID、第二列目标、
# 最后一列状态/阻塞；列数不足只告警不崩。
PROMISE_DONE_MARKS = ("已完成", "已验收", "✅")
PROMISE_PAUSED_MARKS = ("⏸", "待 Captain", "待 C", "留 Captain")
PROMISE_DONE_RE = re.compile(r"(?<![a-z])(?:complete|completed|done)(?![a-z])")
PROMISE_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}))?")
PROMISE_TS_FORMATS = ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z",
                      "%Y-%m-%d %H:%M:%S", "%Y-%m-%d")


@dataclass
class PromiseRow:
    ident: str
    target: str
    status: str
    cells: list[str]
    line: int


def _promise_id_re(ident: str) -> re.Pattern:
    """ID 精确匹配（防 C1 命中 C10/C1a）；中文/标点/空格边界均可。"""
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(ident)}(?![A-Za-z0-9])")


def _promise_dt(day: str, clock: str | None) -> datetime:
    fmt = "%Y-%m-%d %H:%M" if clock else "%Y-%m-%d"
    return datetime.strptime(f"{day} {clock}" if clock else day, fmt)


def _promise_parse_ts(value: str) -> datetime | None:
    """回执/注册表时间戳解析（容忍 Z/时区/空格）；统一折算为本地 naive，
    与 ticket mtime 的 `datetime.fromtimestamp` 同口径；失败返回 None 不崩。"""
    text = (value or "").strip()
    if not text:
        return None
    stamp: datetime | None = None
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        for fmt in PROMISE_TS_FORMATS:
            try:
                stamp = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
    if stamp is None:
        return None
    if stamp.tzinfo is not None:
        stamp = stamp.astimezone().replace(tzinfo=None)
    return stamp


def _promise_rows(portfolio: Plan, cap_prefix: str) -> tuple[list[PromiseRow], list[str]]:
    """解析 portfolio `## Backlog` 的 C 行（带行号供 lint）；列数 <3 只告警。

    3 列＝ID/目标/状态；4 列＝ID/目标/…/状态；5 列＝ID/目标/P/依赖/状态。
    最后一列恒为状态/阻塞，中间列不参与状态派生。
    """
    rows: list[PromiseRow] = []
    warnings: list[str] = []
    in_backlog, seen_header = False, False
    try:
        lines = portfolio.path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return rows, [f"portfolio plan 读取失败：{portfolio.rel}"]
    for line_no, raw in enumerate(lines, 1):
        text = raw.strip()
        if text.startswith("## "):
            in_backlog = _normalize_section(text[3:]) == "Backlog"
            seen_header = False
            continue
        if not in_backlog or not (text.startswith("|") and text.endswith("|")):
            continue
        cells = [c.strip() for c in text.strip("|").split("|")]
        if all(set(c) <= set("-: ") for c in cells):
            continue
        if not seen_header:
            seen_header = True
            continue
        if not cells or not cells[0].startswith(cap_prefix):
            continue
        ident = cells[0]
        if len(cells) < 2:
            warnings.append(
                f"C 行「{ident}」（第 {line_no} 行）只有 {len(cells)} 列，"
                "格式不符（应为 ID/目标/…/状态），已按空目标/空状态降级")
        elif len(cells) < 3:
            warnings.append(
                f"C 行「{ident}」（第 {line_no} 行）只有 2 列，"
                "格式不符（应为 3–5 列），状态按空处理")
        rows.append(PromiseRow(
            ident=ident,
            target=cells[1] if len(cells) >= 2 else "",
            status=cells[-1] if len(cells) >= 3 else "",
            cells=cells,
            line=line_no,
        ))
    return rows, warnings


def _promise_tickets(root: Path) -> list[dict]:
    """`.scratch/<topic>/issues/*.md` 工单文件（ID↔ticket 的「工单文件」来源）。"""
    tickets: list[dict] = []
    try:
        paths = sorted((root / ".scratch").glob("*/issues/*.md"))
    except OSError:
        return tickets
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8")
            stamp = datetime.fromtimestamp(path.stat().st_mtime)
        except (OSError, UnicodeDecodeError):
            continue
        tickets.append({
            "rel": path.relative_to(root).as_posix(),
            "topic": path.parent.parent.name,
            "text": text,
            "time": stamp,
        })
    return tickets


def _promise_registry(root: Path) -> list[dict]:
    """dispatch 注册表（现役工位）；缺失/损坏降级为空（在跑判定只看其他证据）。"""
    try:
        data = json.loads((crew_dir(root) / "dispatch-agents.json")
                          .read_text(encoding="utf-8"))
    except (CrewPathsError, OSError, ValueError):
        return []
    if isinstance(data, dict):
        entries = list(data.values())
    elif isinstance(data, list):
        entries = data
    else:
        return []
    return [entry for entry in entries if isinstance(entry, dict)]


def _promise_phase_blocks(plan: Plan) -> list[tuple[str, str, str]]:
    """(Phase 名, status, 正文) —— 供「相关 Phase in_progress」派生。"""
    blocks: list[tuple[str, str, str]] = []
    name, status, buf = None, "pending", []
    try:
        lines = plan.path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return blocks

    def flush() -> None:
        if name is not None:
            blocks.append((name, status, "\n".join(buf)))

    for raw in lines:
        head = PHASE_RE.match(raw)
        if head:
            flush()
            name, status, buf = head.group(1), "pending", []
            continue
        if raw.startswith("## "):
            flush()
            name, status, buf = None, "pending", []
            continue
        if name is None:
            continue
        match = STATUS_RE.search(raw)
        if match:
            status = match.group(1)
            continue
        buf.append(raw)
    flush()
    return blocks


def _promise_receipt_text(receipt: dict) -> str:
    parts = [str(receipt.get(key) or "")
             for key in ("task", "summary", "work_slot", "phase")]
    for key in ("evidence", "findings"):
        value = receipt.get(key)
        if isinstance(value, list):
            parts += [str(item) for item in value]
    return "\n".join(parts)


_promise_done = plan_doc.promise_row_done

_promise_paused = plan_doc.promise_row_paused

def _promise_signature(root: Path, cfg: dict, portfolio: Plan, ident: str,
                       receipts: list[dict]) -> str:
    """签认记录指针：回执 findings/summary、portfolio Decisions/最近完成、progress 头部。

    C 行自身含「签认」由调用方判；此处找行外记录，返回可读指针，找不到返回空串。
    """
    id_re = _promise_id_re(ident)
    for receipt in receipts:
        text = _promise_receipt_text(receipt)
        if id_re.search(text) and "签认" in text:
            return f"receipt:{receipt.get('receipt_id')}"
    for section in ("Decisions", "最近完成"):
        for line in portfolio.sections.get(section, []):
            if id_re.search(line) and "签认" in line:
                return f"plan:{section}"
    try:
        head = _read_head(_progress_path(root, cfg), 32768)
    except OSError:
        head = ""
    for line in head.splitlines():
        if id_re.search(line) and "签认" in line:
            return f"progress:{PROGRESS_NAME}"
    return ""


def _promise_last_update(times: list[tuple[datetime, str]]) -> tuple[datetime | None, str]:
    if not times:
        return None, ""
    stamp, pointer = max(times, key=lambda item: item[0])
    return stamp, pointer


def _promise_stamp(stamp: datetime | None) -> str:
    if stamp is None:
        return "—"
    if stamp.hour == 0 and stamp.minute == 0 and stamp.second == 0:
        return stamp.strftime("%Y-%m-%d")
    return stamp.strftime("%Y-%m-%d %H:%M")


def derive_promises(root: Path, cfg: dict, plans: list[Plan]) -> tuple[list[dict], list[str]]:
    """从 portfolio Backlog C 行派生承诺状态；返回 (条目, 格式告警)。

    条目字段：id / target / state / evidence / last_update / last_pointer / line。
    只读 .planning、`.scratch/*/issues/` 与 crew 运行时注册表（inbox/registry），不写文件。
    """
    pattern = cfg["portfolioMatch"]
    portfolio = next((p for p in plans if fnmatch.fnmatch(p.path.parent.name, pattern)), None)
    if portfolio is None:
        return [], ["未找到 portfolio plan，无法派生承诺视图"]
    cap_prefix = cfg["backlog"]["captainPrefix"]
    agt_prefix = cfg["backlog"]["agentPrefix"]
    rows, warnings = _promise_rows(portfolio, cap_prefix)
    if not rows:
        return [], warnings
    receipts = _report_receipts(root)
    tickets = _promise_tickets(root)
    registry = _promise_registry(root)
    portfolio_t_rows = [
        cells for cells in _tables(portfolio.sections.get("Backlog", []))
        if cells and cells[0].startswith(agt_prefix)
    ]
    phase_blocks = [(plan, _promise_phase_blocks(plan)) for plan in plans]
    items = [_promise_derive_item(root, cfg, portfolio, row, tickets,
                                  portfolio_t_rows, receipts, registry, phase_blocks)
             for row in rows]
    return items, warnings


def _promise_related(row: PromiseRow, tickets: list[dict],
                     portfolio_t_rows: list[list[str]],
                     receipts: list[dict]) -> tuple[re.Pattern, list[dict], list[list[str]], list[dict]]:
    id_re = _promise_id_re(row.ident)
    related_tickets = [ticket for ticket in tickets
                       if id_re.search(ticket["rel"]) or id_re.search(ticket["text"])]
    related_t_rows = [cells for cells in portfolio_t_rows
                      if any(id_re.search(c) for c in cells)]
    related_receipts = [receipt for receipt in receipts
                        if id_re.search(_promise_receipt_text(receipt))]
    return id_re, related_tickets, related_t_rows, related_receipts


def _promise_row_times(row: PromiseRow, related_tickets: list[dict],
                       related_receipts: list[dict]) -> list[tuple[datetime, str]]:
    times: list[tuple[datetime, str]] = []
    for cell_text in row.cells:
        match = PROMISE_DATE_RE.search(cell_text)
        if match:
            times.append((_promise_dt(match.group(1), match.group(2)),
                          f"row:{row.line}"))
            break
    times += [(ticket["time"], f"ticket:{ticket['rel']}")
              for ticket in related_tickets]
    for receipt in related_receipts:
        stamp = _promise_parse_ts(str(receipt.get("ts") or ""))
        if stamp is not None:
            times.append((stamp, f"receipt:{receipt.get('receipt_id')}"))
    return times


def _promise_slots(registry: list[dict], id_re: re.Pattern,
                   related_tickets: list[dict],
                   times: list[tuple[datetime, str]]) -> list[str]:
    slots: list[str] = []
    for entry in registry:
        name = str(entry.get("agent") or entry.get("name") or "")
        if not name:
            continue
        if id_re.search(name) or any(
                ticket["topic"] and ticket["topic"] in name
                for ticket in related_tickets):
            slots.append(name)
            stamp = _promise_parse_ts(str(entry.get("startedAt") or ""))
            if stamp is not None:
                times.append((stamp, f"workslot:{name}"))
    return slots


def _promise_active_phase(phase_blocks: list[tuple[Plan, list[tuple[str, str, str]]]],
                          id_re: re.Pattern,
                          times: list[tuple[datetime, str]]) -> str:
    active_phase = ""
    for plan, blocks in phase_blocks:
        for name, status, body in blocks:
            if status != "in_progress":
                continue
            if id_re.search(name) or id_re.search(body):
                active_phase = f"{plan.rel}#{name}"
                try:
                    times.append((datetime.fromtimestamp(plan.path.stat().st_mtime),
                                  f"phase:{active_phase}"))
                except OSError:
                    pass
                break
        if active_phase:
            break
    return active_phase


def _promise_state(root: Path, cfg: dict, portfolio: Plan, row: PromiseRow, ident: str,
                   related_receipts: list[dict], active_phase: str, slots: list[str],
                   related_tickets: list[dict], related_t_rows: list[list[str]]) -> tuple[str, str]:
    done = _promise_done(row.cells)
    state, evidence = "", ""
    if done and any("签认" in c for c in row.cells):
        state, evidence = "已验收", f"row:{row.line}"
    elif done:
        signature = _promise_signature(root, cfg, portfolio, ident, related_receipts)
        if signature:
            state, evidence = "已验收", signature
    if not state and _promise_paused(row.cells):
        state, evidence = "搁置", row.status or f"row:{row.line}"
    if not state:
        implemented = next(
            (receipt for receipt in related_receipts
             if str(receipt.get("status")) == "done" and receipt.get("evidence")),
            None)
        if implemented is not None:
            state, evidence = "已实现", f"receipt:{implemented.get('receipt_id')}"
    if not state and (active_phase or slots):
        state = "在跑"
        evidence = f"phase:{active_phase}" if active_phase else f"workslot:{slots[0]}"
    if not state and (related_tickets or related_t_rows or related_receipts):
        state = "已派"
        if related_tickets:
            evidence = f"ticket:{related_tickets[0]['rel']}"
        elif related_t_rows:
            evidence = f"row:{related_t_rows[0][0]}"
        else:
            evidence = f"receipt:{related_receipts[0].get('receipt_id')}"
    if not state:
        state, evidence = "待派", "-"
    return state, evidence


def _promise_derive_item(root: Path, cfg: dict, portfolio: Plan, row: PromiseRow,
                         tickets: list[dict], portfolio_t_rows: list[list[str]],
                         receipts: list[dict], registry: list[dict],
                         phase_blocks: list[tuple[Plan, list[tuple[str, str, str]]]]) -> dict:
    ident = row.ident
    id_re, related_tickets, related_t_rows, related_receipts = _promise_related(
        row, tickets, portfolio_t_rows, receipts)
    times = _promise_row_times(row, related_tickets, related_receipts)
    slots = _promise_slots(registry, id_re, related_tickets, times)
    active_phase = _promise_active_phase(phase_blocks, id_re, times)
    state, evidence = _promise_state(root, cfg, portfolio, row, ident,
                                     related_receipts, active_phase, slots,
                                     related_tickets, related_t_rows)
    stamp, pointer = _promise_last_update(times)
    return {
        "id": ident,
        "target": row.target,
        "state": state,
        "evidence": evidence,
        "last_update": _promise_stamp(stamp),
        "last_pointer": pointer,
        "line": row.line,
    }


def parse_plan(path: Path, root: Path) -> Plan:
    plan = Plan(path=path, root=root)
    section, phase = None, None
    in_comment = False
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.rstrip()
        if in_comment:
            # 多行 HTML 注释区间内整段跳过（建议5：防注释中段 **Status:** 污染解析）
            if "-->" in line:
                in_comment = False
            continue
        if line.strip().startswith("<!--"):
            # HTML 注释不解析（防 plan 骨架模板/示例里的 **Status:** 字样干扰）；跨行注释读到闭合
            if "-->" not in line:
                in_comment = True
            continue
        if line.startswith("# ") and not plan.title:
            plan.title = line[2:].strip()
            continue
        if line.startswith("## "):
            section, phase = _normalize_section(line[3:].strip()), None
            plan.sections.setdefault(section, [])
            continue
        phase_head = PHASE_RE.match(line)
        if phase_head:
            phase = phase_head.group(1)
            plan.phases.append((phase, "pending"))
            continue
        status = STATUS_RE.search(line)
        if status and phase is not None:
            plan.phases[-1] = (phase, status.group(1))
            continue
        if section is not None:
            plan.sections[section].append(line)
    plan.chain = _parse_chain(plan.sections)
    if "Deviation" in plan.sections:
        # health 偏差计数只数活跃行（已解决条目不再让流表健康变 🔴）
        plan.deviations = sum(1 for r in _tables(plan.sections["Deviation"]) if not _row_resolved(r))
    return plan


def load_plans(root: Path) -> list[Plan]:
    return [parse_plan(p, root) for p in sorted((root / ".planning").glob("*/task_plan.md"))]


# —— --check-fresh：看板源指纹（plan 内容哈希 + 配置哈希 + 生成器版本）——
# 新鲜度以内容指纹为准：只 touch 不改内容的 plan 不误报；看板缺指纹（旧版生成/手工替换）视为过期，
# 此时用 mtime 兜底列出晚于看板的 plan，保证「哪个 plan 更新」可定位。

def _sha12(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def _fingerprint_parts(plans: list[Plan], cfg: dict) -> tuple[str, str, dict[str, str]]:
    cfg_hash = _sha12(json.dumps(cfg, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    sources = {p.rel: _sha12(p.path.read_bytes()) for p in plans}
    return BOARD_VERSION, cfg_hash, sources


def fingerprint_line(plans: list[Plan], cfg: dict) -> str:
    version, cfg_hash, sources = _fingerprint_parts(plans, cfg)
    parts = [f"{version} {cfg_hash}"]
    parts += [f"{digest} {rel}" for rel, digest in sorted(sources.items())]
    return "<!-- plan-sources: " + " | ".join(parts) + " -->"


def parse_fingerprint(board_text: str) -> tuple[str, str, dict[str, str]] | None:
    for line in board_text.splitlines():
        m = FINGERPRINT_RE.match(line.strip())
        if not m:
            continue
        parts = [part for part in m.group(1).split(" | ") if part]
        head = parts[0].split(" ", 1) if parts else []
        if len(head) != 2:
            return None
        sources = {}
        for part in parts[1:]:
            digest, _, rel = part.partition(" ")
            if not rel:
                return None
            sources[rel] = digest
        return head[0], head[1], sources
    return None


def check_fresh(root: Path, cfg: dict, plans: list[Plan]) -> int:
    """校验派生看板是否反映当前 plan/配置；过期时列明哪个源已变化并非零退出。"""
    board_path = root / cfg["board"]["path"]
    try:
        board_rel = board_path.relative_to(root).as_posix()
    except ValueError:
        board_rel = str(board_path)
    if not board_path.is_file():
        print(f"[过期] 看板不存在：{board_rel}；{WRITE_HINT}。", file=sys.stderr)
        return 1
    embedded = parse_fingerprint(board_path.read_text(encoding="utf-8"))
    version, cfg_hash, sources = _fingerprint_parts(plans, cfg)
    if embedded is None:
        print(f"[过期] 看板缺少源指纹（旧版生成或被手工替换），无法校验；{WRITE_HINT}。",
              file=sys.stderr)
        board_mtime = board_path.stat().st_mtime
        for plan in plans:
            if plan.path.stat().st_mtime > board_mtime:
                print(f"  - {plan.rel}（mtime 晚于看板）", file=sys.stderr)
        return 1
    old_version, old_cfg_hash, old_sources = embedded
    issues = []
    if old_version != version:
        issues.append(f"看板生成器版本变化（{old_version} → {version}）")
    if old_cfg_hash != cfg_hash:
        issues.append(f"配置已更新：{CONFIG_REL}")
    for rel, digest in sorted(sources.items()):
        if rel not in old_sources:
            issues.append(f"{rel}（新增 plan）")
        elif old_sources[rel] != digest:
            issues.append(f"{rel}（plan 已更新）")
    for rel in sorted(old_sources):
        if rel not in sources:
            issues.append(f"{rel}（plan 已移除）")
    if issues:
        print("[过期] 派生看板落后于源，以下内容已变化：", file=sys.stderr)
        for issue in issues:
            print(f"  - {issue}", file=sys.stderr)
        print(f"{WRITE_HINT}。", file=sys.stderr)
        return 1
    print(f"看板新鲜：{board_rel} 与 {len(sources)} 个 plan 一致。")
    return 0


# —— 交接瘦身：--handover（只读摘要）/ --rotate（progress 轮转归档）——
# 条目块口径：仅 `## 自动驾驶里程` 节内、行首匹配 `- YYYY-MM-DD` 起（含缩进续行）；
# 遇到下一个 `## ` 标题即停止计条目，其后内容（含 `- ` 开头的 digest 行）原样保留。
# 无该节时按日期前缀全文件兜底（dry-run 输出提示）。rotate 只移除条目块字节，其余字节
# （文件头、节标题、尾部非条目区块、空行）原样保留；live 尾部追加一行 `> ` 归档指针
# （非 `- ` 开头，不会被二次 rotate 计为条目）。

def _portfolio_file(root: Path, cfg: dict, name: str) -> Path:
    return root / str(cfg.get("portfolioDir") or ".planning/portfolio") / name


def _progress_path(root: Path, cfg: dict) -> Path:
    return _portfolio_file(root, cfg, PROGRESS_NAME)


_DATE_HEADING_RE = re.compile(r"^##\s+\d{4}-\d{2}-\d{2}(?:\s|$)")
# rotate 生成的尾部归档指针（`> YYYY-MM-DD 归档：...`）：条目块到此终止，二次 rotate
# 不会把指针并入条目（否则会被重复归档/被截断摘要吞掉）。
_ARCHIVE_POINTER_RE = re.compile(r"^> \d{4}-\d{2}-\d{2} 归档：")


def _fallback_entry_blocks(lines: list[str]) -> list[tuple[int, int]]:
    """无 `## 自动驾驶里程` 时的通用条目块（T234）：
    - `## YYYY-MM-DD[ HH:MM] ...` 小节：块延续到下一个 `## ` 标题或下一个条目起点前；
    - `- YYYY-MM-DD ...` 列表条目：块延续到下一个条目起点或空行边界；位于日期小节内
      的归入小节块，不单独切分（避免同一内容被计两次）。"""
    blocks: list[tuple[int, int]] = []
    i, total = 0, len(lines)
    while i < total:
        line = lines[i]
        if _DATE_HEADING_RE.match(line):
            j = i + 1
            while (j < total and not lines[j].startswith("## ")
                   and not PROGRESS_ENTRY_RE.match(lines[j])
                   and not _ARCHIVE_POINTER_RE.match(lines[j])):
                j += 1
            blocks.append((i, j))
            i = j
            continue
        if PROGRESS_ENTRY_RE.match(line):
            j = i + 1
            while j < total:
                nxt = lines[j]
                if (not nxt.strip() or PROGRESS_ENTRY_RE.match(nxt)
                        or _DATE_HEADING_RE.match(nxt)
                        or _ARCHIVE_POINTER_RE.match(nxt)):
                    break
                j += 1
            blocks.append((i, j))
            i = j
            continue
        i += 1
    return blocks


def _entry_blocks(lines: list[str], *, fallback_stops_at_heading: bool = False,
                  include_heading_entries: bool = False
                  ) -> tuple[list[tuple[int, int]], bool]:
    """条目块行下标区间 [(start, end)) 与 fallback 标记：`- YYYY-MM-DD` 行首起 +
    后随缩进续行；仅 `## 自动驾驶里程` 节内计入，遇下一个 `## ` 标题停止；
    无该节时全文件按日期前缀兜底（fallback=True）；fallback_stops_at_heading=True 时
    兜底模式遇 `## ` 标题即停止计条目（摘要/告警计数用，防 digest 日期行混入）。
    include_heading_entries=True 时兜底模式改用 T234 通用口径（`## YYYY-MM-DD` 小节 +
    `- YYYY-MM-DD` 列表块），供 rotate 使用；默认保持摘要/告警原有计数。"""
    has_section = any(line.strip().startswith("## ") and PROGRESS_SECTION in line
                      for line in lines)
    if not has_section and include_heading_entries:
        return _fallback_entry_blocks(lines), True
    blocks, i = [], 0
    in_section = not has_section
    while i < len(lines):
        stripped = lines[i].strip()
        if stripped.startswith("## "):
            if has_section:
                in_section = PROGRESS_SECTION in stripped
            elif fallback_stops_at_heading:
                break
            i += 1
            continue
        if in_section and PROGRESS_ENTRY_RE.match(lines[i]):
            j = i + 1
            while j < len(lines) and lines[j][:1] in (" ", "\t"):
                j += 1
            blocks.append((i, j))
            i = j
        else:
            i += 1
    return blocks, not has_section


_ENTRY_TIME_RE = re.compile(r"\b(\d{1,2}):(\d{2})\b")
_ENTRY_DATE_RE = re.compile(r"^(?:- |##\s+)(\d{4}-\d{2}-\d{2})")


def _entry_date(line: str) -> str:
    """条目首行日期：`- YYYY-MM-DD ...` 或 `## YYYY-MM-DD ...`（T234）；无则空串。"""
    m = _ENTRY_DATE_RE.match(line)
    return m.group(1) if m else ""


def _entry_time(line: str) -> str:
    """条目首行内第一个合法 HH:MM（时 ≤23、分 ≤59，容忍 H:MM 补零）；无则空串。
    19:4x 等遮蔽写法不满足两位数字要求，自动落到日期粒度；解析失败不抛异常。"""
    for m in _ENTRY_TIME_RE.finditer(line):
        if int(m.group(1)) <= 23 and int(m.group(2)) <= 59:
            return f"{int(m.group(1)):02d}:{m.group(2)}"
    return ""


def _entry_stamp(lines: list[str], block: tuple[int, int]) -> str:
    """条目时间戳（排序键的显示形态）：`YYYY-MM-DD` + 可解析的 ` HH:MM`。"""
    first = lines[block[0]]
    date = _entry_date(first) or "—"
    t = _entry_time(first)
    return f"{date} {t}" if t else date


def _rotate_key(lines: list[str], block: tuple[int, int]) -> tuple[str, str, int]:
    """rotate 排序键：(日期, 时刻, 文件内起始行)。无时刻按 00:00 参与排序；
    同键（同日同时刻/同日均无时刻）按文件内相对顺序稳定 tie-break，确定性可复算。"""
    first = lines[block[0]]
    return (_entry_date(first) or "9999-99-99", _entry_time(first) or "00:00", block[0])


def _progress_entry_protected(lines: list[str], block: tuple[int, int]) -> bool:
    """条目块含待 Captain/未决/⏸/⚠ 任一标记 → 受保护，rotate 不得归档。"""
    text = "\n".join(lines[block[0]:block[1]])
    return any(marker in text for marker in ROTATE_PROTECT_MARKERS)


def _entry_block_bytes(raw_block: list[str]) -> int:
    """条目块字节数（T229 单条瘦身判据，按 UTF-8 实际字节而非字符）。"""
    return sum(len(line.encode("utf-8")) for line in raw_block)


def _truncate_utf8(text: str, max_bytes: int) -> str:
    """按 UTF-8 字节上限截断，绝不切碎多字节字符；空串返回空串。"""
    data = text.encode("utf-8")[:max_bytes]
    while data:
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            data = data[:-1]  # 去掉被切碎的多字节字符尾字节
    return ""


def _trim_entry_block(raw_block: list[str], limit: int, archive_rel: str,
                      protected: bool = False) -> str:
    """把超上限的保留条目压成 ≤limit 字节的摘要（首行时间戳保留），
    并追加缩进指针行（缩进续行，仍属同一条目块，不被二次 rotate 计为新条目）。
    被截掉的全文由调用方写入归档；未超限时原样返回（逐字节不动）。

    T234：protected=True 且块为 `## YYYY-MM-DD` 标题块时，首行 + 所有含标记的行逐字保留
    （标记不截断，防二次 rotate 失去保护），其余内容省略并归档——块因此可能仍 >limit。
    `- YYYY-MM-DD` 受保护条目维持 T229 契约：整条不截断（直接原样返回）。
    已截断过的块（含 ROTATE_TRIM_MARK）原样返回，保证二次 rotate 幂等。"""
    text = "".join(raw_block)
    if len(text.encode("utf-8")) <= limit or ROTATE_TRIM_MARK in text:
        return text
    if protected:
        if not _DATE_HEADING_RE.match(raw_block[0]):
            return text  # T229：bullet 受保护条目整条不截断
        keep = [raw_block[0]]
        keep += [line for line in raw_block[1:]
                 if any(marker in line for marker in ROTATE_PROTECT_MARKERS)]
        body = "".join(keep)
        if not body.endswith("\n"):
            body += "\n"
        return body + f"  > {ROTATE_TRIM_MARK} `{archive_rel}`\n"
    note = f"  > {ROTATE_TRIM_MARK} `{archive_rel}`\n"
    note_bytes = len(note.encode("utf-8"))
    budget = max(16, limit - note_bytes - 4)  # 预留省略号 "…\n" 4 字节
    out: list[str] = []
    used = 0
    for line in raw_block:
        line_bytes = len(line.encode("utf-8"))
        if used + line_bytes <= budget:
            out.append(line)
            used += line_bytes
            continue
        remain = budget - used
        head = _truncate_utf8(line, remain).rstrip("\r\n") if remain > 0 else ""
        if head:
            out.append(head + "…\n")
        break
    body = "".join(out)
    if not body.endswith("\n"):
        body += "\n"
    return body + note


def _read_head(path: Path, max_bytes: int = PROGRESS_TAIL_BYTES) -> str:
    """只读文件头部 max_bytes（大文件禁止整读）；文件未超出窗口时全读，
    超出时截断处丢弃最后一个不完整行。"""
    with open(path, "rb") as fh:
        data = fh.read(max_bytes + 1)
    if len(data) <= max_bytes:
        return data.decode("utf-8", errors="replace")
    data = data[:max_bytes]
    newline = data.rfind(b"\n")
    data = data[:newline + 1] if newline >= 0 else b""
    return data.decode("utf-8", errors="replace")


def _recent_progress(path: Path, count: int = HANDOVER_RECENT, *,
                     by_time: bool = False) -> list[str]:
    """`## 自动驾驶里程` 节内 count 个条目块，每块压成一行（续行并入条目行，不输出
    碎片）。by_time=False 取文件顶部条目（progress 约定倒序，今日变化/回看用）；
    by_time=True 按 `_rotate_key` 条目时间取最新 count 条（交接/digest 用，不依赖
    文件位置；输出新→旧）。头部 16KB 内条目块不足 count（如首条超长/多条续行）时，
    扩到 64KB 再退全文，保证条目读得到。"""
    if not path.is_file():
        return ["无（progress 缺失）"]
    lines: list[str] = []
    blocks: list[tuple[int, int]] = []
    for window in PROGRESS_RECENT_WINDOWS:
        if window is None:
            lines = path.read_text(encoding="utf-8").splitlines()
        else:
            lines = _read_head(path, window).splitlines()
        blocks, _fallback = _entry_blocks(lines, fallback_stops_at_heading=True)
        if len(blocks) >= count:
            # 第 count 条续行触及窗口末尾时先扩容重读，避免续行被静默截断
            truncated = (count > 0 and window is not None
                         and blocks[count - 1][1] >= len(lines)
                         and path.stat().st_size > window)
            if not truncated:
                break
    if by_time and count > 0:
        # 按条目时间取最新（新→旧），不再依赖文件顶部顺序；同键按文件内顺序 tie-break。
        order = sorted(range(len(blocks)),
                       key=lambda i: _rotate_key(lines, blocks[i]), reverse=True)
        picked = [blocks[i] for i in order[:count]]
    else:
        picked = blocks[:count] if count > 0 else []
    out = [" ".join(part.strip() for part in lines[s:e] if part.strip())
           for s, e in picked]
    return out or ["无"]


def _fresh_state(root: Path, cfg: dict, plans: list[Plan]) -> str:
    """看板新鲜状态（新鲜/过期）；不打印、不改文件，供 --handover 单行引用。"""
    board_path = root / cfg["board"]["path"]
    try:
        board_rel = board_path.relative_to(root).as_posix()
    except ValueError:
        board_rel = str(board_path)
    if not board_path.is_file():
        return f"过期（看板不存在：{board_rel}）"
    embedded = parse_fingerprint(board_path.read_text(encoding="utf-8"))
    if embedded is None:
        return f"过期（看板缺少源指纹：{board_rel}）"
    version, cfg_hash, sources = _fingerprint_parts(plans, cfg)
    if embedded != (version, cfg_hash, sources):
        return f"过期（{board_rel} 落后于 plan/配置）"
    return f"新鲜（{board_rel}）"


def _handover_budget(root: Path, cfg: dict, pdir: str, stream_bytes: int,
                     summary_bytes: int, plans: list[Plan]) -> dict:
    """交接必读量估算（UTF-8 字节，V2/D-2 + A1 + S-1）：摘要（不含活跃流行）+ brief
    一屏 + 活跃流整行（流名/路径/阶段/Next Step 首条/待 Captain 计数）+ feedback 待复盘
    命中（最多计 10 行且 ≤HANDOVER_FEEDBACK_MAX_BYTES）+ guard.handoff。整看板/整 plan
    不整读、不计入；Decisions/Deviation/Backlog 不整读、不计入；total 硬
    ≤HANDOVER_MAX_BYTES（超出按 handoff → feedback → brief → streams → summary
    确定性封顶并置 capped）。

    B-1：另返回封顶前原值 raw_total / raw 分项 / 被截分项 clipped——封顶只保证输出可行，
    不用于把「实际要求读的段」报少；报告行必须同时给出原值。估算不含预算行自身
    （差异 < 两行）。"""
    brief_lines, _exceeded = _render_brief(root, cfg, plans)
    brief = len(("\n".join(brief_lines) + "\n").encode("utf-8"))
    feedback, feedback_raw, feedback_clipped = _handover_feedback_bytes(root, pdir)
    handoff_raw = _handover_handoff_bytes(root)
    handoff = handoff_raw
    summary, streams = summary_bytes, stream_bytes
    raw_total = summary_bytes + brief + stream_bytes + feedback_raw + handoff_raw
    clipped = ["feedback"] if feedback_clipped else []
    summary, brief, streams, feedback, handoff = _handover_cap(
        summary, brief, streams, feedback, handoff, clipped)
    total = summary + brief + streams + feedback + handoff
    return {
        "total": total,
        "summary": summary, "brief": brief, "board": 0,
        "streams": streams, "feedback": feedback, "handoff": handoff,
        "capped": int(bool(clipped)),
        "over_budget": int(raw_total > HANDOVER_BUDGET_BYTES),
        "raw_total": raw_total,
        "raw": {"summary": summary_bytes, "brief": brief, "streams": stream_bytes,
                "feedback": feedback_raw, "handoff": handoff_raw},
        "clipped": clipped,
    }


def _handover_feedback_bytes(root: Path, pdir: str) -> tuple[int, int, bool]:
    feedback = 0
    feedback_raw = 0
    feedback_clipped = False
    feedback_path = root / pdir / "feedback.md"
    try:
        feedback_text = feedback_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        feedback_text = ""
    matched = 0
    for line in feedback_text.splitlines():
        if "待复盘" not in line:
            continue
        matched += 1
        if matched > HANDOVER_FEEDBACK_MAX_LINES:
            feedback_clipped = True
            break
        cost = len(line.encode("utf-8")) + 1
        feedback_raw += cost  # 原始必读（未封顶）用于 over_budget 与原值输出
        remaining = HANDOVER_FEEDBACK_MAX_BYTES - feedback
        if remaining <= 0:
            feedback_clipped = True
            continue  # 已封顶仍继续累计 raw，保证「原始必读超预算」判定准确
        if cost > remaining:
            feedback += remaining
            feedback_clipped = True
            continue
        feedback += cost
    return feedback, feedback_raw, feedback_clipped


def _handover_handoff_bytes(root: Path) -> int:
    try:
        handoff_path = crew_dir(root) / "guard.handoff"
        if handoff_path.is_file():
            return len(handoff_path.read_bytes())
    except (CrewPathsError, OSError):
        pass
    return 0


def _shrink_to(value: int, limit: int, name: str, clipped: list[str]) -> int:
    shrunk = max(0, min(value, limit))
    if shrunk != value:
        if name not in clipped:
            clipped.append(name)
        return shrunk
    return value


def _handover_cap(summary: int, brief: int, streams: int, feedback: int,
                  handoff: int, clipped: list[str]) -> tuple[int, int, int, int, int]:
    # S4：预算封顶/超预算判定用 HANDOVER_BUDGET_BYTES（32KB 预算语义不变）；
    # 输出自身硬上限由 handover() 按 HANDOVER_MAX_BYTES（8KB）独立截断。
    total = summary + brief + streams + feedback + handoff
    if total > HANDOVER_BUDGET_BYTES:
        # 最小收缩档下理论不可达；确定性封顶，保证 total 硬 ≤32KB（A1）。
        # 每次收缩记录被截分项，供报告归因（B-1）。
        handoff = _shrink_to(handoff, HANDOVER_BUDGET_BYTES - (
            summary + brief + streams + feedback), "handoff", clipped)
        total = summary + brief + streams + feedback + handoff
    if total > HANDOVER_BUDGET_BYTES:
        feedback = _shrink_to(feedback, HANDOVER_BUDGET_BYTES - (
            summary + brief + streams + handoff), "feedback", clipped)
        total = summary + brief + streams + feedback + handoff
    if total > HANDOVER_BUDGET_BYTES:
        brief = _shrink_to(brief, HANDOVER_BUDGET_BYTES - (summary + streams),
                           "brief", clipped)
        total = summary + brief + streams + feedback + handoff
    if total > HANDOVER_BUDGET_BYTES:
        streams = _shrink_to(streams, HANDOVER_BUDGET_BYTES - summary, "streams", clipped)
        total = summary + brief + streams + feedback + handoff
    if total > HANDOVER_BUDGET_BYTES:
        summary = _shrink_to(summary, HANDOVER_BUDGET_BYTES, "summary", clipped)
    return summary, brief, streams, feedback, handoff


def _pending_notifications(root: Path) -> list[tuple[Path, dict]]:
    """收件方 inbox 未处理跨项目通知（kind=notification 且 status=pending）。

    未处理口径可终结：收件方处置后 `dispatch.py notify --ack <id>` 置 processed，
    下一次 handover 不再列出；非通知文件/非 pending/无法解析一律跳过。
    """
    try:
        folder = crew_dir(root) / "inbox"
    except CrewPathsError:
        return []
    if not folder.is_dir():
        return []
    items: list[tuple[Path, dict]] = []
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("kind") != "notification":
            continue
        if str(data.get("status") or "").strip().lower() != "pending":
            continue
        items.append((path, data))
    items.sort(key=lambda item: str(item[1].get("ts") or ""), reverse=True)
    return items


def _notification_lines(root: Path, items: list[tuple[Path, dict]]) -> list[str]:
    if not items:
        return ["## 未处理通知", "- 无"]
    header = (
        f"## 未处理通知（{len(items)} 条；"
        "`python3 scripts/dispatch.py notify --ack <id>` 标记已处理）")
    lines = [header]
    for path, data in items[:HANDOVER_MAX_NOTIFICATIONS]:
        try:
            display = path.relative_to(root).as_posix()
        except ValueError:
            display = str(path)
        preview = " ".join(str(data.get("message") or "").split())
        if len(preview) > 40:
            preview = preview[:40] + "…"
        ident = data.get("notification_id") or path.stem
        lines.append(
            f"- `{display}` — {ident} {data.get('from') or '?'}：{preview or '（无正文）'}")
    hidden = len(items) - HANDOVER_MAX_NOTIFICATIONS
    if hidden > 0:
        lines.append(f"- …另有 {hidden} 条（见 {items[0][0].parent}）")
    return lines


def _handover_goal_lines(portfolio: Plan | None, count: int) -> list[str]:
    """Goal ≤count 行（每条压成单行并截断）；缺 plan/Goal 时降级为「—」。"""
    if portfolio is None:
        return ["—"]
    lines = [_clip(line, HANDOVER_FIELD_CLIP)
             for line in portfolio.sections.get("Goal", []) if line.strip()]
    return (lines or ["—"])[:count]


def _progress_has_recent(path: Path, days: int = ACTIVE_PROGRESS_DAYS,
                         now: datetime | None = None) -> bool:
    """progress 近 N 天有日期条目（`YYYY-MM-DD` 任意位置）即视为近期有记录。"""
    if not path.is_file():
        return False
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    cutoff = (now or datetime.now()).date() - timedelta(days=max(0, days))
    for line in text.splitlines():
        match = re.search(r"\d{4}-\d{2}-\d{2}", line)
        if not match:
            continue
        try:
            stamp = datetime.strptime(match.group(0), "%Y-%m-%d").date()
        except ValueError:
            continue
        if stamp >= cutoff:
            return True
    return False


def _active_stream_plans(plans: list[Plan], portfolio: Plan | None,
                         now: datetime | None = None) -> list[Plan]:
    """活跃流：各流 plan 的 Phase 非全 complete，或该流 progress 近
    ACTIVE_PROGRESS_DAYS 天有记录。portfolio Phases 不再作为唯一依据。"""
    active: list[Plan] = []
    for plan in plans:
        if portfolio is not None and plan.rel == portfolio.rel:
            continue
        if any(status != "complete" for _, status in plan.phases):
            active.append(plan)
        elif _progress_has_recent(plan.path.parent / PROGRESS_NAME, now=now):
            active.append(plan)
    return active


def _latest_progress_date(path: Path) -> "date | None":
    """progress 中最新 `YYYY-MM-DD` 日期；无/不可读返回 None。"""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    latest = None
    for line in text.splitlines():
        match = re.search(r"\d{4}-\d{2}-\d{2}", line)
        if not match:
            continue
        try:
            stamp = datetime.strptime(match.group(0), "%Y-%m-%d").date()
        except ValueError:
            continue
        if latest is None or stamp > latest:
            latest = stamp
    return latest


def _next_step_open(plan: Plan) -> bool:
    """Next Step 是否有未完成项（跳过已完成标记）。"""
    for line in plan.sections.get("Next Step", []):
        text = line.strip()
        if text and not _DONE_STEP_RE.match(text):
            return True
    return False


def stream_rows(root: Path, cfg: dict, plans: list[Plan], orphan_days: int = STREAM_ORPHAN_DAYS,
                now: datetime | None = None) -> list[dict]:
    """各流判定（S7）：活跃 / 孤儿 / 待定；portfolio 与 _archive 下 plan 不计。"""
    now = now or datetime.now()
    today = now.date()
    pattern = cfg["portfolioMatch"]
    portfolio = next((p for p in plans if fnmatch.fnmatch(p.path.parent.name, pattern)), None)
    rows: list[dict] = []
    for plan in sorted(plans, key=lambda p: p.rel):
        slug = plan.path.parent.name
        if portfolio is not None and plan.rel == portfolio.rel:
            continue
        if "_archive" in plan.path.parts:
            continue
        statuses = [status for _, status in plan.phases]
        all_complete = bool(statuses) and all(status == "complete" for status in statuses)
        latest = _latest_progress_date(plan.path.parent / PROGRESS_NAME)
        reference = latest or datetime.fromtimestamp(plan.path.stat().st_mtime).date()
        recent = (today - reference).days <= ACTIVE_PROGRESS_DAYS
        if any(status != "complete" for status in statuses) or recent:
            decision = "active"
        elif all_complete and (today - reference).days > orphan_days:
            decision = "orphan"
        else:
            decision = "uncertain"
        rows.append({
            "slug": slug,
            "path": plan.rel,
            "status": ("complete" if all_complete
                       else "in_progress" if statuses else "empty"),
            "latestProgress": latest.isoformat() if latest else "—",
            "lastActive": reference.isoformat(),
            "nextStepOpen": _next_step_open(plan),
            "decision": decision,
        })
    return rows


def streams(root: Path, cfg: dict, plans: list[Plan], orphan_days: int,
            as_json: bool) -> int:
    """--streams：活跃/孤儿/待定清单（人类表格或 JSON）。"""
    rows = stream_rows(root, cfg, plans, orphan_days)
    counts = {key: sum(1 for row in rows if row["decision"] == key)
              for key in ("active", "orphan", "uncertain")}
    if as_json:
        print(json.dumps({"orphanDays": orphan_days, "counts": counts,
                          "streams": rows}, ensure_ascii=False, indent=2))
        return 0
    print(f"流判定（孤儿阈值 {orphan_days} 天）：活跃 {counts['active']} / "
          f"孤儿 {counts['orphan']} / 待定 {counts['uncertain']}")
    print("| slug | Status | 最近 progress | Next Step | 判定 |")
    print("|---|---|---|---|---|")
    for row in rows:
        next_step = "未完成" if row["nextStepOpen"] else "无"
        print(f"| {row['slug']} | {row['status']} | {row['latestProgress']} | "
              f"{next_step} | {row['decision']} |")
    return 0


def _ordered_active_streams(plans: list[Plan], portfolio: Plan | None,
                            now: datetime | None = None) -> list[tuple[str, Plan]]:
    """活跃流（流名, plan）：portfolio 引用者按 portfolio 顺序在前，其余按 rel 排序；
    流名优先取 portfolio Phase 名，未登记流用目录名。"""
    active = _active_stream_plans(plans, portfolio, now=now)
    by_rel = {plan.rel: plan for plan in active}
    ordered: list[tuple[str, Plan]] = []
    seen: set[str] = set()
    if portfolio is not None:
        index = {p.rel: p for p in plans}
        for name, lines in _iter_streams(portfolio):
            ref = next((PLAN_REF_RE.match(l).group(1) for l in lines
                        if PLAN_REF_RE.match(l)), "")
            target = index.get(ref.split("#")[0])
            if target is None or target.rel not in by_rel or target.rel in seen:
                continue
            seen.add(target.rel)
            ordered.append((name, by_rel[target.rel]))
    for rel in sorted(by_rel):
        if rel not in seen:
            plan = by_rel[rel]
            ordered.append((plan.path.parent.name, plan))
    return ordered


def _freshness_warnings(streams: list[tuple[str, Plan]], portfolio: Plan | None,
                        now: datetime | None = None) -> list[str]:
    """新鲜度告警：Next Step 终态措辞，或 plan mtime 超 DIGEST_STALE_DAYS 天未更新。"""
    now = now or datetime.now()
    targets: list[tuple[str, Plan]] = list(streams)
    if portfolio is not None:
        targets.append(("portfolio", portfolio))
    warnings: list[str] = []
    for name, plan in targets:
        text = " ".join(_next_step_lines(plan))
        match = NEXT_STEP_TERMINAL_RE.search(text)
        if match:
            warnings.append(
                f"- ⚠ {name}：Next Step 含终态措辞「{match.group(0)}」，请更新 plan")
        try:
            age = (now - datetime.fromtimestamp(plan.path.stat().st_mtime)).days
        except OSError:
            continue
        if age > DIGEST_STALE_DAYS:
            warnings.append(
                f"- ⚠ {name}：plan 已 {age} 天未修改（疑似陈旧，内容未更新）")
    return warnings[:DIGEST_SHOW]


def _unsettled_decisions(streams: list[tuple[str, Plan]]) -> list[str]:
    """活跃流 Decisions/Deviation 未解决项（G6）：Decisions 含待办措辞 +
    Deviation 未标已解决行。"""
    items: list[str] = []
    for name, plan in streams:
        for line in plan.sections.get("Decisions", []):
            if DECISION_PENDING_RE.search(line):
                items.append(f"{name}：{_clip(_todo_body(line), HANDOVER_STREAM_NEXT_STEP_MAX)}")
        for row in _tables(plan.sections.get("Deviation", [])):
            if row and not _row_resolved(row):
                items.append(
                    f"{name} Deviation：{_clip(row[0], HANDOVER_STREAM_NEXT_STEP_MAX)}")
    return items


_INFLIGHT_RE = re.compile(r"在途|待回执|待核收")
_INFLIGHT_CRED_RE = re.compile(
    # T203：裸 hex 不再当作 commit（如「在途 1234567」）；需 commit/receipt
    # 前缀，或 7–40 位 hex 紧跟「提交/commit/sha」上下文。
    r"(?:receipt(?:_id)?\s*[:：=]?\s*[\w./-]+"
    r"|(?:commit|sha|提交|版本)\s*[:：=]?\s*[0-9a-f]{7,40}(?![0-9a-f])"
    r"|[0-9a-f]{7,40}(?![0-9a-f])\s*(?:提交|commit|sha))", re.IGNORECASE)


def _annotate_inflight(line: str) -> str:
    """T201：在途/待核收项缺回执 id 或 commit 时标「凭据待识别」。"""
    if not line or not _INFLIGHT_RE.search(line):
        return line
    if _INFLIGHT_CRED_RE.search(line):
        return line
    return f"{line}（凭据待识别）"


def _handover_streams(root: Path, cfg: dict, portfolio: Plan | None,
                      plans: list[Plan], max_streams: int,
                      now: datetime | None = None) -> tuple[list[str], dict[str, str]]:
    """活跃流行（每流一行：plan 路径 + 当前阶段 + Next Step 首条 ≤200 字符 + 待 Captain
    计数）与流名映射；活跃流从各流 plan 派生（S4）。超出 max_streams 截断并注溢出。"""
    active: list[str] = []
    name_by_rel: dict[str, str] = {}
    ordered = _ordered_active_streams(plans, portfolio, now=now)
    for name, target in ordered:
        name_by_rel[target.rel] = name
        next_step = _next_step_pick(target)
        active.append(_annotate_inflight(
            f"- **{_clip(cell(name), HANDOVER_STREAM_NAME_MAX)}**"
            f"（`{target.rel}`）"
            f"— 当前阶段：{_clip(cell(current_phase(target)), HANDOVER_STREAM_NAME_MAX)}；"
            f"Next Step：{_clip(next_step, HANDOVER_STREAM_NEXT_STEP_MAX)}；"
            f"待 Captain：{_stream_captain_count(target)}"
        ))
    if len(active) > max_streams:
        more = len(active) - max_streams
        active = active[:max_streams] + [f"- …另有 {more} 个活跃流（见看板流表）"]
    return active, name_by_rel


def _handover_lines(root: Path, cfg: dict, plans: list[Plan], portfolio: Plan | None,
                    pdir: str, *, max_streams: int, drop_recent_done: bool,
                    progress_clip: int | None, include_next_step: bool,
                    goal_lines_count: int) -> tuple[list[str], int, int]:
    """渲染交接摘要主体（不含预算块）；返回 (行, 活跃流内容起始下标, 内容行数)，
    供预算剔除活跃流整行后单列计算（S-1：活跃流整行计入 streams）。"""
    active, name_by_rel = _handover_streams(root, cfg, portfolio, plans, max_streams)
    captain: list[str] = []
    if portfolio is not None:
        all_captain = _captain_lines(
            plans, portfolio, cfg["backlog"]["captainPrefix"], name_by_rel)
        captain = [_clip(line, HANDOVER_CAPTAIN_LINE_MAX)
                   for line in all_captain[:HANDOVER_MAX_CAPTAIN]]
        hidden = len(all_captain) - HANDOVER_MAX_CAPTAIN
        if hidden > 0:
            captain.append(f"- …另有 {hidden} 条待 Captain（见看板）")

    if drop_recent_done or portfolio is None:
        recent_done = ["—"]
    else:
        recent_done = [_clip(_todo_line(line.strip()), HANDOVER_FIELD_CLIP)
                       for line in portfolio.sections.get("最近完成", [])
                       if line.strip() and not line.strip().startswith(">")
                       ][:HANDOVER_RECENT] or ["—"]

    recent_progress = _recent_progress(_progress_path(root, cfg), by_time=True)
    if progress_clip is not None:
        recent_progress = [_clip(line, progress_clip) for line in recent_progress]

    if include_next_step and portfolio is not None:
        # S5：portfolio Next Step 同口径——只取未完成首条，不整段拼行。
        next_text, next_done = _pick_next_step(
            portfolio.sections.get("Next Step", []))
        if next_done:
            next_text = f"{next_text}（另有 {next_done} 条已完成）"
        next_step = _clip(next_text, HANDOVER_STREAM_NEXT_STEP_MAX) or "—"
    else:
        next_step = "—"

    out = ["## Goal"] + _handover_goal_lines(portfolio, goal_lines_count)
    out += ["## Next Step", next_step]
    out.append("## 活跃流")
    stream_start = len(out)
    out += active or ["- 无"]
    stream_count = len(active) or 1
    out += ["## 待 Captain"] + (captain or ["无"])
    out += _notification_lines(root, _pending_notifications(root))
    out += ["## 最近 progress（按时间最新 3 条）"] + recent_progress
    out += ["## 最近完成（最近 3 条）"] + recent_done
    out += [
        "## 证据入口",
        f"- task_plan: `{pdir}/task_plan.md`",
        f"- progress: `{pdir}/progress.md`",
        f"- feedback: `{pdir}/feedback.md`",
        f"- archive: `{ARCHIVE_DIR}/`",
        "## 看板",
        _fresh_state(root, cfg, plans),
    ]
    return out, stream_start, stream_count


def _handover_capped_note(clipped: list[str]) -> str:
    """封顶说明（B-1）：按实际被截分项归因，不再固定只归因 feedback。"""
    names = "、".join(name for key, name in HANDOVER_BUDGET_PART_NAMES
                     if key in clipped) or "超出分项"
    return (f"- 预算已封顶：{names} 按上限截计（封顶前原值见上），"
            "超出的部分不计入必读、其余按需 grep")


def _handover_budget_lines(budget: dict) -> list[str]:
    out = [
        "## 交接必读预算",
        f"- 本次必读字节：{budget['total']}（阈值 {HANDOVER_BUDGET_BYTES}；"
        f"摘要 {budget['summary']} / brief {budget['brief']} / "
        f"看板（不整读）{budget['board']} / 活跃流 {budget['streams']} / "
        f"feedback {budget['feedback']} / handoff {budget['handoff']}）",
    ]
    if budget.get("capped") or budget.get("over_budget"):
        raw = budget["raw"]
        out.append(
            f"- 封顶前实际必读：{budget['raw_total']}（摘要 {raw['summary']} / "
            f"brief {raw['brief']} / 活跃流 {raw['streams']} / "
            f"feedback {raw['feedback']} / handoff {raw['handoff']}）")
    out.append(HANDOVER_READONLY_NOTE)
    if budget.get("over_budget"):
        out.append(HANDOVER_BUDGET_HINT)
    if budget.get("capped"):
        out.append(_handover_capped_note(budget["clipped"]))
    if budget["raw"]["handoff"] > HANDOVER_HANDOFF_WARN_BYTES:
        out.append(
            f"- guard.handoff 过大（{budget['raw']['handoff']} B）：交接者需实读该文件，"
            "先清理/精简再交接；其余按需 grep")
    return out


def _text_bytes(lines: list[str]) -> int:
    return len(("\n".join(lines) + "\n").encode("utf-8"))


def _hard_truncate(lines: list[str], marker: str, limit: int) -> list[str]:
    """最后兜底：按行保留前缀 + 截断标记，保证输出 ≤limit 字节（段头在前优先保留）。"""
    kept: list[str] = []
    used = 0
    marker_bytes = len(marker.encode("utf-8")) + 1
    for line in lines:
        cost = len(line.encode("utf-8")) + 1
        if used + cost + marker_bytes > limit:
            break
        kept.append(line)
        used += cost
    return kept + [marker]


# 超限确定性截断顺序（V3/D-3）：最近完成 → 最近 progress → 活跃流条数 →
# portfolio Next Step → Goal；最后仍超才按字节硬截断（必备段标题/首条在前）。
HANDOVER_SHRINK_STEPS: tuple[dict, ...] = (
    {},
    {"drop_recent_done": True},
    {"drop_recent_done": True, "progress_clip": HANDOVER_PROGRESS_CLIP},
    {"drop_recent_done": True, "progress_clip": HANDOVER_PROGRESS_CLIP, "max_streams": 1},
    {"drop_recent_done": True, "progress_clip": HANDOVER_PROGRESS_CLIP,
     "max_streams": 1, "include_next_step": False},
    {"drop_recent_done": True, "progress_clip": HANDOVER_PROGRESS_CLIP,
     "max_streams": 1, "include_next_step": False, "goal_lines_count": 1},
)


def _unread_receipts(root: Path) -> tuple[list[dict], str, int]:
    """inbox 未读回执（inbox 文件为真源，已读游标只扣减）：返回（未读条目, 诊断, 全量数）。

    缺失/损坏一律降级：无 crew 目录/inbox 返回空列表与原因；游标损坏按全量未读计。
    """
    try:
        crew = crew_dir(root)
    except CrewPathsError as exc:
        return [], f"crew 目录不可解析（{exc}）", 0
    folder = crew / "inbox"
    if not folder.is_dir():
        return [], "inbox 目录不存在", 0
    entries: list[dict] = []
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if str(data.get("kind") or "receipt") == "notification":
            continue  # 跨项目通知随 handover「未处理通知」段，不重复计入未读回执
        entries.append({
            "receipt_id": str(data.get("receipt_id") or path.stem),
            "status": str(data.get("status") or "-"),
            "from": str(data.get("from") or "-"),
            "task": str(data.get("task") or "-"),
            "ts": str(data.get("ts") or ""),
        })
    read_ids: set[str] = set()
    note = "游标未就绪（按 inbox 全部回执计未读）"
    cursor = crew / "inbox-read-cursor.json"
    if cursor.is_file():
        try:
            data = json.loads(cursor.read_text(encoding="utf-8"))
            read = data.get("read") if isinstance(data, dict) else None
        except (OSError, ValueError) as exc:
            note = f"游标损坏，按全部回执计未读（{exc}）"
        else:
            if isinstance(read, dict):
                read_ids = {str(key) for key in read}
                note = f"游标已就绪（{len(read_ids)} 条已读）"
            else:
                note = "游标损坏，按全部回执计未读（缺 read 对象）"
    entries.sort(key=lambda item: (item["ts"], item["receipt_id"]), reverse=True)
    return [item for item in entries if item["receipt_id"] not in read_ids], note, len(entries)


def _report_receipts(root: Path) -> list[dict]:
    """inbox 全量回执（含已读；只读派生，不改文件、不删回执）。

    缺 crew 目录/inbox/坏 JSON 一律跳过（视图降级，不崩）；`kind=notification`
    的跨项目通知不计入。`decisions_needed` 只计数，不复制正文（正文回执为真源）。
    """
    try:
        crew = crew_dir(root)
    except CrewPathsError:
        return []
    folder = crew / "inbox"
    if not folder.is_dir():
        return []
    receipts: list[dict] = []
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if str(data.get("kind") or "receipt") == "notification":
            continue
        decisions = data.get("decisions_needed")
        evidence = data.get("evidence")
        findings = data.get("findings")
        receipts.append({
            "receipt_id": str(data.get("receipt_id") or path.stem),
            "status": str(data.get("status") or "—"),
            "task": str(data.get("task") or ""),
            "work_slot": str(data.get("work_slot") or ""),
            "summary": str(data.get("summary") or ""),
            "phase": str(data.get("phase") or ""),
            "ts": str(data.get("ts") or ""),
            "decisions": len(decisions) if isinstance(decisions, list) else 0,
            # 承诺视图（2.2.34 工单 08）：done 回执 evidence 非空与签认/关联匹配用；
            # 只读派生，不影响既有 --reports 字段口径。
            "evidence": [str(item) for item in evidence]
            if isinstance(evidence, list) else [],
            "findings": [str(item) for item in findings]
            if isinstance(findings, list) else [],
        })
    return receipts


def _guard_handoff_line(root: Path) -> str:
    """guard.handoff 的 phase + guard.lock 的 pid；缺失/坏文件标「未知」，不崩。"""
    try:
        crew = crew_dir(root)
    except CrewPathsError:
        return "phase=未知；pid=未知（crew 目录不可解析）"
    phase = "未知"
    try:
        text = (crew / "guard.handoff").read_text(encoding="utf-8")
    except OSError:
        pass
    else:
        fields = {}
        for line in text.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                fields[key.strip()] = value.strip()
        phase = fields.get("phase") or "未知"
    pid = "未知"
    try:
        first = (crew / "guard.lock").read_text(encoding="utf-8").splitlines()[0]
        pid = str(int(first.strip()))
    except (OSError, ValueError, IndexError):
        pass
    if pid == "未知":
        return f"phase={phase}；pid=未知（guard.lock 缺失/不可解析）"
    return f"phase={phase}；pid={pid}（{'存活' if _pid_alive(int(pid)) else '不存活'}）"


def _digest_cap(lines: list[str], limit: int) -> list[str]:
    """按字节封顶（段头在前优先保留），超限追加统一截断标注。"""
    if _text_bytes(lines) <= limit:
        return lines
    kept: list[str] = []
    used = 0
    reserve = len(DIGEST_TRUNCATED_MARK.encode("utf-8")) + 1
    for line in lines:
        cost = len(line.encode("utf-8")) + 1
        if used + cost + reserve > limit:
            break
        kept.append(line)
        used += cost
    return kept + [DIGEST_TRUNCATED_MARK]


def _drop_section(lines: list[str], header: str) -> list[str]:
    """删掉 `## header` 起到下一个 `## ` 前的整段。"""
    out: list[str] = []
    skipping = False
    for line in lines:
        if line.startswith(header):
            skipping = True
            continue
        if skipping and line.startswith("## "):
            skipping = False
        if not skipping:
            out.append(line)
    return out


def _digest_stream_names(portfolio: Plan | None, plans: list[Plan]) -> dict[str, str]:
    """plan 相对路径 → portfolio 流名（与 --brief / --handover 同口径）。"""
    if portfolio is None:
        return {}
    index = {p.rel: p for p in plans}
    names: dict[str, str] = {}
    for name, lines in _iter_streams(portfolio):
        ref = next((PLAN_REF_RE.match(l).group(1) for l in lines if PLAN_REF_RE.match(l)), "")
        target = index.get(ref.split("#")[0])
        if target is not None:
            names[target.rel] = name
    names.setdefault(portfolio.rel, "portfolio")
    return names


_clip = plan_doc.clip


def _stream_captain_count(plan: Plan) -> int:
    """该流自身待 Captain 条目数：Backlog 状态列命中行 + 业务链状态列 ⏸ 节点。"""
    count = sum(1 for row in _tables(plan.sections.get("Backlog", []))
                if _row_is_captain(row))
    return count + sum(1 for _, mark, _ in plan.chain if mark == "captain")


def _today_changes(root: Path, cfg: dict, today: str) -> list[str]:
    """今日变化：progress 顶部带今日日期的条目（≤BRIEF_MAX_TODAY 条 + 溢出注）；
    无今日条目时给出最近日期或缺失提示，保证该节恒有可读输出。"""
    entries = _recent_progress(_progress_path(root, cfg), count=BRIEF_TODAY_SCAN)
    dated = [entry for entry in entries if PROGRESS_ENTRY_RE.match(entry)]
    today_entries = [entry for entry in dated if entry.startswith(f"- {today}")]
    if not today_entries:
        if not dated:
            return [entries[0] if entries and entries[0].startswith("无")
                    else "无（progress 无日期条目）"]
        return [f"无（今日无 progress 记录；最近：{dated[0][2:12]}）"]
    lines = [f"- {_clip(entry[2:], BRIEF_TODAY_CELL_MAX)}"
             for entry in today_entries[:BRIEF_MAX_TODAY]]
    hidden = len(today_entries) - BRIEF_MAX_TODAY
    if hidden > 0:
        lines.append(f"- …另有 {hidden} 条（见 progress）")
    return lines


def _phase_struct_fields(plan: Plan, phase_name: str) -> tuple[str, str]:
    """活跃 Phase 块的结构化字段（2.2.31 board-align）：（依赖, 预计结束 MM-DD）。

    - 依赖：`- 依赖:` 行文本；无该行 → 「—」。
    - 预计结束：`- 在途:` 行中「预计结束 MM-DD」（容忍 `MM-DD HH:MM`）；无该行/
      无该字段/格式异常 → 「—」（格式异常由 --lint 卫生提醒提示，看板不猜）。
    phase_name 不存在（如收口态别名）时返回双「—」。
    """
    deps, eta = "—", "—"
    try:
        lines = plan.path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return deps, eta
    in_block = False
    for line in lines:
        head = PHASE_RE.match(line)
        if head:
            in_block = head.group(1) == phase_name
            continue
        if not in_block:
            continue
        if line.startswith("## "):
            break
        stripped = line.strip()
        m = STRUCT_DEPS_RE.match(stripped)
        if m:
            deps = m.group(1).strip() or "—"
            continue
        m = STRUCT_ONGOING_RE.match(stripped)
        if m:
            eta_m = ETA_FIELD_RE.search(m.group(1))
            if eta_m:
                eta = eta_m.group(1)
    return deps, eta


def _stream_table_row(name: str, target: Plan | None, fallback_health: str = "",
                      portfolio: Plan | None = None) -> str:
    """流表一行（看板与 --brief 同口径）：流/阶段/阶段完成数+健康/下一步一句话 ≤60 字符/
    待 Captain 数/依赖/预计结束（2.2.31 board-align 两列）；无 plan 的流按「Backlog 承载」占位。

    依赖/预计结束读 portfolio 同名 Phase 块的 `- 依赖:`/`- 在途:` 行（单一来源；
    name 即 portfolio Phase 名）；portfolio 缺省时回落 target plan 同名 Phase 块。"""
    deps, eta = "—", "—"
    fields_plan = portfolio if portfolio is not None else target
    if fields_plan is not None:
        deps, eta = _phase_struct_fields(fields_plan, name)
    if target is None:
        return f"| {_clip(cell(name), BOARD_CELL_CLIP)} | — | —（Backlog 承载） | — | 0 | {deps} | {eta} |"
    next_step = _next_step_pick(target)
    return (
        f"| {_clip(cell(name), BOARD_CELL_CLIP)} "
        f"| {_clip(cell(current_phase(target)), BOARD_CELL_CLIP)} "
        f"| {target.complete}/{target.total} {target.health or fallback_health} "
        f"| {cell(_clip(_todo_body(next_step), BRIEF_NEXT_STEP_CELL_MAX))} "
        f"| {_stream_captain_count(target)} "
        f"| {cell(_clip(deps, BRIEF_NEXT_STEP_CELL_MAX))} "
        f"| {eta} |"
    )


def _fit_board(lines: list[str], pdir: str) -> list[str]:
    """看板体量硬上限（D-4）：超 120 行/24KB 时按行保留前缀 + 截断指针（确定性）；
    头部（标题/生成说明/指纹行）优先保留，`--check-fresh` 指纹机制不受影响。"""
    if len(lines) <= BOARD_MAX_LINES and _text_bytes(lines) <= BOARD_MAX_BYTES:
        return lines
    hint = (f"> 已截断：超出 {BOARD_MAX_LINES} 行/{BOARD_MAX_BYTES}B 上限，"
            f"详情见 `{pdir}/task_plan.md` 或 `--handover`。")
    limit = BOARD_MAX_BYTES - len(hint.encode("utf-8")) - 1
    kept: list[str] = []
    used = 0
    for line in lines:
        cost = len(line.encode("utf-8")) + 1
        if len(kept) >= BOARD_MAX_LINES - 2 or used + cost > limit:
            break
        kept.append(line)
        used += cost
    return kept + ["", hint]


def _render_brief(root: Path, cfg: dict, plans: list[Plan]) -> tuple[list[str], int]:
    """一屏摘要行（--brief 与 --handover 预算共用同一渲染口径）：活跃流表（流/阶段/
    阶段完成数+健康/下一步/待 Captain 计数）+ 待 Captain 摘要（portfolio C 前缀与 ⏸ 项 +
    各流 Backlog/业务链 ⏸）+ 今日变化（progress 今日条目 ≤3 行）；末尾附卫生 lint
    提醒计数。返回 (≤BRIEF_MAX_LINES 行的输出, 截断前超出行数；0=未截断)。"""
    pattern = cfg["portfolioMatch"]
    portfolio = next((p for p in plans if fnmatch.fnmatch(p.path.parent.name, pattern)), None)
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    out = [f"# 进度速览（{now.strftime('%Y-%m-%d %H:%M')}） · 看板"
           f"{_fresh_state(root, cfg, plans)}", ""]

    streams = _ordered_active_streams(plans, portfolio)
    name_by_rel: dict[str, str] = {target.rel: name for name, target in streams}
    if portfolio is None:
        out += [f"> 未找到 portfolio plan（`.planning/{pattern}/task_plan.md`）；"
                "活跃流按各流 plan 派生。", ""]
        captain: list[str] = []
    else:
        name_by_rel.setdefault(portfolio.rel, "portfolio")  # portfolio 自身条目标注简名
        captain = _captain_lines(plans, portfolio, cfg["backlog"]["captainPrefix"], name_by_rel)
    if portfolio is not None or streams:
        out += [BRIEF_TABLE_HEADER, "|---|---|---|---|---|---|---|"]
        for name, target in streams[:BRIEF_MAX_STREAMS]:
            out.append(_stream_table_row(name, target, portfolio=portfolio))
        if len(streams) > BRIEF_MAX_STREAMS:
            out.append(f"- …另有 {len(streams) - BRIEF_MAX_STREAMS} 个活跃流"
                       "（见看板流表 / --handover）")
        elif not streams:
            out.append("无活跃流（各流 plan 均 complete 且近 "
                       f"{ACTIVE_PROGRESS_DAYS} 天无 progress）。")
    if portfolio is not None:
        out += ["", f"## 待 Captain（{len(captain)} 条）"]
        if captain:
            out += [_clip(line, BRIEF_CAPTAIN_CELL_MAX)
                    for line in captain[:BRIEF_MAX_CAPTAIN]]
            hidden = len(captain) - BRIEF_MAX_CAPTAIN
            if hidden > 0:
                out.append(f"- …另有 {hidden} 条（见看板 / --handover）")
        else:
            out.append("无")
        out.append("")

    out.append(f"## 今日变化（{today}）")
    out += _today_changes(root, cfg, today)
    hygiene = hygiene_issues(plans)
    if hygiene:
        out += ["",
                f"> lint 提醒 {len(hygiene)} 条"
                "（`python3 scripts/plan-status.py --lint` 查看，不阻断）。"]
    exceeded = 0
    if len(out) > BRIEF_MAX_LINES:
        exceeded = len(out)
        out = out[: BRIEF_MAX_LINES - 1] + [
            "- …（已截断：完整内容见看板 / --handover）"
        ]
    return out, exceeded


def reports(root: Path, cfg: dict, plans: list[Plan]) -> int:
    """回执派生视图（只读，不注入、不打断）：每流一行 = 流名 / 阶段 / 最新回执状态 /
    结果摘要 / decisions_needed 数；受看板同口径预算（120 行 / 24KB）约束。

    数据来源＝inbox 回执 + 各流 plan（不新增真源）：流名取 portfolio Phase 名；
    阶段优先最新回执自带 `phase`，缺失回退 plan `current_phase`；最新回执按流目录名
    （`.planning/<dir>/`）匹配 task/work_slot 子串、ts 取最大；无对应回执标「未上报」。
    `--decisions` 单独列待 Captain 项（plan 侧 ⏸ 节，不在此重复）。
    """
    now = datetime.now()
    pattern = cfg["portfolioMatch"]
    portfolio = next((p for p in plans if fnmatch.fnmatch(p.path.parent.name, pattern)), None)
    pdir = str(cfg.get("portfolioDir") or ".planning/portfolio").rstrip("/")
    names = _digest_stream_names(portfolio, plans)
    receipts = _report_receipts(root)
    streams = [p for p in plans if p is not portfolio]

    out = [
        f"# 回执派生视图（{now.strftime('%Y-%m-%d %H:%M')}） · 只读 .planning + inbox",
        "",
        REPORT_TABLE_HEADER,
        "|---|---|---|---|---|",
    ]
    for plan in streams:
        key = plan.path.parent.name.lower()
        matched = [r for r in receipts
                   if key and (key in r["task"].lower() or key in r["work_slot"].lower())]
        matched.sort(key=lambda r: (r["ts"], r["receipt_id"]))
        latest = matched[-1] if matched else None
        name = names.get(plan.rel) or plan.title or plan.path.parent.name
        phase = (latest["phase"] if latest and latest["phase"]
                 else current_phase(plan))
        status = latest["status"] if latest else "未上报"
        summary = (_clip(latest["summary"], REPORT_SUMMARY_CELL_MAX)
                   if latest else "—")
        decisions = latest["decisions"] if latest else 0
        out.append(
            f"| {cell(_clip(name, BRIEF_NEXT_STEP_CELL_MAX))} "
            f"| {cell(_clip(phase, REPORT_PHASE_CELL_MAX))} "
            f"| {cell(status)} | {cell(summary)} | {decisions} |")
    if not streams:
        out.append("| — | — | — | 无流 plan | 0 |")
    out += [
        "",
        "> 派生口径：最新回执按 task/work_slot 含流目录名匹配；`待决策`＝该回执 "
        "`decisions_needed` 条数；待 Captain 全量用 `--decisions`，未读回执用 "
        "`crew-msg.py ls --unread`。",
    ]
    sys.stdout.write("\n".join(_fit_board(out, pdir)) + "\n")
    return 0


PROMISE_TARGET_CELL_MAX = 60
PROMISE_TABLE_HEADER = "| ID | 目标 | 派生状态 | 证据指针 | 最后更新 |"


def promises_view(root: Path, cfg: dict, plans: list[Plan]) -> int:
    """承诺视图（全量，只读派生）：每个 portfolio Backlog C 行一行。

    状态由证据派生（见 derive_promises），不写回 C 行、不建台账；格式不符只告警
    （stderr）不崩。数据源缺失时降级为一句说明，rc=0。
    """
    now = datetime.now()
    pdir = str(cfg.get("portfolioDir") or ".planning/portfolio").rstrip("/")
    items, warnings = derive_promises(root, cfg, plans)
    for warning in warnings:
        print(f"[警告] {warning}", file=sys.stderr)
    out = [f"# 承诺视图（{len(items)} 条，{now.strftime('%Y-%m-%d %H:%M')}） · 只读派生"]
    if not items:
        out += ["", "- 无登记：portfolio Backlog 无 C 行（或未找到 portfolio plan）。"]
        sys.stdout.write("\n".join(out) + "\n")
        return 0
    out += ["", PROMISE_TABLE_HEADER, "|---|---|---|---|---|"]
    for item in items:
        out.append(
            f"| {cell(item['id'])} "
            f"| {cell(_clip(item['target'], PROMISE_TARGET_CELL_MAX))} "
            f"| {cell(item['state'])} "
            f"| {cell(_clip(item['evidence'], PROMISE_TARGET_CELL_MAX))} "
            f"| {cell(item['last_update'])} |")
    out += [
        "",
        "> 派生口径：已验收＝C 行完成且有签认记录；搁置＝⏸/待 Captain；"
        "已实现＝done 回执且 evidence 非空；在跑＝活工位或相关 Phase in_progress；"
        "已派＝有 ticket（`.scratch/*/issues/`）或 T 行引用；待派＝无证据。"
        "格式告警见 stderr；真源仍是 " + f"`{pdir}/task_plan.md` Backlog。",
    ]
    sys.stdout.write("\n".join(_fit_board(out, pdir)) + "\n")
    return 0


def decisions(cfg: dict, plans: list[Plan]) -> int:
    """待 Captain 决策清单（只读）：复用看板同一「待 Captain」节（portfolio C 前缀 /
    Backlog ⏸ / 业务链 ⏸），全量展开，不截断到 3 条；不新增重复数据源。"""
    now = datetime.now()
    pattern = cfg["portfolioMatch"]
    portfolio = next((p for p in plans if fnmatch.fnmatch(p.path.parent.name, pattern)), None)
    pdir = str(cfg.get("portfolioDir") or ".planning/portfolio").rstrip("/")
    out = [f"# 待 Captain 决策（{now.strftime('%Y-%m-%d %H:%M')}） · 只读 plan"]
    if portfolio is None:
        out += ["", f"> 未找到 portfolio plan（`.planning/{pattern}/task_plan.md`），"
                    "无法汇总待 Captain 条目。"]
    else:
        captain = _captain_lines(
            plans, portfolio, cfg["backlog"]["captainPrefix"],
            _digest_stream_names(portfolio, plans))
        out += ["", f"## 待 Captain（{len(captain)} 条）"]
        out += captain or ["- 无"]
        out += ["", f"- 指针：`{pdir}/task_plan.md` Backlog 与 "
                    "`.planning/*/task_plan.md`（grep ⏸ / 待 Captain）"]
    sys.stdout.write("\n".join(_fit_board(out, pdir)) + "\n")
    return 0


def _atomic_write(path: Path, text: str, mode: int | None = None) -> None:
    """原子替换（共享唯一实现）；mode 缺省沿用目标现有权限。"""
    crew_util.atomic_write_text(path, text, mode=mode)


def _rotate_partition(lines: list[str], blocks: list[tuple[int, int]],
                      keep: int) -> tuple[list[int], list[int], set[int]]:
    """按条目时间切分保留/移出集；受保护条目强制保留。
    sorted 稳定：同键保持输入序（=文件内相对顺序），二次运行同结果。"""
    total = len(blocks)
    order = sorted(range(total), key=lambda i: _rotate_key(lines, blocks[i]))
    protected = {i for i, block in enumerate(blocks)
                 if _progress_entry_protected(lines, block)}
    keep_set = set(order[total - keep:]) | protected
    kept_idx = [i for i in order if i in keep_set]         # 时间升序
    removed_idx = [i for i in order if i not in keep_set]  # 时间升序
    return kept_idx, removed_idx, protected


def _rotate_rewrite_live(raw_lines: list[str], blocks: list[tuple[int, int]],
                         removed: list[tuple[int, int]], trimmed_idx: list[int],
                         entry_max_bytes: int, archive_rel: str,
                         protected: set[int] | frozenset[int] = frozenset()) -> str:
    """移除归档块、把超长保留块替换为摘要，其余字节原样；返回新 live 正文。"""
    drop = {i for start, end in removed for i in range(start, end)}
    replacements = {
        blocks[i][0]: (blocks[i][1],
                       _trim_entry_block(raw_lines[blocks[i][0]:blocks[i][1]],
                                         entry_max_bytes, archive_rel,
                                         protected=i in protected))
        for i in trimmed_idx
    }
    parts: list[str] = []
    i = 0
    while i < len(raw_lines):
        if i in replacements:
            end, summary = replacements[i]
            parts.append(summary)
            i = end
            continue
        if i not in drop:
            parts.append(raw_lines[i])
        i += 1
    remaining = "".join(parts)
    if remaining and not remaining.endswith("\n"):
        remaining += "\n"
    return remaining


def _rotate_pointer(removed_n: int, trimmed_n: int, keep: int,
                    entry_max_bytes: int, archive_rel: str, date_dash: str) -> str:
    """live 尾部归档指针（`> ` 开头，非条目，不会被二次 rotate 计数）。"""
    if removed_n:
        pointer = (f"> {date_dash} 归档：{removed_n} 条 progress "
                   f"已移入 `{archive_rel}`（--keep {keep}）")
        if trimmed_n:
            pointer += (f"；另 {trimmed_n} 条保留条目超 {entry_max_bytes} "
                        f"字节已截断，全文同归档")
        return pointer + "。\n"
    return (f"> {date_dash} 归档：{trimmed_n} 条保留条目超 "
            f"{entry_max_bytes} 字节已截断，全文见 `{archive_rel}`。\n")


def _rotate_archive_body(raw_lines: list[str], blocks: list[tuple[int, int]],
                         removed: list[tuple[int, int]], trimmed_idx: list[int],
                         entry_max_bytes: int) -> str:
    """归档正文：被移出条目全文 + 被截断保留条目全文（无数据丢失）。"""
    body_parts: list[str] = []
    if removed:
        body_parts.append("\n\n".join("".join(raw_lines[s:e]).rstrip("\r\n")
                                      for s, e in removed))
    if trimmed_idx:
        full = "\n\n".join(
            "".join(raw_lines[blocks[i][0]:blocks[i][1]]).rstrip("\r\n")
            for i in trimmed_idx)
        body_parts.append(f"## 保留条目全文（超出 {entry_max_bytes} 字节截断补档）\n\n{full}")
    return "\n\n".join(part for part in body_parts if part)


def _rotate_archive_text(path: Path, root: Path, *, date_dash: str, boundary: str,
                         kept_label: str, kept_span: str, trim_line: str,
                         before_lines: int, before_bytes: int, after_lines: int,
                         after_bytes: int, digest: str, body: str) -> str:
    """拼装归档头（来源/边界/守恒/校验）+ 正文。"""
    role = os.environ.get("CREW_ROLE") or "unknown"
    return (
        f"# progress 归档（{date_dash}）\n\n"
        f"> 来源：`{path.relative_to(root).as_posix()}`\n"
        f"> 归档日期：{datetime.now().strftime('%Y-%m-%d %H:%M')}\n"
        f"> 截止边界：{boundary}；"
        f"{kept_label}（{kept_span}）\n"
        f"{trim_line}"
        f"> 行数：{before_lines} → {after_lines}；字节：{before_bytes} → {after_bytes}\n"
        f"> 源文件归档前 sha256：{digest}\n"
        f"> 操作角色：{role}\n\n"
    ) + body + "\n"


def _rotate_plan(root: Path, cfg: dict, keep: int,
                 entry_max_bytes: int = ROTATE_ENTRY_MAX_BYTES) -> dict | None:
    """计算轮转产物（纯函数式，不落盘）；无移出且无需瘦身时返回 None（幂等）。
    含待 Captain/未决/⏸/⚠ 的条目受保护必须留在 live（R2）：归档集=时间序最旧但不
    受保护的条目，保留集=最新 keep 条 ∪ 受保护条目。
    T229：保留集单条超过 entry_max_bytes 即截断为摘要（首行时间戳保留），被截全文
    随归档落盘；归档按「轮转月份」分片 `_archive/progress-YYYYMM.md`（同月追加不覆盖）。
    受保护块（待 Captain/未决/⏸/⚠）不归档；超长时只保留首行 + 含标记行、其余截断归档，
    标记不截掉，避免二次 rotate 误归档（P1-1/T234）。
    `total <= keep` 但存在超长保留条目时仍会瘦身（不再直接跳过）。"""
    path = _progress_path(root, cfg)
    if not path.is_file():
        return None
    entry_max_bytes = max(ROTATE_ENTRY_MIN_BYTES, entry_max_bytes)
    source = path.read_text(encoding="utf-8")
    raw_lines = source.splitlines(keepends=True)
    lines = [line.rstrip("\r\n") for line in raw_lines]
    blocks, fallback = _entry_blocks(lines, include_heading_entries=True)
    total = len(blocks)
    kept_idx, removed_idx, protected = _rotate_partition(lines, blocks, keep)
    removed = [blocks[i] for i in sorted(removed_idx)]  # 归档块按文件顺序拼接
    # 保留集里超过单条上限的条目 → 截断摘要，被截全文进归档。
    # 受保护块（P1-1/T234）：日期标题块保留标记行、其余截断；bullet 条目维持 T229
    # 整条不截断。已截断块不再重复处理（幂等）。
    trimmed_idx = [i for i in kept_idx
                   if _entry_block_bytes(raw_lines[blocks[i][0]:blocks[i][1]])
                   > entry_max_bytes
                   and ROTATE_TRIM_MARK not in "".join(
                       raw_lines[blocks[i][0]:blocks[i][1]])
                   and not (i in protected
                            and not _DATE_HEADING_RE.match(lines[blocks[i][0]]))]
    if not removed_idx and not trimmed_idx:
        return None
    date = datetime.now().strftime("%Y%m%d")
    date_dash = f"{date[:4]}-{date[4:6]}-{date[6:]}"
    archive_path = root / ARCHIVE_DIR / f"progress-{date[:6]}.md"
    archive_rel = archive_path.relative_to(root).as_posix()
    remaining = _rotate_rewrite_live(raw_lines, blocks, removed, trimmed_idx,
                                     entry_max_bytes, archive_rel, protected)
    new_live = remaining + _rotate_pointer(
        len(removed), len(trimmed_idx), keep, entry_max_bytes, archive_rel, date_dash)

    def _stamp(idx: int) -> str:
        return _entry_stamp(lines, blocks[idx])

    archive_span = (f"{_stamp(removed_idx[0])} → {_stamp(removed_idx[-1])}"
                    if removed_idx else "—")
    kept_span = (f"{_stamp(kept_idx[0])} → {_stamp(kept_idx[-1])}"
                 if kept_idx else "—")
    kept_label = (f"保留最近 {keep} 条" if not protected
                  else f"保留 {len(kept_idx)} 条（其中 {len(protected)} 条受保护）")
    before_lines, before_bytes = len(source.splitlines()), len(source.encode("utf-8"))
    after_lines, after_bytes = len(new_live.splitlines()), len(new_live.encode("utf-8"))
    body = _rotate_archive_body(raw_lines, blocks, removed, trimmed_idx, entry_max_bytes)
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    boundary = (f"归档 {len(removed)} 条（{archive_span}）" if removed_idx
                else f"截断补档 {len(trimmed_idx)} 条")
    trim_line = (
        f"> 截断补档：{len(trimmed_idx)} 条保留条目超出 {entry_max_bytes} 字节，"
        f"全文见「保留条目全文」段\n" if trimmed_idx else "")
    archive_text = _rotate_archive_text(
        path, root, date_dash=date_dash, boundary=boundary, kept_label=kept_label,
        kept_span=kept_span, trim_line=trim_line, before_lines=before_lines,
        before_bytes=before_bytes, after_lines=after_lines, after_bytes=after_bytes,
        digest=digest, body=body)
    return {
        "path": path, "rel": path.relative_to(root).as_posix(),
        "total": total, "keep": keep, "fallback": fallback,
        "removed": len(removed), "archive_span": archive_span, "kept_span": kept_span,
        "trimmed": len(trimmed_idx), "entry_max_bytes": entry_max_bytes,
        "before_lines": before_lines, "before_bytes": before_bytes,
        "after_lines": after_lines, "after_bytes": after_bytes,
        "archive_path": archive_path, "archive_rel": archive_rel,
        "archive_text": archive_text, "new_live": new_live,
        "digest": digest, "boundary": boundary,
        "protected": len(protected), "kept": len(kept_idx),
        "mode": stat.S_IMODE(path.stat().st_mode),
    }


def _print_rotate_plan(plan: dict) -> None:
    print(f"[rotate] progress：{plan['rel']}")
    print(f"  条目：{plan['total']} → 保留 {plan['kept']}，移出 {plan['removed']}")
    if plan.get("protected"):
        print(f"  受保护保留：{plan['protected']} 条（含待 Captain/未决/⏸/⚠，禁止归档）")
    print(f"  保留集时间戳：{plan['kept_span']}")
    print(f"  归档集时间戳：{plan['archive_span']}")
    if plan.get("trimmed"):
        print(f"  保留条目瘦身：{plan['trimmed']} 条超 {plan['entry_max_bytes']} 字节，"
              f"已截断为摘要（全文入归档）")
    print(f"  行数：{plan['before_lines']} → {plan['after_lines']}；"
          f"字节：{plan['before_bytes']} → {plan['after_bytes']}")
    trim_note = f" + 瘦身补档 {plan['trimmed']} 条" if plan.get("trimmed") else ""
    print(f"  归档：{plan['archive_rel']}（移出 {plan['removed']} 条{trim_note}）")
    if plan["fallback"]:
        print(f"  提示：未找到 `## {PROGRESS_SECTION}` 节，已按 `##`/`-` YYYY-MM-DD "
              f"通用条目兜底计条目。")


def _heading_sections(lines: list[str]) -> list[tuple[str, int, int]]:
    """`## ` 二级标题分区 [(名称, 标题行下标, 结束下标(独占))]；`### ` 不计入。"""
    heads = [i for i, line in enumerate(lines) if line.startswith("## ")]
    return [(lines[i][3:].strip(), i, heads[pos + 1] if pos + 1 < len(heads) else len(lines))
            for pos, i in enumerate(heads)]


def _archive_plan_common(root: Path, path: Path, source: str, new_live: str, date: str,
                         boundary: str, body: str, title: str) -> dict:
    """三台账共用归档头字段与守恒统计；archive_text/body 由各台账拼装。"""
    archive_path = root / ARCHIVE_DIR / f"{title}-{date}.md"
    archive_rel = archive_path.relative_to(root).as_posix()
    before_lines, before_bytes = len(source.splitlines()), len(source.encode("utf-8"))
    after_lines, after_bytes = len(new_live.splitlines()), len(new_live.encode("utf-8"))
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    role = os.environ.get("CREW_ROLE") or "unknown"
    archive_text = (
        f"# {title} 归档（{date[:4]}-{date[4:6]}-{date[6:]}）\n\n"
        f"> 来源：`{path.relative_to(root).as_posix()}`\n"
        f"> 归档日期：{datetime.now().strftime('%Y-%m-%d %H:%M')}\n"
        f"> 截止边界：{boundary}；\n"
        f"> 行数：{before_lines} → {after_lines}；字节：{before_bytes} → {after_bytes}\n"
        f"> 源文件归档前 sha256：{digest}\n"
        f"> 操作角色：{role}\n\n"
    ) + body + "\n"
    return {
        "path": path, "rel": path.relative_to(root).as_posix(),
        "before_lines": before_lines, "before_bytes": before_bytes,
        "after_lines": after_lines, "after_bytes": after_bytes,
        "archive_path": archive_path, "archive_rel": archive_rel,
        "archive_text": archive_text, "new_live": new_live,
        "digest": digest, "boundary": boundary,
        "mode": stat.S_IMODE(path.stat().st_mode),
    }


def _task_plan_rotate_plan(root: Path, cfg: dict, keep: int) -> dict | None:
    """task_plan 轮转计划（纯函数式，不落盘）：`## 最近完成` 保留文件前 keep 条
    （最近在顶部），其余移出；已完成 Phase 只留标题/- plan:/- owner:/- 依赖:/- 在途:/
    **Status:** 骨架，明细移出。Next Step/Backlog/Decisions/Deviation 等节永不触碰。"""
    path = _portfolio_file(root, cfg, TASK_PLAN_NAME)
    source = path.read_text(encoding="utf-8")
    raw = source.splitlines(keepends=True)
    lines = [line.rstrip("\r\n") for line in raw]
    removed, recent_moved, phase_moved, recent_total, recent_keep, pointer_sections = (
        _task_plan_scan(lines, raw, keep))
    if not recent_moved and not phase_moved:
        return None
    date = datetime.now().strftime("%Y%m%d")
    archive_rel = (root / ARCHIVE_DIR / f"portfolio-{TASK_PLAN_NAME[:-3]}-{date}.md"
                   ).relative_to(root).as_posix()
    pointers = _task_plan_pointers(date, archive_rel, recent_total, keep, phase_moved)
    parts = _task_plan_archive_parts(recent_moved, phase_moved, recent_total, recent_keep)
    new_live = _task_plan_apply_lines(raw, removed, pointer_sections, pointers)
    boundary = (f"{RECENT_DONE_SECTION}归档 {recent_total - recent_keep} 条"
                f"（保留 {recent_keep}）；已完成阶段明细 "
                f"{sum(len(d) for _, d in phase_moved)} 行（{len(phase_moved)} 个阶段）")
    plan = _archive_plan_common(root, path, source, new_live, date, boundary,
                                "\n".join(parts), f"portfolio-{TASK_PLAN_NAME[:-3]}")
    plan.update({"recent_total": recent_total, "recent_keep": recent_keep,
                 "recent_removed": recent_total - recent_keep,
                 "phase_count": len(phase_moved),
                 "phase_lines": sum(len(d) for _, d in phase_moved)})
    return plan


def _task_plan_scan(lines: list[str], raw: list[str], keep: int) -> tuple[
        set[int], list[str], list[tuple[str, list[str]]], int, int, dict[int, str]]:
    removed: set[int] = set()
    recent_moved: list[str] = []
    phase_moved: list[tuple[str, list[str]]] = []
    recent_keep = 0
    recent_total = 0
    pointer_sections: dict[int, str] = {}

    for name, head, end in _heading_sections(lines):
        if name == RECENT_DONE_SECTION:
            blocks, i = [], head + 1
            while i < end:
                if _TASK_PLAN_ITEM_RE.match(lines[i]):
                    j = i + 1
                    while j < end and lines[j][:1] in (" ", "\t"):
                        j += 1
                    blocks.append((i, j))
                    i = j
                else:
                    i += 1
            recent_total, recent_keep = len(blocks), min(keep, len(blocks))
            for start, stop in blocks[keep:]:
                removed.update(range(start, stop))
                recent_moved.extend(raw[start:stop])
            if recent_moved:
                pointer_sections[end] = "recent"
        elif name == PHASES_SECTION:
            i = head + 1
            while i < end:
                m = PHASE_RE.match(lines[i])
                if not m:
                    i += 1
                    continue
                j = i + 1
                while j < end and not PHASE_RE.match(lines[j]):
                    j += 1
                complete = any(
                    (s := STATUS_RE.search(lines[k])) and s.group(1) == "complete"
                    for k in range(i + 1, j))
                if complete:
                    detail_idx = [
                        k for k in range(i + 1, j)
                        if lines[k].strip()
                        and not lines[k].lstrip().startswith(">")  # 归档指针不是明细
                        and not STATUS_MARK_RE.search(lines[k])
                        and not _TASK_PLAN_SKELETON_RE.match(lines[k])]
                    if detail_idx:
                        phase_moved.append((lines[i], [raw[k] for k in detail_idx]))
                        removed.update(detail_idx)
                i = j
            if phase_moved:
                pointer_sections[end] = "phases"

    return removed, recent_moved, phase_moved, recent_total, recent_keep, pointer_sections


def _task_plan_pointers(date: str, archive_rel: str, recent_total: int, keep: int,
                        phase_moved: list[tuple[str, list[str]]]) -> dict[str, str]:
    return {
        "recent": (f"> {date[:4]}-{date[4:6]}-{date[6:]} 归档：{recent_total - keep} "
                   f"条「最近完成」已移入 `{archive_rel}`（--keep {keep}）。\n"),
        "phases": (f"> {date[:4]}-{date[4:6]}-{date[6:]} 归档：{len(phase_moved)} 个已完成阶段"
                   f"明细（{sum(len(d) for _, d in phase_moved)} 行）已移入 `{archive_rel}`。\n"),
    }


def _task_plan_archive_parts(recent_moved: list[str],
                             phase_moved: list[tuple[str, list[str]]],
                             recent_total: int, recent_keep: int) -> list[str]:
    parts: list[str] = []
    if recent_moved:
        parts.append(f"## {RECENT_DONE_SECTION}（归档 {recent_total - recent_keep} 条）\n\n"
                     + "".join(recent_moved).rstrip("\n") + "\n")
    if phase_moved:
        parts.append(f"## {PHASES_SECTION} 已完成阶段明细"
                     f"（归档 {len(phase_moved)} 个阶段 / "
                     f"{sum(len(d) for _, d in phase_moved)} 行）\n")
        for header, detail in phase_moved:
            parts.append(f"{header}（明细归档）\n\n" + "".join(detail).rstrip("\n") + "\n")
    return parts


def _task_plan_apply_lines(raw: list[str], removed: set[int],
                           pointer_sections: dict[int, str],
                           pointers: dict[str, str]) -> str:
    out: list[str] = []
    for i, line in enumerate(raw):
        if i in pointer_sections:
            out.append(pointers[pointer_sections[i]])
        if i not in removed:
            out.append(line)
    if len(raw) in pointer_sections:
        out.append(pointers[pointer_sections[len(raw)]])
    new_live = "".join(out)
    if new_live and not new_live.endswith("\n"):
        new_live += "\n"
    return new_live


def _print_task_plan_plan(plan: dict) -> None:
    print(f"[rotate] task_plan：{plan['rel']}")
    print(f"  最近完成：{plan['recent_total']} → 保留 {plan['recent_keep']}，"
          f"移出 {plan['recent_removed']}")
    print(f"  已完成阶段明细：{plan['phase_count']} 个阶段 / {plan['phase_lines']} 行")
    print(f"  行数：{plan['before_lines']} → {plan['after_lines']}；"
          f"字节：{plan['before_bytes']} → {plan['after_bytes']}")
    print(f"  归档：{plan['archive_rel']}")


def _feedback_rotate_plan(root: Path, cfg: dict, keep: int | None = None) -> dict | None:
    """feedback 轮转计划（纯函数式）：全文件 `| FB-` 表格行（跳过围栏代码块），
    状态单元格精确命中已闭环/已改/已归档则移出；出现待复盘状态单元格的行一律保留。
    表头、其他章节、BUG- 行与历史叙事不动。"""
    path = _portfolio_file(root, cfg, FEEDBACK_NAME)
    source = path.read_text(encoding="utf-8")
    raw = source.splitlines(keepends=True)
    lines = [line.rstrip("\r\n") for line in raw]
    in_fence = False
    removed: set[int] = set()
    moved: list[str] = []
    total = 0
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not stripped.startswith("| FB-"):
            continue
        total += 1
        marks = [cell.strip() for cell in stripped.strip("|").split("|")
                 if _FEEDBACK_STATUS_RE.match(cell.strip())]
        if any(mark.startswith(FEEDBACK_PENDING_MARK) for mark in marks):
            continue
        if any(mark.startswith(closed) for mark in marks for closed in FEEDBACK_CLOSED_MARKS):
            removed.add(i)
            moved.append(raw[i])
    if not moved:
        return None

    date = datetime.now().strftime("%Y%m%d")
    new_live = "".join(line for i, line in enumerate(raw) if i not in removed)
    if new_live and not new_live.endswith("\n"):
        new_live += "\n"
    body = f"## {FEEDBACK_SECTION}（归档 {len(moved)} 条）\n\n" + "".join(moved).rstrip("\n") + "\n"
    boundary = f"流程反馈闭环条目归档 {len(moved)} 条（表内共 {total} 条，保留 {total - len(moved)}）"
    plan = _archive_plan_common(root, path, source, new_live, date, boundary, body,
                                f"portfolio-{FEEDBACK_NAME[:-3]}")
    plan.update({"total": total, "removed": len(moved), "kept": total - len(moved)})
    return plan


def _print_feedback_plan(plan: dict) -> None:
    print(f"[rotate] feedback：{plan['rel']}")
    print(f"  条目：{plan['total']} → 保留 {plan['kept']}（含待复盘），移出 {plan['removed']}")
    print(f"  行数：{plan['before_lines']} → {plan['after_lines']}；"
          f"字节：{plan['before_bytes']} → {plan['after_bytes']}")
    print(f"  归档：{plan['archive_rel']}（{plan['removed']} 条）")


# —— T231：按年龄归档已完成条目（默认 dry-run；只移动/归档，不删除原文）——


def _archive_age_days(stamp: datetime, now: datetime) -> float:
    if stamp.tzinfo is not None:
        stamp = stamp.astimezone().replace(tzinfo=None)
    return (now - stamp).total_seconds() / 86400.0


def _archive_header(title: str, rel: str, digest: str, boundary: str,
                    now: datetime) -> str:
    role = os.environ.get("CREW_ROLE") or "unknown"
    return (
        f"# {title}\n\n"
        f"> 来源：`{rel}`\n"
        f"> 归档日期：{now.strftime('%Y-%m-%d %H:%M')}\n"
        f"> 截止边界：{boundary}\n"
        f"> 源文件归档前 sha256：{digest}\n"
        f"> 操作角色：{role}\n"
        f"<!-- archive-run: {digest} -->\n\n"
    )


def _merge_archive_text(path: Path, text: str, digest: str) -> str | None:
    """同月归档追加不覆盖；同一批重试按源 sha 去重（返回 None 表示已落）。"""
    if not path.exists():
        return text
    # T231 P2-1：读旧归档失败必须中止（异常上抛），严禁用新文本覆盖旧归档。
    prior = path.read_text(encoding="utf-8")
    if f"<!-- archive-run: {digest} -->" in prior:
        return None
    return prior.rstrip("\n") + "\n\n---\n\n" + text


def _write_archive_done_plan(plan: dict) -> None:
    """先写归档（追加/去重）再原子重写 live；归档失败即中止。"""
    live_mode = stat.S_IMODE(plan["path"].stat().st_mode)
    for group in plan["groups"]:
        archive_path: Path = group["path"]
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        text = _merge_archive_text(archive_path, group["text"], plan["digest"])
        if text is None:
            continue
        mode = (stat.S_IMODE(archive_path.stat().st_mode)
                if archive_path.exists() else live_mode)
        _atomic_write(archive_path, text, mode=mode)
    _atomic_write(plan["path"], plan["new_live"], mode=live_mode)


def _append_archive_done_log(root: Path, record: dict) -> str | None:
    path = root / ARCHIVE_DONE_LOG
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return None
    except OSError as exc:
        return f"清理记录写入失败（{path}）：{exc}"


def _backlog_archive_hold(row: PromiseRow) -> str:
    """返回保留原因（paused/in_flight），空串表示可参与完成归档判定。"""
    joined = " ".join(row.cells)
    if "⏸" in joined or _promise_paused(row.cells):
        return "paused"
    low = joined.casefold()
    if any(mark.casefold() in low for mark in BACKLOG_ARCHIVE_HOLD_MARKS):
        return "in_flight"
    return ""


def _backlog_archive_plan(root: Path, cfg: dict, plans: list[Plan], days: int,
                          now: datetime | None = None) -> dict | None:
    """Backlog T 行按年龄归档：完成（✅/已完成/已验收/已发布/终态）且最后活动 >N 天。

    最后活动取行内日期、关联工单 mtime、关联回执 ts 的最大值；缺时间证据的行保留
    （不猜）。⏸/待 Captain/阻塞行永不归档。
    """
    now = now or datetime.now()
    pattern = cfg["portfolioMatch"]
    portfolio = next((p for p in plans if fnmatch.fnmatch(p.path.parent.name, pattern)), None)
    if portfolio is None:
        return None
    prefix = cfg["backlog"]["agentPrefix"]
    rows, _warnings = _promise_rows(portfolio, prefix)
    receipts = _report_receipts(root)
    tickets = _promise_tickets(root)
    t_rows = [row.cells for row in rows]
    selected: list[tuple[PromiseRow, datetime]] = []
    skipped = {"paused": 0, "in_flight": 0, "no_time": 0}
    for row in rows:
        joined = " ".join(row.cells)
        hold = _backlog_archive_hold(row)
        if hold:
            skipped[hold] += 1
            continue
        done = (_promise_done(row.cells) or "已发布" in joined
                or (bool(row.cells)
                    and backlog_doc.classify_status(row.cells[-1])
                    in backlog_doc.TERMINAL))
        if not done:
            continue
        _id_re, rel_tickets, _rel_rows, rel_receipts = _promise_related(
            row, tickets, t_rows, receipts)
        times = _promise_row_times(row, rel_tickets, rel_receipts)
        stamp = max((item[0] for item in times), default=None)
        if stamp is None:
            skipped["no_time"] += 1
            continue
        if _archive_age_days(stamp, now) <= days:
            continue
        selected.append((row, stamp))
    if not selected:
        return None

    source = portfolio.path.read_text(encoding="utf-8")
    raw = source.splitlines(keepends=True)
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    archive_dir = portfolio.path.parent / PORTFOLIO_ARCHIVE_SUBDIR
    groups: dict[str, list[tuple[PromiseRow, datetime]]] = {}
    removed: set[int] = set()
    for row, stamp in selected:
        groups.setdefault(stamp.strftime("%Y%m"), []).append((row, stamp))
        removed.add(row.line - 1)
    boundary = (f"已完成且最后活动早于 "
                f"{(now - timedelta(days=days)).strftime('%Y-%m-%d')}（>{days} 天）")
    rel = portfolio.rel
    built: list[dict] = []
    for month in sorted(groups):
        entries = groups[month]
        body = "".join(
            raw[row.line - 1] for row, _stamp in entries
            if 0 <= row.line - 1 < len(raw))
        text = (_archive_header(f"Backlog 归档（{month[:4]}-{month[4:]}）", rel,
                                digest, boundary, now)
                + f"## 归档 {len(entries)} 条\n\n" + body.rstrip("\n") + "\n")
        path = archive_dir / f"backlog-{month}.md"
        built.append({"month": month, "path": path,
                      "archive_rel": path.relative_to(root).as_posix(),
                      "count": len(entries), "text": text})
    new_live = "".join(line for i, line in enumerate(raw) if i not in removed)
    if new_live and not new_live.endswith("\n"):
        new_live += "\n"
    return {
        "scope": "backlog", "path": portfolio.path, "rel": rel,
        "new_live": new_live, "digest": digest, "groups": built,
        "removed": len(selected), "kept": len(rows) - len(selected),
        "skipped": skipped,
        "items": [(row.ident, stamp, row.line)
                  for row, stamp in selected],
    }


def _feedback_columns(lines: list[str]) -> tuple[int, int] | None:
    header_idx = next((i for i, line in enumerate(lines)
                       if line.strip().startswith("| ID |")), None)
    if header_idx is None:
        return None
    header = [cell.strip() for cell in lines[header_idx].strip().strip("|").split("|")]
    date_idx = header.index("日期") if "日期" in header else 6
    status_idx = header.index("状态") if "状态" in header else 7
    return date_idx, status_idx


def _feedback_archive_scan(lines: list[str], date_idx: int, status_idx: int,
                           days: int, now: datetime) -> tuple[
        list[tuple[int, str, datetime]], set[int], dict]:
    """扫描 FB 行：闭环/已转且表内日期 >N 天入选；围栏代码块与待复盘跳过。"""
    in_fence = False
    removed: set[int] = set()
    selected: list[tuple[int, str, datetime]] = []
    skipped = {"pending": 0, "no_date": 0}
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not stripped.startswith("| FB-"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        status = cells[status_idx] if status_idx < len(cells) else ""
        if status.startswith(FEEDBACK_PENDING_MARK):
            skipped["pending"] += 1
            continue
        if not any(status.startswith(mark) for mark in FEEDBACK_CLOSED_MARKS):
            continue
        date_text = cells[date_idx] if date_idx < len(cells) else ""
        match = PROMISE_DATE_RE.search(date_text)
        if not match:
            skipped["no_date"] += 1
            continue
        try:
            stamp = datetime.strptime(match.group(1), "%Y-%m-%d")
        except ValueError:
            skipped["no_date"] += 1
            continue
        if _archive_age_days(stamp, now) <= days:
            continue
        selected.append((i, cells[0] if cells else f"line-{i}", stamp))
        removed.add(i)
    return selected, removed, skipped


def _feedback_archive_plan(root: Path, cfg: dict, days: int,
                           now: datetime | None = None) -> dict | None:
    """feedback 已处理/已转单条目按表内日期 >N 天归档；待复盘永不归档。"""
    now = now or datetime.now()
    path = _portfolio_file(root, cfg, FEEDBACK_NAME)
    if not path.is_file():
        return None
    source = path.read_text(encoding="utf-8")
    raw = source.splitlines(keepends=True)
    lines = [line.rstrip("\r\n") for line in raw]
    columns = _feedback_columns(lines)
    if columns is None:
        return None
    selected, removed, skipped = _feedback_archive_scan(lines, *columns, days, now)
    if not selected:
        return None
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    archive_dir = path.parent / PORTFOLIO_ARCHIVE_SUBDIR
    groups: dict[str, list[int]] = {}
    for i, _ident, stamp in selected:
        groups.setdefault(stamp.strftime("%Y%m"), []).append(i)
    boundary = (f"状态已闭环/已转/已处理且表内日期早于 "
                f"{(now - timedelta(days=days)).strftime('%Y-%m-%d')}（>{days} 天）")
    rel = path.relative_to(root).as_posix()
    built: list[dict] = []
    for month in sorted(groups):
        idxs = groups[month]
        body = "".join(raw[i] for i in idxs)
        text = (_archive_header(f"feedback 归档（{month[:4]}-{month[4:]}）", rel,
                                digest, boundary, now)
                + f"## 归档 {len(idxs)} 条\n\n" + body.rstrip("\n") + "\n")
        target = archive_dir / f"feedback-{month}.md"
        built.append({"month": month, "path": target,
                      "archive_rel": target.relative_to(root).as_posix(),
                      "count": len(idxs), "text": text})
    new_live = "".join(line for i, line in enumerate(raw) if i not in removed)
    if new_live and not new_live.endswith("\n"):
        new_live += "\n"
    return {
        "scope": "feedback", "path": path, "rel": rel,
        "new_live": new_live, "digest": digest, "groups": built,
        "removed": len(selected), "kept": "—", "skipped": skipped,
        "items": [(ident, stamp, i + 1) for i, ident, stamp in selected],
    }


def _print_archive_done_plan(plan: dict, days: int) -> None:
    print(f"[archive-done] {plan['scope']}：{plan['rel']}")
    print(f"  可归档 {plan['removed']} 条；保留 {plan['kept']}"
          f"（paused {plan['skipped'].get('paused', 0)} / "
          f"in_flight {plan['skipped'].get('in_flight', 0)} / "
          f"pending {plan['skipped'].get('pending', 0)} / "
          f"缺时间 {plan['skipped'].get('no_time', 0) + plan['skipped'].get('no_date', 0)}）")
    for item in plan["items"][:100]:
        ident, stamp, line = item
        print(f"  - {ident}（{stamp.strftime('%Y-%m-%d')}，第 {line} 行）")
    if len(plan["items"]) > 100:
        print(f"  …另有 {len(plan['items']) - 100} 条")
    for group in plan["groups"]:
        print(f"  归档：{group['count']} 条 → `{group['archive_rel']}`")
    print(f"  阈值：>{days} 天；live 行数 {len(plan['new_live'].splitlines())} 行")


def _archive_streams(root: Path, days: int, apply: bool) -> int:
    """单流整目录归档：复用 plan-archive 的唯一实现（Phase 全完成 + 无待办）。"""
    import importlib.util

    path = Path(__file__).resolve().with_name("plan-archive.py")
    spec = importlib.util.spec_from_file_location("plan_archive_t231", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    role = os.environ.get("CREW_ROLE") or "unknown"
    return module.archive_orphan_streams(root, days, apply, f"plan-status({role})")


def _write_archive_done_record(root: Path, plan: dict, days: int,
                               now: datetime) -> str | None:
    _write_archive_done_plan(plan)
    warning = _append_archive_done_log(root, {
        "ts": now.astimezone().isoformat(timespec="seconds"),
        "kind": "plan-archive",
        "scope": plan["scope"],
        "olderThanDays": days,
        "source": plan["rel"],
        "moved": plan["removed"],
        "groups": [{"target": group["archive_rel"], "count": group["count"]}
                   for group in plan["groups"]],
        "items": [{"id": ident, "ts": stamp.isoformat(), "line": line}
                  for ident, stamp, line in plan["items"]],
    })
    print(f"  已写入：{plan['rel']} + "
          f"{', '.join(group['archive_rel'] for group in plan['groups'])}")
    return warning


def _apply_archive_done(root: Path, compute, scopes: list[str], days: int,
                        now: datetime) -> int:
    lock_path = root / ROTATE_LOCK_REL
    try:
        lock_fd = open(lock_path, "a", encoding="utf-8")
    except OSError as exc:
        print(f"[archive-done] 无法创建锁文件 {ROTATE_LOCK_REL}：{exc}",
              file=sys.stderr)
        return 1
    try:
        try:
            crew_util.flock(lock_fd, blocking=False)
        except OSError:
            print(f"[archive-done] 已有 rotate/archive 在运行（锁 {ROTATE_LOCK_REL} "
                  "被占用），本次零写入。", file=sys.stderr)
            return 2
        found = compute()
        for plan in found:
            try:
                warning = _write_archive_done_record(root, plan, days, now)
            except OSError as exc:
                print(f"[archive-done] 写入失败（live {plan['rel']} 保持不变）：{exc}",
                      file=sys.stderr)
                return 1
            if warning:
                print(f"  告警：{warning}")
    finally:
        lock_fd.close()
    if "streams" in scopes:
        rc = _archive_streams(root, days, True)
        if rc:
            return rc
    if not found and "streams" not in scopes:
        print("无可归档条目（零写入）。")
    return 0


def archive_done(root: Path, cfg: dict, plans: list[Plan], days: int,
                 apply: bool, scope: str = ARCHIVE_DONE_SCOPE_ALL) -> int:
    """按年龄归档 Backlog/feedback/单流；默认 dry-run，--apply 走锁 + 原子写。"""
    if not (1 <= days <= ARCHIVE_DONE_DAYS_MAX):
        print(f"--older-than 必须在 1–{ARCHIVE_DONE_DAYS_MAX} 天之间（收到 {days}）。",
              file=sys.stderr)
        return 1
    scopes = list(ARCHIVE_DONE_SCOPES) if scope == ARCHIVE_DONE_SCOPE_ALL else [scope]
    now = datetime.now()

    def _compute() -> list[dict]:
        found: list[dict] = []
        if "backlog" in scopes:
            plan = _backlog_archive_plan(root, cfg, plans, days, now)
            if plan is not None:
                _print_archive_done_plan(plan, days)
                found.append(plan)
        if "feedback" in scopes:
            plan = _feedback_archive_plan(root, cfg, days, now)
            if plan is not None:
                _print_archive_done_plan(plan, days)
                found.append(plan)
        return found

    if not apply:
        found = _compute()
        if "streams" in scopes:
            rc = _archive_streams(root, days, False)
            if rc:
                return rc
        if not found and "streams" not in scopes:
            print("无可归档条目（零写入）。")
            return 0
        print("  提示：dry-run 未写入；--apply 才落盘（flock + 原子写）。")
        return 0
    return _apply_archive_done(root, _compute, scopes, days, now)


_SCOPE_FILES = {"progress": PROGRESS_NAME, "task_plan": TASK_PLAN_NAME,
                "feedback": FEEDBACK_NAME}
_SCOPE_PLANNERS = {"progress": _rotate_plan, "task_plan": _task_plan_rotate_plan,
                   "feedback": _feedback_rotate_plan}
_SCOPE_PRINTERS = {"progress": _print_rotate_plan, "task_plan": _print_task_plan_plan,
                   "feedback": _print_feedback_plan}


def _write_rotate_plan(plan: dict) -> None:
    """归档追加（同日不覆盖、同批重试去重）后原子替换 live。"""
    archive_path = plan["archive_path"]
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    archive_text = plan["archive_text"]
    if archive_path.exists():
        prior = archive_path.read_text(encoding="utf-8")
        already = (f"源文件归档前 sha256：{plan['digest']}" in prior
                   and f"截止边界：{plan['boundary']}；" in prior)
        if already:
            archive_text = None  # 同一批重试：归档已落，不重复追加
        else:
            # 同日另一次轮转：追加新段，绝不覆盖既有归档（只归档、不删除）
            archive_text = prior.rstrip("\n") + "\n\n---\n\n" + archive_text
    if archive_text is not None:
        _atomic_write(archive_path, archive_text, mode=plan["mode"])
    _atomic_write(plan["path"], plan["new_live"])


def rotate(root: Path, cfg: dict, keep: int, apply: bool,
           scope: str = "progress",
           entry_max_bytes: int = ROTATE_ENTRY_MAX_BYTES) -> int:
    """portfolio 台账轮转：默认 dry-run 零写入；--apply 走 flock + 原子替换落盘。
    scope=progress|task_plan|feedback|all。apply 先取锁再计算轮转计划，避免
    「读旧 → 等锁 → 按旧计划写」竞态；逐文件原子（失败文件的 live 不变）。
    entry_max_bytes 仅作用于 progress 保留集单条瘦身上限（T229）。"""
    if keep < 1:
        print(f"--keep 必须 ≥1（收到 {keep}），不做任何写入。", file=sys.stderr)
        return 1
    if entry_max_bytes < ROTATE_ENTRY_MIN_BYTES:
        print(f"--entry-max-bytes 必须 ≥{ROTATE_ENTRY_MIN_BYTES}"
              f"（收到 {entry_max_bytes}），不做任何写入。", file=sys.stderr)
        return 1
    scopes = list(ROTATE_SCOPES) if scope == ROTATE_SCOPE_ALL else [scope]
    missing = [name for name in scopes
               if not _portfolio_file(root, cfg, _SCOPE_FILES[name]).is_file()]
    if missing:
        print(f"{'、'.join(missing)} 不存在："
              f"{_portfolio_file(root, cfg, _SCOPE_FILES[missing[0]])}", file=sys.stderr)
        return 1

    def _plans() -> list[tuple[str, dict]]:
        found = []
        for name in scopes:
            kwargs = {"entry_max_bytes": entry_max_bytes} if name == "progress" else {}
            plan = _SCOPE_PLANNERS[name](root, cfg, keep, **kwargs)
            if plan is not None:
                _SCOPE_PRINTERS[name](plan)
                found.append((name, plan))
        return found

    if not apply:
        found = _plans()
        if not found:
            print(f"{'、'.join(scopes)} 条目均在保留范围内，无需轮转（零写入）。")
            return 0
        print("  提示：dry-run 未写入；--apply 才落盘（flock + 临时文件 + os.replace）。")
        return 0

    lock_path = root / ROTATE_LOCK_REL
    try:
        lock_fd = open(lock_path, "a", encoding="utf-8")
    except OSError as exc:
        print(f"[rotate] 无法创建锁文件 {ROTATE_LOCK_REL}：{exc}", file=sys.stderr)
        return 1
    try:
        try:
            crew_util.flock(lock_fd, blocking=False)
        except OSError:
            print(f"[rotate] 已有 rotate 在运行（锁 {ROTATE_LOCK_REL} 被占用），本次零写入。",
                  file=sys.stderr)
            return 2
        found = _plans()
        if not found:
            print(f"{'、'.join(scopes)} 条目均在保留范围内，无需轮转（零写入）。")
            return 0
        for name, plan in found:
            try:
                _write_rotate_plan(plan)
            except OSError as exc:
                print(f"[rotate] 写入失败（live {name} 保持不变）：{exc}", file=sys.stderr)
                return 1
    finally:
        lock_fd.close()
    for _name, plan in found:
        print(f"  已写入：{plan['rel']} + {plan['archive_rel']}（原始内容全部保留在归档）。")
    return 0


def progress_size_warning(root: Path, cfg: dict) -> str | None:
    """--write 体量告警：progress ≥40960 字节或 ≥100 条时返回 stderr 提示，否则 None。"""
    path = _progress_path(root, cfg)
    if not path.is_file():
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    entries = len(_entry_blocks(
        data.decode("utf-8", errors="replace").splitlines(),
        fallback_stops_at_heading=True)[0])
    reasons = []
    if len(data) >= PROGRESS_WARN_BYTES:
        reasons.append(f"{len(data)} 字节 ≥ {PROGRESS_WARN_BYTES}")
    if entries >= PROGRESS_WARN_ENTRIES:
        reasons.append(f"{entries} 条 ≥ {PROGRESS_WARN_ENTRIES}")
    if not reasons:
        return None
    return (f"[警告] portfolio progress 体量偏大（{'；'.join(reasons)}），"
            f"建议交接时 --rotate --apply --keep {ROTATE_DEFAULT_KEEP} 归档。")


# —— create-time lint（--lint）：只报结构问题，不改 plan ——
# 规则实现见 plan_checks.py（### Phase N: 标题格式 / 每 Phase 恰一行 **Status:** /
# Next Step ≤10 条 / Phase 项格式 / 禁止裸编号；HTML 注释整段跳过）。

_todo_body = plan_doc.todo_body


def _lint_file(path: Path, root: Path, playbook: bool = False) -> list[LintIssue]:
    return plan_checks.lint_file(path, root, playbook)


def lint_playbooks(target: Path) -> int:
    """剧本结构校验（复用 _lint_file 的 Phase/Status 解析；目录跳过 README.md）。"""
    if target.is_dir():
        root = target
        files = sorted(p for p in target.glob("*.md")
                       if p.is_file() and p.name.lower() != "readme.md")
    else:
        root = target.parent
        files = [target]
    issues: list[LintIssue] = []
    for path in files:
        issues.extend(_lint_file(path, root, playbook=True))
    if issues:
        for issue in issues:
            print(issue.format(), file=sys.stderr)
        print(f"剧本 lint 失败：{len(issues)} 处问题（{len(files)} 个剧本）。", file=sys.stderr)
        return 1
    print(f"剧本 lint ok：{len(files)} 个剧本结构合法。")
    return 0


def lint_plans(plans: list[Plan]) -> list[LintIssue]:
    issues: list[LintIssue] = []
    for plan in plans:
        issues.extend(_lint_file(plan.path, plan.root))
    return issues


EVIDENCE_HINT_RE = re.compile(r"`[^`]+`|\b[0-9a-f]{7,40}\b")


def _promise_lint_issues(root: Path, cfg: dict, plans: list[Plan]) -> list[LintIssue]:
    """承诺 lint（2.2.34 工单 08）：C 行标「已完成」但无证据/回执 → 结构失败。

    证据口径：C 行内出现「证据」/commit/反引号路径/哈希，或有关联回执
    （task/summary/findings/evidence 含该 C 编号）且 evidence 非空。
    行外签认记录不替代证据；不自动改状态。
    """
    pattern = cfg["portfolioMatch"]
    portfolio = next((p for p in plans if fnmatch.fnmatch(p.path.parent.name, pattern)), None)
    if portfolio is None:
        return []
    rows, _warnings = _promise_rows(portfolio, cfg["backlog"]["captainPrefix"])
    if not rows:
        return []
    receipts = _report_receipts(root)
    issues: list[LintIssue] = []
    for row in rows:
        if not _promise_done(row.cells):
            continue
        id_re = _promise_id_re(row.ident)
        row_evidence = any("证据" in cell_text or "commit" in cell_text.lower()
                           or EVIDENCE_HINT_RE.search(cell_text)
                           for cell_text in row.cells)
        receipt_evidence = any(
            id_re.search(_promise_receipt_text(receipt)) and receipt.get("evidence")
            for receipt in receipts)
        if row_evidence or receipt_evidence:
            continue
        issues.append(LintIssue(
            portfolio.rel, row.line, "承诺证据",
            f"C 行「{row.ident}」标已完成但无证据/回执（补证据/回执或改为搁置）"))
    return issues


_RELEASED_VERSION_RE = re.compile(r"^##\s+\[?v?(\d+\.\d+\.\d+)\]?")


def _changelog_released_sections(text: str) -> list[tuple[str, int, str]]:
    """CHANGELOG 已发布版本段：[(版本号, 标题行号, 正文)]；只认 `## N.N.N` 标题。"""
    sections: list[tuple[str, int, str]] = []
    version: str | None = None
    heading_line = 0
    body: list[str] = []
    for line_no, line in enumerate(text.splitlines(), 1):
        match = _RELEASED_VERSION_RE.match(line)
        if match:
            if version is not None:
                sections.append((version, heading_line, "\n".join(body)))
            version, heading_line, body = match.group(1), line_no, []
        elif line.startswith("## "):
            if version is not None:
                sections.append((version, heading_line, "\n".join(body)))
            version, body = None, []
        elif version is not None:
            body.append(line)
    if version is not None:
        sections.append((version, heading_line, "\n".join(body)))
    return sections


def _backlog_changelog_hygiene(root: Path, cfg: dict,
                               changelog: Path) -> list[LintIssue]:
    """T151/FB-098：Backlog 行未到终态但其 T-ID 已随版本发布 → 提示回填状态。

    只读、不阻断（计入卫生提醒）；Backlog 状态口径复用 backlog_doc 唯一实现。
    """
    try:
        rel = changelog.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        rel = changelog.resolve().as_posix()
    try:
        sections = _changelog_released_sections(changelog.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        return [LintIssue(rel, 1, "backlog-changelog",
                          f"CHANGELOG 不可读，跳过回填核对：{exc}")]
    path = _portfolio_file(root, cfg, TASK_PLAN_NAME)
    try:
        doc = backlog_doc.parse_backlog(path, prefix=cfg["backlog"]["agentPrefix"])
    except backlog_doc.BacklogParseError as exc:
        return [LintIssue(rel, 1, "backlog-changelog",
                          f"Backlog 不可读，跳过回填核对：{exc}")]
    issues: list[LintIssue] = []
    for item in doc.items:
        if item.status in backlog_doc.TERMINAL:
            continue
        pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(item.id)}(?![0-9])")
        hit = next(((ver, line) for ver, line, body in sections
                    if pattern.search(body)), None)
        if hit is None:
            continue
        issues.append(LintIssue(
            rel, hit[1], "backlog-changelog",
            f"Backlog「{item.id}」标「{item.status_cell}」，但 CHANGELOG {hit[0]} "
            "已发布该 ID（回填：状态改 ✅ 并附版本/证据）"))
    return issues


def run_lint(plans: list[Plan], strict: bool = False,
             root: Path | None = None, cfg: dict | None = None,
             changelog: Path | None = None) -> int:
    """结构 lint（rc=1）+ 内容卫生提醒（默认 rc=0，--strict 才 rc=1）。

    root/cfg 提供时追加承诺 lint（C 行已完成须带证据，结构失败 rc=1）；
    changelog 提供时追加 Backlog 回填提醒（T151/FB-098，卫生提醒，不阻断）；
    缺省跳过以兼容既有内部调用。
    """
    issues = lint_plans(plans)
    if root is not None and cfg is not None:
        issues.extend(_promise_lint_issues(root, cfg, plans))
    hygiene = hygiene_issues(plans)
    if changelog is not None and root is not None and cfg is not None:
        hygiene.extend(_backlog_changelog_hygiene(root, cfg, changelog))
    for issue in issues:
        print(issue.format(), file=sys.stderr)
    for issue in hygiene:
        print(f"[提醒] {issue.format()}", file=sys.stderr)
    if issues:
        print(f"lint 失败：{len(issues)} 处问题（{len(plans)} 个 plan）。", file=sys.stderr)
        return 1
    if strict and hygiene:
        print(f"lint 严格模式失败：{len(hygiene)} 处卫生提醒（默认仅提醒，不阻断）。",
              file=sys.stderr)
        return 1
    suffix = (f"（另有 {len(hygiene)} 条卫生提醒，不阻断；--strict 可升为失败）"
              if hygiene else "")
    print(f"lint ok：{len(plans)} 个 plan 无结构问题{suffix}。")
    return 0


# —— 内容卫生 lint（2.2.16 T44）：实现见 plan_checks.py（--lint 附带提醒，默认不改
# 退出码；--lint --strict 才阻断）。完成流整体豁免口径由 hygiene_issues 负责。

HYGIENE_NEXT_STEP_MAX = plan_checks.HYGIENE_NEXT_STEP_MAX  # 兼容既有调用方


def _hygiene_file(path: Path, root: Path) -> list[LintIssue]:
    return plan_checks.hygiene_file(path, root)


def hygiene_issues(plans: list[Plan]) -> list[LintIssue]:
    """各 plan 的内容卫生提醒（不阻断）；完成流整体豁免（含收口型 Next Step）。

    2.2.26 T62-c：另加 portfolio 层跨文件三类维护缺口探针（progress-date /
    plan-unregistered / phase-status-mismatch），不受完成流豁免影响（缺口探针的
    语义恰是状态对不上）。
    """
    issues: list[LintIssue] = []
    for plan in plans:
        if plan.phases and plan.complete >= plan.total:
            continue
        issues.extend(_hygiene_file(plan.path, plan.root))
    issues.extend(_portfolio_hygiene(plans))
    return issues


def _progress_hygiene(root: Path, cfg: dict) -> list[LintIssue]:
    """progress「自动驾驶里程」条目缺日期前缀提醒（T62-c1；应 `- YYYY-MM-DD …`）。"""
    pdir = str(cfg.get("portfolioDir") or ".planning/portfolio").rstrip("/")
    path = root / pdir / PROGRESS_NAME
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        rel = path.relative_to(root).as_posix()
    except OSError:
        return []
    issues: list[LintIssue] = []
    in_section = False
    for line_no, raw in enumerate(lines, 1):
        stripped = raw.strip()
        if stripped.startswith("## "):
            in_section = PROGRESS_SECTION in stripped
            continue
        if not in_section or not stripped.startswith("- "):
            continue
        if not PROGRESS_ENTRY_RE.match(stripped):
            issues.append(LintIssue(rel, line_no, "progress-date",
                f"progress 条目缺日期前缀（应 `- YYYY-MM-DD …`）：{_clip(stripped, 40)}"))
    return issues


def _portfolio_hygiene(plans: list[Plan]) -> list[LintIssue]:
    """portfolio 层跨文件卫生提醒（T62-c；CASE helm6332-board-hygiene-20261113-1）：

    - plan-unregistered：`.planning/*/task_plan.md` 存在但未登记 portfolio Phases
      （无 `- plan:` 行）——登记或归档。
    - phase-status-mismatch：portfolio Phase Status=complete 但引用 plan 内存在
      非 complete Phase——两侧状态对齐。
    """
    if not plans:
        return []
    root = plans[0].root
    cfg = load_config(root)
    issues = _progress_hygiene(root, cfg)
    pattern = cfg["portfolioMatch"]
    portfolio = next(
        (p for p in plans if fnmatch.fnmatch(p.path.parent.name, pattern)), None)
    if portfolio is None:
        return issues
    index = {p.rel: p for p in plans}
    registered: set[str] = set()
    for line in portfolio.sections.get("Phases", []):
        m = PLAN_REF_RE.match(line.strip())
        if m:
            registered.add(m.group(1).split("#")[0])
    for plan in plans:
        if plan is portfolio or plan.rel in registered:
            continue
        issues.append(LintIssue(plan.rel, 1, "plan-unregistered",
            f"plan 未登记 portfolio Phases（缺 `- plan: {plan.rel}` 行）；"
            "补登记或归档（移出 `.planning/*/task_plan.md` 扫描范围）"))
    # phase-status-mismatch：重扫 portfolio 文件关联 Phase 状态与 `- plan:` 引用
    #（`- plan:` 行通常先于 **Status:** 行出现，先收集再合成）
    phase_complete: dict[str, bool] = {}
    phase_ref: dict[str, tuple[int, str]] = {}
    current = None
    for line_no, raw in enumerate(portfolio.path.read_text(
            encoding="utf-8").splitlines(), 1):
        head = PHASE_RE.match(raw)
        if head:
            current = head.group(1)
            continue
        m = STATUS_RE.search(raw)
        if m and current:
            phase_complete[current] = m.group(1) == "complete"
            continue
        m = PLAN_REF_RE.match(raw.strip())
        if m and current:
            phase_ref[current] = (line_no, m.group(1).split("#")[0])
    for name, (line_no, ref) in phase_ref.items():
        target = index.get(ref)
        if not phase_complete.get(name) or target is None:
            continue
        unfinished = [pname for pname, st in target.phases if st != "complete"]
        if unfinished:
            issues.append(LintIssue(portfolio.rel, line_no, "phase-status-mismatch",
                f"portfolio Phase「{name}」complete 但引用 plan 内 Phase 未 "
                f"complete（{', '.join(unfinished[:3])}）；两侧状态对齐"))
    return issues


def _section(plan: Plan, name: str) -> str:
    return " ".join(line.strip() for line in plan.sections.get(name, []) if line.strip())


def current_phase(plan: Plan) -> str:
    """自动推导（S7-b1）：首个 Status≠complete 的 Phase 名；全部 complete 回落手工
    ## Current Phase（收口说明兜底），再无则收口态「全部完成」；无 Phase 显示「—」。"""
    active = next((name for name, status in plan.phases if status != "complete"), None)
    if active is not None:
        return active
    declared = _section(plan, "Current Phase")
    if declared:
        return declared
    return ALL_DONE_MARK if plan.phases else "—"


def _phase_blocks(lines: list[str]) -> list[tuple[str, int, int]]:
    """(Phase 名, 起行, 止行)：按 `### Phase N:` 切块。"""
    blocks: list[tuple[str, int, int]] = []
    name = None
    start = None
    for index, line in enumerate(lines):
        match = PHASE_RE.match(line)
        if match:
            if start is not None and name is not None:
                blocks.append((name, start, index))
            name, start = match.group(1), index
    if start is not None and name is not None:
        blocks.append((name, start, len(lines)))
    return blocks


def backfill_task_plan(path: Path) -> list[str]:
    """T176 B1：Phase 全部 todo 已勾选且 Status 非终态 → 回填 complete。

    只改 `**Status:**` 的值；有未勾选/`[⏸]` todo、或已 complete 的 Phase 不动。
    返回被回填的 Phase 名列表。
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    lines = text.splitlines()
    changed: list[str] = []
    for name, start, end in _phase_blocks(lines):
        block = lines[start:end]
        todos = [line for line in block
                 if re.match(r"^\s*-\s*\[( |x|X|⏸)\]", line)]
        if not todos or not all(
                re.match(r"^\s*-\s*\[(x|X)\]", line) for line in todos):
            continue
        for index in range(start, end):
            match = STATUS_RE.search(lines[index])
            if match and match.group(1) in ("pending", "in_progress"):
                lines[index] = STATUS_RE.sub("**Status:** complete", lines[index])
                changed.append(name)
                break
    if changed:
        _atomic_write(path, "\n".join(lines) + "\n")
    return changed


def _next_step_terminal_warning(plan: Plan) -> str | None:
    """Next Step 全为终态措辞但仍有未完成 Phase → 提醒，不改人工文本。"""
    if not plan.phases or all(status == "complete" for _, status in plan.phases):
        return None
    text, done = _pick_next_step(_next_step_lines(plan))
    if done and text == "—":
        return (
            f"{plan.rel}：Next Step 全为终态措辞（✅/[x]/已完成）但仍有未完成 "
            "Phase，请核对（未改动人工文本）")
    return None


def backfill_plans(plans: list[Plan], cfg: dict, root: Path) -> int:
    """T176 B1：对流 plan 保守回填；portfolio 是编排真源，不改。"""
    changed_total = 0
    for plan in plans:
        if fnmatch.fnmatch(plan.path.parent.name, cfg["portfolioMatch"]):
            continue
        for name in backfill_task_plan(plan.path):
            print(f"回填 {plan.rel}：Phase {name} → complete")
            changed_total += 1
        warning = _next_step_terminal_warning(plan)
        if warning:
            print(warning, file=sys.stderr)
    return changed_total


def cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip() or "—"


def _iter_streams(portfolio: Plan):
    """把 portfolio 的 Phase 还原为（流名, 该 Phase 的正文行）。"""
    current, buf = None, []
    for line in portfolio.path.read_text(encoding="utf-8").splitlines():
        head = PHASE_RE.match(line)
        if head:
            if current:
                yield current, buf
            current, buf = head.group(1), []
        elif line.startswith("## ") and current:
            yield current, buf
            current, buf = None, []
        elif current is not None:
            buf.append(line)
    if current:
        yield current, buf


def selftest(plans: list[Plan], cfg: dict) -> None:
    assert plans, "没有找到任何 plan"
    assert all(p.total for p in plans), "存在没有 Phase 的 plan"
    assert all(s in ("pending", "in_progress", "complete") for p in plans for _, s in p.phases)
    board = render(plans, cfg)
    assert "## 流表" in board and "## Backlog" in board and "## 待 Captain" in board
    assert BRIEF_TABLE_HEADER in board, "流表须与 --brief 同表头"
    assert "**现在：**" in board and "## 证据/plan 指针" in board, "看板缺一屏速读结构"
    assert board.index("## 待 Captain") < board.index("## 流表"), "待 Captain 应置顶于流表"
    cap = cfg["backlog"]["captainPrefix"]
    portfolio = next(
        (p for p in plans if fnmatch.fnmatch(p.path.parent.name, cfg["portfolioMatch"])), None
    )
    assert portfolio is not None, "缺少 portfolio plan（无法校验 T/C 分流）"
    # captain 切片止于紧邻 ## 节（S8-hotfix）：待 Captain 与 Backlog 间还隔着
    # 当前目标/总舵 Next Step/流表等节，旧口径切到 ## Backlog 会误吞中间节行
    captain = board.split("## 待 Captain", 1)[1].split("\n## ", 1)[0]
    backlog = board.split("## Backlog", 1)[1]
    captain_stray = [l for l in captain.splitlines()
                     if l.startswith("- ") and not l.startswith("- [ ] ⏸")]
    assert not captain_stray, "待 Captain 节混入非 ⏸ 条目行"
    # S4（2.2.19 B）：看板只输出 Backlog 计数、不再输出明细行，分流断言直接对
    # portfolio 解析结果——①C 前缀行、待 Captain 的 ⏸（含「⏸ 视情况」等未知 ⏸）
    # 不进 agent 待办，只有已知排队/定时 ⏸ 计数（看板计数须与解析一致）；②待 Captain
    # 行必须进汇总；③渲染条目仍是标准 `- [ ] ⏸` 语法。
    rows = _tables(portfolio.sections.get("Backlog", []))
    todo_rows = _agent_todo_rows(rows, cap)
    blocks = cfg["backlog"].get("captainBlocks") or {}
    count = re.search(r"- agent 待办 (\d+) 条（待 .+? 阻塞 (\d+) 条）", backlog)
    if todo_rows:
        assert count, "看板 Backlog 计数行缺失"
        assert int(count.group(1)) == len(todo_rows), \
            "Backlog 计数与 portfolio 解析不一致（C/⏸ 行混入 agent 待办）"
        assert int(count.group(2)) == sum(1 for r in todo_rows if r[0] in blocks), \
            "Backlog 阻塞计数与解析不一致"
    else:
        assert count is None, "agent 待办为空时看板不应输出计数行"
    captain_all = "\n".join(_captain_lines(plans, portfolio, cap, {}))
    for row in rows:
        if len(row) >= 5 and _row_is_captain(row, cap):
            assert row[0] in captain_all, f"{row[0]} 未进待 Captain 汇总（C 前缀/⏸ 分流）"
    print(f"selftest ok: {len(plans)} plans, {sum(p.total for p in plans)} phases")



_pid_alive = crew_util.pid_alive
REPORT_SUMMARY_CELL_MAX = 60
REPORT_PHASE_CELL_MAX = 40
REPORT_TABLE_HEADER = "| 流 | 阶段 | 状态 | 结果摘要 | 待决策 |"


def render(plans, cfg, archive=None):
    plan_board.bind(sys.modules[__name__])
    return plan_board.render(plans, cfg, archive)


def handover(root, cfg, plans):
    plan_digest.bind(sys.modules[__name__])
    return plan_digest.handover(root, cfg, plans)


def _load_preflight_module():
    """加载兄弟脚本 `crew-preflight.py`（文件名带连字符，importlib 直载）。"""
    path = Path(__file__).resolve().parent / "crew-preflight.py"
    spec = importlib.util.spec_from_file_location(
        "crew_preflight_for_digest", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载 {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _boot_runtime(root: Path, cfg: dict) -> dict:
    """BOOT 运行时数据：复用 crew-preflight 的 wake/agents/ctx 检查器（不重复实现）。

    失败一律降级为 `available=False`，不拖垮 digest；测试可 monkeypatch 本函数。
    """
    try:
        preflight = _load_preflight_module()
        try:
            crew = crew_dir(root)
        except CrewPathsError:
            crew = None
        wake = preflight.check_wake(crew)
        ctxalert = preflight.check_ctxalert(crew)
        agents = preflight.check_agents(root)
        warn = float((cfg.get("helm") or {}).get("ctxWarn", crew_config.CTX_WARN))
        over = preflight.over_threshold_agents(
            agents.get("detail") or "", warn)
    except Exception as exc:  # noqa: BLE001 - BOOT 段降级，不拖垮 digest
        return {"available": False, "error": f"{type(exc).__name__}: {exc}"}
    return {"available": True, "wake": wake, "ctxalert": ctxalert,
            "agents": agents, "over": over, "ctxWarn": warn}


def digest(root, cfg, plans, boot: bool = False):
    plan_digest.bind(sys.modules[__name__])
    return plan_digest.digest(root, cfg, plans, boot=boot)


def brief(root, cfg, plans):
    plan_digest.bind(sys.modules[__name__])
    return plan_digest.brief(root, cfg, plans)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="从 .planning/*/task_plan.md 派生 Markdown 进度看板（只读 .planning）。",
        epilog=(
            "刷新时机：收口回执后立即执行 --write；guard 每 5 分钟执行 --write；"
            "交接第 0 步执行 --write 后接 --check-fresh。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_maint_args(parser)
    _add_view_args(parser)
    _add_maint_extra_args(parser)
    return parser


def _add_maint_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--write",
        action="store_true",
        help="写入看板文件（路径读配置 board.path）；portfolio progress ≥40960 字节或 ≥100 条时"
             "在 stderr 提示「建议交接时 --rotate」（阈值常量 PROGRESS_WARN_BYTES/"
             "PROGRESS_WARN_ENTRIES）",
    )
    parser.add_argument("--selftest", action="store_true", help="对当前 plan 跑解析断言")
    parser.add_argument(
        "--check-fresh",
        action="store_true",
        help="校验看板是否落后于各 plan/配置（过期列明来源并非零退出；新鲜时单行输出）",
    )
    parser.add_argument(
        "--lint",
        action="store_true",
        help="create-time lint：Phase 标题格式/单 Status 行/Next Step ≤10/Phase 项格式/裸编号"
             "（结构错误按 文件:行号 列出并非零退出）；另附内容卫生提醒（Next Step 超长/含 ✅ 或"
             " [x]、🟡 无 owner、样板残留），默认只提醒 rc=0，--strict 才升为失败",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="与 --lint 连用：把内容卫生提醒升为失败（rc=1；结构 lint 契约不变）",
    )
    parser.add_argument(
        "--changelog",
        metavar="PATH",
        help="与 --lint 连用：核对 Backlog 未到终态的行是否已出现在 CHANGELOG 已发布"
             "版本段中（提示回填状态；非阻断，计入卫生提醒）；相对路径按 --root 解析；"
             "默认不扫描",
    )


def _add_view_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--board",
        action="store_true",
        help="渲染全量看板到 stdout（裸命令已默认 --brief；写文件用 --write）",
    )
    parser.add_argument(
        "--brief",
        action="store_true",
        help=f"默认视图（裸命令同此，≤{BRIEF_MAX_LINES} 行）：活跃流表（流/阶段/阶段完成数+健康/下一步/待 Captain/依赖/预计结束）"
             "+ 待 Captain 摘要 + 今日变化（progress 今日条目 ≤3 行）；只读 .planning，不写文件",
    )
    parser.add_argument(
        "--streams",
        action="store_true",
        help="流判定视图：每流 slug/路径/Status/最近 progress/Next Step/判定"
             "（active|orphan|uncertain）；孤儿=Phase 全 complete 且最近活动超"
             " --orphan-days（默认 30）天；只读",
    )
    parser.add_argument(
        "--json", action="store_true", help="配合 --streams 输出 JSON",
    )
    parser.add_argument(
        "--orphan-days", type=int, default=STREAM_ORPHAN_DAYS,
        help=f"孤儿判定天数（默认 {STREAM_ORPHAN_DAYS}，夹取 "
             f"{STREAM_ORPHAN_DAYS_MIN}–{STREAM_ORPHAN_DAYS_MAX}）",
    )
    parser.add_argument(
        "--reports",
        action="store_true",
        help="回执派生视图（每流一行：流/阶段/最新回执状态/结果摘要/待决策数；"
             "inbox + 各流 plan 派生，受 120 行/24KB 预算）；只读、不注入、不打断",
    )
    parser.add_argument(
        "--decisions",
        action="store_true",
        help="待 Captain 决策清单（全量展开，复用看板「待 Captain」节：portfolio C 前缀 / "
             "Backlog ⏸ / 业务链 ⏸）；只读，不新增数据源",
    )
    parser.add_argument(
        "--promises",
        action="store_true",
        help="承诺视图（全量）：portfolio Backlog C 行逐行输出 ID/目标/派生状态/证据指针/"
             "最后更新；状态由回执、ticket、工位、Phase 派生，不写回 C 行",
    )
    parser.add_argument(
        "--digest",
        action="store_true",
        help=f"交接 digest（五部分一屏，硬 ≤{DIGEST_MAX_BYTES} 字节）：brief 速览 + "
             "handover 摘要 + 未读回执（数量+最近 3）+ guard.handoff（phase/pid）+ "
             "待 Captain（数量+最近 3+指针）；只读 .planning 与 crew inbox，不写文件；"
             "缺数据降级、超限截断标注",
    )
    parser.add_argument(
        "--boot",
        action="store_true",
        help="配合 --digest（可单独使用）：最前输出 `## 0. BOOT` 一屏（≤4KB），含六类首报信息"
             "（活跃流/待 Captain 全编号/未读回执/wake+guard/超阈 agent/未处理通知与"
             "未落盘决策）；BOOT 字节优先，其余段可裁并在段首标「已裁」",
    )


def _add_archive_done_args(parser: argparse.ArgumentParser) -> None:
    """T231 按年龄归档参数（自 _add_maint_extra_args 拆出，保持 ≤80 行）。"""
    parser.add_argument(
        "--archive-done",
        action="store_true",
        help="T231：按年龄归档已完成条目（Backlog/feedback/单流；默认 dry-run，"
             "--apply 才落盘；只移动/归档，不删除原文）",
    )
    parser.add_argument(
        "--older-than",
        type=int,
        default=ARCHIVE_DONE_DEFAULT_DAYS,
        help=f"配合 --archive-done：完成后超过 N 天才归档（默认 "
             f"{ARCHIVE_DONE_DEFAULT_DAYS}）",
    )
    parser.add_argument(
        "--archive-scope",
        choices=ARCHIVE_DONE_SCOPES + (ARCHIVE_DONE_SCOPE_ALL,),
        default=None,
        help="配合 --archive-done：backlog / feedback / streams / all（默认 all）",
    )


def _add_maint_extra_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--playbooks",
        metavar="PATH",
        help="剧本库结构校验：PATH 为文件或目录（目录取 *.md、跳过 README.md）；"
             "Phase 必须位于 `## Phases` 节内且每剧本至少 1 个「### Phase N:」，"
             "每 Phase 恰一行 **Status:** pending|in_progress|complete，"
             "Phase 条目只用 - [ ]/- [x]/- owner:/- plan:/- 依赖:/- 在途:"
             "（失败按 文件:行号 列出并非零退出；路径不存在 rc=3）",
    )
    parser.add_argument("--root", help="目标仓根目录（默认：cwd 向上找 .planning）")
    parser.add_argument(
        "--archive",
        help="一次性在看板头部写入归档链接（显式动作，不改配置；配置 board.archive 为空时不写归档行）",
    )
    parser.add_argument(
        "--handover",
        action="store_true",
        help="打印 ≤49 行、≤8KB 交接摘要（Goal ≤2 行/Next Step/活跃流一行/待 Captain ≤3 条/"
             "未处理通知/最近 3 条 progress 与完成/证据入口/看板新鲜；超限确定性截断标注）；"
             "只读 .planning，不写文件，progress 只读尾部",
    )
    parser.add_argument(
        "--rotate-before-handover",
        action="store_true",
        help="配合 --handover：先对 progress 执行 --rotate --apply 再输出摘要（T234；"
             "显式开关，handover 本身仍只读），避免新 helm 读整份 progress",
    )
    parser.add_argument(
        "--rotate",
        action="store_true",
        help="portfolio 三台账轮转归档（默认 dry-run；--apply 才落盘；"
             f"保留最近 --keep 条，默认 {ROTATE_DEFAULT_KEEP}；锁 {ROTATE_LOCK_REL}，"
             "flock 非阻塞，冲突 rc=2）",
    )
    parser.add_argument(
        "--rotate-scope",
        choices=ROTATE_SCOPES + (ROTATE_SCOPE_ALL,),
        default=None,
        help="--rotate 作用域：progress（缺省，保持原行为）/ task_plan / feedback / all"
             "（task_plan 保留最近 N 条完成 + 已完成阶段骨架，feedback 归档已闭环条目，"
             "待复盘永不归档）",
    )
    parser.add_argument(
        "--keep",
        type=int,
        default=ROTATE_DEFAULT_KEEP,
        help=f"--rotate 保留最近条目数（progress 条目 / task_plan 最近完成；"
             f"默认 {ROTATE_DEFAULT_KEEP}；N<1 拒绝 rc=1）",
    )
    parser.add_argument(
        "--entry-max-bytes",
        type=int,
        default=ROTATE_ENTRY_MAX_BYTES,
        help="--rotate progress 保留集单条上限（字节，默认 "
             f"{ROTATE_ENTRY_MAX_BYTES}；超出截断为摘要，全文入归档；"
             f"下限 {ROTATE_ENTRY_MIN_BYTES}）",
    )
    _add_archive_done_args(parser)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="--rotate / --archive-done 实写（临时文件 + os.replace 原子替换；"
             "只归档不删除）",
    )


def _validate_modes(args) -> str | None:
    """模式组合校验：返回错误文案，None 表示合法（main 保持 ≤80 行）。"""
    if args.rotate_before_handover and not args.handover:
        return "--rotate-before-handover 只能与 --handover 一起使用。"
    if args.rotate_before_handover and args.rotate:
        return "--rotate-before-handover 与 --rotate 不能同时使用（前者隐含 apply）。"
    if args.apply and not (args.rotate or args.archive_done):
        return ("--apply 只能与 --rotate / --archive-done 一起使用"
                "（台账轮转或按年龄归档落盘）。")
    if args.rotate and args.archive_done:
        return "--rotate 与 --archive-done 不能同时使用（一次只做一种归档）。"
    if args.rotate_scope is not None and not args.rotate:
        return "--rotate-scope 只能与 --rotate 一起使用。"
    if args.archive_scope is not None and not args.archive_done:
        return "--archive-scope 只能与 --archive-done 一起使用。"
    if args.strict and not args.lint:
        return "--strict 只能与 --lint 一起使用（把内容卫生提醒升为失败）。"
    if args.changelog and not args.lint:
        return "--changelog 只能与 --lint 一起使用（Backlog 回填提醒）。"
    if args.json and not args.streams:
        return "--json 只能与 --streams 一起使用。"
    if not (STREAM_ORPHAN_DAYS_MIN <= args.orphan_days <= STREAM_ORPHAN_DAYS_MAX):
        return (f"--orphan-days 必须在 {STREAM_ORPHAN_DAYS_MIN}–"
                f"{STREAM_ORPHAN_DAYS_MAX} 之间。")
    return None


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    error = _validate_modes(args)
    if error:
        print(error, file=sys.stderr)
        return 1
    root = resolve_root(args.root)
    if args.playbooks:
        target = Path(args.playbooks).expanduser()
        if not target.exists():
            print(f"剧本校验失败：路径不存在：{target}", file=sys.stderr)
            return 3
        return lint_playbooks(target)
    cfg = load_config(root)
    if args.rotate:
        return rotate(root, cfg, args.keep, args.apply,
                      args.rotate_scope or "progress", args.entry_max_bytes)
    plans = load_plans(root)
    if args.archive_done:
        return archive_done(root, cfg, plans, args.older_than, args.apply,
                            args.archive_scope or ARCHIVE_DONE_SCOPE_ALL)
    if args.streams:
        return streams(root, cfg, plans, args.orphan_days, args.json)
    if args.reports:
        return reports(root, cfg, plans)
    if args.decisions:
        return decisions(cfg, plans)
    if args.promises:
        return promises_view(root, cfg, plans)
    if args.digest or args.boot:
        return digest(root, cfg, plans, boot=args.boot)
    if args.handover:
        if args.rotate_before_handover:
            with contextlib.redirect_stdout(io.StringIO()):  # 不污染摘要正文
                rc = rotate(root, cfg, args.keep, True, "progress",
                            args.entry_max_bytes)
            detail = "已落盘" if rc == 0 else f"rc={rc}（未写入或部分写入）"
            print(f"[handover] progress 预轮转：{detail}。", file=sys.stderr)
        else:
            warning = progress_size_warning(root, cfg)
            if warning:
                print(f"{warning} 交接前可加 --rotate-before-handover 预轮转。",
                      file=sys.stderr)
        return handover(root, cfg, plans)
    if args.brief:
        return brief(root, cfg, plans)
    if args.selftest:
        selftest(plans, cfg)
        return 0
    if args.lint:
        changelog = None
        if args.changelog:
            changelog = Path(args.changelog).expanduser()
            if not changelog.is_absolute():
                changelog = root / changelog
        return run_lint(plans, strict=args.strict, root=root, cfg=cfg,
                        changelog=changelog)
    if args.check_fresh:
        return check_fresh(root, cfg, plans)

    if args.write:
        # T176 B1：保守回填可派生字段后再重解析渲染看板。
        backfill_plans(plans, cfg, root)
        plans = load_plans(root)
    if not (args.board or args.write or args.archive):
        # 裸命令默认一屏摘要；全量看板用 --board / --write / --archive。
        return brief(root, cfg, plans)
    board = render(plans, cfg, archive=args.archive)
    if args.write:
        target = root / cfg["board"]["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(board, encoding="utf-8")
        print(f"写入 {target.relative_to(root).as_posix()}（{len(board.splitlines())} 行）")
        warning = progress_size_warning(root, cfg)
        if warning:
            print(warning, file=sys.stderr)
    else:
        sys.stdout.write(board)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
