#!/usr/bin/env python3
"""总舵启动配置读取与 agent 名派生（工单 D-helm-fix：herdr agent 名同机全局唯一）。

用法：python3 helm_agent_name.py [--set <名>] <项目根>
输出：可直接 eval 的 KEY=value 赋值行（供 start-helm.sh 消费）：
  AGENT_NAME      herdr agent 实例名（同机全局唯一）
  TAB_LABEL       总舵 tab 标签（默认「总舵」）
  EXPECTED_MODEL  期望模型（默认空=只提示实测值，不做断言）
  PORTFOLIO_DIR   portfolio 目录（默认 .planning/portfolio）
  DOC_CONTEXT     术语表文档名（默认 CONTEXT.md）

agent 名规则：配置 helm.agentName 优先（用户自负合法性）；
未配置时派生 helm-<projectName slug>（projectName 取配置，空则用目录名）；
slugify：小写、[a-z0-9_-] 以外字符收敛为单个 -、去首尾 -；结果为空时兜底 project
（纯中文目录名等场景；撞名由 start-helm.sh 友好提示引导显式配置）。
配置文件缺失/损坏时按内置默认处理（与 plan-status 口径一致，不静默改写配置）。

`--set <名>`（T102）：把 helm.agentName 原子写回配置（换舵/start-helm 用）；
名非法或配置不可解析时拒绝写入并 rc=2，只改该键、其余字段原样保留。"""

from __future__ import annotations

import json
import pathlib
import re
import shlex
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import crew_util  # noqa: E402  # 原子写唯一实现

FIXED_SLUG = "project"
NAME_RE = re.compile(r"^[a-z0-9_-]+$")  # 与 dispatch.INSTANCE_NAME_RE 同口径
CONFIG_REL = pathlib.Path(".crew") / "orchestration.json"
LEGACY_CONFIG_REL = pathlib.Path(".planning") / "orchestration.json"


def slugify(name: str) -> str:
    """herdr agent 名合法化：小写、非法字符收敛为单个 -、去首尾 -。"""
    s = name.strip().lower()
    s = re.sub(r"[^a-z0-9_-]+", "-", s)
    return s.strip("-")


def load_config(root: pathlib.Path) -> dict:
    p = root / ".crew" / "orchestration.json"
    if not p.exists():
        p = root / ".planning" / "orchestration.json"
    if not p.exists():
        return {}
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        print(f"警告：配置文件损坏（{p}），已用内置默认值；请修复或删除后重跑。", file=sys.stderr)
        return {}
    return cfg if isinstance(cfg, dict) else {}


def get(cfg: dict, *keys, default=""):
    cur = cfg
    for k in keys:
        if not isinstance(cur, dict) or k not in cur:
            return default
        cur = cur[k]
    return default if cur is None else cur


def resolve_agent_name(root: pathlib.Path, cfg: dict | None = None) -> str:
    """helm 的 herdr agent 实例名：配置 helm.agentName 优先，否则派生。"""
    if cfg is None:
        cfg = load_config(root)
    configured = str(get(cfg, "helm", "agentName", default="")).strip()
    if configured:
        return configured
    slug = slugify(str(get(cfg, "projectName", default="")))
    if not slug:
        slug = slugify(root.name) or FIXED_SLUG
    return f"helm-{slug}"


def write_agent_name(root: pathlib.Path, name: str) -> bool:
    """把 helm.agentName 原子写回配置；返回是否有改动。

    只改该键，其余字段保持原顺序；名非法/配置不可解析抛 ValueError（拒绝写）。
    """
    name = name.strip()
    if not NAME_RE.match(name):
        raise ValueError(f"agent 名非法：{name!r}（要求 {NAME_RE.pattern}）")
    path = root / CONFIG_REL
    if not path.is_file() and (root / LEGACY_CONFIG_REL).is_file():
        path = root / LEGACY_CONFIG_REL
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"配置不可读或非 JSON：{path}：{exc}") from exc
    if not isinstance(cfg, dict):
        raise ValueError(f"配置必须是 JSON 对象：{path}")
    helm = cfg.get("helm")
    if not isinstance(helm, dict):
        helm = {}
        cfg["helm"] = helm
    if helm.get("agentName") == name:
        return False
    helm["agentName"] = name
    if path != root / CONFIG_REL and path == root / LEGACY_CONFIG_REL:
        path = root / CONFIG_REL
    crew_util.atomic_write_json(path, cfg)
    return True


def main(argv: list[str]) -> int:
    prog, args = pathlib.Path(argv[0]).name, list(argv[1:])
    set_name: str | None = None
    if args and args[0] == "--set":
        if len(args) < 3:
            print(f"用法：{prog} --set <名> <项目根>", file=sys.stderr)
            return 2
        set_name, args = args[1], args[2:]
    if len(args) != 1:
        print(f"用法：{prog} [--set <名>] <项目根>", file=sys.stderr)
        return 2
    root = pathlib.Path(args[0]).resolve()
    if set_name is not None:
        try:
            changed = write_agent_name(root, set_name)
        except ValueError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2
        state = "已写入" if changed else "未变化"
        print(f"helm.agentName={shlex.quote(set_name.strip())}（{state}）")
        return 0
    cfg = load_config(root)
    out = [
        ("AGENT_NAME", resolve_agent_name(root, cfg)),
        ("TAB_LABEL", str(get(cfg, "helm", "tabLabel", default="总舵"))),
        ("EXPECTED_MODEL", str(get(cfg, "helm", "expectedModel", default=""))),
        ("PORTFOLIO_DIR", str(get(cfg, "portfolioDir", default=".planning/portfolio"))),
        ("DOC_CONTEXT", str(get(cfg, "docNames", "context", default="CONTEXT.md"))),
    ]
    for key, value in out:
        print(f"{key}={shlex.quote(value)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
