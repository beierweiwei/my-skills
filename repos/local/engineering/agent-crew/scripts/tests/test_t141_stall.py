#!/usr/bin/env python3
"""T141 工位接单后停滞：角色/派单模板 + guard 限次重投回归。

- 角色/派单模板：工单要素明确则直接实施、不等待二次确认（五类 worker 角色
  × claude/qoder 共享正文 + opencode 内联模板；dispatch 首注入 prompt；
  工单模板）。
- guard 停滞检测：done + 本任务无回执 + completion_seq 连续 ≥180s 未变
  → 自动重投「继续执行」最多 2 次，仍未响应 notify 升级一次，不无限重投；
  有回执 / 新输出 / working / 编排角色 / 有排队派单不介入。
"""

from __future__ import annotations

import json
import unittest

from t141_t104_helpers import SKILL_ROOT, SCRIPTS, GuardBase, iso


class StallWatchTest(GuardBase):
    NAME = "crew-fix-x"

    def setUp(self):
        super().setUp()
        self.start = self.now[0]

    def scan(self, guard, registry, agent):
        guard._scan_stalled_workers([agent], registry, self.now[0])

    def audit_rows(self, action: str | None = None) -> list[dict]:
        path = self.crew / "agent-log.jsonl"
        rows = [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line]
        return [row for row in rows
                if str(row.get("action") or "").startswith("stall-")
                and (action is None or row.get("action") == action)]

    def test_stall_reinjects_twice_then_escalates_once(self):
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        agent = self.agent(self.NAME)

        self.scan(guard, registry, agent)          # 观察起点
        self.now[0] = self.start + 120
        self.scan(guard, registry, agent)
        self.assertEqual(self.prompts, [], "未满阈值不得重投")

        self.now[0] = self.start + 190
        self.scan(guard, registry, agent)
        self.assertEqual(len(self.prompts), 1, "停滞满阈值重投一次")
        self.assertEqual(self.prompts[0][0], self.NAME)
        self.assertIn("继续执行", self.prompts[0][1])

        self.now[0] = self.start + 250
        self.scan(guard, registry, agent)
        self.assertEqual(len(self.prompts), 1, "重投间隔未到不重复")

        self.now[0] = self.start + 380
        self.scan(guard, registry, agent)
        self.assertEqual(len(self.prompts), 2, "第二次重投")

        self.now[0] = self.start + 570
        self.scan(guard, registry, agent)
        self.assertEqual(len(self.prompts), 2, "最多 2 次，不无限重投")
        self.assertEqual(len(self.notifies), 1, "仍未响应升级通知一次")
        self.assertIn("停滞", self.notifies[0][0])

        self.now[0] = self.start + 900
        self.scan(guard, registry, agent)
        self.assertEqual(len(self.notifies), 1, "升级后不反复通知")
        self.assertEqual(len(self.audit_rows("stall-detect")), 1)
        self.assertEqual(len(self.audit_rows("stall-inject")), 2)
        self.assertEqual(len(self.audit_rows("stall-escalate")), 1)

    def write_prompt(self, name: str, ts: float, *,
                     queued_flush: bool = False) -> None:
        row = {"ts": iso(ts), "action": "prompt", "agent": name,
               "role": "builder", "runtime": "claude", "task": "T141",
               "result": "ok"}
        if queued_flush:
            row["queuedFlush"] = True
        with open(self.crew / "agent-log.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def test_queued_redelivery_does_not_advance_task_start(self):
        """T141 残余：01:07 已完成回执 + 01:09 队列重投，不得把起点推到 01:09。"""
        self.write_start(self.NAME, self.start)
        self.write_receipt(self.NAME, self.start + 120,
                           changed_files=["scripts/x.py"])
        self.write_prompt(self.NAME, self.start + 150, queued_flush=True)
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        self.assertEqual(self.start,
                         guard._worker_task_starts({self.NAME})[self.NAME],
                         "队列重投行不构成新任务起点")
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "重投不得让已完成工单被误判停滞")

    def test_normal_prompt_still_advances_task_start(self):
        """对照：普通派单行仍推进起点（只豁免 queuedFlush）。"""
        self.write_start(self.NAME, self.start)
        self.write_receipt(self.NAME, self.start + 120,
                           changed_files=["scripts/x.py"])
        self.write_prompt(self.NAME, self.start + 150)
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        self.assertEqual(self.start + 150,
                         guard._worker_task_starts({self.NAME})[self.NAME])
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertGreaterEqual(len(self.prompts), 1,
                                "新派单后无回执应继续催办")

    def test_receipt_suppresses_stall_reinject(self):
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        self.write_receipt(self.NAME, self.start + 60, summary="完成",
                           changed_files=["scripts/x.py"],
                           evidence=["commit:abc1234"])
        guard = self.make_guard()
        agent = self.agent(self.NAME)

        for offset in (0, 120, 190, 380, 570):
            self.now[0] = self.start + offset
            self.scan(guard, registry, agent)
        self.assertEqual(self.prompts, [], "正常 done 有工作回执不重投")
        self.assertEqual(self.notifies, [])

    def test_first_report_does_not_suppress_stall(self):
        # P2-1：首报/就位类回执不是交付，首报后停摆仍要催。
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        self.write_receipt(self.NAME, self.start + 60, task="T141 首报",
                           summary="首报：已读完角色与工单", kind="ops")
        guard = self.make_guard()
        self.scan(guard, registry, self.agent(self.NAME))
        self.now[0] = self.start + 190
        self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(len(self.prompts), 1, "首报后停摆仍催办")

    def test_work_receipt_with_keyword_still_suppresses(self):
        # r3 P1-1：交付证据优先，摘要含「交接/就位」不得误判为首报。
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        self.write_receipt(self.NAME, self.start + 60,
                           summary="交接完成，改动见 commit",
                           changed_files=["scripts/x.py"])
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "有交付证据即工作回执，不催")

    def test_bare_done_without_evidence_still_nudged(self):
        # 无交付证据的 done 回执（含关键词或无关键词）保守不计工作回执；
        # 首报带 evidence 的例外按证据优先计入（r3 P2-1 documented trade-off）。
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        self.write_receipt(self.NAME, self.start + 60, summary="做完但没写证据",
                           task="T141")
        guard = self.make_guard()
        self.scan(guard, registry, self.agent(self.NAME))
        self.now[0] = self.start + 190
        self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(len(self.prompts), 1, "无证据回执不抑制催办")

    def test_first_report_with_evidence_counts_as_work_tradeoff(self):
        # r3 P2-1 documented trade-off：证据优先使「带 evidence 但不含关键词」
        # 的中间回执也计为工作回执（S4.3 要求完成回执带证据；真实首报
        # evidence 多为空，复核 732 份中仅此形态低频）。
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        self.write_receipt(self.NAME, self.start + 60,
                           summary="已读完角色与工单，待办如下",
                           evidence=["unit"])
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "有证据即工作回执（记录取舍）")

    def test_focused_defer_skips_without_consuming_retry(self):
        # P1-1：聚焦时复用 defer 门，不注入、不耗重试；解除后从 1/2 开始。
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        self.panes = [{"pane_id": "wQ:p1", "focused": True}]
        guard = self.make_guard()
        self.scan(guard, registry, self.agent(self.NAME))
        for offset in (190, 250, 320):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "聚焦时不得注入")
        skips = self.audit_rows("stall-skip")
        self.assertEqual(len(skips), 1, "同一 defer 原因只审计一次")
        self.assertIn("聚焦", skips[0]["reason"])

        self.panes = [{"pane_id": "wQ:p1", "focused": False}]
        self.now[0] = self.start + 400
        self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(len(self.prompts), 1, "解除后立即重投")
        self.assertEqual(self.audit_rows("stall-inject")[0]["retry"], 1,
                         "defer 期间不得消耗重试次数")
        self.now[0] = self.start + 600
        self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(len(self.prompts), 2)

    def test_pending_approval_defers_stall_reinject(self):
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        self.stuck = [{"agent": self.NAME, "call_id": "c1"}]
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "审批未闭合不得注入")
        skips = self.audit_rows("stall-skip")
        self.assertTrue(skips and "审批" in skips[0]["reason"])

    def test_output_change_resets_window(self):
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()

        self.now[0] = self.start
        self.scan(guard, registry, self.agent(self.NAME, seq=10))  # 观察起点
        self.now[0] = self.start + 190
        self.scan(guard, registry, self.agent(self.NAME, seq=10))
        self.assertEqual(len(self.prompts), 1)
        # 重投后产生新输出：completion_seq 变化 → 重新计时，不继续催
        self.now[0] = self.start + 200
        self.scan(guard, registry, self.agent(self.NAME, seq=11))
        self.now[0] = self.start + 300
        self.scan(guard, registry, self.agent(self.NAME, seq=11))
        self.assertEqual(len(self.prompts), 1, "新输出后重新计时")

    def test_working_and_missing_seq_not_reinjected(self):
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME, status="working"))
            self.scan(guard, registry, self.agent(self.NAME, seq=None))
        self.assertEqual(self.prompts, [])

    def test_orchestration_roles_excluded(self):
        self.write_start("crew-helm-x", self.start)
        registry = self.write_registry("crew-helm-x", role="helm")
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent("crew-helm-x"))
        self.assertEqual(self.prompts, [])

    def test_queued_prompt_agent_not_reinjected(self):
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        queue = self.crew / "prompt-queue"
        queue.mkdir()
        (queue / f"{self.NAME}.json").write_text("{}", encoding="utf-8")
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "有排队派单交给 flush，不催执行")

    def test_run_once_injects_stall_reminder(self):
        self.write_fixture([])
        self.write_start(self.NAME, self.start)
        self.write_registry(self.NAME)
        self.agents = [self.agent(self.NAME)]
        guard = self.make_guard()
        self.now[0] = self.start
        guard.run_once()
        self.now[0] = self.start + 190
        guard.run_once()
        self.assertTrue(any(name == self.NAME and "继续执行" in message
                            for name, message in self.prompts))


class TemplateWordingTest(unittest.TestCase):
    WORKER_ROLES = ("builder", "reviewer", "runner", "scout", "planner")

    def test_shared_worker_bodies_strengthened(self):
        for role in self.WORKER_ROLES:
            with self.subTest(role=role):
                text = (SKILL_ROOT / "templates" / "agents" / "_shared"
                        / f"{role}.body.md").read_text(encoding="utf-8")
                self.assertIn("工单要素已明确则直接实施", text)
                self.assertIn("一次问清后按工单默认继续", text)

    def test_opencode_worker_templates_strengthened(self):
        for role in self.WORKER_ROLES:
            with self.subTest(role=role):
                text = (SKILL_ROOT / "templates" / "agents" / "opencode"
                        / f"{role}.md").read_text(encoding="utf-8")
                self.assertIn("工单要素已明确则直接实施", text)

    def test_dispatch_first_inject_prompt_strengthened(self):
        text = (SCRIPTS / "dispatch.py").read_text(encoding="utf-8")
        self.assertIn("工单要素已明确则直接实施", text)
        self.assertIn("一次问清后按工单默认继续", text)

    def test_ticket_template_has_execution_discipline(self):
        text = (SKILL_ROOT / "templates" / "_templates" / "ticket.md"
                ).read_text(encoding="utf-8")
        self.assertIn("不等待二次确认", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
