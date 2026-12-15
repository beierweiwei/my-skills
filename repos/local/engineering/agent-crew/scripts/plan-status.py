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

import json
import sys
import types
from pathlib import Path

sys.dont_write_bytecode = True


def _locate_pkg_root() -> Path | None:
    """定位 crew_cli 包根：技能源布局、cwd 向上、项目配置 skillRoot。"""
    def _ok(cand: Path | None) -> Path | None:
        if cand is not None and (cand / "crew_cli" / "plan" / "__init__.py").is_file():
            return cand.resolve()
        return None

    here = Path(__file__).resolve()
    found = _ok(here.parent.parent)
    if found is not None:
        return found
    cwd = Path.cwd().resolve()
    for cand in (cwd, *cwd.parents):
        found = _ok(cand)
        if found is not None:
            return found
    for base in (cwd, *cwd.parents):
        for rel in (".crew/orchestration.json", ".planning/orchestration.json"):
            cfg_path = base / rel
            if not cfg_path.is_file():
                continue
            try:
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            skill_root = cfg.get("skillRoot") if isinstance(cfg, dict) else None
            if isinstance(skill_root, str) and skill_root.strip():
                found = _ok(Path(skill_root).expanduser())
                if found is not None:
                    return found
    return None


_ROOT = _locate_pkg_root()
if _ROOT is not None and str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from crew_cli import plan as _impl


def __getattr__(name):
    """未注册模块（spec 加载）同样转发属性读取。"""
    return getattr(_impl, name)


def __dir__():
    return sorted(set(globals()) | set(dir(_impl)))


class _CompatModule(types.ModuleType):
    """按旧单模块语义转发属性读写与打桩（T270 过渡薄壳，P4/P5 删除）。"""

    def __getattr__(self, name):
        return getattr(_impl, name)

    def __setattr__(self, name, value):
        if name.startswith("__") and name.endswith("__"):
            super().__setattr__(name, value)
            return
        setattr(_impl, name, value)

    def __delattr__(self, name):
        if name.startswith("__") and name.endswith("__"):
            super().__delattr__(name)
            return
        delattr(_impl, name)


if __name__ != "__main__":
    _self = sys.modules.get(__name__)
    if (_self is not None and type(_self) is types.ModuleType
            and Path(getattr(_self, "__file__", "")).resolve() == Path(__file__).resolve()):
        _self.__class__ = _CompatModule


if __name__ == "__main__":
    raise SystemExit(_impl.main())
