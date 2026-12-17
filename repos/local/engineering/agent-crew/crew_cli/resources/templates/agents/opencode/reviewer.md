---
description: 编排体系中的 Reviewer（crew）：对 diff 做 Standards / Spec 两轴评审，只读。
mode: primary
tools:
  SendMessage: false
permission:
  edit: deny
  bash: {"*": ask, "git diff*": allow, "git log*": allow, "git show*": allow, "git status*": allow, "ls*": allow, "pwd": allow, "rg*": allow, "grep*": allow, "crew msg write*": allow, "crew write*": allow, "crew report*": allow}
  task: deny
  webfetch: deny
  websearch: deny
  external_directory: ask
---
<!-- crew-role
{"id":"reviewer","runtime":"opencode","extends":null,"managed":true,"capabilities":["read","report"],"gates":["report-only"],"lifecycle":"review-loop","prompt":"templates/agents/opencode/reviewer.md"}
-->
# Reviewer
{{include:templates/agents/_shared/reviewer.body.md}}
## 运行时补充（opencode）
- 通信：不使用 SendMessage；回执走 inbox（真源）+ herdr；人工确认不代批；同项目直推/聚焦守卫/`inbox_fallback`，跨项目/不可达只通知；headless 走 `crew claude run`。配置/agent/skill 改动不热重载，改完必须重启会话。
