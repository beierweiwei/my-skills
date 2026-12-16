"""inbox 回执读取、guard handoff 行与 digest 截断辅助。"""

from __future__ import annotations

import json
from pathlib import Path

from ..core import util as crew_util
from ..core.paths import CrewPathsError, crew_dir
from .const import DIGEST_TRUNCATED_MARK, HANDOVER_PROGRESS_CLIP
from .model import _text_bytes

_pid_alive = crew_util.pid_alive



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


def _unread_receipts(root: Path) -> tuple[list[dict], str, int]:  # noqa: C901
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
