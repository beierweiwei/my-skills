"""dispatch 域：Agent 生命周期与工位变更（唯一入口）。

实现按职责拆分为同包模块；本文件为包 facade：按名查找并兼容旧模块对象的
属性打桩语义（写属性/删属性传播到全部子模块全局，保持改造前单模块行为）。
"""

from __future__ import annotations

import importlib
import sys
import types

from ..core import approvals as _approvals  # noqa: F401
from ..core import capacity as crew_capacity  # noqa: F401
from ..core import config as crew_config  # noqa: F401
from ..core import gitops as crew_gitops  # noqa: F401
from ..core import (
    helm_agent_name,  # noqa: F401
    herdr_cli,  # noqa: F401
)
from ..core import identity as crew_identity  # noqa: F401
from ..core import prompt_adapters as crew_prompt_adapters  # noqa: F401
from ..core import prompt_box as crew_prompt_box  # noqa: F401
from ..core import taskclass as crew_taskclass  # noqa: F401
from ..core import taskstate as crew_taskstate  # noqa: F401
from ..core import util as crew_util  # noqa: F401
from ..core.paths import CrewPathsError, crew_dir, peer_inbox  # noqa: F401
from ..core.template_include import IncludeError, expand_includes  # noqa: F401
from . import (  # noqa: F401
    claude,
    cli,
    close,
    compose,
    ctx,
    dedupe,
    deliver,
    guards,
    herdr,
    model,
    notify,
    pane,
    prompt,
    prompt_queue,
    reuse,
    roles,
    start,
    state,
    status,
    tab,
    worktree,
)
from . import list as list_cmd  # noqa: F401

_SUBMODULES = (
    "base", "roles", "compose", "ctx", "herdr", "worktree", "state", "deliver",
    "prompt_queue", "start", "guards", "prompt", "notify", "close", "status",
    "list", "tab", "pane", "reuse", "cli", "dedupe", "claude", "model",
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


# 兼容：旧 dispatch 运行期 `import crew_wake_dispatch` 的模块身份（测试按 sys.modules 打桩）
from ..core import notify as _wake_notify  # noqa: E402

sys.modules.setdefault("crew_wake_dispatch", _wake_notify)
sys.modules[__name__].__class__ = _FacadeModule
