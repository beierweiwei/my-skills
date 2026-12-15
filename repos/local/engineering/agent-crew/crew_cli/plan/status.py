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
"""  # noqa: E501

from __future__ import annotations

import argparse
import contextlib
import fnmatch
import io
import re
import sys
from pathlib import Path

from ..core import config as crew_config
from ..core.paths import CrewPathsError, crew_dir
from .archive_done import archive_done
from .backfill import backfill_plans
from .const import (
    ARCHIVE_DONE_DEFAULT_DAYS,
    ARCHIVE_DONE_SCOPE_ALL,
    ARCHIVE_DONE_SCOPES,
    BRIEF_MAX_LINES,
    BRIEF_TABLE_HEADER,
    DIGEST_MAX_BYTES,
    ROTATE_DEFAULT_KEEP,
    ROTATE_ENTRY_MAX_BYTES,
    ROTATE_ENTRY_MIN_BYTES,
    ROTATE_LOCK_REL,
    ROTATE_SCOPE_ALL,
    ROTATE_SCOPES,
    STREAM_ORPHAN_DAYS,
    STREAM_ORPHAN_DAYS_MAX,
    STREAM_ORPHAN_DAYS_MIN,
)
from .fresh import check_fresh
from .lint import lint_playbooks, run_lint
from .model import (
    _agent_todo_rows,
    _captain_lines,
    _row_is_captain,
    _tables,
    load_config,
    load_plans,
    resolve_root,
)
from .progress import progress_size_warning
from .rotate import rotate
from .streams import streams
from .views import decisions, promises_view, reports

# ruff: noqa: F821  # helpers 由 _helper_modules/bind 与模块静态导入共同提供

def selftest(plans: list[Plan], cfg: dict) -> None:
    assert plans, "没有找到任何 plan"  # noqa: S101
    assert all(p.total for p in plans), "存在没有 Phase 的 plan"  # noqa: S101
    assert all(s in ("pending", "in_progress", "complete") for p in plans for _, s in p.phases)  # noqa: S101
    board = render(plans, cfg)
    assert "## 流表" in board and "## Backlog" in board and "## 待 Captain" in board  # noqa: S101
    assert BRIEF_TABLE_HEADER in board, "流表须与 --brief 同表头"  # noqa: S101
    assert "**现在：**" in board and "## 证据/plan 指针" in board, "看板缺一屏速读结构"  # noqa: S101
    assert board.index("## 待 Captain") < board.index("## 流表"), "待 Captain 应置顶于流表"  # noqa: S101
    cap = cfg["backlog"]["captainPrefix"]
    portfolio = next(
        (p for p in plans if fnmatch.fnmatch(p.path.parent.name, cfg["portfolioMatch"])), None
    )
    assert portfolio is not None, "缺少 portfolio plan（无法校验 T/C 分流）"  # noqa: S101
    # captain 切片止于紧邻 ## 节（S8-hotfix）：待 Captain 与 Backlog 间还隔着
    # 当前目标/总舵 Next Step/流表等节，旧口径切到 ## Backlog 会误吞中间节行
    captain = board.split("## 待 Captain", 1)[1].split("\n## ", 1)[0]
    backlog = board.split("## Backlog", 1)[1]
    captain_stray = [l for l in captain.splitlines()  # noqa: E741
                     if l.startswith("- ") and not l.startswith("- [ ] ⏸")]
    assert not captain_stray, "待 Captain 节混入非 ⏸ 条目行"  # noqa: S101
    # S4（2.2.19 B）：看板只输出 Backlog 计数、不再输出明细行，分流断言直接对
    # portfolio 解析结果——①C 前缀行、待 Captain 的 ⏸（含「⏸ 视情况」等未知 ⏸）
    # 不进 agent 待办，只有已知排队/定时 ⏸ 计数（看板计数须与解析一致）；②待 Captain
    # 行必须进汇总；③渲染条目仍是标准 `- [ ] ⏸` 语法。
    rows = _tables(portfolio.sections.get("Backlog", []))
    todo_rows = _agent_todo_rows(rows, cap)
    blocks = cfg["backlog"].get("captainBlocks") or {}
    count = re.search(r"- agent 待办 (\d+) 条（待 .+? 阻塞 (\d+) 条）", backlog)
    if todo_rows:
        assert count, "看板 Backlog 计数行缺失"  # noqa: S101
        assert int(count.group(1)) == len(todo_rows), (  # noqa: S101
            "Backlog 计数与 portfolio 解析不一致（C/⏸ 行混入 agent 待办）"
        )
        assert int(count.group(2)) == sum(1 for r in todo_rows if r[0] in blocks), (  # noqa: S101
            "Backlog 阻塞计数与解析不一致"
        )
    else:
        assert count is None, "agent 待办为空时看板不应输出计数行"  # noqa: S101
    captain_all = "\n".join(_captain_lines(plans, portfolio, cap, {}))
    for row in rows:
        if len(row) >= 5 and _row_is_captain(row, cap):
            assert row[0] in captain_all, f"{row[0]} 未进待 Captain 汇总（C 前缀/⏸ 分流）"  # noqa: S101
    print(f"selftest ok: {len(plans)} plans, {sum(p.total for p in plans)} phases")

def _submodule(name: str):
    """按模块名取包内实现模块（避免与同名旧符号函数冲突）。"""
    from importlib import import_module
    return import_module(f"{__package__}.{name}")


def _helper_modules() -> tuple:
    """绑定给 board/digest 的 helpers 模块集合（含本模块，兼容旧单模块打桩语义）。"""
    names = ("const", "model", "fresh", "progress", "receipts", "promises",
             "streams", "views", "handover", "rotate", "archive_done", "lint",
             "checks")
    return (*(_submodule(name) for name in names), sys.modules[__name__])


def render(plans, cfg, archive=None):
    plan_board = _submodule("board")
    plan_board.bind(*_helper_modules())
    return plan_board.render(plans, cfg, archive)


def handover(root, cfg, plans):
    plan_digest = _submodule("digest")
    plan_digest.bind(*_helper_modules())
    return plan_digest.handover(root, cfg, plans)


def _load_preflight_module():
    """复用未迁域 preflight 检查器（经包内过渡适配，不在此重复实现）。"""
    from ..guard.legacy import load_scripts_module
    return load_scripts_module("crew_preflight_for_digest", "crew-preflight.py")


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
    plan_digest = _submodule("digest")
    plan_digest.bind(*_helper_modules())
    return plan_digest.digest(root, cfg, plans, boot=boot)


def brief(root, cfg, plans):
    plan_digest = _submodule("digest")
    plan_digest.bind(*_helper_modules())
    return plan_digest.brief(root, cfg, plans)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="plan-status.py",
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
        help=f"默认视图（裸命令同此，≤{BRIEF_MAX_LINES} 行）：活跃流表（流/阶段/阶段完成数+健康/下一步/待 Captain/依赖/预计结束）"  # noqa: E501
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
        help="一次性在看板头部写入归档链接（显式动作，不改配置；配置 board.archive 为空时不写归档行）",  # noqa: E501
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


def _validate_modes(args) -> str | None:  # noqa: C901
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


def main(argv: list[str] | None = None) -> int:  # noqa: C901, PLR0912, PLR0915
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
