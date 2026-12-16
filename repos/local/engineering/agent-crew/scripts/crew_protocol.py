#!/usr/bin/env python3
"""crew_protocol 薄委托：实现位于 crew_cli.core.protocol + crew_cli.receipts.protocol（T271 P2）。"""


from __future__ import annotations

import json
import sys
import types
from pathlib import Path

sys.dont_write_bytecode = True


def _locate_pkg_root() -> Path | None:
    """定位 crew_cli 包根：技能源布局、cwd 向上、项目配置 skillRoot。"""
    def _ok(cand: Path | None) -> Path | None:
        if cand is not None and (cand / "crew_cli" / "receipts" / "__init__.py").is_file():
            return cand.resolve()
        return None

    here = Path(__file__).resolve()
    found = _ok(here.parent.parent)
    if found is not None:
        return found
    cwd = Path.cwd().resolve()
    for cand in (cwd, *cwd.parents):
        found = _ok(cand)
        if found is not None:
            return found
    for base in (cwd, *cwd.parents):
        for rel in (".crew/orchestration.json", ".planning/orchestration.json"):
            cfg_path = base / rel
            if not cfg_path.is_file():
                continue
            try:
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            skill_root = cfg.get("skillRoot") if isinstance(cfg, dict) else None
            if isinstance(skill_root, str) and skill_root.strip():
                found = _ok(Path(skill_root).expanduser())
                if found is not None:
                    return found
    return None


_ROOT = _locate_pkg_root()
if _ROOT is not None and str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from crew_cli.receipts import protocol as _rec  # noqa: E402
from crew_cli.core import protocol as _core  # noqa: E402


class _Combined:
    """组合两个包内模块，保持旧单模块属性读写/打桩语义（P4/P5 删除）。"""

    def __getattr__(self, name):
        for mod in (_rec, _core):
            if name in mod.__dict__:
                return mod.__dict__[name]
        raise AttributeError(name)

    def __setattr__(self, name, value):
        if name.startswith("__"):
            object.__setattr__(self, name, value)
            return
        hit = False
        for mod in (_rec, _core):
            if name in mod.__dict__:
                mod.__dict__[name] = value
                hit = True
        if not hit:
            object.__setattr__(self, name, value)

    def __delattr__(self, name):
        for mod in (_rec, _core):
            mod.__dict__.pop(name, None)
        if name in self.__dict__:
            object.__delattr__(self, name)

    def __dir__(self):
        names = set(self.__dict__)
        for mod in (_rec, _core):
            names.update(k for k in mod.__dict__ if not k.startswith("__"))
        return sorted(names)


_impl = _Combined()


def __getattr__(name):
    return getattr(_impl, name)


def __dir__():
    return sorted(set(globals()) | set(dir(_impl)))


class _CompatModule(types.ModuleType):
    def __getattr__(self, name):
        return getattr(_impl, name)

    def __setattr__(self, name, value):
        if name.startswith("__") and name.endswith("__"):
            super().__setattr__(name, value)
            return
        setattr(_impl, name, value)

    def __delattr__(self, name):
        if name.startswith("__") and name.endswith("__"):
            super().__delattr__(name)
            return
        delattr(_impl, name)


if __name__ != "__main__":
    _self = sys.modules.get(__name__)
    if (_self is not None and type(_self) is types.ModuleType
            and Path(getattr(_self, "__file__", "")).resolve() == Path(__file__).resolve()):
        _self.__class__ = _CompatModule
