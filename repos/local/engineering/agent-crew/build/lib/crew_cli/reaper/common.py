"""crew reaper 公共基础：错误类型与 pane-audit 模块引用。"""

from __future__ import annotations

from . import pane_audit as pa


class ReaperError(RuntimeError):
    """参数/取数/解析错误；main 捕获后返回 1。"""


def _load_pane_audit():
    """复用 pane-audit 的 snapshot 归一、总舵识别与空 pane 探针。"""
    return pa
