"""guard 通用小工具与交接启动实参/代办数据模型。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .constants import (
    DEFAULT_WAKE_TTL_SECONDS,
    HANDOFF_RUNTIMES,
    PROBE_NAME_PREFIXES,
    PROMPT_FLUSH_ESCALATE_SECONDS,
    WAKE_GENERATED_RE,
)


def effective_helm_runtime(info: object) -> str:
    """dispatch registry 记录的有效 runtime；R7 backwards：旧过渡记录
    （runtime=qoder + actualRuntime=claude 双轨）在新语义下读作 claude。
    actualRuntime 仅此读取点兼容存量（close 后自然淘汰，doctor 提示清理）；
    新启动一律写如实 runtime。非法/缺失返回 ""。"""
    if not isinstance(info, dict):
        return ""
    actual = info.get("actualRuntime")
    if actual in HANDOFF_RUNTIMES:
        return str(actual)
    runtime = info.get("runtime")
    return runtime if runtime in HANDOFF_RUNTIMES else ""

def handoff_start_args(runtime: str, pane: str, name: str) -> list[str]:
    """交接继任舵的 dispatch start 实参（R2：继承现役舵 runtime，非单值假设）。

    2.2.32/T76/C2：不再手传 --permission-mode（dispatch start 已拒绝手传，
    rc=2；权限模式由 orchestration.json agents.permissionMode/模板解析）；
    runtime 已知时显式带 --runtime（多栈消歧语义保留）。"""
    args = ["start", "--role", "helm", "--pane", pane]
    if runtime:
        args += ["--runtime", runtime]
    args += ["--name", name, "--json"]
    return args

@dataclass(frozen=True)
class Todo:
    plan: str
    phase: str
    text: str

    @property
    def label(self) -> str:
        return f"{self.plan} · {self.phase}: {self.text}"

def parse_iso_ts(value: object) -> float | None:
    """解析 `YYYY-MM-DDTHH:MM:SSZ` 为 epoch 秒；缺失/非法返回 None。"""
    try:
        ts = datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return None
    return ts.replace(tzinfo=UTC).timestamp()

def _queue_first_message(path: Path) -> dict | None:
    """队列文件首条有效消息（损坏/空返回 None）。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    messages = data.get("messages") if isinstance(data, dict) else None
    for item in messages or []:
        if isinstance(item, dict) and item.get("message"):
            return item
    return None

def _queue_deadline(first: dict | None, path: Path) -> float | None:
    """首项 deadline（P1-1 消费者）；缺省 ts + 升级窗口。"""
    if not first:
        return None
    deadline = parse_iso_ts(first.get("deadline"))
    if deadline is not None:
        return deadline
    sent = parse_iso_ts(first.get("ts"))
    if sent is None:
        try:
            sent = path.stat().st_mtime
        except OSError:
            return None
    return sent + PROMPT_FLUSH_ESCALATE_SECONDS

def parse_wake_generated_at(text: str) -> datetime | None:
    """解析 guard.wake 首行生成时间：新格式 `generated_at: <ISO>` 或旧格式裸 ISO。

    缺失、空白或无法解析返回 None（调用方按过期处理，fail-safe 不抛异常）。
    """
    lines = text.splitlines()
    if not lines:
        return None
    head = lines[0].strip()
    match = WAKE_GENERATED_RE.match(head)
    raw = (match.group(1) if match else head).strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        generated = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if generated.tzinfo is None:
        generated = generated.replace(tzinfo=UTC)
    return generated.astimezone(UTC)

def wake_expired(generated: datetime | None, now: float) -> bool:
    """生成时间缺失/不可解析，或距今超过 DEFAULT_WAKE_TTL_SECONDS（2h）视为过期。"""
    if generated is None:
        return True
    return now - generated.timestamp() > DEFAULT_WAKE_TTL_SECONDS

def is_probe_agent(agent: dict) -> bool:
    """测试探针：按 agent 名或 cwd 判定（4c⑥ 更新用途清单）。

    现用于：blocked 叫醒排除（原始用途）、fast_wake working 集合过滤
    （FB-057① S0 A1）、worker ctx 扫描排除（T69②）。三者动机一致：
    探针会话的短暂状态不构成编排事件，误报即 FB-002 刷屏形态。
    """
    name = str(agent.get("name") or "").strip().lower()
    if name.startswith(PROBE_NAME_PREFIXES):
        return True
    cwd = agent.get("cwd")
    if not isinstance(cwd, str) or not cwd.strip():
        return False
    try:
        path = Path(cwd).expanduser()
        if not path.is_absolute():
            return False
        path = path.resolve()
        tmp = Path("/tmp").resolve()  # noqa: S108
        return path == tmp or tmp in path.parents
    except (OSError, RuntimeError):
        return False

def proc_cmdline(pid: int) -> str:
    """读 /proc/<pid>/cmdline（NUL 分隔转空格）；不可读时抛 OSError。

    pid 复用核验用（建议-2）：只认 cmdline 含 crew-claude 的进程。
    """
    return (
        Path(f"/proc/{pid}/cmdline")
        .read_bytes()
        .replace(b"\0", b" ")
        .decode("utf-8", "replace")
        .strip()
    )

def registry_age_seconds(started_at: str, now: float) -> float | None:
    """运行注册 started_at（UTC ISO Z）→ 已运行秒数；缺失/不可解析返回 None。"""
    text = str(started_at or "").strip()
    if not text:
        return None
    try:
        started = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    return (datetime.fromtimestamp(now, UTC) - started).total_seconds()
