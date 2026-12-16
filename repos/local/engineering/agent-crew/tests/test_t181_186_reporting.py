#!/usr/bin/env python3
"""Captain 追加：编排问题上报样例（kind=ops）+ 总舵汇总路径存在。"""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout

from test_crew_msg import CrewDirTestBase, cm

SCRIPTS = __import__("pathlib").Path(__file__).resolve().parent.parent


class OrchestrationReportTest(CrewDirTestBase):
    def test_worker_reports_orchestration_issue_as_ops(self):
        argv = ["write", "--crew-dir", str(self.crew),
                "--from", "builder-1", "--runtime", "claude",
                "--task", "issue-report", "--status", "done",
                "--evidence", "cmd:test",
                "--kind", "ops", "--completion", "complete",
                "--summary", "派单重复：同一 task 已投递两次，报总舵分诊",
                "--no-push"]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cm.main(argv)
        self.assertEqual(0, code, err.getvalue())
        receipt = json.loads(
            next((self.crew / "inbox").glob("*.json")).read_text(encoding="utf-8"))
        self.assertEqual("ops", receipt["kind"])
        self.assertIn("报总舵", receipt["summary"])

    def test_helm_summary_paths_exist(self):
        for rel in ("crew_cli/ops/read/__init__.py",
                    "crew_cli/receipts/msg/__init__.py",
                    "crew_cli/core/taskstate.py"):
            self.assertTrue((SCRIPTS / rel).is_file(), rel)


if __name__ == "__main__":
    unittest.main()
