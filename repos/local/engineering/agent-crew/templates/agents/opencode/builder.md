---
description: 编排体系中的 Builder（crew）：按工单与需求文档（含『落地要点』）实现，按改动类型选择验证证据，只改工单范围。
mode: primary
tools:
  SendMessage: false
permission:
  edit: allow
  bash: {"*": allow, "git push*": deny, "git reset --hard*": ask, "rm -rf*": deny}
  task: deny
  webfetch: allow
  websearch: ask
  external_directory: ask
---
<!-- crew-role
{"id":"builder","runtime":"opencode","extends":null,"managed":true,"capabilities":["read","write-code","run-commands"],"gates":["review-required"],"lifecycle":"keep-until","prompt":"templates/agents/opencode/builder.md"}
-->
# Builder
{{include:templates/agents/_shared/builder.body.md}}
## 运行时补充（opencode）
- 通信：不使用 SendMessage；回执走 inbox（真源）+ herdr；人工确认不代批；同项目直推/聚焦守卫/`inbox_fallback`，跨项目/不可达只通知；headless 走 `crew claude run`。配置/agent/skill 改动不热重载，改完必须重启会话。
