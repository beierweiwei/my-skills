"""crew_cli.receipts.common（T271 迁自 scripts/crew-msg.py）。"""

from __future__ import annotations

import re
import secrets
from datetime import UTC, datetime
from pathlib import Path

from ...core import util as crew_util
from ...core.paths import CrewPathsError, crew_dir
from .. import gate as receipt_gate

SENDER_RUNTIMES = ("qoder", "opencode", "claude", "codex")


VIA_MODES = ("auto", "herdr", "sendmessage")


QODER_APPROVAL_WARNING = "需接收方人工确认（Qoder 跨会话审批），inbox 为真源"


HERDR_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")


STATUSES = ("done", "blocked", "captain")


INJECT_HARD_STATUSES = frozenset({"working", "blocked", "awaiting_approval"})


NOTIFY_THROTTLE_FILENAME = "notify-throttle.json"


NOTIFY_THROTTLE_SECONDS = 600


CHANGE_TYPES = getattr(receipt_gate, "CHANGE_TYPES", ())


EVIDENCE_TYPES = getattr(receipt_gate, "EVIDENCE_TYPES", ())


EVIDENCE_LEVELS = getattr(receipt_gate, "EVIDENCE_LEVELS", ())


CURSOR_FILENAME = "inbox-read-cursor.json"


CURSOR_LOCK_FILENAME = "inbox-read-cursor.lock"


CURSOR_VERSION = 1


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


RECEIPT_MAX_BYTES = 4096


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
    return f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{slug}-{secrets.token_hex(3)}"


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
