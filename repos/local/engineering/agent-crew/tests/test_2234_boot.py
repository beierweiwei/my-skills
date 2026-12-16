#!/usr/bin/env python3
"""BOOT：`plan-status.py --digest --boot` 首报一屏。

覆盖：
① `## 0. BOOT` 在 digest 最前，六类信息齐全：活跃流（阶段 + 未完成 Next Step 首条，
   跳过 `- [x]`）/ 待 Captain 全编号 / 未读回执 id+status / guard.wake 待处理与正文首行
   + guard phase/pid / 超 helm.ctxWarn 的 agent / 未处理通知与未落盘决策（无则「无」）；
② 输出 ≤8KB，末尾 `<!-- digest_bytes=N -->` 与实际字节一致；
③ 压力场景：BOOT 字节优先，其余段被裁并在段首标「已裁」；
④ `--boot` 可单独使用；不带 --boot 的 --digest 不出现 BOOT 段。

运行：python3 -m unittest discover -s tests -p 'test_2234_boot.py'
"""

from __future__ import annotations

import re
import unittest

from test_2234_digest import (
    make_repo,
    portfolio_body,
    ps,
    run,
    section,
    stream_body,
    write_receipts,
)

DIGEST_BYTES_RE = re.compile(r"<!-- digest_bytes=(\d+) -->\n?$")


def fake_runtime(over=("crew-hot ctx=500k",)):
    def runtime(root, cfg):
        return {
            "available": True,
            "ctxWarn": 0.4,
            "over": list(over),
            "wake": {
                "available": True,
                "ok": True,
                "value": "新鲜（generated_at=2026-11-28T00:00:00Z，age=5s，TTL=7200s）",
                "detail": "WAKE-BODY-BOOT\n叫醒正文第二行",
            },
        }
    return runtime


class BootFixture(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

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
                    [("阶段一", "complete"), ("阶段二", "in_progress")],
                    next_step="- [x] 已完成-BOOT\n- [ ] 未完成首条-BOOT"),
            },
            progress="# Progress\n\n## 自动驾驶里程\n\n- 2026-11-28 切片落地。\n",
        )
        crew = self.root / ".crew" / "runtime"
        crew.mkdir(parents=True, exist_ok=True)
        (crew / "guard.handoff").write_text(
            "phase=done\nold=helm-1\nnew=helm-1-2\n", encoding="utf-8")
        (crew / "guard.lock").write_text("1641924\n", encoding="utf-8")
        write_receipts(crew, [
            {"receipt_id": "r-new", "status": "done", "from": "builder-a",
             "task": "T-03", "ts": "2026-11-28T10:00:00Z"},
        ])
        self._orig_runtime = ps._boot_runtime
        self.addCleanup(setattr, ps, "_boot_runtime", self._orig_runtime)
        ps._boot_runtime = fake_runtime()

    def boot(self, *args: str):
        return run(self.root, "--digest", "--boot", *args)


class BootStructureTest(BootFixture):
    def test_boot_first_and_six_classes(self):
        rc, out, err = self.boot()
        self.assertEqual(0, rc, err)
        self.assertLessEqual(len(out.encode("utf-8")), ps.DIGEST_MAX_BYTES)
        self.assertIn("## 0. BOOT", out)
        self.assertLess(out.index("## 0. BOOT"), out.index("## 1. 速览"))
        boot = section(out, "## 0. BOOT")
        # ① 活跃流：阶段 + 跳过已完成项的 Next Step 首条
        self.assertIn("活跃流 1", boot)
        self.assertIn("阶段二", boot)
        self.assertIn("未完成首条-BOOT", boot)
        self.assertNotIn("已完成-BOOT", boot)
        # ② 待 Captain：编号 + 一句
        self.assertIn("**C01**", boot)
        self.assertIn("待拍板甲", boot)
        # ③ 未读回执
        self.assertIn("r-new status=done", boot)
        # ④ wake 待处理 + 正文首行；guard phase/pid
        self.assertIn("guard.wake：待处理", boot)
        self.assertIn("WAKE-BODY-BOOT", boot)
        self.assertIn("phase=done", boot)
        self.assertIn("pid=1641924", boot)
        # ⑤ 超阈 agent
        self.assertIn("crew-hot ctx=500k", boot)
        # ⑥ 通知 / 未落盘决策（无则写「无」）
        self.assertIn("未处理通知：无", boot)
        self.assertIn("未落盘决策：无", boot)

    def test_digest_bytes_matches_output(self):
        rc, out, err = self.boot()
        self.assertEqual(0, rc, err)
        match = DIGEST_BYTES_RE.search(out)
        self.assertIsNotNone(match, out[-80:])
        self.assertEqual(len(out.encode("utf-8")), int(match.group(1)))

    def test_boot_flag_alone(self):
        rc, out, err = run(self.root, "--boot")
        self.assertEqual(0, rc, err)
        self.assertIn("## 0. BOOT", out)
        self.assertIn("r-new status=done", section(out, "## 0. BOOT"))

    def test_digest_without_boot_has_no_boot_section(self):
        rc, out, err = run(self.root, "--digest")
        self.assertEqual(0, rc, err)
        self.assertNotIn("## 0. BOOT", out)


class BootBytePriorityTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        captains = [
            f"| C{i:02d} | 待拍板事项 {i} " + "题" * 300 + " | P0 | — | 需 Captain 决策 |"
            for i in range(1, 13)
        ]
        self.root = make_repo(
            self.tmp,
            {
                "portfolio": portfolio_body(
                    [".planning/stream-a/task_plan.md",
                     ".planning/stream-b/task_plan.md"], captain_rows=captains),
                "stream-a": stream_body(
                    [("阶段一", "in_progress")],
                    next_step="超长下一步 " + "推" * 4000),
                "stream-b": stream_body(
                    [("阶段一", "in_progress")],
                    next_step="第二条流下一步 " + "推" * 4000),
            },
            progress=("# Progress\n\n## 自动驾驶里程\n\n"
                      + "\n".join(f"- 2026-11-{i:02d} 条目 " + "z" * 3000
                                  for i in range(1, 15)) + "\n"),
        )
        self._orig_runtime = ps._boot_runtime
        self.addCleanup(setattr, ps, "_boot_runtime", self._orig_runtime)
        ps._boot_runtime = fake_runtime()

    def test_boot_survives_truncation_and_marks_cut_sections(self):
        rc, out, err = run(self.root, "--digest", "--boot")
        self.assertEqual(0, rc, err)
        self.assertLessEqual(len(out.encode("utf-8")), ps.DIGEST_MAX_BYTES)
        boot = section(out, "## 0. BOOT")
        # BOOT 六类信息在裁剪中保留（待 Captain 全编号不丢）
        for i in range(1, 13):
            self.assertIn(f"**C{i:02d}**", boot)
        self.assertIn("guard.wake：待处理", boot)
        self.assertIn("crew-hot ctx=500k", boot)
        # T182：BOOT 独立 ≤4KB；其余段被裁并有段首标注
        self.assertLessEqual(len(boot.encode("utf-8")), ps.BOOT_MAX_BYTES)
        self.assertIn("已裁", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
