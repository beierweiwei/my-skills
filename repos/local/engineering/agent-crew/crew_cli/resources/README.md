# crew_cli/resources（构建期资源占位）

运行时资源唯一读取点是项目技能目录（`.qoder/skills/agent-crew/` 等），见
`.planning/cli-refactor/proposal.md` §5.2–5.4。

本目录只作 `init`/`upgrade` 物化项目技能目录的源；由 `tools/sync_resources.py`
在构建/发布打包期从同仓技能资产（`SKILL.md`、`references/`、`templates/`）同步，
不手写双份真源。P1 不提交资产副本，只保留本说明与包初始化。
