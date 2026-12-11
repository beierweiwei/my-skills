#!/usr/bin/env python3
"""T162 / FB-104：交接等待把「已发首报但采样 idle」的继任误判为未接手。

反例：2026-12-03 交接启动后，继任 09:35:42Z 已发首报回执、herdr 随后为 working，
但 guard 在 09:37/09:39/09:41 三次采样均 idle（successorWasWorking 从未置 1），
09:41:20Z 记 result=failed 并永久停止自动重试，需人工改 guard.handoff 才恢复。
口径（工单 T162）：
① 继任已产出首报/回执（inbox 有 from=继任 的 done 回执或带 handoff_read_bytes）
   即视为接手成功，即使当轮采样为 idle；回执须不早于 handoff 起始时间；
② idle 属可达状态，不累计 failed 轮次；只有 missing/blocked/unknown 连续
   HANDOFF_STALL_ROUNDS 轮才 failed；
③ failed 后若继任已有首报回执 → 自愈为 done/ok 并回收旧舵；否则按 config
   helm 有界重试（HANDOFF_MAX_RETRIES 次），上限后停止并等人工；
④ 判定与 runtime 无关（qoder/opencode/claude 共用同一 agent_status 与 inbox 口径）。
评审 r2 补充：自愈用 startedAt（交接起始）而非失败时刻；自愈复位 attempted；
blocked 回执不关旧舵；失败继任仍在册时不自动重试；idle 长窗提醒一次；
时间解析复用 crew_util.parse_iso_epoch。fixture 全部为中性占位内容。
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_crew_guard import (  # noqa: E402
    EMPTY_PORTFOLIO,
    EMPTY_STREAM,
    GuardTestBase,
    cg,
)

OLD_PANE = "wX:pOLD"
NEW_PANE = "wX:pNEW"
OLD_TAB = "wX:tOLD"
NEW_TAB = "wX:tNEW"
HANDOFF_TIME = "2026-11-10T16:18:00Z"


class HandoffIdleTest(GuardTestBase):
    """FB-104：idle 采样 + 首报回执的就绪判定、有界失败与恢复。"""

    def prepare(self, ctx: str = "") -> None:
        self.write_fixture(stream=EMPTY_STREAM, portfolio=EMPTY_PORTFOLIO)
        self.crew.mkdir(parents=True, exist_ok=True)
        if ctx:
            self.pane_outputs[OLD_PANE] = ctx

    def write_handoff(self, *lines: str) -> None:
        (self.crew / "guard.handoff").write_text(
            "\n".join(lines) + "\n", encoding="utf-8")

    def started_handoff(self, successor_was_working: str = "0") -> None:
        self.write_handoff(
            "phase=started", "old=helm-1", f"oldPane={OLD_PANE}", f"oldTab={OLD_TAB}",
            "new=helm-1-2", f"newPane={NEW_PANE}", f"newTab={NEW_TAB}",
            f"startedAt={HANDOFF_TIME}", f"time={HANDOFF_TIME}",
            "reason=ctx 650k/1M >= 60% 交接阈值",
            "result=ok", f"successorWasWorking={successor_was_working}",
        )

    def started_handoff_legacy(self, successor_was_working: str = "0") -> None:
        """升级前旧格式：只有 time，无 startedAt（T163 升级窗口）。"""
        self.write_handoff(
            "phase=started", "old=helm-1", f"oldPane={OLD_PANE}", f"oldTab={OLD_TAB}",
            "new=helm-1-2", f"newPane={NEW_PANE}", f"newTab={NEW_TAB}",
            f"time={HANDOFF_TIME}",
            "reason=ctx 650k/1M >= 60% 交接阈值",
            "result=ok", f"successorWasWorking={successor_was_working}",
        )

    def failed_handoff(self, retry: int | None = None) -> None:
        lines = [
            "phase=done", "old=helm-1", f"oldPane={OLD_PANE}", f"oldTab={OLD_TAB}",
            "new=helm-1-2", f"newPane={NEW_PANE}", f"newTab={NEW_TAB}",
            f"startedAt={HANDOFF_TIME}", f"time={HANDOFF_TIME}", "result=failed",
            "error=首报等待: 继任 helm-1-2 idle（successorWasWorking≠1）",
        ]
        if retry is not None:
            lines.append(f"retry={retry}")
        self.write_handoff(*lines)

    def write_receipt(self, *, sender: str = "helm-1-2",
                      ts: str = "2026-11-10T16:18:30Z", status: str | None = "done",
                      handoff_read_bytes: int | None = None) -> None:
        data = {
            "receipt_id": f"r-{sender}-{ts}",
            "from": sender,
            "runtime": "claude",
            "task": "T162",
            "ts": ts,
        }
        if status is not None:
            data["status"] = status
        if handoff_read_bytes is not None:
            data["handoff_read_bytes"] = handoff_read_bytes
        path = self.crew / "inbox" / f"{data['receipt_id']}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def handoff_agents(self, *, new_status: str = "idle") -> None:
        self.agents = [
            {"name": "helm-1", "pane_id": OLD_PANE, "tab_id": OLD_TAB,
             "agent_status": "idle"},
            {"name": "helm-1-2", "pane_id": NEW_PANE, "tab_id": NEW_TAB,
             "agent_status": new_status},
        ]

    def closes(self) -> list[list[str]]:
        return [c for c in self.dispatch_calls
                if c[:2] in (["pane", "close"], ["tab", "close"])]

    # -- ① 首报回执即接手 ------------------------------------------------
    def test_idle_successor_with_first_report_is_accepted(self):
        """继任采样 idle，但已有首报回执 → 交接完成并关闭旧舵。"""
        self.prepare()
        self.started_handoff(successor_was_working="0")
        self.handoff_agents(new_status="idle")
        self.write_receipt(ts="2026-11-10T16:18:30Z")

        result = self.make_guard().run_once()

        self.assertEqual("done", result["handoff"]["action"])
        fields = self.handoff_fields()
        self.assertEqual("done", fields["phase"])
        self.assertEqual("ok", fields["result"])
        self.assertEqual("1", fields["successorWasWorking"])
        self.assertEqual(
            [["pane", "close", "--pane", OLD_PANE, "--caller", "guard"],
             ["tab", "close", "--tab", OLD_TAB, "--caller", "guard"]],
            self.closes(),
        )
        # T230 起首报记录统一走 _record_first_report：日志改为「首报完成」，
        # firstReportAt 取回执 ts，仍证明确实按首报回执判定接手（语义不削弱）。
        self.assertEqual("2026-11-10T16:18:30Z", fields["firstReportAt"])
        self.assertTrue(any("首报完成" in line for line in self.logs))

    def test_read_bytes_without_status_counts_as_first_report(self):
        """带 handoff_read_bytes 且无 status 的回执同样证明继任已接手。"""
        self.prepare()
        self.started_handoff(successor_was_working="0")
        self.handoff_agents(new_status="idle")
        self.write_receipt(status=None, handoff_read_bytes=4096)

        result = self.make_guard().run_once()

        self.assertEqual("done", result["handoff"]["action"])
        self.assertEqual("ok", self.handoff_fields()["result"])

    def test_blocked_receipt_with_read_bytes_keeps_old_helm(self):
        """P2-3：blocked 继任的回执不能据此关闭旧舵（唯一总舵可能 blocked）。"""
        self.prepare()
        self.started_handoff(successor_was_working="0")
        self.handoff_agents(new_status="blocked")
        self.write_receipt(status="blocked", handoff_read_bytes=4096)

        guard = self.make_guard()
        for _ in range(cg.HANDOFF_STALL_ROUNDS - 1):
            self.assertEqual("wait", guard.run_once()["handoff"]["action"])
        failed = guard.run_once()

        self.assertEqual("failed", failed["handoff"]["action"])
        fields = self.handoff_fields()
        self.assertEqual("failed", fields["result"])
        self.assertIn("blocked", fields["error"])
        self.assertEqual([], self.closes())
        body = next(body for title, body in self.notify_calls
                    if "交接失败" in title)
        self.assertIn("blocked", body)

    def test_blocked_receipt_with_idle_agent_keeps_old_helm(self):
        """P2-3：即使采样 idle，blocked 回执本身也不能当接手成功。"""
        self.prepare()
        self.started_handoff(successor_was_working="0")
        self.handoff_agents(new_status="idle")
        self.write_receipt(status="blocked", handoff_read_bytes=4096)

        guard = self.make_guard()
        for _ in range(cg.HANDOFF_STALL_ROUNDS):
            result = guard.run_once()
            self.assertEqual("wait", result["handoff"]["action"])

        self.assertEqual("started", self.handoff_fields()["phase"])
        self.assertEqual([], self.closes())

    def test_receipt_before_handoff_start_does_not_count(self):
        """交接开始前的旧回执不算首报；idle 可达 → 继续等待但不失败。"""
        self.prepare()
        self.started_handoff(successor_was_working="0")
        self.handoff_agents(new_status="idle")
        self.write_receipt(ts="2026-11-10T16:00:00Z")

        guard = self.make_guard()
        for _ in range(cg.HANDOFF_STALL_ROUNDS + 2):
            result = guard.run_once()
            self.assertEqual("wait", result["handoff"]["action"])

        self.assertEqual("started", self.handoff_fields()["phase"])
        self.assertNotEqual("failed", self.handoff_fields().get("result"))
        self.assertEqual([], self.closes())

    # -- ② idle 不累计失败轮次 -------------------------------------------
    def test_idle_without_first_report_waits_without_failing(self):
        """idle 属可达状态：超过 N 轮也不记 failed、不关旧舵。"""
        self.prepare()
        self.started_handoff(successor_was_working="0")
        self.handoff_agents(new_status="idle")

        guard = self.make_guard()
        for _ in range(cg.HANDOFF_STALL_ROUNDS * 2):
            result = guard.run_once()
            self.assertEqual("wait", result["handoff"]["action"])

        self.assertEqual("started", self.handoff_fields()["phase"])
        self.assertNotEqual("failed", self.handoff_fields().get("result"))
        self.assertFalse(any("交接失败" in title for title, _ in self.notify_calls))
        self.assertEqual([], self.closes())

    def test_missing_successor_still_fails_after_threshold(self):
        """继任不存在仍按 N 轮 failed（不因 idle 宽容而放宽 missing）。"""
        self.prepare()
        self.started_handoff()
        self.agents = [
            {"name": "helm-1", "pane_id": OLD_PANE, "tab_id": OLD_TAB,
             "agent_status": "idle"},
        ]

        guard = self.make_guard()
        for _ in range(cg.HANDOFF_STALL_ROUNDS - 1):
            self.assertEqual("wait", guard.run_once()["handoff"]["action"])
        failed = guard.run_once()

        self.assertEqual("failed", failed["handoff"]["action"])
        self.assertEqual("failed", self.handoff_fields()["result"])
        self.assertIn("不存在", self.handoff_fields()["error"])

    def test_blocked_successor_still_fails_after_threshold(self):
        """继任 blocked 仍按 N 轮 failed。"""
        self.prepare()
        self.started_handoff()
        self.handoff_agents(new_status="blocked")

        guard = self.make_guard()
        for _ in range(cg.HANDOFF_STALL_ROUNDS - 1):
            self.assertEqual("wait", guard.run_once()["handoff"]["action"])
        failed = guard.run_once()

        self.assertEqual("failed", failed["handoff"]["action"])
        self.assertEqual("failed", self.handoff_fields()["result"])
        self.assertIn("blocked", self.handoff_fields()["error"])

    # -- ③ failed 后可恢复 ------------------------------------------------
    def test_failed_handoff_with_first_report_recovers(self):
        """已 failed 的交接：继任后面产出首报回执 → 自愈为 done/ok。"""
        self.prepare()
        self.failed_handoff()
        self.handoff_agents(new_status="idle")
        self.write_receipt(ts="2026-11-10T16:18:30Z")

        guard = self.make_guard()
        guard.run_once()

        fields = self.handoff_fields()
        self.assertEqual("done", fields["phase"])
        self.assertEqual("ok", fields["result"])
        self.assertEqual("1", fields["successorWasWorking"])
        self.assertIn("recoveredAt", fields)
        self.assertEqual("helm-1-2", guard.helm)
        # 自愈清 reclaim 标记后，旧舵残留回收路径应照常执行一次并留痕。
        self.assertTrue(fields.get("reclaim"))
        self.assertTrue(any("失败已恢复" in line for line in self.logs))

    def test_failed_after_wait_uses_started_at_for_recovery(self):
        """P1-1：真实写入路径——failed.time=失败时刻，自愈须用 startedAt。"""
        self.prepare()
        self.started_handoff(successor_was_working="0")
        self.agents = [
            {"name": "helm-1", "pane_id": OLD_PANE, "tab_id": OLD_TAB,
             "agent_status": "idle"},
        ]
        guard = self.make_guard()
        for _ in range(cg.HANDOFF_STALL_ROUNDS - 1):
            self.assertEqual("wait", guard.run_once()["handoff"]["action"])
        failed = guard.run_once()
        self.assertEqual("failed", failed["handoff"]["action"])
        fields = self.handoff_fields()
        # 真实失败写入把 time 改成失败时刻；startedAt 保留交接起始时刻。
        self.assertNotEqual(HANDOFF_TIME, fields["time"])
        self.assertEqual(HANDOFF_TIME, fields["startedAt"])
        # 继任首报落在交接起始与失败时刻之间（现场 09:35:42 vs failed 09:41）。
        self.handoff_agents(new_status="idle")
        self.write_receipt(ts="2026-11-10T16:18:30Z")
        guard.run_once()
        fields = self.handoff_fields()
        self.assertEqual("done", fields["phase"])
        self.assertEqual("ok", fields["result"])
        self.assertIn("recoveredAt", fields)

    def test_legacy_failed_handoff_backfills_started_at_and_recovers(self):
        """T163/P2-1：旧格式无 startedAt，等待失败后按原起始时刻自愈。"""
        self.prepare()
        self.started_handoff_legacy(successor_was_working="0")
        self.agents = [
            {"name": "helm-1", "pane_id": OLD_PANE, "tab_id": OLD_TAB,
             "agent_status": "idle"},
        ]
        guard = self.make_guard()
        for _ in range(cg.HANDOFF_STALL_ROUNDS - 1):
            self.assertEqual("wait", guard.run_once()["handoff"]["action"])
        failed = guard.run_once()
        self.assertEqual("failed", failed["handoff"]["action"])
        fields = self.handoff_fields()
        # 失败仍把 time 改写为失败时刻，但须回填原始起始时刻到 startedAt。
        self.assertNotEqual(HANDOFF_TIME, fields["time"])
        self.assertEqual(HANDOFF_TIME, fields["startedAt"])
        # 继任首报发生在交接起始与失败之间 → 自愈 done/ok。
        self.handoff_agents(new_status="idle")
        self.write_receipt(ts="2026-11-10T16:18:30Z")
        guard.run_once()
        fields = self.handoff_fields()
        self.assertEqual("done", fields["phase"])
        self.assertEqual("ok", fields["result"])
        self.assertIn("recoveredAt", fields)

    def test_legacy_failed_handoff_without_receipt_stays_failed(self):
        """T163 反向：旧格式失败后继任仍无首报回执 → 保持 failed，不自愈。"""
        self.prepare()
        self.started_handoff_legacy(successor_was_working="0")
        self.agents = [
            {"name": "helm-1", "pane_id": OLD_PANE, "tab_id": OLD_TAB,
             "agent_status": "idle"},
        ]
        guard = self.make_guard()
        for _ in range(cg.HANDOFF_STALL_ROUNDS - 1):
            self.assertEqual("wait", guard.run_once()["handoff"]["action"])
        self.assertEqual("failed", guard.run_once()["handoff"]["action"])
        # 继任在册但没有任何回执：自愈条件不成立，失败结论保持。
        self.handoff_agents(new_status="idle")
        guard.run_once()
        fields = self.handoff_fields()
        self.assertEqual("failed", fields["result"])
        self.assertNotIn("recoveredAt", fields)
        self.assertEqual([], self.closes())

    def test_recovery_resets_attempted_and_allows_next_handoff(self):
        """P1-2：自愈后须复位 attempted，同进程内继任再达阈值可再次交接。"""
        self.prepare()
        self.failed_handoff()
        self.handoff_agents(new_status="idle")
        self.write_receipt()
        self.pane_outputs[NEW_PANE] = "ctx 100k/1M"
        guard = self.make_guard()
        guard.handoff_attempted = True

        guard.run_once()
        fields = self.handoff_fields()
        self.assertEqual("done", fields["phase"])
        self.assertEqual("ok", fields["result"])
        self.assertFalse(guard.handoff_attempted)

        self.pane_outputs[NEW_PANE] = "ctx 650k/1M"
        result = guard.run_once()
        self.assertEqual("started", result["handoff"]["action"])
        self.assertEqual("helm-1-2", self.handoff_fields()["old"])
        # T230 扁平递增命名：夹具未落 helm.name-seq，旧名剥离后 seq 从 1 起。
        self.assertEqual("helm-r1", self.handoff_fields()["new"])

    def test_failed_handoff_with_live_successor_keeps_scene_no_retry(self):
        """P2-2：失败继任仍在册时不新建继任（避免孤儿/双活），保留现场等人工。"""
        self.prepare(ctx="ctx 650k/1M")
        self.failed_handoff()
        self.handoff_agents(new_status="idle")

        result = self.make_guard().run_once()

        self.assertEqual("none", result["handoff"]["action"])
        self.assertEqual(
            [], [c for c in self.dispatch_calls if c[:2] == ["tab", "create"]])
        self.assertEqual("failed", self.handoff_fields()["result"])
        self.assertTrue(any("保留" in line for line in self.logs))

    def test_idle_without_first_report_reminds_after_long_window(self):
        """P2-4：idle 无首报长窗仍在等待 → 一次提醒人工，不改判定口径。"""
        self.prepare()
        self.started_handoff(successor_was_working="0")
        self.handoff_agents(new_status="idle")
        guard = self.make_guard()
        for _ in range(cg.HANDOFF_IDLE_REMIND_ROUNDS):
            self.assertEqual("wait", guard.run_once()["handoff"]["action"])
        self.assertEqual(
            1, len([1 for title, _ in self.notify_calls if "交接等待" in title]))
        self.assertEqual("started", self.handoff_fields()["phase"])
        guard.run_once()
        self.assertEqual(
            1, len([1 for title, _ in self.notify_calls if "交接等待" in title]))

    def test_failed_handoff_without_evidence_retries_auto_handoff(self):
        """无首报证据时按 config helm 有界重试，不再永久卡死。"""
        self.prepare(ctx="ctx 650k/1M")
        self.failed_handoff()
        self.agents = [
            {"name": "helm-1", "pane_id": OLD_PANE, "tab_id": OLD_TAB,
             "agent_status": "idle"},
        ]

        result = self.make_guard().run_once()

        self.assertEqual("started", result["handoff"]["action"])
        fields = self.handoff_fields()
        self.assertEqual("started", fields["phase"])
        self.assertEqual("1", fields["retry"])
        self.assertEqual(
            1, len([c for c in self.dispatch_calls if c[:2] == ["tab", "create"]]))
        self.assertTrue(any("恢复自动交接" in line for line in self.logs))

    def test_failed_handoff_retry_stops_at_limit(self):
        """重试达上限后停止并等人工，不再无限新建继任。"""
        self.prepare(ctx="ctx 650k/1M")
        self.failed_handoff(retry=cg.HANDOFF_MAX_RETRIES)
        self.agents = [
            {"name": "helm-1", "pane_id": OLD_PANE, "tab_id": OLD_TAB,
             "agent_status": "idle"},
        ]

        guard = self.make_guard()
        self.assertEqual("none", guard.run_once()["handoff"]["action"])
        self.assertEqual("none", guard.run_once()["handoff"]["action"])
        self.assertEqual([], self.dispatch_calls)
        self.assertEqual(
            1, len([line for line in self.logs if "自动重试上限" in line]))


class IsoParseDedupTest(unittest.TestCase):
    """P2-1：时间解析复用 crew_util.parse_iso_epoch，不重复实现。"""

    def test_shared_parse_iso_epoch_used(self):
        self.assertFalse(hasattr(cg, "iso_epoch"))
        self.assertEqual(
            cg.crew_util.parse_iso_epoch("2026-11-10T16:18:30Z"),
            cg.crew_util.parse_iso_epoch("2026-11-10T16:18:30+00:00"))
        self.assertIsNone(cg.crew_util.parse_iso_epoch("not-a-time"))


if __name__ == "__main__":
    unittest.main()
