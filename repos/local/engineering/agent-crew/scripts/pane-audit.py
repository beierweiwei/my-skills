#!/usr/bin/env python3
"""pane-audit 薄委托：实现位于 crew_cli.reaper.pane_audit（T269 P2）；参数/输出/退出码不变。

口径保持：总舵识别优先于白名单前缀（非总舵标签不误判）；helm.tabLabel 配置读取。"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

sys.dont_write_bytecode = True


def _locate_pkg_root() -> Path | None:
    """定位 crew_cli 包根：技能源布局、cwd 向上、项目配置 skillRoot。"""
    def _ok(cand: Path | None) -> Path | None:
        if cand is not None and (cand / "crew_cli" / "__init__.py").is_file():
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

from crew_cli.reaper import pane_audit as _impl


def __getattr__(name):
    """未注册模块（spec 加载）同样转发属性读取。"""
    return getattr(_impl, name)


def __dir__():
    return sorted(set(globals()) | set(dir(_impl)))


class _CompatModule(types.ModuleType):
    """旧单模块语义转发属性读写与打桩（P2 过渡薄壳，P4/P5 删除）。"""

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


if __name__ == "__main__":
    try:
        raise SystemExit(_impl.cli.main())
    except KeyboardInterrupt:
        raise SystemExit(0)
    except _impl.AuditError as exc:
        print(f"error: {exc}", file=sys.stderr, flush=True)
        raise SystemExit(1)
