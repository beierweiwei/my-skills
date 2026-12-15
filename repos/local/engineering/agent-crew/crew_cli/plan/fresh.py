"""看板源指纹与新鲜度校验（--check-fresh）。"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

from .const import BOARD_VERSION, CONFIG_REL, FINGERPRINT_RE, WRITE_HINT
from .model import Plan

# —— --check-fresh：看板源指纹（plan 内容哈希 + 配置哈希 + 生成器版本）——
# 新鲜度以内容指纹为准：只 touch 不改内容的 plan 不误报；看板缺指纹（旧版生成/手工替换）视为过期，
# 此时用 mtime 兜底列出晚于看板的 plan，保证「哪个 plan 更新」可定位。

def _sha12(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def _fingerprint_parts(plans: list[Plan], cfg: dict) -> tuple[str, str, dict[str, str]]:
    cfg_hash = _sha12(json.dumps(cfg, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    sources = {p.rel: _sha12(p.path.read_bytes()) for p in plans}
    return BOARD_VERSION, cfg_hash, sources


def fingerprint_line(plans: list[Plan], cfg: dict) -> str:
    version, cfg_hash, sources = _fingerprint_parts(plans, cfg)
    parts = [f"{version} {cfg_hash}"]
    parts += [f"{digest} {rel}" for rel, digest in sorted(sources.items())]
    return "<!-- plan-sources: " + " | ".join(parts) + " -->"


def parse_fingerprint(board_text: str) -> tuple[str, str, dict[str, str]] | None:
    for line in board_text.splitlines():
        m = FINGERPRINT_RE.match(line.strip())
        if not m:
            continue
        parts = [part for part in m.group(1).split(" | ") if part]
        head = parts[0].split(" ", 1) if parts else []
        if len(head) != 2:
            return None
        sources = {}
        for part in parts[1:]:
            digest, _, rel = part.partition(" ")
            if not rel:
                return None
            sources[rel] = digest
        return head[0], head[1], sources
    return None


def check_fresh(root: Path, cfg: dict, plans: list[Plan]) -> int:  # noqa: C901, PLR0912
    """校验派生看板是否反映当前 plan/配置；过期时列明哪个源已变化并非零退出。"""
    board_path = root / cfg["board"]["path"]
    try:
        board_rel = board_path.relative_to(root).as_posix()
    except ValueError:
        board_rel = str(board_path)
    if not board_path.is_file():
        print(f"[过期] 看板不存在：{board_rel}；{WRITE_HINT}。", file=sys.stderr)
        return 1
    embedded = parse_fingerprint(board_path.read_text(encoding="utf-8"))
    version, cfg_hash, sources = _fingerprint_parts(plans, cfg)
    if embedded is None:
        print(f"[过期] 看板缺少源指纹（旧版生成或被手工替换），无法校验；{WRITE_HINT}。",
              file=sys.stderr)
        board_mtime = board_path.stat().st_mtime
        for plan in plans:
            if plan.path.stat().st_mtime > board_mtime:
                print(f"  - {plan.rel}（mtime 晚于看板）", file=sys.stderr)
        return 1
    old_version, old_cfg_hash, old_sources = embedded
    issues = []
    if old_version != version:
        issues.append(f"看板生成器版本变化（{old_version} → {version}）")
    if old_cfg_hash != cfg_hash:
        issues.append(f"配置已更新：{CONFIG_REL}")
    for rel, digest in sorted(sources.items()):
        if rel not in old_sources:
            issues.append(f"{rel}（新增 plan）")
        elif old_sources[rel] != digest:
            issues.append(f"{rel}（plan 已更新）")
    for rel in sorted(old_sources):
        if rel not in sources:
            issues.append(f"{rel}（plan 已移除）")
    if issues:
        print("[过期] 派生看板落后于源，以下内容已变化：", file=sys.stderr)
        for issue in issues:
            print(f"  - {issue}", file=sys.stderr)
        print(f"{WRITE_HINT}。", file=sys.stderr)
        return 1
    print(f"看板新鲜：{board_rel} 与 {len(sources)} 个 plan 一致。")
    return 0


# —— 交接瘦身：--handover（只读摘要）/ --rotate（progress 轮转归档）——
# 条目块口径：仅 `## 自动驾驶里程` 节内、行首匹配 `- YYYY-MM-DD` 起（含缩进续行）；
# 遇到下一个 `## ` 标题即停止计条目，其后内容（含 `- ` 开头的 digest 行）原样保留。
# 无该节时按日期前缀全文件兜底（dry-run 输出提示）。rotate 只移除条目块字节，其余字节
# （文件头、节标题、尾部非条目区块、空行）原样保留；live 尾部追加一行 `> ` 归档指针
# （非 `- ` 开头，不会被二次 rotate 计为条目）。
