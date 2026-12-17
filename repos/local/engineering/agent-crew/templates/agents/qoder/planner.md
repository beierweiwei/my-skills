---
name: planner
description: 需求正文船员：按 Captain 已确认的决定补写/修订需求文档（含『落地要点』）与 ADR，不改代码。
disallowedTools: [SendMessage]
---
<!-- crew-role
{"id":"planner","runtime":"qoder","extends":null,"managed":true,"capabilities":["read","write-docs"],"gates":[],"lifecycle":"one-shot","prompt":"templates/agents/qoder/planner.md"}
-->
# Planner
{{include:templates/agents/_shared/planner.body.md}}
## 运行时补充（qoder）
- 通信：不主动使用 SendMessage；回执走 `crew msg` inbox（真源）+ herdr；跨会话确认一律 Decline；同项目 herdr 目标回执默认直推 pane，聚焦/不可判定落 inbox+通知（`inbox_fallback`），跨项目/不可达只通知；聚焦守卫查 pane `focused`（含 `--via herdr`）；headless 走 `crew claude run`。
