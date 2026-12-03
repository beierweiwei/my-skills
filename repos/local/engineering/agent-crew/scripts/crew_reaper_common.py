#!/usr/bin/env python3
"""crew-reaper 公共基础：错误类型与 pane-audit 模块加载（T167 拆分）。

本模块只保留跨层共享、无业务副作用的基础能力；pane-audit 是 pane/tab 语义
（快照归一、总舵识别、空闲探针、白名单）的唯一实现，这里只负责加载。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # 不在项目 scripts/ 留 __pycache__
sys.path.insert(0, str(Path(__file__).resolve().parent))


class ReaperError(RuntimeError):
    """参数/取数/解析错误；main 捕获后返回 1。"""


def _load_pane_audit():
    """复用 pane-audit 的 snapshot 归一、总舵识别与空 pane 探针（只读写同一语义）。"""
    path = Path(__file__).resolve().with_name("pane-audit.py")
    spec = importlib.util.spec_from_file_location("pane_audit_shared", path)
    if spec is None or spec.loader is None:  # pragma: no cover - 安装损坏才触发
        raise ImportError(f"无法加载 pane-audit.py：{path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("pane_audit_shared", module)
    spec.loader.exec_module(module)
    return module


pa = _load_pane_audit()
