"""角色基类元数据与运行时差异唯一真源（脚本侧）。

角色正文唯一来源是 `templates/agents/_shared/<role>.body.md`；原先分散在三套
runtime 目录里的 frontmatter 元数据（description/disallowedTools/opencode 权限）、
crew-role 描述符数据与运行时补充，统一由本模块按 runtime 生成，不再按 runtime  # noqa: E501
复制角色文档（AGENTS 红线：平台/运行时差异由技能脚本统一抹平）。
"""

from __future__ import annotations

import json

RUNTIMES = ("qoder", "opencode", "claude")

# 各 runtime 的通信约定（运行时差异行的唯一正文；工位/自检等通用约定在共享正文）。  # noqa: E501
RUNTIME_COMM = {
    'claude': '- 通信：回执走 `crew msg` inbox + herdr 通知；CLI 权限确认对话框等人工处置不代批；工位被 prompt 注入前确认无确认对话框挂起（dispatch 检测不到该状态，R6 过渡口径）；同项目 herdr 目标回执默认直推 pane，聚焦/不可判定落 inbox+通知（`inbox_fallback`），跨项目/不可达只通知；聚焦守卫查 pane `focused`（含 `--via herdr`）；headless 走 `crew claude run`。',  # noqa: E501
    'qoder': '- 通信：不主动使用 SendMessage；回执走 `crew msg` inbox（真源）+ herdr；跨会话确认一律 Decline；同项目 herdr 目标回执默认直推 pane，聚焦/不可判定落 inbox+通知（`inbox_fallback`），跨项目/不可达只通知；聚焦守卫查 pane `focused`（含 `--via herdr`）；headless 走 `crew claude run`。',  # noqa: E501
    'opencode': '- 通信：不使用 SendMessage；回执走 inbox（真源）+ herdr；人工确认不代批；同项目直推/聚焦守卫/`inbox_fallback`，跨项目/不可达只通知；headless 走 `crew claude run`。配置/agent/skill 改动不热重载，改完必须重启会话。',  # noqa: E501
}

# 角色标题与元数据（与 CORE_ROLES 的 capabilities/gates/lifecycle 共同构成基类真源）。  # noqa: E501
ROLE_META: dict[str, dict] = {
    'helm': {
        "title": 'Helm（总舵）',
        "description": '总舵（Chief Helm）：Captain 唯一对话入口；编排为主——拆解、开关工位、派 worker（副舵按需）、聚合进度与上抛决策；微型任务（改一行文案/改一个配置项）可代执行，不做常规实现、不写需求正文。',  # noqa: E501
        "claude_disallowed": ['SendMessage', 'Monitor'],
        "qoder_disallowed": ['SendMessage', 'Monitor'],
        "opencode_permission": [
            'edit: {"*": deny, ".planning/**": allow, ".scratch/**": allow}',
            'bash: {"*": ask, "herdr *": allow, "crew guard watch*": deny, "crew worktree-watch*": deny, "crew state*": allow, "crew guard*": allow, "git status*": allow, "git diff*": allow, "git log*": allow, "git show*": allow, "git branch --list*": allow, "git worktree list*": allow, "ls*": allow, "pwd": allow, "mkdir -p .scratch*": allow, "git push*": ask, "git merge*": ask, "git reset --hard*": ask, "rm -rf*": deny}',  # noqa: E501
            'task: deny',
            'webfetch: deny',
            'websearch: deny',
            'external_directory: ask',
        ],
    },
    'firstmate': {
        "title": 'First Mate（大副）',
        "description": '编排体系中的大副（First Mate）：总舵按需启动（≥2 活跃流或 Captain 要求并行值守）；只编排、派活、跟踪进度与收口；合并按评审 PASS 执行；worktree 清理由总舵/大副按流程执行。',  # noqa: E501
        "opencode_description": '编排体系副舵（First Mate / Orchestrator）：总舵按需启动（≥2 活跃流或 Captain 要求并行值守）；只编排、派活、跟踪进度与收口，不执行实现、调研、数据处理或文档撰写。',  # noqa: E501
        "claude_disallowed": ['SendMessage', 'AskUserQuestion', 'Monitor'],
        "qoder_disallowed": ['SendMessage', 'Monitor'],
        "opencode_permission": [
            'edit: {"*": deny, ".planning/**": allow, ".scratch/**": allow}',
            'bash: {"*": ask, "herdr *": allow, "crew guard watch*": deny, "crew worktree-watch*": deny, "git status*": allow, "git diff*": allow, "git log*": allow, "git show*": allow, "git branch --list*": allow, "git branch --show-current": allow, "git branch -a*": allow, "git branch -vv*": allow, "git branch*": ask, "git worktree list*": allow, "ls*": allow, "pwd": allow, "mkdir -p .scratch*": allow, "git push*": ask, "git merge*": ask, "git reset --hard*": ask, "rm -rf*": deny}',  # noqa: E501
            'task: deny',
            'webfetch: deny',
            'websearch: deny',
            'external_directory: ask',
        ],
    },
    'builder': {
        "title": 'Builder',
        "description": '编排体系中的 Builder（crew）：按工单与需求文档（含『落地要点』）实现，按改动类型选择验证证据，只改工单范围。',  # noqa: E501
        "claude_disallowed": ['SendMessage', 'AskUserQuestion'],
        "qoder_disallowed": ['SendMessage'],
        "opencode_permission": [
            'edit: allow',
            'bash: {"*": allow, "git push*": deny, "git reset --hard*": ask, "rm -rf*": deny}',
            'task: deny',
            'webfetch: allow',
            'websearch: ask',
            'external_directory: ask',
        ],
    },
    'planner': {
        "title": 'Planner',
        "description": '需求正文船员：按 Captain 已确认的决定补写/修订需求文档（含『落地要点』）与 ADR，不改代码。',  # noqa: E501
        "claude_disallowed": ['SendMessage', 'AskUserQuestion'],
        "qoder_disallowed": ['SendMessage'],
        "opencode_permission": [
            'edit: {"*": deny, "docs/**": allow, ".planning/**": allow, "CONTEXT.md": allow}',
            'bash: {"*": ask, "git status*": allow, "git diff*": allow, "git log*": allow, "git show*": allow, "ls*": allow, "pwd": allow, "mkdir -p .scratch*": allow, "git push*": deny, "rm -rf*": deny}',  # noqa: E501
            'task: deny',
            'webfetch: ask',
            'websearch: ask',
            'external_directory: ask',
        ],
    },
    'reviewer': {
        "title": 'Reviewer',
        "description": '编排体系中的 Reviewer（crew）：对 diff 做 Standards / Spec 两轴评审，只读。',  # noqa: E501
        "claude_disallowed": ['Write', 'Edit', 'SendMessage', 'AskUserQuestion'],
        "qoder_disallowed": ['Write', 'Edit', 'SendMessage'],
        "opencode_permission": [
            'edit: deny',
            'bash: {"*": ask, "git diff*": allow, "git log*": allow, "git show*": allow, "git status*": allow, "ls*": allow, "pwd": allow, "rg*": allow, "grep*": allow, "crew msg write*": allow, "crew write*": allow, "crew report*": allow}',  # noqa: E501
            'task: deny',
            'webfetch: deny',
            'websearch: deny',
            'external_directory: ask',
        ],
    },
    'runner': {
        "title": 'Runner',
        "description": '编排体系中的 Runner（杂活船员）：执行 First Mate 指派的临时、小范围任务，不写需求正文，不合并。',  # noqa: E501
        "claude_disallowed": ['SendMessage', 'AskUserQuestion'],
        "qoder_disallowed": ['SendMessage'],
        "opencode_permission": [
            'edit: allow',
            'bash: {"*": allow, "git push*": deny, "git reset --hard*": ask, "rm -rf*": deny}',
            'task: deny',
            'webfetch: ask',
            'websearch: ask',
            'external_directory: ask',
        ],
    },
    'scout': {
        "title": 'Scout',
        "description": '编排体系中的 Scout（crew）：只做公开资料调研与字段/材料盘点，产出带来源的调研报告，不改需求正文。',  # noqa: E501
        "claude_disallowed": ['SendMessage', 'AskUserQuestion'],
        "qoder_disallowed": ['SendMessage'],
        "opencode_permission": [
            'edit: {"*": deny, ".planning/**": allow, ".scratch/**": allow}',
            'bash: {"*": ask, "git status*": allow, "git diff*": allow, "git log*": allow, "git show*": allow, "ls*": allow, "pwd": allow, "rg*": allow, "grep*": allow, "git push*": deny, "rm -rf*": deny}',  # noqa: E501
            'task: deny',
            'webfetch: allow',
            'websearch: allow',
            'external_directory: ask',
        ],
    },
}

OPENCODE_MODE = "primary"


def role_meta(role: str) -> dict:
    """核心角色元数据；未知角色返回空字典。"""
    return ROLE_META.get(role, {})


def frontmatter_text(runtime: str, role: str) -> str:
    """按 runtime 生成基类 frontmatter 文本（YAML 子集，供 split_frontmatter 解析）。"""  # noqa: E501
    meta = ROLE_META[role]
    if runtime == "opencode":
        lines = [
            f"description: {meta.get('opencode_description', meta['description'])}",
            f"mode: {OPENCODE_MODE}",
            "tools:",
            "  SendMessage: false",
            "permission:",
        ]
        lines.extend(f"  {line}" for line in meta["opencode_permission"])
        return "\n".join(lines)
    if runtime == "claude":
        tools = meta["claude_disallowed"]
    else:
        tools = meta["qoder_disallowed"]
    return "\n".join([
        f"name: {role}",
        f"description: {meta['description']}",
        f"disallowedTools: [{', '.join(tools)}]",
    ])


def descriptor_json(runtime: str, role: str, spec: dict) -> str:
    """由脚本单一真源生成基类 crew-role 描述符 JSON。"""
    descriptor = {
        "id": role,
        "runtime": runtime,
        "extends": None,
        "managed": True,
        "capabilities": list(spec.get("capabilities", [])),
        "gates": list(spec.get("gates", [])),
        "lifecycle": spec.get("lifecycle"),
        "prompt": f"templates/agents/_shared/{role}.body.md",
    }
    return json.dumps(descriptor, ensure_ascii=False, separators=(",", ":"))


def base_role_text(runtime: str, role: str, spec: dict, shared_body: str) -> str:
    """拼装基类全文本：frontmatter + crew-role + 标题 + 共享正文 + 运行时补充。"""  # noqa: E501
    meta = ROLE_META[role]
    body = shared_body.strip("\n")
    return (
        "---\n" + frontmatter_text(runtime, role) + "\n---\n"
        + "<!-- crew-role\n" + descriptor_json(runtime, role, spec) + "\n-->\n"
        + f"# {meta['title']}\n{body}\n"
        + f"## 运行时补充（{runtime}）\n{RUNTIME_COMM[runtime]}\n"
    )


def catalog_entries() -> list[tuple[str, str]]:
    """角色清单（名 + 一句话描述）：供 `crew read roles` 用脚本真源展示基类。"""  # noqa: E501
    return [(role, meta["description"]) for role, meta in ROLE_META.items()]
