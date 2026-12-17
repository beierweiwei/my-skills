# 剧本：rework-reset（返工重置）
> 技能层通用剧本；项目同名剧本放 `.planning/playbooks/rework-reset.md` 覆盖。解析契约见 `README.md`。重置只重排顺序与验收节点，不复制规则正文、不新增红线。
## 适用与退出条件
- 适用：同一 task/fix 回执 ≥3 或同一功能 ≥3 轮返工，或验收反复不过、需求口径不可信；不适用单点小 bug 与首次返工。
- 退出：交付验收完成 + Captain 确认重置结论 + 证据齐备；未确认不得重开下游派活。
## Phases
### Phase 1: 停手与事实归集
- owner: firstmate
- [ ] 停新增补丁与派活，冻结在跑切片（只收口与取证）；逐项列「已声称完成 / 实际证据 / 缺口」
- **Status:** pending
### Phase 2: 根因归类
- owner: scout
- [ ] 按需求口径/验收缺失/实现缺陷/外部依赖四类归因、同类合并；每条写触发证据与影响面，不写方案
- **Status:** pending
### Phase 3: 先补验收
- owner: planner
- [ ] 无验收文档（`docNames.accept`）先建；已有则按根因补缺口与复算路径；验收项引用需求编号（`docNames.req`），证据位置与失败处理写清
- **Status:** pending
### Phase 4: 重开需求定稿
- owner: firstmate
- [ ] 按 `dispatch-preflight.md` Phase 0/1/3 过原设计意图、依赖与优先级、Captain 决策前置项；口径/范围/流程图节点逐项重确认
- [ ] Captain 签认重置范围与验收口径；签认前不重排切片
- **Status:** pending
### Phase 5: 对抗审查或 arena
- owner: reviewer
- [ ] 关键需求走 `adversarial-review.md`，方向分歧大走 `arena.md`（默认经济档，升档记 Decision）；放行按 `references/review.md`（P0 清零、P1 必修、P2 登记去向）
- **Status:** pending
### Phase 6: 切片重排
- owner: firstmate
- [ ] 按验收节点切最小可验证单元，上游未定不派下游；新顺序/owner/依赖记入流 plan `## Phases`
- **Status:** pending
### Phase 7: 交付验收
- owner: firstmate
- [ ] 真实数据回放逐节点抽验、证据齐；总舵按独立验证证据判定（`crew-acceptance.md` A3.5），未过回 Phase 2
- **Status:** pending
## 跳过规则
- 可跳过：Phase 5 对抗审查（非关键需求且无方向分歧）；不可跳过：停手归集、根因归类、补验收、重开需求定稿、切片重排、交付验收。
