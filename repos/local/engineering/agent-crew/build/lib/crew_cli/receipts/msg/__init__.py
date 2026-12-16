"""receipts.msg 域：回执通道（write/ls/read/push/ack/todo/digest/compliance/archive/cleanup）。

实现按职责拆分为同包模块；本文件为包 facade：按名查找并兼容旧单模块对象的
属性打桩语义（写属性/删属性传播到全部子模块全局，保持改造前单模块行为）。
"""

from __future__ import annotations

import importlib
import sys
import types

_SUBMODULES = (
    "common", "store", "notify", "deliver", "write", "compliance", "inbox",
    "maintenance", "cli",
)
_loaded: list[types.ModuleType] = []
for _mod_name in _SUBMODULES:
    _loaded.append(importlib.import_module(f"{__name__}.{_mod_name}"))

_MISSING = object()
_PATCH_SAVED: dict = {}


def __getattr__(name: str):
    for _mod in _loaded:
        if name in _mod.__dict__:
            return _mod.__dict__[name]
    raise AttributeError(name)


def __dir__() -> list[str]:
    names: set[str] = set(globals())
    for _mod in _loaded:
        names.update(_mod.__dict__)
    return sorted(name for name in names if not name.startswith("__"))


class _FacadeModule(types.ModuleType):
    """旧模块属性打桩兼容：写/删属性传播到所有含该名字的子模块全局。"""

    def __getattribute__(self, name: str):
        if not (name.startswith("__") and name.endswith("__")):
            d = object.__getattribute__(self, "__dict__")
            loaded = d.get("_loaded") or []
            if name not in d.get("_SPECIAL_NAMES", ()):
                for mod in loaded:
                    if name in mod.__dict__:
                        return mod.__dict__[name]
        return object.__getattribute__(self, name)

    def __setattr__(self, name: str, value) -> None:
        if name.startswith("__") or name in ("_SUBMODULES", "_loaded", "_MISSING", "_PATCH_SAVED"):
            super().__setattr__(name, value)
            return
        targets = [_mod for _mod in _loaded if name in _mod.__dict__]
        if not targets:
            super().__setattr__(name, value)
            return
        if name not in _PATCH_SAVED:
            _PATCH_SAVED[name] = {
                _mod: _mod.__dict__.get(name, _MISSING) for _mod in targets}
        for _mod in targets:
            _mod.__dict__[name] = value

    def __delattr__(self, name: str) -> None:
        if name.startswith("__") or name in ("_SUBMODULES", "_loaded", "_MISSING", "_PATCH_SAVED"):
            super().__delattr__(name)
            return
        saved = _PATCH_SAVED.pop(name, None)
        if saved is not None:
            for _mod, _orig in saved.items():
                if _orig is _MISSING:
                    _mod.__dict__.pop(name, None)
                else:
                    _mod.__dict__[name] = _orig
            if name in self.__dict__:
                super().__delattr__(name)
            return
        for _mod in _loaded:
            _mod.__dict__.pop(name, None)
        if name in self.__dict__:
            super().__delattr__(name)


sys.modules[__name__].__class__ = _FacadeModule
