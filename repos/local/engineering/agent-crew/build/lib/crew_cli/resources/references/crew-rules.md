# crew 规则索引（技能源路由页）

> 用途：编号→唯一正文路由｜何时读：按编号找规则正文｜体量：≈3.5KB｜章节：入口指针、规则路由表｜下一跳：表中「唯一正文」
> 本页只做编号路由：每条规则的正文只存在于下表「唯一正文」文档；本页不写规则文字，也不写操作步骤。
> 用法：按编号在目标文件中搜索 `**编号`（如 `**R2`）定位正文；不使用锚点片段，避免中文 slug 与渲染器差异。
> 兼容：旧指针仍可指向本页，索引保持稳定；新文档随技能升级落地（S1 索引先到，正文分片迁移）。
> 与项目决策清单冲突时，以决策清单为准，并列入发现清单上报 Captain。适用范围：总舵、副舵与全部 crew；Captain 明确授权可对管理类规则作例外，数据安全红线不因授权放宽。

## 入口指针（§0）

| 入口 | 唯一正文 | 主题 |
|---|---|---|
| §0 入口与角色继承 | `orchestration-core.md` | 普通技能引用/唯一 dispatcher/跨项目通知与回执/角色继承与组合/安装升级体检/版本与迁移 |
| §0 角色→模型选择 | `dispatch.md` | 配置位置/优先级与透传/claude 通道/审计口径 |

## 编号 → 文档

| 编号 | 唯一正文 | 一句话主题 |
|---|---|---|
| D1–D2、D8–D10 | `dispatch.md` | 工单五段/只给边界不写做法/YOLO 派单/派单前置纪律/任务分类与固定输入/诊断任务 |
| D3–D6 | `receipts.md` | 单写者入界/最小改动/AMEND/发现清单（worker 面） |
| D7 | `review.md` | 关键决策对抗审查（范围/分级/轮次/放行） |
| R1–R6 | `receipts.md` | 回执真源/字段/去重/触发器/反馈分诊/blocked 闭环 |
| W1–W3、W5 | `orchestration-core.md` | 工位建复用/容量/标签/巡检 |
| W4 | `receipts.md` | 收口工位处置与保留窗（回执必填项） |
| WT1–WT5 | `parallel-worktree.md` | 工作树归属/校验/就绪/合并三验/清理 |
| O1–O3 | `receipts.md` | 写前占用声明/冲突即停/释放 |
| F1–F3 | `dispatch.md` | 收口四件/暂存范围/plan 更新（owner 动作） |
| F4 | `receipts.md` | 工位处置（回执必填） |
| F5 | `review.md` | 越界即 BLOCK |
| F6 | `receipts.md` | prove-it-works 运行证据门槛（层级细节指向验证红线） |
| F7–F9 | `dispatch.md` | 可验证单元/测行为非实现/沉淀为杠杆 |
| F10 | `reporting.md` | 报数带口径（回执引用一句指针） |
| F11–F12 | `orchestration-core.md` | 上下文预算/不空等人工 |
| F13–F17 | `review.md` | 意图前置（规则类含业务意图/不变量/边界反例硬门）/证据门槛分级/防凑数/盲审/方案成本检查 |
| P1–P3 | `receipts.md` | 单写者/锁/原子写（写入纪律） |
| G1–G7 | `orchestration-core.md` | 值守/叫醒/在跑/交接口径 |
| S1–S4、S4.1–S4.2、S4.4–S4.8 | `dispatch.md` | 任务状态机与稳定性验收（owner 面） |
| S4.3 | `receipts.md` | 不假完成：done 必须有回执与证据（worker 面） |
| X1–X2 | `orchestration-core.md` | 红线真源/不可逆与凭据（worker 短句见 receipts） |
| A1–A5 | `crew-acceptance.md` | 验收/自验/完成声明/映射/汇报 |
| VR1–VR6 | `verification-redlines.md` | 证据层级/真动作/口径同步/凭据/顶层验证/熔断 |

## T 编号 → 唯一正文（去重路由）

- T134 → `orchestration-core.md`「阶段唯一重点」（合并点/发布/验收）
- T149 → `receipts.md`「切片长度检查」（函数 >80 行证据）
- T180 → `plan-discipline.md` §1「派单前红线」（重复/低收益派单=P0）
- T181 → `plan-discipline.md` §1「派单前红线」（成本上限与修复 3 轮上限）
- T192 → `orchestration-core.md`「T192 worker 启动期读取预算」
- T237 → `dispatch.md` D10「T237 同类单工位」（task_kind/单 owner/allowParallel 到期）
- T239 → `review.md`「评审循环工位复用」（`reuse --role` 与同 flow 同角色单工位）

## 版本与迁移

- 技能版本见 `SKILL.md`/`CHANGELOG.md`；安装版本与配置 `skillVersion` 由 doctor 校验。
- 旧项目未重装时：本页仍可解析旧编号，目标文档随技能源升级到位；重装/重渲染只换指针，不复制正文。
