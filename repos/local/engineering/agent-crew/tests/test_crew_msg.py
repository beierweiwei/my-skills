#!/usr/bin/env python3
"""crew-msg.py 回执通道回归测试。
（python3 tests/test_crew_msg.py 或 python3 -m unittest discover -s tests）"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

_SPEC_PATH = Path(__file__).resolve().parent.parent / "crew-msg.py"
_spec = _support.spec_from_file_location("crew_msg", _SPEC_PATH)
cm = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = cm
_spec.loader.exec_module(cm)


def make_receipt(**overrides) -> dict:
    fields = dict(
        from_="builder-1",
        runtime="opencode",
        task="T-1",
        status="done",
        summary="切片完成",
        commit="abc123",
        worktree="/tmp/wt-1",
        branch="main",
        evidence=["python3 -m unittest"],
        work_slot="builder·T-1",
        findings=[],
        missing=["fixture gap"],
        receipt_id="r-1",
        ts="2026-11-09T00:00:00Z",
    )
    fields.update(overrides)
    return cm.build_receipt(**fields)


class CrewDirTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.crew = Path(self._tmp.name) / ".git" / "crew"
        # T132 起 focusedEmptyInject 默认开；本组旧 T37 用例显式关闭，保持原语义。
        planning = Path(self._tmp.name) / ".planning"
        planning.mkdir()
        (planning / "orchestration.json").write_text(
            '{"guard": {"focusedEmptyInject": false}}', encoding="utf-8")

    def _run(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cm.main(argv)
        return code, out.getvalue(), err.getvalue()

    def write_registry(self, routes: dict) -> None:
        self.crew.mkdir(parents=True, exist_ok=True)
        cm.registry_path(self.crew).write_text(
            json.dumps({"version": 1, "routes": routes}), encoding="utf-8"
        )


class ReceiptWriteTest(CrewDirTestBase):
    def test_receipt_fields_complete_and_atomic_write(self):
        receipt = make_receipt()
        result = cm.write_receipt(self.crew, receipt, push=False)

        data = json.loads(Path(result["path"]).read_text(encoding="utf-8"))
        # W3：闸门观测字段 `gate` 可选附带（mode=off/不可判定时不写）
        self.assertTrue(set(cm.RECEIPT_FIELDS) | {"missing"} <= set(data))
        self.assertLessEqual(set(data) - set(cm.RECEIPT_FIELDS),
                             {"missing", "gate", "worktree", "branch"})
        for field in cm.RECEIPT_FIELDS:
            self.assertEqual(data[field], receipt[field])
        self.assertFalse(result["duplicate"])
        self.assertIsNone(result["push"])
        self.assertEqual([p.name for p in cm.inbox_dir(self.crew).iterdir()], ["r-1.json"])

    def test_interrupted_atomic_write_leaves_no_partial_file(self):
        target = cm.inbox_dir(self.crew) / "r-1.json"
        with mock.patch.object(cm.os, "replace", side_effect=OSError("simulated crash")):
            with self.assertRaises(OSError):
                cm.write_receipt(self.crew, make_receipt(), push=False)

        self.assertFalse(target.exists())
        self.assertEqual(list(cm.inbox_dir(self.crew).iterdir()), [])

    def test_duplicate_receipt_id_is_idempotent(self):
        self.write_registry(
            {"lead": {"runtime": "opencode", "server": "http://127.0.0.1:1", "session": "ses_1"}}
        )
        calls = []

        def fake_post(url, payload, timeout=10.0):
            calls.append((url, payload))
            return 200, b"{}"

        with mock.patch.object(cm, "http_post_json", fake_post):
            first = cm.write_receipt(self.crew, make_receipt(), to="lead")
            second = cm.write_receipt(self.crew, make_receipt(), to="lead")

        self.assertFalse(first["duplicate"])
        self.assertTrue(second["duplicate"])
        self.assertIsNone(second["push"])
        self.assertEqual(len(calls), 1)
        self.assertEqual([p.name for p in cm.inbox_dir(self.crew).iterdir()], ["r-1.json"])

    def test_push_failure_keeps_receipt_readable(self):
        self.write_registry(
            {"lead": {"runtime": "opencode", "server": "http://127.0.0.1:1", "session": "ses_1"}}
        )

        def refuse(url, payload, timeout=10.0):
            raise OSError("connection refused")

        with mock.patch.object(cm, "http_post_json", refuse):
            result = cm.write_receipt(self.crew, make_receipt(status="blocked"), to="lead")

        self.assertFalse(result["push"]["ok"])
        self.assertIn("connection refused", result["push"]["error"])
        self.assertEqual(cm.read_receipt(self.crew, "r-1")["status"], "blocked")
        self.assertEqual(
            [item["receipt_id"] for item in cm.list_receipts(self.crew)], ["r-1"]
        )

    def test_http_error_status_is_push_failure(self):
        self.write_registry(
            {"lead": {"runtime": "opencode", "server": "http://127.0.0.1:1", "session": "ses_1"}}
        )

        with mock.patch.object(cm, "http_post_json", lambda *a, **k: (500, b"nope")):
            result = cm.write_receipt(self.crew, make_receipt(), to="lead")

        self.assertFalse(result["push"]["ok"])
        self.assertIn("500", result["push"]["error"])

    def test_receipt_id_rejects_path_traversal(self):
        with self.assertRaises(cm.CrewMsgError):
            make_receipt(receipt_id="../evil")
        with self.assertRaises(cm.CrewMsgError):
            cm.read_receipt(self.crew, "../evil")


class ReceiptSizeCapTest(CrewDirTestBase):
    """T191：单条回执 ≤4096 字节硬上限（边界通过、超限拒收、投递字段不越界）。"""

    def _receipt_of_size(self, size: int, receipt_id: str) -> dict:
        receipt = make_receipt(receipt_id=receipt_id, summary="x")
        base = cm.receipt_size_bytes(receipt)
        receipt["summary"] = "x" * (1 + size - base)
        self.assertEqual(cm.receipt_size_bytes(receipt), size)
        return receipt

    def test_exact_4096_writes_and_4097_rejected(self):
        with mock.patch.object(cm, "receipt_gate", None):
            ok = self._receipt_of_size(cm.RECEIPT_MAX_BYTES, "r-cap-ok")
            result = cm.write_receipt(self.crew, ok, push=False)
            written = Path(result["path"])
            self.assertEqual(written.stat().st_size, cm.RECEIPT_MAX_BYTES)
            self.assertEqual(
                json.loads(written.read_text(encoding="utf-8"))["receipt_id"],
                "r-cap-ok")

            bad = self._receipt_of_size(cm.RECEIPT_MAX_BYTES + 1, "r-cap-bad")
            with self.assertRaises(cm.CrewMsgError) as ctx:
                cm.write_receipt(self.crew, bad, push=False)
            self.assertIn(str(cm.RECEIPT_MAX_BYTES), str(ctx.exception))
            self.assertIn("report:", str(ctx.exception))
            self.assertFalse(
                (cm.inbox_dir(self.crew) / "r-cap-bad.json").exists())

    def test_multibyte_summary_sizes_match_disk_bytes(self):
        with mock.patch.object(cm, "receipt_gate", None):
            receipt = make_receipt(receipt_id="r-cap-utf8",
                                   summary="中文摘要多字节" * 20)
            expected = len(
                (json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
                .encode("utf-8"))
            escaped = len(
                (json.dumps(receipt, ensure_ascii=True, indent=2) + "\n")
                .encode("utf-8"))
            # ensure_ascii=True 会把中文转义成 \uXXXX 而高估；必须按落盘 UTF-8 计长。
            self.assertLess(expected, escaped)
            self.assertEqual(cm.receipt_size_bytes(receipt), expected)
            result = cm.write_receipt(self.crew, receipt, push=False)
            self.assertEqual(Path(result["path"]).stat().st_size, expected)

    def test_gate_field_pushed_over_cap_is_rejected(self):
        receipt = self._receipt_of_size(
            cm.RECEIPT_MAX_BYTES - 100, "r-cap-gate")

        class _FakeGate:
            @staticmethod
            def attach_gate(rcpt, **_kwargs):
                rcpt["gate"] = {"result": "warn", "padding": "g" * 300}

        with mock.patch.object(cm, "receipt_gate", _FakeGate):
            with self.assertRaises(cm.CrewMsgError) as ctx:
                cm.write_receipt(self.crew, receipt, push=False)
        self.assertIn("gate=", str(ctx.exception))
        self.assertFalse(
            (cm.inbox_dir(self.crew) / "r-cap-gate.json").exists())

    def test_cli_oversize_returns_rc1_with_hint(self):
        code, _out, err = self._run([
            "write", "--crew-dir", str(self.crew), "--from", "builder-1",
            "--runtime", "claude", "--task", "T-1", "--status", "done",
            "--evidence", "cmd:test",
            "--summary", "x" * 5000, "--receipt-id", "r-cap-cli",
        ])
        self.assertEqual(code, 1)
        self.assertIn("4096", err)
        self.assertIn("report:", err)
        self.assertFalse((cm.inbox_dir(self.crew) / "r-cap-cli.json").exists())

    def test_delivery_record_does_not_push_receipt_over_cap(self):
        with mock.patch.object(cm, "receipt_gate", None):
            receipt = self._receipt_of_size(
                cm.RECEIPT_MAX_BYTES - 10, "r-cap-delivery")
            result = cm.write_receipt(self.crew, receipt, push=False)
        ok, error = cm.record_delivery(
            self.crew, "r-cap-delivery", "notification", True)
        self.assertFalse(ok)
        self.assertIn(str(cm.RECEIPT_MAX_BYTES), error)
        self.assertLessEqual(
            Path(result["path"]).stat().st_size, cm.RECEIPT_MAX_BYTES)


class OpencodeDeliveryTest(CrewDirTestBase):
    def test_request_method_path_and_queue_delivery(self):
        self.write_registry(
            {
                "lead": {
                    "runtime": "opencode",
                    "server": "http://127.0.0.1:4096/",
                    "session": "ses_abc",
                }
            }
        )
        captured = {}

        class FakeResponse:
            status = 200

            def read(self):
                return b'{"ok":true}'

            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                return False

        def fake_urlopen(request, timeout=None):
            captured["method"] = request.get_method()
            captured["url"] = request.full_url
            captured["body"] = json.loads(request.data.decode("utf-8"))
            return FakeResponse()

        with mock.patch.object(cm.urllib.request, "urlopen", fake_urlopen):
            result = cm.deliver_receipt(make_receipt(), self.crew, to="lead")

        self.assertTrue(result["ok"])
        self.assertEqual(result["delivery"], "http")
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(
            urllib.parse.urlsplit(captured["url"]).path, "/api/session/ses_abc/prompt"
        )
        self.assertEqual(captured["body"]["delivery"], "queue")
        self.assertEqual(captured["body"]["parts"][0]["type"], "text")


class RegistryTest(CrewDirTestBase):
    def test_missing_registry_is_empty_and_not_created(self):
        registry = cm.load_registry(self.crew)
        self.assertEqual(registry["routes"], {})
        self.assertFalse(cm.registry_path(self.crew).exists())
        self.assertFalse(self.crew.exists())

    def test_invalid_route_reports_clear_error(self):
        self.crew.mkdir(parents=True, exist_ok=True)
        cm.registry_path(self.crew).write_text(
            json.dumps(
                {
                    "routes": {
                        "late": {
                            "runtime": "opencode",
                            "server": "ftp://127.0.0.1:1",
                            "session": "",
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaises(cm.RegistryError) as ctx:
            cm.load_registry(self.crew)
        message = str(ctx.exception)
        for token in ("late", "session", "server"):
            self.assertIn(token, message)

    def test_unknown_runtime_and_fields_rejected(self):
        self.crew.mkdir(parents=True, exist_ok=True)
        cm.registry_path(self.crew).write_text(
            json.dumps({"routes": {"x": {"runtime": "qoder", "pane": "w1:p1"}}}),
            encoding="utf-8",
        )
        with self.assertRaises(cm.RegistryError) as ctx:
            cm.load_registry(self.crew)
        self.assertIn("qoder", str(ctx.exception))

    def test_delivery_without_target_does_not_create_registry(self):
        result = cm.deliver_receipt(make_receipt(), self.crew, to=None)
        self.assertEqual(result["delivery"], "none")
        self.assertFalse(self.crew.exists())

    def test_invalid_registry_does_not_prevent_receipt_file(self):
        self.crew.mkdir(parents=True, exist_ok=True)
        cm.registry_path(self.crew).write_text('{"routes": []}', encoding="utf-8")
        with self.assertRaises(cm.RegistryError):
            cm.write_receipt(self.crew, make_receipt(), to="lead")
        self.assertTrue((cm.inbox_dir(self.crew) / "r-1.json").exists())


class DeliveryBoundaryTest(CrewDirTestBase):
    def fake_herdr_run(self, prompt_rc=0, focused=False, pane_ok=True):
        """T37：agent list → pane list → prompt；返回 (side_effect, prompt_calls)。"""
        prompt_calls = []

        def fake(argv, **kwargs):
            if argv[:3] == ["herdr", "agent", "list"]:
                return mock.Mock(
                    returncode=0,
                    stdout=json.dumps({"result": {"agents": [
                        {"name": "helm-qoder", "pane_id": "wX:p1"}]}}),
                    stderr="")
            if argv[:3] == ["herdr", "pane", "list"]:
                if not pane_ok:
                    return mock.Mock(returncode=1, stdout="", stderr="pane list down")
                return mock.Mock(
                    returncode=0,
                    stdout=json.dumps({"result": {"panes": [
                        {"pane_id": "wX:p1", "focused": focused}]}}),
                    stderr="")
            if argv[:3] == ["herdr", "pane", "process-info"]:
                # 2.2.21：审批检测在无 agent_session 时回退 pid 查询；夹具视为不可用。
                return mock.Mock(returncode=1, stdout="", stderr="process info down")
            prompt_calls.append(list(argv))
            return mock.Mock(returncode=prompt_rc, stdout="",
                             stderr="agent not found" if prompt_rc else "")

        return fake, prompt_calls

    def test_qoder_sendmessage_returns_delegate_with_warning(self):
        receipt = make_receipt(runtime="qoder")
        result = cm.deliver_receipt(
            receipt, self.crew, to="helm", target_runtime="qoder", via="sendmessage"
        )
        self.assertEqual(result["delivery"], "delegate")
        self.assertTrue(result["ok"])
        self.assertIn(receipt["receipt_id"], result["message"])
        self.assertIn(receipt["summary"], result["message"])
        self.assertIn("需接收方人工确认", result["warning"])
        self.assertIn("inbox 为真源", result["warning"])

    def test_qoder_auto_uses_herdr_prompt_without_sendmessage(self):
        receipt = make_receipt(runtime="qoder")
        fake, prompt_calls = self.fake_herdr_run()
        with mock.patch.object(cm.subprocess, "run", side_effect=fake):
            result = cm.deliver_receipt(
                receipt, self.crew, to="helm-qoder", target_runtime="qoder", via="auto"
            )

        self.assertEqual(result["delivery"], "herdr")
        self.assertTrue(result["ok"])
        self.assertEqual(result["target"], "helm-qoder")
        self.assertNotIn("SendMessage", result.get("note", ""))
        argv = prompt_calls[0]
        self.assertEqual(argv[:4], ["herdr", "agent", "prompt", "helm-qoder"])
        self.assertIn(receipt["receipt_id"], argv[4])
        self.assertIn(receipt["summary"], argv[4])

    def test_qoder_focused_pane_inbox_when_focused_empty_disabled(self):
        # P1-1：focusedEmptyInject=false 时聚焦目标保守落 inbox，不注入。
        receipt = make_receipt(runtime="qoder")
        fake, prompt_calls = self.fake_herdr_run(focused=True)
        with mock.patch.object(cm.subprocess, "run", side_effect=fake), \
                mock.patch.object(cm, "notify", return_value=True):
            result = cm.deliver_receipt(
                receipt, self.crew, to="helm-qoder", target_runtime="qoder", via="auto"
            )

        self.assertEqual(result["delivery"], "inbox_fallback")
        self.assertTrue(result["ok"])
        self.assertEqual(prompt_calls, [])
        self.assertIn("跳过", result["note"])

    def test_qoder_pane_state_unknown_is_fail_safe(self):
        receipt = make_receipt(runtime="qoder")
        fake, prompt_calls = self.fake_herdr_run(pane_ok=False)
        with mock.patch.object(cm.subprocess, "run", side_effect=fake), \
                mock.patch.object(cm, "notify", return_value=False) as notify:
            result = cm.deliver_receipt(
                receipt, self.crew, to="helm-qoder", target_runtime="qoder", via="herdr"
            )

        self.assertEqual(result["delivery"], "inbox_fallback")
        self.assertIsNone(result["focused"])
        self.assertFalse(result["notified"])
        self.assertEqual(prompt_calls, [])
        notify.assert_not_called()  # T225：预期聚焦/未知兜底默认静默
        self.assertIn("跳过", result["note"])

    def test_qoder_herdr_failure_falls_back_to_delegate_with_error(self):
        receipt = make_receipt(runtime="qoder")
        fake, _prompt_calls = self.fake_herdr_run(prompt_rc=1)
        with mock.patch.object(cm.subprocess, "run", side_effect=fake):
            result = cm.deliver_receipt(
                receipt, self.crew, to="helm-qoder", target_runtime="qoder", via="herdr"
            )

        self.assertEqual(result["delivery"], "delegate")
        self.assertFalse(result["ok"])
        self.assertIn("退出码 1", result["error"])
        self.assertIn("agent not found", result["error"])
        self.assertIn(receipt["receipt_id"], result["message"])
        self.assertIn("inbox 为真源", result["note"])

    def test_qoder_auto_without_herdr_name_falls_back_to_delegate(self):
        receipt = make_receipt(runtime="qoder")
        with mock.patch.object(cm.subprocess, "run") as run:
            result = cm.deliver_receipt(
                receipt, self.crew, to="session:ses_123", target_runtime="qoder", via="auto"
            )

        self.assertEqual(result["delivery"], "delegate")
        self.assertTrue(result["ok"])
        self.assertIn("无可用 herdr 名", result["note"])
        self.assertIn(receipt["receipt_id"], result["message"])
        run.assert_not_called()

    def test_via_is_ignored_for_non_qoder_paths(self):
        # FB-053：herdr agent list 调用失败（环境问题，无法断言名单）→ 不判
        # unrouted，维持 notification 兜底；明确不在名单才 unrouted（另测）。
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(cm.subprocess, "run",
                                  side_effect=OSError("herdr down")), \
                mock.patch.object(cm, "notify", return_value=False) as notify:
            herdr_result = cm.deliver_receipt(
                make_receipt(runtime="qoder"), self.crew, to="herdr-peer", via="herdr"
            )
        self.assertEqual(herdr_result["delivery"], "notification")
        self.assertEqual(notify.call_count, 1)

        self.write_registry(
            {"lead": {"runtime": "opencode", "server": "http://127.0.0.1:1", "session": "ses_1"}}
        )
        with mock.patch.object(cm, "http_post_json", return_value=(200, b"{}")) as post:
            opencode_result = cm.deliver_receipt(
                make_receipt(), self.crew, to="lead", via="sendmessage"
            )
        self.assertEqual(opencode_result["delivery"], "http")
        post.assert_called_once()

        with mock.patch.dict(os.environ, {}, clear=True):
            cross_result = cm.deliver_receipt(
                make_receipt(runtime="qoder"),
                self.crew,
                to="claude-side",
                target_runtime="claude",
                via="herdr",
            )
        self.assertEqual(cross_result["delivery"], "notification")

    def test_cross_product_only_notifies(self):
        self.write_registry(
            {"claude-side": {"runtime": "claude", "socket": "/tmp/claude-inbox.sock"}}
        )
        with mock.patch.dict(os.environ, {}, clear=True):
            result = cm.deliver_receipt(make_receipt(), self.crew, to="claude-side")
        self.assertEqual(result["delivery"], "notification")
        self.assertFalse(result["notified"])
        self.assertIn("跨产品", result["note"])

    def test_claude_route_is_placeholder(self):
        self.write_registry(
            {"claude-side": {"runtime": "claude", "socket": "/tmp/claude-inbox.sock"}}
        )
        result = cm.deliver_receipt(
            make_receipt(runtime="claude"), self.crew, to="claude-side"
        )
        self.assertEqual(result["delivery"], "placeholder")
        self.assertTrue(result["ok"])

    def test_unknown_peer_falls_back_to_notification(self):
        # FB-053：agent list 环境性失败 → notification 兜底（无法断言名单不误伤）；
        # 明确不在本机名单 → unrouted 拒投，见 test_2228_fb053_push_unrouted.py。
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(cm.subprocess, "run",
                                  side_effect=OSError("herdr down")):
            result = cm.deliver_receipt(make_receipt(), self.crew, to="herdr-peer")
        self.assertEqual(result["delivery"], "notification")
        self.assertEqual(result["runtime"], "herdr")
        self.assertFalse(result["notified"])


class CliTest(CrewDirTestBase):
    def test_write_no_push_json(self):
        code, out, _ = self._run(
            [
                "write",
                "--crew-dir",
                str(self.crew),
                "--from",
                "builder-1",
                "--runtime",
                "opencode",
                "--task",
                "T-1",
                "--status",
                "done",
                "--evidence",
                "cmd:test",
                "--summary",
                "ok",
                "--no-push",
                "--json",
            ]
        )
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertTrue(Path(payload["path"]).exists())
        self.assertFalse(payload["duplicate"])
        data = json.loads(Path(payload["path"]).read_text(encoding="utf-8"))
        self.assertEqual("helm", data.get("to"))
        self.assertIsNone(payload.get("push"))
        self.assertFalse(cm.registry_path(self.crew).exists())

    def test_write_push_failure_exits_3(self):
        self.write_registry(
            {"lead": {"runtime": "opencode", "server": "http://127.0.0.1:1", "session": "ses_1"}}
        )

        def refuse(url, payload, timeout=10.0):
            raise OSError("refused")

        with mock.patch.object(cm, "http_post_json", refuse):
            code, _, err = self._run(
                [
                    "write",
                    "--crew-dir",
                    str(self.crew),
                    "--from",
                    "builder-1",
                    "--runtime",
                    "opencode",
                    "--task",
                    "T-1",
                    "--status",
                    "blocked",
                    "--summary",
                    "卡住",
                    "--to",
                    "lead",
                    "--json",
                    "--receipt-id",
                    "r-cli",
                    "--missing",
                    "缺授权（测试夹具）",
                ]
            )
        self.assertEqual(code, cm.EXIT_PUSH_FAILED)
        self.assertIn("推送失败", err)
        self.assertTrue((cm.inbox_dir(self.crew) / "r-cli.json").exists())

    def test_ls_and_read(self):
        cm.write_receipt(self.crew, make_receipt(status="captain"), push=False)
        code, out, _ = self._run(["ls", "--crew-dir", str(self.crew), "--json"])
        self.assertEqual(code, 0)
        self.assertEqual([item["status"] for item in json.loads(out)["receipts"]], ["captain"])
        code, out, _ = self._run(
            ["read", "--crew-dir", str(self.crew), "r-1"]
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["receipt_id"], "r-1")

    def test_push_via_sendmessage_prints_warning(self):
        cm.write_receipt(self.crew, make_receipt(runtime="qoder"), push=False)
        code, out, _ = self._run(
            [
                "push",
                "--crew-dir",
                str(self.crew),
                "r-1",
                "--to",
                "helm-qoder",
                "--target-runtime",
                "qoder",
                "--via",
                "sendmessage",
            ]
        )
        self.assertEqual(code, 0)
        self.assertIn("warning:", out)
        self.assertIn("需接收方人工确认", out)
        self.assertIn("DELEGATE", out)

    def test_help_is_self_describing(self):
        text = cm.build_parser().format_help()
        for token in (
            "write",
            "ls",
            "read",
            "push",
            "delivery=queue",
            "SendMessage",
            "registry.json",
            "--via",
            "herdr agent prompt",
            "--unread",
            "--mark-read",
            "inbox-read-cursor.json",
        ):
            self.assertIn(token, text)


class ReadCursorTest(CrewDirTestBase):
    """T42：inbox 已读游标（ls --unread / ls --mark-read）。"""

    def setUp(self):
        super().setUp()
        self.cursor_file = self.crew / "inbox-read-cursor.json"

    def _write_receipts(self, *receipt_ids):
        for index, receipt_id in enumerate(receipt_ids):
            cm.write_receipt(
                self.crew,
                make_receipt(receipt_id=receipt_id, ts=f"2026-11-09T00:00:{index:02d}Z"),
                push=False,
            )

    def _ls(self, *extra):
        return self._run(["ls", "--crew-dir", str(self.crew), *extra])

    def _unread_ids(self):
        code, out, err = self._ls("--unread", "--json")
        self.assertEqual(code, 0, err)
        return [item["receipt_id"] for item in json.loads(out)["receipts"]]

    def test_unread_mark_cycle_keeps_inbox_files(self):
        self._write_receipts("r-1", "r-2", "r-3")
        self.assertEqual(self._unread_ids(), ["r-1", "r-2", "r-3"])

        code, out, err = self._ls("--mark-read", "r-2", "--json")
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["marked"], ["r-2"])
        self.assertEqual(payload["already_read"], [])
        self.assertEqual(
            [item["receipt_id"] for item in payload["receipts"]], ["r-1", "r-2", "r-3"]
        )
        self.assertEqual(payload["cursor"], str(self.cursor_file))

        cursor = json.loads(self.cursor_file.read_text(encoding="utf-8"))
        self.assertEqual(cursor["version"], 1)
        self.assertEqual(set(cursor["read"]), {"r-2"})

        # 已读不回删回执原文件（R1 inbox 文件仍是真源）
        self.assertTrue((cm.inbox_dir(self.crew) / "r-2.json").exists())
        self.assertEqual(self._unread_ids(), ["r-1", "r-3"])

        code, out, err = self._ls("--mark-read", "--all", "--json")
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["marked"], ["r-1", "r-3"])
        self.assertEqual(payload["already_read"], ["r-2"])
        self.assertEqual(self._unread_ids(), [])

        code, out, err = self._ls("--unread")
        self.assertEqual(code, 0, err)
        self.assertIn("(无未读回执)", out)

        # 默认 ls 契约不变：仍列出全部回执（含已读）
        code, out, err = self._ls("--json")
        self.assertEqual(code, 0, err)
        listing = json.loads(out)
        self.assertIsInstance(listing, dict)
        self.assertEqual(len(listing["receipts"]), 3)

    def test_unread_text_output_excludes_read_receipts(self):
        self._write_receipts("r-1", "r-2")
        code, _, err = self._ls("--mark-read", "r-1")
        self.assertEqual(code, 0, err)
        code, out, err = self._ls("--unread")
        self.assertEqual(code, 0, err)
        self.assertIn("r-2\t", out)
        self.assertNotIn("\tr-1\t", out)

    def test_mark_unknown_receipt_rejected_without_side_effect(self):
        self._write_receipts("r-1")
        code, _, err = self._ls("--mark-read", "r-1", "missing")
        self.assertEqual(code, 1)
        self.assertIn("missing", err)
        self.assertFalse(self.cursor_file.exists())
        self.assertEqual(self._unread_ids(), ["r-1"])

    def test_mark_all_marks_filename_receipt_id_mismatch(self):
        """FB-051：--all 对文件名与内容 id 不一致项照常标记（canonical=内容 id）。

        旧契约（2.2.17 S13）是跳过并告警，导致 CASE 侧带时间戳前缀文件名的
        回执永久未读；2.2.28 改为两键任一命中即可标读，游标统一写内容 id。
        """
        self._write_receipts("r-1")
        inbox = cm.inbox_dir(self.crew)
        legacy = inbox / "20261111T063200Z-legacy-case.json"
        legacy.write_text(json.dumps({
            "receipt_id": "case-legacy-1", "from": "stub", "runtime": "qoder",
            "task": "T-legacy", "status": "done", "commit": "",
            "changed_files": [], "evidence": [], "work_slot": "stub",
            "findings": [], "summary": "legacy", "ts": "2026-11-11T06:32:00Z",
        }, ensure_ascii=False), encoding="utf-8")
        code, out, err = self._ls("--mark-read", "--all", "--json")
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["marked"], ["r-1", "case-legacy-1"])
        self.assertEqual(payload["skipped"], [])
        cursor = json.loads(self.cursor_file.read_text(encoding="utf-8"))
        self.assertEqual(set(cursor["read"]), {"r-1", "case-legacy-1"})
        self.assertTrue(legacy.exists(), "标记不得删除或改写回执")
        # 显式 receipt_id 缺失（两键都不命中）仍按原契约整体拒绝
        code, _, err = self._ls("--mark-read", "case-missing-1")
        self.assertEqual(code, 1)
        self.assertIn("不存在", err)

    def test_mark_read_argument_errors(self):
        cases = [
            ("--mark-read",),  # 缺 receipt_id / --all
            ("r-1",),  # 位置参数只配合 --mark-read
            ("--mark-read", "--all", "r-1"),  # 互斥
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                code, _, err = self._ls(*argv)
                self.assertEqual(code, 1)
                self.assertIn("error:", err)

    def test_cursor_shared_across_processes(self):
        self._write_receipts("r-1", "r-2")
        proc = subprocess.run(
            [*_support.script_argv(_SPEC_PATH), "ls", "--crew-dir", str(self.crew),
             "--mark-read", "r-1"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        # 新进程（模拟换舵/新会话）读同一游标：不再列出已读
        proc = subprocess.run(
            [*_support.script_argv(_SPEC_PATH), "ls", "--crew-dir", str(self.crew),
             "--unread", "--json"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual([item["receipt_id"] for item in json.loads(proc.stdout)["receipts"]], ["r-2"])
        self.assertEqual(self._unread_ids(), ["r-2"])

    def test_corrupt_cursor_degrades_to_full_list_then_rebuilds(self):
        self._write_receipts("r-1", "r-2")
        self.cursor_file.write_text("{不是 JSON", encoding="utf-8")

        code, out, err = self._ls("--unread", "--json")
        self.assertEqual(code, 0)
        self.assertEqual([item["receipt_id"] for item in json.loads(out)["receipts"]], ["r-1", "r-2"])
        self.assertIn("游标", err)

        code, out, err = self._ls("--mark-read", "r-1", "--json")
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertIn("游标", payload["warning"])
        cursor = json.loads(self.cursor_file.read_text(encoding="utf-8"))
        self.assertEqual(set(cursor["read"]), {"r-1"})
        self.assertEqual(self._unread_ids(), ["r-2"])

    def test_cursor_atomic_write_failure_keeps_previous_cursor(self):
        self._write_receipts("r-1", "r-2")
        code, _, err = self._ls("--mark-read", "r-1")
        self.assertEqual(code, 0, err)

        with mock.patch.object(cm.os, "replace", side_effect=OSError("simulated crash")):
            code, _, err = self._ls("--mark-read", "r-2")
        self.assertEqual(code, 1)
        self.assertIn("不可写", err)

        cursor = json.loads(self.cursor_file.read_text(encoding="utf-8"))
        self.assertEqual(set(cursor["read"]), {"r-1"})
        self.assertEqual(list(self.crew.glob("*.tmp")), [])

    @unittest.skipIf(os.geteuid() == 0, "root 无视目录权限，无法模拟不可写")
    def test_unwritable_cursor_failsafe(self):
        self._write_receipts("r-1")
        os.chmod(self.crew, 0o555)
        try:
            code, out, err = self._ls("--unread", "--json")
            self.assertEqual(code, 0)
            self.assertEqual([item["receipt_id"] for item in json.loads(out)["receipts"]], ["r-1"])
            self.assertIn("不可写", err)

            code, _, err = self._ls("--mark-read", "r-1")
            self.assertEqual(code, 1)
            self.assertIn("不可写", err)
            self.assertFalse(self.cursor_file.exists())
        finally:
            os.chmod(self.crew, 0o755)

    def test_concurrent_marks_serialize_without_partial_file(self):
        receipt_ids = ["r-1", "r-2", "r-3", "r-4"]
        self._write_receipts(*receipt_ids)
        procs = [
            subprocess.Popen(
                [*_support.script_argv(_SPEC_PATH), "ls", "--crew-dir", str(self.crew),
                 "--mark-read", receipt_id],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            for receipt_id in receipt_ids
        ]
        for proc in procs:
            _, err = proc.communicate(timeout=60)
            self.assertEqual(proc.returncode, 0, err)
        cursor = json.loads(self.cursor_file.read_text(encoding="utf-8"))
        self.assertEqual(set(cursor["read"]), set(receipt_ids))
        self.assertEqual(list(self.crew.glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
