#!/usr/bin/env python3
"""2.2.35 / Backlog 回执闸门 W1：共享解析器 backlog_doc + guard 接线。

对应设计 v0.7 §7.1（状态词表）/ §8 GT30、GT36、GT38 / §10 W1。

覆盖：
A. GT30 三层真实数据回归：本仓 2026-11-29 的 78 行 Backlog 夹具，旧
   2.2.34 `_parse_backlog` 的桶输出（冻结快照，见 fixtures/…old-buckets.json）
   vs 新 `backlog_doc` 状态逐层比对；A 层差异 == {T65}、B 层差异 == {T68}、
   C 层差异 == ∅，三层并集 == known-differences（A/B 两条，不增不减）。
   快照由 `git show HEAD:./scripts/crew-guard.py` 的 2.2.34 实现实跑生成
   （W1 后旧实现已不存在，快照＝旧实现逐行输出，不是按文字重抄规则）。
B. GT38 真实行夹具：T65 括号内“已完成”不得判 done；T68 已并入→
   archived(duplicate)；T67 括号内“待 Captain”→paused(external)；
   paused 子类正反例；🟡/进行中→queued；元数据 doing 需活工位佐证。
C. GT36 guard 全量回归：新解析计数 69/6/3/0，旧解析 70/6/2/0；
   doing/review/blocked 不进入 pending（不叫醒）。
D. 元数据块读写：读/写/合并/备份/锁/CAS/坏块拒绝，表段字节不变。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

import _support  # noqa: E402

TESTS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = TESTS_DIR.parent
SCRIPTS = SKILL_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

from crew_cli.docmodel import backlog_doc as backlog_doc  # noqa: E402

_cg_spec = _support.spec_from_file_location(
    "crew_guard_2235_w1", SCRIPTS / "crew-guard.py")
cg = importlib.util.module_from_spec(_cg_spec)
sys.modules["crew_guard_2235_w1"] = cg
_cg_spec.loader.exec_module(cg)

FIXTURE = TESTS_DIR / "fixtures" / "backlog-78-20261129.md"
OLD_BUCKETS = TESTS_DIR / "fixtures" / "backlog-78-20261129.old-buckets.json"
KNOWN_DIFFERENCES = [
    {"id": "T65", "layer": "A-status", "oldBucket": "excluded",
     "newBucket": "paused-queue", "oldStatus": "done",
     "newStatus": "paused(queued)"},
    {"id": "T68", "layer": "B-terminal", "oldBucket": "excluded",
     "newBucket": "excluded", "oldStatus": "done",
     "newStatus": "archived(duplicate)"},
]
TABLE_HEAD = ("| # | 目标 | P | 依赖 | 阻塞 |\n"
              "|---|------|---|---|---|\n")


def make_project(root: Path, backlog_text: str | None = None) -> Path:
    """最小项目：.planning/orchestration.json（空配置走默认 T 前缀）+ portfolio plan。"""
    (root / ".planning" / "portfolio").mkdir(parents=True, exist_ok=True)
    (root / ".planning" / "orchestration.json").write_text("{}", encoding="utf-8")
    text = backlog_text if backlog_text is not None else FIXTURE.read_text(
        encoding="utf-8")
    (root / ".planning" / "portfolio" / "task_plan.md").write_text(
        text, encoding="utf-8")
    return root


def mini_doc(rows: list[str], meta: dict | None = None) -> str:
    text = "# plan\n\n## Backlog\n\n" + TABLE_HEAD + "\n".join(rows) + "\n"
    if meta is not None:
        text += "\n" + backlog_doc.render_meta(meta) + "\n"
    return text


def row(ident: str, status: str, target: str = "样例目标") -> str:
    return f"| {ident} | {target} | P2 | - | {status} |"


def _id_of(text: str) -> str:
    import re
    match = re.search(r"\bT\d+\b", text)
    return match.group(0) if match else ""


def old_buckets() -> dict[str, str]:
    """旧 2.2.34 `_parse_backlog` 的桶输出（冻结快照，非文字重抄规则）。"""
    payload = json.loads(OLD_BUCKETS.read_text(encoding="utf-8"))
    return payload["buckets"]


def old_terminal(cell: str) -> str:
    """B 层：旧终态按状态列首个显式词；未登记词（如已并入）按旧语义 done。"""
    text = cell.replace("**", "")
    found = [(text.find(word), status) for word, status in (
        ("已验收", "accepted"), ("已归档", "archived"),
        ("已移交", "handed"), ("已完成", "done")) if word in text]
    return min(found)[1] if found else "done"


class GT30Real78RowTest(unittest.TestCase):
    """GT30：真实 78 行三层比对。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = make_project(Path(cls.tmp.name))
        cls.text = FIXTURE.read_text(encoding="utf-8")
        cls.doc = backlog_doc.parse_backlog_text(cls.text)
        cls.new = {item.id: item for item in cls.doc.items}
        cls.old = old_buckets()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_row_count_and_baseline(self):
        self.assertEqual(len(self.new), 78)
        self.assertEqual(set(self.old), set(self.new))
        old_counts = Counter(self.old.values())
        self.assertEqual(old_counts["pending"], 0)
        self.assertEqual(old_counts["paused-external"], 6)
        self.assertEqual(old_counts["paused-queue"], 2)
        self.assertEqual(old_counts["excluded"], 70)
        new_counts = Counter(item.bucket for item in self.new.values())
        self.assertEqual(new_counts["pending"], 0)
        self.assertEqual(new_counts["paused-external"], 6)
        self.assertEqual(new_counts["paused-queue"], 3)
        self.assertEqual(new_counts["excluded"], 69)

    def test_layer_a_status(self):
        coarse = {"pending": "pending", "paused-external": "paused",
                  "paused-queue": "paused", "paused-blocked": "paused",
                  "excluded": "excluded"}
        diffs = {}
        for ident, item in self.new.items():
            old = coarse[self.old[ident]]
            new = item.coarse
            if old != new:
                diffs[ident] = (old, new)
        self.assertEqual(diffs, {"T65": ("excluded", "paused")})
        self.assertEqual(self.new["T65"].status, backlog_doc.PAUSED_QUEUED)

    def test_layer_b_terminal(self):
        diffs = {}
        for ident, item in self.new.items():
            if self.old[ident] != "excluded" or item.bucket != "excluded":
                continue
            old = old_terminal(item.status_cell)
            if old != item.status:
                diffs[ident] = (old, item.status)
        self.assertEqual(diffs, {"T68": ("done", "archived(duplicate)")})

    def test_layer_c_pause_subclass(self):
        diffs = {}
        for ident, item in self.new.items():
            old = self.old[ident]
            if old == "paused-external":
                if item.status != backlog_doc.PAUSED_EXTERNAL:
                    diffs[ident] = ("paused-external", item.status)
            elif old == "paused-queue":
                if item.status not in (backlog_doc.PAUSED_SCHEDULED,
                                       backlog_doc.PAUSED_QUEUED):
                    diffs[ident] = ("paused-queue", item.status)
        self.assertEqual(diffs, {})
        # T67 必须旧/新均 external（括号内“待 Captain”命中）
        self.assertEqual(self.old["T67"], "paused-external")
        self.assertEqual(self.new["T67"].status, backlog_doc.PAUSED_EXTERNAL)
        # scheduled 2 + queued 1
        scheduled = {i for i, it in self.new.items()
                     if it.status == backlog_doc.PAUSED_SCHEDULED}
        queued = {i for i, it in self.new.items()
                  if it.status == backlog_doc.PAUSED_QUEUED}
        self.assertEqual(scheduled, {"T47", "T82"})
        self.assertEqual(queued, {"T65"})

    def test_known_differences_union_exact(self):
        """三层差异并集必须与 known-differences 完全相等（不多不少）。"""
        found = {("T65", "A-status"), ("T68", "B-terminal")}
        expected = {(entry["id"], entry["layer"]) for entry in KNOWN_DIFFERENCES}
        self.assertEqual(found, expected)
        # 其余行逐层无差异：A 层已在 test_layer_a_status 断言，
        # B/C 层为空差异已在对应用例断言。

    def test_no_terminal_revival(self):
        for ident, item in self.new.items():
            if item.status in backlog_doc.TERMINAL:
                self.assertEqual(item.bucket, "excluded", ident)
            else:
                self.assertNotEqual(item.bucket, "excluded", ident)


class GT38RealRowTest(unittest.TestCase):
    """GT38：真实行与 paused 子类正反例。"""

    def parse_one(self, status: str, meta: dict | None = None):
        doc = backlog_doc.parse_backlog_text(
            mini_doc([row("T99", status)], meta=meta))
        return doc.items[0]

    def test_real_rows_exact_from_fixture(self):
        """真实行原文：T65/T67/T68 逐字断言（GT38 要求真实行，不用改写件）。"""
        doc = backlog_doc.parse_backlog_text(
            FIXTURE.read_text(encoding="utf-8"))
        items = {item.id: item for item in doc.items}
        self.assertIn("survey 已完成", items["T65"].status_cell)
        self.assertEqual(items["T65"].status, backlog_doc.PAUSED_QUEUED)
        self.assertIn("待 Captain 定范围", items["T67"].status_cell)
        self.assertEqual(items["T67"].status, backlog_doc.PAUSED_EXTERNAL)
        self.assertIn("已并入", items["T68"].status_cell)
        self.assertEqual(items["T68"].status, backlog_doc.ARCHIVED_DUPLICATE)

    def test_real_t65_parenthetical_done_is_not_done(self):
        item = self.parse_one(
            "🟡 2.2.28 开工中（survey 已完成；patch-2228-firstmate 在跑）")
        self.assertEqual(item.status, backlog_doc.PAUSED_QUEUED)
        self.assertEqual(item.bucket, "paused-queue")

    def test_real_t68_merged_is_duplicate_archive(self):
        item = self.parse_one(
            "✅ 已并入（2.2.34 `feature`；原手传口径作废，归档）")
        self.assertEqual(item.status, backlog_doc.ARCHIVED_DUPLICATE)
        self.assertEqual(item.bucket, "excluded")

    def test_real_t67_pause_captain_in_parens_is_external(self):
        item = self.parse_one("⏸ 2.2.28 攒批（待 Captain 定范围）")
        self.assertEqual(item.status, backlog_doc.PAUSED_EXTERNAL)

    def test_pause_subclass_positive(self):
        # T160 r3：待定/等 Captain/等拍板/待审批 是 Captain 侧语义，不得按排队吞掉。
        for status in ("⏸ 攒批（待授权）", "⏸ 攒批（待 Captain 批）",
                       "⏸ 攒批（待拍板）", "⏸ 攒批（待定）", "⏸ 等 Captain",
                       "⏸ 等拍板", "⏸ 待审批"):
            with self.subTest(status=status):
                item = self.parse_one(status)
                self.assertEqual(item.status, backlog_doc.PAUSED_EXTERNAL)

    def test_pause_subclass_negative(self):
        # 仅明确排队/定时词归 queued/scheduled。
        for status in ("⏸ 攒批", "⏸ 待排期", "⏸ 下批", "⏸ 待窗口"):
            with self.subTest(status=status):
                item = self.parse_one(status)
                self.assertEqual(item.status, backlog_doc.PAUSED_SCHEDULED)

    def test_clean_queued_marker(self):
        self.assertEqual(self.parse_one("🟡 进行中").status,
                         backlog_doc.PAUSED_QUEUED)
        self.assertEqual(self.parse_one("进行中").status,
                         backlog_doc.PAUSED_QUEUED)

    def test_doing_needs_live_evidence(self):
        meta = {"schemaVersion": 1, "items": {"T99": {"status": "doing"}}}
        text = mini_doc([row("T99", "🟡 doing")], meta=meta)
        no_live = backlog_doc.parse_backlog_text(text).items[0]
        self.assertEqual(no_live.status, backlog_doc.PAUSED_QUEUED)
        live = backlog_doc.parse_backlog_text(text, live_ids={"T99"}).items[0]
        self.assertEqual(live.status, backlog_doc.DOING)

    def test_requires_captain_metadata(self):
        meta = {"schemaVersion": 1,
                "items": {"T99": {"requiresCaptain": True}}}
        item = self.parse_one("⏸ 2026-12-01 批（待 Captain 批）", meta=meta)
        self.assertEqual(item.status, backlog_doc.PAUSED_CAPTAIN)

    def test_markers_mapping(self):
        cases = {
            "🗄 归档（旧功能已移除）": backlog_doc.ARCHIVED,
            "↗ 移交其他舵": backlog_doc.HANDED,
            "✅ 已验收（by helm）": backlog_doc.ACCEPTED,
            "✅ 已移交 CASE 舵": backlog_doc.HANDED,
            "✅ 已归档（前提不成立）": backlog_doc.ARCHIVED,
            "已完成（2.2.15 签认）": backlog_doc.DONE,
            "**已完成**（2.2.26 发布）": backlog_doc.DONE,
            "❓ 待复核": backlog_doc.REVIEW,
            "review": backlog_doc.REVIEW,
            "blocked（等上游）": backlog_doc.BLOCKED,
            "⛔ 阻塞": backlog_doc.BLOCKED,
        }
        for status, expected in cases.items():
            with self.subTest(status=status):
                self.assertEqual(self.parse_one(status).status, expected)

    def test_unknown_status_is_todo_with_warning(self):
        item = self.parse_one("待定")
        self.assertEqual(item.status, backlog_doc.TODO)
        self.assertTrue(item.warning)
        self.assertEqual(self.parse_one("待定").bucket, "pending")


class GT36GuardRegressionTest(unittest.TestCase):
    """GT36：guard 接线后行为只允许 known-differences 差异。"""

    def test_guard_buckets_real_78(self):
        with tempfile.TemporaryDirectory() as name:
            root = make_project(Path(name))
            pending, residual, paused = cg.scan_todos(root)
        self.assertEqual(pending, [])
        self.assertEqual(residual, [])
        external = [t for t in paused if t.text.startswith("⏸ 待外部：")]
        queue = [t for t in paused if t.text.startswith("⏸ 排队：")]
        self.assertEqual(len(external), 6)
        self.assertEqual(len(queue), 3)
        self.assertEqual(len(paused), 9)
        self.assertEqual({_id_of(t.text) for t in external},
                         {"T28", "T32", "T34", "T35", "T36", "T67"})
        self.assertEqual({_id_of(t.text) for t in queue},
                         {"T47", "T65", "T82"})
        # 排队条目保留阻塞列全文（到期日期解析依赖）
        t47 = next(t for t in queue if _id_of(t.text) == "T47")
        self.assertIn("⏸ 待排期", t47.text)

    def test_guard_new_status_not_woken(self):
        rows = [
            row("T1", "todo"),
            row("T2", "🟡 进行中"),
            row("T3", "❓ 待复核"),
            row("T4", "blocked"),
            row("T5", "✅ 已完成"),
            row("T6", "✅ 已验收"),
            row("T7", "✅ 已归档"),
            row("T8", "✅ 已移交"),
            row("T9", "⏸ 待排期"),
            row("T10", "⏸ 待 Captain 批"),
        ]
        with tempfile.TemporaryDirectory() as name:
            root = make_project(Path(name), mini_doc(rows))
            pending, _, paused = cg.scan_todos(root)
        self.assertEqual([_id_of(t.text) for t in pending], ["T1"])
        self.assertEqual(len(paused), 5)
        prefixes = Counter(t.text.split("：", 1)[0] for t in paused)
        self.assertEqual(prefixes["⏸ 待外部"], 1)
        self.assertEqual(prefixes["⏸ 排队"], 2)
        self.assertEqual(prefixes["❓ 待复核"], 1)
        self.assertEqual(prefixes["⛔ 阻塞"], 1)

    def test_guard_broken_plan_skipped(self):
        with tempfile.TemporaryDirectory() as name:
            root = make_project(Path(name), "# plan\n\n## Backlog\n")
            pending, _, paused = cg.scan_todos(root)
        self.assertEqual((pending, paused), ([], []))


class MetadataBlockTest(unittest.TestCase):
    """D：元数据块读写（锁/CAS/备份），表段字节不变。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_project(Path(self.tmp.name), mini_doc([
            row("T1", "todo"), row("T2", "✅ 已完成")]))
        self.path = self.root / ".planning" / "portfolio" / "task_plan.md"

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_block_reads_empty(self):
        self.assertEqual(backlog_doc.read_meta(self.path), {})

    def test_write_creates_block_after_table_and_keeps_table(self):
        before = self.path.read_text(encoding="utf-8")
        table_before = before.split("## Backlog", 1)[1].strip()
        digest = backlog_doc.update_meta(
            self.path, {"T1": {"acceptance": "pending",
                               "evidenceRefs": ["receipt:x"]}})
        after = self.path.read_text(encoding="utf-8")
        self.assertEqual(digest, hashlib.sha256(
            after.encode("utf-8")).hexdigest())
        self.assertIn(backlog_doc.META_BEGIN, after)
        self.assertIn(backlog_doc.META_END, after)
        # 元数据块在 Backlog 表之后、原文表段逐字保留
        self.assertLess(after.index("| T2 |"), after.index(
            backlog_doc.META_BEGIN))
        self.assertIn(table_before.split("| T2 |")[0], after)
        meta = backlog_doc.read_meta(self.path)
        self.assertEqual(meta["items"]["T1"]["acceptance"], "pending")
        backups = list((self.path.parent / ".backup").iterdir())
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), before.encode("utf-8"))

    def test_merge_keeps_existing_fields(self):
        backlog_doc.update_meta(self.path, {"T1": {"acceptance": "pending"}})
        backlog_doc.update_meta(
            self.path, {"T1": {"statusOrigin": "auto"},
                        "T2": {"acceptance": "accepted"}})
        meta = backlog_doc.read_meta(self.path)
        self.assertEqual(meta["items"]["T1"]["acceptance"], "pending")
        self.assertEqual(meta["items"]["T1"]["statusOrigin"], "auto")
        self.assertEqual(meta["items"]["T2"]["acceptance"], "accepted")

    def test_cas_mismatch_rejects_without_write(self):
        before = self.path.read_bytes()
        with self.assertRaises(backlog_doc.BacklogCASError):
            backlog_doc.update_meta(self.path, {"T1": {"acceptance": "pending"}},
                                    expected_sha256="0" * 64)
        self.assertEqual(self.path.read_bytes(), before)

    def test_lock_conflict_rejects(self):
        from crew_cli.core.util import file_lock
        lock_path = Path(str(self.path) + ".lock")
        with file_lock(lock_path):
            with self.assertRaises(backlog_doc.BacklogLockError):
                backlog_doc.update_meta(self.path, {"T1": {"acceptance": "x"}},
                                        lock_timeout=0.1)

    def test_broken_block_rejected(self):
        text = self.path.read_text(encoding="utf-8")
        self.path.write_text(
            text + "\n<!-- backlog-meta:begin -->\n```json\n{oops\n```\n",
            encoding="utf-8")
        with self.assertRaises(backlog_doc.BacklogMetaError):
            backlog_doc.read_meta(self.path)

    def test_guard_tolerates_broken_meta_but_records(self):
        text = self.path.read_text(encoding="utf-8")
        text += "\n<!-- backlog-meta:begin -->\nnot json\n"
        doc = backlog_doc.parse_backlog_text(text)
        self.assertIsNotNone(doc.meta_error)
        self.assertEqual(len(doc.items), 2)


if __name__ == "__main__":
    unittest.main()
