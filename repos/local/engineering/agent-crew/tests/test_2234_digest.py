#!/usr/bin/env python3
"""2.2.34 工单 01-B：交接 digest + 角色读取纪律。

行为断言：
① `--digest` 输出五部分：速览（brief）/ 交接摘要（handover 口径）/ 未读回执（数量 +
   最近 3 条来源/任务/状态）/ guard.handoff（phase/pid）/ 待 Captain（数量 + 最近 3 条
   + 指针），总输出 ≤8192 字节；
② 数据源缺失（无 portfolio / 无 inbox / 无 handoff）降级标注，rc=0 不崩；
③ 超 8KB 时截断并标注「已截断，详情 grep plan」；
④ 六份 helm/firstmate 模板（qoder/claude/opencode）动作 1 只读 digest，其余按编号/
   关键词 grep，>20KB 文件禁 Read；不再出现「读 portfolio 三文件」；
⑤ digest 只读：零写入（文件内容 + mtime 不变）。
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

import _support  # noqa: E402
import template_loader

REPO_ROOT = Path(__file__).resolve().parent.parent
_SPEC_PATH = REPO_ROOT / "scripts" / "plan-status.py"
_spec = _support.spec_from_file_location("plan_status_2234", _SPEC_PATH)
ps = importlib.util.module_from_spec(_spec)
sys.modules["plan_status_2234"] = ps  # dataclass 注解解析需要模块已注册
_spec.loader.exec_module(ps)

TEMPLATES = (
    "templates/agents/_shared/helm.body.md",
    "templates/agents/_shared/firstmate.body.md",
    "templates/agents/_shared/helm.body.md",
    "templates/agents/_shared/firstmate.body.md",
    "templates/agents/_shared/helm.body.md",
    "templates/agents/_shared/firstmate.body.md",
)
MARKER = "已截断，详情 grep plan"


def read(rel: str) -> str:
    return template_loader.read_template(rel, REPO_ROOT)


def make_repo(tmp: Path, plans: dict[str, str], progress: str | None = None) -> Path:
    root = tmp / "repo"
    planning = root / ".planning"
    planning.mkdir(parents=True)
    for name, body in plans.items():
        directory = planning / name
        directory.mkdir()
        (directory / "task_plan.md").write_text(body, encoding="utf-8")
    if progress is not None:
        directory = planning / "portfolio"
        directory.mkdir(exist_ok=True)
        (directory / "progress.md").write_text(progress, encoding="utf-8")
    return root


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
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ps.main(["--root", str(root), *args])
    except SystemExit as exc:  # red 阶段未知参数
        return int(exc.code or 0), out.getvalue(), err.getvalue()
    return rc, out.getvalue(), err.getvalue()


def section(out: str, header: str) -> str:
    return out.split(header, 1)[1].split("\n## ", 1)[0]


class DigestFixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = make_repo(
            self.tmp,
            {
                "portfolio": portfolio_body(
                    [".planning/stream-a/task_plan.md"],
                    captain_rows=["| C01 | 待拍板甲 | P0 | — | 需 Captain 决策 |"]),
                "stream-a": stream_body(
                    [("阶段一", "complete"), ("阶段二", "in_progress")]),
            },
            progress="# Progress\n\n## 自动驾驶里程\n\n- 2026-11-28 切片落地。\n",
        )
        self.crew = self.root / ".crew" / "runtime"
        self.crew.mkdir(parents=True, exist_ok=True)
        (self.crew / "guard.handoff").write_text(
            "phase=done\nold=helm-1\nnew=helm-1-2\n", encoding="utf-8")
        (self.crew / "guard.lock").write_text("1641924\n", encoding="utf-8")
        write_receipts(self.crew, [
            {"receipt_id": "r-new", "status": "done", "from": "builder-a",
             "task": "T-03", "ts": "2026-11-28T10:00:00Z"},
            {"receipt_id": "r-mid", "status": "blocked", "from": "builder-b",
             "task": "T-02", "ts": "2026-11-28T09:00:00Z"},
            {"receipt_id": "r-old", "status": "done", "from": "builder-c",
             "task": "T-01", "ts": "2026-11-28T08:00:00Z"},
            {"receipt_id": "r-oldest", "status": "done", "from": "builder-d",
             "task": "T-00", "ts": "2026-11-28T07:00:00Z"},
        ])


class DigestStructureTest(DigestFixture):
    def test_five_sections_and_cap(self):
        rc, out, err = run(self.root, "--digest")
        self.assertEqual(0, rc, err)
        self.assertLessEqual(len(out.encode("utf-8")), ps.DIGEST_MAX_BYTES)
        for header in ("## 1. 速览", "## 2. 交接摘要", "## 3. 未读回执",
                       "## 4. guard.handoff", "## 5. 待 Captain"):
            self.assertIn(header, out)
        self.assertIn("| 流 | 阶段 |", out)  # brief 活跃流表
        self.assertIn("## 今日变化", out)
        self.assertIn("## Goal", out)  # handover 口径
        self.assertIn("4 条未读", section(out, "## 3. 未读回执"))
        self.assertIn("r-new", section(out, "## 3. 未读回执"))
        self.assertIn("from=builder-a", section(out, "## 3. 未读回执"))
        self.assertIn("task=T-03", section(out, "## 3. 未读回执"))
        self.assertNotIn("r-oldest", section(out, "## 3. 未读回执"))  # 只留最近 3
        self.assertIn("phase=done", section(out, "## 4. guard.handoff"))
        self.assertIn("pid=1641924", section(out, "## 4. guard.handoff"))
        captain = section(out, "## 5. 待 Captain")
        self.assertIn("1 条", captain)
        self.assertIn("待拍板甲", captain)
        self.assertIn("指针", captain)

    def test_read_only(self):
        before = snapshot(self.root)
        rc, _out, err = run(self.root, "--digest")
        self.assertEqual(0, rc, err)
        self.assertEqual(before, snapshot(self.root))


class DigestDegradeTest(unittest.TestCase):
    def test_missing_sources_degrades_without_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            (root / ".planning").mkdir(parents=True)
            rc, out, err = run(root, "--digest")
            self.assertEqual(0, rc, err)
            self.assertIn("## 1. 速览", out)
            self.assertIn("## 5. 待 Captain", out)
            self.assertIn("未知", section(out, "## 4. guard.handoff"))
            self.assertIn("0 条未读", section(out, "## 3. 未读回执"))
            self.assertIn("未找到 portfolio plan", section(out, "## 5. 待 Captain"))


class DigestTruncateTest(unittest.TestCase):
    def test_over_limit_truncates_and_marks(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            big_rows = [
                f"| C{i:02d} | 待拍板事项 {i} " + "题" * 500 + " | P0 | — | 需 Captain 决策 |"
                for i in range(1, 51)
            ]
            plans = {
                "portfolio": portfolio_body(
                    [".planning/stream-a/task_plan.md"], captain_rows=big_rows),
                "stream-a": stream_body(
                    [("阶段一", "in_progress")], next_step="超长下一步 " + "推" * 60000),
            }
            progress = ("# Progress\n\n## 自动驾驶里程\n\n"
                        + "\n".join(f"- 2026-11-{i:02d} 条目 " + "z" * 5000
                                    for i in range(1, 29)) + "\n")
            root = make_repo(tmp_path, plans, progress=progress)
            rc, out, err = run(root, "--digest")
            self.assertEqual(0, rc, err)
            self.assertLessEqual(len(out.encode("utf-8")), ps.DIGEST_MAX_BYTES)
            self.assertIn(MARKER, out)
            for header in ("## 1. 速览", "## 2. 交接摘要", "## 3. 未读回执",
                           "## 4. guard.handoff", "## 5. 待 Captain"):
                self.assertIn(header, out)


class DigestCaptainDetailTest(unittest.TestCase):
    """B4：待 Captain 段列全部编号；≤8 条全详情，>8 条前 8 条详情 + 其余编号一行。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    @staticmethod
    def _rows(count: int, title: str = "待拍板") -> list[str]:
        return [f"| C{i:02d} | {title}{i} | P0 | — | 需 Captain 决策 |"
                for i in range(1, count + 1)]

    def _captain(self, count: int, title: str = "待拍板") -> str:
        root = make_repo(self.tmp, {"portfolio": portfolio_body(
            [], captain_rows=self._rows(count, title))})
        rc, out, err = run(root, "--digest")
        self.assertEqual(0, rc, err)
        return section(out, "## 5. 待 Captain")

    def test_up_to_eight_lists_every_id_with_detail(self):
        captain = self._captain(8)
        details = [line for line in captain.splitlines()
                   if line.startswith("- [ ] ⏸")]
        self.assertEqual(8, len(details))
        for i in range(1, 9):
            self.assertIn(f"C{i:02d}", captain)
        self.assertNotIn("其余编号", captain)

    def test_over_eight_lists_first_eight_details_and_rest_ids(self):
        captain = self._captain(12)
        details = [line for line in captain.splitlines()
                   if line.startswith("- [ ] ⏸")]
        self.assertEqual(8, len(details))
        for i in range(1, 9):
            self.assertIn(f"C{i:02d}", details[i - 1])
        rest = [line for line in captain.splitlines()
                if line.startswith("- 其余编号：")]
        self.assertEqual(1, len(rest))
        for i in range(9, 13):
            self.assertIn(f"C{i:02d}", rest[0])
        self.assertNotIn("C08", rest[0])

    def test_detail_sentence_clipped_to_sixty_chars(self):
        captain = self._captain(1, title="题" * 200)
        detail = next(line for line in captain.splitlines()
                      if line.startswith("- [ ] ⏸"))
        self.assertLessEqual(len(detail), 60)
        self.assertTrue(detail.endswith("…"))


class TemplateReadDisciplineTest(unittest.TestCase):
    def test_action_one_reads_digest_not_whole_portfolio(self):
        for rel in TEMPLATES:
            text = read(rel)
            with self.subTest(rel=rel):
                self.assertNotIn("读 portfolio 三文件", text)
                action = next(line for line in text.splitlines()
                              if line.startswith("1. "))
                if "firstmate" in rel:
                    self.assertIn("--digest", action)
                    self.assertIn("crew read rule", action)
                    self.assertIn("20KB", action)
                else:
                    # S1：helm 动作 1 读快照 + 指定回执，不再读 digest/整份 portfolio。
                    self.assertIn("快照", action)
                    self.assertIn("pending_receipts", action)
                    self.assertIn("handoff_read_bytes", action)
                    self.assertIn("degraded", action)


if __name__ == "__main__":
    unittest.main()
