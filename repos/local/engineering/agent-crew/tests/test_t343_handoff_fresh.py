#!/usr/bin/env python3
"""T343：交接快照完整新鲜 + 首报后禁全量勘探（最小读取）+ herdr 读取口径。

覆盖：
① 快照从真源现场派生：最新 Next Step、活跃工位/任务/占用、近期待处置回执（含 id/task/
   status/age）与通知；历史噪声只进聚合计数；带 runtime 来源/时间/指纹；预算内。
② 多流快照与异常大字段经分层截断仍 ≤2KB。
③ 旧快照不被盲信：真源漂移 → 非 strict 标 `snapshot-stale:source-drift`；
   `--strict` 自动重生成快照（过期 next_step/running_agents 刷新）。
④ `crew ops handoff status --json` 固定短命令输出运行态摘要，文本 ≤2KB。
⑤ brief 与规则/模板/剧本含禁全读清单、首轮 ≤24KB 与 herdr 口径且 brief 不超字节预算。
⑥ 无 runtime 旧快照兼容读取。
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from crew_cli.guard import handoff as guard_handoff  # noqa: E402
from crew_cli.guard import handoff_model as h  # noqa: E402
from crew_cli.guard import workers as crew_workers  # noqa: E402
from crew_cli.ops import ops_core  # noqa: E402

PROHIBIT_TOKENS = (
    "首报后最小读取", "禁全量勘探", "crew --help", "git show", "重复 cat",
    "herdr agent list", "crew ops handoff status --json", "≤24KB",
    "日常/交接后不读 herdr",
)


def iso_at(value) -> str:
    return value.astimezone().strftime("%Y-%m-%dT%H:%M:%SZ")


def body(name: str, next_step: str = "推进下一条") -> str:
    return (
        f"# {name}\n\n## Phases\n### Phase 1: 阶段\n- [ ] 项\n- **Status:** in_progress\n\n"
        f"## Next Step\n- {next_step}\n\n## Decisions\n- 已定 {name}\n\n"
        f"## 验收断言\n- 断言 {name}\n"
    )


def make_repo(root: Path, flows: dict[str, str]) -> None:
    for name, text in flows.items():
        folder = root / ".planning" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "task_plan.md").write_text(text, encoding="utf-8")


def write_receipt(root: Path, rid: str, *, task: str, status: str, ts: str,
                  sender: str = "w-active") -> None:
    folder = root / ".crew" / "runtime" / "inbox"
    folder.mkdir(parents=True, exist_ok=True)
    data = {"receipt_id": rid, "from": sender, "runtime": "claude", "task": task,
            "status": status, "ts": ts, "to": "helm", "summary": "回执"}
    (folder / f"{rid}.json").write_text(json.dumps(data), encoding="utf-8")


def write_notification(root: Path, nid: str, *, ts: str, status: str = "pending",
                       message: str = "通知正文") -> None:
    folder = root / ".crew" / "runtime" / "inbox"
    folder.mkdir(parents=True, exist_ok=True)
    data = {"kind": "notification", "notification_id": nid, "from": "dispatch",
            "status": status, "ts": ts, "message": message}
    (folder / f"{nid}.json").write_text(json.dumps(data), encoding="utf-8")


def write_runtime(root: Path, *, registry: dict | None = None,
                  occupancy: dict | None = None) -> None:
    crew = root / ".crew" / "runtime"
    crew.mkdir(parents=True, exist_ok=True)
    registry = registry if registry is not None else {
        "w-active": {"role": "builder", "task": "task-a", "pane": "p1"},
        "w-idle": {"role": "runner", "task": "task-idle", "pane": "p2"},
    }
    (crew / "dispatch-agents.json").write_text(
        json.dumps(registry), encoding="utf-8")
    if occupancy is not None:
        (crew / "occupancy.json").write_text(
            json.dumps({"files": occupancy}), encoding="utf-8")


def worker_result(active_task: str = "task-a", active_name: str = "w-active") -> dict:
    return {
        "checked_at": "2026-12-24T01:51:00Z", "agents_ok": True,
        "workers": [
            {"name": active_name, "pane": "p1", "role": "builder",
             "agent_status": "working", "reasons": ["working"], "active": True},
            {"name": "w-idle", "pane": "p2", "role": "runner",
             "agent_status": "idle", "reasons": [], "active": False},
        ],
        "claudeRuns": [], "runs_unknown": False, "active_count": 1,
    }


class SnapshotTruthTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        make_repo(self.root, {"f1": body("F1", "最新 12-24 Next Step")})
        write_runtime(self.root, occupancy={"src/a.py": "w-active"})
        now = h.utc_now()
        self.now = now
        write_receipt(self.root, "rec-new", task="task-a", status="done",
                      ts=iso_at(now - timedelta(minutes=4)))
        write_receipt(self.root, "rec-old", task="old-task", status="blocked",
                      ts="2026-11-09T17:52:00Z", sender="reviewer")
        write_notification(self.root, "notify-new",
                           ts=iso_at(now - timedelta(minutes=1)), message="新通知")
        write_notification(self.root, "notify-old", ts="2026-12-16T19:36:00Z")

    def test_snapshot_includes_fresh_truth_and_counts(self):
        with mock.patch.object(crew_workers, "collect", return_value=worker_result()):
            result = h.write_all(self.root, now=self.now)
        self.assertTrue(result["ok"], result)
        text = (self.root / ".planning/f1/handoff-state.md").read_text(encoding="utf-8")
        self.assertLessEqual(h.text_bytes(text), h.SNAPSHOT_RENDER_MAX)
        fields, _ = h.parse_snapshot(text)
        self.assertIn("最新 12-24 Next Step", fields["next_step"])
        self.assertEqual(len(fields["running_agents"]), 1)
        row = fields["running_agents"][0]
        for token in ("w-active", "builder", "working", "task=task-a",
                      "owner=w-active"):
            self.assertIn(token, row)
        self.assertNotIn("w-idle", text)
        self.assertIn("src/a.py owner=w-active", fields["occupancy"])
        receipts = fields["pending_receipts"]
        self.assertTrue(receipts, "近期未读/阻塞回执应进入快照")
        self.assertEqual(receipts[0]["id"], "rec-new")
        self.assertEqual(receipts[0]["task"], "task-a")
        self.assertEqual(receipts[0]["status"], "done")
        self.assertIsInstance(receipts[0]["age_min"], int)
        self.assertNotIn("rec-old", [r["id"] for r in receipts])
        notes = fields["pending_notifications"]
        self.assertEqual(notes[0]["id"], "notify-new")
        self.assertNotIn("notify-old", [n["id"] for n in notes])
        runtime = fields["runtime"]
        self.assertEqual(runtime["checked_at"], h.iso(self.now))
        self.assertIn("plan", runtime["sources"])
        self.assertEqual(len(runtime["source_digest"]), 16)
        self.assertEqual(runtime["active_workers"], 1)
        self.assertEqual(runtime["actionable_receipts"], 2)
        self.assertGreaterEqual(runtime["older_actionable"], 1)
        self.assertEqual(runtime["pending_notifications"], 2)
        self.assertFalse(runtime["workers_unknown"])
        self.assertEqual(h.validate_snapshot(fields, now=self.now), [])

    def test_multi_flow_many_rows_stay_within_2kb(self):
        make_repo(self.root, {"f1": body("F1", "流一" + "长" * 120),
                              "f2": body("F2", "流二")})
        for index in range(15):
            write_receipt(self.root, f"rec-{index}", task="f1", status="blocked",
                          ts=iso_at(self.now - timedelta(minutes=index)))
            write_notification(self.root, f"notify-{index}",
                               ts=iso_at(self.now - timedelta(minutes=index)),
                               message="通知" * 80)
        result = h.write_all(self.root, now=self.now)
        self.assertTrue(result["ok"], result)
        for flow in ("f1", "f2"):
            path = self.root / f".planning/{flow}/handoff-state.md"
            size = path.stat().st_size
            self.assertLessEqual(size, h.READ_SNAPSHOT_MULTI, f"{flow} {size}B")
            fields, _ = h.parse_snapshot(path.read_text(encoding="utf-8"))
            self.assertIsNotNone(fields)
            self.assertEqual(h.validate_snapshot(fields, now=self.now), [])


class DriftAndRefreshTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        make_repo(self.root, {"f1": body("F1", "旧 Next Step")})
        write_runtime(self.root)
        now = h.utc_now()
        write_receipt(self.root, "rec-1", task="task-a", status="done",
                      ts=iso_at(now - timedelta(minutes=1)))
        self.now = now

    def _mutate_truth(self):
        make_repo(self.root, {"f1": body("F1", "新 Next Step 已刷新")})

    def test_non_strict_marks_source_drift(self):
        with mock.patch.object(crew_workers, "collect", return_value=worker_result()):
            h.write_all(self.root, now=self.now)
            self._mutate_truth()
            later = h.utc_now() + timedelta(seconds=2)
            picked = h.read_pickup(self.root, runtime="claude", now=later)
        self.assertTrue(picked["degraded"]["active"])
        self.assertTrue(any("source-drift" in reason
                            for reason in picked["degraded"]["reasons"]),
                        picked["degraded"]["reasons"])

    def test_strict_regenerates_stale_next_step_and_workers(self):
        with mock.patch.object(crew_workers, "collect", return_value=worker_result()):
            h.write_all(self.root, now=self.now)
            self._mutate_truth()
            later = h.utc_now() + timedelta(seconds=2)
            new_workers = worker_result(active_task="task-b", active_name="w-new")
            write_runtime(self.root, registry={
                "w-new": {"role": "builder", "task": "task-b", "pane": "p1"}})
            with mock.patch.object(crew_workers, "collect", return_value=new_workers):
                picked = h.read_pickup(self.root, runtime="claude", now=later,
                                       strict=True)
        self.assertEqual(picked["refreshed"], ["f1"])
        self.assertIn("新 Next Step 已刷新", picked["next_step"])
        self.assertFalse(picked["degraded"]["active"],
                         picked["degraded"]["reasons"])
        fields, _ = h.parse_snapshot(
            (self.root / ".planning/f1/handoff-state.md").read_text(encoding="utf-8"))
        self.assertIn("新 Next Step 已刷新", fields["next_step"])
        self.assertTrue(any("w-new" in row and "task=task-b" in row
                            for row in fields["running_agents"]))

    def test_legacy_snapshot_without_runtime_is_compatible(self):
        with mock.patch.object(crew_workers, "collect", return_value=worker_result()):
            h.write_all(self.root, now=self.now)
        path = self.root / ".planning/f1/handoff-state.md"
        fields, _ = h.parse_snapshot(path.read_text(encoding="utf-8"))
        fields.pop("runtime", None)
        fields.pop("pending_notifications", None)
        path.write_text(h.render_snapshot(fields), encoding="utf-8")
        with mock.patch.object(crew_workers, "collect", return_value=worker_result()):
            picked = h.read_pickup(self.root, runtime="claude",
                                   now=h.utc_now() + timedelta(seconds=2),
                                   strict=True)
        self.assertEqual(picked["flows"], ["f1"])
        self.assertFalse(any("source-drift" in reason
                             for reason in picked["degraded"]["reasons"]))


class OpsHandoffStatusTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        make_repo(self.root, {"f1": body("F1", "Next Step")})
        write_runtime(self.root)
        now = h.utc_now()
        write_receipt(self.root, "rec-1", task="task-a", status="done",
                      ts=iso_at(now - timedelta(minutes=3)))
        write_notification(self.root, "notify-1",
                           ts=iso_at(now - timedelta(minutes=2)))
        with mock.patch.object(crew_workers, "collect", return_value=worker_result()):
            h.write_all(self.root, now=now)

    def _run(self, argv: list[str]) -> tuple[int, str]:
        out = io.StringIO()
        with mock.patch.object(crew_workers, "collect", return_value=worker_result()):
            with contextlib.redirect_stdout(out):
                rc = ops_core.main(["--root", str(self.root), *argv])
        return rc, out.getvalue()

    def test_status_json_has_runtime_digest(self):
        rc, out = self._run(["handoff", "status", "--json"])
        self.assertEqual(rc, 0, out)
        data = json.loads(out)
        self.assertEqual(data["active_worker_count"], 1)
        self.assertTrue(data["active_workers"])
        self.assertEqual(data["pending_receipts"][0]["id"], "rec-1")
        self.assertEqual(data["pending_notifications"][0]["id"], "notify-1")
        self.assertEqual(data["receipts_counts"]["actionable"], 1)
        self.assertEqual(data["snapshots"][0]["flow"], "f1")
        self.assertTrue(data["snapshots"][0]["valid"])

    def test_status_text_within_2kb(self):
        rc, out = self._run(["handoff", "status"])
        self.assertEqual(rc, 0, out)
        self.assertLessEqual(len(out.encode("utf-8")), 2048)
        self.assertIn("活跃工位", out)
        self.assertIn("handoff status [--json]", ops_core._l0_map())


class BriefAndRulesDisciplineTest(unittest.TestCase):
    def test_guard_brief_contains_prohibitions_within_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            self_root = Path(tmp) / "proj"
            crew_dir = self_root / ".crew"
            crew_dir.mkdir(parents=True)
            captured: list[str] = []

            class Dummy(guard_handoff.HandoffMixin):
                def __init__(self):
                    self.root = self_root
                    self.crew_dir = crew_dir
                    self.helm = "helm-old"

                def dispatch(self, root, args):
                    path = Path(args[args.index("--message-file") + 1])
                    captured.append(path.read_text(encoding="utf-8"))
                    return 0, "", ""

            ctx = {"base": {"old": "helm-old"}, "successor": "helm-new",
                   "ctx_k": 600, "pct": 0.6}
            self.assertIsNone(Dummy()._handoff_send_brief(ctx))
        message = captured[0]
        self.assertLessEqual(len(message.encode("utf-8")), 3072)
        for token in PROHIBIT_TOKENS:
            self.assertIn(token, message, f"brief 缺：{token}")

    def test_start_helm_message_and_docs_expose_discipline(self):
        from crew_cli.admin import start_helm
        self.assertLessEqual(
            len(start_helm.HANDOFF_MESSAGE.encode("utf-8")), 4096)
        for token in PROHIBIT_TOKENS:
            self.assertIn(token, start_helm.HANDOFF_MESSAGE, f"start-helm 缺：{token}")
        core = (REPO_ROOT / "references" / "orchestration-core.md").read_text(
            encoding="utf-8")
        helm_body = (REPO_ROOT / "templates/agents/_shared/helm.body.md").read_text(
            encoding="utf-8")
        pickup = (REPO_ROOT / "templates/playbooks/session-pickup.md").read_text(
            encoding="utf-8")
        for name, text in (("core", core), ("helm", helm_body), ("pickup", pickup)):
            for token in ("禁全量勘探", "crew ops handoff status --json",
                          "≤24KB", "herdr agent list"):
                self.assertIn(token, text, f"{name} 缺：{token}")
        for name, text in (("core", core), ("helm", helm_body)):
            self.assertIn("不需要读 herdr", text, name)


if __name__ == "__main__":
    unittest.main()
