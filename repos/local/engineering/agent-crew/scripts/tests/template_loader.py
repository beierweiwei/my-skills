"""测试辅助：按组合规则展开角色模板中的 `{{include:...}}`（S14b）。

技能源模板的共享正文放在 `templates/agents/_shared/`；测试读取模板内容时
应先展开 include，才能断言渲染前后的规则正文。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
INCLUDE_RE = re.compile(
    r"^\{\{include:(?P<path>[^{}\n]+)\}\}[ \t]*$", re.MULTILINE)


def expand_includes(text: str, root: Path = ROOT) -> str:
    """展开文本中的 include 行；缺失文件抛 FileNotFoundError。"""
    def replace(match: re.Match) -> str:
        target = (Path(root) / match.group("path").strip()).resolve()
        if not target.is_file():
            raise FileNotFoundError(str(target))
        return expand_includes(
            target.read_text(encoding="utf-8").rstrip("\n"), root)

    return INCLUDE_RE.sub(replace, text)


def read_template(rel: str, root: Path = ROOT) -> str:
    """读取模板文件并展开 include；rel 为相对技能根的路径。"""
    return expand_includes((Path(root) / rel).read_text(encoding="utf-8"), root)
