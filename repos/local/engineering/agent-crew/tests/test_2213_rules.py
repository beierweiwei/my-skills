#!/usr/bin/env python3
"""2.2.13 规则/模板切片防回退断言（A 验证技能检查、D FB-023 凭据红线、E FB-025 派单根因、C 维护检查）。

自动检查器取舍（FB-023）：凭据外泄主要发生在运行期把凭据/会话文件复制进沙箱、
平台、共享目录或线程工作区，路径多由变量/环境构造，纯静态扫描无法判定目标目录；
本切片不新增 crew-guard/crew-lint 执行器（共享资产，另切片维护），由本文件的字面量
复制扫描（scripts/ + templates/ 提示词）拦截已知危险形态，其余行为由
firstmate/runner 模板自检兜底。扫描器覆盖正反例。
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
import unittest
from pathlib import Path

import _support  # noqa: E402
import template_loader

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rule_docs import rule_text  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
RULES = "references/crew-rules.md"
CORE = "references/orchestration-core.md"
DISPATCH = "references/orchestration-core.md"
RECEIPTS = "references/receipts.md"
RELEASE_PLAYBOOK = "templates/playbooks/release.md"
MAINTAIN_PLAYBOOK = "templates/playbooks/maintain-verification.md"
HELM = (
    "templates/agents/_shared/helm.body.md",
    "templates/agents/_shared/helm.body.md",
)
FIRSTMATE = (
    "templates/agents/_shared/firstmate.body.md",
    "templates/agents/_shared/firstmate.body.md",
)
HELM_FIRSTMATE = (*HELM, *FIRSTMATE)
RUNNER = (
    "templates/agents/_shared/runner.body.md",
    "templates/agents/_shared/runner.body.md",
)
FIRSTMATE_RUNNER = (*FIRSTMATE, *RUNNER)
CHANGED = (RULES, *HELM_FIRSTMATE, *RUNNER)

# S1/S3：关键句原文快照，防止措辞被改写后关键词仍绿。
F6_SNAPSHOT = (
    "- 结论只认真实运行证据：测试、复现、真实数据回放、可执行命令输出；"
    "diff、接口 200、自述完成只作旁证。"
)
X2_SNAPSHOT = (
    "- **X2 不可逆与凭据**：push、删除、覆盖既有产物、删除/清理数据（含客户数据），"
    "未经 Captain 授权不做；清理 worktree/分支由总舵/大副按流程执行；删除与覆盖前必须备份。凭据/会话文件只允许存 `.scratch/`（0600）"
    "或平台 env，禁止复制进仓库、平台、共享目录、证据与对话；涉凭据操作上抛 Captain。"
)

# 字面量凭据文件名扫描（.example/.sample/.template 视为示例文件放行）。
CREDENTIAL_NAMES = (
    ".env",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "auth.json",
    "credentials.json",
    "cookie.jar",
    "cookies.txt",
    "session.json",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    ".git-credentials",
    ".aws/credentials",
    ".docker/config.json",
    ".kube/config",
)
COPY_OP_RE = re.compile(r"\b(?:cp|rsync|copy|copy2|copyfile|copytree)\b")
ALLOWED_SUFFIXES = (".example", ".sample", ".template")
# I：审计口径＝角色/模型的赋值（backend/model 键、具体模型 ID）；runtime 名
# （qoder/opencode/claude）与安装命令目标不在此列。
MODEL_OR_BACKEND_RE = re.compile(
    r"(?i)\b(?:qwen|gpt|sonnet|opus|haiku|gemini|grok|glm|deepseek|kimi|minimax|llama|mistral|o1|o3)\b"
    r"|\b(?:backend|model)\s*[:=]"
    r"|--(?:model|backend)\b"
)


def read(rel: str) -> str:
    return template_loader.read_template(rel, REPO_ROOT)


def load_crew_lint():
    path = REPO_ROOT / "scripts" / "crew-lint.py"
    spec = _support.spec_from_file_location("crew_lint_2213", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def find_credential_copy_violations(text: str) -> list[str]:
    """返回「复制 + 字面量凭据文件」行；变量构造的路径不在静态扫描范围。"""
    violations: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if not COPY_OP_RE.search(line):
            continue
        for name in CREDENTIAL_NAMES:
            for match in re.finditer(re.escape(name), line):
                if line[match.end():].startswith(ALLOWED_SUFFIXES):
                    continue
                violations.append(f"{lineno}: {line.strip()}")
                break
            else:
                continue
            break
    return violations


class VerificationGateTest(unittest.TestCase):
    """A. F6：运行态证据＝项目验证技能对应 feature 的真实驱动证据。"""

    def test_f6_runtime_evidence_contract(self):
        text = rule_text("F6")
        for keyword in (
            "真实运行证据",
            "自述完成只作旁证",
            "命令 → 通过/失败",
            "不可复跑场景",
            "grep/lint/schema 测试为主证据",
        ):
            self.assertIn(keyword, text, f"F6 缺少：{keyword}")
        self.assertNotIn("smoke feature", text)

    def test_f6_snapshot(self):
        self.assertIn(F6_SNAPSHOT, rule_text("F6"))

    def test_create_verification_skill_is_external(self):
        text = read(RELEASE_PLAYBOOK)
        for keyword in (
            "验证技能检查",
            "真实驱动项目验证技能对应 feature",
            "文本改动以 grep/lint/schema 测试为主证据",
            "smoke feature 为辅证",
            "create-verification-skill",
            "未装 ⏸ 上抛 Captain",
        ):
            self.assertIn(keyword, text, f"{RELEASE_PLAYBOOK} 缺少：{keyword}")
        skip_line = next(
            line for line in text.splitlines() if "不可跳过" in line
        )
        self.assertIn("验证技能检查", skip_line)

    def test_each_create_verification_reference_has_external_skill_note(self):
        paths = sorted((REPO_ROOT / "references").rglob("*.md"))
        paths += sorted((REPO_ROOT / "templates").rglob("*.md"))
        lines = []
        for path in paths:
            for line in path.read_text(encoding="utf-8").splitlines():
                if "create-verification-skill" in line:
                    lines.append(line)
        self.assertTrue(lines, "未找到 create-verification-skill 引用")
        for line in lines:
            self.assertIn("⏸ 上抛", line)
        for playbook in (RELEASE_PLAYBOOK, MAINTAIN_PLAYBOOK):
            text = read(playbook)
            self.assertIn("create-verification-skill", text)
            self.assertIn("⏸ 上抛 Captain", text)

    def test_no_source_chain_residue(self):
        paths = sorted((REPO_ROOT / "references").rglob("*.md"))
        paths += sorted((REPO_ROOT / "templates" / "agents").rglob("*.md"))
        paths.append(REPO_ROOT / "templates" / "playbooks" / "README.md")
        for path in paths:
            rel = path.relative_to(REPO_ROOT).as_posix()
            text = path.read_text(encoding="utf-8")
            with self.subTest(rel=rel):
                self.assertNotIn("真源链", text)
                self.assertNotIn("人肉核对清单", text)

    def test_helm_firstmate_close_distinguishes_text_changes(self):
        self.assertIn("规则/模板/提示词文本改动", read(RECEIPTS))
        for rel in HELM_FIRSTMATE:
            text = read(rel)
            for keyword in (
                "行为/脚本改动必须实测项目验证技能对应 feature",
                "文本改动以 grep/lint/schema 测试为主证据",
                "smoke feature 为辅证",
                "feature 名",
                "命令 → 通过/失败",
            ):
                self.assertIn(keyword, text, f"{rel} 缺少：{keyword}")

    def test_helm_firstmate_close_requires_feature_drive(self):
        self.assertIn("只作旁证", read(RECEIPTS))
        for rel in HELM_FIRSTMATE:
            text = read(rel)
            for keyword in (
                "实测",
                "项目验证技能",
                "对应 feature",
                "命令 → 通过/失败",
            ):
                self.assertIn(keyword, text, f"{rel} 缺少：{keyword}")


class RootCauseDispatchTest(unittest.TestCase):
    """E. T183：根因责任转移到 builder；旧「无根因不派活」清零。"""

    def test_d1_d2_root_cause_ownership(self):
        d1 = rule_text("D1")
        d2 = rule_text("D2")
        for keyword in (
            "根因由 builder",
            "未找到根因不得开始改代码",
            "缺段不得派出",
            "待 builder 定位",
        ):
            self.assertIn(keyword, d1, f"D1 缺少：{keyword}")
        for keyword in ("根因属上下文", "不属实现步骤"):
            self.assertIn(keyword, d2, f"D2 缺少：{keyword}")
        self.assertNotIn("无根因不派活", d1)
        self.assertNotIn("缺段或缺根因不得派出", d1)

    def test_d1_snapshot_and_closure(self):
        text = rule_text("D1")
        for phrase in (
            "**D1 工单五段**",
            "目标（业务状态一句话）",
            "现状（路径引用 + 已知线索",
            "边界（能改/不能改",
            "验收断言（可现场复现",
            "按改动类型给证据类型/层级",
            "执行类另按 D10",
            "证据落点（回执 evidence 指向哪里）",
            "缺段不得派出",
        ):
            self.assertIn(phrase, text)
        self.assertIn("D1 优先于本表", read(DISPATCH))
        receipts = rule_text("R2")
        for keyword in ("根因：成立", "根因：修正为", "闭环"):
            self.assertIn(keyword, receipts, f"R2 缺少：{keyword}")

    def test_dispatch_templates_root_cause_by_builder(self):
        for rel in HELM_FIRSTMATE:
            text = read(rel)
            with self.subTest(rel=rel):
                self.assertIn("根因由 builder", text)
                self.assertNotIn("无根因不派活", text)
                self.assertNotIn("上一版为什么没生效（根因）", text)


class HelmTrimRestoreTest(unittest.TestCase):
    """P2-1：qoder/helm 越界删减恢复（临时文件/不 --wait）。"""

    def test_qoder_helm_keeps_dispatch_discipline(self):
        text = read("templates/agents/_shared/helm.body.md")
        self.assertIn("派单先落临时文件", text)
        self.assertIn("不 `--wait`/轮询", text)


class AllRoleReportingTest(unittest.TestCase):
    """Captain 追加：全员编排问题上报（只报不修、不沉默）。"""

    ROLES = ("builder", "firstmate", "helm", "planner", "reviewer",
             "runner", "scout")

    def test_all_role_templates_report_orchestration_issues(self):
        receipts = read(RECEIPTS)
        for phrase in (
            "编排问题上报路径（全员，硬）",
            "crew msg write --kind ops",
            "报总舵",
            "只报不修",
        ):
            self.assertIn(phrase, receipts, f"{RECEIPTS} 缺少编排问题上报规则：{phrase}")
        for name in self.ROLES:
            for rel in (f"templates/agents/_shared/{name}.body.md",):
                text = read(rel)
                with self.subTest(rel=rel):
                    self.assertIn("编排问题", text)
                    self.assertIn("receipts.md", text)
                if name != "helm":
                    self.assertIn("crew msg write --kind ops", text)

    def test_helm_summarizes_and_reports_captain(self):
        text = read("templates/agents/_shared/helm.body.md")
        self.assertIn("汇总 worker 上报的编排问题", text)
        self.assertIn("P0/P1", text)
        self.assertIn("报 Captain", text)


class HelmReportingTest(unittest.TestCase):
    """helm 上报职责：汇总 worker 编排问题、P0/P1 分诊、重要项报 Captain。"""

    def test_helm_templates_report_summary(self):
        for rel in ("templates/agents/_shared/helm.body.md",
                    "templates/agents/_shared/helm.body.md",
                    "templates/agents/_shared/helm.body.md",
                    "templates/agents/_shared/helm.body.md"):
            text = read(rel)
            with self.subTest(rel=rel):
                self.assertIn("汇总 worker 上报的编排问题", text)
                self.assertIn("P0/P1", text)
                self.assertIn("报 Captain", text)


class CostCapTest(unittest.TestCase):
    """T181：成本上限与 3 轮放弃。"""

    def test_d10_cost_cap(self):
        d10 = rule_text("D10")
        self.assertIn("成本上限", d10)
        self.assertIn("轮次 ≤3", d10)
        self.assertIn("超过 3 轮直接放弃", d10)

    def test_review_abandon_after_three_rounds(self):
        text = read("references/review.md")
        self.assertIn("超过 3 轮直接放弃", text)
        self.assertIn("不得第 4 轮", text)
        self.assertIn("回退方案与已知限制", text)

    def test_builder_templates_cost_cap_and_root_cause(self):
        for rel in ("templates/agents/_shared/builder.body.md",
                    "templates/agents/_shared/builder.body.md"):
            text = read(rel)
            with self.subTest(rel=rel):
                self.assertIn("未找到根因不得改码", text)
                self.assertIn("成本上限", text)


class CredentialRedlineTest(unittest.TestCase):
    """D. FB-023：凭据存放边界、复制禁区、上抛与检查器取舍。"""

    def test_x1_x2_section_removed_from_core(self):
        core = read(CORE)
        self.assertNotIn("**X1 ", core)
        self.assertNotIn("**X2 ", core)
        self.assertNotIn("红线与授权（X1–X2）", core)
        receipts = read("references/receipts.md")
        self.assertNotIn("红线优先", receipts)
        self.assertNotIn("涉凭据上抛 Captain", receipts)
        for banned in ("凭据/会话文件只放", ".scratch/`（0600）", "平台 env"):
            self.assertNotIn(banned, receipts, f"receipts 残留凭据落点限制：{banned}")

    def test_firstmate_runner_credential_selfcheck(self):
        """凭据句纯指针化——模板不复述 X2 条款，只留 receipts 指针+自检动作。"""
        for rel in FIRSTMATE_RUNNER:
            text = read(rel)
            for keyword in ("涉凭据一律上抛",):
                self.assertIn(keyword, text, f"{rel} 缺少：{keyword}")
            for banned in ("凭据/会话文件按", "只放 `.scratch/`", "平台 env"):
                self.assertNotIn(banned, text, f"{rel} 残留凭据落点限制：{banned}")
            # 复述句必须清除（X2 为唯一正文）
            for zone in ("沙箱", "共享目录", "线程工作区"):
                self.assertNotIn(zone, text, f"{rel} 残留 X2 落点复述：{zone}")

    def test_credential_copy_checker_flags_positive_examples(self):
        samples = (
            'cp -a ~/.qoder/auth.json "$sandbox/"',
            'shutil.copy(Path.home() / ".env", shared_dir)',
            "rsync -a ~/.netrc host:/shared/crew/",
            'cp "$HOME/.ssh/id_rsa" "$thread_workspace/"',
            'cp "$HOME/.qoder/session.json" "$platform_workspace/"',
            'cp ~/.aws/credentials "$sandbox/"',
            'cp ~/.git-credentials "$thread_workspace/"',
            'cp ~/.docker/config.json "$shared/"',
            'cp ~/.kube/config "$platform/"',
            'cp ~/.ssh/id_ecdsa "$sandbox/"',
        )
        for sample in samples:
            with self.subTest(sample=sample):
                self.assertTrue(find_credential_copy_violations(sample), sample)

    def test_credential_copy_checker_allows_negative_examples(self):
        samples = (
            'cp -a "$PROJECT_ROOT/README.md" "$sandbox/README.md"',
            'shutil.copy(skill / ".env.example", dest)',
            'cp templates/.npmrc.template "$sandbox/"',
            "rsync -a docs/ host:/shared/docs/",
        )
        for sample in samples:
            with self.subTest(sample=sample):
                self.assertEqual(find_credential_copy_violations(sample), [], sample)

    def test_repo_prompts_and_scripts_have_no_literal_credential_copy(self):
        # 取舍：只拦 scripts 与 templates 提示词里的字面量凭据复制；变量构造的运行时路径由模板自检兜底。
        paths: list[Path] = []
        paths += sorted((REPO_ROOT / "crew_cli").rglob("*.py"))
        paths += sorted((REPO_ROOT / "templates").rglob("*.md"))
        for path in paths:
            rel = path.relative_to(REPO_ROOT).as_posix()
            text = path.read_text(encoding="utf-8", errors="replace")
            with self.subTest(rel=rel):
                self.assertEqual(find_credential_copy_violations(text), [], rel)
        self.assertGreater(len(paths), 0, "未找到可扫描的脚本/提示词")


class MaintenanceLoopTest(unittest.TestCase):
    """C. helm 复盘路由接入验证技能维护检查。"""

    def test_helm_templates_route_verification_maintenance(self):
        for rel in HELM:
            text = read(rel)
            for keyword in (
                "验证技能维护检查",
                "maintain-verification.md",
                "clean/changed/blocked",
            ):
                self.assertIn(keyword, text, f"{rel} 缺少：{keyword}")


class ScopeTest(unittest.TestCase):
    """技能资产零业务/客户专名（复用 test_2212 口径）。"""

    def test_changed_assets_have_no_case_terms(self):
        for rel in CHANGED:
            text = read(rel)
            with self.subTest(rel=rel):
                self.assertNotIn("CASE", text)
                self.assertNotIn("扫码", text)


class TicketTemplateTest(unittest.TestCase):
    """D1/T181/T183：工单模板提示根因由 builder 定位、成本上限必填，且不超行数预算。"""

    def test_ticket_template_fields_within_budget(self):
        rel = "templates/_templates/ticket.md"
        text = read(rel)
        self.assertIn("待 builder 定位", text)
        self.assertIn("成本上限", text)
        self.assertIn("轮次 ≤3", text)
        self.assertNotIn("实测回读>", text)
        # 工单模板按 ticket.slim 口径：基础正文 ≤15 行、含并行节 ≤19 行。
        self.assertLessEqual(len(text.splitlines()), 19, f"{rel} 超过 19 行")


# H 规则侧逐项快照：在正确的行内断言，删任一项即红。
HANDOVER_WHITELIST_ITEMS = (
    "只读白名单＝BOOT 一屏",
    # S-5：Status grep 仅是核对手段，不计入交接必读预算（语义等价迁移，仍锁白名单项）。
    "活跃流 plan 的 Next Step **未完成**首条（跳过 `- [x]` 已完成项，折叠计数；"
    "grep；Status 仅核对进度时按需 grep，不计入交接必读预算）",
    "feedback 待复盘条目（grep）",
    "`<crew-dir>/guard.handoff`",
    "看板仅按关键词 grep",
)
HANDOVER_BUDGET_ITEMS = (
    "交接必读 ≤32KB",
    "含 `--digest --boot` 输出与必读文件",
    "超阈值先摘要/关键词 grep",
    "写明只读段",
    "`Decisions`/`Deviation`/`Backlog` 不整读",
    "项目文档（AGENTS/CONTEXT）只读与本次交接相关章节，不整读",
)


class HandoverBudgetTest(unittest.TestCase):
    """H1/H4：交接只读白名单 + 读取量 ≤32KB 预算。"""

    def test_helm_templates_handover_whitelist_and_budget(self):
        # S1：首报入口改为 handoff-state 快照；断言快照/预算新口径，不削弱结构。
        for rel in HELM:
            text = read(rel)
            scope = next(
                line for line in text.splitlines() if "首报读取范围（硬，S1 起）" in line
            )
            for item in ("portfolio", "快照", "pending_receipts", "≤2 命令"):
                self.assertIn(item, scope, f"{rel} 读取范围缺项：{item}")
            budget = next(
                line for line in text.splitlines() if "读取量预算" in line
            )
            for item in ("9.5KB", "8.5KB", "≤1KB", "degraded", "≤3"):
                self.assertIn(item, budget, f"{rel} 读取量预算缺项：{item}")

    def test_handover_rule_in_orchestration_core(self):
        text = read("references/orchestration-core.md")
        line = next(
            line for line in text.splitlines() if "交接一屏优先" in line
        )
        for keyword in ("crew plan status --handover", "看板未刷新或源 sha 不一致时禁止交接"):
            self.assertIn(keyword, line, f"交接约束缺少：{keyword}")
        self.assertNotIn("F11", line)


class ModelSelectionTest(unittest.TestCase):
    """I：角色→模型选择口径；剧本正文不硬编码模型/后端。

    审计范围：仅技能层随分发剧本正文（templates/playbooks/*.md，README 文档除外）；
    项目层 .planning/playbooks/ 由项目自管，不在技能源测试范围。
    审计口径：角色/模型的赋值（backend/model 键、具体模型 ID）；安装命令里的
    runtime 目标（如 --agent qoder-cn,claude）不属角色模型，不算命中。
    """

    def test_helm_firstmate_model_selection_contract(self):
        """2.2.34 角色瘦身：角色只留判据 + 指针；命令/通道细节在 README 与 cheatsheet。"""
        for rel in HELM_FIRSTMATE:
            text = read(rel)
            for keyword in (
                "`.crew/orchestration.json` 顶层 `agents`",
                "剧本级 > 全局 > default",
                "空＝通道默认",
                "剧本文本不硬编码模型/后端",
                "实际 backend/model 记回执/工位",
                "references/orchestration-core.md",
            ):
                self.assertIn(keyword, text, f"{rel} 缺少：{keyword}")
        rules = read(DISPATCH)
        self.assertIn("`crew dispatch start --model <model>`", rules)
        self.assertIn("禁止绕过统一入口直调 claude", rules)
        readme = read("templates/playbooks/README.md")
        self.assertIn("references/orchestration-core.md", readme)
        cheatsheet = read("references/herdr-cheatsheet.md")
        for keyword in (
            "backend=claude",
            "`crew claude run ...`",
            "headless",
            "--runtime claude",
            "orchestration-core.md §0",
        ):
            self.assertIn(keyword, cheatsheet, f"cheatsheet 缺少：{keyword}")

    def test_dispatch_model_selection(self):
        """S14d/S2：模型选择规则唯一正文在 orchestration-core.md §0，剧本 README 只留指针。"""
        text = read(DISPATCH)
        for keyword in (
            "角色→模型选择",
            "配置位置",
            "`.crew/orchestration.json` 顶层 `agents`",
            "{qoder,opencode,claude}",
            "builder/planner/reviewer/adversary/scout/runner",
            "剧本级角色 > 全局角色",
            "`agents.roles.<role>`",
            "`agents.playbooks.<playbook>.roles.<role>`",
            "`agents.default`",
            "`model` 为空＝该通道默认",
            "`crew dispatch start --model <model>`",
            "空 model 不传",
            "切换/切回",
            "1–2 行",
            "缺配置回落",
            "`qoder`",
            "只声明 owner 角色",
            "不写模型/后端",
            "实际 backend/model 记录到回执/工位",
            "审计口径",
            "项目层 `.planning/playbooks/` 由项目自管",
            "安装命令的 runtime 目标",
            "claude 通道",
            "两条通路",
            "`crew dispatch start --role <role> --runtime claude`",
            "--kind claude",
            "crew claude run",
            "禁止绕过统一入口",
        ):
            self.assertIn(keyword, text, f"dispatch 缺少：{keyword}")
        self.assertNotIn("`agents.playbooks.<playbook>.<role>`", text)
        readme = read("templates/playbooks/README.md")
        for pointer in ("references/orchestration-core.md", "角色→模型", "§0"):
            self.assertIn(pointer, readme, f"README 缺少模型选择指针：{pointer}")

    def test_playbooks_have_no_hardcoded_model_or_backend(self):
        # 审计对象：技能层随分发剧本正文；README 文档与项目层剧本不在范围。
        for path in sorted((REPO_ROOT / "templates" / "playbooks").glob("*.md")):
            if path.name == "README.md":
                continue
            rel = path.relative_to(REPO_ROOT).as_posix()
            text = path.read_text(encoding="utf-8")
            matches = [match.group(0) for match in MODEL_OR_BACKEND_RE.finditer(text)]
            with self.subTest(rel=rel):
                self.assertEqual(matches, [], f"{rel} 命中硬编码模型/后端：{matches}")


class NotifyActiveStateTest(unittest.TestCase):
    """S3：notify 目标活跃态口径已由脚本实现，规则移出 core。"""

    def test_notify_active_state_removed_from_core(self):
        text = read(CORE)
        self.assertNotIn("跨项目通知（外部 agent）", text)
        self.assertNotIn("notify 目标活跃态判定", text)


class LintTest(unittest.TestCase):
    """技能静态校验与纯净度检查必须全绿。"""

    def test_crew_lint_passes(self):
        for args in ((), ("--purity",)):
            result = subprocess.run(
                [*_support.script_argv(REPO_ROOT / "scripts" / "crew-lint.py"), *args],
                capture_output=True,
                text=True,
                cwd=REPO_ROOT,
            )
            self.assertEqual(
                result.returncode,
                0,
                f"crew-lint {' '.join(args)} 失败：{result.stdout}{result.stderr}",
            )


class BudgetTest(unittest.TestCase):
    """角色模板行数预算（复用 crew-lint BUDGETS 常量）。"""

    def test_templates_within_budget(self):
        budgets = dict(load_crew_lint().BUDGETS)
        for rel in (*HELM_FIRSTMATE, *RUNNER):
            with self.subTest(rel=rel):
                self.assertIn(rel, budgets)
                lines = len(read(rel).splitlines())
                self.assertLessEqual(lines, budgets[rel], f"{rel} {lines} 行 > {budgets[rel]}")


class WaitDisciplineTest(unittest.TestCase):
    """T324：等回执禁前台 crew ops wait，由 guard 完成边沿/未读回执叫醒。"""

    def test_core_forbids_foreground_ops_wait(self):
        text = read(CORE)
        for phrase in ("派完即返回（禁前台等回执）", "crew ops wait",
                       "结束回合/返回", "guard 完成边沿/未读回执叫醒核收",
                       "仅限脚本/CI/后台/测试"):
            self.assertIn(phrase, text, f"orchestration-core 缺等待纪律：{phrase}")

    def test_role_templates_have_short_pointer(self):
        for rel in (HELM[0], FIRSTMATE[0]):
            with self.subTest(rel=rel):
                text = read(rel)
                self.assertIn("crew ops wait", text)
                self.assertIn("派完即返回（禁前台等回执）", text)
                self.assertIn("guard", text)

    def test_cheatsheet_names_ops_wait_and_pointer(self):
        text = read("references/herdr-cheatsheet.md")
        self.assertIn("crew ops wait", text)
        self.assertIn("仅脚本/CI/后台/测试", text)
        self.assertIn("派完即返回（禁前台等回执）", text)

    def test_core_and_templates_ban_monitor_and_background_listening(self):
        core = read(CORE)
        for phrase in ("`Monitor` 工具", "`agent-watch`/`crew guard watch`",
                       "任何形式的等回执/后台跟踪", "默认记为 `helm`",
                       "即使 worker 未离开 working 或回执先到也会叫醒"):
            self.assertIn(phrase, core, f"orchestration-core 缺禁 Monitor 口径：{phrase}")
        for rel in (HELM[0], FIRSTMATE[0]):
            with self.subTest(rel=rel):
                text = read(rel)
                self.assertIn("`Monitor`", text)
                self.assertIn("后台监听", text)
        for rel in ("templates/skills/firstmate-dispatch/SKILL.md",
                    "templates/playbooks/autonomous-run.md",
                    "templates/playbooks/babysit.md"):
            with self.subTest(rel=rel):
                text = read(rel)
                self.assertIn("Monitor", text)
                self.assertNotIn("用后台 `crew guard watch` 或 Monitor 监听", text)


class ContinuationDispatchTest(unittest.TestCase):
    """T326：接续/返工派单只写增量，不重复已读材料与旧结论摘要。"""

    def test_core_has_incremental_dispatch_rule(self):
        text = read(CORE)
        for phrase in ("接续/返工派单增量", "只写增量", "新证据指针",
                       "不复述旧结论/评审正文", "不整段摘要",
                       "不把 worker 已写的 RCA/上一轮产物/已改代码列「必读」",
                       "如需核对再看", "compact/换新工位/跨会话",
                       "≤5 行", "不减少安全边界/验收要求"):
            self.assertIn(phrase, text, f"orchestration-core 缺接续规则：{phrase}")

    def test_ticket_template_has_continuation_section(self):
        text = read("templates/_templates/ticket.md")
        for phrase in ("## 接续/返工单", "只写增量", "不重复已读材料",
                       "旧结论摘要", "如需核对再看", "不列必读", "≤5 行"):
            self.assertIn(phrase, text, f"ticket 模板缺接续提示：{phrase}")

    def test_preflight_phase2_has_continuation_check(self):
        preflight = read("templates/playbooks/dispatch-preflight.md")
        start = preflight.find("### Phase 2")
        end = preflight.find("\n### Phase ", start + 1)
        phase2 = preflight[start:end if end >= 0 else len(preflight)]
        for phrase in ("接续/返工派单只写增量", "不重复已读材料与旧结论摘要",
                       "不得同时出现", "不误列必读", "≤5 行"):
            self.assertIn(phrase, phase2, f"Phase 2 缺接续自检：{phrase}")

    def test_role_templates_point_to_d10(self):
        # firstmate 组合体量受 T182 10140B 硬预算约束，不加模板指针（真源在 D10）。
        text = read(HELM[0])
        self.assertIn("接续/返工单只写增量", text)
        self.assertIn("D10", text)


if __name__ == "__main__":
    unittest.main()
