#!/usr/bin/env python3
"""T102：换舵/启动自动写 `helm.agentName` + doctor/preflight 一致性检查。

覆盖：
① `helm_agent_name.write_agent_name`：只改该键/幂等/非法名与坏配置拒绝；
② CLI `--set`：正例写入、反例 rc=2 且配置不变；
③ guard 自动交接：继任启动即写配置，交接完成仍指向继任；
④ doctor `runtime.helm_name`：配置名=活 helm pass，≠ 则 warn；
⑤ preflight `check_helm_name`：同上（warn 附项，不改变 rc 语义）。
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
SKILL_DIR = SCRIPTS
HAN = SCRIPTS / "helm_agent_name.py"
PREFLIGHT = SCRIPTS / "crew-preflight.py"

sys.path.insert(0, str(TESTS))
from doctor_fixtures import ProjectFixture, write_json  # noqa: E402
from test_crew_guard import EMPTY_PORTFOLIO, EMPTY_STREAM, GuardTestBase  # noqa: E402


def _load(name: str, path: Path):
    spec = _support.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


han = _load("helm_agent_name_t102", HAN)
pf = _load("crew_preflight_t102", PREFLIGHT)


def make_root(base: Path, config: dict) -> Path:
    root = base / "proj"
    (root / ".planning").mkdir(parents=True)
    (root / ".crew" / "orchestration.json").parent.mkdir(parents=True, exist_ok=True)
    (root / ".crew" / "orchestration.json").write_text(
        json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return root


def read_config(root: Path) -> dict:
    return json.loads((root / ".crew" / "orchestration.json")
                      .read_text(encoding="utf-8"))


class WriteAgentNameTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)

    def test_writes_only_agent_name_and_is_idempotent(self):
        root = make_root(self.base, {
            "projectName": "probe", "helm": {"tabLabel": "总舵", "agentName": "helm-1"},
            "portfolioDir": ".planning/portfolio",
        })
        self.assertTrue(han.write_agent_name(root, "helm-2"))
        cfg = read_config(root)
        self.assertEqual("helm-2", cfg["helm"]["agentName"])
        self.assertEqual("总舵", cfg["helm"]["tabLabel"])
        self.assertEqual("probe", cfg["projectName"])
        self.assertFalse(han.write_agent_name(root, "helm-2"))

    def test_creates_missing_helm_block(self):
        root = make_root(self.base, {"projectName": "probe"})
        self.assertTrue(han.write_agent_name(root, "helm-x"))
        self.assertEqual("helm-x", read_config(root)["helm"]["agentName"])

    def test_invalid_name_rejected_without_write(self):
        root = make_root(self.base, {"helm": {"agentName": "helm-1"}})
        before = (root / ".crew" / "orchestration.json").read_text(encoding="utf-8")
        with self.assertRaises(ValueError):
            han.write_agent_name(root, "Bad Name")
        after = (root / ".crew" / "orchestration.json").read_text(encoding="utf-8")
        self.assertEqual(before, after)

    def test_broken_or_missing_config_rejected(self):
        root = make_root(self.base, {})
        (root / ".crew" / "orchestration.json").parent.mkdir(parents=True, exist_ok=True)
        (root / ".crew" / "orchestration.json").write_text("{broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            han.write_agent_name(root, "helm-2")
        missing = self.base / "none"
        with self.assertRaises(ValueError):
            han.write_agent_name(missing, "helm-2")

    def test_cli_set_positive_and_negative(self):
        root = make_root(self.base, {"helm": {"agentName": "helm-1"}})
        ok = subprocess.run(
            [*_support.script_argv(HAN), "--set", "helm-2", str(root)],
            capture_output=True, text=True)
        self.assertEqual(0, ok.returncode, ok.stderr)
        self.assertEqual("helm-2", read_config(root)["helm"]["agentName"])

        bad = subprocess.run(
            [*_support.script_argv(HAN), "--set", "UPPER", str(root)],
            capture_output=True, text=True)
        self.assertEqual(2, bad.returncode)
        self.assertEqual("helm-2", read_config(root)["helm"]["agentName"])


class HandoffWritesAgentNameTest(GuardTestBase):
    """guard 自动交接：started 即写继任名，done 后仍指向继任。"""

    OLD_PANE = "wX:pOLD"
    NEW_PANE = "wX:pNEW"

    def prepare(self) -> None:
        self.write_fixture(
            stream=EMPTY_STREAM, portfolio=EMPTY_PORTFOLIO,
            config={"portfolioDir": ".planning/portfolio",
                    "helm": {"agentName": "helm-1"}},
        )
        self.agents = [
            {"name": "helm-1", "pane_id": self.OLD_PANE, "tab_id": "wX:tOLD",
             "workspace_id": "wX", "agent_status": "working"},
        ]
        self.set_ctx(self.OLD_PANE, "ctx 650k/1M")

    def configured(self) -> str:
        return read_config(self.root)["helm"]["agentName"]

    def test_start_handoff_writes_successor(self):
        self.prepare()
        result = self.make_guard().run_once()
        self.assertEqual("started", result["handoff"]["action"])
        self.assertEqual("helm-r1", self.configured())
        self.assertTrue(any("helm.agentName 已更新为 helm-r1" in line
                            for line in self.logs))

    def test_done_handoff_keeps_successor(self):
        self.prepare()
        guard = self.make_guard()
        guard.run_once()
        self.agents = [
            {"name": "helm-1", "pane_id": self.OLD_PANE, "tab_id": "wX:tOLD",
             "workspace_id": "wX", "agent_status": "idle"},
            {"name": "helm-r1", "pane_id": self.NEW_PANE, "tab_id": "wX:tNEW",
             "workspace_id": "wX", "agent_status": "working"},
        ]
        guard.run_once()
        self.agents[1]["agent_status"] = "idle"
        done = guard.run_once()
        self.assertEqual("done", done["handoff"]["action"])
        self.assertEqual("helm-r1", self.configured())
        self.assertEqual("helm-r1", guard.helm)


class DoctorHelmNameTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fx = ProjectFixture(Path(self._tmp.name))

    def write_registry(self, name: str) -> None:
        crew = self.fx.root / ".crew/runtime"
        crew.mkdir(parents=True, exist_ok=True)
        write_json(crew / "dispatch-agents.json", {
            name: {"role": "helm", "startedAt": "2026-11-29T00:00:00Z"},
        })

    def write_registry_raw(self, registry: dict) -> None:
        crew = self.fx.root / ".crew/runtime"
        crew.mkdir(parents=True, exist_ok=True)
        write_json(crew / "dispatch-agents.json", registry)

    def test_default_run_includes_runtime_helm_name_once(self):
        """P1-1：默认 CHECKS（不带 --only）必须含该检查且只出现一次。"""
        rc, report = self.fx.doctor_json()
        ids = [item["id"] for item in report["items"]]
        self.assertEqual(1, ids.count("runtime.helm_name"), ids)

    def test_match_pass_and_mismatch_warn(self):
        self.write_registry("helm-probe-project")
        rc, report = self.fx.doctor_json("--only", "runtime.helm_name")
        self.assertEqual(0, rc, report)
        self.assertEqual("pass", self.fx.item(report, "runtime.helm_name")["status"])

        self.write_registry("helm-old")
        rc, report = self.fx.doctor_json("--only", "runtime.helm_name")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "runtime.helm_name")
        self.assertEqual("warn", item["status"])
        self.assertIn("helm-old", item["detail"])
        self.assertIn("crew helm-name --set", item.get("next", ""))

    def test_no_registry_helm_skips(self):
        rc, report = self.fx.doctor_json("--only", "runtime.helm_name")
        self.assertEqual(0, rc, report)
        self.assertEqual("skip", self.fx.item(report, "runtime.helm_name")["status"])

    def test_ambiguous_registry_warns_not_silent_pick(self):
        """P2-2：多条 helm 最新 startedAt 并列 → 不按名字静默选主，warn 说明。"""
        self.write_registry_raw({
            "helm-a": {"role": "helm", "startedAt": "2026-11-29T00:00:00Z"},
            "helm-b": {"role": "helm", "startedAt": "2026-11-29T00:00:00Z"},
        })
        rc, report = self.fx.doctor_json("--only", "runtime.helm_name")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "runtime.helm_name")
        self.assertEqual("warn", item["status"])
        self.assertIn("并列", item["detail"])


class PreflightHelmNameTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)

    def test_match_and_mismatch(self):
        root = make_root(self.base, {
            "projectName": "probe", "helm": {"agentName": "helm-a"},
            "portfolioDir": ".planning/portfolio",
        })
        crew = self.base / "crew"
        crew.mkdir(parents=True, exist_ok=True)
        (crew / "dispatch-agents.json").write_text(json.dumps({
            "helm-a": {"role": "helm", "startedAt": "2026-11-29T01:00:00Z"},
        }), encoding="utf-8")
        same = pf.check_helm_name(root, crew)
        self.assertEqual("helmname", same["id"])
        self.assertTrue(same["ok"], same)

        (crew / "dispatch-agents.json").write_text(json.dumps({
            "helm-b": {"role": "helm", "startedAt": "2026-11-29T02:00:00Z"},
        }), encoding="utf-8")
        diff = pf.check_helm_name(root, crew)
        self.assertFalse(diff["ok"])
        self.assertIn("helm-b", diff["value"])
        self.assertIn("crew helm-name --set", diff["detail"])

    def test_no_registry_helm_skips(self):
        root = make_root(self.base, {"projectName": "probe"})
        crew = self.base / "crew"
        crew.mkdir(parents=True, exist_ok=True)
        item = pf.check_helm_name(root, crew)
        self.assertTrue(item["ok"])
        self.assertIn("跳过", item["value"])

    def test_ambiguous_registry_warns_not_silent_pick(self):
        root = make_root(self.base, {"projectName": "probe",
                                     "helm": {"agentName": "helm-a"}})
        crew = self.base / "crew"
        crew.mkdir(parents=True, exist_ok=True)
        (crew / "dispatch-agents.json").write_text(json.dumps({
            "helm-a": {"role": "helm", "startedAt": "2026-11-29T01:00:00Z"},
            "helm-b": {"role": "helm", "startedAt": "2026-11-29T01:00:00Z"},
        }), encoding="utf-8")
        item = pf.check_helm_name(root, crew)
        self.assertFalse(item["ok"])
        self.assertIn("并列", item["value"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
