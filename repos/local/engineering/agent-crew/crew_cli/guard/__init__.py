"""guard 域：值守、唤醒、交接与 watch/night/events/watchdog。

实现按职责拆分为同包模块；本文件为包 facade：按名查找并兼容旧单模块对象的
属性打桩语义（写属性/删属性传播到全部子模块全局，保持改造前单模块行为）。
"""

from __future__ import annotations

import importlib
import sys
import types

_SUBMODULES = (
    "constants", "helpers", "config", "parsing", "runtime", "engine",
    "observe", "worker_signals", "wake_receipt", "handoff", "ctx_state",
    "handoff_flow", "selfclean", "signals", "maintenance", "content_gate",
    "loop", "wake_gate", "handoff_snapshot", "handoff_model", "handoff_cli",
    "rules", "wake_digest", "workers", "watch", "nightguard", "events",
    "watchdog", "cli", "wake_engine", "wake_content", "wake_main",
    "wake_edge", "wake_unconsumed", "wake_stall", "wake_nightguard",
    "wake_crewmsg", "progress_patrol",
)
_loaded: list[types.ModuleType] = []
for _mod_name in _SUBMODULES:
    _loaded.append(importlib.import_module(f"{__name__}.{_mod_name}"))

# 旧 scripts 模块名（过渡期 import 兼容；测试按 sys.modules 打桩同样生效）
_ALIASES = {
    "crew_wake": "wake_engine",
    "crew_wake_content": "wake_content",
    "crew_wake_main": "wake_main",
    "crew_wake_edge": "wake_edge",
    "crew_wake_unconsumed": "wake_unconsumed",
    "crew_wake_stall": "wake_stall",
    "crew_wake_nightguard": "wake_nightguard",
    "crew_wake_crewmsg": "wake_crewmsg",
}
for _old, _new in _ALIASES.items():
    sys.modules.setdefault(_old, sys.modules[f"{__name__}.{_new}"])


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
