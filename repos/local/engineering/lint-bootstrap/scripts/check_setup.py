#!/usr/bin/env python3
"""检查 .lint-bootstrap.json 记录的工具与配置是否仍然存在，报告漂移。只读。"""
import argparse
import json
import os
import shutil
import sys

BASE_CMD = {"npx": "npx", "pnpm": "pnpm", "yarn": "yarn", "npm": "npm",
            "uv": "uv", "go": "go", "cargo": "cargo", "dotnet": "dotnet",
            "bundle": "bundle", "composer": "composer", "python3": "python3"}


def check(root, record):
    issues, checked = [], []
    for tool in record.get("tools", []):
        name = tool.get("name", "?")
        cfg = tool.get("config")
        cmd = tool.get("command", "")
        checked.append(name)
        if cfg and not os.path.exists(os.path.join(root, cfg)):
            issues.append({"tool": name, "issue": "配置文件缺失", "detail": cfg})
        first = cmd.split()[0] if cmd else ""
        exe = BASE_CMD.get(first, first)
        if exe and not shutil.which(exe):
            issues.append({"tool": name, "issue": "命令不可用", "detail": exe})
    for lang in record.get("languages", []):
        if not any(t.get("language") == lang for t in record.get("tools", [])):
            issues.append({"tool": "-", "issue": "语言未配置工具", "detail": lang})
    return {"checked": checked, "issues": issues}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", nargs="?", default=".")
    ap.add_argument("--record", default=".lint-bootstrap.json")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    path = os.path.join(args.root, args.record)
    if not os.path.exists(path):
        print(f"未找到 {path}；先按 SKILL 步骤 7 写基线记录。", file=sys.stderr)
        return 2
    with open(path, encoding="utf-8") as fh:
        record = json.load(fh)
    result = check(args.root, record)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("已检查:", ", ".join(result["checked"]) or "无")
        if not result["issues"]:
            print("状态: 无漂移")
        for issue in result["issues"]:
            print(f"- [{issue['tool']}] {issue['issue']}: {issue['detail']}")
    return 1 if result["issues"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
