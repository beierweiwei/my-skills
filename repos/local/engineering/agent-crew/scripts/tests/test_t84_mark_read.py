#!/usr/bin/env python3
"""T84/FB-067：核收读→判→标读（read --mark-read / ls --mark-read --quiet）。

- 默认 `read` 只读不标（保持只读语义，回归）；
- `read --mark-read` 读取成功后游标前进；
- `ls --mark-read --quiet` 只标读、不打印任何摘要；
- `--quiet` 只配合 `--mark-read`。
"""

from __future__ import annotations

import json
import unittest

from test_crew_msg import CrewDirTestBase, cm, make_receipt


class MarkReadTest(CrewDirTestBase):
    def setUp(self):
        super().setUp()
        self.cursor_file = self.crew / "inbox-read-cursor.json"
        for index, receipt_id in enumerate(("r-1", "r-2")):
            cm.write_receipt(
                self.crew,
                make_receipt(receipt_id=receipt_id,
                             ts=f"2026-11-09T00:00:{index:02d}Z"),
                push=False,
            )

    def _run_crew(self, *args):
        return self._run([*args, "--crew-dir", str(self.crew)])

    def _unread_ids(self) -> list[str]:
        code, out, err = self._run_crew("ls", "--unread", "--json")
        self.assertEqual(0, code, err)
        return [item["receipt_id"] for item in json.loads(out)["receipts"]]

    def test_default_read_does_not_mark(self):
        code, out, err = self._run_crew("read", "r-1")
        self.assertEqual(0, code, err)
        self.assertIn('"receipt_id": "r-1"', out)
        self.assertFalse(self.cursor_file.exists(), "默认 read 不得写游标")
        self.assertEqual(["r-1", "r-2"], self._unread_ids())

    def test_read_mark_read_advances_cursor(self):
        code, out, err = self._run_crew("read", "--mark-read", "r-1")
        self.assertEqual(0, code, err)
        self.assertIn('"receipt_id": "r-1"', out)
        self.assertIn("已标读", err)
        cursor = json.loads(self.cursor_file.read_text(encoding="utf-8"))
        self.assertEqual({"r-1"}, set(cursor["read"]))
        self.assertEqual(["r-2"], self._unread_ids())

    def test_ls_mark_read_quiet_is_silent(self):
        code, out, err = self._run_crew("ls", "--mark-read", "--quiet", "r-1")
        self.assertEqual(0, code, err)
        self.assertEqual("", out, "quiet 不得打印摘要")
        cursor = json.loads(self.cursor_file.read_text(encoding="utf-8"))
        self.assertEqual({"r-1"}, set(cursor["read"]))
        self.assertEqual(["r-2"], self._unread_ids())

    def test_quiet_requires_mark_read(self):
        code, out, err = self._run_crew("ls", "--quiet")
        self.assertEqual(1, code)
        self.assertIn("--quiet", err)
        self.assertFalse(self.cursor_file.exists())


if __name__ == "__main__":
    unittest.main()
