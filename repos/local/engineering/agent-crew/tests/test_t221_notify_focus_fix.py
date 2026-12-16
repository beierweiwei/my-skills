#!/usr/bin/env python3
"""T221：notify 不再以 herdr pane.focused 作为唯一注入门。

契约：
1. 硬门最高优先、不可被 --force-inject 绕过：done / working / blocked /
   awaiting_approval / 未闭合审批 → 只落 inbox + 通知。
2. 聚焦或聚焦未知时以 prompt-box verdict 为主：empty → 注入；
   content/unknown → 默认 inbox，--force-inject 显式注入并留痕。
3. 失焦目标仍直接注入（模块契约：无输入被覆盖风险）。
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from crew_cli import dispatch as d  # noqa: E402

EMPTY = {"verdict": "empty", "reason": "empty_input", "samples": 2, "evidence": {}}
CONTENT = {"verdict": "content", "reason": "preview_non_empty", "samples": 1,
           "evidence": {}}
UNKNOWN = {"verdict": "unknown", "reason": "state_seq_unavailable", "samples": 2,
           "evidence": {}}
APPROVAL = [{"agent": "helm-x", "call_id": "call_1", "tool": "Bash",
             "age_seconds": 60}]


class T221NotifyFocusFixTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning").mkdir()
        (self.root / ".crew" / "runtime").mkdir(parents=True, exist_ok=True)
        (self.root / ".planning" / "orchestration.json").write_text(
            '{"guard": {"focusedEmptyInject": true}}', encoding="utf-8")

    def deliver(self, *, focus=(True, "", True), verdict=EMPTY,
                status="idle", force=False, approvals=None):
        stack = ExitStack()
        self.addCleanup(stack.close)
        mocks = stack.enter_context(mock.patch.multiple(
            d,
            pane_focus_state=mock.DEFAULT,
            pending_approval_for=mock.DEFAULT,
            run_herdr=mock.DEFAULT,
            herdr_notify=mock.DEFAULT,
        ))
        mocks["pane_focus_state"].return_value = focus
        mocks["pending_approval_for"].return_value = approvals or []
        mocks["herdr_notify"].return_value = True
        det = stack.enter_context(mock.patch.object(
            d.crew_prompt_box, "focused_empty_inject", return_value=verdict))
        audit = stack.enter_context(mock.patch.object(
            d.crew_prompt_box, "audit"))
        stack.enter_context(mock.patch.object(
            d.crew_prompt_box, "drift_warning", return_value=None))
        trace: dict = {}
        entry = {"name": "helm-x", "agent_status": status,
                 "pane_id": "wQ:p1RS"}
        result = d._notify_deliver(
            "helm-x", entry, [entry], "通知正文", "", root=self.root,
            force_inject=force, trace=trace)
        return result, trace, det, audit, mocks

    def test_focused_true_empty_injects(self):
        (channel, skipped, _r, _n, _s), trace, det, audit, mocks = self.deliver()
        self.assertEqual("herdr", channel)
        self.assertIsNone(skipped)
        det.assert_called_once()
        run = mocks["run_herdr"]
        run.assert_called_once()
        self.assertTrue(run.call_args[0][0][4].startswith("[guard 叫醒]"))
        self.assertEqual("inject", trace["decision"])
        self.assertEqual("inject", audit.call_args[0][3])

    def test_focused_true_content_defaults_to_inbox(self):
        (channel, skipped, _r, _n, _s), trace, _det, audit, mocks = self.deliver(
            verdict=CONTENT)
        self.assertEqual("inbox_fallback", channel)
        self.assertEqual("content", skipped)
        self.assertEqual("inbox", trace["decision"])
        self.assertEqual("skip", audit.call_args[0][3])
        mocks["run_herdr"].assert_not_called()
        mocks["herdr_notify"].assert_called_once()

    def test_focused_true_content_force_injects_with_audit(self):
        (channel, skipped, _r, _n, _s), trace, _det, audit, mocks = self.deliver(
            verdict=CONTENT, force=True)
        self.assertEqual("herdr", channel)
        self.assertIsNone(skipped)
        self.assertTrue(trace["forced"])
        self.assertEqual("force", trace["decision"])
        run = mocks["run_herdr"]
        run.assert_called_once()
        self.assertTrue(run.call_args[0][0][4].startswith("[guard 叫醒]"))
        self.assertEqual("inject", audit.call_args[0][3])
        extra = audit.call_args[0][4]
        self.assertEqual(1, extra["force_inject"])
        self.assertEqual("force", extra["decision"])
        self.assertIs(True, extra["focus"])
        self.assertEqual("wQ:p1RS", extra["pane"])

    def test_unknown_focus_empty_injects(self):
        (channel, skipped, _r, _n, _s), _trace, _det, _audit, mocks = self.deliver(
            focus=(None, "pane list 不可用", True))
        self.assertEqual("herdr", channel)
        self.assertIsNone(skipped)
        mocks["run_herdr"].assert_called_once()

    def test_unknown_verdict_defaults_to_inbox(self):
        (channel, skipped, _r, _n, _s), trace, _det, _audit, mocks = self.deliver(
            focus=(None, "pane list 不可用", True), verdict=UNKNOWN)
        self.assertEqual("inbox_fallback", channel)
        self.assertEqual("unknown", skipped)
        self.assertEqual("inbox", trace["decision"])
        mocks["run_herdr"].assert_not_called()

    def test_hard_statuses_never_inject_even_forced(self):
        for status in ("working", "blocked", "awaiting_approval", "done"):
            with self.subTest(status=status):
                (channel, skipped, _r, _n, _s), trace, det, _audit, mocks = \
                    self.deliver(status=status, force=True)
                # T233：done 直接落 inbox；其余硬门走 inbox_fallback。
                self.assertEqual(
                    "inbox" if status == "done" else "inbox_fallback",
                    channel)
                self.assertEqual(status, skipped)
                self.assertEqual("inbox", trace["decision"])
                self.assertFalse(trace.get("forced"))
                det.assert_not_called()
                mocks["run_herdr"].assert_not_called()
                # T233：done 直接落 inbox（不发横幅）；其余硬门发一次通知。
                if status != "done":
                    mocks["herdr_notify"].assert_called_once()

    def test_pending_approval_never_inject_even_forced(self):
        (channel, skipped, _r, _n, _s), trace, det, _audit, mocks = self.deliver(
            approvals=APPROVAL, force=True)
        self.assertEqual("inbox_fallback", channel)
        self.assertEqual("approval", skipped)
        self.assertEqual("inbox", trace["decision"])
        det.assert_not_called()
        mocks["run_herdr"].assert_not_called()
        self.assertIn("未闭合审批", mocks["herdr_notify"].call_args[0][1])


class T221NotifyCliTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / ".planning").mkdir()
        (self.root / ".planning" / "orchestration.json").write_text(
            '{"guard": {"focusedEmptyInject": true}}', encoding="utf-8")
        self.msg = self.root / "msg.md"
        self.msg.write_text("强制注入正文", encoding="utf-8")
        self.calls: list[list[str]] = []
        self.agents = [{"name": "helm-x", "workspace_id": "w1",
                        "agent_status": "idle", "cwd": str(self.root),
                        "pane_id": "wQ:p1RS", "focused": True}]

    def fake_herdr(self, argv: list[str]) -> str:
        self.calls.append(list(argv))
        if argv[:3] == ["herdr", "agent", "list"]:
            return json.dumps({"result": {"agents": self.agents}})
        if argv[:3] == ["herdr", "pane", "list"]:
            return json.dumps({"result": {"panes": [{
                "pane_id": "wQ:p1RS", "focused": True}]}})
        return ""

    def run_notify(self, *extra: str) -> tuple[int, str]:
        out = io.StringIO()
        with mock.patch.object(d, "run_herdr", side_effect=self.fake_herdr), \
                mock.patch.object(d, "pending_approval_for", return_value=[]), \
                mock.patch.object(d.crew_prompt_box, "focused_empty_inject",
                                  return_value=CONTENT), \
                mock.patch.object(d.crew_prompt_box, "audit") as audit, \
                mock.patch.object(d.crew_prompt_box, "drift_warning",
                                  return_value=None), \
                mock.patch.object(d, "herdr_notify", return_value=True):
            with redirect_stdout(out):
                code = d.main(["--root", str(self.root), "notify",
                               "--workspace", "w1", "--role", "helm",
                               "--message-file", str(self.msg),
                               "--no-require-receipt", *extra, "--json"])
        self.audit = audit
        return code, out.getvalue()

    def test_force_inject_outputs_forced_and_audit(self):
        code, out = self.run_notify("--force-inject")
        self.assertEqual(0, code)
        payload = json.loads(out)
        self.assertTrue(payload["forced"])
        self.assertEqual("herdr", payload["delivery"])
        prompts = [c for c in self.calls if c[:3] == ["herdr", "agent", "prompt"]]
        self.assertEqual(1, len(prompts))
        self.assertTrue(prompts[0][4].startswith("[guard 叫醒]"))
        row = [json.loads(line) for line in
               (d.crew_dir(self.root) / "agent-log.jsonl").read_text(
                   encoding="utf-8").splitlines()][-1]
        self.assertTrue(row["forced"])
        self.assertEqual("force", row["decision"])
        self.assertEqual("wQ:p1RS", row["pane"])
        # T233：force 注入不采样输入区，审计不写 prompt_box（只记 forced）。
        self.assertNotIn("prompt_box", row)
        self.assertIs(True, row["focus"])
        self.assertEqual(1, self.audit.call_args[0][4]["force_inject"])

    def test_without_force_stays_inbox(self):
        code, out = self.run_notify()
        self.assertEqual(0, code)
        payload = json.loads(out)
        self.assertNotIn("forced", payload)
        self.assertEqual("inbox_fallback", payload["delivery"])
        prompts = [c for c in self.calls if c[:3] == ["herdr", "agent", "prompt"]]
        self.assertEqual([], prompts)


if __name__ == "__main__":
    unittest.main(verbosity=2)
