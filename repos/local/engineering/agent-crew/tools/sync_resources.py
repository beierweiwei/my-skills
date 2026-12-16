#!/usr/bin/env python3
"""构建期资源同步：把同仓技能资产复制进 `crew_cli/resources/`（同 commit 打包）。

用法：
    python3 tools/sync_resources.py [技能源根]   # 默认脚本上一级
    python3 tools/sync_resources.py --check     # 只校验是否与同仓资产一致（不一致 rc=1）
说明：运行时唯一读取点为项目技能目录（proposal §5.2–5.4）；本脚本只服务打包/发布。
"""

from __future__ import annotations

import hashlib
import shutil
import sys
from pathlib import Path

ITEMS = ("SKILL.md", "references", "templates")
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")
_KEEP = {"README.md", "__init__.py"}


def _files(src: Path, dest: Path) -> list[tuple[Path, Path]]:
    pairs: list[tuple[Path, Path]] = []
    for item in ITEMS:
        origin = src / item
        if not origin.exists():
            continue
        if origin.is_file():
            pairs.append((origin, dest / item))
            continue
        for path in sorted(origin.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                pairs.append((path, dest / path.relative_to(src)))
    return pairs


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _dest_files(dest: Path) -> set[str]:
    if not dest.is_dir():
        return set()
    out: set[str] = set()
    for path in dest.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(dest).as_posix()
        if rel in _KEEP or "__pycache__" in path.parts:
            continue
        out.add(rel)
    return out


def main(argv: list[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    check = "--check" in args
    if check:
        args.remove("--check")
    src = Path(args[0] if args else Path(__file__).resolve().parents[1]).resolve()
    dest = src / "crew_cli" / "resources"
    pairs = _files(src, dest)
    desired = {target.relative_to(dest).as_posix() for _, target in pairs}
    extra = sorted(_dest_files(dest) - desired)
    if check:
        stale = [str(target.relative_to(dest)) for origin, target in pairs
                 if not target.is_file() or _sha(origin) != _sha(target)]
        stale.extend(f"{rel}（多出）" for rel in extra)
        if stale:
            print("resources 需同步：" + "、".join(stale), file=sys.stderr)
            return 1
        print(f"resources ok ({len(pairs)} files)")
        return 0
    for origin, target in pairs:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(origin, target)
    for rel in extra:
        try:
            (dest / rel).unlink()
        except OSError:
            pass
    print(f"resources synced ({len(pairs)} files -> {dest})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
