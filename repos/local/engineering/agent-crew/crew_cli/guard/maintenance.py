"""Guard 值守 mixin：maintenance 职责（自 crew-guard 迁入）。"""

from __future__ import annotations

import hashlib
import json
import os

from ..core import capacity as crew_capacity
from ..core import gitops as crew_gitops
from ..core import util as crew_util
from ..core.identity import pick_registry_helm
from . import wake_digest as guard_wake_digest
from .constants import (
    DEFAULT_CTX_ALERT_ARCHIVE_LINES,
    DEFAULT_GUARD_LOG_KEEP_MB,
    DEFAULT_GUARD_LOG_MAX_MB,
    DEFAULT_STATE_TTL_HOURS,
    DEFAULT_WAKE_TTL_SECONDS,
    GUARD_LOG_LOCK_FILE,
    REAPER_EVERY_ROUNDS,
    STATE_PRUNE_EVERY_ROUNDS,
    WAKE_FILE_NAME,
    WAKE_GENERATED_RE,
    WRITE_INTERVAL_SECONDS,
    utc_now,
)
from .helpers import (
    parse_iso_ts,
    parse_wake_generated_at,
    wake_expired,
)
from .runtime import (
    atomic_write_json,
    atomic_write_text,
    prune_runtime_state,
    rotate_log_locked,
    run_reaper_apply,
)


class MaintenanceMixin:
    def _helm_has_pending_ask(self, helm_agent: dict, now: float) -> bool:
        return bool(self._detect_stuck([helm_agent], now))

    def _periodic_write(self, now: float) -> None:
        if self.last_write_at is not None and now - self.last_write_at < WRITE_INTERVAL_SECONDS:
            return
        self.last_write_at = now
        try:
            code, output = self.run_status(self.root, "--write")
        except Exception as exc:  # noqa: BLE001 - 值守不能因刷新失败崩溃
            self.log(f"plan-status --write 失败：{type(exc).__name__}: {exc}")
            return
        if code != 0:
            self.log(f"plan-status --write 退出码 {code}：{output}")
        elif "建议交接时 --rotate" in output:
            self.log(f"plan-status --write 体量告警：{output}")

    def _sync_handoff_registry(self) -> None:  # noqa: C901
        """T204-C：done 后 registry 前进而 handoff 仍旧 → guard 单写者自愈。

        只在 phase=done/result=ok 时生效；连续 ≥2 轮观察到 registry 唯一最新
        helm 与 handoff.new 不一致，才把 handoff 改写为 registry 权威，避免
        瞬时竞态。dispatch.start 仍只写 registry，handoff 由本方法下一轮同步，
        保持 handoff 单写者。
        """
        try:
            state = self._read_handoff()
        except Exception:  # noqa: BLE001 - 自愈失败不影响值守
            return
        if state.get("phase") != "done" or state.get("result") != "ok":
            self.handoff_stale_rounds = 0
            return
        try:
            registry = self._dispatch_registry()
        except Exception:  # noqa: BLE001
            return
        pass
        registry_helm, _note = pick_registry_helm(registry)
        if registry_helm is None:
            self.handoff_stale_rounds = 0
            return
        handoff_new = str(state.get("new") or "").strip()
        if registry_helm.name == handoff_new:
            self.handoff_stale_rounds = 0
            return
        self.handoff_stale_rounds += 1
        if self.handoff_stale_rounds < 2:
            self.log(
                f"handoff stale 观察：registry={registry_helm.name} "
                f"与 handoff.new={handoff_new or '(空)'} 不一致"
                f"（连续 {self.handoff_stale_rounds} 轮，暂不改写）")
            return
        # P1-1：newTab 必须显式写空（不能沿用旧 helm 的 tab），唯一匹配时再填；
        # newPane 缺失时同样留空，由读侧回退 agent/pane list。
        updates: dict[str, object] = {
            "new": registry_helm.name,
            "time": utc_now(),
            "newPane": str(registry_helm.info.get("pane") or "").strip(),
            "newTab": "",
        }
        try:
            matches = [a for a in self.list_agents()
                       if str(a.get("name") or "") == registry_helm.name]
            if len(matches) == 1:
                tab_id = str(matches[0].get("tab_id") or "").strip()
                if tab_id:
                    updates["newTab"] = tab_id
                agent_pane = str(matches[0].get("pane_id") or "").strip()
                if not updates["newPane"] and agent_pane:
                    updates["newPane"] = agent_pane
        except Exception:  # noqa: BLE001, S110
            pass
        self._write_handoff(**updates)
        self.log(
            f"handoff 自愈：registry 权威 {registry_helm.name}"
            f"（原 handoff.new={handoff_new or '(空)'}）")
        self.handoff_stale_rounds = 0

    def _maybe_run_reaper(self) -> None:
        """D-7：按固定轮次间隔调用 `crew-reaper.py --apply --json`。

        脚本不存在/退出非 0/异常只记 guard.log，不阻断值守、不影响待办与叫醒。
        """
        self.reaper_rounds += 1
        if self.reaper_rounds % REAPER_EVERY_ROUNDS != 0:
            return
        runner = self.run_reaper or run_reaper_apply
        try:
            code, output = runner(self.root, self.crew_dir)
        except Exception as exc:  # noqa: BLE001 - 周期回收失败不影响值守
            self.log(f"周期回收调用异常：{type(exc).__name__}: {exc}（不阻断值守）")
            return
        detail = " / ".join(line.strip() for line in output.splitlines()
                            if line.strip())[:300]
        if code == 0:
            self.log(f"周期回收完成：{detail or 'ok'}")
        elif code < 0:
            self.log(f"周期回收跳过：{detail or '脚本不可用'}")
        else:
            self.log(f"周期回收失败（退出码 {code}）：{detail or '无输出'}"
                     "（不阻断值守）")

    def _maintain_runtime(self, guard_cfg: dict, now: float) -> None:
        """T227：每轮检查日志体量；每 N 轮清理过期状态（失败只记日志）。"""
        self._maybe_rotate_log(guard_cfg)
        self.state_prune_rounds += 1
        if (self.state_prune_rounds == 1
                or self.state_prune_rounds % STATE_PRUNE_EVERY_ROUNDS == 0):
            self._prune_runtime_state_files(guard_cfg, now)

    def _maybe_rotate_log(self, guard_cfg: dict) -> None:
        """T227：>logMaxMB 时删最早部分、保留最新 logKeepMB，不生成备份。"""
        path = self.crew_dir / "guard.log"
        if not path.exists():
            return
        max_mb = int(guard_cfg.get("logMaxMB") or DEFAULT_GUARD_LOG_MAX_MB)
        keep_mb = int(guard_cfg.get("logKeepMB") or DEFAULT_GUARD_LOG_KEEP_MB)
        max_bytes = max(1, max_mb) * 1024 * 1024
        keep_bytes = max(0, min(keep_mb, max_mb)) * 1024 * 1024
        lock = self.crew_dir / GUARD_LOG_LOCK_FILE
        try:
            with crew_util.file_lock(lock, blocking=True):
                info = rotate_log_locked(
                    path, max_bytes, keep_bytes, stamp=utc_now())
        except OSError as exc:  # noqa: BLE001 - 轮转失败不阻断值守
            self.log(f"guard.log 轮转失败：{type(exc).__name__}: {exc}")
            return
        if info:
            self.log(
                f"guard.log 轮转完成：{info['before']} → {info['after']} 字节"
                f"（删除最早 {info['removed']} 字节，无备份）")

    def _prune_runtime_state_files(self, guard_cfg: dict, now: float) -> None:
        """T227：状态文件 TTL/份数清理（只动已知前缀，活跃文件按 mtime 保护）。"""
        ttl_seconds = int(
            guard_cfg.get("stateTtlHours") or DEFAULT_STATE_TTL_HOURS) * 3600
        max_lines = int(guard_cfg.get("ctxAlertArchiveMaxLines")
                        or DEFAULT_CTX_ALERT_ARCHIVE_LINES)
        try:
            result = prune_runtime_state(
                self.crew_dir, now, ttl_seconds, max_lines)
        except Exception as exc:  # noqa: BLE001 - 清理失败不影响值守
            self.log(f"状态清理异常：{type(exc).__name__}: {exc}")
            return
        removed, trimmed = result["removed"], result["trimmed"]
        if removed or trimmed:
            parts = []
            if removed:
                parts.append(f"删除 {len(removed)} 项（{'；'.join(removed)}）")
            if trimmed:
                parts.append(f"裁剪 {'；'.join(trimmed)}")
            self.log("状态清理：" + "，".join(parts))

    def _freshness_note(self) -> str:
        """看板新鲜时返回空串（T86：不写「看板新鲜」噪声），仅过期/失败入正文。"""
        try:
            code, output = self.run_status(self.root, "--check-fresh")
        except Exception as exc:  # noqa: BLE001
            return f"--check-fresh 失败：{type(exc).__name__}: {exc}"
        if code == 0:
            return ""
        detail = " / ".join(line for line in output.splitlines()[:3] if line.strip())
        return f"看板已过期（--check-fresh）{('：' + detail) if detail else ''}"

    def _write_wake_file(self, message: str) -> None:
        parts = self._round_wake_file_parts
        if parts is not None:
            if message not in parts:
                parts.append(message)
            body = (guard_wake_digest.merge(parts) if len(parts) > 1
                    else message)
        else:
            body = message
        atomic_write_text(
            self.crew_dir / WAKE_FILE_NAME,
            f"generated_at: {utc_now()}\n{body}\n",
        )

    def _worker_closed_since(self, worker: str, since: float | None) -> bool | None:
        """T278/RC4：agent-log 最近一条 close(result=ok) 是否在当前任务起点之后。

        状态来源＝`<crew-dir>/agent-log.jsonl`（dispatch close 真源）；
        True=已关闭，False=当前任务未见成功 close，None=日志不可读（失败回退到
        回执/游标判定，不据此丢弃提醒）。
        """
        try:
            lines = (self.crew_dir / "agent-log.jsonl").read_text(
                encoding="utf-8").splitlines()
        except OSError:
            return None
        for line in reversed(lines):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if str(row.get("agent") or "") != worker:
                continue
            if row.get("action") != "close" or row.get("result") != "ok":
                continue
            ts = parse_iso_ts(row.get("ts"))
            if since is None or ts is None or ts >= since:
                return True
            return False
        return False

    @staticmethod
    def _unconsumed_receipt_woken(receipt_ids: list[str], woken) -> bool:
        for rid in receipt_ids:
            for key in (f"receipt|{rid}", f"receipt:{rid}"):
                entry = woken.get(key) if isinstance(woken, dict) else None
                if isinstance(entry, dict) and entry.get("done"):
                    return True
        return False

    @staticmethod
    def _receipt_item_delivered(raw: dict, wanted: set[str]) -> bool:
        if str(raw.get("scope") or "") != "receipt":
            return False
        if str(raw.get("event_id") or "") not in wanted:
            return False
        outcome = str(raw.get("delivered_outcome") or "")
        return (float(raw.get("delivered_at") or 0) > 0
                or raw.get("phase") in ("resolved", "superseded")
                and outcome in ("delivered", "episode", "probe-delivered",
                                "notify", "inbox"))

    def _receipt_wake_delivered(self, receipt_ids: list[str]) -> bool | None:
        """T278/RC4：回执是否已由其它通道（crew-msg/unconsumed/guard-main）唤醒。

        状态来源＝wake-state.json 的 scope=receipt 项（delivered_at/终态交付）
        + 内存 `unconsumed_woken` 的 `receipt|<id>` done 记账；None=状态仓不可读
        （失败回退到回执标读/送达字段/close 判定）。
        """
        if not receipt_ids:
            return False
        woken = getattr(self, "unconsumed_woken", None) or {}
        if self._unconsumed_receipt_woken(receipt_ids, woken):
            return True
        path = self.crew_dir / "wake-state.json"
        if not path.is_file():
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, dict):
            return None
        wanted = {f"receipt:{rid}" for rid in receipt_ids}
        return any(isinstance(raw, dict)
                   and self._receipt_item_delivered(raw, wanted)
                   for raw in items.values())

    @staticmethod
    def _receipt_direct_delivered(receipt: dict) -> bool:
        """回执投递字段表明已直接推给总舵（非仅通知/inbox 落盘）。"""
        return str(receipt.get("delivery") or "") in ("herdr", "http", "queue")

    def _edge_consumed_state(self, edge: dict) -> bool | None:  # noqa: C901
        """该完成边沿是否已消费/已关闭/已由其它通道唤醒（T140 + T278/RC4）。

        可复算状态来源（按优先级）：
        1. agent-log close(result=ok) 时间 ≥ 任务起点 → 工位已关闭；
        2. 相关回执已被其它唤醒通道交付（wake-state receipt 项/unconsumed_woken）
           或回执投递字段为直接推送（herdr/http/queue）；
        3. 现有 inbox-read-cursor.json 已读游标（全部相关回执已标读）。
        True=已消费（不再叫醒），False=未消费/已有回执待核收，None=无法判定
        （无任务起点且仅有已读历史回执；保留排队待可判定）。日志/状态仓不可读时
        回退到下一来源，不静默当作已消费。
        """
        worker = str(edge.get("worker") or "").strip()
        if not worker:
            return None
        start = self._worker_task_starts({worker}).get(worker)
        queued = edge.get("queuedAt")
        since = start if start is not None else (
            float(queued) if isinstance(queued, (int, float)) and queued else None)
        if self._worker_closed_since(worker, since) is True:
            return True
        receipts = [receipt for receipt in self._inbox_receipts()
                    if str(receipt.get("from") or "") == worker]
        read_ids = self._read_cursor_ids()
        if start is None:
            if not receipts:
                return False
            ids = [str(r.get("receipt_id") or "") for r in receipts]
            if self._receipt_wake_delivered(ids) is True:
                return True
            if any(self._receipt_direct_delivered(r) for r in receipts):
                return True
            if any(str(r.get("receipt_id") or "") not in read_ids for r in receipts):
                return False
            return None
        relevant: list[dict] = []
        for receipt in receipts:
            ts = parse_iso_ts(receipt.get("ts"))
            if ts is not None and ts < start:
                continue
            relevant.append(receipt)
        if not relevant:
            return False  # 本任务无回执 → 未消费，照常提醒核收
        ids = [str(r.get("receipt_id") or "") for r in relevant]
        if all(rid in read_ids for rid in ids):
            return True
        if self._receipt_wake_delivered(ids) is True:
            return True
        return any(self._receipt_direct_delivered(r) for r in relevant)

    def _wake_delivered(self, outcome: str) -> bool:
        """叫醒是否真正送达：统一 inject，必须注入成功。"""
        return outcome == "prompt"

    def _project_identity(self) -> str:
        try:
            cfg_path = self.root / ".crew" / "orchestration.json"
            if not cfg_path.is_file():
                cfg_path = self.root / ".planning" / "orchestration.json"
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self.root.name
        project_id = (str(data.get("projectId") or "").strip()
                      if isinstance(data, dict) else "")
        return project_id or self.root.name

    @staticmethod
    def _notification_ident(source: str, target: str, message: str,
                            receipt_required: bool = False) -> str:
        """与 dispatch.notification_id_for 同口径：同来源/目标/正文幂等。"""
        material = "\x1f".join(
            [source, target, message, "1" if receipt_required else "0"])
        return "notify-" + hashlib.sha256(
            material.encode("utf-8")).hexdigest()[:16]

    def _write_notification(self, message: str,
                            *, receipt_required: bool = False) -> tuple[str, str]:
        """按 dispatch notify 契约落 pending 通知（kind=notification/notification_id）。

        同来源/目标/正文幂等：文件已存在即 dedup；收件方 `notify --ack <id>`
        可标记 processed，形成可闭环的未处理口径。
        """
        project = self._project_identity()
        source = f"{project}:guard"
        ident = self._notification_ident(
            source, self.helm, message, receipt_required)
        path = self.crew_dir / "inbox" / f"{ident}.json"
        if path.exists():
            return "dedup", ident
        payload = {
            "kind": "notification",
            "notification_id": ident,
            "from": source,
            "from_project": project,
            "from_agent": "guard",
            "from_root": str(self.root),
            "target": self.helm,
            "target_project": str(self.root),
            "target_inbox": str(self.crew_dir / "inbox"),
            "ts": utc_now(),
            "message": message,
            "receipt_required": bool(receipt_required),
            "status": "pending",
        }
        try:
            atomic_write_json(path, payload)
        except OSError as exc:
            self.log(f"guard 通知写入失败：{type(exc).__name__}: {exc}")
            return "failed", ident
        return "written", ident

    def _escalate_stale_wake(self, stamp: str, wake_line: str) -> None:
        """过期 wake 不再只删：herdr 通知 + 通知契约落 helm inbox，按 id 去重。"""
        message = f"guard.wake 已过期未消费（生成于 {stamp}）：{wake_line[:300]}"
        status, ident = self._write_notification(message)
        if status == "dedup":
            self.log(f"guard.wake 过期升级通知已存在（{ident}），跳过重复轰炸")
            return
        if status == "failed":
            self.log(f"guard.wake 过期升级：通知写入失败（{ident}）")
            return
        self._notify_logged("guard.wake 过期升级", message, "guard.wake 过期升级")
        self.log(f"guard.wake 过期升级：已通知 helm 并写 inbox 通知（{ident}）")

    def _consume_stale_wake(self, now: float) -> None:
        """每轮开始先消费遗留 guard.wake：过期/不可解析删除并升级通知，新鲜保留。"""
        path = self.crew_dir / WAKE_FILE_NAME
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except UnicodeDecodeError:
            text = ""  # 编码损坏按不可解析处理（fail-safe 过期）
        except OSError as exc:
            self.log(f"guard.wake 读取失败，跳过过期检查：{exc}")
            return
        generated = parse_wake_generated_at(text)
        if not wake_expired(generated, now):
            return
        stamp = generated.isoformat().replace("+00:00", "Z") if generated else "无法解析"
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        # P2-2：通知带真实 wake 正文首行，而非恒为 generated_at 元数据行。
        wake_line = next(
            (line for line in lines if not WAKE_GENERATED_RE.match(line)), "")
        try:
            path.unlink()
        except FileNotFoundError:
            return
        except OSError as exc:
            self.log(f"guard.wake 过期但删除失败：{exc}")
            return
        self.log(f"guard.wake 已过期/已忽略（generated_at={stamp}，"
                 f"阈值 {DEFAULT_WAKE_TTL_SECONDS}s）：已删除")
        self._escalate_stale_wake(stamp, wake_line or (lines[0] if lines else ""))

    def _capacity_persist(self, first_hard_at: float | None) -> None:
        """>hard 首见时间戳落 <crew-dir>/guard.capacity.json（原子写）；重启丢失
        则重计时（少发无害，help 已注明）。"""
        payload = {"version": 1, "capacityFirstHardAt": first_hard_at}
        try:
            atomic_write_text(self.crew_dir / "guard.capacity.json",
                              json.dumps(payload, ensure_ascii=False))
        except OSError:
            pass

    def _capacity_within_limit(self, total: int, cfg: dict, names: str) -> None:
        # 合法稳态（含满编 hard，工单 08 建议 1）：清 >hard 计时与升级标记
        if self.capacity_first_hard_at is not None:
            self.capacity_first_hard_at = None
            self._capacity_persist(None)
        self.capacity_escalated_signature = ""
        if total > cfg["warn"]:
            if self.capacity_wake_signature != f"warn:{names}":
                self.log(f"容量警告：crew 工位 {total} 超 warn={cfg['warn']}"
                         f"（hard={cfg['hard']}）：{names}；"
                         "先回收 one-shot builder/runner，评审循环中的 reviewer 工位保留")
                self.capacity_wake_signature = f"warn:{names}"
        elif self.capacity_wake_signature:
            self.capacity_wake_signature = ""  # 回落 ok：签名复位

    def _capacity_force_reclaim(self) -> None:
        # >hard：先按既有安全规则回收（pane-audit --apply；working/blocked/
        # unknown 永不关、非白名单、非聚焦、idle/done、完成流）
        from .legacy import load_scripts_module, run_main_capture
        proc = None
        try:
            module = load_scripts_module(
                "pane_audit_guard", "pane-audit.py", root=self.root)
            proc = run_main_capture(
                module, ["--root", str(self.root), "--apply", "--caller", "guard"])
        except Exception as exc:  # noqa: BLE001
            self.log(f"容量强制回收调用 pane-audit 失败：{exc}")
        if proc is not None and proc[0] != 0:
            # 工单 08 B-1：rc≠0 不得静默——记 guard.log 后继续告警链路
            lines = (proc[2] or proc[1] or "").strip().splitlines()
            self.log(f"容量强制回收 pane-audit 退出码 {proc[0]}："
                     f"{lines[-1][:200] if lines else '无输出'}")

    def _capacity_recovered(self, total: int, total2: int, cfg: dict) -> None:
        self.log(f"容量强制回收完成：{total} → {total2}（hard={cfg['hard']}）")
        self.capacity_wake_signature = ""
        self.capacity_first_hard_at = None
        self.capacity_escalated_signature = ""
        self._capacity_persist(None)

    def _capacity_escalate(self, now: float, agents: list[dict], cap2: dict,
                           cfg: dict, total2: int) -> None:
        signature = f"hard:{sorted(cap2['names'])}"
        if self.capacity_wake_signature and signature != self.capacity_wake_signature:
            # 状态变化＝新 episode：60 分钟重新计时、升级标记复位（工单 08 B-2）
            self.capacity_first_hard_at = now
            self.capacity_escalated_signature = ""
            self._capacity_persist(now)
        if self.capacity_first_hard_at is None:
            self.capacity_first_hard_at = now
            try:
                stored = json.loads((self.crew_dir / "guard.capacity.json")
                                    .read_text(encoding="utf-8"))
            except (OSError, ValueError):
                stored = {}
            if isinstance(stored, dict) and stored.get("capacityFirstHardAt"):
                self.capacity_first_hard_at = float(stored["capacityFirstHardAt"])
            self._capacity_persist(self.capacity_first_hard_at)
        escalate = (self.capacity_first_hard_at is not None
                    and now - self.capacity_first_hard_at
                    >= self.CAPACITY_HARD_ESCALATE_MINUTES * 60)
        should_wake = signature != self.capacity_wake_signature
        should_escalate = escalate and self.capacity_escalated_signature != signature
        if should_wake or should_escalate:
            listing = "\n".join(f"- {name}" for name in cap2["names"][:20])
            message = (
                f"guard 容量超限：crew 工位 {total2} > hard={cfg['hard']}，"
                "安全回收后仍超限，dispatch start 已拒建新工位。必须关闭清单：\n"
                f"{listing}\n"
                "处置：逐个 `python3 scripts/dispatch.py close <agent>`（working/"
                "blocked 先人工处置），或人工评估后 `dispatch start --force`。")
            if should_escalate:
                message += ("\n超限已持续 ≥60 分钟，升级通知 Captain。")
                try:
                    self.notify("guard 容量超限升级", message)
                except Exception as exc:  # noqa: BLE001
                    self.log(f"容量升级通知失败：{exc}")
                self.capacity_escalated_signature = signature
            # T233 M3：guard-main 已切时走统一引擎（event 幂等 + owner + 硬门）。
            self._active_engine_wake(
                event_id=f"capacity:{signature}", reason="capacity-overlimit",
                message=message, agents=agents, now=now)
            self.capacity_wake_signature = signature

    def _capacity_check(self, now: float, agents: list[dict]) -> None:
        """每轮容量检查：>warn 记 guard.log；>hard（工单 08 建议 1：严格大于，
        满编 hard 是合法稳态，不空跑回收）先调 pane-audit --apply 强制回收
        （复用既有安全判定与 caller 留痕，禁新写目标选择器/直调裸 herdr）→
        重取 live 计数 → 仍 >hard → _wake 叫醒「必须关闭清单」（签名去重，
        清单不变不重复）；拒建持续 60 分钟升级 herdr_notify 通知 Captain——
        同一签名 episode 只升级一次，签名变化＝新 episode 重新计时（工单 08
        B-2）。全在跑（无可安全回收）只告警+拒建，不杀在跑任务。"""
        try:
            pass
        except ImportError:
            return
        cap = crew_capacity.count_crew_agents(agents, self.root, self.helm)
        cfg = crew_capacity.load_capacity_config(self.root)
        total = cap["total"]
        names = ", ".join(cap["names"])
        if total <= cfg["hard"]:
            self._capacity_within_limit(total, cfg, names)
            return
        self._capacity_force_reclaim()
        live = self.list_agents()
        cap2 = crew_capacity.count_crew_agents(live, self.root, self.helm)
        total2 = cap2["total"]
        if total2 <= cfg["hard"]:
            self._capacity_recovered(total, total2, cfg)
            return
        self._capacity_escalate(now, agents, cap2, cfg, total2)

    def _repo_guard_audit(self, agents: list[dict], registry: dict,  # noqa: C901, PLR0912, PLR0915
                          now: float) -> None:
        """T236：跨仓工位周期告警（只告警，不自动 close）。

        对 dispatch 注册表托管的 live 工位做 repo_identity 比对；跨仓按
        (agent, repo) 24h 去重写 guard.log，状态落 `guard.repoguard.json`。
        `repoGuard.guardAlert=false` 可单独关闭；处置仍走 dispatch/流程。
        """
        if not isinstance(registry, dict) or not registry:
            return  # 未用 dispatch 托管工位时不误报个人 TUI
        try:
            cfg_path = self.root / ".crew" / "orchestration.json"
            if not cfg_path.is_file():
                cfg_path = self.root / ".planning" / "orchestration.json"
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        section = data.get("repoGuard") if isinstance(data, dict) else None
        if isinstance(section, dict) and section.get("guardAlert") is False:
            return
        managed = set()
        for key, info in registry.items():
            if not isinstance(info, dict):
                continue
            managed.add(str(key))
            name = str(info.get("agent") or "").strip()
            if name:
                managed.add(name)
        if not managed:
            return
        state_path = self.crew_dir / "guard.repoguard.json"
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        if not isinstance(state, dict):
            state = {}
        changed = False
        for agent in agents:
            if not isinstance(agent, dict):
                continue
            name = str(agent.get("name") or "").strip()
            if not name or name not in managed:
                continue
            cwd = str(agent.get("cwd") or agent.get("foreground_cwd") or "").strip()
            if not cwd:
                continue
            if crew_gitops.same_repo(cwd, self.root) is not False:
                continue
            repo = crew_gitops.repo_identity(cwd)["root"] or cwd
            key = f"{name}|{repo}"
            stamp = state.get(key)
            if isinstance(stamp, (int, float)) and now - stamp < 24 * 3600:
                continue
            self.log(f"跨仓工位：{name} cwd={cwd} 属 {repo}，非本仓 {self.root}；"
                     "不自动关闭，请按 dispatch/流程处置（T236）")
            state[key] = now
            changed = True
        for key in [key for key, stamp in state.items()
                    if not isinstance(stamp, (int, float))
                    or now - stamp >= 24 * 3600]:
            state.pop(key, None)
            changed = True
        if not changed:
            return
        try:
            state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = state_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
            os.replace(tmp, state_path)
        except OSError as exc:
            self.log(f"跨仓工位去重状态写入失败：{exc}")

    # —— 2.2.31 工单 07B：周期容量检查（Captain 直令 7/10）——
    CAPACITY_HARD_ESCALATE_MINUTES = 60
