#!/usr/bin/env python3
"""T104 guard 状态告警刷屏：状态词表、告警去重、增量快照对齐回归。

- 状态解析识别 🔁/❌/🔴/待排期 等既有形态；未知形态仍按 todo + 告警。
- guard 同一告警只记一次（状态变化再记一次，恢复后再复发再记）。
- 状态变化增量与当前快照对齐：已完成/旧状态不再作为新增增量补发。
"""

from __future__ import annotations

import unittest

from t141_t104_helpers import backlog_doc, cg, portfolio, row, GuardBase


class BacklogMarkerTest(unittest.TestCase):
    def parse_one(self, cell: str):
        text = portfolio([row("T1", cell)])
        doc = backlog_doc.parse_backlog_text(text)
        return doc.items[0], doc

    def test_rework_marker_is_queue_not_warning(self):
        item, doc = self.parse_one(
            "🔁 部分失效（FB-073 回归，T114 接手）")
        self.assertEqual(item.status, backlog_doc.PAUSED_QUEUED)
        self.assertEqual(item.bucket, backlog_doc.BUCKET_QUEUE)
        self.assertEqual(doc.warnings, [])

    def test_merged_marker_is_duplicate_archive(self):
        item, doc = self.parse_one("🔁 并入 T130（同一状态模型）")
        self.assertEqual(item.status, backlog_doc.ARCHIVED_DUPLICATE)
        self.assertEqual(item.bucket, backlog_doc.BUCKET_EXCLUDED)
        self.assertEqual(doc.warnings, [])

    def test_failed_and_red_markers_are_blocked(self):
        for cell in ("❌ 验收不通过", "🔴 阻塞或偏差"):
            with self.subTest(cell=cell):
                item, doc = self.parse_one(cell)
                self.assertEqual(item.status, backlog_doc.BLOCKED)
                self.assertEqual(doc.warnings, [])

    def test_bare_scheduled_word_is_paused(self):
        item, doc = self.parse_one("待排期（停滞批次）")
        self.assertEqual(item.status, backlog_doc.PAUSED_SCHEDULED)
        self.assertEqual(doc.warnings, [])

    def test_unknown_shape_still_todo_with_warning(self):
        item, doc = self.parse_one("待定")
        self.assertEqual(item.status, backlog_doc.TODO)
        self.assertTrue(item.warning)
        self.assertEqual(len(doc.warnings), 1)


class BacklogWarningDedupTest(GuardBase):
    def test_same_unknown_status_logged_once(self):
        self.write_fixture([row("T92", "待定")])
        guard = self.make_guard()
        guard.run_once()
        guard.run_once()
        warnings = [line for line in self.logs if "Backlog 状态告警" in line]
        self.assertEqual(len(warnings), 1, "同一状态只记一次，不每轮刷")

    def test_status_change_logged_again(self):
        self.write_fixture([row("T92", "待定")])
        guard = self.make_guard()
        guard.run_once()
        self.write_fixture([row("T92", "另一种未知形态")])
        guard.run_once()
        self.write_fixture([row("T92", "另一种未知形态")])
        guard.run_once()
        warnings = [line for line in self.logs if "Backlog 状态告警" in line]
        self.assertEqual(len(warnings), 2, "状态变化再记一次，同状态不重复")

    def test_completed_row_not_warned(self):
        self.write_fixture([row("T92", "✅ 已完成")])
        guard = self.make_guard()
        guard.run_once()
        guard.run_once()
        self.assertEqual(
            [line for line in self.logs if "Backlog 状态告警" in line], [])


class NotifyReconcileTest(GuardBase):
    def test_stale_added_dropped_when_item_completed(self):
        pending = {"changes": {"paused": {
            "added": ["⏸ 排队：T7 已完成项"], "removed": []}}}
        out = cg.Guard._reconcile_notify(pending, {}, {"paused": []})
        self.assertIsNone(out, "已完成项不再作为新增增量补发")

    def test_genuine_removed_kept(self):
        pending = {"changes": {"paused": {
            "added": [], "removed": ["⏸ 排队：T7 已移出项"]}}}
        out = cg.Guard._reconcile_notify(pending, {}, {"paused": []})
        self.assertEqual(out["changes"]["paused"]["removed"],
                         ["⏸ 排队：T7 已移出项"])

    def test_new_change_still_delivered_with_stale_dropped(self):
        pending = {"changes": {"paused": {
            "added": ["⏸ 排队：T7 旧项"], "removed": []}}}
        changes = {"paused": {"added": ["⏸ 排队：T8 新项"], "removed": []}}
        buckets = {"paused": ["⏸ 排队：T8 新项"]}
        out = cg.Guard._reconcile_notify(pending, changes, buckets)
        self.assertEqual(out["changes"]["paused"]["added"], ["⏸ 排队：T8 新项"])

    def test_swallowed_stale_add_reconciled_before_replay(self):
        self.write_fixture([row("T9", "⏸ 待排期")])
        guard = self.make_guard()
        self.now[0] = 1_000_000.0
        self.assertEqual(guard.run_once()["woke"], False, "首轮建基线静默")
        # T7 进入排队 → 本轮有叫醒机会，但强制冷却把增量吞进 pendingNotify
        self.write_fixture([row("T9", "⏸ 待排期"),
                            row("T7", "⏸ 待排期")])
        self.now[0] += 700
        guard.last_wake_at = self.now[0]  # 冷却中，变化留待补发
        self.assertFalse(guard.run_once()["woke"])
        self.prompts.clear()
        # T7 已完成（离开暂停快照）→ 冷却期满不应把旧新增补发出来
        self.write_fixture([row("T9", "⏸ 待排期"),
                            row("T7", "✅ 已完成")])
        self.now[0] += 700
        result = guard.run_once()
        self.assertFalse(result["woke"], "已完成项不得作为新增增量叫醒")
        self.assertEqual(self.prompts, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
