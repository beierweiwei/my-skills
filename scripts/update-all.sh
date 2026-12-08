#!/usr/bin/env bash
set -uo pipefail

# 一步完成：先更新技能库（update-skills.sh），成功后安装到已装 Agent（install-skills.sh）。
# T211：更新失败默认非零退出并打印 FAIL 汇总；回退本地缓存必须显式
# --allow-cache-fallback，且标注缓存版本；安装后逐技能核对版本，不一致即失败。
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
UPDATE_ARGS=()
INSTALL_ARGS=()
PICK_SKILLS=()
OFFLINE=0
ALLOW_CACHE_FALLBACK=0

usage() {
  cat <<'EOF'
用法: update-all.sh [update 选项] [install 选项]

先运行 update-skills.sh 更新技能库，成功后运行 install-skills.sh 安装到已装 Agent。

update 选项:
  --proxy URL          git 代理（默认 http://127.0.0.1:7890）
  --no-proxy           直连，不使用代理
  --offline            跳过技能库更新，直接用当前本地库安装（代理不可用且只需本地已有技能时用）
  --allow-cache-fallback
                       更新失败时允许回退到本地缓存安装（默认关闭）。
                       仅当带 --skill 且所请求技能在本地库可解析时生效；输出会标注
                       缓存版本，退出码取安装结果，可能落后远端，网络恢复后建议重跑。

默认行为：任一更新失败立即非零退出并打印 FAIL 汇总，不自动回退安装。

install 选项（原样传给 install-skills.sh）:
  --skill A,B          只安装指定技能
  --layer LAYER        只安装指定层
  --agent A,B          只安装到指定 Agent
  --all                安装除 deprecated 外的全部层
  --list               列出技能与各目标目录的安装状态
  --dest DIR           只安装到指定目录
  --dry-run            只预览安装，不写入
  --skip-setup         跳过技能自带的自举脚本
  -h, --help           显示本帮助

示例:
  bash scripts/update-all.sh
  bash scripts/update-all.sh --no-proxy --agent qoder-cn
  bash scripts/update-all.sh --skip-setup --dry-run
  bash scripts/update-all.sh --offline --skill agent-crew --agent qoder-cn
  bash scripts/update-all.sh --allow-cache-fallback --skill agent-crew --agent qoder-cn
EOF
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
    --skill)
      (($# >= 2)) || { usage >&2; exit 2; }
      INSTALL_ARGS+=("$1" "$2")
      IFS=',' read -r -a _names <<< "$2"
      PICK_SKILLS+=("${_names[@]}")
      shift 2 ;;
    -h|--help)
      usage; exit 0 ;;
    *)
      INSTALL_ARGS+=("$1"); shift ;;
  esac
done

# 技能在本地库中可用：skills/<layer>/<name>/SKILL.md 经符号链接可解析
skill_md_path() {
  find -L "$ROOT/skills" -mindepth 3 -maxdepth 3 -name SKILL.md \
    -path "*/$1/SKILL.md" -print -quit 2>/dev/null
}

skill_available() {
  [[ -n "$(skill_md_path "$1")" ]]
}

# 读取 SKILL.md frontmatter 的 version（无则返回空串）
skill_version_of() {
  local md="$1"
  [[ -f "$md" ]] || { printf ''; return 0; }
  sed -n 's/^version:[[:space:]]*//p' "$md" | head -n 1 | tr -d "\"'"
}

# 回退时逐技能标注本地缓存版本（用户必须能看到装的是哪一版）
print_cache_versions() {
  local name md ver
  for name in "${PICK_SKILLS[@]}"; do
    [[ -n "$name" ]] || continue
    md="$(skill_md_path "$name")"
    ver="$(skill_version_of "$md")"
    printf 'CACHE: %s 本地缓存版本=%s（可能落后远端）\n' \
      "$name" "${ver:-未知}" >&2
  done
}

# 仅 scoped（带 --skill）且所请求技能全部本地可解析时才允许回退
fallback_eligible() {
  ((${#PICK_SKILLS[@]})) || return 1
  local name seen=0
  for name in "${PICK_SKILLS[@]}"; do
    [[ -n "$name" ]] || continue
    seen=1
    skill_available "$name" || return 1
  done
  ((seen))
}

run_update() {
  if ((${#UPDATE_ARGS[@]})); then
    bash "$ROOT/scripts/update-skills.sh" "${UPDATE_ARGS[@]}"
  else
    bash "$ROOT/scripts/update-skills.sh"
  fi
}

run_install() {
  local log="$1" rc
  if ((${#INSTALL_ARGS[@]})); then
    bash "$ROOT/scripts/install-skills.sh" "${INSTALL_ARGS[@]}" 2>&1 | tee "$log"
    rc=${PIPESTATUS[0]}
  else
    bash "$ROOT/scripts/install-skills.sh" 2>&1 | tee "$log"
    rc=${PIPESTATUS[0]}
  fi
  return "$rc"
}

# 安装后逐技能核版本：解析 install 输出的目标目录 + 技能行，比对库内版本与
# 实际落地 SKILL.md 版本；任一不一致即失败（不静默跳过）。
verify_installed_versions() {
  local log="$1" dest="" line rel layer name expected actual
  local mismatch=0 verified=0
  while IFS= read -r line; do
    line="${line%$'\r'}"
    case "$line" in
      "→ "*)
        dest="${line#→ }" ;;
      "  + "*)
        rel="${line#  + }"
        [[ "$rel" == */* ]] || continue
        layer="${rel%%/*}"
        name="${rel#*/}"
        expected="$(skill_version_of "$(skill_md_path "$name")")"
        actual="$(skill_version_of "$dest/$name/SKILL.md")"
        if [[ -z "$expected" || -z "$actual" ]]; then
          printf 'WARN: 无法核版本 %s/%s（期望=%s 实际=%s），跳过\n' \
            "$layer" "$name" "${expected:-未知}" "${actual:-未知}" >&2
          continue
        fi
        verified=$((verified + 1))
        if [[ "$expected" != "$actual" ]]; then
          printf 'FAIL: 版本不一致 %s/%s 期望=%s 实际=%s\n' \
            "$layer" "$name" "$expected" "$actual" >&2
          mismatch=1
        else
          printf 'OK: %s/%s v%s\n' "$layer" "$name" "$actual"
        fi
        ;;
    esac
  done < "$log"
  ((mismatch)) && return 1
  printf '版本核验通过：%d 项\n' "$verified"
  return 0
}

update_log="$(mktemp)"
install_log="$(mktemp)"
trap 'rm -f "$update_log" "$install_log"' EXIT

if ((OFFLINE)); then
  printf '== 离线模式：跳过技能库更新，直接用当前本地库安装 ==\n'
  run_install "$install_log"
  rc=$?
  ((rc == 0)) && { verify_installed_versions "$install_log" || rc=1; }
  exit "$rc"
fi

printf '== 1/2 更新技能库 ==\n'
run_update 2>&1 | tee "$update_log"
status=${PIPESTATUS[0]}
if ((status != 0)); then
  printf 'FAIL: 技能库更新失败（rc=%d）\n' "$status" >&2
  fail_line="$(sed -n 's/^Completed with failures: //p' "$update_log" | tail -n 1)"
  if [[ -n "$fail_line" ]]; then
    read -r -a _fails <<< "$fail_line"
    for item in "${_fails[@]}"; do
      if ((ALLOW_CACHE_FALLBACK)); then
        printf 'FAIL: %s（更新/链接失败；回退见下）\n' "$item" >&2
      else
        printf 'FAIL: %s（更新/链接失败；未回退）\n' "$item" >&2
      fi
    done
  else
    printf 'FAIL: 详见上方 update 输出；未回退\n' >&2
  fi
  if ((ALLOW_CACHE_FALLBACK)); then
    if fallback_eligible; then
      printf 'WARN: --allow-cache-fallback 已启用：使用本地缓存安装，可能落后远端（网络恢复后请重跑）\n' >&2
      print_cache_versions
      run_install "$install_log"
      rc=$?
      ((rc == 0)) && { verify_installed_versions "$install_log" || rc=1; }
      exit "$rc"
    fi
    printf 'FAIL: --allow-cache-fallback 不可用：需带 --skill 且所请求技能全部在本地缓存中；未回退\n' >&2
  fi
  printf '下一步：检查代理后重试（--proxy URL 或 --no-proxy）；仅需安装本地已有技能时用: bash scripts/update-all.sh --offline --skill <技能名>\n' >&2
  exit "$status"
fi

printf '\n== 2/2 安装到已装 Agent ==\n'
run_install "$install_log"
rc=$?
((rc == 0)) && { verify_installed_versions "$install_log" || rc=1; }
exit "$rc"
