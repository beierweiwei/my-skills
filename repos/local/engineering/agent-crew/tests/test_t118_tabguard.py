#!/usr/bin/env python3
"""T118：worker 禁止占用总舵 tab（FB-087）——helper 单测。

覆盖 dispatch 解析与判定原语：
① `resolve_helm_tab`：helm.agentName → 实际 pane → 所在 tab；agent 缺 tab_id 时
   按 pane list 反查；agentName 缺失/agent 不在列表/herdr 不可用 → reason（fail-open 依据）；
② `pane_tab_id`：pane 命中 / 未命中 / herdr 不可读；
③ `_start_helm_tab_gate`：同 tab → rc=2；--allow-helm-tab → 放行并留 override；
   解析失败 → fail-open 且落 `helm-tab` 日志；
④ `_warn_pane_split_helm_tab`：总舵 tab 告警不阻断并留痕。

集成（假 herdr + 子进程）见 `test_dispatch.py` 的 T118 段。

运行：python3 -m unittest scripts.tests.test_t118_tabguard
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

SKILL_DIR = Path(__file__).resolve().parent.parent
SCRIPTS = SKILL_DIR / "scripts"
PREFLIGHT = SCRIPTS / "crew-preflight.py"
DOCTOR = SCRIPTS / "doctor.py"
DISPATCH = SCRIPTS / "dispatch.py"
sys.path.insert(0, str(SCRIPTS))

from crew_cli.core import config as crew_config  # noqa: E402

_spec = _support.spec_from_file_location("dispatch_t118", DISPATCH)
dispatch_mod = importlib.util.module_from_spec(_spec)
sys.modules["dispatch_t118"] = dispatch_mod
_spec.loader.exec_module(dispatch_mod)

FAKE_HERDR = """#!/usr/bin/env python3
import json, os, sys
path = os.environ.get("T118_HERDR_STATE", "")
state = json.load(open(path, encoding="utf-8")) if path else {}
args = sys.argv[1:]
if os.environ.get("T118_HERDR_FAIL") == "1":
    sys.exit(1)
if args[:2] == ["agent", "list"]:
    print(json.dumps({"result": {"agents": state.get("agents", [])}}))
elif args[:2] == ["pane", "list"]:
    print(json.dumps({"result": {"panes": state.get("panes", [])}}))
elif args[:2] == ["tab", "list"]:
    print(json.dumps({"result": {"tabs": state.get("tabs", [])}}))
elif args[:2] == ["pane", "read"]:
    print("")
else:
    print(json.dumps({"result": {"ok": True}}))
"""


def load_module(path: Path, name: str):
    spec = _support.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class HelmTabHelperTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.root.mkdir()
        (self.root / ".crew").mkdir(parents=True, exist_ok=True)
        (self.root / ".crew/orchestration.json").write_text(
            json.dumps({"helm": {"agentName": "proj-helm"}}), encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.config = {"helm": {"agentName": "proj-helm"}}
        self.agents = [{"name": "proj-helm", "pane_id": "wX:pHELM",
                        "tab_id": "wX:tHELM", "workspace_id": "wX"}]
        self.panes = [
            {"pane_id": "wX:pHELM", "tab_id": "wX:tHELM", "workspace_id": "wX"},
            {"pane_id": "wX:pFLOW", "tab_id": "wX:tFLOW", "workspace_id": "wX"},
        ]
        self.tabs = [
            {"tab_id": "wX:tHELM", "label": "总舵", "workspace_id": "wX"},
            {"tab_id": "wX:tFLOW", "label": "t118·builder", "workspace_id": "wX"},
        ]
        self.herdr_fail = False

    def fake_run_herdr(self, argv: list[str], timeout: int | None = None) -> str:
        if self.herdr_fail:
            raise dispatch_mod.DispatchError("herdr 不可用（测试）", 3)
        if argv[:3] == ["herdr", "agent", "list"]:
            return json.dumps({"result": {"agents": self.agents}})
        if argv[:3] == ["herdr", "pane", "list"]:
            return json.dumps({"result": {"panes": self.panes}})
        if argv[:3] == ["herdr", "tab", "list"]:
            return json.dumps({"result": {"tabs": self.tabs}})
        return json.dumps({"result": {"ok": True}})

    def call(self, func, *args, **kwargs):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(dispatch_mod, "run_herdr",
                               side_effect=self.fake_run_herdr):
            with redirect_stdout(out), redirect_stderr(err):
                result = func(*args, **kwargs)
        return result, out.getvalue(), err.getvalue()

    def log_rows(self, action: str = "helm-tab") -> list[dict]:
        path = dispatch_mod.crew_dir(self.root) / "agent-log.jsonl"
        if not path.is_file():
            return []
        rows = [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [row for row in rows if row.get("action") == action]

    def start_args(self, *, pane: str = "wX:pHELM",
                   allow: bool = False) -> Namespace:
        return Namespace(role="builder", pane=pane, allow_helm_tab=allow,
                         json=True)

    # ---------- resolve_helm_tab ----------

    def test_resolve_helm_tab_from_agent_entry(self):
        info, _out, _err = self.call(dispatch_mod.resolve_helm_tab, self.config)
        self.assertEqual("", info["reason"])
        self.assertEqual("proj-helm", info["agent"])
        self.assertEqual("wX:pHELM", info["pane"])
        self.assertEqual("wX:tHELM", info["tab"])
        self.assertEqual("总舵", info["label"])
        self.assertEqual("wX", info["workspace"])

    def test_resolve_helm_tab_falls_back_to_pane_list(self):
        self.agents = [{"name": "proj-helm", "pane_id": "wX:pHELM"}]
        info, _out, _err = self.call(dispatch_mod.resolve_helm_tab, self.config)
        self.assertEqual("wX:tHELM", info["tab"])
        self.assertEqual("", info["reason"])

    def test_resolve_helm_tab_missing_agent_name(self):
        info, _out, _err = self.call(dispatch_mod.resolve_helm_tab, {"helm": {}})
        self.assertIn("agentName", info["reason"])

    def test_resolve_helm_tab_derives_name_when_config_empty(self):
        """T126：未配 helm.agentName 时按 projectName 派生，门禁不空转。"""
        self.agents = [{"name": "helm-p2-dispatch", "pane_id": "wX:pHELM",
                        "tab_id": "wX:tHELM", "workspace_id": "wX"}]
        config = {"projectName": "P2 Dispatch", "helm": {}}
        info, _out, _err = self.call(
            dispatch_mod.resolve_helm_tab, config, self.root)
        self.assertEqual("helm-p2-dispatch", info["agent"])
        self.assertEqual("wX:tHELM", info["tab"])
        self.assertEqual("", info["reason"])

    def test_resolve_helm_tab_agent_not_found(self):
        self.agents = []
        info, _out, _err = self.call(dispatch_mod.resolve_helm_tab, self.config)
        self.assertIn("未找到 helm", info["reason"])

    def test_resolve_helm_tab_herdr_unavailable(self):
        self.herdr_fail = True
        info, _out, _err = self.call(dispatch_mod.resolve_helm_tab, self.config)
        self.assertIn("agent list 不可用", info["reason"])

    # ---------- pane_tab_id ----------

    def test_pane_tab_id_hit_and_miss(self):
        self.assertEqual("wX:tHELM", self.call(dispatch_mod.pane_tab_id, "wX:pHELM")[0])
        self.assertEqual("", self.call(dispatch_mod.pane_tab_id, "wX:pNONE")[0])
        self.assertEqual("", self.call(dispatch_mod.pane_tab_id, "")[0])

    def test_pane_tab_id_herdr_unavailable(self):
        self.herdr_fail = True
        self.assertEqual("", self.call(dispatch_mod.pane_tab_id, "wX:pHELM")[0])

    # ---------- start 门 ----------

    def test_gate_rejects_same_tab_rc2(self):
        args = self.start_args()
        code, out, err = self.call(
            dispatch_mod._start_helm_tab_gate, args, self.root, self.config)
        self.assertEqual(2, code)
        self.assertIn("同在 tab", err)
        self.assertNotIn("[拒绝] 拒绝", err)  # T127：单前缀
        self.assertIn("[拒绝] 目标 pane", err)
        self.assertIn("tab create", err)
        self.assertIn("--workspace wX", err)
        rows = self.log_rows()
        self.assertTrue(rows, rows)
        self.assertEqual("blocked", rows[-1]["helmTabGuard"])
        self.assertFalse(rows[-1]["helmTabOverride"])

    def test_gate_override_allows_and_records_before_after(self):
        args = self.start_args(allow=True)
        args_pane = args.pane
        code, _out, _err = self.call(
            dispatch_mod._start_helm_tab_gate, args, self.root, self.config)
        self.assertIsNone(code)
        self.assertEqual("wX:tHELM", args._helm_tab_override["before"])
        self.call(dispatch_mod._helm_tab_after, args)
        self.assertEqual({"tab": "wX:tHELM", "sameAsHelm": True},
                         args._helm_tab_override["after"])
        self.assertEqual(args_pane, "wX:pHELM")
        rows = self.log_rows()
        self.assertEqual(1, len(rows), rows)
        self.assertEqual("override", rows[0]["result"])
        self.assertTrue(rows[0]["helmTabOverride"])
        self.assertEqual("blocked", rows[0]["helmTabGuard"])

    def test_gate_fail_open_on_unresolved_helm(self):
        self.agents = []
        args = self.start_args()
        code, _out, _err = self.call(
            dispatch_mod._start_helm_tab_gate, args, self.root, self.config)
        self.assertIsNone(code)
        rows = self.log_rows()
        self.assertEqual(1, len(rows), rows)
        self.assertEqual("unresolved", rows[0]["result"])
        self.assertEqual("unknown", rows[0]["helmTabGuard"])
        self.assertIn("未找到 helm", rows[0]["reason"])

    def test_gate_helm_role_exempt(self):
        args = self.start_args()
        args.role = "helm"
        code, _out, _err = self.call(
            dispatch_mod._start_helm_tab_gate, args, self.root, self.config)
        self.assertIsNone(code)

    # ---------- split 告警 ----------

    def test_split_warn_on_helm_tab_and_logs(self):
        _res, _out, err = self.call(
            dispatch_mod._warn_pane_split_helm_tab, self.root, "wX:pHELM")
        self.assertIn("仅为临时操作", err)
        self.assertIn("独立 tab", err)
        rows = self.log_rows()
        self.assertEqual(1, len(rows), rows)
        self.assertEqual("warn", rows[0]["result"])
        self.assertEqual("wX:pHELM", rows[0]["source"])
        self.assertEqual("warn", rows[0]["helmTabGuard"])

    def test_split_no_warning_for_flow_tab(self):
        _res, _out, err = self.call(
            dispatch_mod._warn_pane_split_helm_tab, self.root, "wX:pFLOW")
        self.assertEqual("", err)
        self.assertEqual([], self.log_rows())

    def test_split_fail_open_logs_unresolved(self):
        self.agents = []
        _res, _out, err = self.call(
            dispatch_mod._warn_pane_split_helm_tab, self.root, "wX:pHELM")
        self.assertEqual("", err)
        rows = self.log_rows()
        self.assertEqual(1, len(rows), rows)
        self.assertEqual("unresolved", rows[0]["result"])


class SharedHelmTabSemanticsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def write_config(self, label: str) -> None:
        (self.root / ".crew").mkdir(parents=True, exist_ok=True)
        (self.root / ".crew/orchestration.json").write_text(
            json.dumps({"helm": {"tabLabel": label}}, ensure_ascii=False),
            encoding="utf-8")

    def test_default_label_when_config_missing(self):
        self.assertEqual(("总舵",), crew_config.load_helm_labels(self.root))

    def test_custom_label_adds_default(self):
        self.write_config("主控台")
        self.assertEqual(("总舵", "主控台"),
                         crew_config.load_helm_labels(self.root))

    def test_label_exact_or_prefix_never_substring(self):
        labels = ("总舵",)
        self.assertTrue(crew_config.is_helm_tab({"label": "总舵"}, labels))
        self.assertTrue(crew_config.is_helm_tab({"label": "总舵·继任3"}, labels))
        self.assertTrue(crew_config.is_helm_tab({"label": "总舵-旧"}, labels))
        self.assertFalse(crew_config.is_helm_tab({"label": "非总舵"}, labels))
        self.assertFalse(crew_config.is_helm_tab({"label": "总舵手"}, labels))

    def test_label_compat_brackets_and_crew_prefix(self):
        """T127：兼容现有 `【总舵】`/`crew总舵` 写法，仍不误判「非总舵」。"""
        labels = ("总舵",)
        for label in ("【总舵】", "crew总舵", "【crew总舵】", "crew-总舵"):
            self.assertTrue(
                crew_config.is_helm_tab({"label": label}, labels), label)
        for label in ("crew非总舵", "非crew总舵", "总舵手"):
            self.assertFalse(
                crew_config.is_helm_tab({"label": label}, labels), label)

    def test_custom_label_prefix(self):
        self.write_config("主控台")
        labels = crew_config.load_helm_labels(self.root)
        self.assertTrue(crew_config.is_helm_tab({"label": "主控台·1"}, labels))
        self.assertFalse(crew_config.is_helm_tab({"label": "非主控台"}, labels))

    def test_helm_agents_from_config_and_registry(self):
        names = crew_config.helm_agents_from(
            {"helm": {"agentName": "captain"}},
            {"old-helm": {"role": "helm"},
             "builder": {"role": "builder"}})
        self.assertEqual({"captain", "old-helm"}, names)

    def test_agents_join_by_pane_when_tab_missing(self):
        agents = [
            {"name": "proj-builder", "pane_id": "wX:p1"},
            {"name": "captain", "pane_id": "wX:p2", "tab_id": "wX:tFLOW"},
        ]
        panes = [
            {"pane_id": "wX:p1", "tab_id": "wX:tHELM"},
            {"pane_id": "wX:p2", "tab_id": "wX:tFLOW"},
        ]
        tabs = [
            {"tab_id": "wX:tHELM", "label": "总舵"},
            {"tab_id": "wX:tFLOW", "label": "t118·builder"},
        ]
        offenders = crew_config.agents_in_helm_tabs(agents, panes, tabs)
        self.assertEqual(["proj-builder"],
                         [item["name"] for item in offenders])

    def test_pane_audit_reexports_shared_helpers(self):
        pane_audit = load_module(SCRIPTS / "pane-audit.py", "pane_audit_t118")
        self.write_config("主控台")
        self.assertEqual(("总舵", "主控台"),
                         pane_audit.load_helm_labels(self.root))
        self.assertTrue(pane_audit.is_helm_tab(
            {"label": "主控台·1"}, pane_audit.load_helm_labels(self.root)))
        self.assertFalse(pane_audit.is_helm_tab({"label": "非主控台"}))


class _HerdrProjectCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.root = self.base / "proj"
        self.root.mkdir()
        (self.root / ".planning").mkdir()
        self.write_config(agent_name="", tab_label="总舵")
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.bin = self.base / "bin"
        self.bin.mkdir()
        stub = self.bin / "herdr"
        stub.write_text(FAKE_HERDR, encoding="utf-8")
        stub.chmod(0o755)

    def write_config(self, *, agent_name: str, tab_label: str) -> None:
        (self.root / ".crew").mkdir(parents=True, exist_ok=True)
        (self.root / ".crew/orchestration.json").write_text(
            json.dumps({
                "projectId": "t118",
                "projectName": "t118",
                "helm": {"tabLabel": tab_label, "agentName": agent_name},
            }, ensure_ascii=False),
            encoding="utf-8")

    def write_registry(self, helm_name: str) -> None:
        path = self.root / ".crew/runtime/dispatch-agents.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({helm_name: {"role": "helm"}}),
                        encoding="utf-8")

    def use_layout(self, *, worker_in_helm: bool, label: str = "总舵",
                   helm_name: str = "proj-helm",
                   config_name: str | None = None) -> None:
        self.write_config(
            agent_name=helm_name if config_name is None else config_name,
            tab_label=label)
        worker_tab = "wX:tHELM" if worker_in_helm else "wX:tFLOW"
        agents = [{"name": "proj-builder", "pane_id": "wX:pBUILD",
                   "cwd": str(self.root)},
                  {"name": helm_name, "pane_id": "wX:pHELM",
                   "cwd": str(self.root)}]
        state = {
            "agents": agents,
            "panes": [
                {"pane_id": "wX:pBUILD", "tab_id": worker_tab},
                {"pane_id": "wX:pHELM", "tab_id": "wX:tHELM"},
            ],
            "tabs": [
                {"tab_id": "wX:tHELM", "label": label},
                {"tab_id": "wX:tFLOW", "label": "t118·builder"},
            ],
        }
        (self.base / "herdr-state.json").write_text(
            json.dumps(state, ensure_ascii=False), encoding="utf-8")

    def only_helm_in_helm_tab(self) -> None:
        state_path = self.base / "herdr-state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["agents"] = [state["agents"][1]]
        state["panes"] = [state["panes"][1]]
        state_path.write_text(json.dumps(state), encoding="utf-8")

    def env(self, *, herdr_fail: bool = False) -> dict:
        env = dict(os.environ)
        env["PATH"] = str(self.bin) + os.pathsep + env.get("PATH", "")
        env["T118_HERDR_STATE"] = str(self.base / "herdr-state.json")
        env.pop("HERDR_PANE_ID", None)
        env.pop("T118_HERDR_FAIL", None)
        if herdr_fail:
            env["T118_HERDR_FAIL"] = "1"
        return env


    def run_preflight(self, *, herdr_fail: bool = False) -> dict:
        proc = subprocess.run(
            [*_support.script_argv(PREFLIGHT), "--root", str(self.root), "--json"],
            capture_output=True, text=True, cwd=str(self.root),
            env=self.env(herdr_fail=herdr_fail))
        self.assertIn(proc.returncode, (0, 1), proc.stderr)
        return json.loads(proc.stdout)

    def helm_tab_check(self, report: dict) -> dict:
        found = [item for item in report["checks"]
                 if item.get("id") == "helmtab"]
        self.assertEqual(1, len(found), report)
        return found[0]

    def test_worker_in_helm_tab_unhealthy(self):
        self.use_layout(worker_in_helm=True)
        check = self.helm_tab_check(self.run_preflight())
        self.assertTrue(check["available"], check)
        self.assertFalse(check["ok"], check)
        self.assertIn("proj-builder", check["value"])

    def test_clean_layout_healthy(self):
        self.use_layout(worker_in_helm=False)
        check = self.helm_tab_check(self.run_preflight())
        self.assertTrue(check["available"], check)
        self.assertTrue(check["ok"], check)

    def test_only_helm_agent_in_helm_tab_is_healthy(self):
        self.use_layout(worker_in_helm=False)
        self.only_helm_in_helm_tab()
        check = self.helm_tab_check(self.run_preflight())
        self.assertTrue(check["ok"], check)

    def test_custom_helm_agent_name_not_offender(self):
        """P2-1：自定义 helm.agentName=captain 不被名字子串误判。"""
        self.use_layout(worker_in_helm=False, helm_name="captain")
        self.only_helm_in_helm_tab()
        check = self.helm_tab_check(self.run_preflight())
        self.assertTrue(check["ok"], check)
        self.use_layout(worker_in_helm=True, helm_name="captain")
        check = self.helm_tab_check(self.run_preflight())
        self.assertFalse(check["ok"], check)
        self.assertNotIn("captain", check["value"])

    def test_registry_role_helm_not_offender(self):
        """P2-1：配置名为空时按 registry role=helm 识别。"""
        self.use_layout(worker_in_helm=False, helm_name="captain",
                        config_name="")
        self.write_registry("captain")
        self.only_helm_in_helm_tab()
        check = self.helm_tab_check(self.run_preflight())
        self.assertTrue(check["ok"], check)

    def test_custom_helm_label_unhealthy(self):
        self.use_layout(worker_in_helm=True, label="主控台")
        check = self.helm_tab_check(self.run_preflight())
        self.assertFalse(check["ok"], check)

    def test_similar_label_not_helm_tab(self):
        """P2-2：配置仍是「总舵」时，相似标签「非总舵」不得被当成总舵 tab。"""
        self.use_layout(worker_in_helm=False)
        state_path = self.base / "herdr-state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["tabs"][0]["label"] = "非总舵"
        state_path.write_text(json.dumps(state, ensure_ascii=False),
                              encoding="utf-8")
        check = self.helm_tab_check(self.run_preflight())
        self.assertTrue(check["ok"], check)
        self.assertIn("无总舵 tab", check["value"])

    def test_herdr_unavailable_marked_unavailable(self):
        self.use_layout(worker_in_helm=True)
        check = self.helm_tab_check(self.run_preflight(herdr_fail=True))
        self.assertFalse(check["available"], check)


class DoctorHelmTabTest(_HerdrProjectCase):
    def run_doctor(self, *, herdr_fail: bool = False) -> dict:
        proc = subprocess.run(
            [*_support.script_argv(DOCTOR), "--root", str(self.root),
             "--only", "runtime.helm_tab", "--json"],
            capture_output=True, text=True, cwd=str(self.root),
            env=self.env(herdr_fail=herdr_fail))
        return json.loads(proc.stdout)

    def item(self, report: dict) -> dict:
        return report["items"][0]

    def test_worker_in_helm_tab_warns(self):
        self.use_layout(worker_in_helm=True)
        item = self.item(self.run_doctor())
        self.assertEqual("runtime.helm_tab", item["id"])
        self.assertEqual("warn", item["status"], item)
        self.assertIn("proj-builder", item["detail"])

    def test_clean_layout_passes(self):
        self.use_layout(worker_in_helm=False)
        item = self.item(self.run_doctor())
        self.assertEqual("pass", item["status"], item)

    def test_custom_helm_agent_name_passes(self):
        """P2-1：自定义名 captain 不被当成工人。"""
        self.use_layout(worker_in_helm=False, helm_name="captain")
        self.only_helm_in_helm_tab()
        item = self.item(self.run_doctor())
        self.assertEqual("pass", item["status"], item)

    def test_registry_role_helm_passes(self):
        self.use_layout(worker_in_helm=False, helm_name="captain",
                        config_name="")
        self.write_registry("captain")
        self.only_helm_in_helm_tab()
        item = self.item(self.run_doctor())
        self.assertEqual("pass", item["status"], item)

    def test_herdr_unavailable_env(self):
        self.use_layout(worker_in_helm=True)
        item = self.item(self.run_doctor(herdr_fail=True))
        self.assertEqual("env", item["status"], item)


class DocsContractTest(unittest.TestCase):
    def read(self, rel: str) -> str:
        return (SKILL_DIR / rel).read_text(encoding="utf-8")

    def test_orchestration_core_writes_independent_tab_rule(self):
        text = self.read("references/orchestration-core.md")
        self.assertIn("crew dispatch tab create", text)
        self.assertIn("fail-closed", text)

    def test_herdr_cheatsheet_writes_guard(self):
        text = self.read("references/herdr-cheatsheet.md")
        self.assertIn("工位来源硬门（T118/FB-087）", text)
        self.assertIn("--allow-helm-tab", text)

    def test_start_helm_documents_guard(self):
        text = self.read("crew_cli/admin/start_helm.py")
        self.assertIn('"tab", "create"', text)
        self.assertIn("dispatch_cli.main", text)


if __name__ == "__main__":
    unittest.main()
