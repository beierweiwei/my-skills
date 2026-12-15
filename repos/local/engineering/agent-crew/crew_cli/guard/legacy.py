"""未迁移域临时适配：按路径加载旧 scripts 模块函数（不使用子进程）。

T268 过渡实现：`plan-status` / `crew-msg` / `crew-reaper` 尚未迁入 `crew_cli`，
guard 仍复用其既有模块函数（单一实现，不复制业务逻辑）。对应域按 proposal §7
迁入包后，本适配删除，改为包内相对导入。
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import sys
from pathlib import Path

_CACHE: dict[str, object] = {}


def _candidate_roots(root: Path | None) -> list[Path]:
    roots: list[Path] = []
    if root is not None:
        resolved = Path(root).expanduser().resolve()
        roots.extend([resolved, *resolved.parents])
    cwd = Path.cwd().resolve()
    roots.extend([cwd, *cwd.parents])
    # 技能源布局：crew_cli/guard/legacy.py -> <skill root>/scripts
    pkg_root = Path(__file__).resolve().parents[2]
    roots.append(pkg_root)
    seen: set[Path] = set()
    out: list[Path] = []
    for base in roots:
        if base in seen:
            continue
        seen.add(base)
        out.append(base / "scripts")
    return out


def _skill_root_from_config(base: Path) -> Path | None:
    for rel in (".crew/orchestration.json", ".planning/orchestration.json"):
        cfg_path = base / rel
        if not cfg_path.is_file():
            continue
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        skill_root = data.get("skillRoot") if isinstance(data, dict) else None
        if isinstance(skill_root, str) and skill_root.strip():
            return Path(skill_root).expanduser() / "scripts"
    return None


def find_script(filename: str, root: Path | None = None) -> Path | None:
    """定位尚未迁移的旧脚本：项目/技能源 `scripts/` 与配置 skillRoot。"""
    checked: list[Path] = []
    for scripts_dir in _candidate_roots(root):
        checked.append(scripts_dir)
        cand = scripts_dir / filename
        if cand.is_file():
            return cand
    for base in [*([Path(root).expanduser().resolve()] if root else []),
                 Path.cwd().resolve(),
                 Path(__file__).resolve().parents[2]]:
        for parent in [base, *base.parents]:
            sdir = _skill_root_from_config(parent)
            if sdir is None:
                continue
            checked.append(sdir)
            cand = sdir / filename
            if cand.is_file():
                return cand
    return None


# shortcut: T268 过渡薄适配——未搬域（reaper/plan/receipts）迁入包后删除，勿新增重复实现。
def load_scripts_module(name: str, filename: str, root: Path | None = None):
    """按文件名加载旧 scripts 模块（缓存），供未搬域函数复用。"""
    cached = _CACHE.get(name)
    if cached is not None:
        return cached
    path = find_script(filename, root)
    if path is None:
        raise ImportError(f"未找到旧脚本 scripts/{filename}")
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    if spec is None:
        raise ImportError(f"无法加载旧脚本 {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    _CACHE[name] = module
    return module


def run_main_capture(module, argv: list[str]) -> tuple[int, str, str]:
    """进程内调用旧 CLI main(argv)，捕获 stdout/stderr 与退出码（等价子进程语义）。"""
    import contextlib
    import io
    import traceback

    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = int(module.main(argv))
    except SystemExit as exc:
        code = exc.code
        rc = code if isinstance(code, int) else (0 if code is None else 1)
    except Exception:  # noqa: BLE001 - 与子进程非 0 退出等价
        err.write(traceback.format_exc())
        rc = 1
    return rc, out.getvalue(), err.getvalue()
