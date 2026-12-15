"""pane-audit：工位/tab 巡检规则、执行与 CLI（pane_audit 包 facade）。"""

from __future__ import annotations

import importlib
import sys
import types

from . import actions, checks, cli, common, flows, helm  # noqa: F401

_SUBMODULES = ("common", "flows", "helm", "checks", "actions", "cli")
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
        if name.startswith("__") or name in _SUBMODULES:
            super().__setattr__(name, value)
            return
        for _mod in _loaded:
            _mod.__dict__[name] = value
        super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        if name.startswith("__") or name in _SUBMODULES:
            super().__delattr__(name)
            return
        for _mod in _loaded:
            _mod.__dict__.pop(name, None)
        if name in self.__dict__:
            super().__delattr__(name)


sys.modules[__name__].__class__ = _FacadeModule
