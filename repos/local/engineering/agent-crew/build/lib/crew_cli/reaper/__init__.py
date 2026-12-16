"""reaper 域：回收与清理（reaper / queue_cleanup / pane-audit / worktree）。

实现按职责拆分为同包模块；本文件为包 facade：按名查找并兼容旧单模块对象的
属性打桩语义（写属性/删属性传播到全部子模块全局，保持改造前单模块行为）。
"""

from __future__ import annotations

import importlib
import sys
import types

from . import cli, common, execute, helm, pane_audit, queue_cleanup, reconcile, report, sources  # noqa: F401
from . import compose as compose_prune  # noqa: F401

_SUBMODULES = (
    "common", "sources", "helm", "reconcile", "report", "execute",
    "compose", "queue_cleanup", "cli",
)
_loaded: list[types.ModuleType] = []
for _mod_name in _SUBMODULES:
    _loaded.append(importlib.import_module(f"{__name__}.{_mod_name}"))


def __getattr__(name: str):
    for _mod in _loaded:
        if name in _mod.__dict__:
            return _mod.__dict__[name]
    raise AttributeError(name)


class _FacadeModule(types.ModuleType):
    """旧模块属性打桩兼容：写/删属性传播到所有子模块全局。"""

    def __setattr__(self, name: str, value) -> None:
        if name.startswith("__") or name in _SUBMODULES or name in (
                "pane_audit", "compose_prune", "queue_cleanup", "cli", "pa"):
            super().__setattr__(name, value)
            return
        for _mod in _loaded:
            _mod.__dict__[name] = value
        super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        if name.startswith("__") or name in _SUBMODULES or name in (
                "pane_audit", "compose_prune", "queue_cleanup", "cli", "pa"):
            super().__delattr__(name)
            return
        for _mod in _loaded:
            _mod.__dict__.pop(name, None)
        if name in self.__dict__:
            super().__delattr__(name)


sys.modules[__name__].__class__ = _FacadeModule
