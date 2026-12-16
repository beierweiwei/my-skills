
import re
from pathlib import Path

from ...core import config as crew_config
from ...core.paths import CrewPathsError
from ...core.paths import crew_dir as resolve_crew_dir
from .checks import (
    check_agents,
    check_board,
    check_capacity,
    check_claim,
    check_close_safety,
    check_guard,
    check_helm_name,
    check_helm_tab,
    check_layout,
    check_repo,
    check_session,
    check_taskclass,
)
from .common import check_ctxalert, check_inbox, check_wake, utc_now
from .ticket import (
    _task_scope_mode,
    check_parallel_analysis,
    check_plan_boundary,
    check_task_scope,
    check_ticket_wording,
)


def collect_checks(root: Path, wake_ttl: int,
                   full: bool = False,
                   ticket: Path | None = None) -> tuple[list[dict], Path | None, str]:
    try:
        crew = resolve_crew_dir(root)
        crew_error = ""
    except CrewPathsError as exc:
        crew, crew_error = None, str(exc)
    checks = [
        check_wake(crew, wake_ttl, crew_error),
        check_ctxalert(crew, wake_ttl, crew_error),
        check_inbox(crew, crew_error, full=full),
        check_agents(root),
        check_helm_tab(root),
        check_board(root),
        check_guard(crew, crew_error),
    ]
    # 2.2.31 工单 07B：容量附项（同口径计数；展示不阻断——healthy 仍按既有检查项）
    capacity = check_capacity(root)
    capacity_check = {
        "id": "capacity",
        "label": "工位容量（附项）",
        "available": capacity["level"] != "unknown",
        "ok": capacity["level"] in ("ok", "warn"),
        "detail": f"{capacity['capacity']} level={capacity['level']}",
    }
    # T96 Phase A：⑨ 会话读量 + 首报（warn 不阻断，见模块 docstring）
    session_check = check_session(root)
    # T98/O1：占用声明覆盖（warn 附项，与 doctor claim.coverage 同口径）
    claim_check = check_claim(root, crew, crew_error)
    items = [*checks, capacity_check, session_check, claim_check,
             check_close_safety(crew, crew_error)]
    if ticket is not None:  # S3：⑪ 并行依赖分析；T170 B1：⑫ 任务范围；T207：⑬ 措辞
        items.append(check_parallel_analysis(ticket))
        items.append(check_task_scope(ticket, _task_scope_mode(root)))
        items.append(check_ticket_wording(ticket, root))
    # T201：plan 写入边界（warn 附项）
    items.append(check_plan_boundary(root))
    # T102：⑪ helm 名一致性（warn 附项；--ticket 时顺延）
    items.append(check_helm_name(root, crew, crew_error))
    # T236：跨仓工位（warn 附项；不改变退出码语义）
    items.append(check_repo(root))
    # T237：同类单工位/事项类别（warn 附项；只列清单不自动修）
    items.append(check_taskclass(root))
    # T249：.crew 统一布局/旧残留检查（warn 附项）
    items.append(check_layout(root))
    return items, crew, crew_error


_AGENT_CTX_RE = re.compile(
    r"^-\s+(?P<name>\S+)\s+status=\S+\s+ctx=(?P<ctx>[0-9.]+)k/1M\b")


def _detail_first_line(detail: str, limit: int = 200) -> str:
    """detail 首行按字节截断（不切坏 UTF-8）；无 detail 返回空串。"""
    line = detail.splitlines()[0].strip() if detail else ""
    data = line.encode("utf-8")
    if len(data) <= limit:
        return line
    return data[:limit].decode("utf-8", errors="ignore")


def _ctx_warn(root: Path) -> float:
    """helm.ctxWarn（默认 0.55，crew_config 唯一来源）；读配置失败回默认值。"""
    try:
        helm = crew_config.load_config(root).get("helm") or {}
        return float(helm.get("ctxWarn", crew_config.CTX_WARN))
    except (TypeError, ValueError):
        return crew_config.CTX_WARN


def over_threshold_agents(detail: str, warn_ratio: float) -> list[str]:
    """从 ④ detail 提取 ctx ≥ helm.ctxWarn（1M 对应的 k 值）的 agent，
    格式 `name ctx=NNNk`；无法解析 ctx 的行跳过（未知不冒充超阈）。"""
    threshold_k = warn_ratio * 1000  # ctx 以 k/1M 展示
    found: list[str] = []
    for line in detail.splitlines():
        match = _AGENT_CTX_RE.match(line.strip())
        if not match:
            continue
        try:
            ctx_k = float(match.group("ctx"))
        except ValueError:
            continue
        if ctx_k >= threshold_k:
            found.append(f"{match.group('name')} ctx={ctx_k:g}k")
    return found


def render_text(root: Path, crew: Path | None, crew_error: str,  # noqa: C901, PLR0912
                checks: list[dict]) -> str:
    marks = "①②③④⑤⑥⑦⑧⑨⑩⑪"
    lines = [f"preflight root={root} time={utc_now()}"]
    root_prefix = str(root) + "/"

    def _short(text: str) -> str:
        # 来源路径按仓根相对显示，省字节且足够定位；仓外原样保留。
        return text.replace(root_prefix, "") if root_prefix in text else text

    if crew is not None:
        lines[0] += f" crew={_short(str(crew))}"
    else:
        lines[0] += f" crew=不可用（{crew_error or '未知原因'}）"
    # A1：按实际项数渲染（容量/ctxalert 等附项也要显示），不再 zip 固定项数。
    # 每项一行（关键值 + 来源），不展开 detail 长段；明细走 --json。
    for index, item in enumerate(checks, 1):
        mark = marks[index - 1] if index <= len(marks) else f"{index}."
        title = item.get("title") or item.get("label") or item.get("id", "?")
        value = item.get("value") or item.get("detail") or "-"
        source = _short(item.get("source", "-"))
        available = "可用=是" if item["available"] else "可用=否"
        health = "健康" if item["ok"] else ("未知" if not item["available"] else "需关注")
        check_id = item.get("id")
        wake_exists = (check_id == "wake" and item["available"]
                       and not value.startswith("缺失"))
        if wake_exists and item["ok"]:
            # 未过期但有待办也算待处理（wake 存在即有事要做）。
            health = "待处理"
        lines.append(
            f"{mark} {title}：[{available}；{health}] "
            f"值={value}；来源={source}")
        if wake_exists and item["ok"]:
            body = _detail_first_line(item.get("detail", ""))
            if body and body not in value:
                lines.append(f"   叫醒正文：{body}")
        elif wake_exists:
            # T205：过期 wake 只标注生成时间与过期状态，不再展示旧叫醒正文。
            lines.append("   叫醒正文：已忽略（guard.wake 已过期）")
        elif (check_id == "ctxalert" and item["available"]
              and not value.startswith("缺失")):
            body = _detail_first_line(item.get("detail", ""))
            if body:
                lines.append(f"   告警正文：{body}")
        elif check_id == "agents" and item["available"]:
            over = over_threshold_agents(item.get("detail", ""), _ctx_warn(root))
            lines.append("   超阈 agent：" + "；".join(over) if over
                         else "   无超阈 agent")
        elif check_id == "session" and item["available"] and not item["ok"]:
            for alert in item.get("detail", "").splitlines()[:3]:
                if alert.strip():
                    lines.append(f"   告警：{alert.strip()}")
    lines.append("查询入口：crew-ops.py task running|open|ready|show｜"
                 "crew-ops.py handoff read|write｜crew-ops.py receipt pending")
    return "\n".join(lines) + "\n"


