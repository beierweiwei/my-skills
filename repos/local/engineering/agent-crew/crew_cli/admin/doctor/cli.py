"""doctor CLI：CHECKS/METHODS 注册、入口与 Doctor 组合类。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from ... import dispatch as dispatch_lib
from .base import DoctorBase
from .common import (
    Result,
    config_hash,
    read_text,
    utc_now,
)
from .docs import DocsChecks
from .install import InstallChecks
from .manifest import ManifestChecks
from .ops import OpsChecks
from .role import RoleChecks
from .runtime import RuntimeChecks

CHECKS = [
    "manifest.schema", "manifest.hash.file", "manifest.hash.block", "manifest.config",
    "manifest.roleStubs", "manifest.orphan",
    "agents.markers", "agents.block", "agents.drift", "agents.budget", "agents.duplicate", "agents.pending",  # noqa: E501
    "agents.config",
    "context.baseline",
    "docs.duplicate", "docs.pointers", "skill.source", "docs.links",
    "config.schema", "config.paths", "config.identity", "config.git_clean",
    "role.frontmatter", "role.descriptor", "role.capability", "role.inherit",
    "role.compose", "role.overlay_budget", "role.composed", "role.delivery", "role.gates",
    "role.names",
    "role.discovery.qoder", "role.discovery.opencode", "role.discovery.claude",
    "role.runtime-direct",
    "role.orphan",
    "role.legacy_layout",
    "role.progress_guard",
    "runtime.dir", "runtime.state", "runtime.names", "runtime.helm_tab",
    "runtime.repo_guard",
    "runtime.lock", "runtime.guard", "handoff.registry",
    "runtime.helm_name", "runtime.capacity", "runtime.worktree", "runtime.legacy-registry",
    "ctx.helm", "claim.coverage",
    "registry.runtime", "verify.version", "evidence.budget", "evidence.format",
    "receipt.gate",
    "history.pickup",
    "hooks.schema", "hooks.gates", "hooks.scripts",
    "install.log", "install.version", "install.scripts_source", "upgrade.scripts",
    "skill.purity", "skill.lint",
    "playbooks.library", "playbooks.drift",
]
METHODS = {
    "manifest.schema": "check_manifest_schema",
    "manifest.hash.file": "check_manifest_hash_file",
    "manifest.hash.block": "check_manifest_hash_block",
    "manifest.config": "check_manifest_config",
    "manifest.roleStubs": "check_manifest_role_stubs",
    "manifest.orphan": "check_manifest_orphan",
    "agents.markers": "check_agents_markers",
    "agents.block": "check_agents_block",
    "agents.drift": "check_agents_template_drift",
    "agents.budget": "check_agents_budget",
    "agents.duplicate": "check_agents_duplicate",
    "agents.pending": "check_agents_pending",
    "agents.config": "check_agents_config",
    "context.baseline": "check_context_baseline",
    "docs.duplicate": "check_docs_duplicate",
    "docs.pointers": "check_docs_pointers",
    "skill.source": "check_skill_source",
    "docs.links": "check_docs_links",
    "config.schema": "check_config_schema",
    "config.paths": "check_config_paths",
    "config.identity": "check_config_identity",
    "config.git_clean": "check_config_git_clean",
    "role.frontmatter": "check_role_frontmatter",
    "role.descriptor": "check_role_descriptor",
    "role.capability": "check_role_capability",
    "role.inherit": "check_role_inherit",
    "role.compose": "check_role_compose",
    "role.overlay_budget": "check_role_overlay_budget",
    "role.composed": "check_role_composed",
    "role.delivery": "check_role_delivery",
    "role.gates": "check_role_gates",
    "role.names": "check_role_names",
    "role.discovery.qoder": "check_role_discovery_qoder",
    "role.discovery.opencode": "check_role_discovery_opencode",
    "role.discovery.claude": "check_role_discovery_claude",
    "role.runtime-direct": "check_role_runtime_direct",
    "role.orphan": "check_role_orphan",
    "role.legacy_layout": "check_role_legacy_layout",
    "role.progress_guard": "check_role_progress_guard",
    "runtime.dir": "check_runtime_dir",
    "runtime.state": "check_runtime_state",
    "runtime.names": "check_runtime_names",
    "runtime.helm_tab": "check_runtime_helm_tab",
    "runtime.repo_guard": "check_runtime_repo_guard",
    "runtime.task_class": "check_runtime_task_class",
    "runtime.lock": "check_runtime_lock",
    "runtime.guard": "check_runtime_guard",
    "handoff.registry": "check_handoff_registry",
    "runtime.helm_name": "check_runtime_helm_name",
    "ctx.helm": "check_ctx_helm",
    "runtime.capacity": "check_runtime_capacity",
    "runtime.worktree": "check_runtime_worktree",
    "claim.coverage": "check_claim_coverage",
    "runtime.legacy-registry": "check_runtime_legacy_registry",
    "registry.runtime": "check_registry_runtime",
    "verify.version": "check_verify_version",
    "evidence.budget": "check_evidence_budget",
    "evidence.format": "check_evidence_format",
    "receipt.gate": "check_receipt_gate",
    "history.pickup": "check_history_pickup",
    "hooks.schema": "check_hooks_schema",
    "hooks.gates": "check_hooks_gates",
    "hooks.scripts": "check_hooks_scripts",
    "install.log": "check_install_log",
    "install.version": "check_install_version",
    "install.scripts_source": "check_install_scripts_source",
    "upgrade.scripts": "check_upgrade_scripts",
    "skill.purity": "check_skill_purity",
    "skill.lint": "check_skill_lint",
    "playbooks.library": "check_playbooks_library",
    "playbooks.drift": "check_playbooks_drift",
}


# ---------- config.schema / agents.config 步骤函数（S12d：≤80 行） ----------


class Doctor(
    DoctorBase, ManifestChecks, DocsChecks, RoleChecks,
    RuntimeChecks, OpsChecks, InstallChecks,
):
    """doctor 检查聚合类（按检查域拆 mixin）。"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="doctor.py", description="agent-crew 只读体检（hash + 语义）")
    parser.add_argument("--root", default=".", help="项目仓根（默认 cwd）")
    parser.add_argument("--profile", default="dev", choices=["dev", "release"])
    parser.add_argument("--strict", action="store_true", help="warn 视为失败")
    parser.add_argument("--json", action="store_true", help="输出机读 JSON")
    parser.add_argument("--out", help="JSON 落盘路径（用户显式指定）")
    parser.add_argument("--only", action="append", default=[], help="只跑指定检查项（可重复）")
    parser.add_argument("--check-source", help="技能源路径覆盖（install.version 用）")
    return parser


def main(argv: list[str] | None = None) -> int:  # noqa: C901, PLR0912
    args = build_parser().parse_args(argv)
    root = Path(args.root).expanduser().resolve()
    if not root.is_dir():
        print(f"doctor: 项目根不存在：{root}", file=sys.stderr)
        return 1
    doctor = Doctor(root, args.profile, args.strict, args.check_source)
    selected = args.only or CHECKS
    results: list[Result] = []
    for item_id in selected:
        if item_id not in METHODS:
            results.append(Result(item_id, "fail", f"未知检查项：{item_id}",
                                  next=f"可用：{', '.join(CHECKS)}"))
            continue
        method = getattr(doctor, METHODS[item_id])
        try:
            results.append(method())
        except Exception as exc:  # noqa: BLE001 - 单检查异常不得打崩 doctor
            results.append(Result(item_id, "fail", f"检查异常：{type(exc).__name__}: {exc}"))
    counts = {"pass": 0, "warn": 0, "fail": 0, "skip": 0, "pending": 0, "env": 0}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    if counts["fail"]:
        exit_code = 1
    elif counts["env"]:
        exit_code = 3
    elif counts["pending"]:
        exit_code = 2
    elif args.strict and counts["warn"]:
        exit_code = 1
    else:
        exit_code = 0
    config = doctor.config() or {}
    skill_root = doctor.source_root()
    skill_version = ""
    if skill_root and (skill_root / "SKILL.md").is_file():
        frontmatter, _ = dispatch_lib.split_frontmatter(
            read_text(skill_root / "SKILL.md") or "")
        if frontmatter:
            skill_version = dispatch_lib.scalar(frontmatter["fields"].get("version", ""))
    report = {
        "schemaVersion": 1,
        "runId": utc_now().replace(":", "").replace("-", "") + "-" + os.urandom(3).hex(),
        "root": str(root),
        "profile": args.profile,
        "strict": args.strict,
        "skillVersion": skill_version or str(config.get("skillVersion") or ""),
        "configHash": config_hash(config) if config else "",
        "summary": counts,
        "items": [result.as_dict() for result in results],
        "exitCode": exit_code,
    }
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        out = Path(args.out).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(payload + "\n", encoding="utf-8")
    if args.json:
        print(payload)
    else:
        for result in results:
            print(f"[{result.status.upper()}] {result.id}：{result.detail}")
            if result.next:
                print(f"  下一步：{result.next}")
        print(f"doctor: {counts}")
    return exit_code
