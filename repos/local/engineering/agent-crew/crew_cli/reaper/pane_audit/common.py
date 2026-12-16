"""pane-audit 公共基础：常量、Finding、数据源、回执与白名单判定。"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable  # noqa: F401
from dataclasses import dataclass
from datetime import UTC, datetime, timezone  # noqa: F401
from pathlib import Path

from ...core import herdr_cli
from ...core.capacity import DEFAULT_WHITELIST_PREFIXES  # noqa: F401
from ...core.config import HELM_TAB_LABEL, is_helm_tab, load_helm_labels  # noqa: F401
from ...core.gitops import same_repo
from ...core.paths import crew_dir as resolve_crew_dir  # noqa: F401

MAX_PANES_PER_TAB = 6
HELM_TAB_PREFIX = HELM_TAB_LABEL
HELM_AGENT_PREFIX = "helm"
DEFAULT_BLOCKED_GRACE_MINUTES = 30
FLOW_PHASE_RE = re.compile(r"^###\s+[Pp]hase\b")
FLOW_STATUS_LINE_RE = re.compile(r"\*\*Status:\*\*(.*)$")
FLOW_STATUS_VALUE_RE = re.compile(r"^(pending|in[ _]progress|complete)\b")
SHELL_PROCESS_NAMES = frozenset({
    "bash", "zsh", "sh", "fish", "dash", "ksh", "tcsh", "csh", "nu", "xonsh",
    "pwsh", "powershell", "cmd", "cmd.exe",
})
EMPTY_PANE_STATUSES = ("", "unknown", "idle")
# herdr 语义：idle/done 都是 ready-for-input，done 仅表示回合结束未查看，
# 不等于进程退出（T291/T292）。完成流回收仍用 idle/done；旧 helm 自动回收
# 不得把 done 当可关，只认 idle（旧工位驻留）与明确 closed。
IDLE_AGENT_STATUSES = ("idle", "done")
OLD_HELM_CLOSEABLE_STATUSES = ("idle", "closed")
KIND_TEXT = {
    "tab-overflow": "单 tab pane 超限",
    "helm-tab-multi-pane": "总舵 tab 多 pane",
    "multiple-helm-tabs": "多个总舵 tab",
    "residual-old-helm": "旧 helm 残留",
    "empty-pane": "多余空 pane",
    "flow-complete-tab": "完成流回收 tab",
    "flow-active-tab": "活跃流 tab（只报告不关）",
    "orphan-pane": "pane 无 registry",
    "orphan-registry": "registry 无 pane",
    "empty-tab": "空 tab",
    "blocked-overdue": "blocked 工位超时未处置",
    "yolo-missing": "qoder 工位缺 YOLO 权限参数",
    "opencode-permission-missing": "opencode 工位组合产物缺 permission 块",
}


class AuditError(RuntimeError):
    """取数/解析/参数错误；main 捕获后非零退出。"""


@dataclass(frozen=True)
class Finding:
    kind: str
    target: str
    label: str
    detail: str
    action: str | None  # "pane" / "tab" / None（仅报告）
    next_step: str


def format_finding(finding: Finding) -> str:
    return (
        f"[告警] {KIND_TEXT[finding.kind]}：{finding.target}（{finding.label}）："
        f"{finding.detail}\n  下一步：{finding.next_step}"
    )


# ---------------------------------------------------------------------------
# 数据源
# ---------------------------------------------------------------------------

def normalize_snapshot(data: object) -> dict:
    """统一为 {tabs, panes, agents}；兼容 herdr `{"result": {"snapshot": ...}}` 包装。"""
    if not isinstance(data, dict):
        raise AuditError("snapshot 必须是 JSON 对象")
    result = data.get("result")
    if isinstance(result, dict):
        snapshot = result.get("snapshot")
        data = snapshot if isinstance(snapshot, dict) else result
    normalized: dict = {}
    for key in ("tabs", "panes", "agents"):
        value = data.get(key, [])
        if value is None:
            value = []
        if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
            raise AuditError(f"snapshot.{key} 应为对象数组")
        normalized[key] = value
    return normalized


def load_fixture(path: str) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise AuditError(f"无法读取 snapshot 文件 {path}：{exc}") from exc
    except ValueError as exc:
        raise AuditError(f"snapshot JSON 解析失败 {path}：{exc}") from exc
    return normalize_snapshot(data)


def herdr_run(args: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(["herdr", *args], text=True, capture_output=True, check=False)  # noqa: S603, S607
    except OSError as exc:
        raise AuditError(f"无法执行 herdr {' '.join(args)}：{exc}") from exc


def herdr_json(args: list[str]) -> dict:
    proc = herdr_run(args)
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip() or f"退出码 {proc.returncode}"
        raise AuditError(f"herdr {' '.join(args)} 失败：{detail}")
    try:
        payload = json.loads(proc.stdout)
    except ValueError as exc:
        raise AuditError(f"herdr {' '.join(args)} JSON 解析失败：{exc}") from exc
    if not isinstance(payload, dict):
        raise AuditError(f"herdr {' '.join(args)} 返回非对象 JSON")
    return payload


def _result(payload: dict) -> dict:
    result = payload.get("result")
    return result if isinstance(result, dict) else {}


def load_live_snapshot() -> dict:
    try:
        payload = herdr_json(["api", "snapshot"])
        result = _result(payload)
        snapshot = result.get("snapshot")
        if isinstance(snapshot, dict):
            return normalize_snapshot(snapshot)
        if any(key in result for key in ("tabs", "panes", "agents")):
            return normalize_snapshot(result)
        raise AuditError("snapshot 缺少 tabs/panes/agents")
    except AuditError as snapshot_error:
        try:
            tabs = _result(herdr_json(["tab", "list"])).get("tabs")
            panes = herdr_cli.entries(herdr_json(["pane", "list"]), "panes")
            agents = herdr_cli.entries(herdr_json(["agent", "list"]), "agents")
            return normalize_snapshot({"tabs": tabs, "panes": panes, "agents": agents})
        except AuditError as list_error:
            raise AuditError(
                f"取数失败：snapshot（{snapshot_error}）；回退 list（{list_error}）"
            ) from list_error


def filter_workspace(items: list[dict], workspace: str | None) -> list[dict]:
    if not workspace:
        return items
    return [
        item for item in items
        if str(item.get("workspace_id") or workspace) == workspace
    ]


# ---------------------------------------------------------------------------
# 回执（blocked SLA；只读，失败 fail-soft）
# ---------------------------------------------------------------------------

def parse_receipt_ts(value: object) -> datetime | None:
    """解析回执 `ts`（ISO8601，`Z` 后缀；无时区按 UTC）；缺失/非法返回 None。"""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def load_receipts(crew_dir: Path | None) -> list[dict]:
    """读取 `<crew-dir>/inbox/*.json`；目录缺失/文件损坏 fail-soft（跳过该文件）。"""
    if crew_dir is None:
        return []
    try:
        paths = sorted((Path(crew_dir) / "inbox").glob("*.json"))
    except OSError:
        return []
    receipts: list[dict] = []
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue  # 损坏/不可读回执跳过
        if isinstance(data, dict):
            receipts.append(data)
    return receipts


def latest_receipt_for(
    agent: dict, receipts: list[dict]
) -> tuple[dict, datetime] | None:
    """取该 agent 的最新一条回执：`work_slot == pane_id` 优先、其次 `from == name`。

    归属命中 slot 或 name 均视为该 agent 的回执，按 `ts` 最大取最新（同一 ts 时
    slot 命中优先）；`ts` 缺失/非法或非对象回执跳过（fail-soft）。
    """
    pane_id = str(agent.get("pane_id") or "")
    name = str(agent.get("name") or "")
    best: tuple[dict, datetime] | None = None
    best_key: tuple[datetime, bool] | None = None
    for receipt in receipts:
        if not isinstance(receipt, dict):
            continue
        slot_match = bool(pane_id) and str(receipt.get("work_slot") or "") == pane_id
        name_match = bool(name) and str(receipt.get("from") or "") == name
        if not (slot_match or name_match):
            continue
        ts = parse_receipt_ts(receipt.get("ts"))
        if ts is None:
            continue
        key = (ts, slot_match)
        if best_key is None or key > best_key:
            best_key, best = key, (receipt, ts)
    return best


# ---------------------------------------------------------------------------
# 巡检
# ---------------------------------------------------------------------------

def is_whitelisted_tab(
    tab: dict,
    prefixes: tuple[str, ...],
    helm_labels: tuple[str, ...] = (HELM_TAB_PREFIX,),
) -> bool:
    label = str(tab.get("label") or "").strip()
    return label.startswith(prefixes) or is_helm_tab(tab, helm_labels)


def is_helm_agent(agent: dict) -> bool:
    return str(agent.get("name") or "").lower().startswith(HELM_AGENT_PREFIX)


def _label(tab: dict | None) -> str:
    if not tab:
        return "-"
    return str(tab.get("label") or "-").strip() or "-"


# ---------------------------------------------------------------------------
# 项目 workspace/root 归属 scope（T292：跨 workspace 不得自动关闭）
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ProjectScope:
    """本项目 workspace 范围；active=False 仅表示无 workspace 信息的旧夹具。"""

    active: bool = False
    workspaces: frozenset[str] = frozenset()
    reason: str = ""

    def allows(self, workspace: str) -> bool:
        if not self.active:
            return True
        return bool(workspace) and workspace in self.workspaces


def item_workspace(item: dict) -> str:
    """条目 workspace：优先 workspace_id，否则取 pane_id/tab_id 冒号前缀。"""
    workspace = str(item.get("workspace_id") or "").strip()
    if workspace:
        return workspace
    for key in ("pane_id", "tab_id"):
        value = str(item.get(key) or "")
        if ":" in value:
            return value.split(":", 1)[0]
    return ""


def _item_cwd(item: dict) -> str:
    cwd = str(item.get("cwd") or "").strip()
    if cwd:
        return cwd
    return str(item.get("foreground_cwd") or "").strip()


def _cwd_in_project_root(cwd: str, root: str | Path) -> bool:
    try:
        cwd_path = Path(cwd).expanduser().resolve()
        root_path = Path(root).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    if cwd_path == root_path or cwd_path.is_relative_to(root_path):
        return True
    try:
        return same_repo(cwd_path, root_path) is True
    except Exception:  # noqa: BLE001 - 归属无法确认按非本项目处理
        return False


def _cwd_scope(snapshot: dict, root: str | Path) -> ProjectScope | None:
    flags: dict[str, list[bool]] = {}
    seen = False
    items = list(snapshot.get("panes") or []) + list(snapshot.get("agents") or [])
    for item in items:
        cwd = _item_cwd(item)
        if not cwd:
            continue
        seen = True
        workspace = item_workspace(item)
        if not workspace:
            continue
        state = flags.setdefault(workspace, [False, False])
        if _cwd_in_project_root(cwd, root):
            state[0] = True
        else:
            state[1] = True
    if not seen:
        return None
    allowed = frozenset(
        workspace for workspace, (project, foreign) in flags.items()
        if project and not foreign)
    if allowed:
        return ProjectScope(True, allowed, f"cwd 归属项目根 {root}")
    return ProjectScope(
        True, frozenset(),
        "快照 cwd 无可信本项目 workspace（跨 workspace/归属不明，零自动关闭）")


def _tag_scope(snapshot: dict) -> ProjectScope:
    workspaces: set[str] = set()
    for key in ("tabs", "panes", "agents"):
        for item in snapshot.get(key) or []:
            workspace = item_workspace(item)
            if workspace:
                workspaces.add(workspace)
    if len(workspaces) == 1:
        return ProjectScope(True, frozenset(workspaces), "快照仅一个 workspace")
    if len(workspaces) > 1:
        return ProjectScope(
            True, frozenset(),
            "快照含多个 workspace 且无 cwd 归属证据（保守零自动关闭）")
    return ProjectScope(False, frozenset(), "快照无 workspace 信息（legacy fixture）")


def resolve_project_scope(
    snapshot: dict, root: str | Path | None = None,
) -> ProjectScope:
    """解析本项目 scope：有 cwd 时按 cwd 归属，否则按 workspace 标签；多都不明→fail-closed。

    - 任一 workspace 同时含本项目 cwd 与外部 cwd → 该 workspace 视为混合，不授权；
    - 无 cwd 且多 workspace → 无法归属，零自动关闭（active=True, 空集合）；
    - 无任何 workspace 信息 → active=False（既有单测夹具口径，不改变行为）。
    """
    if root is not None and str(root).strip():
        scope = _cwd_scope(snapshot, root)
        if scope is not None:
            return scope
    return _tag_scope(snapshot)
