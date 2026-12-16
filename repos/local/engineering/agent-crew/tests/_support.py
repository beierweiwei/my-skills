"""测试辅助：把旧 ``scripts/*.py`` 路径/模块名解析到 ``crew_cli`` 实现。

P5 切片 A 删除 ``scripts/`` 后，历史单测仍以旧文件名作为被测对象标识。
本模块只在测试进程内工作（不随包分发），职责：

- ``MODULE_MAP``：旧脚本文件名 → 当前 ``crew_cli`` 模块（与旧薄委托/副本
  迁移目标一致，唯一白名单来源）；
- ``spec_from_file_location``：兼容 ``importlib.util`` 同名接口的测试替身，
  按目标模块返回兼容代理模块（属性读写/打桩传播到真实 ``crew_cli`` 模块）；
- ``script_argv``：旧脚本子进程调用 → ``python3 tests/_crew_entry.py`` 等价
  新 CLI 命令。

新增测试请直接 ``from crew_cli...`` 导入 / 调用 ``crew`` CLI，不新增映射项。
"""

from __future__ import annotations

import importlib
import importlib.machinery
import importlib.util
import sys
import types
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = TESTS_DIR.parent
for _p in (str(SKILL_ROOT), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

MODULE_MAP: dict[str, object] = {
    "agent-watch.py": "crew_cli.guard.watch",
    "backlog_doc.py": "crew_cli.docmodel.backlog_doc",
    "crew-bug.py": "crew_cli.receipts.bug",
    "crew-claude.py": "crew_cli.dispatch.claude",
    "crew-evidence.py": "crew_cli.receipts.evidence",
    "crew-guard.py": "crew_cli.guard",
    "crew-handoff.py": "crew_cli.guard.handoff_cli",
    "crew-lint.py": "crew_cli.admin.crew_lint",
    "crew-model.py": "crew_cli.dispatch.model",
    "crew-msg.py": "crew_cli.receipts.msg",
    "crew-ops.py": "crew_cli.ops",
    "crew-preflight.py": "crew_cli.ops.preflight",
    "crew-read.py": "crew_cli.ops.read",
    "crew-reaper.py": "crew_cli.reaper",
    "crew-report.py": "crew_cli.receipts.report",
    "crew-state.py": "crew_cli.ops.state",
    "crew-task.py": "crew_cli.ops.task",
    "crew-ticket.py": "crew_cli.receipts.ticket",
    "crew-workers.py": "crew_cli.ops.workers",
    "crew-write.py": "crew_cli.receipts.write",
    "crew_approvals.py": "crew_cli.core.approvals",
    "crew_capacity.py": "crew_cli.core.capacity",
    "crew_config.py": "crew_cli.core.config",
    "crew_evidence.py": "crew_cli.receipts.evidence_validate",
    "crew_gitops.py": "crew_cli.core.gitops",
    "crew_handoff.py": "crew_cli.guard.handoff_model",
    "crew_handoff_snapshot.py": "crew_cli.guard.handoff_snapshot",
    "crew_identity.py": "crew_cli.core.identity",
    "crew_lint_core.py": "crew_cli.admin.crew_lint.core",
    "crew_lint_docs.py": "crew_cli.admin.crew_lint.docs",
    "crew_lint_roles.py": "crew_cli.admin.crew_lint.roles",
    "crew_ops_ext.py": "crew_cli.ops.ops_ext",
    "crew_paths.py": "crew_cli.core.paths",
    "crew_prompt_adapters.py": "crew_cli.core.prompt_adapters",
    "crew_prompt_box.py": "crew_cli.core.prompt_box",
    "crew_protocol.py": ("crew_cli.receipts.protocol", "crew_cli.core.protocol"),
    "crew_queue_cleanup.py": "crew_cli.reaper.queue_cleanup",
    "crew_reaper_common.py": "crew_cli.reaper.common",
    "crew_reaper_compose.py": "crew_cli.reaper.compose",
    "crew_reaper_execute.py": "crew_cli.reaper.execute",
    "crew_reaper_helm.py": "crew_cli.reaper.helm",
    "crew_reaper_reconcile.py": "crew_cli.reaper.reconcile",
    "crew_reaper_report.py": "crew_cli.reaper.report",
    "crew_reaper_sources.py": "crew_cli.reaper.sources",
    "crew_taskclass.py": "crew_cli.core.taskclass",
    "crew_taskstate.py": "crew_cli.core.taskstate",
    "crew_util.py": "crew_cli.core.util",
    "crew_wake.py": "crew_cli.guard.wake_engine",
    "crew_wake_content.py": "crew_cli.guard.wake_content",
    "crew_wake_core.py": "crew_cli.core.wake_core",
    "crew_wake_crewmsg.py": "crew_cli.guard.wake_crewmsg",
    "crew_wake_dispatch.py": "crew_cli.core.notify",
    "crew_wake_edge.py": "crew_cli.guard.wake_edge",
    "crew_wake_main.py": "crew_cli.guard.wake_main",
    "crew_wake_nightguard.py": "crew_cli.guard.wake_nightguard",
    "crew_wake_stall.py": "crew_cli.guard.wake_stall",
    "crew_wake_store.py": "crew_cli.core.wake_store",
    "crew_wake_unconsumed.py": "crew_cli.guard.wake_unconsumed",
    "crew_workers.py": "crew_cli.guard.workers",
    "dispatch.py": "crew_cli.dispatch",
    "dispatch_dedupe.py": "crew_cli.dispatch.dedupe",
    "doctor.py": "crew_cli.admin.doctor",
    "guard_core.py": "crew_cli.guard.rules",
    "guard_wake_digest.py": "crew_cli.guard.wake_digest",
    "helm_agent_name.py": "crew_cli.core.helm_agent_name",
    "herdr-events.py": "crew_cli.guard.events",
    "herdr_cli.py": "crew_cli.core.herdr_cli",
    "init.py": "crew_cli.admin.init",
    "night-guard.py": "crew_cli.guard.nightguard",
    "pane-audit.py": "crew_cli.reaper.pane_audit",
    "plan-archive.py": "crew_cli.plan.archive",
    "plan-status.py": "crew_cli.plan",
    "plan_board.py": "crew_cli.plan.board",
    "plan_checks.py": "crew_cli.plan.checks",
    "plan_digest.py": "crew_cli.plan.digest",
    "plan_doc.py": "crew_cli.docmodel.plan_doc",
    "premerge_check.py": ("__file__", "tools/premerge_check.py"),
    "receipt_gate.py": "crew_cli.receipts.gate",
    "release-check.py": "crew_cli.admin.release_check",
    "template_include.py": "crew_cli.core.template_include",
    "upgrade.py": "crew_cli.admin.upgrade",
    "worktree-watch.py": "crew_cli.reaper.worktree",
    "worktree_cleanup.py": "crew_cli.reaper.worktree.cleanup",
    "worktree_common.py": "crew_cli.core.worktree_common",
    "worktree_herdr.py": "crew_cli.reaper.worktree.herdr",
    "worktree_status.py": "crew_cli.reaper.worktree.status",
}

# 旧脚本 → 新 CLI 子命令前缀（参数逐项保留，对应 docs/architecture/cli-mapping.md）。
SCRIPT_CLI: dict[str, tuple[str, ...]] = {
    "dispatch.py": ("dispatch",),
    "crew-guard.py": ("guard",),
    "night-guard.py": ("guard", "night"),
    "agent-watch.py": ("guard", "watch"),
    "herdr-events.py": ("guard", "events"),
    "crew-guard-watchdog.sh": ("guard", "watchdog"),
    "crew-reaper.py": ("reaper",),
    "pane-audit.py": ("pane-audit",),
    "worktree-watch.py": ("worktree-watch",),
    "plan-status.py": ("plan", "status"),
    "plan-archive.py": ("plan", "archive"),
    "crew-msg.py": ("msg",),
    "crew-write.py": ("write",),
    "crew-report.py": ("report",),
    "crew-evidence.py": ("evidence",),
    "crew-ticket.py": ("ticket",),
    "crew-bug.py": ("bug",),
    "crew-ops.py": ("ops",),
    "crew-state.py": ("state",),
    "crew-task.py": ("task",),
    "crew-workers.py": ("workers",),
    "crew-preflight.py": ("preflight",),
    "crew-read.py": ("read",),
    "crew-handoff.py": ("handoff",),
    "crew-claude.py": ("claude",),
    "crew-model.py": ("model",),
    "helm_agent_name.py": ("helm-name",),
    "init.py": ("init",),
    "upgrade.py": ("upgrade",),
    "doctor.py": ("doctor",),
    "release-check.py": ("release-check",),
    "crew-lint.py": ("skill-lint",),
    "lint-ratchet.py": ("lint-ratchet",),
    "crew_taskstate.py": ("taskstate",),
    "crew_approvals.py": ("__module__", "crew_cli.core.approvals"),
    "premerge_check.py": ("__file__", "tools/premerge_check.py"),
    "start-agent.sh": ("start-agent",),
    "start-helm.sh": ("start-helm",),
    "sync_resources.py": ("__file__", "tools/sync_resources.py"),
}

ENTRY = TESTS_DIR / "_crew_entry.py"


def script_name(location) -> str:
    raw = str(location)
    if "::" in raw:  # facade::member 引用（运维白名单脚本）: 取文件名部分
        raw = raw.split("::", 1)[0]
    return Path(raw).name


def module_names_for(location) -> tuple[str, ...]:
    name = script_name(location)
    entry = MODULE_MAP.get(name)
    if isinstance(entry, tuple):
        if entry and entry[0] == "__file__":
            return entry
        return tuple(str(x) for x in entry)
    if isinstance(entry, str):
        return (entry,)
    raw = Path(str(location))
    parts = raw.parts
    if "crew_cli" in parts:
        rel = Path(*parts[parts.index("crew_cli"):])
        if rel.name == "__init__.py":
            rel = rel.parent
        else:
            rel = rel.with_suffix("")
        return (".".join(rel.parts),)
    raise LookupError(f"_support: 未登记的旧脚本模块：{location!r}（name={name!r}）")


class _MultiTarget:
    """组合多模块（旧 crew_protocol 薄委托）：按属性名查找/写回所有命中模块。"""

    def __init__(self, names: tuple[str, ...]):
        object.__setattr__(
            self, "_mods", tuple(importlib.import_module(n) for n in names))

    def __getattr__(self, name: str):
        for mod in object.__getattribute__(self, "_mods"):
            if name in mod.__dict__:
                return mod.__dict__[name]
        raise AttributeError(name)

    def __setattr__(self, name: str, value) -> None:
        if name.startswith("__") or name == "_mods":
            object.__setattr__(self, name, value)
            return
        hit = False
        for mod in object.__getattribute__(self, "_mods"):
            if name in mod.__dict__:
                mod.__dict__[name] = value
                hit = True
        if not hit:
            object.__setattr__(self, name, value)

    def __delattr__(self, name: str) -> None:
        for mod in object.__getattribute__(self, "_mods"):
            mod.__dict__.pop(name, None)
        if name in self.__dict__:
            object.__delattr__(self, name)

    def __dir__(self) -> list[str]:
        names = set(self.__dict__)
        for mod in object.__getattribute__(self, "_mods"):
            names.update(k for k in mod.__dict__ if not k.startswith("__"))
        return sorted(names)


class _GuardTarget:
    """旧 crew-guard.py 委托：main/build_parser 来自 guard.cli，其余来自 facade。"""

    _OVERRIDES = ("main", "build_parser")

    def __init__(self):
        self._base = importlib.import_module("crew_cli.guard")
        cli = importlib.import_module("crew_cli.guard.cli")
        self._local = {name: getattr(cli, name) for name in self._OVERRIDES}

    def __getattr__(self, name: str):
        local = object.__getattribute__(self, "_local")
        if name in local:
            return local[name]
        return getattr(object.__getattribute__(self, "_base"), name)

    def __setattr__(self, name: str, value) -> None:
        if name in ("_base", "_local"):
            object.__setattr__(self, name, value)
            return
        local = object.__getattribute__(self, "_local")
        if name in local:
            local[name] = value
        setattr(object.__getattribute__(self, "_base"), name, value)

    def __delattr__(self, name: str) -> None:
        local = object.__getattribute__(self, "_local")
        local.pop(name, None)
        delattr(object.__getattribute__(self, "_base"), name)

    def __dir__(self) -> list[str]:
        base = object.__getattribute__(self, "_base")
        local = object.__getattribute__(self, "_local")
        return sorted(set(dir(base)) | set(local))


def _resolve_target(location):
    if script_name(location) == "crew-guard.py":
        return ("module", _GuardTarget())
    names = module_names_for(location)
    if names and names[0] == "__file__":
        return ("file", SKILL_ROOT / names[1])
    if len(names) == 1:
        return ("module", importlib.import_module(names[0]))
    return ("multi", _MultiTarget(names))


class _CompatModule(types.ModuleType):
    """按旧单模块语义转发属性读写与打桩（同旧薄委托 _CompatModule）。"""

    def __getattr__(self, name: str):
        return getattr(self.__dict__["_crew_target"], name)

    def __setattr__(self, name: str, value) -> None:
        if name.startswith("__") and name.endswith("__"):
            super().__setattr__(name, value)
            return
        if "_crew_target" not in self.__dict__:
            super().__setattr__(name, value)
            return
        setattr(self.__dict__["_crew_target"], name, value)

    def __delattr__(self, name: str) -> None:
        if name.startswith("__") and name.endswith("__"):
            super().__delattr__(name)
            return
        delattr(self.__dict__["_crew_target"], name)

    def __dir__(self) -> list[str]:
        names = set(super().__dir__())
        target = self.__dict__.get("_crew_target")
        if target is not None:
            names.update(dir(target))
            names.discard("_crew_target")
        return sorted(names)


class _CompatLoader:
    def __init__(self, location):
        self.location = location

    def create_module(self, spec):
        return None

    def exec_module(self, module) -> None:
        kind, target = _resolve_target(self.location)
        if kind == "file":
            real = _REAL_SPEC_FROM_FILE(str(module.__name__), str(target))
            if real is None or real.loader is None:
                raise ImportError(f"cannot load {target}")
            real.loader.exec_module(module)
            return
        module.__class__ = _CompatModule
        types.ModuleType.__setattr__(module, "_crew_target", target)


_REAL_SPEC_FROM_FILE = importlib.util.spec_from_file_location


def spec_from_file_location(name: str, location=None, *args, **kwargs):
    """测试替身：按旧脚本文件名解析到 crew_cli 模块并返回兼容 spec。"""
    if location is None:
        return _REAL_SPEC_FROM_FILE(name, location, *args, **kwargs)
    path = Path(str(location))
    try:
        module_names_for(location)
    except LookupError:
        if path.is_file():
            return _REAL_SPEC_FROM_FILE(name, location, *args, **kwargs)
        raise
    loader = _CompatLoader(location)
    spec = importlib.machinery.ModuleSpec(name, loader, origin=str(location))
    spec.has_location = False
    return spec


def script_argv(old_name_or_path) -> tuple[str, ...]:
    """旧脚本名/路径 → 等价子进程 argv 前缀（含 ``sys.executable`` 与入口）。

    若旧路径位于某技能源副本（<skill>/scripts/<name>.py 且 <skill>/SKILL.md），
    按旧薄委托的 CREW_LEGACY_SKILL_DIR 语义把该副本传给子进程作为资源源。
    """
    raw = str(old_name_or_path)
    name = script_name(raw)
    cmd = SCRIPT_CLI.get(name)
    if cmd is None:
        raise LookupError(f"_support: 未登记的旧脚本命令：{old_name_or_path!r}")
    marker: tuple[str, ...] = ()
    if "/" in raw:
        path = Path(raw)
        if path.parent.name == "scripts" and (path.parent.parent / "SKILL.md").is_file():
            marker = (f"__crew_skill_root__={path.parent.parent}",)
    if cmd[0] == "__module__":
        return (sys.executable, str(ENTRY), *marker, "--module", cmd[1])
    if cmd[0] == "__file__":
        return (sys.executable, str(SKILL_ROOT / cmd[1]))
    return (sys.executable, str(ENTRY), *marker, *cmd)


def module_entry(argv: list[str]) -> int:
    """供 ``_crew_entry.py --module`` 使用：runpy 运行指定模块 __main__。"""
    import runpy
    if str(SKILL_ROOT) not in sys.path:
        sys.path.insert(0, str(SKILL_ROOT))
    module = argv[0]
    sys.argv = [module, *argv[1:]]
    runpy.run_module(module, run_name="__main__", alter_sys=True)
    return 0


def compat_module(filename: str):
    """返回按旧脚本名解析的兼容模块对象（多模块组合语义）。"""
    spec = spec_from_file_location(filename, filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
