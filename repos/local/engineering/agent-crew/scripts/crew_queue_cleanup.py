#!/usr/bin/env python3
"""prompt-queue 残留与失效 dispatch 登记的安全核销（T164/FB-105）。

设计见 `docs/evidence/t164/design.md`。默认 dry-run；`--apply` 才归档队列文件、
删除失效 dispatch 登记并追写审计日志。安全闸（任一不满足即跳过、不动）：

- agent 不在 herdr `agent list`，且 registry 的 pane 不在 `pane list`；
- role 不是 helm（总舵生命周期归 crew-reaper 既有对账）；
- 没有由存活 owner 持有的 `.inflight-*`（正在投递不打断）；
- 队列 JSON 结构合法，且每条消息要么已过期（>3600s），要么已有同工位、同 task
  且不早于消息时间的回执（旧回执/缺 ts 不算）。

职责边界：只处理 `<crew-dir>/prompt-queue/*` 与 `dispatch-agents.json` 的失效
登记；不调用 git、不碰业务数据、不关闭任何 pane/tab。判定层不写盘，执行层
只在 `--apply` 下动作。
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True  # 不在项目 scripts/ 留 __pycache__
sys.path.insert(0, str(Path(__file__).resolve().parent))
import crew_util  # noqa: E402  # 锁/原子写唯一实现

QUEUE_SUBDIR = "prompt-queue"
REGISTRY_NAME = "dispatch-agents.json"
AUDIT_NAME = "queue-cleanup.log.jsonl"
ARCHIVE_PREFIX = "_stale-queue-"
_DISPATCH_CACHE = None


class QueueCleanupError(RuntimeError):
    """数据/参数/I/O 错误；入口映射 rc=1。"""


class QueueCleanupBusy(QueueCleanupError):
    """registry 锁被占用；入口映射 rc=3，且零动作。"""


# ---------------------------------------------------------------------------
# 共享常量（复用 dispatch 唯一实现，不复制第二份阈值/租约逻辑）
# ---------------------------------------------------------------------------

def _dispatch_api():
    global _DISPATCH_CACHE
    if _DISPATCH_CACHE is None:
        path = Path(__file__).resolve().with_name("dispatch.py")
        spec = importlib.util.spec_from_file_location(
            "dispatch_queue_shared", path)
        if spec is None or spec.loader is None:  # pragma: no cover - 安装损坏
            raise QueueCleanupError(f"无法加载 dispatch.py：{path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules.setdefault("dispatch_queue_shared", module)
        spec.loader.exec_module(module)
        _DISPATCH_CACHE = module
    return _DISPATCH_CACHE


# ---------------------------------------------------------------------------
# 采集层：只读
# ---------------------------------------------------------------------------

def read_receipts(crew_dir: Path) -> list[dict]:
    """读取 `<crew-dir>/inbox/*.json`；损坏/非对象回执忽略（不影响判定）。"""
    receipts: list[dict] = []
    try:
        paths = sorted((Path(crew_dir) / "inbox").glob("*.json"))
    except OSError:
        return receipts
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            receipts.append(data)
    return receipts


def queue_files(crew_dir: Path) -> tuple[dict[str, list[Path]],
                                        dict[str, list[Path]]]:
    """返回 (队列文件, 锁文件)，均按 agent 名分组；读取失败返回空。"""
    files: dict[str, list[Path]] = {}
    locks: dict[str, list[Path]] = {}
    base = Path(crew_dir) / QUEUE_SUBDIR
    try:
        entries = sorted(base.iterdir())
    except OSError:
        return files, locks
    for path in entries:
        if not path.is_file():
            continue
        name = path.name
        if ".json.inflight-" in name:
            agent = name.split(".json.inflight-", 1)[0]
            files.setdefault(agent, []).append(path)
        elif name.endswith(".json"):
            files.setdefault(name[:-5], []).append(path)
        elif name.endswith(".lock"):
            locks.setdefault(name[:-5], []).append(path)
    return files, locks


def _is_inflight(path: Path) -> bool:
    return ".json.inflight-" in path.name


def _load_messages(path: Path) -> tuple[list[dict], str]:
    """读队列文件；损坏或结构非法返回错误串（转人工），空队列返回空列表。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [], f"corrupt: {exc}"
    if not isinstance(data, dict):
        return [], "invalid: 队列文件不是 JSON 对象"
    messages = data.get("messages")
    if not isinstance(messages, list):
        return [], "invalid: messages 不是数组"
    valid: list[dict] = []
    for item in messages:
        if not isinstance(item, dict) or not item.get("message"):
            return [], "invalid: messages 项缺少 message"
        valid.append(item)
    return valid, ""


def _read_registry(crew_dir: Path) -> dict:
    path = Path(crew_dir) / REGISTRY_NAME
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise QueueCleanupError(f"dispatch 注册表读取失败：{path}：{exc}") from exc
    if not isinstance(data, dict):
        raise QueueCleanupError(f"dispatch 注册表格式非法：{path}")
    return data


# ---------------------------------------------------------------------------
# 判定层：纯判定，不写盘
# ---------------------------------------------------------------------------

def _receipt_matches(agent: str, task: str, message_ts: float,
                     receipts: list[dict], api) -> bool:
    """同工位、同 task 且回执不早于消息的回执才算「对应任务已有回执」。

    时间约束防止旧回执（如 30 天前同 task）把新排队的消息误判为已完成；
    回执 `ts` 缺失/不可解析按不满足处理（保守跳过，交过期后清理）。
    """
    for receipt in receipts:
        if (str(receipt.get("from") or "") != agent
                or str(receipt.get("task") or "") != task):
            continue
        receipt_ts = api.parse_iso_ts(receipt.get("ts"))
        if receipt_ts is None or receipt_ts < message_ts:
            continue
        return True
    return False


def _message_satisfied(message: dict, path: Path, agent: str,
                       receipts: list[dict], now: float, max_age: float,
                       api) -> bool:
    ts = api.parse_iso_ts(message.get("ts"))
    if ts is None:
        try:
            ts = path.stat().st_mtime
        except OSError:
            ts = now
    if now - ts > max_age:
        return True
    task = str(message.get("task") or "").strip()
    return bool(task) and _receipt_matches(agent, task, ts, receipts, api)


def _judge_agent(name: str, info: dict, files: list[Path],
                 locks: list[Path], agents: set[str], panes: set[str],
                 receipts: list[dict], now: float, max_age: float,
                 api) -> tuple[str, str, object]:
    role = str(info.get("role") or "").strip().lower()
    pane = str(info.get("pane") or "").strip()
    if name in agents:
        return "skip", "live-agent", "agent 仍在 herdr agent list（在跑/待派）"
    if pane and pane in panes:
        return "skip", "live-pane", "registry pane 仍在 herdr pane list（工位存活）"
    if role == "helm":
        return "skip", "helm", "helm 生命周期由总舵对账处理"
    claimed = [path for path in files
               if _is_inflight(path) and api._inflight_claimed(path, now)]
    if claimed:
        return "skip", "inflight-claimed", (
            f"inflight 由存活 owner 持有：{claimed[0].name}")
    messages: list[tuple[dict, Path]] = []
    for path in files:
        items, error = _load_messages(path)
        if error:
            return "skip", "corrupt-queue", (
                f"队列文件不可安全解析：{path.name}（{error}）")
        messages.extend((item, path) for item in items)
    for message, path in messages:
        if not _message_satisfied(message, path, name, receipts, now,
                                  max_age, api):
            task = str(message.get("task") or "?")
            return "skip", "fresh-pending", (
                f"新鲜消息无同工位同 task 回执（task={task}）")
    return "candidate", "", {
        "agent": name,
        "role": role,
        "pane": pane,
        "files": [path.name for path in files],
        "locks": [path.name for path in locks],
        "registry": bool(info),
        "startedAt": str(info.get("startedAt") or ""),
    }


def plan_cleanup(crew_dir: Path, snapshot: dict, registry: dict | None,
                 receipts: list[dict], *, now: float | None = None) -> dict:
    """判定候选与跳过项；输入同一时刻事实，不做任何写操作。"""
    now = time.time() if now is None else now
    api = _dispatch_api()
    max_age = float(api.PROMPT_QUEUE_MAX_AGE_SECONDS)
    agents = {
        str(item.get("name"))
        for item in (snapshot.get("agents") or []) if isinstance(item, dict)
        and item.get("name")
    }
    panes = {
        str(item.get("pane_id"))
        for item in (snapshot.get("panes") or []) if isinstance(item, dict)
        and item.get("pane_id")
    }
    files, locks = queue_files(crew_dir)
    names = set(files) | set(locks)
    for name, info in (registry or {}).items():
        if (isinstance(info, dict)
                and str(info.get("role") or "").strip().lower() != "helm"):
            names.add(str(name))
    candidates: list[dict] = []
    skipped: list[dict] = []
    for name in sorted(names):
        raw = registry.get(name) if isinstance(registry, dict) else None
        info = raw if isinstance(raw, dict) else {}
        verdict, code, detail = _judge_agent(
            name, info, files.get(name, []), locks.get(name, []),
            agents, panes, receipts, now, max_age, api)
        if verdict == "candidate":
            candidates.append(detail)
        else:
            skipped.append({"agent": name, "code": code,
                            "reason": str(detail)})
    return {"candidates": candidates, "skipped": skipped}


# ---------------------------------------------------------------------------
# 执行层：仅 --apply 调用
# ---------------------------------------------------------------------------

def _archive_dir(crew_dir: Path, now: float) -> Path:
    stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%Y%m%d")
    base = Path(crew_dir) / f"{ARCHIVE_PREFIX}{stamp}"
    if not base.exists():
        return base
    index = 2
    while (Path(crew_dir) / f"{ARCHIVE_PREFIX}{stamp}-{index}").exists():
        index += 1
    return Path(crew_dir) / f"{ARCHIVE_PREFIX}{stamp}-{index}"


def _unique_target(target: Path) -> Path:
    if not target.exists():
        return target
    index = 2
    while True:
        candidate = target.with_name(f"{target.name}.{index}")
        if not candidate.exists():
            return candidate
        index += 1


def _open_queue_lock(lock_path: Path):
    """非阻塞取单个队列锁；锁忙抛 BlockingIOError，其它 I/O 错误照常抛 OSError。"""
    handle = lock_path.open("a+", encoding="utf-8")
    try:
        crew_util.flock(handle, blocking=False)
    except BaseException:
        handle.close()
        raise
    return handle


def _archive_files(files: list[Path], archive_dir: Path,
                   moved: list[str]) -> None:
    """逐个归档；成功移动的文件追加到 moved（失败时调用方可上报已移动部分）。"""
    for path in files:
        if not path.is_file():
            continue
        archive_dir.mkdir(parents=True, exist_ok=True)
        target = _unique_target(archive_dir / path.name)
        try:
            os.replace(path, target)
        except OSError as exc:
            raise OSError(f"归档 {path.name} 失败：{exc}") from exc
        moved.append(target.name)


def _apply_candidates(crew_dir: Path, candidates: list[dict],
                      archive_dir: Path) -> list[dict]:
    """逐候选归档；目录准备失败抛 QueueCleanupError（零动作），
    锁忙与归档/删锁失败按候选分型上报，不丢已移动文件。"""
    actions: list[dict] = []
    for item in candidates:
        agent = str(item["agent"])
        lock_path = Path(crew_dir) / QUEUE_SUBDIR / f"{agent}.lock"
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise QueueCleanupError(
                f"队列目录准备失败：{lock_path.parent}：{exc}") from exc
        files = [Path(crew_dir) / QUEUE_SUBDIR / name
                 for name in item.get("files") or []]
        try:
            handle = _open_queue_lock(lock_path)
        except BlockingIOError as exc:
            actions.append({"agent": agent, "result": "skipped",
                            "reason": f"队列锁忙：{exc}", "files": [],
                            "registry": "kept"})
            continue
        except OSError as exc:
            actions.append({"agent": agent, "result": "failed",
                            "reason": f"队列锁打开/加锁失败：{exc}", "files": [],
                            "registry": "kept"})
            continue
        moved: list[str] = []
        try:
            _archive_files(files, archive_dir, moved)
            try:
                lock_path.unlink(missing_ok=True)
            except OSError as exc:
                raise OSError(f"删除锁文件 {lock_path.name} 失败：{exc}") from exc
        except OSError as exc:
            actions.append({"agent": agent, "result": "failed",
                            "reason": f"归档/删除失败：{exc}", "files": moved,
                            "registry": "kept"})
            continue
        finally:
            crew_util.funlock(handle)
            handle.close()
        actions.append({"agent": agent, "result": "archived",
                        "files": moved, "registry": "kept"})
    return actions


def _same_record(item: dict, info: dict) -> bool:
    return (str(info.get("pane") or "") == str(item.get("pane") or "")
            and str(info.get("startedAt") or "")
            == str(item.get("startedAt") or ""))


def _apply_registry(crew_dir: Path, candidates: list[dict],
                    actions: list[dict], current: dict) -> bool:
    by_agent = {action["agent"]: action for action in actions}
    removed = False
    for item in candidates:
        agent = str(item["agent"])
        action = by_agent.get(agent)
        if action is None or action["result"] != "archived":
            continue
        info = current.get(agent)
        if not isinstance(info, dict):
            action["registry"] = "absent"
            continue
        if not _same_record(item, info):
            action["registry"] = "changed"
            continue
        current.pop(agent, None)
        action["registry"] = "removed"
        removed = True
    return removed


def _append_audit(crew_dir: Path, record: dict) -> None:
    path = Path(crew_dir) / AUDIT_NAME
    try:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        raise QueueCleanupError(f"审计日志写入失败：{path}：{exc}") from exc


def _acquire_registry_lock(crew_dir: Path):
    """非阻塞取 registry 锁；只把锁忙映射为 Busy，其它 I/O 错误照常报错。"""
    path = Path(crew_dir) / "registry.lock"
    try:
        handle = path.open("a+", encoding="utf-8")
    except OSError as exc:
        raise QueueCleanupError(
            f"无法打开 registry 锁文件：{path}：{exc}") from exc
    try:
        crew_util.flock(handle, blocking=False)
    except BlockingIOError as exc:
        handle.close()
        raise QueueCleanupBusy(
            f"registry 锁忙，未做任何动作（稍后重试）：{exc}") from exc
    except OSError as exc:
        handle.close()
        raise QueueCleanupError(f"registry 加锁失败：{exc}") from exc
    return handle


def apply_cleanup(crew_dir: Path, plan: dict, *,
                  now: float | None = None) -> dict:
    """归档候选队列、删除失效登记并追写审计；registry 锁忙抛 Busy，
    队列目录准备失败抛 QueueCleanupError（均零动作）。"""
    crew_dir = Path(crew_dir)
    now = time.time() if now is None else now
    candidates = plan.get("candidates") or []
    if not candidates:
        return {"archive": None, "actions": []}
    handle = _acquire_registry_lock(crew_dir)
    try:
        current = _read_registry(crew_dir)
        archive_dir = _archive_dir(crew_dir, now)
        actions = _apply_candidates(crew_dir, candidates, archive_dir)
        if _apply_registry(crew_dir, candidates, actions, current):
            crew_util.atomic_write_json(crew_dir / REGISTRY_NAME, current)
        archived = sum(len(action.get("files") or []) for action in actions)
        archive_name = archive_dir.name if archived else None
        _append_audit(crew_dir, {
            "ts": crew_util.utc_now(),
            "applied": True,
            "archive": archive_name,
            "actions": actions,
            "skipped": plan.get("skipped") or [],
        })
    finally:
        crew_util.funlock(handle)
        handle.close()
    return {"archive": archive_name, "actions": actions}


def run(crew_dir: Path, snapshot: dict, registry: dict | None, *,
        apply: bool = False, now: float | None = None) -> dict:
    """采集→判定→（可选）执行；返回统一 payload 供入口输出。"""
    crew_dir = Path(crew_dir)
    now = time.time() if now is None else now
    plan = plan_cleanup(crew_dir, snapshot, registry,
                        read_receipts(crew_dir), now=now)
    payload = {"applied": bool(apply), "archive": None,
               "actions": [], **plan}
    if apply and plan["candidates"]:
        payload.update(apply_cleanup(crew_dir, plan, now=now))
    return payload


_REGISTRY_LABEL = {
    "removed": "删除",
    "kept": "保留",
    "changed": "保留（登记已变化）",
    "absent": "无",
}


def _format_action(item: dict, action: dict) -> str:
    result = action.get("result")
    if result == "skipped":
        reason = action.get("reason") or "未执行"
        return f"- 跳过 {item['agent']}：{reason}"
    if result == "failed":
        reason = action.get("reason") or "未完成"
        moved = "、".join(action.get("files") or []) or "无"
        return f"- 失败 {item['agent']}：{reason}；已归档 {moved}"
    files = "、".join(action.get("files") or []) or "（仅失效登记）"
    registry = _REGISTRY_LABEL.get(
        str(action.get("registry") or ""), "保留")
    return f"- 归档 {item['agent']}：{files}；registry={registry}"


def format_report(payload: dict) -> str:
    """人类可读报告（apply 按 actions 实际结果渲染，dry-run 按候选）。"""
    applied = bool(payload.get("applied"))
    candidates = payload.get("candidates") or []
    skipped = payload.get("skipped") or []
    lines = [
        f"队列清理（{'apply' if applied else 'dry-run'}）："
        f"候选 {len(candidates)}，跳过 {len(skipped)}"
    ]
    if payload.get("archive"):
        lines.append(f"归档目录：{payload['archive']}")
    if applied:
        by_agent = {
            str(action.get("agent")): action
            for action in payload.get("actions") or []
        }
        for item in candidates:
            action = by_agent.get(str(item["agent"]))
            if action is not None:
                lines.append(_format_action(item, action))
    else:
        for item in candidates:
            files = "、".join(item.get("files") or []) or "（仅失效登记）"
            registry = "删除" if item.get("registry") else "无"
            lines.append(
                f"- 将归档 {item['agent']}：{files}；registry={registry}")
    for item in skipped:
        lines.append(f"- 跳过 {item['agent']}：{item['reason']}")
    if not candidates:
        lines.append("无候选，零动作。")
    return "\n".join(lines)
