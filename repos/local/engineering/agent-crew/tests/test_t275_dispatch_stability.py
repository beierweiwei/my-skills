#!/usr/bin/env python3
"""T275 dispatch 三项稳定性修复（FB-157/158/159）。

覆盖：
- A/FB-157：`prompt --compact` 投递后有界等待 statusline ctx 刷新（延迟刷新
  → 明确结果；超时 → rc 仍 0 + 清晰提示；等待上限可配；既有 --compact 豁免
  语义不变）；
- B/FB-158：`--runtime` 与配置 backend 不一致时不下发另一 backend 的 model
  （空 model 走通道默认，modelSource 说明清楚；同 backend 不变；显式 explicit
  覆盖最高优先；start claude 不传 DeepSeek-Flash）；
- C/FB-159：`start --message-file` 首单命中幂等 skip 时 fail-loud（rc≠0 +
  恢复提示，不创建工位）；`--replay` 合规重投留痕；正常首单不回归。
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

_TESTS_DIR = Path(__file__).resolve().parent
_SCRIPTS = _TESTS_DIR.parent
sys.path.insert(0, str(_SCRIPTS))
_SPEC = _support.spec_from_file_location("dispatch_t275", _SCRIPTS / "dispatch.py")
dm = importlib.util.module_from_spec(_SPEC)
sys.modules["dispatch_t275"] = dm
_SPEC.loader.exec_module(dm)

from crew_cli.dispatch import dedupe as dd  # noqa: E402


def _write_ctx(crew: Path, pane: str, pct: float, ts: float | None = None) -> Path:
    folder = crew / "ctx"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromtimestamp(
        time.time() if ts is None else ts, tz=timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    path = folder / f"{pane.replace(':', '_')}.json"
    path.write_text(json.dumps({
        "session_id": f"s-{pane}", "pane": pane,
        "used_percentage": pct, "ts": stamp}), encoding="utf-8")
    return path


class CompactRefreshTest(unittest.TestCase):
    """A：compact 投递后有界等待 statusline 刷新。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        registry = dm.registry_path(self.root)
        registry.parent.mkdir(parents=True, exist_ok=True)
        registry.write_text(json.dumps({
            "t275-builder": {"role": "builder", "runtime": "claude"},
        }), encoding="utf-8")
        self.crew = dm.crew_dir(self.root)
        self.calls: list[list[str]] = []
        self._ctx_pct = 45.0
        _write_ctx(self.crew, "wX:p1", self._ctx_pct)
        self._env = mock.patch.dict(
            os.environ, {"CREW_COMPACT_REFRESH_TIMEOUT": "2"})
        self._env.start()
        self.addCleanup(self._env.stop)

    def _fake_herdr(self, argv: list[str], **_kwargs) -> str:
        self.calls.append(list(argv))
        if argv[:3] == ["herdr", "agent", "list"]:
            return json.dumps({"result": {"agents": [
                {"name": "t275-builder", "pane_id": "wX:p1"}]}})
        if argv[:3] == ["herdr", "pane", "list"]:
            return json.dumps({"result": {"panes": [
                {"pane_id": "wX:p1", "focused": False}]}})
        if argv[:3] == ["herdr", "pane", "process-info"]:
            return json.dumps({"result": {"approvals": []}})
        if argv[:3] == ["herdr", "agent", "prompt"]:
            return "{}"
        return "{}"

    def _prompt(self, *extra: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(dm, "run_herdr", side_effect=self._fake_herdr):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = dm.main(
                    ["--root", str(self.root), "prompt", "--agent",
                     "t275-builder", "--compact", *extra])
        return code, out.getvalue(), err.getvalue()

    def _prompts(self) -> list[list[str]]:
        return [call for call in self.calls
                if call[:3] == ["herdr", "agent", "prompt"]]

    def _logs(self) -> list[dict]:
        path = self.crew / "agent-log.jsonl"
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_delayed_statusline_refresh_waits_and_reports(self):
        def refresh_later() -> None:
            _write_ctx(self.crew, "wX:p1", 6.0)

        timer = threading.Timer(0.15, refresh_later)
        timer.start()
        self.addCleanup(timer.cancel)
        code, out, err = self._prompt("--json")
        self.assertEqual(0, code, err)
        self.assertEqual([["herdr", "agent", "prompt", "t275-builder", "/compact"]],
                         self._prompts())
        payload = json.loads(out)
        refresh = payload["compactRefresh"]
        self.assertEqual("refreshed", refresh["status"])
        self.assertAlmostEqual(0.45, refresh["before"])
        self.assertAlmostEqual(0.06, refresh["after"])
        self.assertGreaterEqual(refresh["waitedSeconds"], 0.1)
        row = self._logs()[-1]
        self.assertEqual("ok", row["result"])
        self.assertEqual(1, row["compact"])
        self.assertEqual("refreshed", row["compactRefresh"])
        self.assertAlmostEqual(0.06, row["compactCtxAfter"])

    def test_delayed_refresh_human_output_states_new_ctx(self):
        timer = threading.Timer(
            0.15, lambda: _write_ctx(self.crew, "wX:p1", 6.0))
        timer.start()
        self.addCleanup(timer.cancel)
        code, out, err = self._prompt()
        self.assertEqual(0, code, err)
        self.assertIn("compact 已投递", out)
        self.assertIn("状态行已刷新", out)
        self.assertIn("45% → 6%", out)

    def test_timeout_warns_clearly_and_keeps_rc0(self):
        self._env.stop()
        with mock.patch.dict(
                os.environ, {"CREW_COMPACT_REFRESH_TIMEOUT": "0.2"}):
            code, out, err = self._prompt("--json")
        self.assertEqual(0, code, err)
        self.assertEqual([["herdr", "agent", "prompt", "t275-builder", "/compact"]],
                         self._prompts())
        refresh = json.loads(out)["compactRefresh"]
        self.assertEqual("timeout", refresh["status"])
        self.assertAlmostEqual(0.45, refresh["after"])
        self.assertIn("未刷新", refresh["next"])
        self.assertIn("--compact", refresh["next"])
        self.assertIn("请勿立即重试普通派单", err)
        row = self._logs()[-1]
        self.assertEqual("ok", row["result"])
        self.assertEqual("timeout", row["compactRefresh"])

    def test_timeout_zero_skips_wait(self):
        self._env.stop()
        with mock.patch.dict(
                os.environ, {"CREW_COMPACT_REFRESH_TIMEOUT": "0"}):
            code, out, err = self._prompt("--json")
        self.assertEqual(0, code, err)
        self.assertEqual([["herdr", "agent", "prompt", "t275-builder", "/compact"]],
                         self._prompts())
        refresh = json.loads(out)["compactRefresh"]
        self.assertEqual("skipped", refresh["status"])

    def test_compact_exemption_keeps_60_reject(self):
        _write_ctx(self.crew, "wX:p1", 61.0)
        code, _out, err = self._prompt()
        self.assertEqual(1, code)
        self.assertIn("≥60%", err)
        self.assertEqual([], self._prompts(), "≥60% 不豁免 compact")
        self.assertNotIn("compactRefresh", self._logs()[-1])


class ResolveModelRuntimeTest(unittest.TestCase):
    """B：显式 runtime 与配置 backend 不一致时不下发另一 backend 的模型。"""

    def setUp(self):
        self.cfg = {
            "agents": {
                "default": {"backend": "qoder", "model": "DeepSeek-Flash"},
                "roles": {"builder": {"backend": "qoder",
                                      "model": "DeepSeek-Flash"}},
            },
        }

    def test_mismatch_skips_other_backend_model(self):
        model, source = dm.resolve_model_from_config(
            self.cfg, "builder", runtime="claude")
        self.assertEqual("", model)
        self.assertIn("backend-mismatch", source)
        self.assertIn("roles.builder:qoder!=claude", source)
        self.assertIn("default:qoder!=claude", source)

    def test_same_backend_unchanged(self):
        self.assertEqual(("DeepSeek-Flash", "roles.builder"),
                         dm.resolve_model_from_config(
                             self.cfg, "builder", runtime="qoder"))
        self.assertEqual(("DeepSeek-Flash", "roles.builder"),
                         dm.resolve_model_from_config(self.cfg, "builder"))

    def test_default_fallback_only_when_backend_matches(self):
        cfg = {
            "agents": {
                "default": {"backend": "claude", "model": "claude-sonnet"},
                "roles": {"builder": {"backend": "qoder",
                                      "model": "DeepSeek-Flash"}},
            },
        }
        self.assertEqual(
            ("claude-sonnet", "default(skip roles.builder:qoder!=claude)"),
            dm.resolve_model_from_config(cfg, "builder", runtime="claude"))

    def test_explicit_model_highest_priority(self):
        model, source = dm.resolve_model_from_config(
            self.cfg, "builder", runtime="claude", explicit="manual-model")
        self.assertEqual(("manual-model", "explicit"), (model, source))

    def test_start_claude_does_not_pass_qoder_model(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "repo"
        root.mkdir()
        captured: dict = {}
        registry_saved: dict = {}
        rows: list[dict] = []

        def fake_deliver(outcome_, name, pane, run_dir, permission_mode, model):
            captured["model"] = model
            captured["name"] = name
            return {"delivery": "single-role",
                    "composedPath": ".crew/agents/builder.md",
                    "agentFile": ".crew/agents/builder.md"}

        outcome = dm.ComposeOutcome(
            report={"composedSha256": "sha", "baseSource": "t",
                    "baseSha256": "b", "overlayPath": "o",
                    "overlaySha256": "os", "runtimeResolvedFrom": "flag"},
            root=root, role_id="builder", runtime="claude",
            skill_root=root / "skill", capabilities=["read"], gates=[])
        args = argparse.Namespace(
            role="builder", runtime="claude", pane="wX:p1", name="proj-builder",
            instance=None, permission_mode=None, model="", json=True,
            task=None, task_kind="feature", force=False, allow_helm_tab=False,
            message_file=None, require_receipt=False, no_require_receipt=False,
            with_read_budget=False, no_read_budget=False, kind=None,
            dedupe_key=None, force_cross_repo=False, allow_multi_target=False,
            reason="", replay=False, supersedes="", files=None)
        patches = {
            "load_config": mock.Mock(return_value={
                "skillVersion": "2.2.115", "agents": self.cfg["agents"]}),
            "config_preflight_errors": mock.Mock(return_value=[]),
            "_start_capacity_guard": mock.Mock(return_value=({}, None)),
            "_start_task_class_guard": mock.Mock(return_value=None),
            "_start_station_reuse_warn": mock.Mock(return_value=None),
            "build_compose": mock.Mock(return_value=outcome),
            "ensure_role_enabled": mock.Mock(return_value=[]),
            "_start_resolve_target": mock.Mock(
                return_value=("", "", "proj-builder")),
            "_repo_guard_start": mock.Mock(return_value=None),
            "_start_helm_tab_gate": mock.Mock(return_value=None),
            "_start_sync_role_for_station": mock.Mock(
                return_value={"status": "not-needed"}),
            "deliver_claude": mock.Mock(side_effect=fake_deliver),
            "herdr_agent_names": mock.Mock(return_value=[]),
            "herdr_agents": mock.Mock(return_value=[]),
            "crew_dir": mock.Mock(return_value=Path(tmp.name) / "crew"),
            "load_registry": mock.Mock(return_value={}),
            "save_registry": mock.Mock(
                side_effect=lambda root_, registry: registry_saved.update(registry)),
            "append_log": mock.Mock(
                side_effect=lambda root_, row: rows.append(row)),
            "_helm_tab_after": mock.Mock(return_value=None),
            "_start_verify_cwd": mock.Mock(return_value=None),
        }
        out = io.StringIO()
        with mock.patch.multiple(dm, **patches), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()):
            code = dm.cmd_start(args, root)
        self.assertEqual(0, code)
        self.assertEqual("", captured["model"],
                         "claude 不得收到 qoder 配置的 DeepSeek-Flash")
        self.assertEqual("", registry_saved["proj-builder"]["model"])
        self.assertIn("backend-mismatch",
                      registry_saved["proj-builder"]["modelSource"])
        self.assertEqual("", rows[-1]["model"])
        payload = json.loads(out.getvalue())
        self.assertEqual("", payload["model"])
        self.assertIn("backend-mismatch", payload["modelSource"])


class StartFirstMessageSkipTest(unittest.TestCase):
    """C：start 首单命中幂等 skip fail-loud + --replay 重投留痕。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "repo"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.msg = Path(self._tmp.name) / "ticket.md"
        self.msg.write_text("T275 首单正文\n", encoding="utf-8")

    def _args(self, *, replay: bool = False) -> argparse.Namespace:
        return argparse.Namespace(
            role="builder", runtime="claude", pane="wX:p1",
            name="t275-worker", instance=None, permission_mode=None, model="",
            json=True, task="T275", task_kind="bugfix", force=False,
            allow_helm_tab=False, message_file=str(self.msg),
            require_receipt=False, no_require_receipt=False,
            with_read_budget=False, no_read_budget=False, kind=None,
            dedupe_key=None, force_cross_repo=False, allow_multi_target=False,
            reason="", replay=replay, supersedes="", files=None)

    def _make_outcome(self) -> object:
        return dm.ComposeOutcome(
            report={"composedSha256": "sha", "baseSource": "t",
                    "baseSha256": "b", "overlayPath": "o",
                    "overlaySha256": "os", "runtimeResolvedFrom": "flag"},
            root=self.root, role_id="builder", runtime="claude",
            skill_root=self.root / "skill", capabilities=["read"], gates=[])

    def _patches(self, outcome, rows, calls):
        def fake_deliver(*_args, **_kwargs):
            calls.append("deliver")
            return {"delivery": "composed-agent",
                    "composedPath": ".crew/agents/builder.md"}

        def fake_first(*_args, **_kwargs):
            calls.append("first")
            return "herdr"

        return {
            "load_config": mock.Mock(return_value={
                "skillVersion": "2.2.115", "projectId": "proj",
                "agents": {"default": {"backend": "claude", "model": ""},
                           "roles": {"builder": {"backend": "claude",
                                                 "model": ""}}}}),
            "config_preflight_errors": mock.Mock(return_value=[]),
            "_start_capacity_guard": mock.Mock(return_value=({}, None)),
            "_start_task_class_guard": mock.Mock(return_value=None),
            "_start_station_reuse_warn": mock.Mock(return_value=None),
            "build_compose": mock.Mock(return_value=outcome),
            "ensure_role_enabled": mock.Mock(return_value=[]),
            "_start_resolve_target": mock.Mock(
                return_value=("", "", "t275-worker")),
            "_repo_guard_start": mock.Mock(return_value=None),
            "_start_helm_tab_gate": mock.Mock(return_value=None),
            "_start_sync_role_for_station": mock.Mock(
                return_value={"status": "not-needed"}),
            "deliver_claude": mock.Mock(side_effect=fake_deliver),
            "herdr_agent_names": mock.Mock(return_value=[]),
            "herdr_agents": mock.Mock(return_value=[]),
            "_start_save_registry": mock.Mock(return_value=None),
            "_start_handle_first_message": mock.Mock(side_effect=fake_first),
            "_helm_tab_after": mock.Mock(return_value=None),
            "_start_log_row": mock.Mock(return_value={}),
            "_start_verify_cwd": mock.Mock(return_value=None),
            "_start_print_result": mock.Mock(return_value=None),
            "append_log": mock.Mock(
                side_effect=lambda _root, row: rows.append(row)),
        }

    def _reserve_intent(self) -> dict:
        msg_text = "T275 首单正文\n"
        decision = dd.precheck_and_reserve(
            dm.crew_dir(self.root),
            project="proj", sender=dm.sender_agent_name(),
            target="t275-worker", kind="task", task="T275",
            dedupe_key="T275", message=msg_text,
            message_digest=dm.message_digest(msg_text),
            config={"requireDedupeKey": True}, root=self.root)
        self.assertEqual("ok", decision.action, decision.message)
        return decision

    def _run(self, args, outcome, rows, calls):
        patches = self._patches(outcome, rows, calls)
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.multiple(dm, **patches), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            result = dm.cmd_start(args, self.root)
        return result, out.getvalue(), err.getvalue(), patches

    def test_skip_fails_loud_without_starting_station(self):
        outcome = self._make_outcome()
        rows: list[dict] = []
        calls: list[str] = []
        patches = self._patches(outcome, rows, calls)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.multiple(dm, **patches), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            self._reserve_intent()
            with self.assertRaises(dm.DispatchError) as ctx:
                dm.cmd_start(self._args(), self.root)
        self.assertEqual(2, ctx.exception.code)
        text = str(ctx.exception)
        self.assertIn("未启动工位", text)
        self.assertIn("--replay", text)
        self.assertIn("同一正文已投递", text)
        self.assertEqual([], calls, "skip 不得启动/注入新工位")
        self.assertNotIn("start", [row.get("action") for row in rows])
        self.assertTrue(any(row.get("result") == "dispatch-skip"
                            for row in rows), rows)

    def test_replay_rerun_starts_and_traces_attempts(self):
        outcome = self._make_outcome()
        rows: list[dict] = []
        calls: list[str] = []
        patches = self._patches(outcome, rows, calls)
        with mock.patch.multiple(dm, **patches), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            decision = self._reserve_intent()
            code = dm.cmd_start(self._args(replay=True), self.root)
        self.assertEqual(0, code)
        self.assertIn("deliver", calls)
        self.assertIn("first", calls)
        ledger = self.dm_ledger()
        intents = [row for row in ledger
                   if row.get("dispatch_id") == decision.dispatch_id
                   and row.get("status") == "intent"]
        self.assertGreaterEqual(len(intents), 2)
        self.assertEqual(1, intents[-1].get("attempts"),
                         "replay 重投应在台账留 attempts 痕迹")

    def dm_ledger(self) -> list[dict]:
        path = dm.crew_dir(self.root) / dd.LEDGER_NAME
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_normal_first_message_still_starts(self):
        outcome = self._make_outcome()
        rows: list[dict] = []
        calls: list[str] = []
        code, _out, _err, _patches = self._run(
            self._args(), outcome, rows, calls)
        self.assertEqual(0, code)
        self.assertIn("deliver", calls)
        self.assertIn("first", calls)
        self.assertNotIn("dispatch-skip", [row.get("result") for row in rows])


if __name__ == "__main__":
    unittest.main(verbosity=2)
