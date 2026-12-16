#!/usr/bin/env python3
"""2.2.34 工单 10：回执即报告（done 不注入）+ 可拉取视图。

行为断言：
① 回执字段扩 `decisions_needed[]` / `phase`：可写、可读；缺失不报错，
   旧回执（无新字段）仍可写/读/列；
② `status=done` + 默认 auto：只落 inbox + Herdr 通知（delivery=notification），
   不注入 pane；显式 `--via herdr` 仍注入（旧行为开关）；
③ `status=blocked|captain`：维持注入；
④ `plan-status --reports`：每流一行（流/阶段/状态/结果摘要/待决策数），
   inbox + plan 派生，受 120 行/24KB 预算；只读零写入；
⑤ `plan-status --decisions`：全量列待 Captain 项（复用「待 Captain」节），
   不只 3 条；只读零写入。
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS = TESTS_DIR.parent


def _load(name: str, path: Path):
    spec = _support.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cm = _load("crew_msg_2234_t10", SCRIPTS / "crew-msg.py")
ps = _load("plan_status_2234_t10", SCRIPTS / "plan-status.py")

TARGET = "proj-helm-1"


class FakeHerdr:
    """同项目 herdr 目标：agent list / pane list / agent prompt / notification。"""

    def __init__(self, repo: Path, focused: bool = False) -> None:
        self.repo = repo
        self.focused = focused
        self.calls: list[list[str]] = []

    def __call__(self, argv, **_kwargs):
        self.calls.append(list(argv))
        if argv[:3] == ["herdr", "agent", "list"]:
            return mock.Mock(returncode=0, stderr="", stdout=json.dumps(
                {"result": {"agents": [{"name": TARGET, "pane_id": "wQ:p1",
                                        "cwd": str(self.repo)}]}}))
        if argv[:2] == ["git", "-C"]:
            return mock.Mock(returncode=0, stdout=".git\n", stderr="")
        if argv[:3] == ["herdr", "pane", "list"]:
            return mock.Mock(returncode=0, stderr="", stdout=json.dumps(
                {"result": {"panes": [{"pane_id": "wQ:p1", "focused": self.focused}]}}))
        if argv[:3] == ["herdr", "notification", "show"]:
            return mock.Mock(returncode=0, stderr="", stdout="")
        return mock.Mock(returncode=0, stderr="", stdout="")

    def prompt_calls(self) -> list[list[str]]:
        return [call for call in self.calls
                if call[:3] == ["herdr", "agent", "prompt"]]


def make_crew(tmp: Path) -> Path:
    repo = tmp / "repo"
    crew = repo / ".crew" / "runtime"
    crew.mkdir(parents=True, exist_ok=True)
    return crew


def raw_receipt(**overrides) -> dict:
    fields = dict(
        from_="builder-10", runtime="claude", task="flow-a/10",
        status="done", summary="切片完成", commit="deadbeef",
        changed_files=[], evidence=["unit"], work_slot="builder·10",
        findings=[], missing=["fixture gap"], receipt_id="r-10-1", ts="2026-11-28T00:00:00Z",
    )
    fields.update(overrides)
    return cm.build_receipt(**fields)


class ReceiptFieldsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.crew = make_crew(Path(self._tmp.name))

    def test_decisions_needed_and_phase_roundtrip(self):
        receipt = raw_receipt(
            decisions_needed=["选 A 还是 B", "是否扩范围"], phase="Phase C")
        self.assertEqual(["选 A 还是 B", "是否扩范围"], receipt["decisions_needed"])
        self.assertEqual("Phase C", receipt["phase"])
        result = cm.write_receipt(self.crew, receipt, push=False)
        data = json.loads(Path(result["path"]).read_text(encoding="utf-8"))
        self.assertEqual(["选 A 还是 B", "是否扩范围"], data["decisions_needed"])
        self.assertEqual("Phase C", data["phase"])

    def test_fields_optional_and_old_receipt_compatible(self):
        receipt = raw_receipt()
        self.assertNotIn("decisions_needed", receipt)
        self.assertNotIn("phase", receipt)
        # 旧回执（手写/历史文件，无新字段）写入与校验均不报错
        legacy = dict(receipt)
        result = cm.write_receipt(self.crew, legacy, push=False)
        self.assertFalse(result["duplicate"])
        self.assertEqual(legacy, cm.read_receipt(self.crew, "r-10-1"))
        self.assertEqual(["r-10-1"], [r["receipt_id"] for r in cm.list_receipts(self.crew)])

    def test_bad_decisions_needed_rejected_without_writing(self):
        with self.assertRaises(cm.CrewMsgError):
            raw_receipt(decisions_needed="not-a-list")
        self.assertFalse((self.crew / "inbox" / "r-10-1.json").exists())

    def test_format_message_carries_new_fields(self):
        text = cm.format_message(raw_receipt(
            decisions_needed=["拍板甲"], phase="Phase C"))
        self.assertIn("phase: Phase C", text)
        self.assertIn("decisions_needed: 拍板甲", text)

    def test_cli_write_records_new_fields(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cm.main([
                "write", "--crew-dir", str(self.crew), "--json",
                "--from", "builder-10", "--runtime", "claude",
                "--task", "flow-a/10", "--status", "done",
                "--summary", "切片完成", "--receipt-id", "r-cli-10",
                "--evidence", "cmd:test",
                "--phase", "Phase C",
                "--decisions-needed", "拍板甲", "--decisions-needed", "拍板乙",
            ])
        self.assertEqual(0, code)
        data = cm.read_receipt(self.crew, "r-cli-10")
        self.assertEqual(["拍板甲", "拍板乙"], data["decisions_needed"])
        self.assertEqual("Phase C", data["phase"])


class DoneDeliveryTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name) / "repo"
        self.crew = make_crew(Path(self._tmp.name))
        self.notify_calls: list[tuple] = []

    def _write(self, fake: FakeHerdr, *, status: str, via: str = "auto",
               receipt_id: str = "r-d-1"):
        receipt = raw_receipt(status=status, receipt_id=receipt_id)
        with mock.patch.object(cm.subprocess, "run", side_effect=fake), \
                mock.patch.object(
                    cm, "notify",
                    side_effect=lambda *a, **k: (
                        self.notify_calls.append(a), True)[1]):
            return cm.write_receipt(
                self.crew, receipt, to=TARGET, target_runtime="auto", via=via)

    def test_done_defaults_to_notification_without_injection(self):
        fake = FakeHerdr(self.repo)
        result = self._write(fake, status="done")
        push = result["push"]
        self.assertEqual("notification", push["delivery"])
        self.assertTrue(push["ok"])
        self.assertIn("status=done", push["note"])
        self.assertEqual([], fake.prompt_calls())
        self.assertEqual(1, len(self.notify_calls), "done 须发 Herdr 通知")
        data = cm.read_receipt(self.crew, "r-d-1")
        self.assertEqual("notification", data["delivery"])
        self.assertTrue(Path(result["path"]).exists(), "done 回执仍须落 inbox")

    def test_done_explicit_via_herdr_injects(self):
        fake = FakeHerdr(self.repo)
        result = self._write(fake, status="done", via="herdr", receipt_id="r-d-2")
        self.assertEqual("herdr", result["push"]["delivery"])
        self.assertEqual(1, len(fake.prompt_calls()))

    def test_blocked_still_injects(self):
        fake = FakeHerdr(self.repo)
        result = self._write(fake, status="blocked", receipt_id="r-b-1")
        self.assertEqual("herdr", result["push"]["delivery"])
        self.assertEqual(1, len(fake.prompt_calls()))

    def test_captain_still_injects(self):
        fake = FakeHerdr(self.repo)
        result = self._write(fake, status="captain", receipt_id="r-c-1")
        self.assertEqual("herdr", result["push"]["delivery"])
        self.assertEqual(1, len(fake.prompt_calls()))


# —— plan-status --reports / --decisions ——

def stream_body(phases: list[tuple[str, str]], next_step: str = "推进下一条。") -> str:
    lines = ["# 流 plan", "", "## Goal", "流目标。", "", "## Next Step", next_step, "",
             "## Phases", ""]
    for index, (name, status) in enumerate(phases, 1):
        lines += [f"### Phase {index}: {name}", f"**Status:** {status}", ""]
    return "\n".join(lines) + "\n"


def portfolio_body(stream_refs: list[str], captain_rows: list[str] | None = None) -> str:
    lines = ["# 测试项目组合 plan", "", "## Goal", "组合目标。", "", "## Next Step",
             "推进流 A。", "", "## 最近完成", "", "## Phases", ""]
    for index, ref in enumerate(stream_refs, 1):
        lines += [f"### Phase {index}: 流{index}", f"- plan: `{ref}`",
                  "**Status:** pending", ""]
    lines += ["## Backlog", "", "| # | 目标 | P | 依赖 | 阻塞 |", "|---|---|---|---|---|"]
    lines += captain_rows or []
    lines += [""]
    return "\n".join(lines) + "\n"


def make_repo(tmp: Path, plans: dict[str, str]) -> Path:
    root = tmp / "repo"
    planning = root / ".planning"
    planning.mkdir(parents=True)
    for name, body in plans.items():
        directory = planning / name
        directory.mkdir()
        (directory / "task_plan.md").write_text(body, encoding="utf-8")
    return root


def write_receipts(crew: Path, receipts: list[dict]) -> None:
    folder = crew / "inbox"
    folder.mkdir(parents=True, exist_ok=True)
    for receipt in receipts:
        (folder / f"{receipt['receipt_id']}.json").write_text(
            json.dumps(receipt, ensure_ascii=False), encoding="utf-8")


def snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        path.relative_to(root).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(root.rglob("*")) if path.is_file()
    }


def run(root: Path, *args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = ps.main(["--root", str(root), *args])
    return rc, out.getvalue(), err.getvalue()


class ReportsFixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = make_repo(self.tmp, {
            "portfolio": portfolio_body(
                [".planning/flow-a/task_plan.md", ".planning/flow-b/task_plan.md"],
                captain_rows=[f"| C{i:02d} | 待拍板事项 {i} | P0 | — | 需 Captain 决策 |"
                              for i in range(1, 6)]),
            "flow-a": stream_body([("阶段一", "complete"), ("阶段二", "in_progress")]),
            "flow-b": stream_body([("阶段一", "pending")]),
        })
        self.crew = self.root / ".crew" / "runtime"
        write_receipts(self.crew, [
            {"receipt_id": "r-a-old", "status": "done", "from": "builder-a",
             "task": "flow-a/01", "summary": "旧回执", "ts": "2026-11-27T00:00:00Z"},
            {"receipt_id": "r-a-new", "status": "blocked", "from": "builder-a",
             "task": "flow-a/02", "summary": "等待拍板后才继续推进",
             "phase": "Phase 9", "decisions_needed": ["甲", "乙"],
             "ts": "2026-11-28T10:00:00Z"},
        ])


class ReportsTest(ReportsFixture):
    def test_reports_one_line_per_stream_with_latest_receipt(self):
        rc, out, err = run(self.root, "--reports")
        self.assertEqual(0, rc, err)
        self.assertIn("| 流 | 阶段 | 状态 | 结果摘要 | 待决策 |", out)
        self.assertIn("| 流1 | Phase 9 | blocked | 等待拍板后才继续推进 | 2 |", out)
        # 无对应回执的流标「未上报」，阶段回退 plan current_phase
        self.assertIn("| 流2 | 阶段一 | 未上报 | — | 0 |", out)

    def test_reports_is_read_only(self):
        before = snapshot(self.root)
        rc, _out, err = run(self.root, "--reports")
        self.assertEqual(0, rc, err)
        self.assertEqual(before, snapshot(self.root))

    def test_reports_respects_board_budget(self):
        plans = {"portfolio": portfolio_body(
            [f".planning/flow-{i}/task_plan.md" for i in range(1, 201)])}
        for i in range(1, 201):
            plans[f"flow-{i}"] = stream_body([(f"阶段{i}", "in_progress")])
        root = make_repo(Path(tempfile.mkdtemp(dir=self._tmp.name)), plans)
        rc, out, err = run(root, "--reports")
        self.assertEqual(0, rc, err)
        self.assertLessEqual(len(out.splitlines()), ps.BOARD_MAX_LINES)
        self.assertLessEqual(len(out.encode("utf-8")), ps.BOARD_MAX_BYTES)

    def test_reports_degrades_without_inbox(self):
        root = make_repo(Path(tempfile.mkdtemp(dir=self._tmp.name)), {
            "portfolio": portfolio_body([".planning/flow-a/task_plan.md"]),
            "flow-a": stream_body([("阶段一", "in_progress")]),
        })
        rc, out, err = run(root, "--reports")
        self.assertEqual(0, rc, err)
        self.assertIn("未上报", out)


class DecisionsTest(ReportsFixture):
    def test_decisions_lists_all_captain_items(self):
        rc, out, err = run(self.root, "--decisions")
        self.assertEqual(0, rc, err)
        self.assertIn("## 待 Captain（5 条）", out)
        for i in range(1, 6):
            self.assertIn(f"待拍板事项 {i}", out)

    def test_decisions_is_read_only(self):
        before = snapshot(self.root)
        rc, _out, err = run(self.root, "--decisions")
        self.assertEqual(0, rc, err)
        self.assertEqual(before, snapshot(self.root))

    def test_decisions_without_portfolio_degrades(self):
        root = make_repo(Path(tempfile.mkdtemp(dir=self._tmp.name)), {
            "flow-a": stream_body([("阶段一", "in_progress")]),
        })
        rc, out, err = run(root, "--decisions")
        self.assertEqual(0, rc, err)
        self.assertIn("未找到 portfolio plan", out)


if __name__ == "__main__":
    unittest.main()
