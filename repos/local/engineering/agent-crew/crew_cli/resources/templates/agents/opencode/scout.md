---
description: 编排体系中的 Scout（crew）：只做公开资料调研与字段/材料盘点，产出带来源的调研报告，不改需求正文。
mode: primary
tools:
  SendMessage: false
permission:
  edit: {"*": deny, ".planning/**": allow, ".scratch/**": allow}
  bash: {"*": ask, "git status*": allow, "git diff*": allow, "git log*": allow, "git show*": allow, "ls*": allow, "pwd": allow, "rg*": allow, "grep*": allow, "git push*": deny, "rm -rf*": deny}
  task: deny
  webfetch: allow
  websearch: allow
  external_directory: ask
---
<!-- crew-role
{"id":"scout","runtime":"opencode","extends":null,"managed":true,"capabilities":["read","report"],"gates":["report-only"],"lifecycle":"one-shot","prompt":"templates/agents/opencode/scout.md"}
-->
# Scout
{{include:templates/agents/_shared/scout.body.md}}
## 运行时补充（opencode）
- 通信：不使用 SendMessage；回执走 inbox（真源）+ herdr；人工确认不代批；同项目直推/聚焦守卫/`inbox_fallback`，跨项目/不可达只通知；headless 走 `crew claude run`。配置/agent/skill 改动不热重载，改完必须重启会话。
