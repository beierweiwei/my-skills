"""worktree 域：worktree-watch 的公共基础、检查、清理与 CLI。"""

from __future__ import annotations

import sys
import types

from ...core.worktree_common import (  # noqa: F401
    branch_name,
    cross_repo_error,
    load_sidecar,
    parse_worktrees,
    prune_sidecar_entries,
    repo_key_of,
    save_sidecar,
    sidecar_entries,
    sidecar_path,
)
from . import cleanup, cli, herdr, status

_SUBMODULES = ("herdr", "status", "cleanup", "cli")
_loaded: list[types.ModuleType] = [herdr, status, cleanup, cli]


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
