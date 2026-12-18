#!/usr/bin/env python3
"""CTX-HANDOFF S1：handoff-state 快照 + 首报预算 + degraded + ctx 门限。

行为断言（s1-order + S0 评审 P2）：
① 快照字段/单项上限/总字节：`.planning/<flow>/handoff-state.md` ≤5KB（渲染），
   必填齐全，timestamps 三项 ISO；多流索引 `.planning/portfolio/handoff-state.md` ≤4KB。
② 单流不读 portfolio，预算 8.5KB（快照 5 + 回执 3 + ctx 0.5）；多流读 portfolio，
   预算 9.5KB，blocked/captain 优先占 2 个快照名额，其余 blocked 留 deferred-read。
③ 首报读取 ≤2 命令（degraded ≤3）；`handoff_read_bytes` 等于实际读入字节；
   指定回执前 3、每条 ≤1KB。
④ degraded 固定 `<crew-dir>/handoff-degraded.json`（ISO、flock+原子写）；连续 2 次
   仍无效 fail-closed；快照恢复清零并删文件。
⑤ `helm.ctxGate*` 默认键齐全；S1 50k/30k 超线只告警不阻断。
⑥ guard 交接前生成快照、首报时记 degraded（源码接线断言）。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402
import template_loader

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

from crew_cli.guard import handoff_model as h  # noqa: E402

SPEC = _support.spec_from_file_location(
    "crew_config_s1", SCRIPTS / "crew_config.py")
crew_config = importlib.util.module_from_spec(SPEC)
sys.modules["crew_config_s1"] = crew_config
SPEC.loader.exec_module(crew_config)


def body(name: str, status: str = "in_progress", *, next_step: str | None = None,
         extra: str = "") -> str:
    return (
        f"# {name}\n\n"
        f"## Phases\n### Phase 1: 阶段\n- [x] 完成项\n- **Status:** {status}\n\n"
        f"## Next Step\n- {next_step or f'推进 {name}'}\n\n"
        f"## Decisions\n- 已定 {name}\n\n"
        f"## 验收断言\n- 断言 {name}\n" + extra
    )


def make_repo(root: Path, flows: dict[str, str]) -> None:
    for name, text in flows.items():
        directory = root / ".planning" / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "task_plan.md").write_text(text, encoding="utf-8")


def receipt(root: Path, rid: str, *, task: str = "f1", status: str = "done",
            ts: str = "2026-12-11T00:00:00Z", required: bool = False,
            summary: str = "回执") -> None:
    folder = root / ".crew" / "runtime" / "inbox"
    folder.mkdir(parents=True, exist_ok=True)
    data = {"receipt_id": rid, "from": "worker", "runtime": "claude",
            "task": task, "status": status, "summary": summary, "ts": ts}
    if required:
        data["required"] = True
    (folder / f"{rid}.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8")


def handoff_event(root: Path, value: str, sep: str = "=") -> None:
    folder = root / ".crew" / "runtime"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "guard.handoff").write_text(
        f"phase=done\nfirstReportAt{sep}{value}\n", encoding="utf-8")


class SnapshotWriteTest(unittest.TestCase):
    def test_single_flow_fields_and_render_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"f1": body("F1")})
            result = h.write_all(root)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["flows"], [".planning/f1/handoff-state.md"])
            self.assertEqual(result["portfolio"], "")
            path = root / ".planning/f1/handoff-state.md"
            text = path.read_text(encoding="utf-8")
            self.assertLessEqual(h.text_bytes(text), h.SNAPSHOT_RENDER_MAX)
            fields, body_text = h.parse_snapshot(text)
            self.assertIsNotNone(fields)
            for name in h.REQUIRED_FIELDS:
                self.assertIn(name, fields)
            self.assertNotIn("## Next Step", body_text)
            self.assertIn("推进 F1", fields["next_step"])
            self.assertEqual(len(fields["timestamps"]), 3)
            self.assertEqual(h.validate_snapshot(fields), [])

    def test_single_flow_does_not_read_portfolio(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"f1": body("F1")})
            h.write_all(root)
            # 人为放一个 portfolio 索引，单流读取仍不得读它。
            index = root / ".planning/portfolio/handoff-state.md"
            index.parent.mkdir(parents=True)
            index.write_text("| flow | goal |\n|---|---|\n| noise | x |\n",
                             encoding="utf-8")
            picked = h.read_pickup(root, runtime="claude", ctx=22000)
            self.assertFalse(picked["portfolio_read"])
            self.assertFalse(picked["budget"]["multi"])
            self.assertLessEqual(picked["handoff_read_bytes"],
                                 h.READ_SINGLE_TOTAL)
            self.assertEqual(picked["commands"], 2)
            self.assertEqual(picked["flows"], ["f1"])

    def test_multi_flow_priority_and_deferred(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {
                "b1": body("B1", "blocked"),
                "b2": body("B2", "blocked"),
                "b3": body("B3", "blocked"),
                "normal": body("N"),
            })
            h.write_all(root)
            index = root / ".planning/portfolio/handoff-state.md"
            self.assertTrue(index.is_file())
            self.assertLessEqual(h.text_bytes(index.read_text(encoding="utf-8")),
                                 h.PORTFOLIO_MAX_BYTES)
            picked = h.read_pickup(root, runtime="qoder", ctx=50000)
            self.assertTrue(picked["portfolio_read"])
            self.assertTrue(picked["budget"]["multi"])
            self.assertEqual(len(picked["flows"]), 2)
            self.assertEqual(set(picked["flows"]), {"b1", "b2"})
            self.assertEqual(len(picked["deferred_read"]), 1)
            self.assertIn("b3", picked["deferred_read"][0])
            self.assertLessEqual(
                h.text_bytes(picked["deferred_read"][0]), h.DEGRADED_POINTER_MAX)
            self.assertLessEqual(picked["handoff_read_bytes"], h.READ_MULTI_TOTAL)

    def test_multi_flow_snapshots_rendered_within_2kb(self):
        heavy = body("F1", extra=(
            "## 证据入口\n" + "\n".join(f"- 证据{i} " + "e" * 200
                                          for i in range(8)) + "\n"
            "## 验收断言\n" + "\n".join(f"- 断言{i} " + "a" * 200
                                          for i in range(5)) + "\n"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"f1": heavy, "f2": body("F2")})
            result = h.write_all(root)
            self.assertTrue(result["ok"], result)
            for flow in ("f1", "f2"):
                size = (root / f".planning/{flow}/handoff-state.md").stat().st_size
                self.assertLessEqual(size, h.READ_SNAPSHOT_MULTI,
                                     f"{flow} 多流快照应 ≤2KB")
            picked = h.read_pickup(root, runtime="claude")
            self.assertFalse(picked["degraded"]["active"],
                             picked["degraded"]["reasons"])
            self.assertEqual(set(picked["flows"]), {"f1", "f2"})

    def test_truncated_snapshot_only_marks_over_read_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"f1": body("F1"), "f2": body("F2")})
            h.write_all(root)
            path = root / ".planning/f1/handoff-state.md"
            text = path.read_text(encoding="utf-8")
            pad = 3533 - h.text_bytes(text)
            path.write_text(text + "\n<!-- " + "x" * max(1, pad - 10) + " -->\n",
                            encoding="utf-8")
            picked = h.read_pickup(root, runtime="claude")
            reasons = picked["degraded"]["reasons"]
            self.assertTrue(any("f1:snapshot-over-read-cap" in r for r in reasons))
            self.assertFalse(any("f1:snapshot-missing" in r for r in reasons))
            self.assertTrue(picked["degraded"]["active"])

    def test_portfolio_truncation_is_not_degraded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"f1": body("F1"), "f2": body("F2")})
            h.write_all(root)
            index = root / ".planning/portfolio/handoff-state.md"
            text = index.read_text(encoding="utf-8")
            pad = 3995 - h.text_bytes(text)
            index.write_text(text + "# " + "p" * max(1, pad - 4) + "\n",
                             encoding="utf-8")
            self.assertGreater(h.text_bytes(index.read_text(encoding="utf-8")),
                               h.READ_PORTFOLIO)
            picked = h.read_pickup(root, runtime="claude")
            self.assertTrue(picked["portfolio_read"])
            self.assertFalse(picked["degraded"]["active"],
                             picked["degraded"]["reasons"])
            self.assertFalse(any("portfolio-truncated" in r
                                 for r in picked["degraded"]["reasons"]))

    def test_receipts_scoped_per_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"f1": body("F1"), "f2": body("F2")})
            receipt(root, "r1", task="f1")
            receipt(root, "r2", task="f2")
            h.write_all(root)
            f1, _ = h.parse_snapshot(
                (root / ".planning/f1/handoff-state.md").read_text(encoding="utf-8"))
            f2, _ = h.parse_snapshot(
                (root / ".planning/f2/handoff-state.md").read_text(encoding="utf-8"))
            self.assertEqual([row["id"] for row in f1["pending_receipts"]], ["r1"])
            self.assertEqual([row["id"] for row in f2["pending_receipts"]], ["r2"])

    def test_write_only_keeps_multi_flow_portfolio(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"f1": body("F1"), "f2": body("F2")})
            h.write_all(root)
            index = root / ".planning/portfolio/handoff-state.md"
            self.assertTrue(index.is_file())
            result = h.write_all(root, only=["f1"])
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["portfolio"],
                             ".planning/portfolio/handoff-state.md")
            self.assertTrue(index.is_file())
            self.assertIn("f2", index.read_text(encoding="utf-8"))

    def test_snapshot_over_render_cap_rejected(self):
        fields = {
            "flow": "f", "goal": "x" * 200, "phase": "p",
            "next_step": "n" * 300,
            "decisions": ["d" * 300] * 8,
            "deviation": ["v" * 300] * 5,
            "pending_receipts": [{"id": f"r{i}", "status": "done",
                                  "required": False, "ts": "2026-12-11T00:00:00Z"}
                                 for i in range(10)],
            "evidence": ["e" * 300] * 8,
            "occupancy": ["o" * 300] * 8,
            "acceptance": ["a" * 300] * 5,
            "running_agents": ["r" * 300] * 10,
            "risks": ["k" * 300] * 5,
            "history": "h" * 200, "process_index": "i" * 200,
            "timestamps": {"last_business_at": "2026-12-11T00:00:00Z",
                           "snapshot_at": "2026-12-11T00:00:00Z",
                           "next_check_at": "2026-12-11T00:15:00Z"},
        }
        with self.assertRaises(h.HandoffStateError):
            h.render_snapshot(fields)


class ReadBudgetTest(unittest.TestCase):
    def test_receipts_top3_and_actual_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"f1": body("F1")})
            for index in range(5):
                receipt(root, f"r{index}", status="done",
                        ts=f"2026-12-11T00:0{index}:00Z")
            h.write_all(root)
            path = root / ".planning/f1/handoff-state.md"
            snapshot_bytes = path.stat().st_size
            picked = h.read_pickup(root, runtime="claude", ctx=22000)
            self.assertEqual(len(picked["pending_receipts"]), 3)
            self.assertEqual(picked["budget"]["snapshots"], snapshot_bytes)
            self.assertEqual(
                picked["handoff_read_bytes"],
                snapshot_bytes + picked["budget"]["receipts"])
            self.assertLessEqual(picked["budget"]["receipts"],
                                 h.READ_RECEIPTS_TOTAL)

    def test_pickup_text_capped_with_suffix(self):
        summary = {
            "handoff_read_bytes": 12345,
            "first_report": "无",
            "flows": ["f" + "长" * 100],
            "next_step": "下一步" * 100,
            "pending_receipts": ["r" * 100],
            "degraded": {"active": True, "fail_closed": True, "block": True,
                         "reasons": ["原因" * 200]},
            "ctx_gate": {"state": "warn"},
        }
        text = h.render_pickup_text(summary)
        self.assertLessEqual(h.text_bytes(text), 1024)
        self.assertIn("首报输出截断", text)

    def test_degraded_whitelist_then_fail_closed(self):
        """按「接班次数」计数：read 只观测，guard 每次接手首报 +1。

        夹具用「有活跃流但缺快照」保持 degraded 语义；无活跃流属 clean（T282）。
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"f1": body("F1")})  # 不 write_all → f1 缺快照
            first = h.read_pickup(root, runtime="claude", ctx=22000, strict=True)
            self.assertTrue(first["degraded"]["active"])
            self.assertIn("snapshot-missing:f1", first["degraded"]["reasons"])
            self.assertEqual(first["commands"], 3)
            self.assertLessEqual(first["handoff_read_bytes"], h.DEGRADED_TOTAL)
            self.assertFalse(first["degraded"]["fail_closed"])
            self.assertFalse(first["degraded"]["block"])
            handoff_event(root, "2026-12-11T00:00:00Z")
            h.record_degraded_for_current_state(root)  # 第 1 次接班
            second = h.read_pickup(root, runtime="claude", ctx=22000, strict=True)
            self.assertFalse(second["degraded"]["fail_closed"])
            self.assertFalse(second["degraded"]["block"])
            # 同一接班内重复 read 不计数，仍不 fail-closed。
            h.read_pickup(root, runtime="claude", ctx=22000, strict=True)
            third = h.read_pickup(root, runtime="claude", ctx=22000, strict=True)
            self.assertFalse(third["degraded"]["fail_closed"])
            handoff_event(root, "2026-12-11T00:10:00Z")
            h.record_degraded_for_current_state(root)  # 第 2 次接班
            fourth = h.read_pickup(root, runtime="claude", ctx=22000, strict=True)
            self.assertTrue(fourth["degraded"]["fail_closed"])
            self.assertTrue(fourth["degraded"]["block"])
            path = root / ".crew" / "runtime" / "handoff-degraded.json"
            row = json.loads(path.read_text(encoding="utf-8"))["f1"]
            self.assertEqual(row["count"], 2)
            self.assertIsNotNone(h.parse_iso(row["first_at"]))
            self.assertIsNotNone(h.parse_iso(row["last_at"]))

    def test_strict_off_default_only_observes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"f1": body("F1")})  # 有活跃流缺快照 → degraded
            handoff_event(root, "2026-12-11T00:00:00Z")
            h.record_degraded_for_current_state(root)
            handoff_event(root, "2026-12-11T00:10:00Z")
            h.record_degraded_for_current_state(root)
            picked = h.read_pickup(root, runtime="claude")
            self.assertTrue(picked["degraded"]["fail_closed"])
            self.assertFalse(picked["degraded"]["block"])

    def test_multi_flow_missing_snapshot_is_degraded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"f1": body("F1"), "f2": body("F2")})
            h.write_all(root)
            (root / ".planning/f2/handoff-state.md").unlink()
            picked = h.read_pickup(root, runtime="claude", ctx=22000)
            self.assertTrue(picked["degraded"]["active"])
            self.assertTrue(any("snapshot-missing:f2" in reason
                                for reason in picked["degraded"]["reasons"]))

    def test_multi_flow_non_first_missing_fail_closed(self):
        """f1 正常、f2 缺快照：连续 2 次接班必须 block，不能被首个流掩盖。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"f1": body("F1"), "f2": body("F2")})
            h.write_all(root)
            (root / ".planning/f2/handoff-state.md").unlink()
            handoff_event(root, "2026-12-11T00:00:00Z")
            h.record_degraded_for_current_state(root)  # 第 1 次接班
            first = h.read_pickup(root, runtime="claude", strict=True)
            self.assertTrue(first["degraded"]["active"])
            self.assertIn("f2", first["degraded"]["rows"])
            self.assertEqual(first["degraded"]["rows"]["f2"]["count"], 1)
            self.assertFalse(first["degraded"]["fail_closed"])
            handoff_event(root, "2026-12-11T00:10:00Z")
            h.record_degraded_for_current_state(root)  # 第 2 次接班
            second = h.read_pickup(root, runtime="claude", strict=True)
            self.assertEqual(second["degraded"]["rows"]["f2"]["count"], 2)
            self.assertTrue(second["degraded"]["fail_closed"])
            self.assertTrue(second["degraded"]["block"])

    def test_degraded_event_key_is_idempotent(self):
        """真实 guard.handoff（key=value）：同一 firstReportAt 两次 → count=1。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"f1": body("F1")})  # 活跃流缺快照 → 有 degraded 行
            handoff_event(root, "2026-12-11T00:00:00Z")
            h.record_degraded_for_current_state(root)
            h.record_degraded_for_current_state(root)
            path = root / ".crew" / "runtime" / "handoff-degraded.json"
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))
                             ["f1"]["count"], 1)
            handoff_event(root, "2026-12-11T00:10:00Z")
            h.record_degraded_for_current_state(root)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))
                             ["f1"]["count"], 2)

    def test_guard_report_event_colon_compatible(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"f1": body("F1")})
            handoff_event(root, "2026-12-11T00:00:00Z", sep=":")
            h.record_degraded_for_current_state(root)
            h.record_degraded_for_current_state(root)
            row = json.loads((root / ".crew" / "runtime" / "handoff-degraded.json")
                             .read_text(encoding="utf-8"))["f1"]
            self.assertEqual(row["count"], 1)

    def test_event_falls_back_to_agent_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"f1": body("F1")})
            log = root / ".crew" / "runtime" / "agent-log.jsonl"
            log.parent.mkdir(parents=True)
            log.write_text(json.dumps({
                "action": "handoff-first-report",
                "firstReportAt": "2026-12-11T00:00:00Z"}) + "\n",
                encoding="utf-8")
            h.record_degraded_for_current_state(root)
            h.record_degraded_for_current_state(root)
            path = root / ".crew" / "runtime" / "handoff-degraded.json"
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))
                             ["f1"]["count"], 1)
            with log.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({
                    "action": "handoff-first-report",
                    "firstReportAt": "2026-12-11T00:10:00Z"}) + "\n")
            h.record_degraded_for_current_state(root)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))
                             ["f1"]["count"], 2)

    def test_event_missing_is_not_counted_per_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"f1": body("F1")})
            h.record_degraded_for_current_state(root)
            h.record_degraded_for_current_state(root)
            row = json.loads((root / ".crew" / "runtime" / "handoff-degraded.json")
                             .read_text(encoding="utf-8"))["f1"]
            self.assertEqual(row["count"], 1)
            self.assertEqual(row["event"], "event-missing")

    def test_valid_snapshot_clears_degraded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"f1": body("F1")})  # 先缺快照 → 有 degraded 行
            h.record_degraded_for_current_state(root)
            path = root / ".crew" / "runtime" / "handoff-degraded.json"
            self.assertTrue(path.is_file())
            h.write_all(root)
            h.record_degraded_for_current_state(root)
            self.assertFalse(path.exists())

    def test_no_active_flows_read_is_clean(self):
        """无活跃流＝无待交接状态（T282）：strict 下也不 degraded/fail-closed。
        历史 helm 哨兵行残留不得再污染读侧结论。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".planning").mkdir()
            crew_dir = root / ".crew" / "runtime"
            crew_dir.mkdir(parents=True)
            (crew_dir / "handoff-degraded.json").write_text(json.dumps({
                "helm": {"count": 2, "first_at": "2026-12-11T00:00:00Z",
                         "last_at": "2026-12-11T00:10:00Z"}}), encoding="utf-8")
            picked = h.read_pickup(root, runtime="claude", ctx=22000, strict=True)
            self.assertEqual(picked["first_report"], "无")
            self.assertFalse(picked["degraded"]["active"])
            self.assertFalse(picked["degraded"]["fail_closed"])
            self.assertFalse(picked["degraded"]["block"])
            self.assertEqual(picked["degraded"]["reasons"], [])
            self.assertFalse(any("snapshot-missing" in reason
                                 for reason in picked["degraded"]["reasons"]))
            self.assertEqual(picked["commands"], 2)

    def test_no_active_flows_write_is_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".planning").mkdir()
            result = h.write_all(root)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["flows"], [])

    def test_no_active_flows_clears_stale_helm_row(self):
        """guard 首报记账：无活跃流不写 degraded，并清掉历史 helm 哨兵行。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".planning").mkdir()
            crew_dir = root / ".crew" / "runtime"
            crew_dir.mkdir(parents=True)
            path = crew_dir / "handoff-degraded.json"
            path.write_text(json.dumps({
                "helm": {"count": 1, "first_at": "2026-12-11T00:00:00Z",
                         "last_at": "2026-12-11T00:00:00Z"}}), encoding="utf-8")
            result = h.record_degraded_for_current_state(root)
            self.assertEqual(result, {"flows": [], "rows": {}})
            self.assertFalse(path.exists())
            picked = h.read_pickup(root, runtime="claude", strict=True)
            self.assertFalse(picked["degraded"]["active"])
            self.assertFalse(picked["degraded"]["block"])

    def test_stale_snapshot_is_degraded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"f1": body("F1")})
            h.write_all(root)
            path = root / ".planning/f1/handoff-state.md"
            fields, _body = h.parse_snapshot(path.read_text(encoding="utf-8"))
            fields["timestamps"]["snapshot_at"] = "2026-12-10T00:00:00Z"
            fields["timestamps"]["last_business_at"] = "2026-12-11T00:00:00Z"
            path.write_text(h.render_snapshot(fields), encoding="utf-8")
            picked = h.read_pickup(root, runtime="claude", now=h.utc_now())
            self.assertTrue(picked["degraded"]["active"])
            self.assertTrue(any("snapshot-stale" in reason
                                for reason in picked["degraded"]["reasons"]))


class CtxGateTest(unittest.TestCase):
    def test_config_keys_and_defaults(self):
        helm = crew_config.DEFAULT_CONFIG["helm"]
        for key in ("ctxGate", "ctxGateClaude", "ctxGateQoder",
                    "ctxGateQoderInterim", "ctxGateMaxCommands",
                    "ctxGateMaxReadBytes", "ctxGateMaxReadBytesSingle"):
            self.assertIn(key, helm)
        self.assertEqual(helm["ctxGateClaude"], 30000)
        self.assertEqual(helm["ctxGateQoder"], 40000)
        self.assertEqual(helm["ctxGateQoderInterim"], 55000)
        self.assertEqual(helm["ctxGateMaxReadBytes"], 9728)
        self.assertEqual(helm["ctxGateMaxReadBytesSingle"], 8704)

    def test_s1_overshoot_warns_without_block(self):
        qoder = h.evaluate_ctx_gate({}, "qoder", 60000)
        self.assertEqual(qoder["state"], "warn")
        self.assertFalse(qoder["block"])
        self.assertEqual(qoder["staged"], "S3")
        claude = h.evaluate_ctx_gate({}, "claude", 31000)
        self.assertEqual(claude["state"], "warn")
        self.assertFalse(claude["block"])
        self.assertEqual(claude["staged"], "S2a")
        self.assertEqual(h.evaluate_ctx_gate({}, "qoder", 50000)["state"], "ok")
        off = h.evaluate_ctx_gate({"helm": {"ctxGate": "off"}}, "claude", 99000)
        self.assertEqual(off["state"], "off")
        self.assertFalse(off["block"])


class GuardWiringTest(unittest.TestCase):
    def test_guard_generates_snapshot_and_records_degraded(self):
        source = "\n".join(
            p.read_text(encoding="utf-8")
            for p in sorted((REPO_ROOT / "crew_cli" / "guard").glob("*.py")))
        self.assertIn("handoff_model as crew_handoff", source)
        self.assertIn("crew_handoff.write_all(self.root)", source)
        self.assertIn("crew_handoff.record_degraded_for_current_state(self.root)",
                      source)

    def test_runtime_helm_history_condition(self):
        for rel in ("templates/agents/_shared/helm.body.md",
                    "templates/agents/_shared/helm.body.md",
                    "templates/agents/_shared/helm.body.md"):
            text = template_loader.read_template(rel, REPO_ROOT)
            self.assertIn("仅当快照缺 history 时同批 1 次", text)


if __name__ == "__main__":
    unittest.main()
