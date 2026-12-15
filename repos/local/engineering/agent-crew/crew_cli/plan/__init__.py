"""plan 域：计划文档派生看板/摘要/交接/轮转/归档（T270 P2）。

实现按职责拆分为同包模块；本文件为包 facade：按名查找并兼容旧单模块对象的
属性打桩语义（写属性/删属性传播到全部子模块全局，保持改造前单模块行为）。
"""

from __future__ import annotations

import importlib
import sys
import types

_SUBMODULES = (
    "const", "model", "fresh", "progress", "receipts", "promises", "streams",
    "views", "handover", "rotate", "archive_done", "lint", "checks", "board",
    "digest", "archive", "backfill", "status", "cli",
)
_loaded: list[types.ModuleType] = []
for _mod_name in _SUBMODULES:
    _loaded.append(importlib.import_module(f"{__name__}.{_mod_name}"))

_BY_NAME = {mod.__name__.rsplit(".", 1)[-1]: mod for mod in _loaded}
_PREFERRED = {
    "main": "status", "build_parser": "status", "render": "status",
    "handover": "status", "digest": "status", "brief": "status",
    "streams": "streams", "rotate": "rotate", "archive_done": "archive_done",
}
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
    """旧模块属性打桩兼容：写/删属性传播到所有子模块全局。"""

    def __getattribute__(self, name: str):
        preferred = object.__getattribute__(self, "_PREFERRED").get(name)
        if preferred is not None:
            mod = object.__getattribute__(self, "_BY_NAME")[preferred]
            if name in mod.__dict__:
                return mod.__dict__[name]
        try:
            return object.__getattribute__(self, name)
        except AttributeError:
            for mod in object.__getattribute__(self, "_loaded"):
                if name in mod.__dict__:
                    return mod.__dict__[name]
            raise

    def __setattr__(self, name: str, value) -> None:
        if name.startswith("__") or name in _SUBMODULES:
            super().__setattr__(name, value)
            return
        preferred = _PREFERRED.get(name)
        if preferred is not None:
            targets = [_BY_NAME[preferred]]
        else:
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
        if name.startswith("__") or name in _SUBMODULES:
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
