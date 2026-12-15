# 角色执行细则（T256：旧摘录已移除）

> T256 清除了本文件内迁移自旧版模板的正文摘录（内容已过时、与现行规则和优先级口径冲突），不构成现行规则。

当前唯一真源：

- 角色模板：`templates/agents/_shared/*.body.md`（共享正文）与 `templates/agents/<runtime>/<role>.md`（运行时补充；平台差异由 `scripts/dispatch.py` 抹平）。
- 编号规则正文：`references/crew-rules.md`（索引）、`references/receipts.md`、`references/crew-acceptance.md`、`references/verification-redlines.md`、`references/review.md`、`references/plan-discipline.md`、`references/orchestration-core.md`、`references/role-extension.md`。
- 优先级：项目规则优先级最高；与技能规则或角色定义冲突时以项目规则为准；项目规则与角色定义由运行时注入，禁止重复整读。
