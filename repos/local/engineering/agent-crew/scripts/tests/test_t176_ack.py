#!/usr/bin/env python3
"""T176 A3：crew-msg ack 核收自动标读。

- status=done：ack 读取后自动标读；
- status=blocked/captain：不自动标读，需 --confirm 人工确认后才标读；
- 回执不存在 → rc=1；read 默认只读不标（既有语义回归由 test_t84 覆盖）。
"""

from __future__ import annotations

import json
import unittest

from test_crew_msg import CrewDirTestBase, cm, make_receipt


class AckTest(CrewDirTestBase):
    def setUp(self):
        super().setUp()
        self.cursor_file = self.crew / "inbox-read-cursor.json"
        for index, (rid, status) in enumerate(
                (("r-done", "done"), ("r-blocked", "blocked"),
                 ("r-captain", "captain"))):
            cm.write_receipt(
                self.crew,
                make_receipt(receipt_id=rid, status=status,
                             ts=f"2026-12-05T00:00:0{index}Z"),
                push=False,
            )

    def _run_ack(self, *args):
        return self._run(["ack", *args, "--crew-dir", str(self.crew)])

    def _read_ids(self) -> set[str]:
        if not self.cursor_file.exists():
            return set()
        return set(json.loads(self.cursor_file.read_text(
            encoding="utf-8"))["read"])

    def test_ack_done_marks_read(self):
        code, out, err = self._run_ack("r-done")
        self.assertEqual(0, code, err)
        self.assertIn("r-done", out)
        self.assertEqual({"r-done"}, self._read_ids())

    def test_ack_blocked_needs_confirm(self):
        code, out, err = self._run_ack("r-blocked")
        self.assertEqual(0, code, err)
        self.assertIn("blocked", out + err)
        self.assertIn("--confirm", err)
        self.assertEqual(set(), self._read_ids())

    def test_ack_blocked_confirm_marks_read(self):
        code, _out, err = self._run_ack("r-blocked", "--confirm")
        self.assertEqual(0, code, err)
        self.assertEqual({"r-blocked"}, self._read_ids())

    def test_ack_captain_needs_confirm(self):
        code, _out, err = self._run_ack("r-captain")
        self.assertEqual(0, code, err)
        self.assertEqual(set(), self._read_ids())
        code, _out, err = self._run_ack("r-captain", "--confirm")
        self.assertEqual(0, code, err)
        self.assertEqual({"r-captain"}, self._read_ids())

    def test_ack_missing_receipt_rc1(self):
        code, _out, err = self._run_ack("no-such")
        self.assertEqual(1, code)
        self.assertIn("不存在", err)

    def test_ack_json_output(self):
        code, out, err = self._run_ack("r-done", "--json")
        self.assertEqual(0, code, err)
        payload = json.loads(out)
        self.assertEqual("r-done", payload["receipt_id"])
        self.assertEqual("done", payload["status"])
        self.assertTrue(payload["marked"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
