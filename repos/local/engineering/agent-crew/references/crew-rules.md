# crew 规则索引（技能源路由页）

> 用途：编号→唯一正文路由｜本页只做路由，不写规则文字与操作步骤；按编号在目标文件搜 `**编号`（如 `**R2`）定位，不用锚点。
> 旧 T 编号仅作历史溯源、不再路由；与项目决策清单冲突时以决策清单为准并上报 Captain；Captain 授权可对管理类规则例外，数据安全红线不放宽。技能版本见 `SKILL.md`/`CHANGELOG.md`，安装版本与 `skillVersion` 由 doctor 校验。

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
| O1–O3、P1–P3 | `receipts.md` | 写前占用声明/冲突即停/释放；单写者/锁/原子写（写入纪律） |
| F1–F3、F7–F9 | `dispatch.md` | 收口四件/暂存范围/plan 更新；可验证单元/测行为非实现/沉淀为杠杆 |
| F4、F6、S4.3 | `receipts.md` | 工位处置（回执必填）/prove-it-works 运行证据门槛/不假完成 |
| F5、F13–F17 | `review.md` | 越界即 BLOCK/意图前置/证据门槛分级/防凑数/盲审/方案成本检查 |
| F10 | `reporting.md` | 报数带口径（回执引用一句指针） |
| F11–F12 | `orchestration-core.md` | 上下文预算/不空等人工 |
| G1–G7 | `orchestration-core.md` | 值守/叫醒/在跑/交接口径 |
| S1–S4、S4.1–S4.2、S4.4–S4.8 | `dispatch.md` | 任务状态机与稳定性验收（owner 面） |
| X1–X2 | `orchestration-core.md` | 红线真源/不可逆与凭据（worker 短句见 receipts） |
| A1–A5 | `crew-acceptance.md` | 验收/自验/完成声明/映射/汇报 |
| VR1–VR6 | `verification-redlines.md` | 证据层级/真动作/口径同步/凭据/顶层验证/熔断 |
