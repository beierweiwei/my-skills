#!/usr/bin/env python3
"""T47（P1）：叫醒可靠性——吞边沿补发 / 过期升级 / 夜间兜底。

实证（2026-11-30 夜）：快速叫醒全局冷却内的完成边沿被直接丢弃且不补发，
T135 回执整夜无人处理；guard.wake 过期只删除、无升级通知；只有状态告警刷屏。

验收断言：
1. 冷却吞边沿 → 持久化待发队列，冷却期满补发一次，不重复；blocked/
   等待审批并存时同样入队，随 blocked 重复叫醒正文带出；重新开工则移除；
2. guard.wake 过期 → herdr 通知 + 通知契约（kind=notification）落 helm inbox，
   带真实 wake 正文首行与生成时间；同内容幂等去重，可 notify --ack 闭环；
3. interrupt 档注入失败 → 按心跳重试，最终落 inbox（不静默）；
4. 跨夜模拟（假时钟 + 重启）：待发队列跨进程恢复并在次日补发一次；
5. 真机冒烟：真实 crew-guard.py 进程 + 假 herdr + 隔离 crew-dir（冷却中完成
   → 队列文件出现 → 补发；过期升级；注入失败落 inbox）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_2221_stuck_detect import (  # noqa: E402
    GuardHarness,
    cg,
    write_file,
)


def _stamp(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


class WakeQueueTest(GuardHarness):
    def setUp(self):
        super().setUp()
        self.write_fixture(pending=False)

    def _queue_path(self) -> Path:
        return self.crew / "guard.wake_queue.json"

    def _edges(self) -> dict:
        try:
            data = json.loads(self._queue_path().read_text(encoding="utf-8"))
        except OSError:
            return {}
        return data.get("edges") or {}

    def _inbox_files(self) -> list[Path]:
        return sorted((self.crew / "inbox").glob("*.json"))

    def test_cooldown_swallowed_edge_replayed_once_after_cooldown(self):
        self.agents = [{"name": "worker-a", "agent_status": "working"}]
        guard = self.make_guard()
        self.assertFalse(guard.run_once()["woke"])
        guard.last_wake_at = self.now[0] - 60  # 默认冷却 10 分钟内

        # 冷却内完成 → 不叫醒，但入待发队列（不再静默丢弃）
        self.agents = [{"name": "worker-a", "agent_status": "idle"}]
        self.assertFalse(guard.run_once()["woke"])
        self.assertEqual([], self.prompt_calls)
        self.assertEqual(1, len(self._edges()), "被吞边沿必须持久化到待发队列")
        self.assertTrue(any("待发队列" in line for line in self.logs))

        # 冷却期满 → 补发一次
        self.now[0] += 700
        result = guard.run_once()
        self.assertTrue(result["woke"], "冷却期满必须补发被吞边沿")
        self.assertEqual(1, len(self.prompt_calls))
        message = self.prompt_calls[-1][1]
        self.assertIn("补发完成待核收（1 条", message)
        self.assertIn("worker-a", message)
        self.assertEqual({}, self._edges(), "补发后必须清空待发队列")

        # 同一事件不重复
        self.now[0] += 60
        self.assertFalse(guard.run_once()["woke"])
        self.assertEqual(1, len(self.prompt_calls))

    def test_pending_edge_survives_restart_and_replays_next_morning(self):
        self.agents = [{"name": "worker-a", "agent_status": "working"}]
        guard = self.make_guard()
        guard.run_once()
        guard.last_wake_at = self.now[0] - 60
        self.agents = [{"name": "worker-a", "agent_status": "idle"}]
        guard.run_once()
        self.assertEqual(1, len(self._edges()))

        # 跨夜 7 小时 + guard 重启（新实例、空 prev_working）
        self.now[0] += 7 * 3600
        guard2 = self.make_guard()
        result = guard2.run_once()
        self.assertTrue(result["woke"], "重启后必须从磁盘恢复待发边沿并补发")
        self.assertIn("补发完成待核收（1 条", self.prompt_calls[-1][1])
        self.assertEqual({}, self._edges())

        self.now[0] += 60
        self.assertFalse(guard2.run_once()["woke"])
        self.assertEqual(1, len(self.prompt_calls))

    def test_injection_failure_retries_then_falls_back_to_inbox(self):
        self.agents = [{"name": "worker-a", "agent_status": "working"}]
        self.prompt_ok = False  # interrupt 档注入失败 → _wake 回退 guard.wake
        guard = self.make_guard()
        guard.run_once()
        guard.last_wake_at = self.now[0] - 60
        self.agents = [{"name": "worker-a", "agent_status": "idle"}]
        guard.run_once()  # 冷却吞边沿 → 入队
        self.assertEqual(1, len(self._edges()))

        self.now[0] += 700
        guard.run_once()  # 第 1 次补发尝试（注入失败）
        self.assertEqual(1, len(self.prompt_calls))
        self.assertEqual([], self._inbox_files(), "单次失败不得立刻轰炸 inbox")
        self.assertEqual(1, int(next(iter(self._edges().values()))["attempts"]))

        # 按心跳间隔（默认 15 分钟）重试：第 2 次
        self.now[0] += cg.DEFAULT_PENDING_HEARTBEAT_MINUTES * 60 + 1
        guard.run_once()
        self.assertEqual(2, len(self.prompt_calls))
        self.assertEqual(2, int(next(iter(self._edges().values()))["attempts"]))

        # 第 3 次仍失败 → 落 inbox 兜底一次
        self.now[0] += cg.DEFAULT_PENDING_HEARTBEAT_MINUTES * 60 + 1
        guard.run_once()
        self.assertEqual(3, len(self.prompt_calls))
        inbox = self._inbox_files()
        self.assertEqual(1, len(inbox), "重试耗尽必须落 inbox 兜底")
        notice = json.loads(inbox[0].read_text(encoding="utf-8"))
        self.assertEqual("notification", notice.get("kind"))
        self.assertEqual(notice.get("notification_id"), inbox[0].stem)
        self.assertEqual("pending", notice.get("status"))
        self.assertEqual("helm-1", notice.get("target"))
        self.assertIn("worker-a", notice.get("message", ""))
        self.assertEqual({}, self._edges(), "落 inbox 后停止重试")
        self.assertTrue(any("inbox" in line for line in self.logs))

        # 同一事件不重复轰炸
        self.now[0] += cg.DEFAULT_PENDING_HEARTBEAT_MINUTES * 60 + 1
        guard.run_once()
        self.assertEqual(1, len(self._inbox_files()))

    def test_blocked_coexist_edge_queued_and_carried_by_repeat_wake(self):
        """P1-1：blocked 并存时冷却吞边沿仍入队；blocked 重复叫醒正文带出。"""
        self.agents = [
            {"name": "worker-a", "agent_status": "working"},
            {"name": "worker-b", "agent_status": "blocked"},
        ]
        guard = self.make_guard()
        self.assertTrue(guard.run_once()["woke"], "blocked 首次叫醒")
        self.assertEqual(1, len(self.prompt_calls))

        # 冷却中 worker-a 完成、blocked 尚未到重复间隔 → 不叫醒但入队
        self.agents = [
            {"name": "worker-a", "agent_status": "idle"},
            {"name": "worker-b", "agent_status": "blocked"},
        ]
        self.now[0] += 60
        result = guard.run_once()
        self.assertFalse(result["woke"])
        self.assertEqual(1, len(self._edges()), "blocked 并存时边沿不得丢")
        self.assertEqual(1, len(self.prompt_calls))

        # blocked 重复叫醒（15 分钟）→ 正文同时带出补发边沿并清队
        self.now[0] += 15 * 60
        result = guard.run_once()
        self.assertTrue(result["woke"], "blocked 重复叫醒必须触发")
        message = self.prompt_calls[-1][1]
        self.assertIn("worker 卡住（blocked）", message)
        self.assertIn("补发完成待核收（1 条）", message)
        self.assertIn("worker-a", message)
        self.assertEqual({}, self._edges(), "随叫醒带出后清队")

    def test_prune_superseded_edge_when_worker_restarts(self):
        """P2-1：补发前工位重新开工 → 旧边沿移除，不补发过时提醒。"""
        self.agents = [{"name": "worker-a", "agent_status": "working"}]
        guard = self.make_guard()
        guard.run_once()
        guard.last_wake_at = self.now[0] - 60
        self.agents = [{"name": "worker-a", "agent_status": "idle"}]
        guard.run_once()
        self.assertEqual(1, len(self._edges()))

        self.agents = [{"name": "worker-a", "agent_status": "working"}]
        self.now[0] += 700
        guard.run_once()
        self.assertEqual({}, self._edges(), "重新开工必须移除旧边沿")
        self.assertTrue(any("被新任务覆盖" in line for line in self.logs))
        self.assertEqual([], self.prompt_calls, "不得补发过时边沿")


class T140WakeEdgeTest(GuardHarness):
    """T140：补发前核对回执消费 / blocked 重复叫醒带出 / 早退通道入队后出队。"""

    def setUp(self):
        super().setUp()
        self.write_fixture(pending=False)

    def _edges(self) -> dict:
        try:
            data = json.loads((self.crew / "guard.wake_queue.json").read_text(
                encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data.get("edges") or {}

    def _seed_queue(self, worker: str = "worker-a", seq: int = 1,
                    next_at: float = 0.0) -> None:
        write_file(self.crew / "guard.wake_queue.json", json.dumps({
            "version": 1,
            "edges": {f"{worker}|{seq}": {
                "worker": worker, "seq": seq, "queuedAt": 0,
                "nextAt": next_at, "attempts": 0}},
        }))

    def _seed_receipt(self, receipt_id: str, worker: str, ts: str,
                      read: bool) -> None:
        write_file(self.crew / "inbox" / f"{receipt_id}.json", json.dumps({
            "receipt_id": receipt_id, "from": worker, "to": "helm-1",
            "status": "done", "ts": ts, "task": "T140"}, ensure_ascii=False))
        if read:
            write_file(self.crew / "inbox-read-cursor.json", json.dumps({
                "version": 1, "read": {receipt_id: ts}}))

    def _seed_start(self, worker: str, ts: str) -> None:
        write_file(self.crew / "agent-log.jsonl", json.dumps({
            "ts": ts, "action": "start", "role": "builder", "agent": worker}) + "\n")

    def test_consumed_receipt_edge_not_replayed(self):
        self._seed_start("worker-a", _stamp(self.now[0] - 3600))
        self._seed_receipt("r1", "worker-a", _stamp(self.now[0] - 600), read=True)
        self._seed_queue()
        guard = self.make_guard()

        result = guard.run_once()

        self.assertFalse(result["woke"], "已消费的完成边沿不得再叫醒")
        self.assertEqual([], self.prompt_calls)
        self.assertEqual({}, self._edges(), "已消费边沿必须丢弃")
        self.assertTrue(any("已消费" in line for line in self.logs), "丢弃必须留痕")

    def test_unread_receipt_edge_still_replayed(self):
        self._seed_start("worker-a", _stamp(self.now[0] - 3600))
        self._seed_receipt("r1", "worker-a", _stamp(self.now[0] - 600), read=False)
        self._seed_queue()
        guard = self.make_guard()

        result = guard.run_once()

        self.assertTrue(result["woke"], "未消费边沿必须补发")
        self.assertIn("补发完成待核收（1 条", self.prompt_calls[-1][1])
        self.assertEqual({}, self._edges())

    def test_receipt_before_task_start_is_not_consumed(self):
        """本任务无回执（只有上一任务已读回执）→ 未消费，照常提醒核收。"""
        self._seed_start("worker-a", _stamp(self.now[0] - 600))
        self._seed_receipt("r-old", "worker-a", _stamp(self.now[0] - 3600),
                           read=True)
        self._seed_queue()
        guard = self.make_guard()

        result = guard.run_once()

        self.assertTrue(result["woke"], "无本任务回执不得按已消费丢弃")
        self.assertIn("补发完成待核收（1 条", self.prompt_calls[-1][1])
        self.assertFalse(any("已消费" in line for line in self.logs))

    def test_no_task_start_old_read_receipt_is_conservatively_kept(self):
        """P2-1：无任务起点+历史回执→无法判定，照常补发但保留边沿待再核。"""
        self._seed_receipt("r-old", "worker-a", _stamp(self.now[0] - 7200),
                           read=True)
        self._seed_queue()
        guard = self.make_guard()

        result = guard.run_once()

        self.assertTrue(result["woke"], "无法判定不得当成已消费静默丢弃")
        self.assertIn("补发完成待核收（1 条", self.prompt_calls[-1][1])
        self.assertEqual(1, len(self._edges()), "无法判定必须保留边沿")
        self.assertTrue(any("无法判定" in line for line in self.logs))

    def test_no_task_start_unread_receipt_is_unconsumed(self):
        """无任务起点但有未读回执 → 明确未消费：补发并正常出队。"""
        self._seed_receipt("r-new", "worker-a", _stamp(self.now[0] - 600),
                           read=False)
        self._seed_queue()
        guard = self.make_guard()

        result = guard.run_once()

        self.assertTrue(result["woke"])
        self.assertIn("补发完成待核收（1 条", self.prompt_calls[-1][1])
        self.assertEqual({}, self._edges(), "明确未消费应正常出队")
        self.assertFalse(any("无法判定" in line for line in self.logs))

    def test_completion_same_round_as_blocked_repeat_is_not_swallowed(self):
        """P1-1：blocked 重复叫醒与完成同轮时，未到期边沿不得被出队。"""
        self.write_guard_config(blockedRepeatMinutes=5, wakeCooldownMinutes=10)
        self.agents = [
            {"name": "worker-a", "agent_status": "working", "completion_seq": 7},
            {"name": "worker-b", "agent_status": "blocked"},
        ]
        guard = self.make_guard()
        self.assertTrue(guard.run_once()["woke"], "blocked 首次叫醒")

        # t+301s：blocked 重复叫醒到期，worker-a 同轮完成；边沿 nextAt=t+600
        self.now[0] += 301
        self.agents = [
            {"name": "worker-a", "agent_status": "idle", "completion_seq": 7},
            {"name": "worker-b", "agent_status": "blocked"},
        ]
        result = guard.run_once()
        self.assertTrue(result["woke"])
        self.assertIn("worker 卡住（blocked）", self.prompt_calls[-1][1])
        self.assertNotIn("完成待核收", self.prompt_calls[-1][1],
                         "未到期边沿不在正文中，不得假装已覆盖")
        self.assertEqual(1, len(self._edges()), "同轮 blocked 叫醒不得吞掉新边沿")

        # t+601s：边沿到期，随 blocked 重复叫醒正文带出
        self.now[0] += 300
        self.agents = [
            {"name": "worker-a", "agent_status": "idle", "completion_seq": 7},
            {"name": "worker-b", "agent_status": "blocked"},
        ]
        self.assertTrue(guard.run_once()["woke"])
        self.assertIn("补发完成待核收（1 条）", self.prompt_calls[-1][1])
        self.assertEqual({}, self._edges())

    def test_blocked_repeat_below_cooldown_carries_queued_edge(self):
        """blockedRepeatMinutes < wakeCooldownMinutes 时重复叫醒不得吞掉待发边沿。"""
        self.write_guard_config(blockedRepeatMinutes=5, wakeCooldownMinutes=10)
        self.agents = [
            {"name": "worker-a", "agent_status": "working"},
            {"name": "worker-b", "agent_status": "blocked"},
        ]
        guard = self.make_guard()
        self.assertTrue(guard.run_once()["woke"], "blocked 首次叫醒")

        # 冷却中 worker-a 完成 → 入队；blocked 重复间隔（5 分钟）短于冷却（10 分钟）
        self.now[0] += 60
        self.agents = [
            {"name": "worker-a", "agent_status": "idle"},
            {"name": "worker-b", "agent_status": "blocked"},
        ]
        self.assertFalse(guard.run_once()["woke"])
        self.assertEqual(1, len(self._edges()))

        # 第一次 blocked 重复叫醒（t+5min）：边沿未到期，不能被这次叫醒吞掉
        self.now[0] += 240
        self.assertTrue(guard.run_once()["woke"], "blocked 重复叫醒必须触发")
        self.assertIn("worker 卡住（blocked）", self.prompt_calls[-1][1])
        self.assertEqual(1, len(self._edges()), "未到期边沿不得随重复叫醒丢失")

        # 第二次重复（t+10min）：边沿到期，必须随 blocked 叫醒正文带出
        self.now[0] += 300
        self.assertTrue(guard.run_once()["woke"])
        message = self.prompt_calls[-1][1]
        self.assertIn("worker 卡住（blocked）", message)
        self.assertIn("补发完成待核收（1 条）", message)
        self.assertEqual({}, self._edges(), "带出后必须清队")

    def test_retro_early_return_drains_queued_fast_wake_edge(self):
        """无冷却/无 blocked 的复盘早退路径：边沿先入队，叫醒送达后出队。"""
        write_file(self.root / ".planning" / "portfolio" / "feedback.md",
                   "## 流程反馈（复盘信箱）\n\n"
                   "| ID | 场景/问题 | 影响 | 建议（文件+条目） | 预判去向 | 上报者 | 日期 | 状态 | 去向 |\n"
                   "|---|---|---|---|---|---|---|---|---|\n"
                   "| FB-999 | 测试 | 测试 | - | - | test | 2026-11-30 | 待复盘 | - |\n")
        self.agents = [{"name": "worker-a", "agent_status": "working"}]
        guard = self.make_guard()
        guard.run_once()  # 有在跑工位，复盘门不触发

        self.agents = [{"name": "worker-a", "agent_status": "idle"}]
        result = guard.run_once()

        self.assertTrue(result["woke"])
        self.assertIn("周复盘到期", self.prompt_calls[-1][1])
        self.assertEqual({}, self._edges(), "早退通道送达后必须出队")
        self.assertTrue(any("清空待发边沿" in line for line in self.logs),
                        "必须证明边沿确实入队后出队")


class StaleWakeEscalationTest(GuardHarness):
    def setUp(self):
        super().setUp()
        self.write_fixture(pending=False)
        self.stamp = _stamp(self.now[0] - cg.DEFAULT_WAKE_TTL_SECONDS - 100)
        self.wake_text = (
            f"generated_at: {self.stamp}\n"
            "guard 叫醒：worker 完成待核收（1 条）\n")

    def _write_stale_wake(self) -> None:
        write_file(self.crew / "guard.wake", self.wake_text)

    def _inbox_notices(self) -> list[Path]:
        return sorted((self.crew / "inbox").glob("*.json"))

    def test_expired_wake_notifies_helm_and_inbox_with_original_head(self):
        self._write_stale_wake()
        guard = self.make_guard()
        guard.run_once()

        self.assertFalse((self.crew / "guard.wake").exists(), "过期文件必须删除")
        self.assertTrue(any("guard.wake" in title for title, _ in self.notify_calls),
                        "过期必须发 herdr 通知")
        notices = self._inbox_notices()
        self.assertEqual(1, len(notices), "过期必须落 helm inbox 通知")
        notice = json.loads(notices[0].read_text(encoding="utf-8"))
        self.assertEqual("notification", notice.get("kind"))
        self.assertEqual(notice.get("notification_id"), notices[0].stem)
        self.assertEqual("pending", notice.get("status"))
        self.assertEqual("helm-1", notice.get("target"))
        body = notice.get("message", "")
        self.assertIn(self.stamp, body, "通知需含生成时间")
        self.assertIn("guard 叫醒：worker 完成待核收（1 条）", body,
                      "通知需带真实 wake 正文首行")
        self.assertNotIn(f"generated_at: {self.stamp}", body,
                         "正文不应只重复 generated_at 元数据行")
        self.assertTrue(any("过期" in line for line in self.logs))

    def test_same_expired_wake_id_not_notified_twice(self):
        self._write_stale_wake()
        guard = self.make_guard()
        guard.run_once()
        self.assertEqual(1, len(self._inbox_notices()))

        # 同一生成时间/首行再次出现（模拟重复过期）→ 去重不轰炸
        self._write_stale_wake()
        guard.run_once()
        self.assertEqual(1, len(self._inbox_notices()))
        self.assertEqual(1, len([1 for title, _ in self.notify_calls
                                 if "guard.wake" in title]))


FAKE_HERDR = r'''#!/usr/bin/env python3
import json, os, sys
base = os.environ["FAKE_HERDR_DIR"]
args = sys.argv[1:]
with open(os.path.join(base, "state.json"), encoding="utf-8") as handle:
    state = json.load(handle)
def out(obj):
    print(json.dumps(obj, ensure_ascii=False))
if args[:2] == ["agent", "list"]:
    out({"result": {"agents": state.get("agents", [])}})
elif args[:2] == ["pane", "list"]:
    out({"result": {"panes": state.get("panes", [])}})
elif args[:2] == ["agent", "prompt"]:
    with open(os.path.join(base, "prompts.log"), "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"agent": args[2],
                                 "message": " ".join(args[3:])},
                                ensure_ascii=False) + "\n")
    sys.exit(int(state.get("prompt_rc", 0)))
elif args[:1] == ["notification"]:
    with open(os.path.join(base, "notifications.log"), "a",
              encoding="utf-8") as handle:
        handle.write(" ".join(args) + "\n")
    sys.exit(0)
elif args[:2] == ["agent", "explain"]:
    # T226：guard 注入统一走 crew_prompt_box 判空，需返回合法 explain 结构。
    out({"agent": args[2] if len(args) > 2 else "",
         "manifest_version": "2026.10.11.1", "state": "idle",
         "matched_rule": {"id": "live_prompt_box"},
         "live_prompt_box": {"id": "live_prompt_box", "matched": True,
                             "state": "idle",
                             "evidence": {"region_bytes": 0,
                                          "region_preview": ""}},
         "visible_blocker": False, "visible_working": False,
         "screen_detection_skipped": False, "warning": None})
elif args[:2] == ["pane", "process-info"]:
    out({"result": {"process_info": {}}})
elif args[:2] == ["tab", "list"]:
    out({"result": {"tabs": []}})
elif args[:2] == ["pane", "read"]:
    # 空输入框：两条边框之间 body 为空（T226 判空交叉校验）。
    print("─────")
    print("─────")
else:
    out({"result": {}})
'''


class CliSmokeTest(unittest.TestCase):
    """隔离 crew-dir + 假 herdr 真机冒烟：跑真实 crew-guard.py 进程，不碰现役。"""

    GUARD = Path(__file__).resolve().parent.parent / "crew-guard.py"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.repo = self.base / "repo"
        self.bin = self.base / "bin"
        self.fake = self.base / "fake"
        for folder in (self.repo / ".planning" / "portfolio", self.bin, self.fake):
            folder.mkdir(parents=True, exist_ok=True)
        herdr = self.bin / "herdr"
        herdr.write_text(FAKE_HERDR, encoding="utf-8")
        herdr.chmod(0o755)
        subprocess.run(["git", "-C", str(self.repo), "init", "-q"], check=False)
        # 通知契约按 <git-common-dir>/crew/inbox 定位，才可被 dispatch notify --ack 闭环。
        self.crew = self.repo / ".git" / "crew"
        (self.repo / ".planning" / "orchestration.json").write_text(json.dumps({
            "projectId": "smoke",
            "helm": {"agentName": "helm-1"},
            "guard": {"wakeMode": "interrupt", "wakeCooldownMinutes": 1,
                      "pendingHeartbeatMinutes": 1, "helmMissingRounds": 60,
                      "wakeDigestMinutes": 0},  # T176：夹具关闭聚合，保持立即叫醒
        }), encoding="utf-8")
        (self.repo / ".planning" / "portfolio" / "task_plan.md").write_text(
            "# Task Plan: smoke\n\n## Backlog\n\n"
            "| # | 目标 | P | 依赖 | 阻塞 |\n|---|---|---|---|---|\n",
            encoding="utf-8")
        self.write_state()

    def write_state(self, prompt_rc: int = 0, worker1: str = "idle",
                    worker2: str | None = None) -> None:
        # 临时仓在 /tmp：带 cwd 会被 is_probe_agent 当探针过滤；夹具省 cwd
        # （缺失按「无法确认归属」包含，真实环境不受影响）。
        agents = [
            {"name": "helm-1", "agent_status": "idle",
             "pane_id": "pane-helm", "revision": 1, "state_change_seq": 1},
            {"name": "worker-1", "agent_status": worker1,
             "pane_id": "pane-worker", "revision": 1, "state_change_seq": 1},
        ]
        panes = [{"pane_id": "pane-helm", "focused": False},
                 {"pane_id": "pane-worker", "focused": False}]
        if worker2 is not None:
            agents.append({"name": "worker-2", "agent_status": worker2,
                           "pane_id": "pane-worker2", "revision": 1,
                           "state_change_seq": 1})
            panes.append({"pane_id": "pane-worker2", "focused": False})
        state = {"agents": agents, "panes": panes, "prompt_rc": prompt_rc}
        (self.fake / "state.json").write_text(
            json.dumps(state, ensure_ascii=False), encoding="utf-8")

    def write_config(self, **guard) -> None:
        merged = {"wakeMode": "interrupt", "wakeCooldownMinutes": 1,
                  "pendingHeartbeatMinutes": 1, "helmMissingRounds": 60,
                  "wakeDigestMinutes": 0}  # T176：夹具关闭聚合
        merged.update(guard)
        (self.repo / ".planning" / "orchestration.json").write_text(
            json.dumps({"projectId": "smoke", "helm": {"agentName": "helm-1"},
                        "guard": merged}), encoding="utf-8")

    def guard_env(self) -> dict:
        return {**os.environ, "HERDR_ENV": "1",
                "PATH": f"{self.bin}:{os.environ.get('PATH', '')}",
                "FAKE_HERDR_DIR": str(self.fake)}

    def run_once(self) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(self.GUARD), "--root", str(self.repo),
             "--crew-dir", str(self.crew), "--helm", "helm-1", "--once"],
            env=self.guard_env(), capture_output=True, text=True, timeout=60)

    def wait_until(self, predicate, timeout: float = 20.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.2)
        return False

    def queue_edges(self) -> dict:
        try:
            data = json.loads((self.crew / "guard.wake_queue.json").read_text(
                encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data.get("edges") or {}

    def inbox(self) -> list[dict]:
        return [json.loads(path.read_text(encoding="utf-8"))
                for path in sorted((self.crew / "inbox").glob("*.json"))]

    def prompts(self) -> list[dict]:
        try:
            return [json.loads(line) for line in
                    (self.fake / "prompts.log").read_text(
                        encoding="utf-8").splitlines()]
        except OSError:
            return []

    def test_stale_wake_escalates_in_real_process(self):
        self.crew.mkdir(parents=True, exist_ok=True)
        old = _stamp(self.now_ts() - cg.DEFAULT_WAKE_TTL_SECONDS - 100)
        (self.crew / "guard.wake").write_text(
            f"generated_at: {old}\nguard 叫醒：worker 完成待核收（1 条）\n",
            encoding="utf-8")
        proc = self.run_once()
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertFalse((self.crew / "guard.wake").exists())
        notices = self.inbox()
        self.assertEqual(1, len(notices))
        notice = notices[0]
        self.assertEqual("notification", notice["kind"])
        self.assertTrue(str(notice["notification_id"]).startswith("notify-"))
        self.assertEqual("pending", notice["status"])
        self.assertEqual("helm-1", notice["target"])
        self.assertIn(old, notice["message"])
        self.assertIn("guard 叫醒：worker 完成待核收（1 条）", notice["message"])
        self.assertTrue(any("guard.wake 过期升级" in line for line in
                            (self.fake / "notifications.log").read_text(
                                encoding="utf-8").splitlines()))
        # 复用通知契约：dispatch notify --ack 可闭环标记 processed
        dispatch = Path(__file__).resolve().parent.parent / "dispatch.py"
        ack = subprocess.run(
            [sys.executable, str(dispatch), "--root", str(self.repo),
             "notify", "--ack", notice["notification_id"]],
            env=self.guard_env(), capture_output=True, text=True, timeout=30)
        self.assertEqual(0, ack.returncode, ack.stderr)
        updated = json.loads((self.crew / "inbox" /
                              f"{notice['notification_id']}.json").read_text(
                                  encoding="utf-8"))
        self.assertEqual("processed", updated["status"])

    def test_queued_edge_replays_in_real_process(self):
        self.crew.mkdir(parents=True, exist_ok=True)
        (self.crew / "guard.wake_queue.json").write_text(json.dumps({
            "version": 1,
            "edges": {"worker-1|1": {"worker": "worker-1", "seq": 1,
                                     "queuedAt": 0, "nextAt": 0,
                                     "attempts": 0}},
        }), encoding="utf-8")
        proc = self.run_once()
        self.assertEqual(0, proc.returncode, proc.stderr)
        prompts = self.prompts()
        self.assertEqual(1, len(prompts))
        self.assertIn("补发完成待核收（1 条）：worker-1",
                      prompts[0]["message"])
        self.assertEqual({}, self.queue_edges())

    def test_cooldown_drop_queues_edge_in_real_process(self):
        """P2-1：真进程复现「冷却中完成 → 队列文件出现 → 冷却后补发」。"""
        # 轮1：worker-1 working + worker-2 blocked → blocked 首次叫醒（冷却计时）
        self.write_state(worker1="working", worker2="blocked")
        log = self.fake / "prompts.log"
        proc = subprocess.Popen(
            [sys.executable, str(self.GUARD), "--root", str(self.repo),
             "--crew-dir", str(self.crew), "--helm", "helm-1",
             "--interval", "1"],
            env=self.guard_env(), stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
        try:
            self.assertTrue(self.wait_until(
                lambda: log.exists() and "worker 卡住（blocked）" in log.read_text(
                    encoding="utf-8")), "blocked 首次叫醒未发生")
            # 轮2：冷却内 worker-1 完成 → 入队（blocked 未到重复间隔）
            self.write_state(worker1="idle", worker2="blocked")
            self.assertTrue(self.wait_until(lambda: len(self.queue_edges()) == 1),
                            f"真进程未写入待发队列：{self.queue_edges()}")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        before = len(self.prompts())
        # 模拟冷却期满 + blocked 解除 → 新进程从队列补发
        edges = self.queue_edges()
        for edge in edges.values():
            edge["nextAt"] = 0
        (self.crew / "guard.wake_queue.json").write_text(json.dumps(
            {"version": 1, "edges": edges}, ensure_ascii=False), encoding="utf-8")
        self.write_state(worker1="idle")
        replay = self.run_once()
        self.assertEqual(0, replay.returncode, replay.stderr)
        prompts = self.prompts()
        self.assertEqual(before + 1, len(prompts))
        self.assertIn("补发完成待核收（1 条）：worker-1", prompts[-1]["message"])
        self.assertEqual({}, self.queue_edges())

    def test_consumed_receipt_edge_not_replayed_in_real_process(self):
        """T140：真实进程 + 真实 inbox 游标，已消费边沿不补发。"""
        self.crew.mkdir(parents=True, exist_ok=True)
        start = _stamp(self.now_ts() - 3600)
        done = _stamp(self.now_ts() - 600)
        (self.crew / "agent-log.jsonl").write_text(
            json.dumps({"ts": start, "action": "start", "role": "builder",
                        "agent": "worker-1"}) + "\n", encoding="utf-8")
        (self.crew / "inbox").mkdir(parents=True, exist_ok=True)
        receipt = {"receipt_id": "r1", "from": "worker-1", "to": "helm-1",
                   "status": "done", "ts": done, "task": "T140"}
        (self.crew / "inbox" / "r1.json").write_text(
            json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
        (self.crew / "inbox-read-cursor.json").write_text(
            json.dumps({"version": 1, "read": {"r1": done}}), encoding="utf-8")
        (self.crew / "guard.wake_queue.json").write_text(json.dumps({
            "version": 1,
            "edges": {"worker-1|1": {"worker": "worker-1", "seq": 1,
                                     "queuedAt": 0, "nextAt": 0,
                                     "attempts": 0}},
        }), encoding="utf-8")

        proc = self.run_once()

        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertEqual([], self.prompts(), "已消费边沿不得再注入叫醒")
        self.assertEqual({}, self.queue_edges(), "已消费边沿必须丢弃")
        log_text = (self.crew / "guard.log").read_text(encoding="utf-8")
        self.assertIn("已消费", log_text, "丢弃必须留痕")

    def _spawn_guard(self) -> subprocess.Popen:
        return subprocess.Popen(
            [sys.executable, str(self.GUARD), "--root", str(self.repo),
             "--crew-dir", str(self.crew), "--helm", "helm-1",
             "--interval", "1"],
            env=self.guard_env(), stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)

    @staticmethod
    def _stop_guard(proc: subprocess.Popen) -> None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)

    def test_blocked_repeat_carries_edge_in_real_process(self):
        """P2-2 真机：blocked 重复叫醒（repeat<cooldown）带出到期完成边沿。"""
        self.crew.mkdir(parents=True, exist_ok=True)
        self.write_config(blockedRepeatMinutes=1, wakeCooldownMinutes=2)
        self.write_state(worker1="working", worker2="blocked")
        log = self.fake / "prompts.log"
        proc = self._spawn_guard()
        try:
            self.assertTrue(self.wait_until(
                lambda: log.exists() and "worker 卡住（blocked）" in
                log.read_text(encoding="utf-8"), timeout=20),
                "blocked 首次叫醒未发生")
            self.write_state(worker1="idle", worker2="blocked")
            self.assertTrue(self.wait_until(
                lambda: len(self.queue_edges()) == 1, timeout=20),
                f"完成边沿未入队：{self.queue_edges()}")
            self.assertTrue(self.wait_until(
                lambda: log.read_text(encoding="utf-8").count(
                    "worker 卡住（blocked）") >= 2, timeout=80),
                "blocked 重复叫醒未发生")
            self.assertEqual(1, len(self.queue_edges()),
                             "未到期边沿不得被重复叫醒吞掉")
            self.assertNotIn("补发完成待核收",
                             log.read_text(encoding="utf-8"))
            self.assertTrue(self.wait_until(
                lambda: "补发完成待核收" in log.read_text(encoding="utf-8"),
                timeout=90), "blocked 重复叫醒未带出到期边沿")
            self.assertTrue(self.wait_until(
                lambda: not self.queue_edges(), timeout=10),
                "带出后队列未清空")
        finally:
            self._stop_guard(proc)

    def test_idle_fallback_drains_edge_in_real_process(self):
        """P2-2 真机：空闲兜底早退路径先入队，叫醒送达后出队。"""
        self.crew.mkdir(parents=True, exist_ok=True)
        self.write_config(idleWakeRounds=1, wakeCooldownMinutes=1)
        self.write_state(worker1="working")
        proc = self._spawn_guard()
        try:
            # 首轮写 guard.state.json（此时 prev_working 已记录 worker-1）
            self.assertTrue(self.wait_until(
                lambda: (self.crew / "guard.state.json").exists(), timeout=15),
                "guard 首轮未完成")
            self.write_state(worker1="idle")
            self.assertTrue(self.wait_until(
                lambda: (self.crew / "guard.log").exists()
                and "空闲兜底叫醒通道已送达" in (self.crew / "guard.log")
                .read_text(encoding="utf-8"), timeout=30),
                "空闲兜底叫醒未发生或未清队")
            log_text = (self.crew / "guard.log").read_text(encoding="utf-8")
            self.assertIn("完成边沿入待发队列", log_text,
                          "fast_wake 边沿应先入队")
            self.assertIn("清空待发边沿", log_text)
            self.assertEqual({}, self.queue_edges())
            self.assertTrue(any("空闲兜底" in prompt["message"]
                                for prompt in self.prompts()))
        finally:
            self._stop_guard(proc)

    def test_injection_failure_lands_inbox_in_real_process(self):
        self.crew.mkdir(parents=True, exist_ok=True)
        self.write_state(prompt_rc=1)
        (self.crew / "guard.wake_queue.json").write_text(json.dumps({
            "version": 1,
            "edges": {"worker-1|1": {"worker": "worker-1", "seq": 1,
                                     "queuedAt": 0, "nextAt": 0,
                                     "attempts": 2}},
        }), encoding="utf-8")
        proc = self.run_once()
        self.assertEqual(0, proc.returncode, proc.stderr)
        notices = self.inbox()
        self.assertEqual(1, len(notices))
        notice = notices[0]
        self.assertEqual("notification", notice["kind"])
        self.assertEqual("pending", notice["status"])
        self.assertEqual("helm-1", notice["target"])
        self.assertIn("worker-1", notice["message"])
        self.assertEqual({}, self.queue_edges())

    @staticmethod
    def now_ts() -> float:
        return datetime.now(timezone.utc).timestamp()


if __name__ == "__main__":
    unittest.main()
