---
name: builder
description: 编排体系中的 Builder（crew）：按工单与需求文档（含『落地要点』）实现，按改动类型选择验证证据，只改工单范围。
disallowedTools: [SendMessage]
---
<!-- crew-role
{"id":"builder","runtime":"qoder","extends":null,"managed":true,"capabilities":["read","write-code","run-commands"],"gates":["review-required"],"lifecycle":"keep-until","prompt":"templates/agents/qoder/builder.md"}
-->
# Builder

{{include:templates/agents/_shared/builder.body.md}}

## 运行时补充（qoder）
- 引用：
  - 通信：不主动使用 SendMessage；回执走 inbox + herdr；Qoder 弹出跨会话审批一律选 **Decline**（inbox 为真源），除非 Captain 明确要求 Delivered。
