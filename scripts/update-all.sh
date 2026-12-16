#!/usr/bin/env bash
set -uo pipefail

# 更新技能源并重装全局 crew CLI（uv tool install --reinstall）。
# P4 起项目技能目录不再由本脚本直接写入：各项目自行运行 `crew upgrade` 落盘。
# 旧安装参数（--skill/--layer/--agent/--all/--dest 等）已移除；目标目录由项目自治管理。
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
SKILL_SRC="$ROOT/repos/local/engineering/agent-crew"
UPDATE_ARGS=()
OFFLINE=0
ALLOW_CACHE_FALLBACK=0

usage() {
  cat <<'USAGE'
用法: update-all.sh [update 选项]

刷新技能源（update-skills.sh）后，将 agent-crew 重装为全局 CLI（uv tool install --reinstall）。
不再直接写任何项目的技能目录；各项目请运行 `crew upgrade` 对齐项目技能目录。

选项:
  --proxy URL          git 代理（默认 http://127.0.0.1:7890）
  --no-proxy           直连，不使用代理
  --offline            跳过技能源刷新，直接用当前本地技能源重装全局 CLI
  --allow-cache-fallback
                       技能源刷新失败时仍用本地当前技能源重装 CLI
  -h, --help           显示帮助

示例:
  bash scripts/update-all.sh
  bash scripts/update-all.sh --no-proxy
  bash scripts/update-all.sh --offline
USAGE
}

while (($#)); do
  case "$1" in
    --proxy)
      (($# >= 2)) || { usage >&2; exit 2; }
      UPDATE_ARGS+=("$1" "$2"); shift 2 ;;
    --no-proxy)
      UPDATE_ARGS+=("$1"); shift ;;
    --offline)
      OFFLINE=1; shift ;;
    --allow-cache-fallback)
      ALLOW_CACHE_FALLBACK=1; shift ;;
    -h|--help)
      usage; exit 0 ;;
    *)
      printf 'FAIL: 不再支持参数 %s（项目技能目录由各项目 crew upgrade 管理）\n' "$1" >&2
      usage >&2
      exit 2 ;;
  esac
done

run_update() {
  if ((${#UPDATE_ARGS[@]})); then
    bash "$ROOT/scripts/update-skills.sh" "${UPDATE_ARGS[@]}"
  else
    bash "$ROOT/scripts/update-skills.sh"
  fi
}

if ((OFFLINE)); then
  printf '== 离线模式：跳过技能源刷新，直接重装全局 CLI ==\n'
else
  printf '== 1/2 刷新技能源 ==\n'
  if ! run_update; then
    if ((ALLOW_CACHE_FALLBACK)); then
      printf 'WARN: 技能源刷新失败，--allow-cache-fallback 启用：使用本地当前技能源重装 CLI\n' >&2
    else
      printf 'FAIL: 技能源刷新失败；下一步：检查代理后重试（--proxy URL 或 --no-proxy），或 --offline 用本地源重装\n' >&2
      exit 1
    fi
  fi
fi

if [[ ! -f "$SKILL_SRC/pyproject.toml" ]]; then
  printf 'FAIL: 技能源无效（缺 pyproject.toml）：%s\n' "$SKILL_SRC" >&2
  exit 1
fi
if ! command -v uv >/dev/null 2>&1; then
  printf 'FAIL: 未找到 uv（安装：https://docs.astral.sh/uv/）\n' >&2
  exit 1
fi

printf '== 2/2 重装全局 crew CLI ==\n'
if ! uv tool install --reinstall "$SKILL_SRC"; then
  printf 'FAIL: 全局 CLI 安装失败；下一步：检查 uv 输出后重试\n' >&2
  exit 1
fi
printf 'OK: 全局 CLI 已更新；请在各项目运行 crew upgrade 对齐项目技能目录\n'
