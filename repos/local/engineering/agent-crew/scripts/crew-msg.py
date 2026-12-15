#!/usr/bin/env python3
"""编排回执通道：文件为真源，推送只是可选投递。

回执落点：<git-common-dir>/crew/inbox/<receipt-id>.json（tmp + rename 原子写）。
跨项目：推送前把回执副本原子写入收件方 `<git-common-dir>/crew/inbox/`；解析失败只报
「未落收件方 inbox」不阻断推送（T28）。
注册表：<git-common-dir>/crew/registry.json，只存 Herdr 不知道的路由；默认不创建。

推送边界（2.2.17；2.2.32/T76/B1 同项目放宽）：
- opencode→opencode：POST /api/session/{id}/prompt，请求体 delivery=queue；
- 同项目（任意 runtime → 任意 runtime）：auto 且目标为本机同项目 herdr agent 时
  默认 `herdr agent prompt <目标名>` 直推（运行时无关通道；发送方不再限 qoder——
  claude 发送方同项目回执到达即注入，消灭「送达不唤醒」notification 大分支；
  投递结果 runtime=same-project、delivery_runtime=herdr-prompt）；
- qoder→qoder：默认 `herdr agent prompt <目标名>` 直推（非交互、无跨会话审批）；
  `--via sendmessage` 显式回到 DELEGATE（需接收方人工确认，inbox 为真源）；
  `--via herdr` 强制 herdr，herdr 调用失败时回退 DELEGATE 并返回诊断错误；
- 聚焦守卫（T37）：qoder 直推前先查目标 pane 的 `focused`；聚焦则跳过注入，
  回执落 inbox + Herdr 通知，投递结果记 `delivery=inbox_fallback`；
  `herdr pane list` 不可用/字段缺失按 fail-safe 同样不注入（`--via herdr` 同此口径，
  不注入、落 inbox + 通知，结果字段与 note 显式标注）；
- 审批安全矩阵（2.2.21）：qoder 直推前另查目标是否有未闭合 permission-ask
  （`crew_approvals.pending_approvals`）；有则跳过注入（注入可能被审批对话框
  消费为「批准」），回执落 inbox + 通知，delivery 记 `inbox_fallback`；
- 可达性（A-1）：显式 qoder 直推时目标不在本机 `herdr agent list`，或 agent list
  调用失败/不可解析，按「目标不可达」处理——不注入、`ok=False`、退出码 3，
  不冒充 inbox_fallback 成功；
- claude / codex：本期只做路由校验与接口占位，不真实投递；
- 跨产品：只写文件 + Herdr 通知；
- `--target-runtime auto`（默认）：先查 registry；无路由时，若 `--to` 是本机 herdr
  agent 且与发送方同一项目（收件方 inbox 即本地 inbox），按 qoder 直推（含 T37
  聚焦守卫），回执到达即唤醒收件方（FB-039）；跨项目、目标不可达、发送方非 qoder
  或显式 `--target-runtime herdr` 时只写文件 + Herdr 通知（`delivery=notification`，
  note 写明未注入）。auto 已判定同项目后，二次 `herdr agent list` 失败或目标从列表
  消失按 cheatsheet A-1 情形③处理（`delegate ok=false` + 退出码 3，note 写明原因）。
- 回执即报告（2.2.34）：`status=done` 默认不注入目标 pane——只落 inbox + Herdr 通知
  （`delivery=notification`）；需要显式注入用 `--via herdr`（或显式
  `--target-runtime <runtime>`）。`blocked`/`captain` 维持注入，不静默重要事项。
- 审计：投递成功后把 `delivery` 写回本地回执副本（`herdr` / `inbox_fallback` /
  `sendmessage-delegate` / `notification` 等）；收件方副本不含该字段。

已读游标（T42）：
- 游标文件：`<git-common-dir>/crew/inbox-read-cursor.json`，格式
  `{"version": 1, "read": {"<receipt_id>": "<标记时间 ISO8601>"}}`；
  flock 串行化 + tmp/rename 原子写（锁文件 `inbox-read-cursor.lock`）。
- inbox 文件仍是唯一真源（R1）：游标只记读者已读到哪里，不改回执状态、不删回执文件。
- `ls --unread` 只列未读；`ls --mark-read <receipt_id>...` 或 `ls --mark-read --all`
  标记已读；游标按 crew-dir 持久化，换舵/新会话/新进程读同一游标。
- `ls --mark-read --all` 只标记 inbox 中 `<receipt_id>.json` 实际存在的回执；文件名与
  receipt_id 不一致的历史外部条目跳过并在 stderr 汇总告警（rc=0，不整体失败，S13）。
- fail-safe：游标损坏/不可读 → `--unread` 按全量未读处理并告警；游标不可写 →
  标记失败退出码 1，`--unread` 退化为全量并告警。

推送失败不回滚回执。退出码：0 成功；1 参数/注册表/回执错误；3 回执成立但投递失败。

示例：
  python3 scripts/crew-msg.py write --from builder-1 --runtime opencode --task T-1 \\
      --status done --summary "切片完成" --commit abc123 \\
      --branch main --evidence "python3 -m unittest ..." \\
      --work-slot "builder·T-1" --to helm
  python3 scripts/crew-msg.py ls --status blocked
  python3 scripts/crew-msg.py ls --unread
  python3 scripts/crew-msg.py ls --mark-read <receipt-id> [<receipt-id> ...]
  python3 scripts/crew-msg.py ls --mark-read --all
  python3 scripts/crew-msg.py read <receipt-id>
  python3 scripts/crew-msg.py push <receipt-id> --to helm
  python3 scripts/crew-msg.py archive --older-than 30 [--apply]
  python3 scripts/crew-msg.py cleanup --compose-days 7 [--apply]

registry.json 结构：
  {
    "version": 1,
    "routes": {
      "oc-1": {"runtime": "opencode", "server": "http://127.0.0.1:4096",
               "session": "ses_xxx", "plan": ".planning/x/task_plan.md"},
      "claude-1": {"runtime": "claude", "socket": "/tmp/claude-inbox.sock"},
      "codex-1": {"runtime": "codex", "thread": "thr_xxx", "socket": "/tmp/codex.sock"}
    }
  }
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys

import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True  # 不在项目 scripts/ 留 __pycache__
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:  # 2.2.21：注入前审批等待检测；模块缺失时保持旧行为（fail-soft）。
    from crew_approvals import pending_approvals
except Exception:  # noqa: BLE001
    pending_approvals = None
from crew_paths import CrewPathsError, crew_dir, peer_inbox  # noqa: E402
import crew_identity  # noqa: E402  # T187：ls 默认按本工位身份过滤
import crew_util  # noqa: E402  # 原子写 / flock 唯一实现
import crew_prompt_box  # noqa: E402  # 聚焦且输入区空才注入（唯一检测实现）
import crew_prompt_adapters  # noqa: E402  # P0：runtime 判定/清空/ctx 唯一接口
import crew_evidence  # noqa: E402  # T186：证据指针校验独立模块
import crew_protocol  # noqa: E402  # W2：任务协议 kind 分支/归一化唯一实现
try:  # W3：回执闸门只观测；模块缺失（旧安装）不阻断回执写入。
    import receipt_gate  # noqa: E402
except Exception:  # noqa: BLE001
    receipt_gate = None

SENDER_RUNTIMES = ("qoder", "opencode", "claude", "codex")
VIA_MODES = ("auto", "herdr", "sendmessage")
QODER_APPROVAL_WARNING = "需接收方人工确认（Qoder 跨会话审批），inbox 为真源"
HERDR_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
STATUSES = ("done", "blocked", "captain")
# T225：目标 agent 状态的注入硬门（与 dispatch T221 同口径）。
INJECT_HARD_STATUSES = frozenset({"working", "blocked", "awaiting_approval"})
# T225：异常通知按 (target, reason) 合并，窗口内最多一条。
NOTIFY_THROTTLE_FILENAME = "notify-throttle.json"
NOTIFY_THROTTLE_SECONDS = 600
# T171：kind=work 回执的改动类型/证据类型/证据层级；枚举真源在 receipt_gate。
CHANGE_TYPES = getattr(receipt_gate, "CHANGE_TYPES", ())
EVIDENCE_TYPES = getattr(receipt_gate, "EVIDENCE_TYPES", ())
EVIDENCE_LEVELS = getattr(receipt_gate, "EVIDENCE_LEVELS", ())
CURSOR_FILENAME = "inbox-read-cursor.json"
CURSOR_LOCK_FILENAME = "inbox-read-cursor.lock"
CURSOR_VERSION = 1
# T231：inbox 归档 / 运行目录清理（默认 dry-run，--apply 才动；只移动/归档，不删原文）。
INBOX_ARCHIVE_SUBDIR = "archive"
INBOX_ARCHIVE_DEFAULT_DAYS = 30
INBOX_ARCHIVE_DAYS_MAX = 3650
COMPOSE_DEFAULT_DAYS = 7
COMPOSE_DAYS_MAX = 3650
LOG_DEFAULT_MAX_MB = 50
LOG_DEFAULT_KEEP_MB = 10
LOG_MB_MAX = 10240
CLEANUP_LOG_NAME = "cleanup-log.jsonl"
RUNTIME_LOG_NAMES = ("agent-log.jsonl", "dispatch-log.jsonl")
# T187 追加：ls 默认摘要（本工位 + 未读 + 近 1 天、短字段、≤2KB）；--all 全量。
LS_SUMMARY_MAX_BYTES = 2048
LS_SUMMARY_MAX_LINES = 10
LS_ALL_MAX_BYTES = 8192
LS_ALL_MAX_LINES = 50
LS_DEFAULT_SINCE_SECONDS = 24 * 3600
LS_SUMMARY_CLIP = 40
TODO_MAX_LINES = 10
TODO_MAX_BYTES = 2048
DIGEST_MAX_LINES = 10
DIGEST_MAX_BYTES = 2048
# T191：单条回执落盘 JSON 硬上限；超限拒收并提示精简（不静默截断，schema 不变）。
RECEIPT_MAX_BYTES = 4096
# T242：回执精简——worker 自行提交，新回执只带 commit（+可选 worktree/branch），
# 不再要求/发送 changed_files[]；旧回执含 changed_files 仍原样可读。
RECEIPT_FIELDS = (
    "receipt_id",
    "from",
    "runtime",
    "task",
    "status",
    "commit",
    "evidence",
    "work_slot",
    "findings",
    "summary",
    "ts",
)
ROUTE_COMMON_KEYS = {"runtime", "plan"}
ROUTE_KEYS_BY_RUNTIME = {
    "opencode": {"server", "session"},
    "claude": {"socket"},
    "codex": {"thread", "socket"},
}

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_PUSH_FAILED = 3


class CrewMsgError(Exception):
    """回执或命令用法错误（退出码 1）。"""


class RegistryError(CrewMsgError):
    """注册表缺失必需路由或内容非法（退出码 1）。"""


utc_now = crew_util.utc_now

def make_receipt_id(from_: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", str(from_)).strip("-._")[:40] or "worker"
    return f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{slug}-{secrets.token_hex(3)}"


def validate_receipt_id(receipt_id: str) -> None:
    if not isinstance(receipt_id, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", receipt_id
    ):
        raise CrewMsgError(
            f"非法 receipt_id: {receipt_id!r}（只允许字母数字._-，且不能以符号开头）"
        )


def default_crew_dir(root: Path | None = None) -> Path:
    try:
        return crew_dir(root or Path.cwd())
    except CrewPathsError as exc:
        raise CrewMsgError(f"运行时目录解析失败：{exc}") from exc


def inbox_dir(crew_dir: Path) -> Path:
    return Path(crew_dir) / "inbox"


def registry_path(crew_dir: Path) -> Path:
    return Path(crew_dir) / "registry.json"


def _optional_report_fields(
    decisions_needed: list[str] | None,
    phase: str,
    missing: list[str] | None,
    status: str,
) -> list[str]:
    # 2.2.34/工单10：可选上报字段（旧回执无该字段同样可读；缺失不报错）。
    if decisions_needed is not None:
        if not isinstance(decisions_needed, list) or any(
                not isinstance(item, str) for item in decisions_needed):
            raise CrewMsgError(
                f"--decisions-needed 须为字符串数组，收到: {decisions_needed!r}")
    if not isinstance(phase, str):
        raise CrewMsgError(f"--phase 须为字符串，收到: {phase!r}")
    # S8：blocked 回执必须写「缺什么」（事实/授权/数据/环境）；旧回执无该字段仍可读。
    missing_items = list(missing or [])
    if any(not isinstance(item, str) or not item.strip() for item in missing_items):
        raise CrewMsgError(f"--missing 须为非空字符串数组，收到: {missing!r}")
    if status == "blocked" and not missing_items:
        raise CrewMsgError(
            "status=blocked 必须用 --missing 写明缺什么（事实/授权/数据/环境）；"
            "未排查清楚的「不可行」不算 blocked 回执")
    return missing_items


def build_receipt(
    *,
    from_: str,
    runtime: str,
    task: str,
    status: str,
    summary: str,
    commit: str = "",
    worktree: str = "",
    branch: str = "",
    changed_files: list[str] | None = None,  # 旧回执/夹具兼容；新流程不写
    evidence: list[str] | None = None,
    work_slot: str = "",
    findings: list[str] | None = None,
    receipt_id: str | None = None,
    ts: str | None = None,
    handoff_read_bytes: int | None = None,
    to: str = "",
    decisions_needed: list[str] | None = None,
    phase: str = "",
    missing: list[str] | None = None,
    task_refs: list[str] | None = None,
    completion: str | None = None,
    remaining: list[str] | None = None,
    kind: str | None = None,
    review_commit: str = "",
    change_type: str = "",
    evidence_type: str = "",
    evidence_level: str = "",
) -> dict:
    if runtime not in SENDER_RUNTIMES:
        raise CrewMsgError(f"未知 runtime: {runtime!r}（可选: {', '.join(SENDER_RUNTIMES)}）")
    if status not in STATUSES:
        raise CrewMsgError(f"未知 status: {status!r}（可选: {', '.join(STATUSES)}）")
    for field, value in (("from", from_), ("task", task), ("summary", summary)):
        if not isinstance(value, str) or not value.strip():
            raise CrewMsgError(f"--{field} 不能为空")
    _validate_handoff_read_bytes(handoff_read_bytes)
    rid = receipt_id or make_receipt_id(from_)
    validate_receipt_id(rid)
    missing_items = _optional_report_fields(decisions_needed, phase, missing, status)
    receipt = {
        "receipt_id": rid,
        "from": from_,
        "runtime": runtime,
        "task": task,
        "status": status,
        "commit": commit,
        "evidence": list(evidence or []),
        "work_slot": work_slot,
        "findings": list(findings or []),
        "summary": summary,
        "ts": ts or utc_now(),
    }
    _attach_optional_receipt_fields(
        receipt, worktree=worktree, branch=branch,
        changed_files=changed_files, to=to,
        handoff_read_bytes=handoff_read_bytes,
        decisions_needed=decisions_needed, phase=phase,
        missing_items=missing_items, review_commit=review_commit)
    _attach_gate_fields(receipt, task_refs, completion, remaining, kind,
                        change_type, evidence_type, evidence_level)
    return receipt


def _validate_handoff_read_bytes(value: int | None) -> None:
    """S6：可选字段，非负 int；bool 是 int 子类需显式排除；非法即拒绝、不落文件。"""
    if value is not None and (
        isinstance(value, bool) or not isinstance(value, int) or value < 0
    ):
        raise CrewMsgError(
            f"--handoff-read-bytes 须为非负整数，收到: {value!r}")


def _attach_optional_receipt_fields(receipt: dict, *, worktree: str,
                                    branch: str, changed_files: list[str] | None,
                                    to: str, handoff_read_bytes: int | None,
                                    decisions_needed: list[str] | None,
                                    phase: str,
                                    missing_items: list[str],
                                    review_commit: str) -> None:
    """可选字段落盘：worktree/branch、兼容 changed_files、to/派生字段/评审对象。"""
    if isinstance(worktree, str) and worktree.strip():
        receipt["worktree"] = worktree.strip()
    if isinstance(branch, str) and branch.strip():
        receipt["branch"] = branch.strip()
    if changed_files is not None:
        receipt["changed_files"] = list(changed_files)
    if isinstance(to, str) and to.strip():
        receipt["to"] = to.strip()
    if handoff_read_bytes is not None:
        receipt["handoff_read_bytes"] = handoff_read_bytes
    if decisions_needed is not None:
        receipt["decisions_needed"] = list(decisions_needed)
    if isinstance(phase, str) and phase.strip():
        receipt["phase"] = phase.strip()
    if missing_items:
        receipt["missing"] = missing_items
    if isinstance(review_commit, str) and review_commit.strip():
        receipt["review_commit"] = review_commit.strip()


def _attach_gate_fields(receipt: dict, task_refs, completion, remaining,
                        kind, change_type="", evidence_type="",
                        evidence_level="") -> None:
    """闸门新字段（W3：只解析留存，校验结果由 receipt_gate 记录；旧回执可不带）。"""
    if task_refs is not None:
        receipt["task_refs"] = (
            receipt_gate.parse_refs(task_refs) if receipt_gate is not None
            else list(task_refs))
    if completion is not None:
        receipt["completion"] = completion
    if remaining:
        receipt["remaining"] = list(remaining)
    if kind is not None:
        receipt["kind"] = kind
    # T171：kind=work 的改动类型/证据类型/证据层级（缺省不写 = legacy）。
    for name, value in (("change_type", change_type),
                        ("evidence_type", evidence_type),
                        ("evidence_level", evidence_level)):
        if isinstance(value, str) and value.strip():
            receipt[name] = value.strip()


def _apply_task_protocol(receipt: dict, crew_dir: Path, root: Path) -> None:
    """W2-3：派生后校验；receiptGate.mode=enforce 时硬拒，否则 warn。

    `legacy` 仅派生、不得写入新回执；receipt_id 幂等由 write_receipt 负责，
    这里不做内容去重。错误信息固定给一行可执行修复，不靠 warning 提醒格式。
    """
    if str(receipt.get("evidence_type") or "") == "legacy":
        raise CrewMsgError("evidence_type=legacy 仅用于存量派生，新回执不得标 legacy")
    kind = crew_protocol.receipt_kind(receipt)
    if kind == "review" and not str(receipt.get("phase") or "").strip():
        target, _ = crew_protocol.normalize_task(str(receipt.get("task") or ""))
        reviewer = str(receipt.get("from") or "").strip()
        count = 0
        for data in list_receipts(crew_dir):
            peer_id, _ = crew_protocol.normalize_task(str(data.get("task") or ""))
            if (peer_id == target and crew_protocol.receipt_kind(data) == "review"
                    and str(data.get("status") or "").lower() == "done"
                    and str(data.get("from") or "").strip() == reviewer):
                count += 1
        receipt["phase"] = f"R{count + 1}"
    issues = crew_protocol.compliance_issues(receipt, root=root)
    if not issues:
        return
    message = "回执任务协议校验：" + "；".join(issues)
    fix = _receipt_fix_hint(issues, str(receipt.get("status") or ""))
    mode = "enforce"
    if receipt_gate is not None:
        try:
            mode = str(receipt_gate.load_gate_config(root).get("mode") or "enforce")
        except Exception:  # noqa: BLE001  配置不可读按默认 enforce 处理
            mode = "enforce"
    if mode == "enforce":
        raise CrewMsgError(f"{message}。修复：{fix}")
    print(f"warning: {message}；修复：{fix}（mode=warn，仅告警）", file=sys.stderr)


def _receipt_fix_hint(issues: list[str], status: str = "") -> str:
    """按缺失字段给一行可执行修复示例（优先级：task→completion→reason→evidence）。"""
    joined = " ".join(issues)
    if "task_id" in joined:
        return "--task T123 或 --ticket <工单路径>"
    if "completion" in joined:
        return "--completion complete（或 --completion partial --remaining <项>）"
    if "reason" in joined:
        if str(status or "").strip().lower() == "captain":
            return "--reason need:decision（captain 缺省自动派生）"
        return "--missing <缺什么>（或 --reason dependency:<id>）"
    if "evidence" in joined:
        return "--evidence \"cmd:<命令>\" 或 \"file:<路径>\""
    return "--task T123 --evidence \"cmd:<命令>\""


def validate_receipt(receipt: dict) -> None:
    if not isinstance(receipt, dict):
        raise CrewMsgError("回执必须是 JSON 对象")
    missing = [field for field in RECEIPT_FIELDS if field not in receipt]
    if missing:
        raise CrewMsgError(f"回执缺少字段: {', '.join(missing)}")
    validate_receipt_id(receipt["receipt_id"])
    if receipt["status"] not in STATUSES:
        raise CrewMsgError(f"回执 status 非法: {receipt['status']!r}")


def receipt_size_bytes(receipt: dict) -> int:
    """回执按落盘格式（indent=2 + 末尾换行）计算 UTF-8 字节数（T191）。"""
    text = json.dumps(receipt, ensure_ascii=False, indent=2) + "\n"
    return len(text.encode("utf-8"))


def _receipt_field_bytes(receipt: dict) -> str:
    """超限提示用：列出主要字段（含闸门 gate）的 JSON 字节占用。"""
    parts = []
    for key in ("summary", "findings", "evidence",
                "missing", "remaining", "gate"):
        value = receipt.get(key)
        if value is None:
            continue
        text = value if isinstance(value, str) else json.dumps(
            value, ensure_ascii=False)
        parts.append(f"{key}={len(text.encode('utf-8'))}")
    return " ".join(parts)


def _enforce_receipt_size(receipt: dict) -> None:
    """T191：单条回执 >4096 字节即拒收，给出可执行精简建议。"""
    size = receipt_size_bytes(receipt)
    if size <= RECEIPT_MAX_BYTES:
        return
    raise CrewMsgError(
        f"回执体积 {size} 字节 > 上限 {RECEIPT_MAX_BYTES} 字节（T191），未写入。\n"
        "精简：summary 只写结论/下一步；长文与命令原始输出放报告"
        "文件，evidence 用 report:<path> / commit:<sha> 指针；提交定位只写 "
        "commit（可选 worktree/branch）。\n"
        f"字段占用（字节）：{_receipt_field_bytes(receipt)}")


def atomic_write_json(path: Path, data: dict) -> None:
    crew_util.atomic_write_json(path, data)


def read_receipt(crew_dir: Path, receipt_id: str) -> dict:
    validate_receipt_id(receipt_id)
    path = inbox_dir(crew_dir) / f"{receipt_id}.json"
    if not path.exists():
        raise CrewMsgError(f"回执不存在: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CrewMsgError(f"回执不是合法 JSON: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise CrewMsgError(f"回执不是 JSON 对象: {path}")
    return data


def list_receipts(crew_dir: Path, status: str | None = None) -> list[dict]:
    folder = inbox_dir(crew_dir)
    if not folder.is_dir():
        return []
    receipts: list[dict] = []
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("不是 JSON 对象")
            data.setdefault("receipt_id", path.stem)
        except (OSError, ValueError) as exc:
            data = {"receipt_id": path.stem, "status": "invalid", "error": str(exc)}
        if status and data.get("status") != status:
            continue
        receipts.append(data)
    receipts.sort(key=lambda item: (str(item.get("ts", "")), str(item.get("receipt_id", ""))))
    return receipts


def inbox_receipt_index(crew_dir: Path) -> tuple[dict[str, str], dict[str, str],
                                                 list[str]]:
    """inbox 两键索引（FB-051）：stem 表与内容 id 表分表返回。

    返回 (content_map, stem_map, conflicts)：
    - content_map：{内容 receipt_id → 自身}（canonical 键，--unread 过滤键同源）；
    - stem_map：{文件名 stem → 内容 receipt_id}；
    - conflicts：键碰撞告警（4b①：某文件 stem 恰是另一文件内容 id 且 canonical
      不同——旧单值 dict 后写覆盖先写会标错对象，分表后内容 id 优先解析，
      冲突进 warning 提示）。

    损坏文件按 stem 兜底（与 list_receipts 的退化口径相同）。
    """
    folder = inbox_dir(crew_dir)
    content_map: dict[str, str] = {}
    stem_map: dict[str, str] = {}
    conflicts: list[str] = []
    if not folder.is_dir():
        return content_map, stem_map, conflicts
    for path in sorted(folder.glob("*.json")):
        receipt_id = path.stem
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and str(data.get("receipt_id") or "").strip():
                receipt_id = str(data["receipt_id"]).strip()
        except (OSError, ValueError):
            pass
        if path.stem in content_map and content_map[path.stem] != receipt_id:
            conflicts.append(
                f"键 {path.stem} 同时是内容 id（canonical "
                f"{content_map[path.stem]}）与文件 {path.stem}.json 的 stem"
                f"（内容 {receipt_id}）；按内容 id 优先解析")
        stem_map[path.stem] = receipt_id
        content_map[receipt_id] = receipt_id
    return content_map, stem_map, conflicts


def read_cursor_path(crew_dir: Path) -> Path:
    return Path(crew_dir) / CURSOR_FILENAME


def load_read_cursor(crew_dir: Path) -> tuple[dict[str, str], str | None]:
    """已读游标 → {receipt_id: 标记时间}；缺失/损坏/不可读一律 fail-safe。

    返回 (read_map, warning)。游标只是读取便利、不是真源：损坏或不可读时按
    「全量未读」处理并返回诊断（宁可重复列，不误漏读），不崩、不阻塞 ls。
    保留既有 id 的历史标记时间，供 mark_receipts_read 增量补键（S3）。
    """
    path = read_cursor_path(crew_dir)
    if not path.exists():
        if Path(crew_dir).is_dir() and not os.access(crew_dir, os.W_OK):
            return {}, (
                f"已读游标目录不可写（{crew_dir}）：--unread 退化为全量列出，"
                "可能重复显示已读回执；修复权限后可重新标记"
            )
        return {}, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, f"已读游标损坏或不可读（{path}）：{exc}；--unread 按全量未读处理"
    read = data.get("read") if isinstance(data, dict) else None
    if not isinstance(read, dict):
        return {}, f"已读游标格式非法（{path}）：缺 read 对象；--unread 按全量未读处理"
    return {str(key): str(value) for key, value in read.items()}, None


def mark_receipts_read(crew_dir: Path, receipt_ids: list[str],
                       skip_missing: bool = False) -> dict:
    """把 receipt_id 标记为已读；只写游标，不改回执文件与状态（R1 文件仍为真源）。

    显式 id 中两键（文件名 stem / 内容 receipt_id）都不存在的回执时整体拒绝、
    不标任何一条。`skip_missing=True`（`ls --mark-read --all`）时跳过两键均未
    命中的条目，跳过项计入返回值 skipped，不整体失败（FB-051 后仅理论兜底：
    --all 的 id 来自 list_receipts，正常全部命中）。任一键命中即按 canonical
    （内容 receipt_id）标记，游标键与 `--unread` 过滤键一致，带时间戳前缀
    文件名的回执不再永久未读（FB-051）。游标损坏时按空游标重建并在返回值
    warning 中说明。重写游标时保留既有 id 的历史标记时间，只补新增键（S3）。
    flock 串行化读改写，tmp+rename 原子替换（P2/P3）。
    """
    crew = Path(crew_dir)
    ids = list(dict.fromkeys(receipt_ids))
    for receipt_id in ids:
        validate_receipt_id(receipt_id)
    # FB-051：stem 与内容 receipt_id 任一命中即可标读；游标写 canonical 内容 id。
    # 4b①：content_map 优先解析（stem 碰撞时不标错对象），冲突进 warning。
    content_map, stem_map, conflicts = inbox_receipt_index(crew)

    def _lookup(rid: str) -> str | None:
        if rid in content_map:
            return content_map[rid]
        return stem_map.get(rid)

    missing = [rid for rid in ids if _lookup(rid) is None]
    skipped: list[str] = []
    if missing:
        if not skip_missing:
            raise CrewMsgError("回执不存在，未标记任何回执: " + ", ".join(missing))
        skipped = missing
        missing_set = set(missing)
        ids = [rid for rid in ids if rid not in missing_set]
        if not ids:
            return {
                "marked": [], "already_read": [], "skipped": skipped,
                "cursor": str(read_cursor_path(crew)), "warning": None,
            }
    cursor = read_cursor_path(crew)
    result: dict = {"marked": [], "already_read": [], "skipped": skipped,
                    "cursor": str(cursor),
                    "warning": "；".join(conflicts) if conflicts else None}
    if not ids:
        return result
    canonical = {rid: _lookup(rid) for rid in ids}
    marked_ids = list(dict.fromkeys(canonical.values()))
    crew.mkdir(parents=True, exist_ok=True)
    try:
        with crew_util.file_lock(crew / CURSOR_LOCK_FILENAME):
            current, warning = load_read_cursor(crew)
            if warning:
                # 游标诊断不覆盖键冲突告警（4b①）；两者都非空时拼接。
                result["warning"] = (
                    f"{result['warning']}；{warning}"
                    if result.get("warning") else warning)
            result["marked"] = [rid for rid in marked_ids if rid not in current]
            result["already_read"] = [rid for rid in marked_ids if rid in current]
            if result["marked"]:
                now = utc_now()
                for receipt_id in result["marked"]:
                    current.setdefault(receipt_id, now)
                atomic_write_json(
                    cursor,
                    {
                        "version": CURSOR_VERSION,
                        "read": {rid: current[rid] for rid in sorted(current)},
                    },
                )
    except OSError as exc:
        raise CrewMsgError(
            f"已读游标不可写（{cursor}）：{exc}；本次未标记任何回执"
        ) from exc
    return result


def _route_error(path: Path, errors: list[str]) -> RegistryError:
    return RegistryError(f"注册表不合法（{path}）: " + "；".join(errors))


def validate_registry(data: dict, path: Path | None = None) -> None:
    where = path or Path("registry.json")
    if not isinstance(data, dict):
        raise _route_error(where, ["顶层必须是 JSON 对象"])
    errors: list[str] = []
    extra_top = sorted(set(data) - {"version", "routes"})
    if extra_top:
        errors.append(f"未知顶层字段: {', '.join(extra_top)}")
    if "version" in data and data["version"] != 1:
        errors.append(f"不支持 version={data['version']!r}（期望 1）")
    routes = data.get("routes")
    if not isinstance(routes, dict):
        errors.append("routes 必须是对象")
        routes = {}
    for name, route in routes.items():
        prefix = f'路由 "{name}"'
        if not isinstance(name, str) or not name.strip():
            errors.append("路由名必须是非空字符串")
            continue
        if not isinstance(route, dict):
            errors.append(f"{prefix} 必须是对象")
            continue
        runtime = route.get("runtime")
        if runtime not in ROUTE_KEYS_BY_RUNTIME:
            errors.append(
                f"{prefix} 的 runtime={runtime!r} 不支持"
                f"（可选: {', '.join(ROUTE_KEYS_BY_RUNTIME)}）"
            )
            continue
        allowed = ROUTE_COMMON_KEYS | ROUTE_KEYS_BY_RUNTIME[runtime]
        extra = sorted(set(route) - allowed)
        if extra:
            errors.append(f"{prefix} 含未知字段: {', '.join(extra)}")
        plan = route.get("plan")
        if plan is not None and (not isinstance(plan, str) or not plan.strip()):
            errors.append(f"{prefix} 的 plan 必须是非空字符串")
        if runtime == "codex":
            if not any(
                isinstance(route.get(field), str) and route.get(field, "").strip()
                for field in ("thread", "socket")
            ):
                errors.append(f"{prefix} 至少需要 thread 或 socket")
            for field in ("thread", "socket"):
                if field in route and (
                    not isinstance(route[field], str) or not route[field].strip()
                ):
                    errors.append(f"{prefix} 的 {field} 必须是非空字符串")
        else:
            for field in ROUTE_KEYS_BY_RUNTIME[runtime]:
                value = route.get(field)
                if not isinstance(value, str) or not value.strip():
                    errors.append(f"{prefix} 缺少非空字段 {field}")
        if runtime == "opencode":
            server = route.get("server")
            if isinstance(server, str) and server.strip():
                parsed = urllib.parse.urlsplit(server)
                if parsed.scheme not in ("http", "https") or not parsed.netloc:
                    errors.append(f"{prefix} 的 server 必须是 http(s) URL")
    if errors:
        raise _route_error(where, errors)


def load_registry(crew_dir: Path) -> dict:
    path = registry_path(crew_dir)
    if not path.exists():
        return {"version": 1, "routes": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RegistryError(f"注册表不是合法 JSON: {path}: {exc}") from exc
    validate_registry(data, path)
    return data


def _project_root_from_crew(crew_dir: Path) -> Path:
    """`<git-common-dir>/crew` → 主仓根；`<root>/.crew` → root。"""
    parent = Path(crew_dir).parent
    return parent.parent if parent.name == ".git" else parent


def _helm_target_names(crew_dir: Path) -> set[str]:
    """总舵名集合：配置 `helm.agentName` + dispatch 注册表 role=helm。"""
    names: set[str] = set()
    root = _project_root_from_crew(crew_dir)
    try:
        config = json.loads((root / ".planning" / "orchestration.json")
                            .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        config = {}
    helm = config.get("helm") if isinstance(config, dict) else None
    name = str((helm or {}).get("agentName") or "").strip()
    if name:
        names.add(name)
    try:
        registry = json.loads((Path(crew_dir) / "dispatch-agents.json")
                              .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        registry = {}
    if isinstance(registry, dict):
        for key, info in registry.items():
            if (isinstance(info, dict)
                    and str(info.get("role") or "").strip().lower() == "helm"):
                names.add(str(key))
    return names


def _is_helm_target(crew_dir: Path, to: str) -> bool:
    """收件方是否总舵（P0-1：done 闸门对总舵豁免）。"""
    name = str(to or "").strip()
    return bool(name) and name in _helm_target_names(crew_dir)


def format_message(receipt: dict) -> str:
    lines = [
        f"回执 {receipt['receipt_id']} | {receipt['status']} | "
        f"{receipt['from']}@{receipt['runtime']} | task={receipt['task']}",
        f"summary: {receipt['summary']}",
    ]
    if receipt.get("commit"):
        lines.append(f"commit: {receipt['commit']}")
    if receipt.get("worktree"):
        lines.append(f"worktree: {receipt['worktree']}")
    if receipt.get("branch"):
        lines.append(f"branch: {receipt['branch']}")
    if receipt.get("changed_files"):
        # 旧回执兼容只读
        lines.append("changed_files: " + ", ".join(map(str, receipt["changed_files"])))
    if receipt.get("evidence"):
        lines.append("evidence: " + " | ".join(map(str, receipt["evidence"])))
    if receipt.get("work_slot"):
        lines.append(f"work_slot: {receipt['work_slot']}")
    if receipt.get("findings"):
        lines.append("findings: " + "；".join(map(str, receipt["findings"])))
    if receipt.get("phase"):
        lines.append(f"phase: {receipt['phase']}")
    if receipt.get("decisions_needed"):
        lines.append("decisions_needed: " + "；".join(map(str, receipt["decisions_needed"])))
    if receipt.get("status") == "captain":
        lines.append("status=captain 表示 ⏸ 待 Captain")
    return "\n".join(lines)


def http_post_json(url: str, payload: dict, timeout: float = 10.0) -> tuple[int, bytes]:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status, response.read()


def notify(title: str, body: str) -> bool:
    if os.environ.get("HERDR_ENV") != "1":
        return False
    try:
        proc = subprocess.run(
            ["herdr", "notification", "show", title, "--body", body],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _notify_throttled(crew_dir: Path, target: str, reason: str,
                      title: str, body: str, *,
                      now: float | None = None) -> bool:
    """按 (target, reason) 合并的异常通知：窗口内重复只发一条（T225）。

    只用于需要人处理的异常（审批拦截、inbox 写入失败、判定异常）；预期的
    忙/聚焦/草稿跳过默认不调用。节流状态不可读写时 fail-open（照常通知）。
    """
    ts = time.time() if now is None else now
    key = f"{target}|{reason}"
    path = Path(crew_dir) / NOTIFY_THROTTLE_FILENAME
    try:
        with crew_util.file_lock(path.with_suffix(".lock")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            if not isinstance(data, dict):
                data = {}
            row = data.get(key)
            last = row.get("last_ts") if isinstance(row, dict) else None
            if (isinstance(last, (int, float)) and not isinstance(last, bool)
                    and 0 <= ts - last < NOTIFY_THROTTLE_SECONDS):
                return False
            data[key] = {"last_ts": ts}
            try:
                atomic_write_json(path, data)
            except OSError:
                pass
    except OSError:
        return notify(title, body)
    return notify(title, body)


def _notify_result(receipt: dict, crew_dir: Path, runtime: str, note: str) -> dict:
    path = inbox_dir(crew_dir) / f"{receipt['receipt_id']}.json"
    sent = notify(
        f"回执 {receipt['status']}: {receipt['receipt_id']}",
        f"{receipt['summary']}\n{path}",
    )
    return {
        "target": None,
        "runtime": runtime,
        "delivery": "notification",
        "ok": True,
        "notified": sent,
        "note": note,
    }


def herdr_prompt(name: str, message: str, timeout: float = 10.0) -> tuple[bool, str]:
    """通过 herdr 直接把消息推入目标 agent；返回 (ok, 诊断)。"""
    try:
        proc = subprocess.run(
            ["herdr", "agent", "prompt", name, message],
            text=True,
            capture_output=True,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"{type(exc).__name__}: {exc}"
    if proc.returncode == 0:
        return True, ""
    detail = (proc.stderr or proc.stdout or "").strip()
    error = f"herdr agent prompt 退出码 {proc.returncode}"
    if detail:
        error += f": {detail[:200]}"
    return False, error


def _herdr_target_name(to: str | None) -> str:
    name = str(to or "").strip()
    return name if HERDR_NAME_RE.fullmatch(name) else ""


def pane_focus_state(
    name: str, timeout: float = 10.0
) -> tuple[bool | None, str, bool, str]:
    """目标 agent 的 pane 是否聚焦（T37）；None=无法判定，调用方按 fail-safe 不注入。

    返回 (focused, reason, present, agent_status)：present=False 表示目标不可达——
    不在本机 `herdr agent list`，或 agent list 调用失败/输出不可解析。调用方必须
    区分：不可达 → 投递失败（ok=False，非 0 退出）；可达但 pane 聚焦/状态不可判定
    → fail-safe 不注入（inbox_fallback）。解析链：`herdr agent list` 取 pane_id →
    `herdr pane list` 取该 pane 的 focused；pane list 不可用、pane 缺失或 focused
    字段缺失一律返回 None + 原因。agent_status 归一化为小写，缺省为空串；T225 起
    用作注入硬门（working/blocked/awaiting_approval）。
    """
    if not name:
        return None, "缺目标 agent 名", False, ""
    try:
        proc = subprocess.run(
            ["herdr", "agent", "list"],
            text=True, capture_output=True, check=False, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"herdr agent list 调用失败：{exc}", False, ""
    if proc.returncode != 0:
        return None, f"herdr agent list 退出码 {proc.returncode}", False, ""
    try:
        data = json.loads(proc.stdout)
    except ValueError as exc:
        return None, f"herdr agent list 输出非 JSON：{exc}", False, ""
    result = data.get("result") if isinstance(data, dict) else None
    agents = result.get("agents") if isinstance(result, dict) else None
    if not isinstance(agents, list):
        return None, "herdr agent list 缺 agents", False, ""
    entry = next((agent for agent in agents
                  if isinstance(agent, dict) and agent.get("name") == name), None)
    if entry is None:
        return None, f"目标 {name} 不在本机 herdr agent list", False, ""
    status = str(entry.get("agent_status") or "").strip().lower()
    pane_id = str(entry.get("pane_id") or "").strip()
    if not pane_id:
        return None, f"agent list 缺 {name} 的 pane_id", True, status
    try:
        proc = subprocess.run(
            ["herdr", "pane", "list"],
            text=True, capture_output=True, check=False, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"herdr pane list 调用失败：{exc}", True, status
    if proc.returncode != 0:
        return None, f"herdr pane list 退出码 {proc.returncode}", True, status
    try:
        data = json.loads(proc.stdout)
    except ValueError as exc:
        return None, f"herdr pane list 输出非 JSON：{exc}", True, status
    result = data.get("result") if isinstance(data, dict) else None
    panes = result.get("panes") if isinstance(result, dict) else None
    if not isinstance(panes, list):
        return None, "herdr pane list 缺 panes", True, status
    pane = next((item for item in panes
                 if isinstance(item, dict) and str(item.get("pane_id") or "") == pane_id), None)
    if pane is None:
        return None, f"herdr pane list 未找到 pane {pane_id}", True, status
    focused = pane.get("focused")
    if not isinstance(focused, bool):
        return None, f"pane {pane_id} 缺 focused 字段", True, status
    return focused, "", True, status


def herdr_agent_entry(name: str, timeout: float = 10.0) -> tuple[dict | None, str]:
    """`herdr agent list` 中按名取 agent 条目（审批检测用）。"""
    if not name:
        return None, "缺目标 agent 名"
    try:
        proc = subprocess.run(
            ["herdr", "agent", "list"],
            text=True, capture_output=True, check=False, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"herdr agent list 调用失败：{exc}"
    if proc.returncode != 0:
        return None, f"herdr agent list 退出码 {proc.returncode}"
    try:
        data = json.loads(proc.stdout)
    except ValueError as exc:
        return None, f"herdr agent list 输出非 JSON：{exc}"
    result = data.get("result") if isinstance(data, dict) else None
    agents = result.get("agents") if isinstance(result, dict) else None
    if not isinstance(agents, list):
        return None, "herdr agent list 缺 agents"
    entry = next((agent for agent in agents
                  if isinstance(agent, dict) and agent.get("name") == name), None)
    if entry is None:
        return None, f"目标 {name} 不在本机 herdr agent list"
    return entry, ""


def pending_approval_block(name: str, timeout: float = 10.0) -> tuple[bool, str]:
    """目标是否有未闭合审批；检测失败 fail-soft 返回不可判定（不拦截旧行为）。"""
    if pending_approvals is None:
        return False, "审批检测器不可用"
    entry, reason = herdr_agent_entry(name, timeout=timeout)
    if entry is None:
        return False, reason
    try:
        items = pending_approvals([entry], time.time())
    except Exception as exc:  # noqa: BLE001 - 检测失败不阻断投递
        return False, f"审批检测失败：{type(exc).__name__}: {exc}"
    if not items:
        return False, ""
    first = items[0]
    age_minutes = int(first.get("age_seconds") or 0) // 60
    return True, (
        f"目标有未闭合审批（callId {first.get('call_id') or '?'}，"
        f"tool={first.get('tool') or '?'}，等待 {age_minutes} 分钟）")


# 4b②：unrouted 判定结构化原因码（enum 优先，reason 子串匹配降级兜底）。
UNROUTED_NOT_AGENT_NAME = "not_agent_name"      # 名字形态非法，必非 agent 名
UNROUTED_NOT_IN_LIST = "not_in_list"            # 明确不在本机 herdr agent list
UNROUTED_CODES = (UNROUTED_NOT_AGENT_NAME, UNROUTED_NOT_IN_LIST)


def _resolve_peer_inbox(to: str | None,
                        timeout: float = 10.0) -> tuple[Path | None, str,
                                                        list[str], str]:
    """目标 agent → 收件方 `<git-common-dir>/crew/inbox`（T28）。

    返回 (inbox_dir, reason, agent_names, code)；解析失败时 inbox_dir=None，
    reason 显式告知未落盘；code 为结构化原因码（4b②：unrouted 判定优先用
    code，reason 子串匹配降级兜底）；agent_names 是本机 herdr agent 名单
    （解析中断时为空表），供 unrouted 时提示可用目标。
    """
    name = _herdr_target_name(to)
    if not name:
        return (None, "目标不是 herdr agent 名，无法定位收件方项目", [],
                UNROUTED_NOT_AGENT_NAME)
    try:
        proc = subprocess.run(
            ["herdr", "agent", "list"],
            text=True, capture_output=True, check=False, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"herdr agent list 调用失败：{exc}", [], "list_failed"
    if proc.returncode != 0:
        return None, f"herdr agent list 退出码 {proc.returncode}", [], "list_failed"
    try:
        data = json.loads(proc.stdout)
    except ValueError as exc:
        return None, f"herdr agent list 输出非 JSON：{exc}", [], "list_failed"
    result = data.get("result") if isinstance(data, dict) else None
    agents = result.get("agents") if isinstance(result, dict) else None
    if not isinstance(agents, list):
        agents = []
    names = [str(agent.get("name")) for agent in agents
             if isinstance(agent, dict) and agent.get("name")]
    entry = next((agent for agent in agents
                  if isinstance(agent, dict) and agent.get("name") == name), None)
    if entry is None:
        return (None, f"目标 {name} 不在本机 herdr agent list", names,
                UNROUTED_NOT_IN_LIST)
    cwd = str(entry.get("cwd") or entry.get("foreground_cwd") or "").strip()
    if not cwd or not Path(cwd).is_dir():
        return None, f"目标 {name} 缺可用 cwd", names, "no_cwd"
    inbox, code, detail = peer_inbox(cwd, timeout=timeout)
    if inbox is None:
        if code == "git_failed":
            return None, f"git 调用失败：{detail}", names, "git_failed"
        return None, f"目标 {name} 不是 git 仓库（cwd={cwd}）", names, "not_git"
    return inbox, "", names, "ok"


def mirror_receipt_to_peer_inbox(
    receipt: dict,
    crew_dir: Path,
    *,
    to: str | None,
    timeout: float = 10.0,
) -> dict:
    """把回执副本原子写入收件方 inbox（跨项目）；失败只报不抛，不阻断推送。

    FB-053：skipped 时携带本机 agent 名单（agent_names），供 deliver_receipt
    判定 unrouted 并提示可用目标。
    """
    inbox, reason, agent_names, code = _resolve_peer_inbox(to, timeout=timeout)
    if inbox is None:
        return {"status": "skipped", "path": None, "reason": reason,
                "agent_names": agent_names, "unrouted_code": code}
    try:
        if inbox.resolve() == inbox_dir(crew_dir).resolve():
            return {"status": "same", "path": str(inbox), "reason": None}
    except OSError:
        pass
    path = inbox / f"{receipt['receipt_id']}.json"
    if path.exists():
        return {"status": "dedup", "path": str(path), "reason": None}
    try:
        atomic_write_json(path, receipt)
    except OSError as exc:
        return {"status": "skipped", "path": None,
                "reason": f"收件方 inbox 写入失败：{exc}"}
    return {"status": "written", "path": str(path), "reason": None}


def _delegate_qoder(
    receipt: dict,
    to: str | None,
    *,
    note: str,
    ok: bool = True,
    warning: str = "",
    error: str | None = None,
) -> dict:
    result = {
        "target": to,
        "runtime": "qoder",
        "delivery": "delegate",
        "ok": ok,
        "message": format_message(receipt),
        "note": note,
    }
    if warning:
        result["warning"] = warning
    if error:
        result["error"] = error
    return result


def _inbox_fallback_result(
    receipt: dict,
    crew_dir: Path,
    target: str,
    *,
    focused: bool | None,
    reason: str,
    peer_inbox: dict | None = None,
    notify_reason: str | None = None,
) -> dict:
    """跳过注入：回执落 inbox；默认静默，仅异常情形通知并合并（T225）。

    notify_reason 由硬门/异常路径显式传入（审批拦截、判定异常）；此外 inbox
    副本写入失败也通知。预期的忙/聚焦/草稿兜底不传，只留 note 与审计。
    """
    path = inbox_dir(crew_dir) / f"{receipt['receipt_id']}.json"
    inbox_failed = bool(
        peer_inbox
        and peer_inbox.get("status") == "skipped"
        and "写入失败" in str(peer_inbox.get("reason") or ""))
    reason_key = notify_reason or (
        "inbox_write_failed" if inbox_failed else None)
    sent = False
    if reason_key:
        sent = _notify_throttled(
            crew_dir, target, reason_key,
            f"回执 {receipt['status']}: {receipt['receipt_id']}（未注入）",
            f"{reason}\n{receipt['summary']}\n{path}",
        )
    note = f"{reason}；已跳过 herdr 注入，回执已落 inbox"
    if sent:
        note += "（异常已推送 Herdr 通知）"
    elif reason_key:
        note += "（同类通知窗口内已发过，本条静默）"
    return {
        "target": target,
        "runtime": "qoder",
        "delivery": "inbox_fallback",
        "ok": True,
        "focused": focused,
        "notified": sent,
        "note": note,
    }


def _prompt_box_applies(crew_dir: Path) -> bool:
    """是否走「聚焦且输入区空才注入」：配置开关开（T132 起对所有目标生效）。"""
    return crew_prompt_box.focused_empty_enabled(
        _project_root_from_crew(crew_dir))


def _target_role(crew_dir: Path, name: str) -> str:
    """dispatch 注册表中的目标角色（未注册/不可读返回空串）。"""
    try:
        registry = json.loads((Path(crew_dir) / "dispatch-agents.json")
                              .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    info = registry.get(name) if isinstance(registry, dict) else None
    return str((info or {}).get("role") or "") if isinstance(info, dict) else ""



def _engine_settle(module, result: dict, outcome: str,
                   crew_dir: Path) -> None:
    try:
        module.settle(result, outcome, time.time())
    except Exception as exc:  # noqa: BLE001
        module.audit_error(crew_dir, result.get("event_id") or "", exc,
                           time.time())


def _engine_inbox_reason(decision, action: str, status: str,
                         approval_blocked: bool, approval_reason: str,
                         verdict: dict | None) -> tuple[str, str | None]:
    """引擎不注入时的 reason 与通知归因（保持旧文案口径）。"""
    if status in INJECT_HARD_STATUSES:
        return f"目标状态 {status}（硬门）：只写 inbox，不注入", None
    if approval_blocked:
        return (f"{approval_reason}；按安全矩阵跳过 herdr 注入"
                "（注入可能被审批对话框消费为批准）", "approval")
    if decision is None:
        return "同一回执投递中/退避中，跳过本次注入", None
    if action == "escalate":
        return "回执持续不可注入，已升级（inbox + ack 通知）", "escalate"
    state = str((verdict or {}).get("verdict") or "")
    reason = str((verdict or {}).get("reason") or state)
    if state in ("content", "unknown", "degraded"):
        return f"输入区不可注入（{reason}），按输入区守卫跳过注入", None
    return f"本轮暂不注入（{decision.reason_code}）", None


def _qoder_verdict(target: str, crew_dir: Path, focused: bool | None,
                   status: str, approval_blocked: bool,
                   timeout: float) -> dict | None:
    """按 focus/approval/状态计算输入区 verdict（自 _deliver_qoder_engine 拆出）。"""
    injectable = _prompt_box_applies(crew_dir)
    if focused is None:
        # 聚焦状态不可判定：fail-safe 不注入（仅 inbox）。
        return {"verdict": "unknown",
                "reason": "focus_unknown（fail-safe：聚焦不可判定）"}
    if focused is True and not injectable:
        # P1-1：focusedEmptyInject=false 时聚焦目标保守落 inbox。
        return {"verdict": "unknown",
                "reason": "focused_not_injectable（聚焦未开启空输入注入）"}
    if (not approval_blocked and status not in INJECT_HARD_STATUSES
            and focused is True and injectable):
        try:
            adapter = crew_prompt_adapters.adapter_for(
                target, crew_dir=crew_dir)
            return adapter.get_verdict(target, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - 判定异常按 unknown
            return {"verdict": "unknown",
                    "reason": f"verdict_error:{type(exc).__name__}"}
    return None


def _qoder_inject(receipt: dict, *, target: str, crew_dir: Path,
                  verdict: dict | None, state: dict, timeout: float,
                  result: dict) -> dict:
    """执行 herdr 注入或回退 DELEGATE（自 _deliver_qoder_engine 拆出）。"""
    import crew_wake_crewmsg
    message = format_message(receipt)
    if verdict is not None:
        message = crew_prompt_box.prefixed(message)
    ok, error = herdr_prompt(target, message, timeout=timeout)
    if ok:
        state["injected"] = True
    _engine_settle(crew_wake_crewmsg, result,
                   "delivered" if ok else "unknown", crew_dir)
    if ok:
        return {
            "target": target,
            "runtime": "qoder",
            "delivery": "herdr",
            "ok": True,
            "note": "herdr agent prompt 直推（非交互、无跨会话审批）",
        }
    return _delegate_qoder(
        receipt,
        target,
        ok=False,
        note="herdr prompt 失败，已回退 DELEGATE；inbox 为真源，"
             "请调用方转发 message",
        warning=QODER_APPROVAL_WARNING,
        error=error,
    )


def _crewmsg_recheck(target: str, crew_dir: Path, adapter, verdict,
                     *, focused) -> dict:
    """P0：recheck-clear 时清空一次并回填 clear_ok；硬门不碰。"""
    if not (focused is True and _prompt_box_applies(crew_dir)
            and crew_prompt_adapters.clearable(verdict or {})):
        return verdict
    cleared, _meta = adapter.clear_input(target)
    verdict = {**(verdict or {}), "rechecked": True,
               "clear_ok": bool(cleared)}
    if not cleared:
        crew_prompt_adapters.record_inject_failure(
            crew_dir, target, runtime=adapter.runtime, reason="clear-failed")
    return verdict


def _crewmsg_inject(receipt: dict, *, target: str, crew_dir: Path, adapter,
                    verdict, state: dict, timeout: float, result: dict) -> dict:
    """执行引擎已判定的注入，并按真实结果记 fail-loud/清零。"""
    injected = _qoder_inject(
        receipt, target=target, crew_dir=crew_dir, verdict=verdict,
        state=state, timeout=timeout, result=result)
    if injected.get("ok"):
        crew_prompt_adapters.record_inject_success(crew_dir, target)
    else:
        crew_prompt_adapters.record_inject_failure(
            crew_dir, target, runtime=adapter.runtime, reason="inject-failed")
    return injected


def _deliver_qoder_engine(
    receipt: dict,
    *,
    target: str,
    crew_dir: Path,
    focused: bool | None,
    agent_status: str,
    peer_inbox: dict | None,
    timeout: float,
    state: dict,
) -> dict:
    """T233 M3b：crew-msg 注入判定整体交给引擎（唯一路径）。"""
    import crew_wake_crewmsg
    rid = str(receipt.get("receipt_id") or receipt.get("id") or "")
    status = str(agent_status or "").strip().lower()
    if status in INJECT_HARD_STATUSES:
        crew_prompt_box.audit(
            crew_dir, target,
            {"verdict": "unknown", "reason": f"hard_status_{status}"},
            "skip", {"entry": "crew-msg",
                     "role": _target_role(crew_dir, target),
                     "agent_status": status})
        approval_blocked, approval_reason = False, ""
    else:
        approval_blocked, approval_reason = pending_approval_block(
            target, timeout=timeout)
    verdict = _qoder_verdict(target, crew_dir, focused, status,
                             approval_blocked, timeout)
    adapter = crew_prompt_adapters.adapter_for(target, crew_dir=crew_dir)
    audit_extra = {"entry": "crew-msg", "role": _target_role(crew_dir, target)}

    def run(value, *, rechecked: bool = False):
        return crew_wake_crewmsg.process(
            crew_dir, target=target, receipt_id=rid, status=status,
            receipt_status=str(receipt.get("status") or "") or None,
            approval_open=approval_blocked, verdict=value, focused=focused,
            now=time.time(), rechecked=rechecked)

    result = run(verdict)
    if result["action"] == "recheck-clear":
        verdict = _crewmsg_recheck(
            target, crew_dir, adapter, verdict, focused=focused)
        result = run(verdict, rechecked=True)
    action = result["action"]
    decision = result.get("decision")
    if verdict is not None:
        crew_prompt_box.audit(
            crew_dir, target, verdict,
            "inject" if action in ("inject", "force-inject") else "skip",
            audit_extra)
    if action == "escalate":
        crew_prompt_adapters.record_inject_failure(
            crew_dir, target, runtime=adapter.runtime,
            reason="engine-escalate", force_escalate=True)
    if action in ("inject", "force-inject"):
        return _crewmsg_inject(
            receipt, target=target, crew_dir=crew_dir, adapter=adapter,
            verdict=verdict, state=state, timeout=timeout, result=result)
    if decision is None and result.get("reason_code") == "already-delivered":
        return {
            "target": target,
            "runtime": "qoder",
            "delivery": "herdr",
            "ok": True,
            "note": "同一回执已注入（幂等跳过）",
        }
    _engine_settle(crew_wake_crewmsg, result, "not_delivered", crew_dir)
    reason, notify_reason = _engine_inbox_reason(
        decision, action, status, approval_blocked, approval_reason, verdict)
    return _inbox_fallback_result(
        receipt, crew_dir, target, focused=focused, reason=reason,
        peer_inbox=peer_inbox, notify_reason=notify_reason)


def deliver_qoder(
    receipt: dict,
    *,
    to: str | None,
    via: str,
    crew_dir: Path,
    timeout: float = 10.0,
    peer_inbox: dict | None = None,
) -> dict:
    if via == "sendmessage":
        return _delegate_qoder(
            receipt,
            to,
            note="--via sendmessage：由调用方 Agent 用 SendMessage 转发 message",
            warning=QODER_APPROVAL_WARNING,
        )
    target = _herdr_target_name(to)
    if not target:
        if via == "herdr":
            return _delegate_qoder(
                receipt,
                to,
                ok=False,
                note="已回退 DELEGATE；请调用方 Agent 用 SendMessage 转发 message",
                warning=QODER_APPROVAL_WARNING,
                error="无可用 herdr 名，无法执行 --via herdr",
            )
        return _delegate_qoder(
            receipt,
            to,
            note="无可用 herdr 名，回退 DELEGATE（兼容行为）",
            warning=QODER_APPROVAL_WARNING,
        )
    focused, focus_reason, present, agent_status = pane_focus_state(
        target, timeout=timeout)
    if not present:
        return _delegate_qoder(
            receipt,
            target,
            ok=False,
            note=(
                "目标不可达：未执行 herdr 注入；回执已落发送方 inbox（R1），"
                "请核对目标名/在线状态后重推，或用 SendMessage 转发 message"
            ),
            warning=QODER_APPROVAL_WARNING,
            error=f"目标不可达：{focus_reason}",
        )
    # T233 M3b：crew-msg 引擎恒为唯一决策路径；异常只审计+告警，
    # 不注入、不回退旧投递路径。
    engine_state: dict = {}
    try:
        return _deliver_qoder_engine(
            receipt, target=target, crew_dir=crew_dir, focused=focused,
            agent_status=agent_status, peer_inbox=peer_inbox,
            timeout=timeout, state=engine_state)
    except Exception as exc:  # noqa: BLE001 - 审计+告警，不回退
        if engine_state.get("injected"):
            return {
                "target": target,
                "runtime": "qoder",
                "delivery": "herdr",
                "ok": True,
                "note": "引擎已注入（异常发生前已送达，不回退）",
            }
        rid = str(receipt.get("receipt_id") or receipt.get("id") or "")
        try:
            import crew_wake_crewmsg
            crew_wake_crewmsg.audit_error(
                crew_dir, f"receipt:{rid}", exc, time.time())
            _notify_throttled(
                crew_dir, target, "engine_error",
                f"crew-msg 引擎异常：{rid}",
                f"{type(exc).__name__}: {exc}\n本轮未注入，不回退旧路径")
        except Exception:  # noqa: BLE001
            pass
        return _inbox_fallback_result(
            receipt, crew_dir, target, focused=focused,
            reason=f"引擎异常（{type(exc).__name__}）：本轮未注入",
            peer_inbox=peer_inbox)


def _unrouted_reason(peer_inbox: dict) -> str | None:
    """FB-053：明确「目标不存在」时返回原因；环境问题返回 None（不误伤）。

    4b②：优先用结构化原因码（UNROUTED_CODES），reason 子串匹配降级兜底
    （兼容无 code 的旧调用方）。agent list 调用失败、缺 cwd 等环境原因无法
    断言名单，维持 notification 兜底。
    """
    if peer_inbox.get("status") != "skipped":
        return None
    if peer_inbox.get("unrouted_code") in UNROUTED_CODES:
        return str(peer_inbox.get("reason") or "")
    reason = str(peer_inbox.get("reason") or "")
    if "不在本机 herdr agent list" in reason or "不是 herdr agent 名" in reason:
        return reason
    return None


def _resolve_delivery_runtime(
    route: dict | None,
    to: str,
    peer_inbox: dict,
    target_runtime: str | None,
) -> str:
    # FB-039 + 2.2.32/T76/B1：auto + 同项目 herdr 目标默认直推，叫醒已结束回合的
    # 收件方。status=="same" 本身已逐步验证「to 是合法 herdr agent 名 → 在本机
    # agent list → 目标 crew inbox 与发送方同一目录」（_resolve_peer_inbox），
    # 故发送方 runtime 不再限制——claude 发送方同项目回执同样注入，消灭
    # 「送达不唤醒」notification 大分支（CASE 实测 173+/202 条）；聚焦/审批/
    # 不可达守卫由 deliver_qoder 承担（herdr agent prompt 是运行时无关通道）。
    auto_same_project = (
        route is None
        and peer_inbox.get("status") == "same"
    )
    if target_runtime in (None, "auto"):
        if route:
            return route["runtime"]
        if auto_same_project:
            return "inject"  # B1：同项目直连注入链（运行时无关）
        return "herdr"
    runtime = target_runtime
    if route is not None and route["runtime"] != runtime:
        raise RegistryError(
            f'目标 "{to}" 在注册表中的 runtime={route["runtime"]}，'
            f"与 --target-runtime={runtime} 冲突"
        )
    return runtime


def _deliver_herdr(
    receipt: dict,
    crew_dir: Path,
    to: str,
    peer_inbox: dict,
    target_runtime: str | None,
) -> dict:
    # FB-053：目标与已知 agent 名/registry 路由都不匹配 → 明确拒绝，
    # 不再静默「通知成功」（done/idle 之外的不可达才走这里）。
    unrouted = _unrouted_reason(peer_inbox)
    if unrouted:
        available = [str(name) for name in (peer_inbox.get("agent_names") or [])]
        hint = (
            f"可用目标: {', '.join(available[:8])}"
            + (" 等" if len(available) > 8 else "")
        ) if available else "本机 agent list 为空或不可用"
        return {
            "target": to,
            "runtime": "herdr",
            "delivery": "unrouted",
            "ok": False,
            "unrouted_code": peer_inbox.get("unrouted_code") or "unmatched",
            "error": f"目标 {to} 无法路由（{unrouted}）；{hint}",
        }
    if target_runtime == "herdr":
        note = "Herdr 目标（显式 --target-runtime herdr）：只写文件 + 通知"
    elif peer_inbox.get("status") in ("written", "dedup"):
        note = "跨项目目标：未注入，只写文件 + Herdr 通知"
    else:
        note = (
            f"未注入（{peer_inbox.get('reason') or '无法确认同项目'}）："
            "只写文件 + Herdr 通知"
        )
    result = _notify_result(receipt, crew_dir, "herdr", note)
    result["target"] = to
    return result


def _deliver_opencode(
    route: dict,
    receipt: dict,
    to: str,
    timeout: float,
) -> dict:
    server = route["server"].rstrip("/")
    url = (
        f"{server}/api/session/"
        f"{urllib.parse.quote(route['session'], safe='')}/prompt"
    )
    payload = {
        "parts": [{"type": "text", "text": format_message(receipt)}],
        "delivery": "queue",
    }
    try:
        status_code, body = http_post_json(url, payload, timeout=timeout)
    except urllib.error.HTTPError as exc:
        return {
            "target": to,
            "runtime": "opencode",
            "delivery": "http",
            "ok": False,
            "http_status": exc.code,
            "url": url,
            "error": f"HTTP {exc.code}: {exc.reason}",
        }
    except Exception as exc:  # noqa: BLE001 - 推送失败是数据，不是崩溃
        return {
            "target": to,
            "runtime": "opencode",
            "delivery": "http",
            "ok": False,
            "url": url,
            "error": f"{type(exc).__name__}: {exc}",
        }
    ok = 200 <= status_code < 300
    return {
        "target": to,
        "runtime": "opencode",
        "delivery": "http",
        "ok": ok,
        "http_status": status_code,
        "url": url,
        "error": None if ok else f"HTTP {status_code}: {body[:200]!r}",
    }


def _done_inject_gate(
    receipt: dict,
    crew_dir: Path,
    to: str,
    runtime: str,
    via: str,
    target_runtime: str | None,
) -> dict | None:
    # 2.2.34/工单10：回执即报告——status=done 默认不向目标 pane 注入（任务完成不应
    # 打断对方对话），只落 inbox + Herdr 通知（delivery=notification）。闸门只拦
    # pane 注入链（同项目直推 inject / qoder 直推），opencode 队列、跨产品与占位通道
    # 语义不变。显式 --via herdr / --via sendmessage 或显式 --target-runtime 保留
    # 原有投递行为；blocked/captain 维持注入，不静默重要事项。
    if (receipt.get("status") == "done" and via == "auto"
            and target_runtime in (None, "auto")
            and runtime in ("inject", "qoder")):
        if _is_helm_target(crew_dir, to):
            # P0-1：收件方是总舵时豁免 done 闸门，恢复 T76 同项目直推；
            # 聚焦守卫（T37）与审批安全矩阵在 deliver_qoder 原样保留。
            return None
        result = _notify_result(
            receipt, crew_dir, runtime,
            "status=done 默认不注入（回执即报告）：只落 inbox + Herdr 通知；"
            "需注入用 --via herdr")
        result["target"] = to
        return result
    return None


def deliver_receipt(
    receipt: dict,
    crew_dir: Path,
    *,
    to: str | None = None,
    target_runtime: str | None = None,
    via: str = "auto",
    timeout: float = 10.0,
    gate_root: Path | None = None,
) -> dict:
    validate_receipt(receipt)
    if via not in VIA_MODES:
        raise CrewMsgError(f"未知 via: {via!r}（可选: {', '.join(VIA_MODES)}）")
    registry = load_registry(crew_dir)
    routes = registry.get("routes", {})
    if not to:
        return {"target": None, "runtime": None, "delivery": "none", "ok": True}

    # R1 跨项目真源：回执副本先落收件方 inbox（失败不阻断推送，但必须显式告知）。
    peer_inbox = mirror_receipt_to_peer_inbox(
        receipt, crew_dir, to=to, timeout=timeout)

    def finish(result: dict) -> dict:
        result["peer_inbox"] = peer_inbox
        return result

    route = routes.get(to)
    runtime = _resolve_delivery_runtime(route, to, peer_inbox, target_runtime)

    gated = _done_inject_gate(receipt, crew_dir, to, runtime, via, target_runtime)
    if gated is not None:
        return finish(gated)

    if runtime == "inject":
        # B1：同项目回执到达即注入。显式跳过下方跨产品 runtime 检查（仅同项目
        # 目标；显式 --target-runtime 的跨产品/跨项目请求仍走 notification，安全
        # 矩阵不放松）。runtime 字段改写为 same-project + delivery_runtime 标注注入
        # 通道（S7），避免「runtime=qoder 通道注入 claude 工位」在 agent-log 误读。
        result = deliver_qoder(
            receipt, to=to, via=via, crew_dir=crew_dir, timeout=timeout,
            peer_inbox=peer_inbox)
        result["runtime"] = "same-project"
        result["delivery_runtime"] = "herdr-prompt"
        return finish(result)

    if runtime == "herdr":
        return finish(_deliver_herdr(
            receipt, crew_dir, to, peer_inbox, target_runtime))

    if runtime != receipt.get("runtime"):
        result = _notify_result(
            receipt,
            crew_dir,
            runtime,
            f"跨产品（{receipt.get('runtime')}→{runtime}）：只写文件 + 通知",
        )
        result["target"] = to
        return finish(result)

    if runtime == "qoder":
        return finish(deliver_qoder(
            receipt, to=to, via=via, crew_dir=crew_dir, timeout=timeout,
            peer_inbox=peer_inbox))

    if route is None:
        raise RegistryError(f'目标 "{to}" 缺少 {runtime} 路由（registry.json）')

    if runtime == "opencode":
        return finish(_deliver_opencode(route, receipt, to, timeout))

    return finish({
        "target": to,
        "runtime": runtime,
        "delivery": "placeholder",
        "ok": True,
        "note": f"{runtime} 本期只留路由与接口占位，未真实投递（回执已落文件）",
    })


def record_delivery(crew_dir: Path, receipt_id: str, delivery: str,
                    notified: bool | None = None) -> tuple[bool, str]:
    """把投递通道写回本地回执副本供事后审计（T37）；失败不阻断推送。

    P2：通知通道附带 `delivery_notified`（横幅是否真实发出），事后可核验。
    """
    path = inbox_dir(crew_dir) / f"{receipt_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, f"回执不可读：{exc}"
    if not isinstance(data, dict):
        return False, "回执不是 JSON 对象"
    data["delivery"] = delivery
    if notified is not None:
        data["delivery_notified"] = bool(notified)
    # T191：审计字段不得把回执推过上限；超限则不写回，回执本体仍有效。
    if receipt_size_bytes(data) > RECEIPT_MAX_BYTES:
        return False, (
            f"附加投递审计字段后超过 {RECEIPT_MAX_BYTES} 字节上限，"
            "未写回 delivery（回执本体仍有效）")
    try:
        atomic_write_json(path, data)
    except OSError as exc:
        return False, f"回执写入失败：{exc}"
    return True, ""


def audit_delivery(result: dict, via: str) -> str:
    """投递结果 → 审计通道：显式 sendmessage 的 delegate 记为 sendmessage-delegate。"""
    delivery = str(result.get("delivery") or "none")
    if delivery == "delegate" and via == "sendmessage":
        return "sendmessage-delegate"
    return delivery


def write_receipt(
    crew_dir: Path,
    receipt: dict,
    *,
    push: bool = True,
    to: str | None = None,
    target_runtime: str | None = None,
    via: str = "auto",
    timeout: float = 10.0,
    gate_root: Path | None = None,
) -> dict:
    validate_receipt(receipt)
    path = inbox_dir(crew_dir) / f"{receipt['receipt_id']}.json"
    if path.exists():
        return {
            "receipt_id": receipt["receipt_id"],
            "path": str(path),
            "duplicate": True,
            "push": None,
            "delivery_record": None,
        }
    # T191：先按最终落盘字节判上限（闸门字段附加后再复核一次），超限不落文件。
    _enforce_receipt_size(receipt)
    # W3：闸门只观测——附 gate 字段 + 写 gate.log；任何异常都不得改变 rc/拒绝写入
    if receipt_gate is not None:
        try:
            receipt_gate.attach_gate(
                receipt, crew_dir=crew_dir, gate_root=gate_root, to=to)
        except Exception:  # noqa: BLE001  fail-open：观测失败不影响回执成立
            pass
        _enforce_receipt_size(receipt)
    atomic_write_json(path, receipt)
    result = None
    delivery_record = None
    if push and to:
        result = deliver_receipt(
            receipt,
            crew_dir,
            to=to,
            target_runtime=target_runtime,
            via=via,
            timeout=timeout,
        )
        recorded, record_error = record_delivery(
            crew_dir, receipt["receipt_id"], audit_delivery(result, via),
            result.get("notified"))
        delivery_record = {"ok": recorded, "error": record_error or None}
    return {
        "receipt_id": receipt["receipt_id"],
        "path": str(path),
        "duplicate": False,
        "push": result,
        "delivery_record": delivery_record,
    }


def _print_push(result: dict) -> None:
    line = (
        f"推送：{result.get('delivery')} runtime={result.get('runtime') or '-'} "
        f"ok={'true' if result.get('ok') else 'false'}"
    )
    if "notified" in result:
        line += f" notified={'true' if result['notified'] else 'false'}"
    if result.get("http_status") is not None:
        line += f" http={result['http_status']}"
    if result.get("error"):
        line += f" error={result['error']}"
    print(line)
    peer = result.get("peer_inbox") or {}
    if peer:
        if peer.get("status") in ("written", "dedup"):
            print(f"收件方 inbox：{peer['status']} {peer.get('path')}")
        elif peer.get("status") == "same":
            print("收件方 inbox：同一项目（本地回执即收件方真源）")
        else:
            print(f"未落收件方 inbox：{peer.get('reason') or '原因未知'}")
    if result.get("warning"):
        print(f"warning: {result['warning']}")
    if result.get("note"):
        print(f"说明：{result['note']}")
    if result.get("delivery") == "delegate":
        print("DELEGATE（由调用方 Agent 用 SendMessage 发送以下内容）：")
        print(result.get("message", ""))


def _load_ticket(value: str) -> dict:
    """T176 B2：读取工单 JSON（files/changed_files/改动文件）。"""
    path = Path(value).expanduser()
    if not path.is_file():
        raise CrewMsgError(f"工单不存在：{path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CrewMsgError(f"工单不可读：{path}（{exc}）") from exc
    if not isinstance(data, dict):
        raise CrewMsgError(f"工单不是 JSON 对象：{path}")
    return data


def _ticket_fields(value: str | None) -> tuple[str, list[str]]:
    """从工单派生 (task, files)；无 --ticket 返回空。"""
    if not value:
        return "", []
    data = _load_ticket(value)
    task = str(data.get("task") or data.get("id") or Path(value).stem).strip()
    files: list[str] = []
    for key in ("files", "changed_files", "改动文件"):
        items = data.get(key)
        if isinstance(items, list):
            files = [str(item) for item in items
                     if isinstance(item, str) and item.strip()]
            break
    return task, files


def _cmd_write(args, crew_dir: Path) -> int:
    ticket_task, ticket_files = _ticket_fields(getattr(args, "ticket", None))
    task = args.task or ticket_task
    summary = args.summary or ("<待填写>" if getattr(args, "ticket", None) else "")
    if not task:
        raise CrewMsgError("缺少 --task（或 --ticket 内 task）")
    if not summary:
        raise CrewMsgError("缺少 --summary")
    _ = ticket_files  # T242：回执不再写 changed_files；--ticket 只补 task
    evidence = validate_evidence_refs(list(args.evidence), Path.cwd(), crew_dir)
    receipt = build_receipt(
        from_=args.from_,
        runtime=args.runtime,
        task=task,
        status=args.status,
        summary=summary,
        commit=args.commit,
        worktree=getattr(args, "worktree", "") or "",
        branch=getattr(args, "branch", "") or "",
        evidence=evidence,
        work_slot=args.work_slot,
        findings=args.finding,
        receipt_id=args.receipt_id,
        handoff_read_bytes=args.handoff_read_bytes,
        to=args.to or "",
        decisions_needed=args.decisions_needed,
        phase=args.phase or "",
        missing=args.missing,
        task_refs=args.ref,
        completion=args.completion,
        remaining=args.remaining,
        kind=args.kind,
        review_commit=getattr(args, "review_commit", ""),
        change_type=getattr(args, "change_type", ""),
        evidence_type=getattr(args, "evidence_type", ""),
        evidence_level=getattr(args, "evidence_level", ""),
    )
    # 默认合规：显式参数优先，缺省字段按工单/角色/证据自动派生（不静默编造）。
    crew_protocol.derive_receipt_fields(
        receipt, ticket=getattr(args, "ticket", "") or "",
        role=str(getattr(args, "from_", "") or ""))
    # P1-1：receipt_id 幂等先于 enforce 闸门——存量回执重试直接短路 duplicate，
    # 不得被新规则回溯拒收（write_receipt 对已存在 id 原样返回）。
    existing = inbox_dir(crew_dir) / f"{receipt['receipt_id']}.json"
    if not existing.exists():
        _apply_task_protocol(receipt, crew_dir, _project_root_from_crew(crew_dir))
    try:
        result = write_receipt(
            crew_dir,
            receipt,
            push=not args.no_push,
            to=args.to,
            target_runtime=args.target_runtime,
            via=args.via,
            timeout=args.timeout,
        )
    except RegistryError as exc:
        print(f"error: 回执已写入但推送路由无效：{exc}", file=sys.stderr)
        return EXIT_ERROR

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"回执 {result['receipt_id']} -> {result['path']}")
        if result["duplicate"]:
            print("已存在同 id 回执：未重写、未重复推送")
        push_result = result.get("push")
        if push_result:
            _print_push(push_result)
        elif not args.no_push and not args.to:
            print("未指定 --to：只落文件，不推送")
        record = result.get("delivery_record")
        if record and not record.get("ok"):
            print(f"warning: 回执未记录投递通道：{record.get('error')}", file=sys.stderr)

    push_result = result.get("push")
    if push_result and not push_result.get("ok"):
        print(f"error: 推送失败（回执仍成立）: {push_result.get('error')}", file=sys.stderr)
        return EXIT_PUSH_FAILED
    return EXIT_OK


def _compliance_sample(crew_dir: Path, *, days: float | None,
                       last: int) -> list[dict]:
    """2.2.96 后新回执（按 protocolStart），默认最近 `last` 张。"""
    receipts = [
        data for data in list_receipts(crew_dir)
        if str(data.get("kind") or "") != "notification"
        and str(data.get("status") or "") != "invalid"
    ]
    start_ts = crew_protocol.parse_ts(crew_protocol.protocol_start(crew_dir))
    if start_ts is not None:
        receipts = [data for data in receipts
                    if (crew_protocol.parse_ts(data.get("ts")) or 0) >= start_ts]
    if days:
        cutoff = time.time() - days * 86400
        receipts = [data for data in receipts
                    if (crew_protocol.parse_ts(data.get("ts")) or 0) >= cutoff]
    receipts.sort(key=lambda data: (str(data.get("ts") or ""),
                                    str(data.get("receipt_id") or "")))
    if last and last > 0:
        receipts = receipts[-last:]
    return receipts


def _protocol_metrics(crew_dir: Path) -> dict:
    """协议运行指标：guard 写 done / 同周期重复完成 / 无证据 done。"""
    try:
        events = crew_protocol.read_events(crew_dir)
    except Exception:  # noqa: BLE001  事件日志损坏不影响合规报告
        events = []
    guard_done: list[str] = []
    duplicate_done: list[str] = []
    done_without_evidence: list[str] = []
    cycles: dict[str, int] = {}
    for event in events:
        if str(event.get("kind") or "") != "task":
            continue
        action = str(event.get("action") or "")
        ident = crew_protocol.normalize_task(str(event.get("id") or ""))[0]
        if action == "done":
            cycles[ident] = cycles.get(ident, 0) + 1
            if cycles[ident] > 1:
                duplicate_done.append(ident)
            if str(event.get("source") or "") == "guard":
                guard_done.append(ident)
            if not str(event.get("evidence") or "").strip():
                done_without_evidence.append(ident)
        elif action in ("cancelled", "blocked"):
            cycles[ident] = 0
    return {
        "guardDone": sorted(set(guard_done)),
        "duplicateDone": sorted(set(duplicate_done)),
        "doneWithoutEvidence": sorted(set(done_without_evidence)),
    }


def _compliance_report(receipts: list[dict]) -> dict:
    rows = []
    kind_stats: dict[str, dict[str, int]] = {}
    issue_counts: dict[str, int] = {}
    for data in receipts:
        probe = dict(data)
        crew_protocol.derive_receipt_fields(
            probe, role=str(probe.get("from") or ""))
        kind = crew_protocol.receipt_kind(probe)
        issues = crew_protocol.compliance_issues(data)
        stats = kind_stats.setdefault(kind, {"ok": 0, "total": 0})
        stats["total"] += 1
        if not issues:
            stats["ok"] += 1
        for issue in issues:
            issue_counts[issue] = issue_counts.get(issue, 0) + 1
        rows.append({
            "receipt_id": str(data.get("receipt_id") or ""),
            "task": str(data.get("task") or ""),
            "kind": kind,
            "ok": not issues,
            "issues": issues,
        })
    total = len(rows)
    compliant = sum(1 for row in rows if row["ok"])
    rate = (compliant / total) if total else 0.0
    return {
        "total": total,
        "compliant": compliant,
        "rate": rate,
        "kinds": kind_stats,
        "issues": dict(sorted(issue_counts.items(),
                              key=lambda item: (-item[1], item[0]))),
        "rows": rows,
    }


def _cmd_compliance(args, crew_dir: Path) -> int:
    """合规报告：最近新回执字段合规率；--gate 达标返回 0，否则 1。"""
    receipts = _compliance_sample(crew_dir, days=args.days, last=args.last)
    report = _compliance_report(receipts)
    metrics = _protocol_metrics(crew_dir)
    total = report["total"]
    rate = report["rate"]
    approved = total > 0 and rate >= 0.95
    if args.json:
        payload = dict(report)
        payload["gate"] = {"threshold": 0.95, "ok": approved}
        payload["metrics"] = metrics
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"回执合规报告：最近 {total} 张（2.2.96 后新回执）")
        print(f"合规率 {rate:.1%}（{report['compliant']}/{total}）"
              f"｜门限 95%：{'达标' if approved else '未达标'}")
        kinds = "、".join(
            f"{kind} {stats['ok']}/{stats['total']}"
            for kind, stats in sorted(report["kinds"].items()))
        if kinds:
            print(f"按 kind：{kinds}")
        if report["issues"]:
            top = "；".join(f"{issue} ×{count}"
                            for issue, count in list(report["issues"].items())[:5])
            print(f"top 缺失：{top}")
            print("修复示例：--evidence-type unit 或 evidence:unit:<path>；"
                  "--completion complete；--task T123")
        if approved:
            print("下一步：合规率已达标，可显式设置 "
                  "receiptGate.mode=enforce（.planning/orchestration.json）")
        else:
            print("下一步：先按上述修复示例补齐写入；达标后再显式开启 "
                  "receiptGate.mode=enforce")
        print("协议指标："
              f"guard 写 done {len(metrics['guardDone'])}；"
              f"同周期重复完成 {len(metrics['duplicateDone'])}；"
              f"无证据 done {len(metrics['doneWithoutEvidence'])}")
        for label, key in (("guard 写 done", "guardDone"),
                           ("同周期重复完成", "duplicateDone"),
                           ("无证据 done", "doneWithoutEvidence")):
            if metrics[key]:
                print(f"  - {label}：{', '.join(metrics[key])}")
    if args.gate:
        return EXIT_OK if approved else EXIT_ERROR
    return EXIT_OK


def _ls_mark_read(args, crew_dir: Path, warnings: list[str]) -> dict:
    """执行 `ls --mark-read` 的 id 解析与标读；跳过/游标告警并入 warnings。"""
    if args.all and args.receipt_ids:
        raise CrewMsgError("--mark-read 的 --all 与显式 receipt_id 不能同时使用")
    skip_missing = False
    if args.all:
        ids = [item["receipt_id"]
               for item in list_receipts(crew_dir, status=args.status)]
        skip_missing = True
    elif args.receipt_ids:
        ids = list(args.receipt_ids)
    else:
        raise CrewMsgError(
            "ls --mark-read 需要 receipt_id 或 --all"
            "（例：ls --mark-read r-1 / ls --mark-read --all）"
        )
    mark_result = mark_receipts_read(crew_dir, ids, skip_missing=skip_missing)
    if mark_result["skipped"]:
        preview = ", ".join(mark_result["skipped"][:3])
        more = " 等" if len(mark_result["skipped"]) > 3 else ""
        warnings.append(
            f"ls --mark-read --all 跳过 {len(mark_result['skipped'])} 条"
            f"文件名与 receipt_id 均未命中的回执（{preview}{more}）："
            "未标记（inbox 文件仍是真源）"
        )
    if mark_result["warning"]:
        warnings.append(mark_result["warning"])
    return mark_result


def _ls_scope(crew_dir: Path) -> tuple[str, str]:
    """本工位身份 (agent, pane)：优先运行身份解析，失败回落 env claim。"""
    pane = str(os.environ.get("HERDR_PANE_ID", "")).strip()
    agent = ""
    if pane:
        try:
            result = crew_identity.resolve_identity(_project_root_from_crew(crew_dir))
            if result.ok and result.identity is not None:
                agent = result.identity.agent
        except Exception:  # noqa: BLE001 - 身份解析失败按未解析处理
            agent = ""
    if not agent:
        agent = str(os.environ.get("CREW_AGENT_NAME", "")).strip()
    return agent, pane


def _receipt_ts_value(receipt: dict) -> float | None:
    try:
        return datetime.fromisoformat(
            str(receipt.get("ts") or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _ls_since_cutoff(value: str | None) -> float | None:
    if value is None:
        return time.time() - LS_DEFAULT_SINCE_SECONDS
    text = value.strip()
    match = re.fullmatch(r"(\d+)([smhd])", text)
    if match:
        amount = int(match.group(1))
        unit = {"s": 1, "m": 60, "h": 3600, "d": 86400}[match.group(2)]
        return time.time() - amount * unit
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError as exc:
        raise CrewMsgError(f"--since 只收 24h/7d/30m 或 ISO 时间：{value}") from exc


def _receipt_relevant(receipt: dict, agent: str, pane: str,
                      crew_dir: Path) -> bool:
    """本工位相关＝发给我的（to）或路由到我 pane 的（work_slot），不含自己发出的回执。

    T199：`to=helm/firstmate` 泛化名经 `crew_identity.resolve_recipient_names`
    解析为当前实例，与 guard 归属同源。
    """
    to = str(receipt.get("to") or "").strip()
    if to:
        if to == agent:
            return True
        return agent in crew_identity.resolve_recipient_names(
            _project_root_from_crew(crew_dir), to)
    work_slot = str(receipt.get("work_slot") or "").strip()
    return bool(work_slot and pane and work_slot == pane)


LS_FIELD_CLIPS = {
    "receipt_id": 64,
    "ts": 32,
    "status": 16,
    "from": 64,
    "task": 120,
}


def _short_receipt(receipt: dict) -> dict:
    """短回执字段；所有字段限宽，畸形超长 task/receipt_id 不会撑爆输出。"""
    data = {
        key: _clip_text(str(receipt.get(key) or ""), limit)
        for key, limit in LS_FIELD_CLIPS.items()
    }
    data["summary"] = _clip_text(str(receipt.get("summary") or ""), LS_SUMMARY_CLIP)
    return data


def _emit_json(payload: dict, max_bytes: int, pointer: str = "",
               next_pointer: bool = False) -> None:
    """JSON 输出也按字节封顶：超限从尾部丢回执并置 truncated + 原文指针（T187 P1-1）。"""
    def _mark_truncated() -> None:
        payload["truncated"] = True
        next_offset = payload.get("next_offset") if next_pointer else None
        if next_offset is not None:
            payload["pointer"] = f"下一页 --offset {next_offset}"
        elif pointer:
            payload["pointer"] = pointer

    if payload.get("truncated"):
        _mark_truncated()
    while True:
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        if len(text.encode("utf-8")) <= max_bytes:
            break
        kept = payload.get("receipts")
        if not isinstance(kept, list) or not kept:
            break
        kept.pop()
        if "next_offset" in payload:
            next_offset = int(payload.get("offset") or 0) + len(kept)
            payload["next_offset"] = (
                next_offset if next_offset < int(payload.get("count") or 0) else None)
        _mark_truncated()
    print(text)


def _clip_text(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"


def _short_line(receipt: dict) -> str:
    data = _short_receipt(receipt)
    return (f"{data['receipt_id']}\t{data['status']}\t{data['from']}\t"
            f"{data['task']}\t{data['summary']}")


def _cap_lines(lines: list[str], max_bytes: int, max_lines: int,
               pointer: str) -> tuple[list[str], bool]:
    kept: list[str] = []
    used = 0
    truncated = False
    for line in lines:
        cost = len(line.encode("utf-8")) + 1
        if len(kept) >= max_lines or used + cost > max_bytes - len(pointer) - 1:
            truncated = True
            break
        kept.append(line)
        used += cost
    if truncated and pointer:
        kept.append(pointer)
    return kept, truncated


def _filter_default_ls(receipts: list[dict], crew_dir: Path,
                       args, warnings: list[str]) -> tuple[list[dict], dict]:
    """默认摘要口径：本工位 + 未读或近 N 天；--all/身份不可解析时不过滤（仍限长）。"""
    agent, pane = _ls_scope(crew_dir)
    read_map, cursor_warning = load_read_cursor(crew_dir)
    if cursor_warning and cursor_warning not in warnings:
        warnings.append(cursor_warning)
    cutoff = _ls_since_cutoff(getattr(args, "since", None))
    scoped = bool(agent) and not getattr(args, "all", False)
    result: list[dict] = []
    for receipt in receipts:
        unread = receipt.get("receipt_id") not in read_map
        if getattr(args, "unread", False) and not unread:
            continue
        if not getattr(args, "all", False):
            if scoped and not _receipt_relevant(receipt, agent, pane, crew_dir):
                continue
            stamp = _receipt_ts_value(receipt)
            if scoped and not unread and stamp is not None and cutoff is not None \
                    and stamp < cutoff:
                continue
        result.append(receipt)
    return result, {"scoped": scoped, "agent": agent, "pane": pane}


def _ls_json_output(args, scope: dict, receipts: list[dict], mark_result) -> None:
    """ls --json 输出：短字段 + 字节封顶（默认 2KB、--all 8KB/页）。"""
    if mark_result is not None:
        payload = dict(mark_result)
        payload["receipts"] = [_short_receipt(item) for item in receipts]
        _emit_json(payload, LS_ALL_MAX_BYTES,
                   pointer="完整：crew-msg.py ls --all --json")
        return
    offset = max(0, int(getattr(args, "offset", 0) or 0))
    page = (receipts[offset:offset + LS_ALL_MAX_LINES] if args.all
            else receipts[:LS_SUMMARY_MAX_LINES])
    payload = {
        "scope": scope,
        "count": len(receipts),
        "offset": offset,
        "next_offset": offset + len(page) if offset + len(page) < len(receipts) else None,
        "receipts": [_short_receipt(item) for item in page],
        "truncated": offset + len(page) < len(receipts),
    }
    _emit_json(payload, LS_ALL_MAX_BYTES if args.all else LS_SUMMARY_MAX_BYTES,
               pointer="全量：crew-msg.py ls --all（分页）",
               next_pointer=bool(args.all))


def _cmd_ls(args, crew_dir: Path) -> int:
    warnings: list[str] = []
    mark_result = None
    if getattr(args, "quiet", False) and not args.mark_read:
        raise CrewMsgError("--quiet 只配合 --mark-read 使用（例：ls --mark-read --quiet r-1）")
    if args.mark_read:
        mark_result = _ls_mark_read(args, crew_dir, warnings)
    elif args.receipt_ids:
        raise CrewMsgError(
            "receipt_id 只配合 --mark-read 使用（例：ls --mark-read r-1）")

    receipts = list_receipts(crew_dir, status=args.status)
    receipts, scope = _filter_default_ls(receipts, crew_dir, args, warnings)
    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)

    if mark_result is not None and getattr(args, "quiet", False):
        # T84：--quiet 只标读，不打印摘要/游标行（供已注入回执核收）
        return EXIT_OK

    if args.json:
        _ls_json_output(args, scope, receipts, mark_result)
        return EXIT_OK
    if mark_result is not None:
        # S1：默认只回计数与游标路径（200+ 条回显约 17KB 噪声）；--verbose 保留旧展开能力。
        line = f"已读游标：标记 {len(mark_result['marked'])} 条"
        if args.verbose and mark_result["marked"]:
            line += f"（{', '.join(mark_result['marked'])}）"
        line += (
            f"，此前已读 {len(mark_result['already_read'])} 条；"
            f"游标 {mark_result['cursor']}"
        )
        print(line)
        if not args.verbose:
            print("（标记明细用 --verbose 展开；结构化用 --json）")
            return EXIT_OK
    if not receipts:
        print("(无未读回执)" if args.unread else "(无回执)")
        return EXIT_OK
    if args.all:
        offset = max(0, int(getattr(args, "offset", 0) or 0))
        window = receipts[offset:offset + LS_ALL_MAX_LINES]
        lines = [_short_line(item) for item in window if "error" not in item]
        next_offset = offset + len(window)
        pointer = (f"…另有 {max(0, len(receipts) - next_offset)} 条"
                   f"（--all --offset {next_offset}）"
                   if next_offset < len(receipts) else "")
        lines, truncated = _cap_lines(lines, LS_ALL_MAX_BYTES,
                                      LS_ALL_MAX_LINES, pointer)
        if pointer and not truncated:
            lines.append(pointer)
        elif pointer and not lines[-1].startswith("…"):
            lines[-1] = pointer
        print("\n".join(lines))
        return EXIT_OK
    lines = [_short_line(item) for item in receipts if "error" not in item]
    lines, truncated = _cap_lines(lines, LS_SUMMARY_MAX_BYTES,
                                  LS_SUMMARY_MAX_LINES, "…")
    if truncated:
        hidden = len(receipts) - (len(lines) - 1)
        lines[-1] = f"…另有 {max(0, hidden)} 条（全量用 --all）"
    print("\n".join(lines))
    return EXIT_OK


def _cmd_todo(args, crew_dir: Path) -> int:
    """T187 追加：总舵 todo 摘要（未读 + 待处置回执，≤10 条 / ≤2KB）。"""
    receipts = list_receipts(crew_dir, status=args.status)
    read_map, _warning = load_read_cursor(crew_dir)
    actionable = [
        item for item in receipts
        if item.get("receipt_id") not in read_map
        or item.get("status") in ("blocked", "captain")
    ]
    actionable.sort(key=lambda item: str(item.get("ts", "")), reverse=True)
    counts: dict[str, int] = {}
    for item in actionable:
        key = str(item.get("status"))
        counts[key] = counts.get(key, 0) + 1
    if args.json:
        _emit_json({
            "count": len(actionable),
            "status_counts": counts,
            "receipts": [_short_receipt(item) for item in actionable[:TODO_MAX_LINES]],
            "truncated": len(actionable) > TODO_MAX_LINES,
        }, TODO_MAX_BYTES, pointer="完整列表：crew-msg.py ls --unread --json")
        return EXIT_OK
    head = (f"# 待处置回执（{len(actionable)} 条；"
            + " ".join(f"{key}={value}" for key, value in sorted(counts.items())) + "）")
    pointer = f"…另有 {max(0, len(actionable) - TODO_MAX_LINES)} 条（crew-msg.py ls --unread --json）"
    lines, _truncated = _cap_lines(
        [_clip_text(_short_line(item), 40) for item in actionable],
        TODO_MAX_BYTES, TODO_MAX_LINES, pointer)
    print("\n".join([head, *lines]))
    return EXIT_OK


def _cmd_digest(args, crew_dir: Path) -> int:
    """T184：批量核收/汇总——done 未读自动标读，blocked/captain 留人工确认。"""
    receipts = list_receipts(crew_dir)
    read_map, _warning = load_read_cursor(crew_dir)
    actionable = [
        item for item in receipts
        if item.get("receipt_id") not in read_map
        or item.get("status") in ("blocked", "captain")
    ]
    processed: list[str] = []
    if not args.no_ack:
        to_ack = [str(item.get("receipt_id")) for item in actionable
                  if item.get("status") == "done"
                  and item.get("receipt_id") not in read_map]
        if to_ack:
            mark_receipts_read(crew_dir, to_ack)
            processed = to_ack
    actionable = [item for item in actionable
                  if item.get("receipt_id") not in processed]
    actionable.sort(key=lambda item: str(item.get("ts", "")), reverse=True)
    counts: dict[str, int] = {}
    kinds: dict[str, int] = {}
    for item in actionable:
        counts[str(item.get("status"))] = counts.get(str(item.get("status")), 0) + 1
        kind = str(item.get("kind") or "work")
        kinds[kind] = kinds.get(kind, 0) + 1
    if args.json:
        _emit_json({
            "count": len(actionable),
            "processed": len(processed),
            "status_counts": counts,
            "kind_counts": kinds,
            "receipts": [_short_receipt(item) for item in actionable[:DIGEST_MAX_LINES]],
            "truncated": len(actionable) > DIGEST_MAX_LINES,
        }, DIGEST_MAX_BYTES, pointer="完整列表：crew-msg.py ls --unread --json")
        return EXIT_OK
    head = (f"# 回执汇总（待处置 {len(actionable)} 条；已核收 {len(processed)} 条；"
            + " ".join(f"{key}={value}" for key, value in sorted(counts.items()))
            + "）")
    pointer = f"…另有 {max(0, len(actionable) - DIGEST_MAX_LINES)} 条（crew-msg.py ls --unread --json）"
    lines, _truncated = _cap_lines(
        [_clip_text(_short_line(item), 48) for item in actionable],
        DIGEST_MAX_BYTES, DIGEST_MAX_LINES, pointer)
    print("\n".join([head, *lines]))
    if processed:
        print(f"已自动核收 {len(processed)} 条 done 回执（blocked/captain 用 "
              f"`crew-msg.py ack <id> --confirm`）", file=sys.stderr)
    return EXIT_OK


def validate_evidence_refs(evidence: list[str], root: Path | None,
                           crew_dir: Path | None) -> list[str]:
    try:
        return crew_evidence.validate_evidence_refs(evidence, root, crew_dir)
    except crew_evidence.EvidenceError as exc:
        raise CrewMsgError(str(exc)) from exc


def _cmd_read(args, crew_dir: Path) -> int:
    receipt = read_receipt(crew_dir, args.receipt_id)
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    if args.mark_read:
        # T84/FB-067：读→判→标读一步完成；标读失败按错误返回，绝不静默。
        result = mark_receipts_read(crew_dir, [args.receipt_id])
        print(f"已标读：{', '.join(result['marked']) or args.receipt_id}", file=sys.stderr)
    return EXIT_OK


def _cmd_ack(args, crew_dir: Path) -> int:
    """T176 A3：核收确认——done 自动标读；blocked/captain 需 --confirm。"""
    receipt = read_receipt(crew_dir, args.receipt_id)
    status = str(receipt.get("status") or "")
    marked = status == "done" or bool(getattr(args, "confirm", False))
    marked_ids: list[str] = []
    if marked:
        result = mark_receipts_read(crew_dir, [args.receipt_id])
        marked_ids = result["marked"] or [args.receipt_id]
    if getattr(args, "json", False):
        print(json.dumps({
            "receipt_id": receipt.get("receipt_id") or args.receipt_id,
            "status": status, "marked": marked, "marked_ids": marked_ids,
        }, ensure_ascii=False, indent=2))
        return EXIT_OK
    if marked:
        print(f"已确认 {args.receipt_id}（status={status}，已标读）")
    else:
        print(f"已读取 {args.receipt_id}（status={status}，未标读）")
        print(
            f"blocked/captain 需人工确认后加 --confirm 再标读："
            f"crew-msg.py ack {args.receipt_id} --confirm", file=sys.stderr)
    return EXIT_OK


def _cmd_push(args, crew_dir: Path) -> int:
    receipt = read_receipt(crew_dir, args.receipt_id)
    result = deliver_receipt(
        receipt,
        crew_dir,
        to=args.to,
        target_runtime=args.target_runtime,
        via=args.via,
        timeout=args.timeout,
    )
    recorded, record_error = record_delivery(
        crew_dir, receipt["receipt_id"], audit_delivery(result, args.via))
    if not recorded:
        print(f"warning: 回执未记录投递通道：{record_error}", file=sys.stderr)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_push(result)
    if not result.get("ok") and result.get("error"):
        print(f"error: 推送失败（回执仍成立）: {result['error']}", file=sys.stderr)
    return EXIT_OK if result.get("ok") else EXIT_PUSH_FAILED


# —— T231：inbox 归档 + 运行目录清理（默认 dry-run，--apply 才动）——


def _append_cleanup_log(crew_dir: Path, record: dict) -> str | None:
    """追加一份清理记录（JSONL）；失败只告警，不影响已完成的移动。"""
    path = Path(crew_dir) / CLEANUP_LOG_NAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return None
    except OSError as exc:
        return f"清理记录写入失败（{path}）：{exc}"


def _inbox_archive_candidates(crew_dir: Path, days: int,
                              now: float | None = None) -> tuple[list[dict], dict, str | None]:
    """inbox 归档候选：status=done + 已读 + 回执 ts 早于 N 天。

    游标损坏/不可读按「全量未读」fail-safe：返回空候选并给告警，绝不误归档。
    """
    read_map, warning = load_read_cursor(crew_dir)
    if warning:
        return [], {"unread": 0}, warning
    folder = inbox_dir(crew_dir)
    cutoff = days * 86400
    now = time.time() if now is None else now
    candidates: list[dict] = []
    stats = {"unread": 0, "blocked": 0, "captain": 0, "pending": 0,
             "invalid": 0, "recent": 0, "no_ts": 0}
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("不是 JSON 对象")
        except (OSError, ValueError):
            stats["invalid"] += 1
            continue
        status = str(data.get("status") or "")
        if status not in ("done", "processed"):
            stats[status if status in ("blocked", "captain", "pending")
                  else "invalid"] += 1
            continue
        receipt_id = str(data.get("receipt_id") or path.stem).strip()
        if receipt_id not in read_map:
            stats["unread"] += 1
            continue
        ts = _receipt_ts_value(data)
        if ts is None:
            stats["no_ts"] += 1
            continue
        if now - ts <= cutoff:
            stats["recent"] += 1
            continue
        month = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y%m")
        candidates.append({
            "path": path,
            "receipt_id": receipt_id,
            "ts": str(data.get("ts") or ""),
            "target": folder / INBOX_ARCHIVE_SUBDIR / month / path.name,
        })
    return candidates, stats, None


def _move_inbox_candidates(candidates: list[dict]) -> tuple[list[dict], list[str]]:
    """逐条移动到 archive/YYYYMM/；目标已存在且内容相同视为已完成，不同则拒绝覆盖。"""
    moved: list[dict] = []
    conflicts: list[str] = []
    for item in candidates:
        source: Path = item["path"]
        target: Path = item["target"]
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                if target.read_bytes() == source.read_bytes():
                    source.unlink()
                    moved.append(item)
                else:
                    conflicts.append(f"{source.name}：目标已存在且内容不同，保留原文件")
                continue
            os.rename(source, target)
            moved.append(item)
        except OSError as exc:
            conflicts.append(f"{source.name}：{exc}")
    return moved, conflicts


def _prune_read_cursor(crew_dir: Path, receipt_ids: list[str]) -> tuple[int, str | None]:
    """归档成功后从已读游标移除对应 id（幂等；失败只告警，归档结果不变）。"""
    if not receipt_ids:
        return 0, None
    cursor = read_cursor_path(crew_dir)
    try:
        crew_dir.mkdir(parents=True, exist_ok=True)
        with crew_util.file_lock(crew_dir / CURSOR_LOCK_FILENAME):
            current, _warning = load_read_cursor(crew_dir)
            removed = [rid for rid in receipt_ids if rid in current]
            if removed:
                for receipt_id in removed:
                    current.pop(receipt_id, None)
                atomic_write_json(cursor, {
                    "version": CURSOR_VERSION,
                    "read": {rid: current[rid] for rid in sorted(current)},
                })
            return len(removed), None
    except OSError as exc:
        return 0, f"已读游标裁剪失败（{cursor}）：{exc}"


def _cmd_archive(args, crew_dir: Path) -> int:
    days = args.older_than
    if not (0 <= days <= INBOX_ARCHIVE_DAYS_MAX):
        raise CrewMsgError(
            f"--older-than 必须在 0–{INBOX_ARCHIVE_DAYS_MAX} 天之间（收到 {days}）")
    candidates, stats, warning = _inbox_archive_candidates(crew_dir, days)
    mode = "apply" if args.apply else "dry-run"
    print(f"[{mode}] inbox 归档：阈值 >{days} 天，status=done/processed 且已读")
    if warning:
        print(f"  告警：{warning}")
        print("  已按全量未读 fail-safe，本次归档 0 条（零写入）。")
        return 0
    kept = sum(stats.values())
    print(f"  候选 {len(candidates)} 条；保留 {kept} 条"
          f"（unread {stats['unread']} / blocked {stats['blocked']} / "
          f"captain {stats['captain']} / pending {stats['pending']} / "
          f"invalid {stats['invalid']} / recent {stats['recent']} / "
          f"no_ts {stats['no_ts']}）")
    for item in candidates[:200]:
        print(f"  - {item['receipt_id']} {item['ts']}："
              f"{item['path'].name} → {item['target'].relative_to(crew_dir).as_posix()}")
    if len(candidates) > 200:
        print(f"  …另有 {len(candidates) - 200} 条，apply 后见 {CLEANUP_LOG_NAME}")
    if not args.apply:
        print("  提示：dry-run 未写入；--apply 才移动（只移动，不删除）。")
        return 0
    moved, conflicts = _move_inbox_candidates(candidates)
    pruned, prune_warning = _prune_read_cursor(
        crew_dir, [item["receipt_id"] for item in moved])
    audit_warning = _append_cleanup_log(crew_dir, {
        "ts": utc_now(),
        "kind": "inbox-archive",
        "olderThanDays": days,
        "source": inbox_dir(crew_dir).as_posix(),
        "target": (inbox_dir(crew_dir) / INBOX_ARCHIVE_SUBDIR).as_posix(),
        "moved": len(moved),
        "kept": kept,
        "cursorPruned": pruned,
        "items": [{"receipt_id": item["receipt_id"], "ts": item["ts"],
                   "source": item["path"].name,
                   "target": item["target"].relative_to(crew_dir).as_posix()}
                  for item in moved],
    })
    print(f"  已归档 {len(moved)} 条，保留 {kept} 条；游标裁剪 {pruned} 条。")
    if conflicts:
        print(f"  冲突/跳过 {len(conflicts)} 条：")
        for line in conflicts[:20]:
            print(f"    - {line}")
    if prune_warning:
        print(f"  告警：{prune_warning}")
    if audit_warning:
        print(f"  告警：{audit_warning}")
    return 0


def _load_guard_log_rotator():
    """复用 T227 的 guard 日志滑动窗口唯一实现（只读导入，不改 guard）。"""
    import importlib.util

    path = Path(__file__).resolve().with_name("crew-guard.py")
    spec = importlib.util.spec_from_file_location("crew_guard_cleanup", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.rotate_log_locked


def _compose_stale_entries(crew_dir: Path, days: int,
                           now: datetime) -> list[tuple[Path, datetime]]:
    compose_dir = Path(crew_dir) / "compose"
    if not compose_dir.is_dir():
        return []
    try:
        import crew_reaper_compose as compose_mod
    except Exception:  # noqa: BLE001  # 旧安装缺模块时按 mtime 兜底
        compose_mod = None
    stale: list[tuple[Path, datetime]] = []
    cutoff = days * 86400
    for path in sorted(compose_dir.iterdir()):
        if not path.is_dir() or path.is_symlink() or path.name.startswith("_archive-"):
            continue
        if compose_mod is not None:
            stamp = compose_mod.parse_run_time(path.name, path)
        else:
            try:
                stamp = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
            except OSError:
                continue
        if (now - stamp).total_seconds() > cutoff:
            stale.append((path, stamp))
    return stale


def _cleanup_args(args) -> tuple[int, int, int]:
    days = args.compose_days
    max_mb, keep_mb = args.log_max_mb, args.log_keep_mb
    if not (0 <= days <= COMPOSE_DAYS_MAX):
        raise CrewMsgError(
            f"--compose-days 必须在 0–{COMPOSE_DAYS_MAX} 天之间（收到 {days}）")
    if not (1 <= max_mb <= LOG_MB_MAX):
        raise CrewMsgError(f"--log-max-mb 必须在 1–{LOG_MB_MAX} 之间（收到 {max_mb}）")
    if not (0 <= keep_mb < max_mb):
        raise CrewMsgError(
            f"--log-keep-mb 必须在 0–{max_mb - 1} 之间（收到 {keep_mb}）")
    return days, max_mb, keep_mb


def _runtime_log_actions(crew_dir: Path, max_mb: int,
                         keep_mb: int) -> list[dict]:
    actions: list[dict] = []
    for name in RUNTIME_LOG_NAMES:
        path = Path(crew_dir) / name
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size > max_mb * 1024 * 1024:
            actions.append({"name": name, "path": path, "before": size,
                            "after": keep_mb * 1024 * 1024})
    return actions


def _delete_compose_dirs(stale: list[tuple[Path, datetime]]) -> tuple[int, list[str]]:
    deleted, errors = 0, []
    for path, _stamp in stale:
        try:
            shutil.rmtree(path)
            deleted += 1
        except OSError as exc:
            errors.append(f"{path.name}：{exc}")
    return deleted, errors


def _rotate_runtime_logs(log_actions: list[dict], max_mb: int, keep_mb: int,
                         now: datetime) -> tuple[list[dict], list[str]]:
    rotated: list[dict] = []
    errors: list[str] = []
    rotate_log_locked = None
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    for action in log_actions:
        if rotate_log_locked is None:
            try:
                rotate_log_locked = _load_guard_log_rotator()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"日志轮转实现不可用（{type(exc).__name__}: {exc}）")
                break
        path: Path = action["path"]
        lock_path = path.with_name(path.name + ".cleanup.lock")
        try:
            lock_handle = open(lock_path, "a", encoding="utf-8")
        except OSError as exc:
            errors.append(f"{action['name']} 锁不可用：{exc}")
            continue
        try:
            try:
                crew_util.flock(lock_handle, blocking=False)
            except OSError:
                errors.append(f"{action['name']} 正在轮转（锁被占用），本次跳过")
                continue
            result = rotate_log_locked(path, max_mb * 1024 * 1024,
                                       keep_mb * 1024 * 1024, stamp=stamp)
            if result:
                rotated.append({"name": action["name"], **result})
        except OSError as exc:
            errors.append(f"{action['name']} 轮转失败：{exc}")
        finally:
            lock_handle.close()
    return rotated, errors


def _cmd_cleanup(args, crew_dir: Path) -> int:
    days, max_mb, keep_mb = _cleanup_args(args)
    now = datetime.now(timezone.utc)
    stale = _compose_stale_entries(crew_dir, days, now)
    log_actions = _runtime_log_actions(crew_dir, max_mb, keep_mb)
    mode = "apply" if args.apply else "dry-run"
    print(f"[{mode}] 运行目录清理：compose TTL >{days} 天；"
          f"日志 >{max_mb}MB 保留最新 {keep_mb}MB")
    for path, stamp in stale:
        print(f"  - compose 删除：{path.name}（run 时间 "
              f"{stamp.astimezone().strftime('%Y-%m-%d %H:%M')}）")
    for action in log_actions:
        print(f"  - 日志轮转：{action['name']} {action['before']} → "
              f"≈{action['after']} 字节（删最早部分，不备份）")
    if not stale and not log_actions:
        print("  无可清理项（零写入）。")
        return 0
    if not args.apply:
        print("  提示：dry-run 未写入；--apply 才删除/轮转。")
        return 0
    deleted, errors = _delete_compose_dirs(stale)
    rotated, rotate_errors = _rotate_runtime_logs(log_actions, max_mb, keep_mb, now)
    errors += rotate_errors
    audit_warning = _append_cleanup_log(crew_dir, {
        "ts": utc_now(),
        "kind": "runtime-cleanup",
        "composeTtlDays": days,
        "logMaxMb": max_mb,
        "logKeepMb": keep_mb,
        "source": Path(crew_dir).as_posix(),
        "composeDeleted": deleted,
        "logsRotated": rotated,
        "items": [{"path": p.name, "runTime": s.isoformat()} for p, s in stale],
    })
    print(f"  已删除 compose {deleted} 个；已轮转日志 {len(rotated)} 个。")
    for item in rotated:
        print(f"    - {item['name']}：{item['before']} → {item['after']} "
              f"（删 {item['removed']} 字节）")
    for line in errors:
        print(f"  告警：{line}")
    if audit_warning:
        print(f"  告警：{audit_warning}")
    return 0


def _add_archive_cleanup_parsers(subparsers, common) -> None:
    archive = subparsers.add_parser(
        "archive", parents=[common],
        help="归档已读且超期的 done 回执（默认 dry-run；只移动，不删除）")
    archive.add_argument(
        "--older-than", type=int, default=INBOX_ARCHIVE_DEFAULT_DAYS,
        help=f"回执 ts 超过 N 天才归档（默认 {INBOX_ARCHIVE_DEFAULT_DAYS}）")
    archive.add_argument("--apply", action="store_true",
                         help="真实移动（默认 dry-run 零写入）")

    cleanup = subparsers.add_parser(
        "cleanup", parents=[common],
        help="清理 crew 运行目录：compose TTL + agent/dispatch 日志滑动窗口"
             "（默认 dry-run）")
    cleanup.add_argument(
        "--compose-days", type=int, default=COMPOSE_DEFAULT_DAYS,
        help=f"compose 目录 TTL 天数（默认 {COMPOSE_DEFAULT_DAYS}）")
    cleanup.add_argument(
        "--log-max-mb", type=int, default=LOG_DEFAULT_MAX_MB,
        help=f"日志触发轮转阈值 MB（默认 {LOG_DEFAULT_MAX_MB}）")
    cleanup.add_argument(
        "--log-keep-mb", type=int, default=LOG_DEFAULT_KEEP_MB,
        help=f"日志轮转后保留最新 MB（默认 {LOG_DEFAULT_KEEP_MB}）")
    cleanup.add_argument("--apply", action="store_true",
                         help="真实删除/轮转（默认 dry-run 零写入）")


def _common_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "--crew-dir",
        help="crew 运行时目录（默认 <git-common-dir>/crew）",
    )
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    return parser


_BUILD_PARSER_EPILOG = """\
回执字段：receipt_id / from / runtime / task / status(done|blocked|captain) / commit /
evidence[] / work_slot / findings[] / summary / ts；worktree / branch（可选，T242：worker
自行提交定位；旧回执 changed_files[] 仍可读）；to（可选，2.2.32/T76：
--to 落进回执留存，guard 兜底桶据此精确归属收件工位）；phase / decisions_needed[]
（可选，2.2.34：旧回执无该字段同样可读，供 plan-status --reports 派生）。
status=captain 表示 ⏸ 待 Captain。回执先原子落盘，推送失败不影响回执成立。
体积上限（T191）：单条回执落盘 JSON ≤4096 字节；超限拒收（rc=1，不静默截断），
提示按字段精简——summary 只写结论，长文/全量清单放报告文件并用 report:<path> 指针。
回执即报告（2.2.34）：status=done 默认不向目标 pane 注入（只落 inbox + Herdr 通知，
delivery=notification）；显式 --via herdr 保留注入；blocked/captain 维持注入。

推送边界（2.2.17；2.2.32/T76/B1 同项目放宽——任意 runtime 同项目 auto 默认
herdr 直推，结果 runtime=same-project/delivery_runtime=herdr-prompt）：
- qoder→qoder：默认 `herdr agent prompt <目标名>` 直推（非交互、无跨会话审批）；
  直推前查目标 pane 的 focused（T37）：聚焦或无法判定 → 不注入，回执落 inbox +
  Herdr 通知，结果记 delivery=inbox_fallback（`--via herdr` 同此口径）；
  显式 qoder 直推时目标不在本机 agent list 或 agent list 不可用 → 目标不可达，
  ok=false + 退出码 3；herdr 调用本身失败时回退 DELEGATE 并返回诊断错误；
  `--via sendmessage` 保留 DELEGATE（由调用方用 SendMessage 转发）并告警需接收方
  人工确认；
- opencode→opencode：POST /api/session/{id}/prompt，请求体 delivery=queue；
- claude / codex：本批仅校验路由并返回 placeholder，不真实投递；
- `--target-runtime auto`（默认）：先查 registry；无路由时，若 `--to` 是本机 herdr
  agent 且与发送方同一项目，按 qoder 直推（含聚焦守卫，回执到达即唤醒收件方，
  delivery=herdr）；跨项目 / 目标不可达 / 发送方非 qoder / 显式
  `--target-runtime herdr` 时只写文件 + Herdr 通知（delivery=notification，
  note 写明未注入）。auto 已判定同项目后，二次 `herdr agent list` 失败或目标从
  列表消失按 A-1 情形③处理（delegate ok=false + 退出码 3，note 写明原因）。
- 跨产品：只写文件 + Herdr 通知；`--via` 只作用于同 runtime=qoder 的推送。
- FB-053：`--to` 与已知 agent 名（本机 herdr agent list）和 registry 路由都不
  匹配 → delivery=unrouted、ok=false、rc=3，stderr 告警并提示可用目标；
  agent list 调用失败等环境问题无法断言名单时维持 notification 兜底（rc=0）。
- 审计：投递通道写回本地回执副本 delivery（herdr / inbox_fallback /
  sendmessage-delegate / notification / unrouted 等）。

已读游标：`<git-common-dir>/crew/inbox-read-cursor.json`
（`{"version": 1, "read": {"<receipt_id>": "<标记时间>"}}`，flock + tmp/rename 原子写）。
`ls --unread` 只列未读；`ls --mark-read <receipt_id>...` / `ls --mark-read --all` 标记已读；
游标只记读取进度，不改回执状态、不删回执文件（inbox 文件仍是真源 R1）。
游标损坏/不可读 → `--unread` 按全量未读告警处理；游标不可写 → 标记失败 rc=1。

注册表 .git/crew/registry.json 只存 Herdr 不知道的路由，默认不创建；非法路由明确报错。
退出码：0 成功；1 参数/注册表/回执错误；3 回执成立但投递失败。
"""


def _add_work_fields_args(write) -> None:
    """T171/T242：工单补全/改动类型/证据类型/证据层级 + 提交定位参数。"""
    write.add_argument(
        "--worktree", default="", help="可选：worktree 路径（可省略）"
    )
    write.add_argument(
        "--branch", default="", help="可选：分支名（可省略或写主线）"
    )
    write.add_argument(
        "--ticket", default=None, metavar="PATH",
        help="T176：从工单 JSON 补齐 task；summary 缺省写占位，"
             "不臆造结论")
    write.add_argument(
        "--change-type", default="", choices=CHANGE_TYPES or None,
        help="T171：改动类型（kind=work 必填；warn→enforce 见 receiptGate.workFields）")
    write.add_argument(
        "--evidence-type", default="", choices=EVIDENCE_TYPES or None,
        help="T171：证据类型（kind=work 必填）")
    write.add_argument(
        "--evidence-level", default="", choices=EVIDENCE_LEVELS or None,
        help="T171：证据层级（VR1 三档：模拟/单点/全量用户路径；kind=work 必填）")


def _add_write_parser(subparsers, common) -> None:
    write = subparsers.add_parser(
        "write", parents=[common], help="原子写回执，并按需推送（同 id 幂等）"
    )
    write.add_argument("--from", dest="from_", required=True, help="发送方 agent 名")
    write.add_argument("--runtime", required=True, choices=SENDER_RUNTIMES)
    write.add_argument("--task", default="", help="任务/工单标识（--ticket 可补齐）")
    write.add_argument(
        "--status", required=True, choices=STATUSES, help="captain 表示 ⏸ 待 Captain"
    )
    write.add_argument("--summary", default="", help="一句话结论（--ticket 未给时写占位）")
    write.add_argument("--commit", default="", help="commit hash（可空）")
    write.add_argument(
        "--evidence", action="append", default=[], metavar="REF", help="证据指针（可重复）"
    )
    write.add_argument("--work-slot", default="", help="工位标识")
    write.add_argument(
        "--finding", action="append", default=[], metavar="TEXT", help="发现清单（可重复；无则留空）"
    )
    write.add_argument(
        "--missing", action="append", default=None, metavar="TEXT",
        help="缺什么（可重复；status=blocked 必填：事实/授权/数据/环境）",
    )
    write.add_argument("--receipt-id", help="默认按时间+发送方自动生成")
    write.add_argument(
        "--phase", default="", help="可选：当前阶段（字符串；缺失不报错）")
    write.add_argument(
        "--decisions-needed",
        action="append",
        default=None,
        metavar="TEXT",
        help="可选：待 Captain 决策项（可重复；缺失不报错；供 --reports 派生）",
    )
    write.add_argument(
        "--handoff-read-bytes",
        type=int,
        default=None,
        metavar="N",
        help="可选：本次接手实际读取的交接字节数（非负 int；非法拒绝且不落文件）",
    )
    write.add_argument(
        "--ref", action="append", default=None, metavar="REF",
        help="完成任务引用（可重复）：backlog:<ID> / plan:<路径>#<Phase>[#<item>] / "
             "cross:<项目>:<ID>（闸门字段；W3 只记录）")
    write.add_argument(
        "--completion", choices=("complete", "partial", "none"), default=None,
        help="任务完成度（status=done 必填；闸门字段；W3 只记录）")
    write.add_argument(
        "--remaining", action="append", default=None, metavar="TEXT",
        help="partial 的剩余项（可重复）")
    write.add_argument(
        "--kind", choices=("work", "investigation", "ops", "design", "review",
                           "scout", "audit"), default=None,
        help="回执类型（默认 work；闸门字段；W3 只记录）")
    write.add_argument(
        "--review-commit", default="",
        help="可选：评审对象固定 commit（kind=review 用；缺失由闸门只记录）")
    _add_work_fields_args(write)
    write.add_argument("--to", help="推送目标 peer；不填只落文件")
    write.add_argument(
        "--target-runtime",
        choices=("auto",) + SENDER_RUNTIMES + ("herdr",),
        default="auto",
        help="auto=查注册表；无路由时同项目 herdr 目标直推、其余只写文件+通知",
    )
    write.add_argument("--no-push", action="store_true", help="只落文件，不推送")
    write.add_argument(
        "--via",
        choices=VIA_MODES,
        default="auto",
        help="推送方式：auto=qoder 默认 herdr（status=done 只通知不注入）；herdr 强制注入；"
             "sendmessage 保留 DELEGATE 并告警",
    )
    write.add_argument("--timeout", type=float, default=10.0, help="HTTP/herdr 推送超时秒数")


def _add_compliance_parser(subparsers, common) -> None:
    compliance = subparsers.add_parser(
        "compliance", parents=[common],
        help="回执字段合规率报告（--gate 达标 rc=0，否则 1）")
    compliance.add_argument(
        "--days", type=float, default=None, metavar="N",
        help="只统计最近 N 天（缺省按 protocolStart 起）")
    compliance.add_argument(
        "--last", type=int, default=20, metavar="M",
        help="只统计最近 M 张（默认 20）")
    compliance.add_argument(
        "--gate", action="store_true", help="合规率 ≥95%% 返回 0，否则 1")


def _add_ls_parser(subparsers, common) -> None:
    ls = subparsers.add_parser(
        "ls", parents=[common],
        help="列回执（默认本工位+未读+近 1 天摘要）；--all 全量，--mark-read 标记已读",
    )
    ls.add_argument("--status", choices=STATUSES, help="按状态过滤")
    ls.add_argument("--unread", action="store_true", help="只列未读回执（按已读游标）")
    ls.add_argument(
        "--since", metavar="24h",
        help="默认摘要的时间窗（默认 24h；24h/7d/30m 或 ISO 时间）",
    )
    ls.add_argument(
        "--mark-read",
        action="store_true",
        help="把 receipt_id（位置参数）或 --all 标记为已读；只写游标，不改回执",
    )
    ls.add_argument(
        "--all",
        action="store_true",
        help="全量模式：列出全部回执（短字段 + 每页 50 条直 ≤8KB）；"
             "配合 --mark-read 时标记 --status 范围内全部回执",
    )
    ls.add_argument(
        "--offset", type=int, default=0,
        help="配合 --all 的分页偏移（默认 0；输出末尾给下一页偏移）",
    )
    ls.add_argument(
        "--verbose",
        action="store_true",
        help="配合 --mark-read：展开标记的 receipt_id 列表（默认只回计数与游标路径）",
    )
    ls.add_argument(
        "--quiet",
        action="store_true",
        help="配合 --mark-read：只标读、不打印任何摘要（供已注入回执批量核收用）",
    )
    ls.add_argument(
        "receipt_ids",
        nargs="*",
        metavar="RECEIPT_ID",
        help="配合 --mark-read 的回执 id（可多个）",
    )


def _add_todo_parser(subparsers, common) -> None:
    todo = subparsers.add_parser(
        "todo", parents=[common],
        help="总舵待处置摘要（未读+blocked/captain，≤10 条/≤2KB）")
    todo.add_argument("--status", choices=STATUSES, help="按状态过滤")
    todo.set_defaults(func=_cmd_todo)


def _add_digest_parser(subparsers, common) -> None:
    digest = subparsers.add_parser(
        "digest", parents=[common],
        help="批量核收/汇总（done 自动标读；≤10 条/≤2KB；blocked/captain 留人工确认）")
    digest.add_argument(
        "--no-ack", action="store_true",
        help="只汇总、不自动标读 done 回执（默认自动核收 done）")
    digest.set_defaults(func=_cmd_digest)


def _add_read_push_parsers(subparsers, common) -> None:
    read = subparsers.add_parser(
        "read", parents=[common],
        help="读取单条回执（JSON）；--mark-read 顺手标读（默认只读不标）")
    read.add_argument("receipt_id")
    read.add_argument(
        "--mark-read",
        action="store_true",
        help="读取成功后把该回执标记为已读（核收「读→判→标读」一步完成；默认只读不标）",
    )

    ack = subparsers.add_parser(
        "ack", parents=[common],
        help="核收确认：done 自动标读；blocked/captain 需 --confirm 人工确认")
    ack.add_argument("receipt_id")
    ack.add_argument(
        "--confirm", action="store_true",
        help="人工确认后标读 blocked/captain 回执（done 无需该参数）")

    push = subparsers.add_parser("push", parents=[common], help="重试/显式推送已有回执")
    push.add_argument("receipt_id")
    push.add_argument("--to", required=True, help="推送目标 peer")
    push.add_argument(
        "--target-runtime",
        choices=("auto",) + SENDER_RUNTIMES + ("herdr",),
        default="auto",
        help="auto=查注册表；无路由时同项目 herdr 目标直推、其余只写文件+通知",
    )
    push.add_argument(
        "--via",
        choices=VIA_MODES,
        default="auto",
        help="推送方式：auto=qoder 默认 herdr（status=done 只通知不注入）；herdr 强制注入；"
             "sendmessage 保留 DELEGATE 并告警",
    )
    push.add_argument("--timeout", type=float, default=10.0, help="HTTP/herdr 推送超时秒数")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crew-msg.py",
        description="编排回执通道：文件为真源，推送只是可选投递。",
        epilog=_BUILD_PARSER_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    common = _common_parser()
    _add_write_parser(subparsers, common)
    _add_ls_parser(subparsers, common)
    _add_compliance_parser(subparsers, common)
    _add_todo_parser(subparsers, common)
    _add_digest_parser(subparsers, common)
    _add_read_push_parsers(subparsers, common)
    _add_archive_cleanup_parsers(subparsers, common)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    crew_dir = Path(args.crew_dir) if args.crew_dir else default_crew_dir()
    try:
        if args.command == "write":
            return _cmd_write(args, crew_dir)
        if args.command == "ls":
            return _cmd_ls(args, crew_dir)
        if args.command == "compliance":
            return _cmd_compliance(args, crew_dir)
        if args.command == "todo":
            return _cmd_todo(args, crew_dir)
        if args.command == "digest":
            return _cmd_digest(args, crew_dir)
        if args.command == "read":
            return _cmd_read(args, crew_dir)
        if args.command == "ack":
            return _cmd_ack(args, crew_dir)
        if args.command == "push":
            return _cmd_push(args, crew_dir)
        if args.command == "archive":
            return _cmd_archive(args, crew_dir)
        if args.command == "cleanup":
            return _cmd_cleanup(args, crew_dir)
    except CrewMsgError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    parser.error(f"未知命令: {args.command}")
    return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
