# 剧本库（playbook）

> 用途：剧本库索引与通用约定｜何时读：派活前选剧本｜体量：≈6KB｜章节：两层库、剧本清单、路由｜下一跳：具体剧本文件；规则见 references/crew-rules.md
> 剧本＝派活的方法模板：按任务类型给出阶段与步骤骨架，**不是规则源**。可执行规则正文按索引 `references/crew-rules.md` 路由（回执/写入见 `receipts.md`、派活/状态机见 `dispatch.md`、审查见 `review.md`），剧本不新增规则、不复制红线。
> 解析契约与流 plan 一致，出处为 `templates/plans/stream-task_plan.md` 头部注释与 `references/plan-discipline.md` §2。

## 两层库

| 层 | 位置 | 说明 |
|---|---|---|
| 通用层（技能层） | `templates/playbooks/` | 随技能分发；**不复制进项目** |
| 项目层 | `.planning/playbooks/` | 项目特有剧本；同名文件覆盖技能层，未覆盖的按技能层解析 |

- 派活解析顺序：`.planning/playbooks/<name>.md` → `templates/playbooks/<name>.md` → 两层都无匹配时不硬套，按 firstmate-dispatch 通用派活 SOP 拆任务。
- 项目层骨架由 init 渲染 `templates/project/playbooks-README.md` 生成；已存在不重建，项目自有内容不被技能升级覆盖。

## 现有剧本

| 剧本 | 适用任务类型 |
|---|---|
| `autonomous-run.md` | 目标可写成可检查谓词、授权内需要连续自主推进的流 |
| `babysit.md` | 已派活在跑，需收尾监护、逐个清阻塞到人工线 |
| `session-pickup.md` | 换舵/重启后接续前任：读 plan/progress/inbox，不重做已完成 |
| `investigation.md` | 只读调研、方案对比与结论输出，不产生代码改动 |
| `arena.md` | 形状敏感、需多候选择优的方案/设计（经济档默认 2 候选、跳过评委） |
| `release.md` | 技能版本发布/升级（版本五处、合并点证据核对（不重复跑）、同步 push、用户目录刷新、项目升级、升级后重启与可交接检查、安装后验证技能检查、发布后维护循环先于收口回执；发布不跑测试套件） |
| `auth-copy-cleanup.md` | 合并/推送的决策口径、清理动作口径、红线措辞、默认决策清单等跨文件文案清理（扫描面含 frontmatter description 与生成物快照） |
| `maintain-verification.md` | 验证技能维护循环：source wave + live pass 审计 feature map 漂移；结论 clean/changed/blocked |
| `agents-md-slimming.md` | AGENTS 瘦身与维护流程 |
| `role-context-slimming.md` | 角色覆盖层/CONTEXT/BOOT 启动上下文瘦身（T182）：基类与覆盖层分诊、只留增量、体积复算 |
| `rework-reset.md` | 同一 task/fix 回执 ≥3 或同一功能 ≥3 轮返工：停手归集、根因归类、补验收、重开需求定稿、对抗审查、切片重排、交付验收 |
| `adversarial-review.md` | 涉主数据/架构口径/验收口径/数据安全/范围变更的关键决策实施前：独立对抗审查、挑战清单、阻断清零与证据落点 |
| `real-action-verification.md` | 真实发送/外部可见动作类验证：前置检查、产品路径执行、双时点取证、顶层验证、停止/熔断与证据清单 |
| `dispatch-preflight.md` | 派单前置检查（FB-055）：每次排计划前逐 Phase 过——Phase 0 原设计意图审查与行为参数给依据、依赖/优先级两轴、可自动运行性、决策前置、攒批规则；项目层同名剧本可扩展 |

- 触发与范围：`maintain-verification.md` 于发布执行完成（最终收口回执前）当轮启动，最迟下一个工作会话；每周复盘兜底。范围＝完整执行维护剧本 Phase 1–6；不替代不可跳过项（细则见该剧本）。
- 触发与范围：`adversarial-review.md` 于关键决策（主数据/架构口径/验收口径/数据安全/范围变更）实施前必走，Captain 直令不豁免（取证可并行）；阻断清零才实施，报告与回执成对。
- `babysit.md` 保留、不与 `autonomous-run.md` 合并：babysit 监督**已派活在跑**的流（前沿逐片收口、逐个清阻塞、去抖、停在人工线），autonomous-run 从**目标谓词**出发连续推进；babysit 的唤醒与检查点节奏已引用 autonomous-run Phase 2，不重复。

## 剧本通用约定

所有剧本共用以下约定，正文只列本剧本特有条款，通用部分不重复：

1. 选板与铺设：按任务类型选剧本，剧本名与来源层（项目层/技能层）记入该流 plan 的 `## Decisions Made`；剧本每个 Phase（标题、`- owner:`、步骤、Status 行）**逐字铺进**该流 `task_plan.md` 的 `## Phases`，不擅改阶段顺序。
2. 跳过留痕：不执行的步骤改写为 `- [x] <步骤>（跳过：<原因>）`，禁止直接删行；跳过与改序原因记入 `## Decisions Made`。各剧本「跳过规则」节只列本剧本的可跳过/不可跳过项。
3. 报告落盘：唯一正文见 `maintain-verification.md`「运行记录」——禁止正文进 Bash 命令文本；qoder 用 `crew-write.py --from-transcript`，claude/opencode 通道与分段兜底见该节。本库其余剧本只引用，不复制。
4. 选板与升档：经济档默认与升档条件、升档判断权见 `templates/skills/firstmate-dispatch/SKILL.md` §2.1。
5. 角色→模型选择：配置位置、优先级、透传与审计口径见 `references/dispatch.md`「角色→模型选择」；剧本正文只声明 owner 角色，不写模型/后端。

## 解析契约（硬）

- 每个剧本 ≥1 个 `### Phase N: <中文阶段名>`，全部位于 `## Phases` 节内；节外说明文字不得出现 `### Phase` 或 Status 行。
- 每 Phase 恰一行 Status 行，写法 `- **Status:** pending`（与流 plan 模板一致，解析器接受有无行首 `- `）；铺入 plan 后按实际进度改 `pending|in_progress|complete`。
- Phase 条目只用 `- [ ]` / `- [x]` / `- owner:` / `- plan:`，与 `plan-status.py --help` 及流 plan 骨架一致。

## 新增剧本

- 项目特有剧本放项目层 `.planning/playbooks/`：复制技能层同名文件再改写，或按契约新建 `<name>.md`。
- 通用价值高、跨项目可用的剧本才进技能层 `templates/playbooks/`，随版本发布。

## 校验

```bash
python3 scripts/plan-status.py --playbooks .planning/playbooks   # 项目层
python3 scripts/plan-status.py --playbooks templates/playbooks   # 技能层（技能源仓内）
```
