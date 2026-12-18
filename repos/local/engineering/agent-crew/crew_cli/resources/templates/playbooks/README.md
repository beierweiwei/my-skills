# 剧本库（playbook）
> 谁可以读：总舵、大副
> 剧本＝派活的方法模板：给出阶段与步骤骨架，**不是规则源**，不新增规则、不复制红线；规则按索引路由（回执 `receipts.md`、派活 `orchestration-core.md`、审查 `review.md`）。
## 两层库
| 层 | 位置 | 说明 |
|---|---|---|
| 通用层（技能层） | `templates/playbooks/` | 随技能分发；不复制进项目 |
| 项目层 | `.planning/playbooks/` | 项目特有剧本；同名覆盖技能层 |
- 解析顺序：`.planning/playbooks/<name>.md` → `templates/playbooks/<name>.md` → 都无匹配不硬套，按 firstmate-dispatch 通用派活 SOP 拆任务。
- 项目层骨架由 init 渲染 `templates/project/playbooks-README.md` 生成；已存在不重建。
## 现有剧本
| 剧本 | 适用任务类型 |
|---|---|
| `autonomous-run.md` | 目标可写成可检查谓词、授权内连续自主推进 |
| `babysit.md` | 已派活在跑，收尾监护并逐个清阻塞到人工线 |
| `session-pickup.md` | 换舵/重启后接续前任，不重做已完成 |
| `investigation.md` | 只读调研、方案对比与结论输出 |
| `arena.md` | 形状敏感、需多候选择优的方案/设计 |
| `release.md` | 技能版本发布/升级（八 Phase：版本→证据→同步→用户目录→升级体检→重启交接→维护循环→收口） |
| `auth-copy-cleanup.md` | 合并/推送/清理口径文案清理（含 frontmatter 与生成物） |
| `maintain-verification.md` | 验证技能维护循环：source wave + live pass 审漂移，结论 clean/changed/blocked |
| `agents-md-slimming.md` | AGENTS 瘦身与维护流程 |
| `role-context-slimming.md` | 角色覆盖层/CONTEXT/BOOT 瘦身：分诊、只留增量、体积复算 |
| `skill-doc-slimming.md` | 技能规则/编排/参考文档精简：逐节分诊、脚本优先、唯一正文迁移与全量校验 |
| `rework-reset.md` | 同 task/fix 回执 ≥3 或 ≥3 轮返工：重置需求、验收与切片 |
| `adversarial-review.md` | 关键决策实施前独立对抗审查（见 `references/review.md` D7） |
| `real-action-verification.md` | 真实发送/外部可见动作验证：前置、产品路径、双时点取证、熔断 |
| `dispatch-preflight.md` | 派单前置检查：原设计意图、依赖优先级、可自动运行性、决策前置、攒批 |
- `maintain-verification.md` 于发布执行完成后、最终收口回执前当轮启动，最迟下个工作会话，每周复盘兜底；`babysit.md` 管已派活在跑的流，`autonomous-run.md` 从目标谓词连续推进。
## 通用约定与解析契约
1. 选板铺设：剧本名与来源层用 `crew ops plan decision` 记入流 plan `## Decisions Made`；每个 Phase（标题、`- owner:`、步骤、Status）逐字铺进 `task_plan.md` 的 `## Phases`，不擅改顺序。
2. 跳过留痕：不执行的步骤改写为 `- [x] <步骤>（跳过：<原因>）`，禁止删行；原因用 `crew ops plan decision` 记 `## Decisions Made`。
3. 报告落盘与运行记录见 `references/receipts.md`/`maintain-verification.md`；角色→模型见 `references/orchestration-core.md`「§0」；选板升档见 `templates/skills/firstmate-dispatch/SKILL.md` §2.1。
4. 解析契约（硬）：每剧本 ≥1 个 `### Phase N: <中文阶段名>` 且全在 `## Phases` 节内，节外不得出现 `### Phase` 或 Status 行；每 Phase 恰一行 `- **Status:** pending`（铺入 plan 后改状态）；Phase 条目只允许 `- [ ]` / `- [x]` / `- owner:` / `- plan:` / `- 依赖:` / `- 在途:`。
5. 项目特有剧本放 `.planning/playbooks/`；校验 `crew plan status --playbooks templates/playbooks`。
