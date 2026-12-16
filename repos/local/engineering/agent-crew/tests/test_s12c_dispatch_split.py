#!/usr/bin/env python3
"""S12c：dispatch.py 剩余 6 个超长入口拆分后的步骤函数单测。

拆分目标：6 个入口 ≤80 行且行为/文案/rc 不变。这里覆盖拆分出的阶段函数，
与 golden 对比（各命令 --help 逐字节 + 拒绝路径输出与 rc）互补。
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import _support  # noqa: E402

_TESTS_DIR = Path(__file__).resolve().parent
_SCRIPTS = _TESTS_DIR.parent

_spec = _support.spec_from_file_location("dispatch_s12c", _SCRIPTS / "dispatch.py")
dm = importlib.util.module_from_spec(_spec)
sys.modules["dispatch_s12c"] = dm
_spec.loader.exec_module(dm)


_DISPATCH_PKG = _SCRIPTS / "crew_cli" / "dispatch"


def line_counts(filename: str) -> dict[str, int]:
    """T267：dispatch 已拆入 crew_cli/dispatch/ 包；统计包内全部模块函数行数。"""
    counts: dict[str, int] = {}
    for path in sorted(_DISPATCH_PKG.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef):
                counts.setdefault(node.name, node.end_lineno - node.lineno + 1)
    return counts


class SplitBudgetTest(unittest.TestCase):
    def test_entries_and_step_functions_within_80_lines(self):
        targets = (
            "cmd_notify", "build_parser", "cmd_prompt",
            "create_tab_near", "validate_descriptor", "cmd_worktree",
            "_validate_descriptor_identity", "_validate_descriptor_capabilities",
            "_validate_descriptor_gates", "_message_with_receipt",
            "_prompt_check_ctx", "_prompt_check_focus", "_prompt_check_approvals",
            "_prompt_deliver", "_notify_resolve_target", "_notify_write_inbox",
            "_notify_deliver", "_notify_finish", "_worktree_validate",
            "_worktree_create", "_worktree_register", "_worktree_report",
            "_tab_near_anchor", "_tab_near_create", "_tab_near_move",
            "_tab_near_report", "_add_compose_parser", "_add_start_parser",
            "_add_prompt_parser", "_add_notify_parser", "_add_close_parser",
            "_add_status_parser", "_add_capacity_parser", "_add_list_parser",
            "_add_tab_parser", "_add_pane_parser", "_add_worktree_parser",
        )
        counts = line_counts("dispatch.py")
        for name in targets:
            with self.subTest(function=name):
                self.assertIn(name, counts)
                self.assertLessEqual(counts[name], 80,
                                     f"dispatch.py:{name} {counts[name]} 行 >80")


class ValidateDescriptorSplitTest(unittest.TestCase):
    def _parsed(self, **overrides):
        descriptor = {
            "id": "builder-x", "extends": "skill:builder",
            "managed": False,
            "capabilities": list(dm.CORE_ROLES["builder"]["capabilities"]),
            "gates": ["proj-gate"], "lifecycle": "keep-until",
            "prompt": "roles/builder-x.md",
        }
        descriptor.update(overrides)
        return {"descriptor": descriptor, "rel_path": "roles/builder-x.md",
                "runtime": "claude", "custom": True}

    def test_valid_custom_descriptor_returns_composed_gates(self):
        config = {"hooks": {"gatePolicy": {"appendGates": [{"id": "proj-gate"}]}}}
        base_gates = list(dm.CORE_ROLES["builder"]["gates"])
        info, errors = dm.validate_descriptor(self._parsed(), config, base_gates)
        self.assertEqual([], errors)
        self.assertEqual("builder-x", info["id"])
        self.assertEqual("builder", info["base_role"])
        self.assertEqual(dm.CORE_ROLES["builder"]["capabilities"],
                         info["capabilities"])
        self.assertEqual(base_gates + ["proj-gate"], info["gates"])

    def test_identity_capability_and_gate_errors_accumulate_in_order(self):
        parsed = self._parsed(id="Bad Id", capabilities=["hack"],
                              gates=["three-human-gates"])
        info, errors = dm.validate_descriptor(parsed, {}, [])
        self.assertEqual("builder", info["base_role"])
        self.assertTrue(any("id 非法" in e for e in errors))
        self.assertTrue(any("未知 capabilities" in e for e in errors))
        self.assertTrue(any("核心 gate" in e for e in errors))
        # 身份类错误先于 capabilities/gates 类输出。
        self.assertIn("id 非法", errors[0])


def message_args(path: Path, no_require_receipt: bool = False,
                 require_receipt: bool = False) -> argparse.Namespace:
    return argparse.Namespace(message_file=str(path), message=None,
                              no_require_receipt=no_require_receipt,
                              require_receipt=require_receipt)


class MessageWithReceiptTest(unittest.TestCase):
    def test_default_keeps_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "msg.md"
            path.write_text("hello\n\n", encoding="utf-8")
            message, required = dm._message_with_receipt(message_args(path))
            self.assertFalse(required)
            self.assertEqual("hello\n\n", message)

    def test_require_receipt_appends_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "msg.md"
            path.write_text("hello\n\n", encoding="utf-8")
            message, required = dm._message_with_receipt(
                message_args(path, require_receipt=True))
            self.assertTrue(required)
            self.assertTrue(message.endswith(dm.RECEIPT_LINE))
            message2, _ = dm._message_with_receipt(
                message_args(path, require_receipt=True))
            self.assertNotIn(dm.RECEIPT_LINE + "\n" + dm.RECEIPT_LINE, message2)

    def test_no_require_receipt_keeps_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "msg.md"
            path.write_text("hello\n", encoding="utf-8")
            message, required = dm._message_with_receipt(
                message_args(path, no_require_receipt=True))
            self.assertFalse(required)
            self.assertEqual("hello\n", message)


def notify_args(**kw):
    base = dict(agent=None, workspace=None, role=None, message=None,
                message_file=None, ack=None, json=False, no_require_receipt=False)
    base.update(kw)
    return argparse.Namespace(**base)


class NotifySplitTest(unittest.TestCase):
    def test_resolve_target_conflicts_and_literal(self):
        with self.assertRaises(dm.DispatchError) as ctx:
            dm._notify_resolve_target(notify_args(agent="a", role="r"))
        self.assertEqual(1, ctx.exception.code)

        with self.assertRaises(dm.DispatchError):
            dm._notify_resolve_target(notify_args(workspace="w"))

        with mock.patch.object(dm, "herdr_agents",
                               mock.Mock(return_value=[{"name": "a"}])), \
                mock.patch.object(dm, "resolve_agent_entry",
                                  mock.Mock(return_value={"name": "a"})):
            target, resolution, entry, agents, err = dm._notify_resolve_target(
                notify_args(agent="a"))
        self.assertEqual(("a", "literal", ""), (target, resolution, err))
        self.assertEqual({"name": "a"}, entry)
        self.assertEqual([{"name": "a"}], agents)

    def test_deliver_done_and_focused_and_plain(self):
        done_entry = {"agent_status": "done"}
        with mock.patch.object(dm, "pane_focus_state",
                               mock.Mock(return_value=(False, "", True))), \
                mock.patch.object(dm, "herdr_notify", mock.Mock(return_value=True)):
            channel, skipped, _reason, notified, skip_reason = dm._notify_deliver(
                "t", done_entry, [], "m", "")
        self.assertEqual(("inbox", "done", False), (channel, skipped, notified))
        self.assertIn("已完成回合", skip_reason)

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(dm, "pane_focus_state",
                                  mock.Mock(return_value=(True, "focused", True))), \
                mock.patch.object(dm, "herdr_notify", mock.Mock(return_value=False)):
            channel, skipped, _reason, _notified, _skip = dm._notify_deliver(
                "t", None, [], "m", "", root=Path(tmp))
        self.assertEqual(("inbox_fallback", "unknown"), (channel, skipped))

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(dm, "pane_focus_state",
                                  mock.Mock(return_value=(False, "", True))), \
                mock.patch.object(dm, "run_herdr", mock.Mock()) as run:
            got = dm._notify_deliver("t", {}, [], "m", "", root=Path(tmp))
        run.assert_called_once_with(["herdr", "agent", "prompt", "t", "m"])
        self.assertEqual("herdr", got[0])
        self.assertIsNone(got[1])

    def test_finish_ok_and_degraded(self):
        with mock.patch.object(dm, "append_log", mock.Mock()), \
                mock.patch.object(dm, "print_json", mock.Mock()) as printed:
            code = dm._notify_finish(
                notify_args(json=True), Path("/p"), "t", "literal", "herdr", None,
                None, False, True, "written", Path("/inbox"), "", "")
        self.assertEqual(0, code)
        printed.assert_called_once()
        self.assertEqual("ok", printed.call_args.args[0]["result"])

        with mock.patch.object(dm, "append_log", mock.Mock()), \
                mock.patch.object(dm, "print_json", mock.Mock()) as printed:
            code = dm._notify_finish(
                notify_args(json=True), Path("/p"), "t", "literal", "inbox_fallback",
                "done", "", False, True, "skipped", None, "boom", "skipped")
        self.assertEqual(2, code)
        self.assertEqual("degraded", printed.call_args.args[0]["result"])


def prompt_args(**kw):
    base = dict(agent="w", allow_unknown_ctx=False, task=None, no_require_receipt=False,
                json=False, message=None, message_file=None)
    base.update(kw)
    return argparse.Namespace(**base)


class PromptSplitTest(unittest.TestCase):
    def test_ctx_refusal_logs_and_reraises(self):
        with mock.patch.object(dm, "check_worker_ctx",
                               mock.Mock(side_effect=dm.DispatchError("over", 1))), \
                mock.patch.object(dm, "append_log", mock.Mock()) as log:
            with self.assertRaises(dm.DispatchError):
                dm._prompt_check_ctx(prompt_args(), {"role": "builder"}, Path("/p"))
        self.assertEqual("refused-ctx", log.call_args.args[1]["result"])

    def test_ctx_success_returns_note(self):
        with mock.patch.object(dm, "check_worker_ctx",
                               mock.Mock(return_value=(0.1, "10%"))):
            note = dm._prompt_check_ctx(prompt_args(), {"role": "builder"}, Path("/p"))
        self.assertEqual("10%", note)

    def test_focus_refusal_paths(self):
        with mock.patch.object(dm, "pane_focus_state",
                               mock.Mock(return_value=(False, "", True))), \
                mock.patch.object(dm, "append_log", mock.Mock()) as log:
            self.assertFalse(dm._prompt_check_focus(
                prompt_args(), {}, "ctx", True, Path("/p")))
        log.assert_not_called()

        for focused in (True, None):
            # T132 起 focusedEmptyInject 默认开；本用例测开关关闭时的 T37 拒绝路径。
            with mock.patch.object(dm, "pane_focus_state",
                                   mock.Mock(return_value=(focused, "why", True))), \
                    mock.patch.object(dm.crew_prompt_box,
                                      "focused_empty_enabled",
                                      mock.Mock(return_value=False)), \
                    mock.patch.object(dm, "append_log", mock.Mock()) as log:
                with self.assertRaises(dm.DispatchError) as ctx:
                    dm._prompt_check_focus(
                        prompt_args(), {}, "ctx", True, Path("/p"))
            self.assertEqual(2, ctx.exception.code)
            log.assert_called_once()

    def test_approval_refusal_notifies(self):
        first = {"call_id": "c1", "tool": "Bash", "age_seconds": 180}
        with mock.patch.object(dm, "pending_approval_for",
                               mock.Mock(return_value=[first])), \
                mock.patch.object(dm, "append_log", mock.Mock()), \
                mock.patch.object(dm, "herdr_notify", mock.Mock()) as notify:
            with self.assertRaises(dm.DispatchError) as ctx:
                dm._prompt_check_approvals(
                    prompt_args(), {}, "ctx", True, Path("/p"))
        self.assertEqual(2, ctx.exception.code)
        notify.assert_called_once()

    def test_no_approval_is_noop(self):
        with mock.patch.object(dm, "pending_approval_for",
                               mock.Mock(return_value=[])):
            self.assertIsNone(dm._prompt_check_approvals(
                prompt_args(), {}, "ctx", True, Path("/p")))

    def test_deliver_runs_herdr_logs_and_prints(self):
        args = prompt_args(json=True)
        with mock.patch.object(dm, "run_herdr", mock.Mock()) as run, \
                mock.patch.object(dm, "append_log", mock.Mock()), \
                mock.patch.object(dm, "print", mock.Mock()) as out:
            dm._prompt_deliver(args, {"role": "builder"}, "ctx", True,
                               Path("/p"), "msg")
        # T236：prompt 三处跨仓校验会 live 读 agent list；实际投递仍只有一次。
        self.assertEqual(
            [["herdr", "agent", "prompt", "w", "msg"]],
            [call.args[0] for call in run.call_args_list
             if call.args and call.args[0][:3] == ["herdr", "agent", "prompt"]])
        self.assertIn('"result": "ok"', out.call_args.args[0])


def worktree_args(**kw):
    base = dict(worktree_command="create", branch="feat", base=None, path=None,
                label=None, stream="s", owner=None, json=True)
    base.update(kw)
    return argparse.Namespace(**base)


class WorktreeSplitTest(unittest.TestCase):
    def test_validate_rejections(self):
        with mock.patch.object(dm, "worktree_is_linked", mock.Mock(return_value=True)):
            with self.assertRaises(dm.DispatchError):
                dm._worktree_validate(worktree_args(), Path("/p"), object())

        with mock.patch.object(dm, "worktree_is_linked", mock.Mock(return_value=False)), \
                mock.patch.object(dm, "mounted_worktree_branches",
                                  mock.Mock(return_value={"feat": "/wt"})):
            with self.assertRaises(dm.DispatchError) as ctx:
                dm._worktree_validate(worktree_args(), Path("/p"), object())
        self.assertIn("/wt", str(ctx.exception))

    def test_validate_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "wt"
            with mock.patch.object(dm, "worktree_is_linked",
                                   mock.Mock(return_value=False)), \
                    mock.patch.object(dm, "mounted_worktree_branches",
                                      mock.Mock(return_value={})), \
                    mock.patch.object(dm, "resolve_worktree_base",
                                      mock.Mock(return_value=("main", "cfg"))):
                got = dm._worktree_validate(
                    worktree_args(path=str(target)), Path("/p"), object())
            self.assertEqual((target, "main", "cfg"), got)

    def test_create_parses_payload(self):
        payload = {"result": {"type": "worktree_created",
                              "worktree": {"path": "/wt"},
                              "workspace": {"workspace_id": "w1"},
                              "root_pane": {"pane_id": "p1"}}}
        with mock.patch.object(dm, "run_herdr",
                               mock.Mock(return_value=json.dumps(payload))):
            got = dm._worktree_create(worktree_args(), Path("/p"), Path("/wt"), "main")
        self.assertEqual(("/wt", "w1", "p1"), got)

    def test_create_rejects_bad_output(self):
        with mock.patch.object(dm, "run_herdr", mock.Mock(return_value="not-json")):
            with self.assertRaises(dm.DispatchError) as ctx:
                dm._worktree_create(worktree_args(), Path("/p"), Path("/wt"), "main")
        self.assertEqual(3, ctx.exception.code)

        with mock.patch.object(dm, "run_herdr",
                               mock.Mock(return_value=json.dumps({"result": {}}))):
            with self.assertRaises(dm.DispatchError) as ctx:
                dm._worktree_create(worktree_args(), Path("/p"), Path("/wt"), "main")
        self.assertEqual(3, ctx.exception.code)


class TabNearSplitTest(unittest.TestCase):
    def test_anchor_missing_agent_and_fields(self):
        with mock.patch.object(dm, "herdr_agents", mock.Mock(return_value=[])):
            with self.assertRaises(dm.DispatchError) as ctx:
                dm._tab_near_anchor(SimpleNamespace(near="a", workspace=None))
        self.assertEqual(1, ctx.exception.code)

        with mock.patch.object(dm, "herdr_agents",
                               mock.Mock(return_value=[{"name": "a", "tab_id": ""}])):
            with self.assertRaises(dm.DispatchError) as ctx:
                dm._tab_near_anchor(SimpleNamespace(near="a", workspace=None))
        self.assertEqual(3, ctx.exception.code)

    def test_anchor_success(self):
        with mock.patch.object(
                dm, "herdr_agents",
                mock.Mock(return_value=[{"name": "a", "tab_id": "t0",
                                         "workspace_id": "w0"}])), \
                mock.patch.object(dm, "tab_list",
                                  mock.Mock(return_value=[{"tab_id": "t0"}])):
            got = dm._tab_near_anchor(SimpleNamespace(near="a", workspace=None))
        self.assertEqual(("t0", "w0", 0), got)

    def test_move_noop_when_already_after_anchor(self):
        tabs = [{"tab_id": "t0"}, {"tab_id": "t1"}]
        with mock.patch.object(dm, "tab_list", mock.Mock(return_value=tabs)), \
                mock.patch.object(dm, "socket_call", mock.Mock()) as sock:
            got = dm._tab_near_move("t0", "w0", 0, "t1")
        sock.assert_not_called()
        self.assertEqual((None, 1), got)

    def test_move_reorders_and_reports_final_index(self):
        tabs_after = [{"tab_id": "t0"}, {"tab_id": "t9"}, {"tab_id": "t1"}]
        moved = {"result": {"tabs": [{"tab_id": "t0"}, {"tab_id": "t1"},
                                     {"tab_id": "t9"}]}}
        with mock.patch.object(dm, "tab_list", mock.Mock(return_value=tabs_after)), \
                mock.patch.object(dm, "socket_call", mock.Mock(return_value=moved)) as sock:
            got = dm._tab_near_move("t0", "w0", 0, "t1")
        sock.assert_called_once_with("tab.move", {"tab_id": "t1", "insert_index": 1})
        self.assertEqual((1, 1), got)


class BuildParserTest(unittest.TestCase):
    def test_subcommands_dispatch_to_entry_functions(self):
        parser = dm.build_parser()
        pairs = (
            (["compose", "--role", "builder"], dm.cmd_compose),
            (["start", "--role", "builder"], dm.cmd_start),
            (["prompt", "--agent", "a", "--message-file", "m"], dm.cmd_prompt),
            (["notify", "--agent", "a", "--message-file", "m"], dm.cmd_notify),
            (["close", "--agent", "a"], dm.cmd_close),
            (["status"], dm.cmd_status),
            (["capacity"], dm.cmd_capacity),
            (["list"], dm.cmd_list),
            (["tab", "create"], dm.cmd_tab),
            (["tab", "close", "--tab", "t"], dm.cmd_tab),
            (["pane", "split", "--pane", "p"], dm.cmd_pane),
            (["pane", "close", "--pane", "p"], dm.cmd_pane),
            (["worktree", "create", "--stream", "s", "--branch", "b"],
             dm.cmd_worktree),
        )
        for argv, func in pairs:
            with self.subTest(argv=argv):
                self.assertIs(func, parser.parse_args(argv).func)

    def test_root_default(self):
        args = dm.build_parser().parse_args(["status"])
        self.assertEqual(".", args.root)


if __name__ == "__main__":
    unittest.main()
