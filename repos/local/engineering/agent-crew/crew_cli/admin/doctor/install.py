"""doctor H：hooks/install/upgrade/skill/playbooks 检查。"""

from __future__ import annotations

import difflib
import json
import shutil
import sys
from pathlib import Path

from ... import dispatch as dispatch_lib
from .. import init as init_lib
from .. import skill_store
from .common import (
    CORE_IDS,
    PLAYBOOK_DRIFT_RATIO,
    PLAYBOOK_SEEDS,
    Result,
    _playbook_similarity_text,
    _run_plan_status,
    is_inside,
    names_preview,
    read_text,
    sha256_text_file,
)


class InstallChecks:
    def check_hooks_schema(self) -> Result:  # noqa: C901, PLR0912
        config = self.config()
        if config is None:
            return Result("hooks.schema", "fail", self._config_error)
        hooks = config.get("hooks")
        if hooks is None:
            return Result("hooks.schema", "pass", "未配置 hooks")
        if not isinstance(hooks, dict):
            return Result("hooks.schema", "fail", "hooks 必须是对象")
        problems: list[str] = []
        allowed = {"paths", "roleExt", "customRoles", "gatePolicy", "projectScripts"}
        unknown = sorted(set(hooks) - allowed)
        if unknown:
            problems.append(f"未知 hooks 类：{unknown}")
        paths = hooks.get("paths")
        if paths is not None:
            if not isinstance(paths, dict):
                problems.append("hooks.paths 必须是对象")
            else:
                extra = sorted(set(paths) - {"topology", "projectExt"})
                if extra:
                    problems.append(f"hooks.paths 未知键：{extra}")
        if hooks.get("roleExt") is not None and not isinstance(hooks.get("roleExt"), dict):
            problems.append("hooks.roleExt 必须是对象")
        if hooks.get("customRoles") is not None and not isinstance(hooks.get("customRoles"), list):
            problems.append("hooks.customRoles 必须是数组")
        if hooks.get("gatePolicy") is not None and not isinstance(hooks.get("gatePolicy"), dict):
            problems.append("hooks.gatePolicy 必须是对象")
        if hooks.get("projectScripts") is not None and not isinstance(hooks.get("projectScripts"), list):  # noqa: E501
            problems.append("hooks.projectScripts 必须是数组")
        if problems:
            return Result("hooks.schema", "fail", "；".join(problems))
        return Result("hooks.schema", "pass", "五类 hooks schema 合法")

    def check_hooks_gates(self) -> Result:  # noqa: C901, PLR0912
        config = self.config()
        if config is None:
            return Result("hooks.gates", "fail", self._config_error)
        hooks = config.get("hooks") if isinstance(config.get("hooks"), dict) else {}
        policy = hooks.get("gatePolicy")
        if policy is None:
            return Result("hooks.gates", "pass", "未配置项目追加 gate")
        if not isinstance(policy, dict):
            return Result("hooks.gates", "fail", "gatePolicy 必须是对象")
        problems: list[str] = []
        forbidden_keys = {"remove", "delete", "override", "disable", "rewrite"}
        unknown = sorted(set(policy) - {"appendGates", "approvers"})
        if unknown:
            problems.append(f"gatePolicy 未知键：{unknown}")
        for key in forbidden_keys & set(policy):
            problems.append(f"gatePolicy 出现删除/改写核心门字段：{key}")
        append = policy.get("appendGates")
        if append is not None:
            if not isinstance(append, list):
                problems.append("appendGates 必须是数组")
                append = []
            for entry in append:
                if not isinstance(entry, dict):
                    problems.append("appendGates 条目必须是对象")
                    continue
                gate_id = entry.get("id")
                if gate_id in dispatch_lib.CORE_GATE_IDS:
                    problems.append(f"appendGates 不得使用核心 gate id：{gate_id}")
                if not entry.get("description"):
                    problems.append(f"gate {gate_id} 缺 description")
                approver = entry.get("approver")
                if approver and approver not in (CORE_IDS | {"Captain"}):
                    problems.append(f"gate {gate_id} approver 未知：{approver}")
        if problems:
            return Result("hooks.gates", "fail", "；".join(problems))
        return Result("hooks.gates", "pass", "gates 只追加、无核心声明改写")

    def check_hooks_scripts(self) -> Result:  # noqa: C901
        config = self.config()
        if config is None:
            return Result("hooks.scripts", "fail", self._config_error)
        hooks = config.get("hooks") if isinstance(config.get("hooks"), dict) else {}
        scripts = hooks.get("projectScripts")
        if scripts is None:
            return Result("hooks.scripts", "pass", "未配置项目脚本")
        if not isinstance(scripts, list):
            return Result("hooks.scripts", "fail", "projectScripts 必须是数组")
        problems: list[str] = []
        warns: list[str] = []
        seen: set[str] = set()
        for entry in scripts:
            if not isinstance(entry, dict):
                problems.append("projectScripts 条目必须是对象")
                continue
            script_id = entry.get("id")
            rel = entry.get("path")
            if not script_id or not rel:
                problems.append("projectScripts 条目缺 id/path")
                continue
            if script_id in seen:
                problems.append(f"projectScripts 重复 id：{script_id}")
            seen.add(script_id)
            path = self.root / str(rel)
            if not path.is_file():
                problems.append(f"项目脚本不存在：{rel}")
            elif not is_inside(path, self.root):
                problems.append(f"项目脚本越界：{rel}")
            if entry.get("readOnly") is False:
                warns.append(f"{script_id} 可写（声明 readOnly=false）")
        if problems:
            return Result("hooks.scripts", "fail", "；".join(problems))
        if warns:
            return Result("hooks.scripts", "warn", "；".join(warns))
        return Result("hooks.scripts", "pass", f"{len(scripts)} 个项目脚本声明合法")

    # ================= H. install / upgrade / skill =================

    def check_install_log(self) -> Result:
        log = self.root / "docs/crew/install-log.jsonl"
        text = read_text(log)
        if text is None:
            return Result("install.log", "warn", "缺少 install-log.jsonl",
                          next="重跑 init 生成安装日志")
        lines = [line for line in text.splitlines() if line.strip()]
        for line_no, line in enumerate(lines, 1):
            try:
                data = json.loads(line)
            except ValueError:
                return Result("install.log", "fail", f"install-log.jsonl:{line_no} JSON 非法",
                              next="保留现场；检查后重跑 init")
            if not isinstance(data, dict) or not data.get("result"):
                return Result("install.log", "fail",
                              f"install-log.jsonl:{line_no} 缺 result")
        return Result("install.log", "pass", f"{len(lines)} 条安装日志")

    def _legacy_install_version(self, config: dict) -> Result:
        config_version = config.get("skillVersion")
        if not isinstance(config_version, str) or not config_version:
            return Result("install.version", "fail", "配置缺 skillVersion")
        source = self.source_root()
        source_version = ""
        if source and (source / "SKILL.md").is_file():
            frontmatter, _ = dispatch_lib.split_frontmatter(
                read_text(source / "SKILL.md") or "")
            if frontmatter:
                source_version = dispatch_lib.scalar(frontmatter["fields"].get("version", ""))
        if not source_version:
            return Result("install.version", "warn",
                          f"技能源版本不可读（source={source}）",
                          next="检查 skillRoot/--check-source，或重跑 upgrade")
        manifest = self.manifest() or {}
        manifest_version = manifest.get("skillVersion")
        problems: list[str] = []
        if config_version != source_version:
            problems.append(f"config skillVersion={config_version} != 源 {source_version}")
        if manifest_version and manifest_version != config_version:
            problems.append(f"manifest skillVersion={manifest_version} != config {config_version}")
        if problems:
            return Result("install.version", "fail", "；".join(problems),
                          next="改 config 或重跑 upgrade")
        return Result("install.version", "pass",
                      f"config/源/manifest 版本一致：{config_version}")

    def check_install_version(self) -> Result:
        config = self.config()
        if config is None:
            return Result("install.version", "fail", self._config_error)
        manifest = self.manifest() or {}
        if "cliVersion" not in manifest and self.project_skill_dir() is None:
            return self._legacy_install_version(config)
        config_version = config.get("skillVersion")
        if not isinstance(config_version, str) or not config_version:
            return Result("install.version", "fail", "配置缺 skillVersion")
        cli_version = skill_store.cli_version()
        manifest_version = manifest.get("skillVersion")
        problems: list[str] = []
        if config_version != cli_version:
            problems.append(f"config skillVersion={config_version} != CLI {cli_version}")
        if manifest_version and manifest_version != cli_version:
            problems.append(f"manifest skillVersion={manifest_version} != CLI {cli_version}")
        if problems:
            return Result("install.version", "fail", "；".join(problems),
                          next="crew upgrade --apply --confirm")
        crew_path = shutil.which("crew")
        if not crew_path:
            return Result("install.version", "warn",
                          f"CLI 版本 {cli_version} 与 config/manifest 一致；PATH 未找到 crew",
                          next="安装 CLI：uv tool install --reinstall <技能源>")
        return Result("install.version", "pass",
                      f"CLI {cli_version} = config/manifest；PATH={crew_path}")

    def _legacy_scripts_source(self) -> Result:  # noqa: C901
        manifest = self.manifest()
        if manifest is None:
            return Result("install.scripts_source", "skip", "未安装（缺 manifest），跳过")
        source = self.source_root()
        if source is None or not source.is_dir():
            return Result("install.scripts_source", "skip",
                          f"技能源不可用（source={source}），跳过")
        if init_lib is None:
            return Result("install.scripts_source", "skip",
                          "缺少 init.py，无法确定受管脚本清单，跳过")
        source_missing: list[str] = []
        project_missing: list[str] = []
        mismatches: list[str] = []
        compared = 0
        for name in self.managed_script_names(source):
            rel = Path("scripts") / name
            origin = source / rel
            if not origin.is_file():
                source_missing.append(rel.as_posix())
                continue
            project = self.root / rel
            if not project.is_file():
                project_missing.append(rel.as_posix())
                continue
            compared += 1
            try:
                if sha256_text_file(project) != sha256_text_file(origin):
                    mismatches.append(rel.as_posix())
            except (OSError, UnicodeDecodeError) as exc:
                mismatches.append(f"{rel.as_posix()}（读取失败：{exc}）")
        problems: list[str] = []
        if source_missing:
            problems.append(f"源缺失 {len(source_missing)} 项：{names_preview(source_missing)}")
        if project_missing:
            problems.append(f"项目缺失 {len(project_missing)} 项：{names_preview(project_missing)}")
        if mismatches:
            problems.append(f"{len(mismatches)}/{compared} 个受管脚本与安装源不一致："
                            f"{names_preview(mismatches)}")
        if problems:
            return Result("install.scripts_source", "warn", "；".join(problems),
                          evidence={"compared": compared, "sourceMissing": source_missing,
                                    "projectMissing": project_missing, "mismatches": mismatches},
                          next=("运行 python3 scripts/upgrade.py --apply --confirm 后再核"
                                "（源新增受管脚本时可能需再跑一次 upgrade）；"
                                "源不完整时先修复技能源安装"))
        return Result("install.scripts_source", "pass",
                      f"受管脚本与安装源一致（核对 {compared} 项）")

    def check_install_scripts_source(self) -> Result:
        manifest = self.manifest()
        if manifest is not None and ("assets" in manifest or "cliVersion" in manifest):
            return Result("install.scripts_source", "skip",
                          "不再分发项目 scripts/ 副本；技能资产校验见 skill.source")
        return self._legacy_scripts_source()

    def check_upgrade_scripts(self) -> Result:
        crew = self.crew()
        if crew is None:
            return Result("upgrade.scripts", "env", self._crew_error)
        backups = crew / "backups"
        dirs = sorted(path for path in backups.glob("*") if path.is_dir()) if backups.is_dir() else []  # noqa: E501
        if not dirs:
            return Result("upgrade.scripts", "warn", "无升级记录（backups 为空）")
        latest = dirs[-1]
        manifest = latest / "backup-manifest.json"
        text = read_text(manifest)
        if text is None:
            return Result("upgrade.scripts", "fail", f"最新备份缺 backup-manifest.json：{latest}")
        try:
            data = json.loads(text)
        except ValueError as exc:
            return Result("upgrade.scripts", "fail", f"backup-manifest.json 非法：{exc}")
        files = data.get("files") if isinstance(data, dict) else None
        if not isinstance(files, list):
            return Result("upgrade.scripts", "fail", "backup-manifest.json 缺 files 数组")
        for entry in files:
            if not isinstance(entry, dict) or not entry.get("path"):
                return Result("upgrade.scripts", "fail", "backup-manifest files 条目缺 path")
        return Result("upgrade.scripts", "pass",
                      f"最新备份 {latest.name}，{len(files)} 个文件记录")

    def _crew_lint(self) -> Path | None:
        source = self.source_root()
        if not source:
            return None
        lint = source / "scripts/crew-lint.py"
        return lint if lint.is_file() else None

    def check_skill_lint(self) -> Result:
        lint = self._crew_lint()
        source = self.source_root()
        if lint is None or source is None:
            return Result("skill.lint", "skip", "技能源无 crew-lint.py（D 交付前）")
        rc, stdout, stderr = self._run_cli(
            [sys.executable, str(lint), "--root", str(source)], timeout=120)
        if rc == 0:
            return Result("skill.lint", "pass", (stdout.strip().splitlines() or [""])[-1])
        if rc == 3:
            return Result("skill.lint", "env", stderr.strip()[:300])
        return Result("skill.lint", "fail", (stdout + stderr).strip()[:500],
                      next="按 crew-lint 输出修复技能资产")

    def check_skill_purity(self) -> Result:
        lint = self._crew_lint()
        source = self.source_root()
        if lint is None or source is None:
            return Result("skill.purity", "skip", "技能源无 crew-lint.py（D 交付前）")
        rc, stdout, _ = self._run_cli([sys.executable, str(lint), "--help"], timeout=60)
        if "--purity" not in stdout:
            return Result("skill.purity", "skip",
                          "crew-lint 尚无 --purity（D 交付前，E 必须 PASS）")
        rc, stdout, stderr = self._run_cli(
            [sys.executable, str(lint), "--root", str(source), "--purity"], timeout=120)
        if rc == 0:
            return Result("skill.purity", "pass", (stdout.strip().splitlines() or [""])[-1])
        return Result("skill.purity", "fail", (stdout + stderr).strip()[:500])

    # ================= I. playbooks =================

    def check_playbooks_library(self) -> Result:
        skill_root = self.skill_root()
        if skill_root is None:
            return Result("playbooks.library", "fail",
                          self._config_error or "配置缺 skillRoot",
                          next="先跑 python3 scripts/init.py 生成配置")
        layers = (
            ("技能层", skill_root / "templates/playbooks", ("README.md", *PLAYBOOK_SEEDS)),
            ("项目层", self.root / ".planning/playbooks", ("README.md",)),
        )
        problems: list[str] = []
        next_steps: list[str] = []
        summary: list[str] = []
        for layer, directory, required in layers:
            if not directory.is_dir():
                problems.append(f"{layer}剧本库目录缺失：{directory}")
                next_steps.append(
                    "重跑 python3 scripts/init.py 生成 .planning/playbooks/README.md"
                    if layer == "项目层"
                    else "补齐技能源 templates/playbooks/（README + 种子剧本）"
                )
                continue
            missing = [name for name in required if not (directory / name).is_file()]
            if missing:
                problems.append(f"{layer}剧本库缺少：{', '.join(missing)}")
                next_steps.append(
                    "重跑 python3 scripts/init.py 生成项目层 README"
                    if layer == "项目层"
                    else "补齐技能源 templates/playbooks/ 种子剧本"
                )
            files = sorted(path for path in directory.glob("*.md")
                           if path.is_file() and path.name.lower() != "readme.md")
            summary.append(f"{layer} {len(files)} 个剧本")
            if not files:
                continue
            rc, stdout, stderr = _run_plan_status(
                ["--playbooks", str(directory)], timeout=60)
            if rc == 3:
                problems.append(f"剧本校验不可用：{stderr.strip()[:200]}")
                next_steps.append("确认 scripts/plan-status.py 已随技能安装")
            elif rc != 0:
                detail = (stdout + stderr).strip().replace("\n", "；")[:400]
                problems.append(f"{layer}剧本结构不合法：{detail}")
                next_steps.append(
                    f"按输出修复剧本结构后重跑 python3 scripts/plan-status.py "
                    f"--playbooks {directory}")
        if problems:
            return Result("playbooks.library", "fail", "；".join(problems),
                          evidence={"layers": summary},
                          next="；".join(dict.fromkeys(next_steps)))
        return Result("playbooks.library", "pass",
                      f"两层剧本库结构合法（{'；'.join(summary)}；README 齐全）")

    def check_playbooks_drift(self) -> Result:
        project_dir = self.root / ".planning/playbooks"
        if not project_dir.is_dir():
            return Result("playbooks.drift", "skip",
                          "项目层无 .planning/playbooks，跳过剧本漂移比对")
        skill_root = self.skill_root()
        if skill_root is None:
            return Result("playbooks.drift", "skip",
                          self._config_error or "配置缺 skillRoot，跳过剧本漂移比对")
        skill_dir = skill_root / "templates/playbooks"
        if not skill_dir.is_dir():
            return Result("playbooks.drift", "skip",
                          "技能层无 templates/playbooks，跳过剧本漂移比对")
        duplicated: list[str] = []
        compared = 0
        for path in sorted(project_dir.glob("*.md")):
            base = skill_dir / path.name
            if not base.is_file():
                continue
            compared += 1
            ratio = difflib.SequenceMatcher(
                None,
                _playbook_similarity_text(read_text(path) or ""),
                _playbook_similarity_text(read_text(base) or ""),
            ).ratio()
            if ratio > PLAYBOOK_DRIFT_RATIO:
                duplicated.append(f"{path.name} {ratio:.0%}")
        if duplicated:
            shown = "、".join(duplicated[:5])
            more = f" 等 {len(duplicated)} 个" if len(duplicated) > 5 else ""
            return Result(
                "playbooks.drift", "warn",
                f"项目层剧本与技能层同名文件相似度 >90%{more}：{shown}",
                evidence={"duplicated": duplicated, "compared": compared},
                next="项目层只写增量：通用内容留在技能层，同名覆盖只写差异段，勿整篇复制")
        return Result("playbooks.drift", "pass",
                      f"项目层 {compared} 个剧本无整篇复制（技能层同名比对）")
