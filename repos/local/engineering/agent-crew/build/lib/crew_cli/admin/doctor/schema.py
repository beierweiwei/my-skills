"""doctor schema 子步骤函数（config.schema / agents.config）。"""

from __future__ import annotations

from .common import (
    AGENT_BACKENDS,
    CORE_IDS,
    GUARD_BLOCKED_GRACE_DEFAULT,
    GUARD_BLOCKED_REPEAT_DEFAULT,
)


def _schema_dispatch_dedupe_problems(value) -> list[str]:
    """T235：dispatchDedupe 子键校验（mode/近似阈值/窗口）。"""
    if not isinstance(value, dict):
        return [f"dispatchDedupe 应为对象：{value!r}"]
    problems: list[str] = []
    mode = value.get("mode", "enforce")
    if mode not in ("enforce", "warn", "off"):
        problems.append(f"dispatchDedupe.mode 非法：{mode!r}（enforce|warn|off）")
    near = value.get("nearDuplicate", "warn")
    if near not in ("warn", "off"):
        problems.append(
            f"dispatchDedupe.nearDuplicate 非法：{near!r}（warn|off）")
    for key, kind, low in (("nearJaccard", float, 0.0),
                           ("nearHamming", int, 0),
                           ("taskWindowMinutes", (int, float), 0),
                           ("digestWindowMinutes", (int, float), 0),
                           ("intentTtlMinutes", (int, float), 0),
                           ("maxSupersedesPerHour", int, 1)):
        if key not in value:
            continue
        item = value[key]
        if isinstance(item, bool) or not isinstance(item, kind) or item < low:
            problems.append(f"dispatchDedupe.{key} 非法：{item!r}")
    return problems


def _schema_capacity_problems(capacity) -> list[str]:
    if not isinstance(capacity, dict):
        return [f"capacity 应为对象：{capacity!r}"]
    problems: list[str] = []
    warn, hard = capacity.get("warn"), capacity.get("hard")
    if not isinstance(warn, int) or isinstance(warn, bool) or warn < 1:
        problems.append(f"capacity.warn 应为 ≥1 整数：{warn!r}")
    if (not isinstance(hard, int) or isinstance(hard, bool)
            or not isinstance(warn, int) or hard <= warn):
        problems.append(
            f"capacity.hard 应为整数且 > warn（1 ≤ warn < hard）："
            f"warn={warn!r} hard={hard!r}")
    return problems


def _schema_occupancy_problems(occupancy) -> list[str]:
    """T85：occupancy 只承载非阻断策略；未知键不再静默（doctor 保守）。"""
    if not isinstance(occupancy, dict):
        return [f"occupancy 必须是对象：{occupancy!r}"]
    problems: list[str] = []
    unknown = sorted(set(occupancy) - {"warnUnclaimed"})
    if unknown:
        problems.append(f"occupancy 未知键：{unknown}")
    flag = occupancy.get("warnUnclaimed")
    if flag is not None and not isinstance(flag, bool):
        problems.append(f"occupancy.warnUnclaimed 必须是布尔：{flag!r}")
    return problems


def _schema_retro_problems(retro) -> list[str]:
    if not isinstance(retro, dict):
        return [f"retro 必须是对象：{retro!r}"]
    problems: list[str] = []
    enabled = retro.get("enabled")
    if enabled is not None and not isinstance(enabled, bool):
        problems.append(f"retro.enabled 必须是布尔：{enabled!r}")
    period = retro.get("periodDays")
    if period is not None and (
            isinstance(period, bool) or not isinstance(period, int)
            or not 1 <= period <= 30):
        problems.append(f"retro.periodDays 必须是 1–30 的整数：{period!r}")
    return problems


def _schema_guard_problems(guard) -> list[str]:
    if not isinstance(guard, dict):
        return [f"guard 必须是对象：{guard!r}"]
    problems: list[str] = []
    for key in ("blockedRepeatMinutes", "blockedGraceMinutes"):
        value = guard.get(key)
        if value is not None and (
                isinstance(value, bool) or not isinstance(value, int)
                or not 1 <= value <= 240):
            problems.append(f"guard.{key} 必须是 1–240 的整数：{value!r}")
    repeat = guard.get("blockedRepeatMinutes")
    grace = guard.get("blockedGraceMinutes")
    effective_repeat = (
        repeat if isinstance(repeat, int) and not isinstance(repeat, bool)
        else GUARD_BLOCKED_REPEAT_DEFAULT)
    effective_grace = (
        grace if isinstance(grace, int) and not isinstance(grace, bool)
        else GUARD_BLOCKED_GRACE_DEFAULT)
    if effective_repeat > effective_grace:
        problems.append(
            "guard.blockedRepeatMinutes 必须 <= guard.blockedGraceMinutes："
            f"effective repeat={effective_repeat} > grace={effective_grace}"
            "（缺省值 repeat=15、grace=30）；"
            "repeat 是重复叫醒间隔，grace 是累计提示阈值；"
            "repeat 更大时 grace 提示要等到下一次叫醒才出现；"
            f"下一步：把 blockedRepeatMinutes 调低到 <= {effective_grace}，"
            f"或把 blockedGraceMinutes 调高到 >= {effective_repeat}")
    return problems


def _schema_guard_warnings(guard) -> list[str]:
    guard_cfg = guard if isinstance(guard, dict) else {}
    rounds_value = guard_cfg.get("helmMissingRounds")
    if rounds_value is not None and (
            isinstance(rounds_value, bool) or not isinstance(rounds_value, int)
            or not 1 <= rounds_value <= 60):
        return [
            f"guard.helmMissingRounds 非法（{rounds_value!r}）：应为 1–60 的整数；"
            "crew-guard 运行时 fail-safe 到 3"]
    return []


def _schema_roles_problems(roles, role_entries_fn) -> list[str]:
    if roles is None:
        return ["缺 roles.enabled"]
    if not isinstance(roles, dict) or not isinstance(roles.get("enabled"), list) \
            or not roles.get("enabled"):
        return ["roles.enabled 必须是非空数组"]
    problems: list[str] = []
    known = CORE_IDS | {entry["id"] for entry in role_entries_fn()}
    unknown_roles = sorted(set(roles["enabled"]) - known)
    if unknown_roles:
        problems.append(f"roles.enabled 含未知角色：{unknown_roles}")
    if not ({"helm", "firstmate"} & set(roles["enabled"])):
        problems.append("roles.enabled 至少保留一个 dispatch 角色（helm/firstmate）")
    return problems


def _agents_roles_problems(roles, entry_problems_fn) -> list[str]:
    problems: list[str] = []
    for role, entry in sorted(roles.items()):
        if not isinstance(role, str) or not role:
            problems.append(f"agents.roles 键非法：{role!r}")
        elif not isinstance(entry, dict):
            problems.append(f"agents.roles.{role} 必须是对象")
        else:
            problems.extend(entry_problems_fn(f"roles.{role}", entry))
    return problems


def _agents_playbooks_problems(playbooks, roles, entry_problems_fn) -> list[str]:
    problems: list[str] = []
    for name, entry in sorted(playbooks.items()):
        if not isinstance(entry, dict):
            problems.append(f"agents.playbooks.{name} 必须是对象")
            continue
        refs = entry.get("roles")
        if refs is None:
            continue
        if not isinstance(refs, dict):
            problems.append(f"agents.playbooks.{name}.roles 必须是对象")
            continue
        for role, role_entry in sorted(refs.items()):
            prefix = f"playbooks.{name}.roles.{role}"
            if role != "default" and role not in roles:
                problems.append(
                    f"agents.{prefix} 未在 agents.roles/default 中定义")
            if not isinstance(role_entry, dict):
                problems.append(f"agents.{prefix} 必须是对象")
                continue
            problems.extend(entry_problems_fn(prefix, role_entry))
    return problems


def _agents_used_backends(default, roles, playbooks) -> set[str]:
    used: set[str] = set()
    for entry in [default, *roles.values()]:
        if isinstance(entry, dict) and entry.get("backend") in AGENT_BACKENDS:
            used.add(entry["backend"])
    for entry in playbooks.values():
        refs = entry.get("roles") if isinstance(entry, dict) else None
        if not isinstance(refs, dict):
            continue
        for role_entry in refs.values():
            if isinstance(role_entry, dict) \
                    and role_entry.get("backend") in AGENT_BACKENDS:
                used.add(role_entry["backend"])
    return used



