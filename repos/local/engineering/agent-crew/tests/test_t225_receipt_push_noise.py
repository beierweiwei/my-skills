#!/usr/bin/env python3
"""T225：回执推送「未注入」通知降噪。

契约：
1. 硬门不变：目标 working/blocked/awaiting_approval 或未闭合审批 → 只落
   inbox，不注入；--via herdr 同样不得绕过。
2. 非硬门以 prompt-box verdict 为主：empty → 注入（不因 focused=true 跳过）；
   content/unknown → inbox。
3. 预期的忙/聚焦/草稿兜底默认不通知；仅审批拦截、inbox 写入失败、判定
   异常通知，并按 (target, reason) 合并（10 分钟最多一条）。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

SKILL_DIR = Path(__file__).resolve().parent.parent

_spec = _support.spec_from_file_location(
    "crew_msg_t225", SKILL_DIR / "scripts" / "crew-msg.py")
cm = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = cm
_spec.loader.exec_module(cm)

EMPTY = {"verdict": "empty", "reason": "empty_input", "samples": 2,
         "evidence": {}}
CONTENT = {"verdict": "content", "reason": "state_working", "samples": 1,
           "evidence": {}}


def make_receipt(**overrides) -> dict:
    fields = dict(
        from_="builder-1",
        runtime="qoder",
        task="T225",
        status="captain",
        summary="回执推送降噪切片",
        commit="abc123",
        changed_files=["scripts/crew-msg.py"],
        evidence=["unit"],
        work_slot="builder·T225",
        findings=[],
        missing=[],
        receipt_id="r-t225-1",
        ts="2026-12-10T00:00:00Z",
    )
    fields.update(overrides)
    return cm.build_receipt(**fields)


class T225NoiseTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.crew = root / ".git" / "crew"
        self.crew.mkdir(parents=True, exist_ok=True)
        planning = root / ".planning"
        planning.mkdir()
        (planning / "orchestration.json").write_text(
            '{"guard": {"focusedEmptyInject": true}}', encoding="utf-8")

    def fake_herdr_run(self, *, focused=False, pane_ok=True,
                       status="idle", prompt_rc=0):
        prompt_calls: list[list[str]] = []

        def fake(argv, **kwargs):
            if argv[:3] == ["herdr", "agent", "list"]:
                return mock.Mock(
                    returncode=0,
                    stdout=json.dumps({"result": {"agents": [{
                        "name": "helm-qoder", "pane_id": "wX:p1",
                        "agent_status": status, "cwd": self._tmp.name,
                    }]}}),
                    stderr="")
            if argv[:3] == ["herdr", "pane", "list"]:
                if not pane_ok:
                    return mock.Mock(returncode=1, stdout="",
                                     stderr="pane list down")
                return mock.Mock(
                    returncode=0,
                    stdout=json.dumps({"result": {"panes": [{
                        "pane_id": "wX:p1", "focused": focused}]}}),
                    stderr="")
            if argv[:3] == ["herdr", "pane", "process-info"]:
                return mock.Mock(returncode=1, stdout="", stderr="down")
            if argv[:3] == ["herdr", "agent", "prompt"]:
                prompt_calls.append(list(argv))
            return mock.Mock(returncode=prompt_rc, stdout="", stderr="")

        return fake, prompt_calls

    def deliver(self, *, verdict=EMPTY, focused=True, pane_ok=True,
                status="idle", via="auto", receipt=None,
                peer_inbox=None):
        fake, prompt_calls = self.fake_herdr_run(
            focused=focused, pane_ok=pane_ok, status=status)
        if peer_inbox is None:
            peer_inbox = {"status": "same", "path": None, "reason": None}
        patches = [
            mock.patch.object(cm.subprocess, "run", side_effect=fake),
            mock.patch.object(cm, "pending_approval_block",
                              return_value=(False, "")),
            mock.patch.object(cm, "notify", return_value=True),
            mock.patch.object(cm.crew_prompt_box, "focused_empty_inject",
                              return_value=verdict),
            mock.patch.object(cm.crew_prompt_box, "audit"),
            mock.patch.object(cm.crew_prompt_box, "drift_warning",
                              return_value=None),
            mock.patch.object(
                cm, "mirror_receipt_to_peer_inbox", return_value=peer_inbox),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        result = cm.deliver_receipt(
            receipt or make_receipt(), self.crew, to="helm-qoder",
            target_runtime="qoder", via=via)
        return result, prompt_calls, cm.notify, cm.crew_prompt_box

    def test_working_status_only_inbox_no_notify(self):
        result, prompt_calls, notify, prompt_box = self.deliver(
            status="working", verdict=EMPTY)
        self.assertEqual("inbox_fallback", result["delivery"])
        self.assertEqual([], prompt_calls)
        self.assertFalse(result["notified"])
        notify.assert_not_called()
        prompt_box.focused_empty_inject.assert_not_called()
        self.assertIn("硬门", result["note"])

    def test_working_status_cannot_bypass_via_herdr(self):
        result, prompt_calls, _notify, _prompt_box = self.deliver(
            status="working", via="herdr")
        self.assertEqual("inbox_fallback", result["delivery"])
        self.assertEqual([], prompt_calls)

    def test_focused_true_empty_injects(self):
        result, prompt_calls, _notify, _prompt_box = self.deliver(
            verdict=EMPTY, focused=True)
        self.assertEqual("herdr", result["delivery"])
        self.assertEqual(1, len(prompt_calls))
        self.assertTrue(prompt_calls[0][4].startswith("[guard 叫醒]"))

    def test_unfocused_target_injects_without_verdict(self):
        result, prompt_calls, _notify, prompt_box = self.deliver(
            verdict=CONTENT, focused=False)
        self.assertEqual("herdr", result["delivery"])
        self.assertEqual(1, len(prompt_calls))
        prompt_box.focused_empty_inject.assert_not_called()

    def test_focused_true_content_inbox_without_notify(self):
        result, prompt_calls, notify, _prompt_box = self.deliver(
            verdict=CONTENT, focused=True)
        self.assertEqual("inbox_fallback", result["delivery"])
        self.assertEqual([], prompt_calls)
        self.assertFalse(result["notified"])
        notify.assert_not_called()

    def test_focus_unknown_content_inbox_without_notify(self):
        result, prompt_calls, notify, _prompt_box = self.deliver(
            verdict=CONTENT, pane_ok=False)
        self.assertEqual("inbox_fallback", result["delivery"])
        self.assertEqual([], prompt_calls)
        self.assertFalse(result["notified"])
        notify.assert_not_called()

    def test_inbox_write_failure_notifies(self):
        failed = {"status": "skipped", "path": None,
                  "reason": "收件方 inbox 写入失败：disk full"}
        result, _prompt_calls, notify, _prompt_box = self.deliver(
            verdict=CONTENT, peer_inbox=failed)
        self.assertEqual("inbox_fallback", result["delivery"])
        self.assertTrue(result["notified"])
        notify.assert_called_once()

    def test_approval_block_notifies_once_per_window(self):
        fake, prompt_calls = self.fake_herdr_run()
        with mock.patch.object(cm.subprocess, "run", side_effect=fake), \
                mock.patch.object(cm, "pending_approval_block",
                                  return_value=(True, "目标未闭合审批（call_1）")), \
                mock.patch.object(cm, "notify", return_value=True) as notify, \
                mock.patch.object(cm.crew_prompt_box, "focused_empty_inject"), \
                mock.patch.object(cm.crew_prompt_box, "audit"), \
                mock.patch.object(cm.crew_prompt_box, "drift_warning",
                                  return_value=None), \
                mock.patch.object(
                    cm, "mirror_receipt_to_peer_inbox",
                    return_value={"status": "same", "path": None,
                                  "reason": None}):
            first = cm.deliver_receipt(
                make_receipt(), self.crew, to="helm-qoder",
                target_runtime="qoder", via="auto")
            second = cm.deliver_receipt(
                make_receipt(receipt_id="r-t225-2"), self.crew,
                to="helm-qoder", target_runtime="qoder", via="auto")
        self.assertEqual("inbox_fallback", first["delivery"])
        self.assertEqual("inbox_fallback", second["delivery"])
        self.assertEqual([], prompt_calls)
        notify.assert_called_once()

    def test_throttle_window_expires(self):
        with mock.patch.object(cm, "notify", return_value=True) as notify:
            first = cm._notify_throttled(
                self.crew, "helm-qoder", "approval", "t", "b", now=1000.0)
            second = cm._notify_throttled(
                self.crew, "helm-qoder", "approval", "t", "b", now=1001.0)
            third = cm._notify_throttled(
                self.crew, "helm-qoder", "approval", "t", "b",
                now=1000.0 + cm.NOTIFY_THROTTLE_SECONDS)
        self.assertTrue(first)
        self.assertFalse(second)
        self.assertTrue(third)
        self.assertEqual(2, notify.call_count)


if __name__ == "__main__":
    unittest.main(verbosity=2)
