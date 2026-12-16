"""多模块域的旧单模块属性打桩兼容底座（T272 P2 ops 域）。

子模块按职责拆分后，外部测试/薄委托仍按旧单模块方式读写属性；本模块提供
统一的 facade 装配：按名查找子模块全局，写/删属性传播到全部含该名字的
子模块并可在撤销时恢复原值。
"""

from __future__ import annotations

import importlib
import sys
import types

_MISSING = object()


def install_facade(package_name: str, submodules: tuple[str, ...],  # noqa: C901
                   preferred: dict[str, str] | None = None) -> None:
    prefs = preferred or {}
    loaded = [importlib.import_module(f"{package_name}.{name}")
              for name in submodules]
    by_name = {mod.__name__.rsplit(".", 1)[-1]: mod for mod in loaded}
    saved: dict[str, dict] = {}

    class _FacadeModule(types.ModuleType):
        def __getattribute__(self, name: str):
            if not (name.startswith("__") and name.endswith("__")):
                pref = prefs.get(name)
                if pref is not None:
                    mod = by_name[pref]
                    if name in mod.__dict__:
                        return mod.__dict__[name]
                for mod in loaded:
                    if name in mod.__dict__:
                        return mod.__dict__[name]
            return object.__getattribute__(self, name)

        def __getattr__(self, name: str):
            for mod in loaded:
                if name in mod.__dict__:
                    return mod.__dict__[name]
            raise AttributeError(name)

        def __setattr__(self, name: str, value) -> None:
            if name.startswith("__"):
                super().__setattr__(name, value)
                return
            pref = prefs.get(name)
            if pref is not None:
                mod = by_name[pref]
                targets = [mod] if name in mod.__dict__ else []
            else:
                targets = [mod for mod in loaded if name in mod.__dict__]
            if not targets:
                super().__setattr__(name, value)
                return
            if name not in saved:
                saved[name] = {
                    mod: mod.__dict__.get(name, _MISSING) for mod in targets}
            for mod in targets:
                mod.__dict__[name] = value

        def __delattr__(self, name: str) -> None:
            if name.startswith("__"):
                super().__delattr__(name)
                return
            originals = saved.pop(name, None)
            if originals is not None:
                for mod, original in originals.items():
                    if original is _MISSING:
                        mod.__dict__.pop(name, None)
                    else:
                        mod.__dict__[name] = original
                if name in self.__dict__:
                    super().__delattr__(name)
                return
            for mod in loaded:
                mod.__dict__.pop(name, None)
            if name in self.__dict__:
                super().__delattr__(name)

        def __dir__(self) -> list[str]:
            names: set[str] = set(object.__getattribute__(self, "__dict__"))
            for mod in loaded:
                names.update(mod.__dict__)
            return sorted(n for n in names if not n.startswith("__"))

    module = sys.modules[package_name]
    module.__class__ = _FacadeModule
    module.__dict__.update({"_loaded": loaded, "_BY_NAME": by_name,
                            "_PATCH_SAVED": saved})
