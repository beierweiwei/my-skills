# 剧本：agents-md-slimming（AGENTS 瘦身与维护）
> 技能层通用剧本；项目同名剧本放 `.planning/playbooks/agents-md-slimming.md` 覆盖。解析契约见 `README.md`。方法依据 `writing-for-agents` 技能（single source of truth / progressive disclosure / context pointers / pruning）。
## 适用与退出条件
- 适用：项目 `AGENTS.md` 体量膨胀或职责混杂，需要诊断并给出「通用约定 + 指针」方案。
- 不适用：单条路径/措辞修正；技能源、角色模板、受管正文瘦身；角色覆盖层/CONTEXT/BOOT 走 `role-context-slimming.md`。
- 退出：方案（逐条 keep/move/delete + 落点 + 预计节省 + 风险）与只读证据交付；**本剧本不修改 `AGENTS.md`**。
## Phases
### Phase 1: 圈定输入与只读边界
- owner: firstmate
- [ ] 列输入：`AGENTS.md` + 真源（`CONTEXT.md`、`docs/`、技能 `references/`、`.planning/`）；声明只读、证据写独立路径
- [ ] 记录基线 `wc -l -c`、`sha256sum`、`git status --short`，收口复核一致
- **Status:** pending
### Phase 2: 分节量化
- owner: scout
- [ ] 按 `##`/`###` 切节统计行数、字节与占比，产出可复算账本（合计 = 文件总量）
- [ ] `AGENTS.md` 只留一行编排引用；受管正文在 `docs/crew/AGENTS-orchestration.md`，不参与本剧本
- **Status:** pending
### Phase 3: 重复、过期与失焦识别
- owner: scout
- [ ] 跨文件重复：与项目真源、技能 `references/` 逐句与语义比对（语义重复人工判定）
- [ ] 过期失效：被引用路径 `test -e`/`grep` 校验并核对反向引用
- [ ] 失焦识别：交付纪律、决策链、角色动作、进度规则写成常驻正文的段落标为结构性外移候选
- **Status:** pending
### Phase 4: 分类与目标落点
- owner: scout
- [ ] 按四原则逐条给 keep / move / delete；move 写落点（`docs/<主题>.md`、`CONTEXT.md`、需求/验收、技能 `references/`）与指针措辞
- [ ] 列「不宜删」清单（项目红线、客户口径、技能兜不住的规则）并说明理由
- **Status:** pending
### Phase 5: 产出移植方案并交确认
- owner: firstmate
- [ ] 逐条 diff 草案（原文 → 替换）+ 预计节省 + 风险（谁在读/反向引用/断编号）
- [ ] 分批：零风险去重 → 摘要化/指针化 → 结构性外移；未获授权即退出
- **Status:** pending
### Phase 6: 实施后验证与证据
- owner: builder
- [ ] 实施流完成后跑 `doctor --only agents.block`、`doctor --only docs.pointers`；块外 diff 只含方案内条目
- [ ] `grep` 确认无重复正文、无断链指针、反向引用有效；复算 `wc -l -c` 对账并落盘
- [ ] 未授权实施时留痕跳过：`- [x] 实施后验证（跳过：方案交付即退出，改动未授权）`
- **Status:** pending
### Phase 7: 交付与退出
- owner: firstmate
- [ ] 交付：方案、报告路径、未决项单列；结论与来源层用 `crew ops plan decision` 记入流 plan `## Decisions Made`
- **Status:** pending
## 跳过规则
- 可跳过：Phase 6 实施后验证（方案交付即退出）；不可跳过：基线记录、分节量化、不宜删清单、报告落盘。
