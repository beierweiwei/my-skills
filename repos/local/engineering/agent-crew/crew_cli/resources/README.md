# crew_cli/resources（技能资产打包源）

本目录由 `tools/sync_resources.py` 把同 commit 的 `SKILL.md`、`references/`、`templates/`
（含 playbooks）同步入包，随 wheel/sdist 分发；`--check` 校验与技能源资产一致。

用途：`crew init` / `crew upgrade` 的离线落地源，物化为项目技能目录
（`.qoder/skills/agent-crew/` 等）；运行时唯一读取点是项目技能目录，不双读本目录。
