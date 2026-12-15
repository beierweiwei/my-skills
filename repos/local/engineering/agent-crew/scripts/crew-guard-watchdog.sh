#!/usr/bin/env bash
# crew-guard-watchdog.sh — 兼容薄委托：实现已迁至 crew_cli.guard.watchdog（T268 P2）；参数/输出/退出码不变。
# P4/P5 删除旧入口。

set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PKG_ROOT=""
for cand in "$SCRIPT_DIR/.." "$PWD"; do
    if [ -f "$cand/crew_cli/guard/watchdog.py" ]; then
        PKG_ROOT="$cand"
        break
    fi
done
if [ -z "$PKG_ROOT" ]; then
    echo "watchdog: 找不到 crew_cli 包（请使用已安装的 crew guard watchdog）" >&2
    exit 1
fi

if [ -f "$SCRIPT_DIR/crew-guard.py" ]; then
    export CREW_GUARD_WATCHDOG_GUARD="$SCRIPT_DIR/crew-guard.py"
fi
if [ -n "${PYTHONPATH:-}" ]; then
    export PYTHONPATH="$PKG_ROOT:$PYTHONPATH"
else
    export PYTHONPATH="$PKG_ROOT"
fi
exec python3 -c 'import sys; from crew_cli.guard.watchdog import main; raise SystemExit(main())' "$@"
