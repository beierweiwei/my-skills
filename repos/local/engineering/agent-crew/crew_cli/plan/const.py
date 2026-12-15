"""plan 域常量与配置默认（T270 P2 自 scripts/plan-status.py 迁入）。"""

from __future__ import annotations

import re
from pathlib import Path

from ..docmodel import plan_doc

SCRIPT_ROOT = Path(__file__).resolve().parents[2]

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
DIGEST_MAX_BYTES = 8 * 1024  # T182：BOOT 独立预算；整体 digest 仍 ≤8KB
BOOT_MAX_BYTES = 4 * 1024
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

# —— 回执派生视图（--reports）表头/单元格预算 ——
REPORT_SUMMARY_CELL_MAX = 60
REPORT_PHASE_CELL_MAX = 40
REPORT_TABLE_HEADER = "| 流 | 阶段 | 状态 | 结果摘要 | 待决策 |"
