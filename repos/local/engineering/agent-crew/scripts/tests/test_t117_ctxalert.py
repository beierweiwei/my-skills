#!/usr/bin/env python3
"""T117：ctxalert 生命周期与单槽覆盖（guard 侧）。

覆盖工单：
1. 按 pane 键控多条目：helm 预警与 worker 告警并存、互不覆盖。
2. 成功读只清「不可观测」类，不清交接预警；预警在 ctx 降到预警线下才清。
3. pane 消失/过期自动归档，不再把过期文件留给 preflight。
4. 旧单文件（T114）迁移到结构化文件。
5. T119 前置：ctx 文件源先读，未命中再回退抓屏。
"""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from doctor_fixtures import ProjectFixture
from test_crew_guard import GuardTestBase
from test_t92_ctx import DOCTOR_MOD, read_ctxalert
from test_t114_ctxalert import PF

import test_crew_guard as cg

TTL = cg.cg.CTX_ALERT_TTL_SECONDS
GONE = cg.cg.CTX_ALERT_PANE_GONE_SECONDS


def write_ctx_file(crew, filename: str, payload: dict) -> None:
    folder = crew / "ctx"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / filename).write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def write_legacy_alert(crew, *, pane: str, line: str = "旧告警",
                       age: float = 0.0) -> None:
    """P2-3：写 T114 旧单文件（一条），用于迁移一致性用例。"""
    crew.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                          time.gmtime(time.time() - age))
    (crew / "guard.ctxalert").write_text(
        f"generated_at: {stamp}\npane: {pane}\n{line}\n", encoding="utf-8")


class CtxAlertLifecycleTest(GuardTestBase):
    def make_lifecycle_guard(self, **overrides):
        kwargs = dict(
            pane_read=self.fake_pane_read,
            pane_read_visible=lambda _pane, _lines: "",
            pane_read_detection=lambda _pane, _lines: "",
        )
        kwargs.update(overrides)
        return self.make_guard(**kwargs)

    def test_multiple_panes_and_kinds_coexist(self):
        """P2-1：不同 pane、同 pane 的 warn/alert 都并存互不覆盖。"""
        guard = self.make_lifecycle_guard()
        guard._update_ctx_alert("w:p1", kind="warn", line="helm 交接预警")
        guard._update_ctx_alert("w:p1", kind="alert", line="helm 不可观测")
        guard._update_ctx_alert("w:p2", kind="alert", line="worker ctx 告警")
        alerts = read_ctxalert(self.crew)
        self.assertEqual({"w:p1", "w:p2"}, set(alerts))
        self.assertEqual({"warn", "alert"}, set(alerts["w:p1"]))
        self.assertIn("helm 交接预警", alerts["w:p1"]["warn"]["line"])
        self.assertIn("helm 不可观测", alerts["w:p1"]["alert"]["line"])
        self.assertIn("worker ctx 告警", alerts["w:p2"]["alert"]["line"])

    def test_success_clears_only_alert_not_warn(self):
        guard = self.make_lifecycle_guard()
        guard._update_ctx_alert("w:p1", kind="warn", line="helm 交接预警")
        guard._update_ctx_alert("w:p1", kind="alert", line="helm 不可观测")
        guard._update_ctx_alert("w:p2", kind="alert", line="worker ctx 告警")
        guard._record_ctx_success("w:p2", 100.0, threshold=0.4)
        self.assertNotIn("w:p2", read_ctxalert(self.crew))
        # 恢复读到 ≥40%：只清 alert，warn 保留（P2-1 复核场景）
        guard._record_ctx_success("w:p1", 460.0, threshold=0.4)
        alerts = read_ctxalert(self.crew)
        self.assertIn("w:p1", alerts)
        self.assertNotIn("alert", alerts["w:p1"])
        self.assertEqual("warn", alerts["w:p1"]["warn"]["kind"])

    def test_warn_refreshes_above_threshold_and_clears_below(self):
        self.now[0] = 1000.0
        guard = self.make_lifecycle_guard()
        guard._update_ctx_alert("w:p1", kind="warn", line="helm 交接预警")
        self.now[0] = 1200.0
        guard._record_ctx_success("w:p1", 450.0, threshold=0.4)
        entry = read_ctxalert(self.crew, "w:p1", "warn")
        self.assertEqual("warn", entry.get("kind"))
        self.assertAlmostEqual(1200.0, entry.get("generated_epoch"))
        guard._record_ctx_success("w:p1", 100.0, threshold=0.4)
        self.assertFalse(read_ctxalert(self.crew))

    def test_expired_alert_is_archived_not_left_for_preflight(self):
        self.now[0] = 1000.0
        guard = self.make_lifecycle_guard()
        guard._update_ctx_alert("w:p1", kind="alert", line="worker ctx 告警")
        self.now[0] = 1000.0 + TTL + 1
        guard._prune_ctx_alerts({"w:p1"})
        self.assertFalse(read_ctxalert(self.crew))
        archive = (self.crew / cg.cg.CTX_ALERT_ARCHIVE_FILE).read_text(
            encoding="utf-8")
        self.assertIn("worker ctx 告警", archive)
        self.assertIn("过期", archive)

    def test_gone_pane_alert_is_archived(self):
        self.now[0] = 1000.0
        guard = self.make_lifecycle_guard()
        guard._update_ctx_alert("w:p2", kind="alert", line="worker ctx 告警")
        self.now[0] = 1000.0 + GONE + 1
        guard._prune_ctx_alerts(set())
        self.assertFalse(read_ctxalert(self.crew))
        archive = (self.crew / cg.cg.CTX_ALERT_ARCHIVE_FILE).read_text(
            encoding="utf-8")
        self.assertIn("pane 消失", archive)

    def test_legacy_single_file_is_migrated_and_readable(self):
        self.now[0] = time.time()
        self.crew.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now[0]))
        (self.crew / cg.cg.CTX_ALERT_FILE).write_text(
            f"generated_at: {stamp}\npane: w:p1\n"
            "guard ctx 告警：w:p1 不可观测（连续 3 轮）\n", encoding="utf-8")
        guard = self.make_lifecycle_guard()
        self.assertIn("w:p1", guard._read_ctx_alerts())
        guard._prune_ctx_alerts({"w:p1"})
        self.assertFalse((self.crew / cg.cg.CTX_ALERT_FILE).exists())
        migrated = read_ctxalert(self.crew, "w:p1", "alert")
        self.assertEqual("alert", migrated.get("kind"))
        self.assertIn("不可观测", migrated.get("line", ""))


class LegacyMigrationTest(GuardTestBase):
    """P2-3：v2 与旧单文件迁移一致性（只补缺失、不覆盖、删前不丢）。"""

    def write_v2(self, entries: dict) -> None:
        self.crew.mkdir(parents=True, exist_ok=True)
        (self.crew / "guard.ctxalert.json").write_text(
            json.dumps({"version": 2, "alerts": entries}, ensure_ascii=False),
            encoding="utf-8")

    def test_legacy_fills_missing_pane_kind_without_overwriting_v2(self):
        self.now[0] = time.time()
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now[0]))
        self.write_v2({
            "p1": {"alert": {"pane": "p1", "kind": "alert",
                             "line": "v2 新文案", "generated_at": stamp}},
            "p2": {"alert": {"pane": "p2", "kind": "alert",
                             "line": "p2 告警", "generated_at": stamp}},
        })
        write_legacy_alert(self.crew, pane="p1", line="guard 交接预警：旧")
        guard = self.make_guard()
        alerts = guard._read_ctx_alerts()
        self.assertEqual("v2 新文案", alerts["p1"]["alert"]["line"])
        self.assertEqual("warn", alerts["p1"]["warn"]["kind"])
        self.assertIn("p2", alerts)

    def test_legacy_other_pane_is_kept_after_prune(self):
        self.now[0] = time.time()
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now[0]))
        self.write_v2({
            "p1": {"alert": {"pane": "p1", "kind": "alert",
                             "line": "p1 告警", "generated_at": stamp}},
            "p2": {"alert": {"pane": "p2", "kind": "alert",
                             "line": "p2 告警", "generated_at": stamp}},
        })
        write_legacy_alert(self.crew, pane="p3", line="p3 告警")
        guard = self.make_guard()
        guard._prune_ctx_alerts({"p1", "p2", "p3"})
        alerts = read_ctxalert(self.crew)
        self.assertEqual({"p1", "p2", "p3"}, set(alerts))
        self.assertIn("p3 告警", alerts["p3"]["alert"]["line"])
        self.assertFalse((self.crew / "guard.ctxalert").exists())

    def test_legacy_expired_is_archived_before_delete(self):
        self.now[0] = time.time()
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now[0]))
        self.write_v2({
            "p1": {"alert": {"pane": "p1", "kind": "alert",
                             "line": "p1 告警", "generated_at": stamp}},
        })
        write_legacy_alert(self.crew, pane="p3", line="p3 旧告警", age=7200 + 1)
        guard = self.make_guard()
        guard._prune_ctx_alerts({"p1", "p3"})
        alerts = read_ctxalert(self.crew)
        self.assertIn("p1", alerts)
        self.assertNotIn("p3", alerts)
        archive = (self.crew / cg.cg.CTX_ALERT_ARCHIVE_FILE).read_text(
            encoding="utf-8")
        self.assertIn("p3 旧告警", archive)
        self.assertFalse((self.crew / "guard.ctxalert").exists())


class CtxFileSourceTest(GuardTestBase):
    """T119：guard 读 statusline ctx 文件优先、抓屏兜底。"""

    def make_file_guard(self, **overrides):
        kwargs = dict(
            pane_read=lambda pane, lines: (
                self.pane_reads.append((pane, lines)) or "ctx 200k/1M"),
            pane_read_visible=lambda _pane, _lines: "",
            pane_read_detection=lambda _pane, _lines: "",
        )
        kwargs.update(overrides)
        return self.make_guard(**kwargs)

    def test_file_hit_skips_pane_read(self):
        self.now[0] = time.time()
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now[0]))
        write_ctx_file(self.crew, "s1.json", {
            "session_id": "s1", "pane": "w:p1", "cwd": "/tmp/repo",
            "current_usage": {"input_tokens": 100},
            "context_window_size": 1000000, "used_percentage": 30, "ts": ts,
        })
        guard = self.make_file_guard()
        ctx_k, reason = guard._read_ctx_retry("w:p1")
        self.assertEqual(300.0, ctx_k)
        self.assertEqual("", reason)
        self.assertEqual([], self.pane_reads)

    def test_cwd_fallback_when_pane_missing(self):
        self.now[0] = time.time()
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now[0]))
        write_ctx_file(self.crew, "s1.json", {
            "session_id": "s1", "pane": "", "cwd": "/work/tree-a",
            "current_usage": {"input_tokens": 100},
            "context_window_size": 1000000, "used_percentage": 45, "ts": ts,
        })
        guard = self.make_file_guard()
        ctx_k, _reason = guard._read_ctx_retry("w:p9", cwd="/work/tree-a/")
        self.assertEqual(450.0, ctx_k)
        self.assertEqual([], self.pane_reads)

    def test_stale_target_and_other_session_same_cwd_falls_back(self):
        """P1-1 回归：目标快照过期时，不得把同 cwd 其它会话当目标读数。"""
        self.now[0] = time.time()
        old_ts = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now[0] - 3600))
        fresh_ts = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now[0]))
        write_ctx_file(self.crew, "helm.json", {
            "session_id": "helm-s", "pane": "w:p1", "cwd": "/work/tree-a",
            "context_window_size": 1000000, "used_percentage": 46,
            "ts": old_ts})
        write_ctx_file(self.crew, "other.json", {
            "session_id": "other-s", "pane": "w:p2", "cwd": "/work/tree-a",
            "context_window_size": 1000000, "used_percentage": 12,
            "ts": fresh_ts})
        guard = self.make_file_guard()
        ctx_k, _reason = guard._read_ctx_retry(
            "w:p1", cwd="/work/tree-a", session="helm-s")
        self.assertEqual(200.0, ctx_k, "必须回退抓屏，不得读成其它会话 12%")
        self.assertTrue(self.pane_reads)
        self.assertTrue(any("ctx 文件源不可用" in line for line in self.logs))

    def test_session_match_wins_even_when_pane_differs(self):
        self.now[0] = time.time()
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now[0]))
        write_ctx_file(self.crew, "helm.json", {
            "session_id": "helm-s", "pane": "w:p9", "cwd": "/work/tree-a",
            "context_window_size": 1000000, "used_percentage": 46, "ts": ts})
        guard = self.make_file_guard()
        ctx_k, _reason = guard._read_ctx_retry(
            "w:p1", cwd="/work/tree-a", session="helm-s")
        self.assertEqual(460.0, ctx_k)
        self.assertEqual([], self.pane_reads)

    def test_ambiguous_empty_pane_cwd_candidates_fall_back(self):
        self.now[0] = time.time()
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now[0]))
        for name, pct in (("a.json", 20), ("b.json", 30)):
            write_ctx_file(self.crew, name, {
                "session_id": name, "pane": "", "cwd": "/work/tree-a",
                "context_window_size": 1000000, "used_percentage": pct,
                "ts": ts})
        guard = self.make_file_guard()
        ctx_k, _reason = guard._read_ctx_retry("w:p1", cwd="/work/tree-a")
        self.assertEqual(200.0, ctx_k)
        self.assertTrue(self.pane_reads)

    def test_same_pane_old_session_falls_back_to_pane_read(self):
        """P1-2：同 pane 的旧会话快照（会话重启前）不得采用。"""
        self.now[0] = time.time()
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now[0]))
        write_ctx_file(self.crew, "old.json", {
            "session_id": "old-s", "pane": "w:p1", "cwd": "/work/tree-a",
            "context_window_size": 1000000, "used_percentage": 60, "ts": ts})
        guard = self.make_file_guard()
        ctx_k, _reason = guard._read_ctx_retry(
            "w:p1", cwd="/work/tree-a", session="new-s")
        self.assertEqual(200.0, ctx_k, "必须回退抓屏，不得读旧会话 60%")
        self.assertTrue(self.pane_reads)

    def test_handoff_does_not_fire_on_old_session_snapshot(self):
        self.write_fixture()
        self.now[0] = time.time()
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now[0]))
        write_ctx_file(self.crew, "old.json", {
            "session_id": "old-s", "pane": "w:p1", "cwd": str(self.root),
            "context_window_size": 1000000, "used_percentage": 60, "ts": ts})
        self.agents = [{
            "name": "helm-1", "agent_status": "idle", "pane_id": "w:p1",
            "agent_session": {"value": "new-s"}}]
        guard = self.make_file_guard()
        self.assertEqual("none", guard._check_handoff(self.agents)["action"],
                         "旧会话 60% 不得触发交接；抓屏 200k 应无动作")

    def test_stale_or_broken_file_falls_back_to_pane_read(self):
        self.now[0] = time.time()
        old_ts = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now[0] - 3600))
        write_ctx_file(self.crew, "old.json", {
            "session_id": "old", "pane": "w:p1",
            "used_percentage": 30, "ts": old_ts,
        })
        (self.crew / "ctx" / "bad.json").write_text("{not json", encoding="utf-8")
        guard = self.make_file_guard()
        ctx_k, _reason = guard._read_ctx_retry("w:p1")
        self.assertEqual(200.0, ctx_k)
        self.assertTrue(self.pane_reads)
        self.assertTrue(any("ctx 文件源不可用" in line for line in self.logs))


class CtxAlertPreflightTest(unittest.TestCase):
    """T117：preflight 看到多 pane 告警；过期条目不破 --strict。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.crew = Path(self._tmp.name)
        self.now = time.time()

    def write_json(self, entries: dict) -> None:
        (self.crew / "guard.ctxalert.json").write_text(
            json.dumps({"version": 2, "alerts": entries}, ensure_ascii=False),
            encoding="utf-8")

    def test_multi_pane_and_kind_fresh_entries_visible(self):
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now))
        self.write_json({
            "w:p1": {
                "warn": {"pane": "w:p1", "kind": "warn",
                         "line": "helm 交接预警", "generated_at": stamp},
                "alert": {"pane": "w:p1", "kind": "alert",
                          "line": "helm 不可观测", "generated_at": stamp},
            },
            "w:p2": {"alert": {"pane": "w:p2", "kind": "alert",
                               "line": "worker ctx 告警",
                               "generated_at": stamp}},
        })
        check = PF.check_ctxalert(self.crew)
        self.assertTrue(check["available"])
        self.assertTrue(check["ok"])
        self.assertIn("新鲜 3 条", check["value"])
        self.assertIn("w:p1/warn", check["value"])
        self.assertIn("w:p1/alert", check["value"])
        self.assertIn("w:p2/alert", check["value"])
        self.assertIn("helm 交接预警", check["detail"])
        self.assertIn("worker ctx 告警", check["detail"])

    def test_expired_entries_do_not_break_strict(self):
        old = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                            time.gmtime(self.now - 3 * 3600))
        self.write_json({
            "w:p1": {"alert": {"pane": "w:p1", "kind": "alert",
                               "line": "旧告警", "generated_at": old}},
        })
        check = PF.check_ctxalert(self.crew)
        self.assertTrue(check["ok"], "过期告警不得让 preflight --strict 失败")
        self.assertIn("过期 1 条", check["value"])
        self.assertIn("旧告警", check["detail"])

    def test_preflight_legacy_does_not_overwrite_v2_same_kind(self):
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now))
        self.write_json({
            "p1": {"alert": {"pane": "p1", "kind": "alert",
                             "line": "v2 新文案", "generated_at": stamp}}})
        write_legacy_alert(self.crew, pane="p1", line="旧文案")
        check = PF.check_ctxalert(self.crew)
        self.assertIn("v2 新文案", check["detail"])
        self.assertNotIn("旧文案", check["detail"])

    def test_preflight_legacy_merges_missing_pane_and_kind(self):
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now))
        self.write_json({
            "p1": {"alert": {"pane": "p1", "kind": "alert",
                             "line": "p1 告警", "generated_at": stamp}},
            "p2": {"alert": {"pane": "p2", "kind": "alert",
                             "line": "p2 告警", "generated_at": stamp}}})
        write_legacy_alert(self.crew, pane="p3", line="p3 告警")
        check = PF.check_ctxalert(self.crew)
        self.assertIn("新鲜 3 条", check["value"])
        self.assertIn("p3/alert", check["value"])
        self.assertIn("p3 告警", check["detail"])

    def test_legacy_single_file_still_visible(self):
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now))
        (self.crew / "guard.ctxalert").write_text(
            f"generated_at: {stamp}\npane: w:p1\nguard ctx 告警：旧格式\n",
            encoding="utf-8")
        check = PF.check_ctxalert(self.crew)
        self.assertTrue(check["ok"])
        self.assertIn("w:p1", check["value"])
        self.assertIn("旧格式", check["detail"])


class DoctorCtxFileTest(unittest.TestCase):
    """T119：doctor 读 statusline 文件优先、过期/损坏回退抓屏。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fx = ProjectFixture(Path(self._tmp.name))
        self.fx.config["helm"] = {"agentName": "helm-x"}
        self.fx.write_config()
        self.doctor = DOCTOR_MOD.Doctor(self.fx.root, "release", False, None)
        self.crew = Path(self.fx.root) / ".crew" / "runtime"

    def write_ctx(self, *, pane: str = "p1", age: float = 0.0,
                  pct: float = 45.0, session: str = "sess",
                  filename: str = "sess.json") -> None:
        folder = self.crew / "ctx"
        folder.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - age))
        (folder / filename).write_text(json.dumps({
            "session_id": session, "pane": pane, "cwd": str(self.fx.root),
            "context_window_size": 1000000, "used_percentage": pct, "ts": stamp,
        }), encoding="utf-8")

    def run_check(self, pane_text: str, cwd: str = "", session: str = ""):
        agent = {"name": "helm-x", "pane_id": "p1"}
        if cwd:
            agent["cwd"] = cwd
        if session:
            agent["agent_session"] = {"value": session}
        agents = mock.patch.object(
            DOCTOR_MOD.herdr_cli, "agents", return_value=[agent])
        pane_read = mock.patch.object(
            DOCTOR_MOD.herdr_cli, "pane_read", return_value=pane_text)
        visible = mock.patch.object(
            DOCTOR_MOD.herdr_cli, "pane_read_visible", return_value="")
        detection = mock.patch.object(
            DOCTOR_MOD.herdr_cli, "pane_read_detection", return_value="")
        sleep = mock.patch.object(DOCTOR_MOD.time, "sleep", return_value=None)
        with agents, pane_read as read, visible, detection, sleep:
            return self.doctor.check_ctx_helm(), read

    def test_file_source_used_before_pane_read(self):
        self.write_ctx(pane="p1", pct=45)
        result, read = self.run_check("ctx 900k/1M")
        self.assertEqual("pass", result.status)
        self.assertIn("45%", result.detail)
        self.assertIn("statusline", result.detail)
        self.assertEqual(0, read.call_count)

    def test_expired_file_falls_back_to_pane_read(self):
        self.write_ctx(pane="p1", age=3600, pct=45)
        result, read = self.run_check("ctx 450k/1M")
        self.assertEqual("pass", result.status)
        self.assertIn("45%", result.detail)
        self.assertGreater(read.call_count, 0)

    def test_broken_file_falls_back_and_does_not_crash(self):
        folder = self.crew / "ctx"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "bad.json").write_text("{oops", encoding="utf-8")
        result, read = self.run_check("ctx 450k/1M")
        self.assertEqual("pass", result.status)
        self.assertGreater(read.call_count, 0)

    def test_stale_target_does_not_use_other_session(self):
        """P1-1 回归：doctor 不得把同 cwd 其它会话的 12% 当总舵读数。"""
        self.write_ctx(pane="p1", age=3600, pct=46,
                       session="helm-s", filename="helm.json")
        self.write_ctx(pane="p2", age=0, pct=12,
                       session="other-s", filename="other.json")
        result, read = self.run_check(
            "ctx 460k/1M", cwd=str(self.fx.root), session="helm-s")
        self.assertEqual("pass", result.status)
        self.assertIn("46%", result.detail)
        self.assertNotIn("12%", result.detail)
        self.assertGreater(read.call_count, 0)

    def test_same_pane_old_session_falls_back(self):
        """P1-2 回归：同 pane 旧会话 60% 不得覆盖当前会话抓屏值。"""
        self.write_ctx(pane="p1", age=0, pct=60,
                       session="old-s", filename="old.json")
        result, read = self.run_check("ctx 50k/1M", session="new-s")
        self.assertEqual("pass", result.status)
        self.assertIn("5%", result.detail)
        self.assertNotIn("60%", result.detail)
        self.assertGreater(read.call_count, 0)


if __name__ == "__main__":
    unittest.main()
