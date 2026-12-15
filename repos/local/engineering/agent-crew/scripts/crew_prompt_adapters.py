#!/usr/bin/env python3
"""crew_prompt_adapters.py — 每 runtime 的输入区判定/清空/ctx 读取唯一实现。

P0 wake-fail-loud：guard/dispatch/crew-msg 不再各写 runtime 分支。
接口只有四个动作：`runtime`、`get_verdict`、`clear_input`、`read_ctx`。
新增 runtime 只需新增一个适配器子类，调用方不改（OCP）。

判定原语仍由 `crew_prompt_box` 提供（唯一判定口径）；本模块只做：
- Qoder 的 `cross_check_content` 空区误判降级（explain region 为空但可见屏
  把框外 chrome 判成 content）；
- 清空输入（一次 + 可选复核）；
- ctx 单一解析（statusline 文件 → herdr 多源抓屏，guard/doctor 共用）；
- fail-loud 记账（真实清空/注入失败 → 强提醒；连续 N 次升级 Captain）。
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

import crew_prompt_box

FAIL_LOUD_STATE = "wake-fail-loud.json"
FAIL_LOUD_AUDIT = "wake-fail-loud.jsonl"
DEFAULT_ESCALATE_AFTER = 3
FAIL_LOUD_NOTIFY_WINDOW = 60.0
FAIL_LOUD_ESCALATE_WINDOW = 600.0
DEFAULT_CLEAR_METHODS = (("ctrl+a", "ctrl+k"), ("ctrl+u",))
# 结构不确定（schema/交叉校验/降级读屏）才允许“清空直发”；
# state_/visible_gate/rule_/preview_hint/explain_error 是硬门或检测器故障，
# 保持原“不注入/落 inbox”语义（approval/working/blocked 硬门不放宽）。
CLEARABLE_REASONS = frozenset({"degraded", "unknown"})
CLEARABLE_PREFIXES = (
    "cross_check_", "schema_", "degraded_", "agent_unknown:", "qoder_",
    "pane_unresolved", "state_seq_unavailable",
)


class PromptAdapter:
    """runtime 输入区适配器基类；调用方只依赖本接口。"""

    runtime = "claude"
    clear_methods = DEFAULT_CLEAR_METHODS

    def __init__(self, *, crew_dir: str | Path | None = None,
                 timeout: float = 5.0) -> None:
        self.crew_dir = Path(crew_dir) if crew_dir else None
        self.timeout = timeout

    # --- 判定 ---
    def get_verdict(self, target: str, *, timeout: float | None = None,
                    verdict_fn=None) -> dict:
        """返回 {verdict: empty|content|unknown|degraded, reason, evidence}。"""
        if verdict_fn is not None:
            verdict = verdict_fn(target)
        else:
            verdict = _call_verdict(
                crew_prompt_box.focused_empty_inject, target,
                timeout or self.timeout)
        if not isinstance(verdict, dict):
            return {"verdict": "unknown", "reason": "schema_not_object",
                    "evidence": {}}
        return self._normalize(verdict)

    def _normalize(self, verdict: dict) -> dict:
        return verdict

    # --- 清空 ---
    def clear_input(self, target: str, *, pane: str | None = None,
                    verify: bool = False, send_keys=None,
                    verdict_fn=None, pause=time.sleep) -> tuple[bool, dict]:
        """清空一次；返回 (cleared, meta)。meta 记录每次方法的结果。"""
        pane = pane or resolve_pane(target)
        if not pane:
            return False, {"attempts": [], "reason": "pane 不可解析"}
        attempts: list[dict] = []
        for keys in self.clear_methods:
            started = time.monotonic()
            try:
                if send_keys is not None:
                    sent = bool(send_keys(pane, keys))
                else:
                    import herdr_cli
                    herdr_cli.run(["pane", "send-keys", pane, *keys],
                                  timeout=self.timeout)
                    sent = True
                error = None
            except Exception as exc:  # noqa: BLE001 - 按键失败不阻断值守
                sent, error = False, f"{type(exc).__name__}: {exc}"
            verdict: dict = {}
            cleared = False
            if sent and verify:
                pause(0.3)
                if verdict_fn is not None:
                    verdict = verdict_fn(target)
                else:
                    verdict = self.get_verdict(target)
                if not isinstance(verdict, dict):
                    verdict = {}
                cleared = verdict.get("verdict") == "empty"
            elif sent:
                cleared = True
            attempts.append({
                "keys": "+".join(keys), "sent": sent,
                "elapsed_ms": int((time.monotonic() - started) * 1000),
                "verdict": verdict.get("verdict"),
                "reason": verdict.get("reason"), "error": error,
            })
            if cleared:
                return True, {"attempts": attempts,
                              "keys": "+".join(keys), "cleared": True}
        return False, {"attempts": attempts, "cleared": False}

    # --- ctx ---
    def read_ctx(self, target: str, *, crew_dir: str | Path | None = None,
                 pane: str = "", cwd: str = "", session: str = "",
                 now: float | None = None, source_read=None,
                 sleep=time.sleep, on_file_note=None,
                 on_failure=None) -> tuple[float | None, str, str]:
        """statusline 文件 → herdr 多源抓屏；返回 (ctx_k|None, reason, last_text)。

        guard/doctor 共用此实现：文件缺失/过期时在适配器内部回退到
        `crew_util.read_ctx_k`（recent/visible/detection），不新增第二套解析。
        """
        import crew_util
        folder = Path(crew_dir) if crew_dir else self.crew_dir
        if folder is None:
            return None, "crew_dir 缺失", ""
        ctx_k, file_note = crew_util.read_ctx_file(
            folder, pane=pane, cwd=cwd, session=session, now=now)
        if ctx_k is not None and ctx_k > 0:
            return ctx_k, "", ""
        if (file_note and file_note != "ctx 文件目录不存在"
                and on_file_note is not None):
            on_file_note(file_note)
        if not pane:
            pane = resolve_pane(target)
        if not pane:
            return None, "pane 不可解析", ""
        if source_read is None:
            source_read = _default_source_read
        ctx_k, reason, last_text = crew_util.read_ctx_k(
            pane, source_read, sleep=sleep)
        if ctx_k is None and on_failure is not None:
            on_failure(pane, reason, last_text)
        return ctx_k, reason, last_text


class ClaudePromptAdapter(PromptAdapter):
    """Claude Code：双采样判定（保持既有空输入注入口径）。"""

    runtime = "claude"


class QoderPromptAdapter(PromptAdapter):
    """Qoder：单采样；空区 cross_check_content 视为不可信（降级清空直发）。"""

    runtime = "qodercli"
    clear_methods = DEFAULT_CLEAR_METHODS

    def get_verdict(self, target: str, *, timeout: float | None = None,
                    verdict_fn=None) -> dict:
        if verdict_fn is not None:
            verdict = verdict_fn(target)
        else:
            verdict = _call_verdict(
                crew_prompt_box.prompt_box_state, target,
                timeout or self.timeout)
        if not isinstance(verdict, dict):
            return {"verdict": "unknown", "reason": "schema_not_object",
                    "evidence": {}}
        return self._normalize(verdict)

    def _normalize(self, verdict: dict) -> dict:
        """explain 区为空但可见屏判 content → 降级为不可信。

        qoder TUI 的输入框标题/状态栏/框外输出会被交叉校验误读为草稿
        （CASE guard.log `cross_check_content`）。explain 的 region_bytes 仍为 0
        说明输入区实际为空，按 degraded 走“清空一次 → 直接注入”，避免死循环。
        真草稿会以 `preview_non_empty` / `region_bytes_over` 返回 content，不受影响。
        """
        if (verdict.get("verdict") == "content"
                and verdict.get("reason") == "cross_check_content"):
            evidence = verdict.get("evidence") or {}
            region_bytes = evidence.get("region_bytes")
            if (isinstance(region_bytes, int)
                    and not isinstance(region_bytes, bool)
                    and region_bytes <= crew_prompt_box.EMPTY_REGION_MAX_BYTES):
                out = dict(verdict)
                out["verdict"] = "degraded"
                out["degraded"] = True
                out["reason"] = "qoder_cross_check_content_degraded"
                out["evidence"] = {
                    **evidence,
                    "degraded_from": "qoder_cross_check_content",
                }
                return out
        return verdict


_ADAPTERS = {
    "claude": ClaudePromptAdapter,
    "qoder": QoderPromptAdapter,
    "qodercli": QoderPromptAdapter,
}


def _call_verdict(fn, target: str, timeout: float) -> object:
    """兼容测试/旧调用方的单参数签名：优先带 timeout，TypeError 回退。"""
    try:
        return fn(target, timeout=timeout)
    except TypeError:
        return fn(target)


def clearable(verdict: dict) -> bool:
    """该判决是否可按“不确定就清空直发”处理（硬门/检测器故障不放宽）。"""
    if not isinstance(verdict, dict):
        return False
    state = str(verdict.get("verdict") or "")
    if state not in ("unknown", "degraded") and not crew_prompt_box.is_degraded(
            verdict):
        return False
    reason = str(verdict.get("reason") or "")
    if not reason or reason in CLEARABLE_REASONS:
        return True
    return reason.startswith(CLEARABLE_PREFIXES)


def adapter_kind(runtime: str | None) -> str:
    text = str(runtime or "").strip().lower()
    return "qoder" if "qoder" in text else "claude"


def adapter_for(target: str, *, crew_dir: str | Path | None = None,
                root: str | Path | None = None,
                runtime: str | None = None,
                agents: list[dict] | None = None) -> PromptAdapter:
    """按 runtime 元数据选择适配器；缺失时回退 herdr agent 元数据/Claude。"""
    resolved = str(runtime or "").strip()
    if not resolved:
        resolved = resolve_runtime(
            target, crew_dir=crew_dir, root=root, agents=agents)
    kind = adapter_kind(resolved)
    cls = _ADAPTERS.get(kind, ClaudePromptAdapter)
    return cls(crew_dir=crew_dir, timeout=5.0) if cls is not None else \
        ClaudePromptAdapter(crew_dir=crew_dir)


def resolve_runtime(target: str, *, crew_dir: str | Path | None = None,
                    root: str | Path | None = None,
                    agents: list[dict] | None = None) -> str:
    """目标 runtime：dispatch 注册表 → herdr agent 元数据 → 空（Claude）。"""
    for base in _registry_bases(crew_dir, root):
        info = _registry_entry(base, target)
        if info:
            value = str(info.get("runtime") or "").strip()
            if value:
                return value
    for agent in agents or []:
        if not isinstance(agent, dict):
            continue
        name = str(agent.get("name") or "")
        pane = str(agent.get("pane_id") or agent.get("pane") or "")
        if target and target not in (name, pane):
            continue
        return str(agent.get("agent") or agent.get("runtime") or "").strip()
    return ""


def _registry_bases(crew_dir, root) -> list[Path]:
    bases: list[Path] = []
    if crew_dir:
        path = Path(crew_dir)
        bases.extend([path, path / ".crew" / "runtime"])
    if root:
        bases.append(Path(root) / ".crew" / "runtime")
    seen: set[str] = set()
    unique = []
    for base in bases:
        key = str(base)
        if key not in seen:
            seen.add(key)
            unique.append(base)
    return unique


def _registry_entry(base: Path, target: str) -> dict | None:
    path = base / "dispatch-agents.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    info = data.get(target) if isinstance(data, dict) else None
    return info if isinstance(info, dict) else None


def resolve_pane(target: str) -> str:
    """目标名 → pane_id（复用 prompt_box 唯一解析；失败返回空串）。"""
    try:
        return crew_prompt_box._resolve_pane(  # noqa: SLF001 - 同域唯一实现
            target, agents_fn=_agents)
    except Exception:  # noqa: BLE001
        return ""


def _agents() -> list[dict]:
    import herdr_cli
    return herdr_cli.agents()


def _default_source_read(source: str, pane: str) -> str:
    import herdr_cli
    if source == "visible":
        return herdr_cli.pane_read_visible(pane, 40)
    if source == "detection":
        return herdr_cli.pane_read_detection(pane, 80)
    return herdr_cli.pane_read(pane, 80)


# --- fail-loud：真实清空/注入失败不再只写日志 ---

def record_inject_success(crew_dir: str | Path, target: str) -> None:
    """成功后清零连续失败计数（只动本目标的 fail-loud 状态）。"""
    folder = Path(crew_dir)
    path = folder / FAIL_LOUD_STATE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(data, dict) or target not in data:
        return
    data.pop(target, None)
    try:
        crew_util_atomic_json(path, data)
    except OSError:
        pass


def record_inject_failure(crew_dir: str | Path, target: str, *,
                          runtime: str = "", reason: str = "",
                          force_escalate: bool = False,
                          captain: str = "", now: float | None = None) -> dict:
    """记录一次真实失败：强提醒 + 审计；连续 ≥N 次升级 Captain。

    返回 {consecutive, escalated, notified, notification_id}。
    """
    folder = Path(crew_dir)
    folder.mkdir(parents=True, exist_ok=True)
    current = time.time() if now is None else float(now)
    path = folder / FAIL_LOUD_STATE
    data: dict = {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded
    except (OSError, ValueError):
        data = {}
    row = data.get(target) if isinstance(data.get(target), dict) else {}
    consecutive = int(row.get("consecutive") or 0) + 1
    last_notified = float(row.get("last_notified_at") or 0)
    last_escalated = float(row.get("escalated_at") or 0)
    notified = False
    if current - last_notified >= FAIL_LOUD_NOTIFY_WINDOW:
        notified = _notify(
            f"P0 注入失败（{target}）",
            f"{runtime or 'unknown'} 连续 {consecutive} 次"
            f"（{reason or '未知原因'}）；已保留重试与 inbox。")
        if notified:
            last_notified = current
    escalated = bool(
        (force_escalate or consecutive >= DEFAULT_ESCALATE_AFTER)
        and current - last_escalated >= FAIL_LOUD_ESCALATE_WINDOW)
    notification_id = ""
    if escalated:
        notification_id = _write_captain_notification(
            folder, captain or target, target, reason, current)
        last_escalated = current
        _notify(
            "P0 注入失败升级 Captain",
            f"{target} 连续 {consecutive} 次无法清空/注入"
            f"（{reason or '未知原因'}）；已写 ack 通知。")
    row.update({
        "consecutive": consecutive,
        "runtime": runtime or row.get("runtime") or "",
        "last_reason": reason,
        "last_at": current,
        "last_notified_at": last_notified,
        "escalated_at": last_escalated,
        "escalate_to": "captain" if escalated else row.get("escalate_to", ""),
    })
    data[target] = row
    try:
        crew_util_atomic_json(path, data)
    except OSError:
        pass
    _append_audit(folder, {
        "ts": _iso(current),
        "target": target,
        "runtime": runtime or "",
        "reason": reason,
        "consecutive": consecutive,
        "escalated_to": "captain" if escalated else "",
        "notification_id": notification_id,
        "notified": notified,
    })
    return {"consecutive": consecutive, "escalated": escalated,
            "notified": notified, "notification_id": notification_id}


def failure_state(crew_dir: str | Path, target: str) -> dict:
    try:
        data = json.loads((Path(crew_dir) / FAIL_LOUD_STATE)
                          .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    row = data.get(target) if isinstance(data, dict) else None
    return dict(row) if isinstance(row, dict) else {}


def _notify(title: str, body: str) -> bool:
    if os.environ.get("HERDR_ENV") != "1":
        return False
    try:
        import subprocess
        proc = subprocess.run(
            ["herdr", "notification", "show", title, "--body", body],
            check=False, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=5)
        return proc.returncode == 0
    except Exception:  # noqa: BLE001 - 通知失败不阻断业务
        return False


def _write_captain_notification(folder: Path, target: str, failed: str,
                                reason: str, now: float) -> str:
    """升级 Captain：落 helm/captain inbox 的 ack 通知（幂等）。"""
    message = (f"P0 注入失败升级：{failed} 连续多轮无法清空/注入"
               f"（{reason or '未知原因'}）。已保留重试与 wake-file，请人工处置。")
    ident = "notify-wakefail-" + hashlib.sha256(
        f"{target}|{failed}|{reason}".encode("utf-8")).hexdigest()[:16]
    path = folder / "inbox" / f"{ident}.json"
    if path.exists():
        return ident
    payload = {
        "kind": "notification",
        "notification_id": ident,
        "from": "crew_prompt_adapters",
        "from_agent": "guard",
        "target": target,
        "ts": _iso(now),
        "message": message,
        "receipt_required": True,
        "status": "pending",
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        crew_util_atomic_json(path, payload)
    except OSError:
        return ""
    return ident


def _append_audit(folder: Path, row: dict) -> None:
    try:
        path = folder / FAIL_LOUD_AUDIT
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _iso(now: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(now, tz=timezone.utc).isoformat().replace(
        "+00:00", "Z")


def crew_util_atomic_json(path: Path, data) -> None:
    """原子写 JSON；延迟导入 crew_util 保持模块可独立测试。"""
    import crew_util
    crew_util.atomic_write_json(path, data)
