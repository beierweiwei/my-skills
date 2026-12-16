"""plan 文档模型与共享原语：配置/Plan 解析/待 Captain 归类/流表单元。"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from ..core import util as crew_util
from ..docmodel import backlog_doc, plan_doc
from .const import (
    ALL_DONE_MARK,
    BOARD_MAX_BYTES,
    BOARD_MAX_LINES,
    CONFIG_REL,
    DEFAULT_CONFIG,
    HEALTH_BLOCKED,
    HEALTH_DONE,
    HEALTH_WIP,
    LIGHT_CAPTAIN,
    LIGHT_DONE,
    LIGHT_TODO,
    PHASE_RE,
    PLAN_REF_RE,
    RESOLVED_MARK,
    SCRIPT_ROOT,
    SECTION_PAREN_RE,
    STATUS_RE,
)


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
    chain: list[tuple[str, str, str]] = field(default_factory=list)  # (节点, done|todo|captain, 说明)  # noqa: E501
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
    return [l.strip() for l in plan.sections.get("Next Step", []) if l.strip()]  # noqa: E741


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

def parse_plan(path: Path, root: Path) -> Plan:  # noqa: C901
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
        plan.deviations = sum(1 for r in _tables(plan.sections["Deviation"]) if not _row_resolved(r))  # noqa: E501
    return plan


def load_plans(root: Path) -> list[Plan]:
    return [parse_plan(p, root) for p in sorted((root / ".planning").glob("*/task_plan.md"))]


def _atomic_write(path: Path, text: str, mode: int | None = None) -> None:
    """原子替换（共享唯一实现）；mode 缺省沿用目标现有权限。"""
    crew_util.atomic_write_text(path, text, mode=mode)
_clip = plan_doc.clip
_todo_body = plan_doc.todo_body


def _text_bytes(lines: list[str]) -> int:
    return len(("\n".join(lines) + "\n").encode("utf-8"))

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

def _digest_stream_names(portfolio: Plan | None, plans: list[Plan]) -> dict[str, str]:
    """plan 相对路径 → portfolio 流名（与 --brief / --handover 同口径）。"""
    if portfolio is None:
        return {}
    index = {p.rel: p for p in plans}
    names: dict[str, str] = {}
    for name, lines in _iter_streams(portfolio):
        ref = next((PLAN_REF_RE.match(l).group(1) for l in lines if PLAN_REF_RE.match(l)), "")  # noqa: E741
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
