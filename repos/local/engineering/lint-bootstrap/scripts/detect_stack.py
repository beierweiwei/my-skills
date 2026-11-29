#!/usr/bin/env python3
"""只读探测仓库语言、清单文件、包管理器与已有 lint 配置。不执行任何安装或命令。"""
import argparse
import json
import os
import sys
from collections import Counter

IGNORE_DIRS = {
    ".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build",
    "target", ".next", ".nuxt", "coverage", ".cache", ".tox", ".mypy_cache",
    ".ruff_cache", ".pytest_cache", ".idea", ".vscode", "vendor",
}
EXT_LANG = {
    ".ts": "typescript", ".tsx": "typescript", ".js": "javascript",
    ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".py": "python", ".go": "go", ".rs": "rust",
    ".java": "java", ".kt": "kotlin", ".kts": "kotlin",
    ".cs": "csharp", ".php": "php", ".rb": "ruby", ".swift": "swift",
    ".vue": "vue", ".svelte": "svelte", ".sql": "sql",
}
MANIFESTS = {
    "package.json": "node", "pyproject.toml": "python",
    "requirements.txt": "python", "setup.py": "python", "Pipfile": "python",
    "go.mod": "go", "Cargo.toml": "rust",
    "pom.xml": "java", "build.gradle": "java", "build.gradle.kts": "java",
    "composer.json": "php", "Gemfile": "ruby", "*.csproj": "csharp",
}
LINT_CONFIGS = {
    "biome.json": "biome", "biome.jsonc": "biome",
    "eslint.config.js": "eslint", "eslint.config.mjs": "eslint",
    "eslint.config.cjs": "eslint", ".eslintrc": "eslint",
    ".eslintrc.json": "eslint", ".eslintrc.js": "eslint",
    "ruff.toml": "ruff", ".ruff.toml": "ruff",
    ".golangci.yml": "golangci-lint", ".golangci.yaml": "golangci-lint",
    "clippy.toml": "clippy", ".clippy.toml": "clippy",
    "checkstyle.xml": "checkstyle", "pmd.xml": "pmd", ".rubocop.yml": "rubocop",
    ".jscpd.json": "jscpd", "phpcs.xml": "phpcs", "phpstan.neon": "phpstan",
}
PACKAGE_MANAGERS = [
    ("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"),
    ("package-lock.json", "npm"), ("bun.lockb", "bun"),
    ("uv.lock", "uv"), ("poetry.lock", "poetry"), ("Pipfile.lock", "pipenv"),
    ("requirements.txt", "pip"), ("Cargo.lock", "cargo"), ("go.sum", "go"),
    ("pom.xml", "maven"), ("gradlew", "gradle"),
    ("composer.lock", "composer"), ("Gemfile.lock", "bundler"),
]


def scan(root, max_files):
    lang = Counter()
    manifests, linters, pms = [], [], []
    src_dirs, test_dirs = set(), set()
    files = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in IGNORE_DIRS]
        rel_dir = os.path.relpath(dirpath, root)
        for fn in filenames:
            files += 1
            if files > max_files:
                return {"error": f"超过文件上限 {max_files}，请用 --max-files 调大或缩小范围"}
            ext = os.path.splitext(fn)[1].lower()
            if ext in EXT_LANG:
                lang[EXT_LANG[ext]] += 1
                if rel_dir != ".":
                    low = rel_dir.lower()
                    if any(k in low for k in ("test", "spec", "__tests__")):
                        test_dirs.add(rel_dir)
                    else:
                        src_dirs.add(rel_dir)
            if fn in MANIFESTS:
                manifests.append(os.path.join(rel_dir, fn) if rel_dir != "." else fn)
            if fn.endswith(".csproj"):
                manifests.append(os.path.join(rel_dir, fn) if rel_dir != "." else fn)
            if fn in LINT_CONFIGS:
                linters.append({"file": os.path.join(rel_dir, fn) if rel_dir != "." else fn,
                                "tool": LINT_CONFIGS[fn]})
            for lock, pm in PACKAGE_MANAGERS:
                if fn == lock:
                    pms.append({"file": os.path.join(rel_dir, fn) if rel_dir != "." else fn,
                                "manager": pm})
    return {
        "root": os.path.abspath(root),
        "file_count": files,
        "languages": [{"name": k, "files": v} for k, v in lang.most_common()],
        "manifests": sorted(set(manifests)),
        "package_managers": pms,
        "existing_linters": linters,
        "source_dirs": sorted(src_dirs)[:50],
        "test_dirs": sorted(test_dirs)[:50],
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", nargs="?", default=".")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--max-files", type=int, default=200000)
    args = ap.parse_args()
    if not os.path.isdir(args.root):
        print(f"不是目录: {args.root}", file=sys.stderr)
        return 2
    result = scan(args.root, args.max_files)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if "error" in result:
            print(result["error"], file=sys.stderr)
            return 1
        print(f"根目录: {result['root']}  文件数: {result['file_count']}")
        print("语言:", ", ".join(f"{x['name']}({x['files']})" for x in result["languages"]) or "未识别")
        print("清单:", ", ".join(result["manifests"]) or "无")
        print("包管理器:", ", ".join(f"{x['manager']}" for x in result["package_managers"]) or "无")
        print("已有 linter:", ", ".join(f"{x['tool']}({x['file']})" for x in result["existing_linters"]) or "无")
        print("源码目录:", ", ".join(result["source_dirs"]) or "无")
        print("测试目录:", ", ".join(result["test_dirs"]) or "无")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
