#!/usr/bin/env python3
"""S8 结构与收尾：启动记录可信化 / blocked missing / 评估与脚本边界文档。

覆盖：
- dispatch start registry 记录含 runtime + runtimeSource（代码路径断言）；
- dispatch list --stale 只读标出 agent+pane 都不可达的记录，不写 registry；
- doctor registry.runtime 对配置不符 warn、一致 pass；
- crew-msg blocked 回执缺 missing 拒绝；带 missing 落盘；旧回执无 missing 可读；
- compose-strategy.md 有字节测算/风险/结论/开关；scripts-map.md 覆盖 29 个脚本。

运行：python3 -m unittest tests/test_s8_structure.py -v
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

from doctor_fixtures import ProjectFixture  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"


def load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


dispatch_mod = load("dispatch_s8", "dispatch.py")
cm = load("crew_msg_s8", "crew-msg.py")


class DispatchRecordTest(unittest.TestCase):
    def test_start_write_contains_runtime_source(self):
        # T267：实现在 crew_cli/dispatch/ 包，按包内模块拼接检查
        pkg = SCRIPTS.parent / "crew_cli" / "dispatch"
        text = "".join(path.read_text(encoding="utf-8")
                       for path in sorted(pkg.glob("*.py")))
        # registry 写入段与 agent-log 段都应带 runtimeSource
        self.assertGreaterEqual(text.count('"runtimeSource": outcome.report.get('
                                           '"runtimeResolvedFrom")'), 2)

    def test_list_stale_reads_without_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            crew = root / ".crew" / "runtime"
            crew.mkdir(parents=True, exist_ok=True)
            (crew / "dispatch-agents.json").write_text(json.dumps({
                "alive": {"role": "builder", "runtime": "claude", "pane": "p1"},
                "dead": {"role": "builder", "runtime": "claude", "pane": "p2"},
                "pane-alive": {"role": "builder", "runtime": "claude", "pane": "p3"},
            }), encoding="utf-8")
            before = (crew / "dispatch-agents.json").read_text(encoding="utf-8")
            args = Namespace(stale=True, json=True)
            out = []
            with mock.patch.object(dispatch_mod, "herdr_agents",
                                   lambda: [{"name": "alive"}]), \
                    mock.patch.object(dispatch_mod, "herdr_pane_ids",
                                      lambda: {"p3"}), \
                    mock.patch.object(dispatch_mod, "save_registry",
                                      side_effect=AssertionError("must not write")), \
                    mock.patch("builtins.print", side_effect=lambda *a, **k: out.append(a[0])):
                rc = dispatch_mod.cmd_list(args, root)
            self.assertEqual(0, rc)
            payload = json.loads(out[0])
            self.assertEqual(["dead"], [row["agent"] for row in payload["stale"]])
            self.assertEqual(before, (crew / "dispatch-agents.json").read_text(encoding="utf-8"))


class DoctorRegistryRuntimeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fx = ProjectFixture(Path(self._tmp.name))

    def write_registry(self, record: dict) -> None:
        crew = self.fx.root / ".crew/runtime"
        crew.mkdir(parents=True, exist_ok=True)
        (crew / "dispatch-agents.json").write_text(
            json.dumps({"builder-x": record}), encoding="utf-8")

    def test_mismatch_warns(self):
        self.fx.config["agents"] = {"roles": {"builder": {"backend": "claude"}}}
        self.fx.write_config()
        self.write_registry({"role": "builder", "runtime": "qoder"})
        rc, report = self.fx.doctor_json("--only", "registry.runtime")
        self.assertEqual(0, rc, report)  # warn 非 strict 不阻断
        item = self.fx.item(report, "registry.runtime")
        self.assertEqual("warn", item["status"], item)
        self.assertIn("builder-x", item["detail"])
        self.assertIn("claude", item["detail"])

    def test_match_passes(self):
        self.fx.config["agents"] = {"roles": {"builder": {"backend": "claude"}}}
        self.fx.write_config()
        self.write_registry({"role": "builder", "runtime": "claude"})
        rc, report = self.fx.doctor_json("--only", "registry.runtime")
        self.assertEqual(0, rc, report)
        self.assertEqual("pass", self.fx.item(report, "registry.runtime")["status"])


class MissingFieldTest(unittest.TestCase):
    def test_blocked_without_missing_rejected(self):
        with self.assertRaises(cm.CrewMsgError):
            cm.build_receipt(from_="a", runtime="claude", task="t", status="blocked",
                             summary="卡住")

    def test_blocked_with_missing_and_old_receipt_readable(self):
        receipt = cm.build_receipt(from_="a", runtime="claude", task="t",
                                   status="blocked", summary="卡住",
                                   missing=["缺 Captain 授权"])
        self.assertEqual(["缺 Captain 授权"], receipt["missing"])
        # 旧回执无 missing：读取路径不要求该字段
        with tempfile.TemporaryDirectory() as tmp:
            crew = Path(tmp)
            (crew / "inbox").mkdir()
            (crew / "inbox" / "old.json").write_text(json.dumps({
                "receipt_id": "old", "from": "a", "runtime": "claude", "task": "t",
                "status": "blocked", "summary": "旧", "ts": "2026-11-01T00:00:00Z",
                "changed_files": [], "evidence": [], "findings": [], "work_slot": "",
            }), encoding="utf-8")
            rows = cm.list_receipts(crew, status="blocked")
            self.assertEqual("old", rows[0]["receipt_id"])


class DocsTest(unittest.TestCase):
    def setUp(self):
        self.root = REPO_ROOT.parents[4]
        if not (self.root / "AGENTS.md").is_file():
            self.skipTest("独立分发布局无项目侧文档")

    def test_compose_strategy(self):
        # S14c：一次性调研归档到 .planning/_archive/，内容检查保留。
        text = (self.root / ".planning/_archive/compose-strategy.md").read_text(
            encoding="utf-8")
        for phrase in ("114,909", "58,660", "56,249", "composeOnlyActive", "默认"):
            self.assertIn(phrase, text)

    def test_scripts_map_covers_all(self):
        # S14c：脚本地图归档到 .planning/_archive/，覆盖检查保留。
        text = (self.root / ".planning/_archive/scripts-map.md").read_text(
            encoding="utf-8")
        rows = [line for line in text.splitlines()
                if line.startswith("| ") and ".py" in line or line.startswith("| ") and ".sh" in line]
        self.assertGreaterEqual(len(rows), 28)
        for name in ("dispatch.py", "crew-guard.py", "plan-status.py",
                     "pane-audit.py", "crew-reaper.py"):
            self.assertIn(name, text)
        for phrase in ("pane-audit vs crew-reaper", "crew-preflight vs crew-guard"):
            self.assertIn(phrase, text)


if __name__ == "__main__":
    unittest.main()
