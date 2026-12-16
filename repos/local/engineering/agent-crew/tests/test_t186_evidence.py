#!/usr/bin/env python3
"""T186：回执证据指针校验（空/公式化/非法拒收，重复去重）。"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from test_crew_msg import cm


class EvidenceValidationTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.crew = self.root / ".crew" / "runtime"
        (self.crew / "inbox").mkdir(parents=True)
        self.evidence = self.root / "evidence.md"
        self.evidence.write_text("# 证据\n", encoding="utf-8")

    def _validate(self, *items):
        return cm.validate_evidence_refs(list(items), self.root, self.crew)

    def test_formulaic_and_empty_rejected(self):
        for raw in ("", "无", "n/a", "待补", "见回执", "原样证据"):
            with self.subTest(raw=raw):
                with self.assertRaises(cm.CrewMsgError):
                    self._validate(raw)

    def test_commit_receipt_and_paths(self):
        self.assertEqual(["commit:abc1234"], self._validate("commit:abc1234"))
        with self.assertRaises(cm.CrewMsgError):
            self._validate("commit:abc")
        with self.assertRaises(cm.CrewMsgError):
            self._validate("receipt:missing")
        self.assertEqual(["report:evidence.md"],
                         self._validate("report:evidence.md"))
        with self.assertRaises(cm.CrewMsgError):
            self._validate("report:nope.md")
        self.assertEqual(["evidence.md"], self._validate("evidence.md"))

    def test_command_pointer_accepted(self):
        for raw in ("python3 -m unittest", "pytest -q",
                    "python3 -m unittest -> OK", "test_x 9 OK"):
            with self.subTest(raw=raw):
                self.assertEqual([raw], self._validate(raw))

    def test_standard_pointer_variants(self):
        for raw in ("commit:abc1234（C 段）", "review-commit:abc1234",
                    "fingerprint:sha256:abcd", "cross:crew-orchestrator:T185"):
            with self.subTest(raw=raw):
                self.assertEqual([raw], self._validate(raw))
        for raw in ("cross:missing-id", "cross::T1", "cross:proj:"):
            with self.subTest(raw=raw):
                with self.assertRaises(cm.CrewMsgError):
                    self._validate(raw)
        with self.assertRaises(cm.CrewMsgError):
            self._validate("test_x 0 OK")

    def test_duplicates_deduped(self):
        out = self._validate("commit:abc1234", "commit:abc1234")
        self.assertEqual(["commit:abc1234"], out)

    def test_cli_write_rejects_bad_evidence(self):
        argv = ["write", "--crew-dir", str(self.crew),
                "--from", "builder-1", "--runtime", "claude",
                "--task", "T-1", "--status", "done", "--summary", "s",
                "--evidence", "无", "--no-push"]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cm.main(argv)
        self.assertEqual(1, code)
        self.assertIn("公式化", err.getvalue())
        self.assertEqual([], list((self.crew / "inbox").glob("*.json")))

    def test_cli_write_accepts_valid_evidence(self):
        argv = ["write", "--crew-dir", str(self.crew),
                "--from", "builder-1", "--runtime", "claude",
                "--task", "T-1", "--status", "done", "--summary", "s",
                "--evidence", "commit:abc1234", "--no-push"]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cm.main(argv)
        self.assertEqual(0, code, err.getvalue())
        receipt = json.loads(
            next((self.crew / "inbox").glob("*.json")).read_text(encoding="utf-8"))
        self.assertEqual(["commit:abc1234"], receipt["evidence"])


if __name__ == "__main__":
    unittest.main()
