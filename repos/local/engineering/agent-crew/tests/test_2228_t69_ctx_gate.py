#!/usr/bin/env python3
"""2.2.28 T69①③：dispatch prompt worker ctx 硬门 + agent-log sender/task。

Captain 口径（2026-11-13，流 plan Decisions，不得改数）：
- worker ctx >40% 拒派新切片（rc=1 + compact 指令）；≥60% 拒派并要求关闭重建；
- ctx 解析不出 fail-closed 拒派（rc=1 + warning），逃生门 --allow-unknown-ctx；
- helm 自身豁免（交接阈值由 guard 管理）；firstmate 纳入 guard 扫描与 dispatch
  门，阈值读 helm.ctxWarn/ctxHandoff（T169/FB-106，A 案），`>=` 语义、等值先判
  handoff；firstmate ctx 未知时放行+留痕（worker 保持 fail-closed）；
- agent-log prompt 行补 sender/task（「谁派的活无法归因」缺口，case-ctx-audit）。

T223（Captain 2026-12-10 口径覆盖上条 ctx 未知部分）：ctx 解析不出一律放行并
审计 `ctx_unknown_allowed=1`（含 task/source/pane）；已知 40%/60% 阈值门不变；
`--allow-unknown-ctx` 保留兼容。
"""

from __future__ import annotations

import ast
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import _support  # noqa: E402
import template_loader

sys.path.insert(0, str(Path(__file__).resolve().parent))

SKILL_DIR = Path(__file__).resolve().parent.parent
DISPATCH = SKILL_DIR / "scripts" / "dispatch.py"
_spec = _support.spec_from_file_location("dispatch_t69", DISPATCH)
dispatch_mod = importlib.util.module_from_spec(_spec)
sys.modules["dispatch_t69"] = dispatch_mod
_spec.loader.exec_module(dispatch_mod)

_GUARD_SPEC = _support.spec_from_file_location(
    "crew_guard_t69", SKILL_DIR / "scripts" / "crew-guard.py")
cg = importlib.util.module_from_spec(_GUARD_SPEC)
sys.modules["crew_guard_t69"] = cg
_GUARD_SPEC.loader.exec_module(cg)

CTX_TEXT = "ctx 420k/1M\t一些终端输出"
_CTX_TEXT_RE = re.compile(
    r"ctx\s*\(?\s*(?:(\d+(?:\.\d+)?)\s*k\s*/\s*\d+(?:\.\d+)?\s*[kKmM]"
    r"|(\d+(?:\.\d+)?)\s*%)\s*\)?", re.IGNORECASE)
_PANES = ("wX:p0", "wX:p1", "wX:p2")


def _ctx_percent(text: str) -> float | None:
    match = _CTX_TEXT_RE.search(str(text or ""))
    if not match:
        return None
    if match.group(2) is not None:
        return float(match.group(2))
    return float(match.group(1)) / 10.0


def _write_ctx_files(crew: Path, panes, text: str, now: float) -> None:
    folder = crew / "ctx"
    stamp = datetime.fromtimestamp(now, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    pct = _ctx_percent(text)
    for pane in panes:
        path = folder / f"{pane.replace(':', '_')}.json"
        if pct is None:
            if path.exists():
                path.unlink()
            continue
        folder.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "session_id": f"s-{pane}", "pane": pane,
            "used_percentage": pct, "ts": stamp}), encoding="utf-8")


class CtxGateHarness(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.root.mkdir()
        registry = dispatch_mod.registry_path(self.root)
        registry.parent.mkdir(parents=True, exist_ok=True)
        registry.write_text(json.dumps({
            "t69-builder": {"role": "builder", "runtime": "claude"},
            "t69-helm": {"role": "helm", "runtime": "qoder"},
            "t69-fm": {"role": "firstmate", "runtime": "qoder"},
        }), encoding="utf-8")
        self.calls: list[list[str]] = []
        self._pane_text = CTX_TEXT
        self._sync_ctx()
        self.pane_text = CTX_TEXT

    @property
    def pane_text(self) -> str:
        return self._pane_text

    @pane_text.setter
    def pane_text(self, value: str) -> None:
        self._pane_text = value
        self._sync_ctx()

    def _sync_ctx(self) -> None:
        _write_ctx_files(dispatch_mod.crew_dir(self.root), _PANES,
                         self._pane_text, time.time())

    def fake_herdr(self, argv: list[str]) -> str:
        self.calls.append(list(argv))
        if argv[:3] == ["herdr", "agent", "list"]:
            return json.dumps({"result": {"agents": [
                {"name": "t69-builder", "pane_id": "wX:p1"},
                {"name": "t69-helm", "pane_id": "wX:p0"},
                {"name": "t69-fm", "pane_id": "wX:p2"}]}})
        if argv[:3] == ["herdr", "pane", "list"]:
            return json.dumps({"result": {"panes": [
                {"pane_id": "wX:p0", "focused": False},
                {"pane_id": "wX:p1", "focused": False},
                {"pane_id": "wX:p2", "focused": False}]}})
        if argv[:3] == ["herdr", "pane", "process-info"]:
            return json.dumps({"result": {"approvals": []}})
        if argv[:3] == ["herdr", "pane", "read"]:
            return self.pane_text
        return ""

    def dispatch_main(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(dispatch_mod, "_precheck_dispatch",
                return_value=None), \
                mock.patch.object(dispatch_mod, "run_herdr", side_effect=self.fake_herdr):
            with redirect_stdout(out), redirect_stderr(err):
                code = dispatch_mod.main(["--root", str(self.root), *args])
        self.assertFalse(
            [call for call in self.calls if call[:3] == ["herdr", "pane", "read"]],
            f"ctx 不得读屏：{self.calls}")
        return code, out.getvalue(), err.getvalue()

    def _prompt_messages(self) -> list[str]:
        return [call[4] for call in self.calls
                if call[:3] == ["herdr", "agent", "prompt"]]

    def agent_log(self) -> list[dict]:
        path = dispatch_mod.crew_dir(self.root) / "agent-log.jsonl"
        rows = [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [row for row in rows if row.get("action") == "prompt"]


class CtxGateTest(CtxGateHarness):
    def test_under_40_percent_passes(self):
        self.pane_text = "ctx 210k/1M 输出"
        code, out, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--message-file", self._write_msg("hi"), "--json")
        self.assertEqual(0, code, err)
        row = self.agent_log()[-1]
        self.assertEqual("ctx 21%", row["ctx"])

    def test_exactly_40_percent_passes(self):
        """>40% 才拒（40.0% 不拒）。"""
        self.pane_text = "ctx (400k/1M)"
        code, _, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--message-file", self._write_msg("hi"), "--json")
        self.assertEqual(0, code, err)

    def test_worker_prompt_appends_read_budget_only_on_opt_in(self):
        """需求9 D1：默认不附；--with-read-budget 才附 ≤300B 读取预算块。"""
        self.pane_text = "ctx 100k/1M"
        code, _, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder",
            "--message-file", self._write_msg("工单正文"), "--json")
        self.assertEqual(0, code, err)
        self.assertNotIn("【读取预算】", self._prompt_messages()[-1])
        code, _, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--with-read-budget",
            "--message-file", self._write_msg("工单正文2"), "--json")
        self.assertEqual(0, code, err)
        message = self._prompt_messages()[-1]
        self.assertIn("工单正文2", message)
        self.assertIn("【读取预算】", message)
        budget = next(line for line in message.splitlines()
                      if line.startswith("【读取预算】"))
        self.assertLessEqual(len(budget.encode("utf-8")), 300)

    def test_no_read_budget_flag_and_config(self):
        """需求9 D1：--no-read-budget 保持关闭；旧配置 false 不开启。"""
        self.pane_text = "ctx 100k/1M"
        code, _, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--no-read-budget",
            "--message-file", self._write_msg("正文"), "--json")
        self.assertEqual(0, code, err)
        self.assertNotIn("【读取预算】", self._prompt_messages()[-1])
        planning = self.root / ".planning"
        planning.mkdir(exist_ok=True)
        (planning / "orchestration.json").write_text(
            json.dumps({"dispatch": {"readBudget": False}}), encoding="utf-8")
        code, _, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder",
            "--message-file", self._write_msg("正文2"), "--json")
        self.assertEqual(0, code, err)
        self.assertNotIn("【读取预算】", self._prompt_messages()[-1])

    def test_helm_prompt_skips_read_budget(self):
        """T192：helm/firstmate 属编排角色，不附读取预算块。"""
        self.pane_text = "ctx 100k/1M"
        for agent in ("t69-helm", "t69-fm"):
            with self.subTest(agent=agent):
                code, _, err = self.dispatch_main(
                    "prompt", "--agent", agent,
                    "--message-file", self._write_msg("正文"), "--json")
                self.assertEqual(0, code, err)
                self.assertNotIn("【读取预算】", self._prompt_messages()[-1])

    def test_over_40_percent_rejected_with_compact_directive(self):
        self.pane_text = "ctx 450k/1M"
        code, _, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--message-file", self._write_msg("hi"))
        self.assertEqual(1, code)
        self.assertIn(">40%", err)
        self.assertIn("/compact", err)
        self.assertIn("compact 保真清单", err)
        self.assertIn("Decisions", err, "保真清单原文必须完整进拒派输出")

    def test_over_60_percent_rejected_with_rebuild_directive(self):
        self.pane_text = "ctx 650k/1M"
        code, _, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--message-file", self._write_msg("hi"))
        self.assertEqual(1, code)
        self.assertIn("≥60%", err)
        self.assertIn("关闭", err)
        self.assertIn("重建", err)

    def _write_msg(self, text: str) -> str:
        """2.2.32/T76/B3：--message/--message-file 只收文件路径（夹具落盘）。"""
        import tempfile as _tf
        path = Path(_tf.mkstemp(suffix=".md")[1])
        path.write_text(text, encoding="utf-8")
        return str(path)

    def test_unknown_ctx_allowed_with_audit(self):
        """T223/Captain 2026-12-10：ctx 未知一律放行并审计。"""
        self.pane_text = "worker 一片忙碌，无 ctx 字样"
        code, _, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--message-file", self._write_msg("hi"))
        self.assertEqual(0, code, err)
        rows = [row for row in self.agent_log()
                if row.get("ctx_unknown_allowed") == 1]
        self.assertEqual(1, len(rows))
        self.assertEqual("ctx-unknown-allowed", rows[0]["result"])
        self.assertIn("ctx 未知", rows[0]["reason"])

    def test_unknown_ctx_escape_hatch_passes(self):
        self.pane_text = "无 ctx 字样"
        code, _, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--message-file", self._write_msg("hi"),
            "--allow-unknown-ctx", "--json")
        self.assertEqual(0, code, err)
        row = self.agent_log()[-1]
        self.assertIn("ctx 未知", row["ctx"])
        self.assertIn("放行", row["ctx"])

    def test_helm_target_exempt_from_worker_gate(self):
        """helm 自身走 guard 交接机制，不适用 40/60 worker 门。"""
        self.pane_text = "ctx 950k/1M（helm 满载也不由本门拦截）"
        code, _, err = self.dispatch_main(
            "prompt", "--agent", "t69-helm", "--message-file", self._write_msg("hi"), "--json")
        self.assertEqual(0, code, err)
        row = self.agent_log()[-1]
        self.assertIn("跳过 worker 门", row["ctx"])

    def test_missing_ctx_file_allowed_without_pane_read(self):
        """T253：文件缺失→未知放行+审计；不触发任何 herdr pane read。"""
        self.pane_text = ""
        code, _, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--message-file", self._write_msg("hi"))
        self.assertEqual(0, code, err)
        rows = [row for row in self.agent_log()
                if row.get("ctx_unknown_allowed") == 1]
        self.assertEqual(1, len(rows))
        self.assertIn("ctx 未知", rows[0]["reason"])
        self.assertIn("无匹配", rows[0]["reason"])

    def test_stale_ctx_file_allowed_without_pane_read(self):
        """T253/T334：非目标的过期文件不采用（不当作最后已知）→ 未知放行且不读屏。"""
        self.pane_text = ""
        folder = dispatch_mod.crew_dir(self.root) / "ctx"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "old.json").write_text(json.dumps({
            "session_id": "old", "pane": "wX:p9", "used_percentage": 80,
            "ts": "2020-01-01T00:00:00Z"}), encoding="utf-8")
        code, _, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--message-file", self._write_msg("hi"),
            "--allow-unknown-ctx", "--json")
        self.assertEqual(0, code, err)
        rows = [row for row in self.agent_log()
                if row.get("ctx_unknown_allowed") == 1]
        self.assertEqual(1, len(rows))
        self.assertIn("过期", rows[0]["reason"])
        self.assertEqual("无", rows[0]["last_known"])

    def _write_ctx_config(self, warn: float, handoff: float) -> None:
        path = self.root / ".planning" / "orchestration.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"helm": {
            "ctxWarn": warn, "ctxHandoff": handoff}}), encoding="utf-8")

    def test_firstmate_over_warn_rejected_with_handoff_directive(self):
        """T169：firstmate 超 warn（默认 0.55）拒派新切片，文案为交接语义。"""
        self.pane_text = "ctx 560k/1M"
        code, _, err = self.dispatch_main(
            "prompt", "--agent", "t69-fm", "--message-file", self._write_msg("hi"))
        self.assertEqual(1, code)
        self.assertIn("停止接新切片", err)
        self.assertIn("交接", err)
        self.assertIn("crew msg", err)
        self.assertNotIn("/compact", err, "firstmate 拒派不得给 worker 的 compact 语义")
        self.assertNotIn("关闭重建", err)

    def test_firstmate_at_handoff_rejected(self):
        """>= 语义：达 ctxHandoff（默认 0.6）拒派并要求交接/换副舵。"""
        self.pane_text = "ctx 600k/1M"
        code, _, err = self.dispatch_main(
            "prompt", "--agent", "t69-fm", "--message-file", self._write_msg("hi"))
        self.assertEqual(1, code)
        self.assertIn("交接线", err)
        self.assertIn("换副舵", err)
        self.assertNotIn("/compact", err)

    def test_firstmate_thresholds_follow_helm_config(self):
        """A 案：firstmate 阈值读 helm.ctxWarn/ctxHandoff（0.55/0.55 等值）。"""
        self._write_ctx_config(0.55, 0.55)
        self.pane_text = "ctx 500k/1M"
        code, _, err = self.dispatch_main(
            "prompt", "--agent", "t69-fm", "--message-file", self._write_msg("hi"), "--json")
        self.assertEqual(0, code, err)
        self.pane_text = "ctx 560k/1M"
        code, _, err = self.dispatch_main(
            "prompt", "--agent", "t69-fm", "--message-file", self._write_msg("hi2"))
        self.assertEqual(1, code)
        self.assertIn("交接线", err, "0.55/0.55 等值必须先判 handoff")

    def test_firstmate_unknown_ctx_passes_with_log(self):
        """firstmate ctx 未知：放行 + agent-log 留痕（worker 未知同样放行，T223）。"""
        self.pane_text = "无 ctx 字样"
        code, _, err = self.dispatch_main(
            "prompt", "--agent", "t69-fm", "--message-file", self._write_msg("hi"), "--json")
        self.assertEqual(0, code, err)
        row = self.agent_log()[-1]
        self.assertIn("ctx 未知", row["ctx"])
        self.assertIn("放行", row["ctx"])
        self.assertIn("firstmate", row["ctx"])

    def test_check_worker_ctx_firstmate_reads_thresholds_when_omitted(self):
        """P2-2：未传阈值时函内按 root 读配置（A 案），不静默回落 worker 40/60。"""
        with mock.patch.object(dispatch_mod, "worker_ctx_ratio",
                               return_value=(0.35, "pane wX:p9")):
            ratio, _ = dispatch_mod.check_worker_ctx(
                "t69-fm", "firstmate", False, root=self.root)
            self.assertEqual(0.35, ratio)
        with mock.patch.object(dispatch_mod, "worker_ctx_ratio",
                               return_value=(0.56, "pane wX:p9")):
            with self.assertRaises(dispatch_mod.DispatchError) as ctx:
                dispatch_mod.check_worker_ctx(
                    "t69-fm", "firstmate", False, root=self.root)
            self.assertIn("预警线", str(ctx.exception))
        self._write_ctx_config(0.55, 0.55)
        with mock.patch.object(dispatch_mod, "worker_ctx_ratio",
                               return_value=(0.50, "pane wX:p9")):
            ratio, _ = dispatch_mod.check_worker_ctx(
                "t69-fm", "firstmate", False, root=self.root)
            self.assertEqual(0.50, ratio, "配置 0.55 时 0.50 应放行，不得回落 0.4")
        with mock.patch.object(dispatch_mod, "worker_ctx_ratio",
                               return_value=(0.56, "pane wX:p9")):
            with self.assertRaises(dispatch_mod.DispatchError) as ctx:
                dispatch_mod.check_worker_ctx(
                    "t69-fm", "firstmate", False, root=self.root)
            self.assertIn("交接线", str(ctx.exception))
        with mock.patch.object(
                dispatch_mod, "worker_ctx_ratio",
                side_effect=AssertionError("阈值校验失败前不得读 ctx")) as read:
            with self.assertRaises(dispatch_mod.DispatchError) as ctx:
                dispatch_mod.check_worker_ctx("t69-fm", "firstmate", False)
        read.assert_not_called()
        self.assertIn("root", str(ctx.exception), "缺阈值且缺 root 必须显式拒绝")

    def test_reject_logged_as_refused_ctx(self):
        """S-4：ctx 拒派必须落 agent-log（result=refused-ctx），可事后排障。"""
        self.pane_text = "ctx 450k/1M"
        code, _, _err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--message-file", self._write_msg("hi"),
            "--task", "t69-reject-log")
        self.assertEqual(1, code)
        rows = [row for row in self.agent_log()
                if row.get("result") == "refused-ctx"]
        self.assertEqual(1, len(rows), "拒派必须有 refused-ctx 审计行")
        self.assertEqual("t69-builder", rows[0]["agent"])
        self.assertEqual("t69-reject-log", rows[0]["task"])
        self.assertIn("compact", rows[0]["reason"])

    def test_missing_agent_ctx_allowed(self):
        """T223：目标不在 herdr agent list → ctx 未知 → 放行并审计。"""
        code, _, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--message-file", self._write_msg("hi"))
        self.calls.clear()  # 前面已跑过一次；重跑一遍换目标
        self.pane_text = ""
        code, _, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--message-file", self._write_msg("hi"))
        self.assertEqual(0, code, err)
        rows = [row for row in self.agent_log()
                if row.get("ctx_unknown_allowed") == 1]
        self.assertTrue(rows, "未知 ctx 必须留审计行")


class T144CompactGateTest(CtxGateHarness):
    """T144/FB-092：worker ctx >40% 时 `--compact` 投递放行，≥60% 不豁免。

    40% 门禁此前连内容为 /compact 的 prompt 也拒（dispatch 无 compact 子命令），
    唯一注入入口无法执行它要求的补救 → 加 `--compact` 显式开关：固定投递裸
    /compact（不追加回执行），>40% 放行并落 agent-log `compact=1`，≥60% 仍拒。
    T275/FB-157：本类只验既有豁免语义，关闭 compact 刷新等待避免夹具空等。
    """

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(
            os.environ, {"CREW_COMPACT_REFRESH_TIMEOUT": "0"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _write_msg(self, text: str) -> str:
        """2.2.32/T76/B3：--message/--message-file 只收文件路径（夹具落盘）。"""
        import tempfile as _tf
        path = Path(_tf.mkstemp(suffix=".md")[1])
        path.write_text(text, encoding="utf-8")
        return str(path)

    def _prompt_messages(self) -> list[str]:
        return [call[4] for call in self.calls
                if call[:3] == ["herdr", "agent", "prompt"]]

    def _write_start_log(self) -> None:
        """造一个「新工位首报未完成」窗口（start 在 15 分钟内、其后无 ok prompt）。"""
        path = dispatch_mod.crew_dir(self.root) / "agent-log.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "ts": dispatch_mod.utc_now(),
            "action": "start",
            "agent": "t69-builder",
            "result": "ok",
        }) + "\n", encoding="utf-8")

    def _queue(self) -> list[dict]:
        path = dispatch_mod.prompt_queue_path(self.root, "t69-builder")
        if not path.is_file():
            return []
        return json.loads(path.read_text(encoding="utf-8")).get("messages", [])

    def test_compact_allowed_over_40_percent_and_logged(self):
        self.pane_text = "ctx 410k/1M"
        code, _out, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--compact",
            "--task", "t144-compact", "--json")
        self.assertEqual(0, code, err)
        row = self.agent_log()[-1]
        self.assertEqual("ok", row["result"])
        self.assertEqual("herdr", row["delivery"])
        self.assertEqual(1, row["compact"])
        self.assertIn("41%", row["ctx"])
        self.assertEqual("t144-compact", row["task"])
        self.assertEqual(["/compact"], self._prompt_messages(),
                         "compact 投递必须是裸 /compact（不得追加回执行）")

    def test_plain_message_over_40_percent_still_rejected_with_compact_hint(self):
        self.pane_text = "ctx 410k/1M"
        code, _out, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder",
            "--message-file", self._write_msg("hi"))
        self.assertEqual(1, code)
        self.assertIn(">40%", err)
        self.assertIn("--compact", err, "拒派提示必须指明 compact 可用 dispatch 投递")
        self.assertEqual([], self._prompt_messages())

    def test_compact_rejected_at_60_percent(self):
        self.pane_text = "ctx 610k/1M"
        code, _out, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--compact")
        self.assertEqual(1, code)
        self.assertIn("≥60%", err)
        self.assertIn("重建", err)
        refused = [r for r in self.agent_log() if r.get("result") == "refused-ctx"]
        self.assertEqual(1, len(refused))
        self.assertEqual(1, refused[0]["compact"])
        self.assertEqual([], self._prompt_messages(), "≥60% 不豁免 compact")

    def test_compact_under_threshold_unchanged(self):
        self.pane_text = "ctx 210k/1M"
        code, _out, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--compact", "--json")
        self.assertEqual(0, code, err)
        row = self.agent_log()[-1]
        self.assertEqual("ok", row["result"])
        self.assertEqual(1, row["compact"])
        self.assertEqual(["/compact"], self._prompt_messages())

    def test_compact_focused_empty_delivered_bare(self):
        """聚焦空输入注入也必须保持裸 /compact：叫醒前缀会让斜杠命令失效。"""
        (self.root / ".planning").mkdir(parents=True, exist_ok=True)
        (self.root / ".planning" / "orchestration.json").write_text(
            '{"guard": {"focusedEmptyInject": true}}', encoding="utf-8")
        self.pane_text = "ctx 410k/1M"
        with mock.patch.object(dispatch_mod, "pane_focus_state",
                               return_value=(True, "", True)), \
                mock.patch.object(
                    dispatch_mod.crew_prompt_box, "focused_empty_inject",
                    return_value={"verdict": "empty", "reason": "输入区空"}):
            code, _out, err = self.dispatch_main(
                "prompt", "--agent", "t69-builder", "--compact", "--json")
        self.assertEqual(0, code, err)
        self.assertEqual(["/compact"], self._prompt_messages())

    def test_compact_conflicts_with_message_file(self):
        self.pane_text = "ctx 210k/1M"
        code, _out, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--compact",
            "--message-file", self._write_msg("hi"))
        self.assertEqual(1, code)
        self.assertIn("互斥", err)
        self.assertEqual([], self._prompt_messages())

    def test_flush_with_compact_flag_rejected(self):
        """P2-2：--flush --compact 不得把豁免套给整批普通排队消息。"""
        self._write_start_log()
        self.pane_text = "ctx 410k/1M"
        code, _out, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder",
            "--message-file", self._write_msg("hi"))
        self.assertEqual(0, code, err)  # 首报窗口内先入队
        self.assertEqual(1, len(self._queue()))
        code, _out, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--flush", "--compact")
        self.assertEqual(1, code)
        self.assertIn("互斥", err)
        self.assertEqual([], self._prompt_messages(), "普通排队消息不得被投递")
        self.assertEqual(1, len(self._queue()), "队列应保持原样")

    def test_queued_compact_exempted_on_flush(self):
        """P2-2：入队 compact → flush 在 41% 仍豁免并落 compact=1。"""
        self._write_start_log()
        self.pane_text = "ctx 410k/1M"
        code, _out, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--compact")
        self.assertEqual(0, code, err)
        self.assertEqual(["/compact"], [m["message"] for m in self._queue()])
        code, _out, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--flush", "--json")
        self.assertEqual(0, code, err)
        self.assertEqual(["/compact"], self._prompt_messages())
        row = self.agent_log()[-1]
        self.assertEqual("ok", row.get("result"))
        self.assertEqual(1, row.get("compact"))
        self.assertEqual([], self._queue(), "投递后队列清空")

    def test_flush_plain_message_over_40_percent_rejected(self):
        """P2-2：flush 普通队列消息在 41% 仍拒，消息并回队列不投递。"""
        self._write_start_log()
        self.pane_text = "ctx 410k/1M"
        code, _out, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder",
            "--message-file", self._write_msg("hi"))
        self.assertEqual(0, code, err)
        code, _out, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--flush")
        self.assertEqual(1, code)
        self.assertIn(">40%", err)
        self.assertEqual([], self._prompt_messages())
        self.assertEqual(1, len(self._queue()), "被拒消息应并回队列")
        refused = [r for r in self.agent_log() if r.get("result") == "refused-ctx"]
        self.assertEqual(1, len(refused))

    def _enqueue(self, kind: str) -> int:
        if kind == "compact":
            args = ("prompt", "--agent", "t69-builder", "--compact")
        else:
            args = ("prompt", "--agent", "t69-builder",
                    "--message-file", self._write_msg("普通排活消息"))
        code, _out, err = self.dispatch_main(*args)
        self.assertEqual(0, code, err)
        return code

    def _assert_mixed_flush(self, order: tuple[str, ...]) -> None:
        """P2-1：混合队列里前置普通项被拒不得阻断后续 compact 投递。"""
        self._write_start_log()
        self.pane_text = "ctx 410k/1M"
        for kind in order:
            self._enqueue(kind)
        self.assertEqual(len(order), len(self._queue()))
        code, _out, err = self.dispatch_main(
            "prompt", "--agent", "t69-builder", "--flush", "--json")
        # T223：已知高 ctx 项被拒（含混合队列）必须非 0 并给原因；compact 仍投递。
        self.assertEqual(1, code, err)
        self.assertIn("已重投 1 条", err)
        self.assertIn(">40%", err)
        self.assertEqual(["/compact"], self._prompt_messages(),
                         "mixed 队列的 compact 必须投递（不饿死）")
        left = self._queue()
        self.assertEqual(1, len(left), "被拒的普通项应保留排队")
        self.assertNotEqual("/compact", left[0]["message"])
        refused = [r for r in self.agent_log() if r.get("result") == "refused-ctx"]
        self.assertEqual(1, len(refused))
        self.assertIn(">40%", refused[0].get("reason", ""))

    def test_mixed_queue_plain_then_compact(self):
        self._assert_mixed_flush(("plain", "compact"))

    def test_mixed_queue_compact_then_plain(self):
        self._assert_mixed_flush(("compact", "plain"))


class ArgparseHelpPercentTest(unittest.TestCase):
    """T144 P0-1：Python 3.13+ 在 add_argument 时校验 help 格式，裸 % 直接崩溃。

    uv pytest 跑 3.12 覆盖不到该行为，故加 AST 守卫（production scripts 全域）。
    """

    KWARGS = {"help", "description", "epilog", "usage"}
    SPEC = re.compile(r"%\([A-Za-z_][A-Za-z0-9_]*\)[sdr]")

    @staticmethod
    def _text(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.JoinedStr):
            return "".join(v.value for v in node.values
                           if isinstance(v, ast.Constant) and isinstance(v.value, str))
        return None

    def test_no_bare_percent_in_argparse_texts(self):
        offenders = []
        for path in sorted((SKILL_DIR / "crew_cli").rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                name = getattr(node.func, "attr", getattr(node.func, "id", ""))
                if name not in {"add_argument", "add_parser", "ArgumentParser"}:
                    continue
                for kw in node.keywords:
                    if kw.arg not in self.KWARGS:
                        continue
                    text = self._text(kw.value)
                    if not text or "%" not in text:
                        continue
                    rest = self.SPEC.sub("", text.replace("%%", ""))
                    if "%" in rest:
                        offenders.append(f"{path.name}:{node.lineno} {kw.arg}")
        self.assertEqual(
            [], offenders, f"argparse 文本含裸 %（Python 3.13+ rc=1）：{offenders}")

    def test_dispatch_help_builds(self):
        """本测试栈（3.12）同口径冒烟：全部关键子命令 --help rc=0。"""
        for argv in (["--help"], ["prompt", "--help"], ["start", "--help"]):
            with self.subTest(argv=argv), \
                    redirect_stdout(io.StringIO()), \
                    redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    dispatch_mod.main(argv)
                self.assertEqual(0, ctx.exception.code)


class SenderTaskLogTest(CtxGateHarness):
    def _write_msg(self, text: str) -> str:
        """2.2.32/T76/B3：--message/--message-file 只收文件路径（夹具落盘）。"""
        import tempfile as _tf
        path = Path(_tf.mkstemp(suffix=".md")[1])
        path.write_text(text, encoding="utf-8")
        return str(path)

    def test_prompt_log_has_sender_and_task(self):
        self.pane_text = "ctx 100k/1M"
        with mock.patch.dict("os.environ", {"CREW_AGENT_NAME": "patch-2228-firstmate"}):
            code, _, err = self.dispatch_main(
                "prompt", "--agent", "t69-builder", "--message-file", self._write_msg("hi"),
                "--task", "patch-2228/S6", "--json")
        self.assertEqual(0, code, err)
        row = self.agent_log()[-1]
        self.assertEqual("patch-2228-firstmate", row["sender"])
        self.assertEqual("patch-2228/S6", row["task"])

    def test_sender_defaults_without_env(self):
        self.pane_text = "ctx 100k/1M"
        import os
        env = {k: v for k, v in os.environ.items()
               if k not in ("CREW_AGENT_NAME", "INONE_AGENT_NAME")}
        with mock.patch.dict("os.environ", env, clear=True):
            code, _, err = self.dispatch_main(
                "prompt", "--agent", "t69-builder", "--message-file", self._write_msg("hi"), "--json")
        self.assertEqual(0, code, err)
        self.assertEqual("dispatch", self.agent_log()[-1]["sender"])


class GuardWorkerCtxScanTest(unittest.TestCase):
    """T69②：guard 逐非 helm worker ctx 扫描（>40% 告警 / ≥60% 重建建议）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.root = self.base / "repo"
        self.crew = self.base / "crew"
        self.root.mkdir()
        self.now = [1_700_000_000.0]
        self.agents: list[dict] = []
        self._pane_text = ""
        self.prompt_calls: list[tuple[str, str]] = []
        self.notify_calls: list[tuple[str, str]] = []
        self.logs: list[str] = []
        self._write_plans()

    @property
    def pane_text(self) -> str:
        return self._pane_text

    @pane_text.setter
    def pane_text(self, value: str) -> None:
        self._pane_text = value
        self._sync_ctx()

    def _sync_ctx(self) -> None:
        panes = [a.get("pane_id") or f"pane-{a.get('name')}"
                 for a in self.agents]
        _write_ctx_files(self.crew, panes, self._pane_text, self.now[0])

    def _write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _write_plans(self) -> None:
        self._write(self.root / ".planning" / "flow-a" / "task_plan.md",
                    "# T\n\n## Phases\n")
        self._write(self.root / ".planning" / "portfolio" / "task_plan.md",
                    "# P\n\n## Backlog\n\n| # | 目标 | P | 依赖 | 阻塞 |\n|---|---|---|---|---|\n")
        # 2.2.34/10-B：叫醒统一 interrupt（T208）；本用例回归注入通道，
        # 夹具钉 interrupt 档（缺省/silent/notify 见 test_2234_wakemode.py）。
        self._write(self.root / ".planning" / "orchestration.json",
                    json.dumps({"guard": {"wakeMode": "interrupt", "wakeDigestMinutes": 0}}))

    def make_guard(self, helm_name: str = "helm-1"):
        self._sync_ctx()
        return cg.Guard(
            root=self.root,
            crew_dir=self.crew,
            helm=helm_name,
            interval=120,
            clock=lambda: self.now[0],
            list_agents=lambda: [
                dict(a, pane_id=a.get("pane_id", f"pane-{a.get('name')}"))
                for a in self.agents],
            list_panes=lambda: [
                {"pane_id": a.get("pane_id", f"pane-{a.get('name')}"),
                 "focused": False} for a in self.agents],
            prompt=lambda name, message: (
                self.prompt_calls.append((name, message)) or True),
            notify=lambda title, body: (
                self.notify_calls.append((title, body)) or True),
            run_status=lambda root, flag: (0, "ok"),
            run_rotate=lambda root: (0, ""),
            run_reaper=lambda root, crew: (0, "ok"),
            pause=lambda _seconds: None,
            dispatch=lambda root, args: (0, "", ""),
            log_fn=self.logs.append,
            # T233：主 wake 判定归引擎；本文件场景输入区为空 → 允许注入。
            prompt_box_state=lambda _target: {
                "verdict": "empty", "reason": "empty_input", "evidence": {}},
        )

    def test_over_40_worker_alerted_one_line(self):
        self.agents = [{"name": "builder-1", "agent_status": "working"}]
        self.pane_text = "ctx 450k/1M"
        guard = self.make_guard()
        guard.prompt_box_state = lambda _target: {
            "verdict": "empty", "reason": "empty_input", "evidence": {}}
        result = guard.run_once()
        self.assertTrue(result["woke"], "纯 ctx 告警也必须独立触发叫醒（不静默）")
        self.assertIn("worker ctx 超阈值", result["reason"])
        self.assertIn("builder-1 45%", result["reason"])
        # T242：首行仍是原因；后续行给口径区别与动作（不再要求恰好一句话）
        message = self.prompt_calls[0][1]
        self.assertIn(
            "worker ctx 超阈值（开工前口径，按 ctx）："
            "builder-1 45%（pane pane-builder-1）", message)
        self.assertIn("开工前预警线", message)
        self.assertIn("不是总舵交接线", message)
        self.assertNotIn("保真清单", message)

    def test_over_60_worker_reported_in_reason(self):
        self.agents = [{"name": "builder-1", "agent_status": "idle"}]
        self.pane_text = "ctx 650k/1M"
        guard = self.make_guard()
        result = guard.run_once()
        self.assertTrue(result["woke"])
        self.assertIn("builder-1 65%", result["reason"])

    def test_under_40_no_alert(self):
        self.agents = [{"name": "builder-1", "agent_status": "working"}]
        self.pane_text = "ctx 300k/1M"
        guard = self.make_guard()
        result = guard.run_once()
        self.assertFalse(result["woke"])
        self.assertNotIn("worker ctx 超阈值", result["reason"])

    def test_pre_edit_alert_deduped_once(self):
        """T192：同一 pane 开工前超线只通知一次，避免每轮刷屏。"""
        self.agents = [{"name": "builder-1", "agent_status": "working"}]
        self.pane_text = "ctx 450k/1M"
        guard = self.make_guard()
        first = guard.run_once()
        self.assertTrue(first["woke"])
        self.assertIn("worker ctx 超阈值", first["reason"])
        second = guard.run_once()
        self.assertFalse(second["woke"])
        self.assertNotIn("worker ctx 超阈值", second["reason"])
        alerts = self._ctx_alerts()
        self.assertIn("warn", alerts.get("pane-builder-1", {}))

    def test_pre_edit_ctx_warn_configurable(self):
        """T192：guard.preEditCtxWarn 可覆盖默认 40%。"""
        (self.root / ".planning" / "orchestration.json").write_text(
            json.dumps({"guard": {"wakeMode": "interrupt",
                                  "wakeDigestMinutes": 0,
                                  "preEditCtxWarn": 0.50}}),
            encoding="utf-8")
        self.agents = [{"name": "builder-1", "agent_status": "working"}]
        self.pane_text = "ctx 450k/1M"
        guard = self.make_guard()
        self.assertFalse(guard.run_once()["woke"])
        self.pane_text = "ctx 520k/1M"
        guard = self.make_guard()
        result = guard.run_once()
        self.assertTrue(result["woke"])
        self.assertIn("builder-1 52%", result["reason"])

    def test_helm_agent_not_scanned(self):
        self.agents = [{"name": "helm-1", "agent_status": "idle"}]
        self.pane_text = "ctx 900k/1M"
        guard = self.make_guard()
        result = guard.run_once()
        self.assertNotIn("worker ctx 超阈值", result["reason"])
        # worker ctx 扫描不读 helm；ctx 只来自 statusline 文件。

    def test_unreadable_ctx_not_reported(self):
        self.agents = [{"name": "builder-1", "agent_status": "working"}]
        self.pane_text = "没有 ctx 字样"
        guard = self.make_guard()
        result = guard.run_once()
        self.assertNotIn("worker ctx 超阈值", result["reason"])
        self.assertFalse(result["woke"])

    def test_probe_agent_not_scanned(self):
        self.agents = [{"name": "s9-probe", "agent_status": "working"}]
        self.pane_text = "ctx 900k/1M"
        guard = self.make_guard()
        result = guard.run_once()
        self.assertNotIn("worker ctx 超阈值", result["reason"])

    def test_no_injection_into_worker_pane(self):
        """守卫：ctx 告醒只发 helm，绝不向 worker pane 注入（聚焦/审批 pane 同理）。"""
        self.agents = [{"name": "builder-1", "agent_status": "working"}]
        self.pane_text = "ctx 450k/1M"
        guard = self.make_guard()
        guard.prompt_box_state = lambda _target: {
            "verdict": "empty", "reason": "empty_input", "evidence": {}}
        guard.run_once()
        prompts = [name for name, _ in self.prompt_calls]
        self.assertEqual(["helm-1"], prompts, "只允许 helm 被注入")

    def _ctx_alerts(self) -> dict:
        path = self.crew / "guard.ctxalert.json"
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8")).get("alerts") or {}

    def test_firstmate_over_warn_alerted_and_written_to_ctxalert(self):
        """T169：firstmate 纳入扫描，>warn 写独立 kind=firstmate_ctx 并进 reason。"""
        self._write(self.crew / "dispatch-agents.json", json.dumps(
            {"fm-1": {"role": "firstmate", "runtime": "qoder"}}))
        self.agents = [{"name": "fm-1", "agent_status": "idle"}]
        self.pane_text = "ctx 560k/1M"
        guard = self.make_guard()
        guard.prompt_box_state = lambda _target: {
            "verdict": "empty", "reason": "empty_input", "evidence": {}}
        result = guard.run_once()
        self.assertIn("firstmate ctx 超阈值", result["reason"])
        self.assertIn("fm-1 56%", result["reason"])
        entry = self._ctx_alerts()["pane-fm-1"]["firstmate_ctx"]
        self.assertIn("停止接新切片", entry["line"])
        self.assertIn("compact 或交接", entry["line"])
        message = self.prompt_calls[0][1]
        self.assertIn("firstmate ctx 超阈值：fm-1 56%", message)
        self.assertNotIn("/compact", message)

    def test_firstmate_at_handoff_action_is_handoff(self):
        """>= ctxHandoff（默认 0.6）：告警动作是交接/换副舵，不是 worker 重建。"""
        self._write(self.crew / "dispatch-agents.json", json.dumps(
            {"fm-1": {"role": "firstmate", "runtime": "qoder"}}))
        self.agents = [{"name": "fm-1", "agent_status": "idle"}]
        self.pane_text = "ctx 650k/1M"
        guard = self.make_guard()
        result = guard.run_once()
        self.assertIn("fm-1 65%", result["reason"])
        line = self._ctx_alerts()["pane-fm-1"]["firstmate_ctx"]["line"]
        self.assertIn("交接/换副舵", line)
        self.assertNotIn("/compact", line)

    def test_firstmate_thresholds_follow_helm_config(self):
        """A 案：guard 读 helm.ctxWarn/ctxHandoff（0.55/0.55 等值先判 handoff）。"""
        self._write(self.crew / "dispatch-agents.json", json.dumps(
            {"fm-1": {"role": "firstmate", "runtime": "qoder"}}))
        self._write(self.root / ".planning" / "orchestration.json", json.dumps({
            "helm": {"ctxWarn": 0.55, "ctxHandoff": 0.55},
            "guard": {"wakeMode": "interrupt", "wakeDigestMinutes": 0}}))
        self.agents = [{"name": "fm-1", "agent_status": "idle"}]
        self.pane_text = "ctx 500k/1M"
        guard = self.make_guard()
        result = guard.run_once()
        self.assertNotIn("firstmate ctx 超阈值", result["reason"])
        self.pane_text = "ctx 560k/1M"
        result = guard.run_once()
        self.assertIn("fm-1 56%", result["reason"])
        line = self._ctx_alerts()["pane-fm-1"]["firstmate_ctx"]["line"]
        self.assertIn("交接/换副舵", line, "0.55/0.55 等值必须先判 handoff")

    def test_firstmate_ctxalert_cleared_below_threshold(self):
        """P1-B：firstmate 降到 ctxWarn 以下必须清除 firstmate_ctx 告警。"""
        self._write(self.crew / "dispatch-agents.json", json.dumps(
            {"fm-1": {"role": "firstmate", "runtime": "qoder"}}))
        self.agents = [{"name": "fm-1", "agent_status": "idle"}]
        self.pane_text = "ctx 560k/1M"
        guard = self.make_guard()
        guard.run_once()
        self.assertIn("firstmate_ctx", self._ctx_alerts()["pane-fm-1"])
        self.pane_text = "ctx 300k/1M"
        result = guard.run_once()
        self.assertNotIn("firstmate ctx 超阈值", result["reason"])
        self.assertNotIn("firstmate_ctx",
                         self._ctx_alerts().get("pane-fm-1", {}),
                         "低于阈值后 @firstmate_ctx 不得滞留")

    def test_firstmate_read_failure_last_known_over_threshold_alerts(self):
        """P2-4：读取失败且最后已知 ctx 跨预警线 → 不可观测告警留痕。"""
        self._write(self.crew / "dispatch-agents.json", json.dumps(
            {"fm-1": {"role": "firstmate", "runtime": "qoder"}}))
        self.agents = [{"name": "fm-1", "agent_status": "idle"}]
        self.pane_text = "ctx 560k/1M"
        guard = self.make_guard()
        guard.run_once()
        self.pane_text = "无 ctx 字样"
        guard.run_once()
        alerts = self._ctx_alerts().get("pane-fm-1", {})
        self.assertIn("alert", alerts)
        self.assertIn("最后已知 ctx 560k/1M ≥ 55%", alerts["alert"]["line"])

    def test_firstmate_read_failure_last_known_below_threshold_silent(self):
        """P2-4：最后已知 ctx 未跨线且未达连续阈值 → 不告警。"""
        self._write(self.crew / "dispatch-agents.json", json.dumps(
            {"fm-1": {"role": "firstmate", "runtime": "qoder"}}))
        self._write(self.root / ".planning" / "orchestration.json", json.dumps({
            "helm": {"ctxWarn": 0.55, "ctxHandoff": 0.55},
            "guard": {"wakeMode": "interrupt", "wakeDigestMinutes": 0}}))
        self.agents = [{"name": "fm-1", "agent_status": "idle"}]
        self.pane_text = "ctx 500k/1M"
        guard = self.make_guard()
        guard.run_once()
        self.pane_text = "无 ctx 字样"
        result = guard.run_once()
        self.assertNotIn("alert", self._ctx_alerts().get("pane-fm-1", {}))
        self.assertNotIn("ctx 超阈值", result["reason"])

    def test_helm_drifted_name_excluded_by_registry_role(self):
        """发布门修复：helm 名漂移（registry 名≠配置名）按 registry role=helm 排除。

        事故形态（2026-11-14 guard.log 17:19）：guard 记录
        crew-orchestrator-helm，实际工位 crew-orchestrator-helm-10——配置名
        排除失效，helm 42% 被误报「worker ctx 超阈值」。修后以 registry 最新
        role=helm 记录为准，漂移名同样排除。
        """
        self._write(self.crew / "dispatch-agents.json", json.dumps(
            {"crew-orchestrator-helm-10": {"role": "helm", "runtime": "claude"}}))
        self.agents = [{"name": "crew-orchestrator-helm-10",
                        "agent_status": "idle"}]
        self.pane_text = "ctx 420k/1M"
        guard = self.make_guard(helm_name="crew-orchestrator-helm")
        result = guard.run_once()
        self.assertNotIn("worker ctx 超阈值", result["reason"],
                         "helm 漂移名不得触发 worker ctx 告警")
        self.assertNotIn("crew-orchestrator-helm-10 42%", result["reason"])
        self.assertNotIn("/compact", " ".join(
            body for _, body in self.prompt_calls),
            "helm 不适用 40/60 worker 口径（compact 指令不得下发）")

    def test_firstmate_drifted_role_scanned(self):
        """漂移名 + registry role=firstmate 同样纳入扫描（role 判定统一，不看名字）。"""
        self._write(self.crew / "dispatch-agents.json", json.dumps(
            {"fm-drifted-2": {"role": "firstmate", "runtime": "qoder"}}))
        self.agents = [{"name": "fm-drifted-2", "agent_status": "idle"}]
        self.pane_text = "ctx 560k/1M"
        guard = self.make_guard(helm_name="fm-drifted-1")
        result = guard.run_once()
        self.assertIn("firstmate ctx 超阈值", result["reason"])
        self.assertIn("fm-drifted-2 56%", result["reason"])

    def test_unresolved_ctx_logged_and_deduped(self):
        """4c②：ctx 解析不出必须可见（按 agent 去重记日志），恢复后复位。"""
        self.agents = [{"name": "builder-1", "agent_status": "working"}]
        self.pane_text = "没有 ctx 字样"
        guard = self.make_guard()
        guard.run_once()
        self.assertTrue(
            any("worker ctx 解析失败" in line and "builder-1" in line
                for line in self.logs), f"解析失败必须记日志；logs={self.logs}")
        first_count = len([l for l in self.logs if "worker ctx 解析失败" in l])
        guard.run_once()
        second_count = len([l for l in self.logs if "worker ctx 解析失败" in l])
        self.assertEqual(first_count, second_count, "同 agent 跨轮去重不刷屏")
        self.pane_text = "ctx 450k/1M"
        guard.run_once()
        self.pane_text = "没有 ctx 字样"
        guard.run_once()
        third_count = len([l for l in self.logs if "worker ctx 解析失败" in l])
        self.assertEqual(first_count + 1, third_count,
                         "恢复可读后再失败应按新事件重记")

    def test_ctx_alert_not_suppressed_by_heartbeat(self):
        """4c④：纯 ctx 告警不被 pending 心跳间隔压制（全局冷却已限频）。"""
        self._write_plans_with_pending()
        self.agents = [{"name": "builder-1", "agent_status": "working"}]
        self.pane_text = "ctx 450k/1M"
        guard = self.make_guard()
        guard.prompt_box_state = lambda _target: {
            "verdict": "empty", "reason": "empty_input", "evidence": {}}
        self.assertTrue(guard.run_once()["woke"])  # 第一轮 ctx 告警叫醒
        # 推进 11 分钟：跨过全局冷却（10 分钟）但仍在心跳窗口（默认 15 分钟）内
        # ——改前该场景被 pending 心跳压制至 15 分钟，4c④ 后放行。
        self.now[0] += 660
        self.agents = [
            {"name": "builder-1", "agent_status": "working"},
            {"name": "builder-2", "agent_status": "working"}]
        self.pane_text = "ctx 450k/1M"
        result = guard.run_once()
        self.assertTrue(
            result["woke"], "新 ctx 告警不得被 pending 心跳压制")

    def _write_plans_with_pending(self):
        self._write(self.root / ".planning" / "flow-a" / "task_plan.md",
                    "# T\n\n## Phases\n\n### Phase 1: x\n- [ ] 待办\n"
                    "- **Status:** in_progress\n")
        self._write(self.root / ".planning" / "portfolio" / "task_plan.md",
                    "# P\n\n## Backlog\n\n| # | 目标 | P | 依赖 | 阻塞 |\n"
                    "|---|---|---|---|---|\n")

    def test_ctx_thresholds_match_dispatch(self):
        """阈值同值（2026-11-29 起 guard 唤醒不再附 compact 清单，常量只在 dispatch）。"""
        self.assertEqual(dispatch_mod.WORKER_CTX_COMPACT, cg.WORKER_CTX_COMPACT)
        self.assertEqual(dispatch_mod.WORKER_CTX_REBUILD, cg.WORKER_CTX_REBUILD)

    def test_screen_ctx_parser_removed(self):
        """T253：屏幕抓屏 ctx 解析代码/常量已清理，ctx 只走 statusline 文件。"""
        from crew_cli.core import util as crew_util
        for module in (dispatch_mod, cg, crew_util):
            for attr in ("parse_ctx_k", "read_ctx_k", "CTX_RE"):
                self.assertFalse(hasattr(module, attr),
                                 f"{module.__name__} 残留 {attr}")


class CtxGateTextTest(unittest.TestCase):
    """T69④⑤：worker ctx 口径 40/60 + compact 保真清单进剧本/模板（文本断言）。"""

    STACKS = ("qoder", "claude")
    WORKERS = ("builder", "runner", "scout", "planner", "reviewer")
    CHECKLIST_KEYS = ("目标", "当前 Phase", "Next Step", "Decisions", "Deviation",
                      "三时间戳", "待回执", "证据路径", "占用", "验收断言")

    def read(self, rel: str) -> str:
        return template_loader.read_template(rel, SKILL_DIR)

    def test_worker_templates_use_40_60_gate(self):
        """worker 自身条款：>40% compact、≥60% 重建（替换旧 ≥30% 口径）。"""
        for stack in self.STACKS:
            for role in self.WORKERS:
                with self.subTest(stack=stack, role=role):
                    text = self.read(f"templates/agents/_shared/{role}.body.md")
                    self.assertIn("helm.ctxWarn", text,
                                  f"{stack}/{role} 缺 ctxWarn 口径")
                    self.assertIn("helm.ctxHandoff", text)
                    self.assertIn("plan/progress/findings", text)
                    self.assertNotIn("30%", text,
                                     f"{stack}/{role} 仍有旧 30% worker 口径")

    def test_firstmate_helm_dispatch_clauses_updated(self):
        """firstmate/helm 监控 worker 的派前查 ctx 条款 → 40/60 + 保真清单指针。

        T241：保真清单全文收为单一正文（dispatch-preflight.md），角色模板只留指针；
        全文要素由 test_dispatch_preflight_playbook_has_ctx_check 校验。
        """
        targets = [
            "templates/agents/_shared/firstmate.body.md",
            "templates/agents/_shared/firstmate.body.md",
            "templates/agents/_shared/firstmate.body.md",
            "templates/agents/_shared/helm.body.md",
            "templates/agents/_shared/helm.body.md",
        ]
        for rel in targets:
            with self.subTest(rel=rel):
                text = self.read(rel)
                self.assertIn("helm.ctxWarn", text, f"{rel} 缺 ctxWarn 口径")
                self.assertIn("保真清单", text, f"{rel} 缺保真清单指针")
                self.assertIn("dispatch-preflight.md", text,
                              f"{rel} 保真清单指针缺正文位置")

    def test_self_clauses_of_helm_firstmate_unchanged(self):
        """helm 与副舵自身交接阈值均为 `helm.ctxWarn/ctxHandoff`（默认 0.55/0.6）。

        S3：helm 自身兜底口径收敛到 orchestration-core；副舵自身条款在共享 body。
        """
        core = self.read("references/orchestration-core.md")
        self.assertIn("`helm.ctxWarn` 与 `helm.ctxHandoff`", core)
        self.assertIn("到线预警/强制换舵", core)
        for rel, needle in (
            ("templates/agents/_shared/helm.body.md", "helm.ctxWarn"),
            ("templates/agents/_shared/helm.body.md", "helm.ctxWarn"),
            ("templates/agents/_shared/firstmate.body.md", "ctx 达 `helm.ctxWarn` 停新活"),
            ("templates/agents/_shared/firstmate.body.md", "ctx 达 `helm.ctxWarn` 停新活"),
        ):
            with self.subTest(rel=rel):
                text = self.read(rel)
                self.assertIn(needle, text)
                self.assertIn("helm.ctxHandoff", text)

    def test_dispatch_preflight_playbook_has_ctx_check(self):
        """技能层派单前置剧本：派前查目标 ctx 指针 + 保真清单落点。"""
        text = self.read("templates/playbooks/dispatch-preflight.md")
        self.assertIn("ctx", text)
        self.assertIn("compact 保真清单写全 plan/progress/findings", text)
        self.assertIn("references/orchestration-core.md", text)
        self.assertIn("prompt ctx 安全门", text)
        dispatch = self.read("references/orchestration-core.md")
        self.assertIn("helm.ctxWarn", dispatch)
        self.assertIn("helm.ctxHandoff", dispatch)
        checklist = (SKILL_DIR / "crew_cli" / "dispatch" / "base.py").read_text(
            encoding="utf-8")
        self.assertIn("COMPACT_CHECKLIST", checklist)
        for key in self.CHECKLIST_KEYS:
            self.assertIn(key, checklist, f"保真清单缺要素：{key}")

    def test_firstmate_automation_coverage_documented(self):
        """T169：firstmate 自身条款写明 guard 扫描 + dispatch 门 + 交接通道。"""
        for rel in ("templates/agents/_shared/firstmate.body.md",
                    "templates/agents/_shared/firstmate.body.md"):
            with self.subTest(rel=rel):
                text = self.read(rel)
                self.assertIn("guard", text)
                self.assertIn("dispatch", text)
                self.assertIn("--via herdr", text)
        doc = self.read("references/orchestration-core.md")
        self.assertIn("firstmate", doc)
        self.assertIn("helm.ctxWarn", doc)
        playbook = self.read("templates/playbooks/dispatch-preflight.md")
        self.assertIn("firstmate", playbook)

    def test_worker_30pct_legacy_wipes_in_prod_docs(self):
        """B-1（S7 阻断）：worker 侧 ≥30% 旧口径在生产文档清零（防回退）。

        评审实指 5 处残留（herdr-cheatsheet:109、firstmate-dispatch×3、
        autonomous-run:8）；发布后技能文档不得 30/40/60 三口径并存。
        helm/firstmate 自身交接条款（「ctx ≥30% 停止接新活」30% warn/50%
        交接）是合法保留，不在清零范围。
        """
        import re
        legacy = re.compile(r"(?:30|40|50|60)%")
        prod_files = [
            "references/herdr-cheatsheet.md",
            "templates/skills/firstmate-dispatch/SKILL.md",
            "templates/playbooks/autonomous-run.md",
        ]
        for stack in self.STACKS:
            prod_files += [f"templates/agents/_shared/{role}.body.md"
                           for role in self.WORKERS]
        for rel in prod_files:
            with self.subTest(rel=rel):
                text = self.read(rel)
                self.assertIsNone(legacy.search(text),
                                  f"{rel} 仍有 worker 侧 ≥30% 旧口径")

    def test_gate_constants_are_captain_figures(self):
        """参数不得改数（Captain 2026-11-13 口径）。"""
        self.assertEqual(0.40, dispatch_mod.WORKER_CTX_COMPACT)
        self.assertEqual(0.60, dispatch_mod.WORKER_CTX_REBUILD)


if __name__ == "__main__":
    unittest.main()
