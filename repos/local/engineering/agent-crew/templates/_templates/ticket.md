# 工单：<一句话目标>
## 目标
<完成后达成的业务状态>
## 现状
<路径引用 + 根因（首版写「无（首版）」）>
## 边界
任务类型：<决策/分析/执行/复核>；固定输入：<名单/ID/路径/字段/命令/期望值；敏感值用引用路径，不写原值>；停手：<时间上限/ctx 阈值；超限 blocked>；能改：<文件/目录/范围>；不能改：<…>；无人值守工位禁止 shell `rm`/`mv` 删除/覆盖，改用 Python `os.remove`/`shutil.rmtree` 删除、`os.rename`（同盘）/`shutil.move`（跨盘）移动；推送、删除数据须 Captain 授权；worktree/分支清理由总舵/大副按流程执行；合并按评审 PASS 由总舵/大副执行；复核/验收类固定评审对象 commit，只做定向检查（复评只做定向检查、不跑全量；口径见合并点）；派单自检：五类（核心决策/核心流程/数据安全/架构口径/验收口径）命中→对抗审查，不命中→常规交付 + 定向检查，须写命中/不命中与依据；批次：<batch:<日期>-<主题>｜不适用>
## 验收断言
- <可复现通过条件 1>；<可复现通过条件 2>；改动类型：<feature 新功能/bugfix 修 Bug/refactor 重构/removal 删功能/config-ops 配置运维/ui UI/exploration 探索/docs-rules 文档规则/data-migration 数据迁移/security 安全修复/other 其他>；证据类型：<unit/integration/e2e/repro/regression/gate/dry-run/screenshot/real-run/review/n/a>；证据层级：<模拟/单点/全量用户路径>
## 证据落点
按 `references/receipts.md`/`references/parallel-worktree.md` 落点规则（<本单特殊入口，无则「无」>）
## 回执
按你的角色回执规范回执（`references/receipts.md` R2 + 角色文档）；工单要素（目标/边界/验收断言/证据落点）明确→直接实施、不等待二次确认；禁止使用交互式选择框、提问工具或「请确认后继续」式等待；不明确时立即 blocked 回执上报，不原地提问/等待；需要人工决策/授权/权限时按同一路径（`--missing` 写清事实/授权/数据/环境）上报总舵。
## 并行依赖分析（并行/多切片工单必填，≤6 行）
- 切片与输入输出：<A：读…写…>；<B：读…写…>
- 依赖：<A → B（接口：…）｜无>
- 判定：<parallel｜serial｜interface-first>；并行上限：<N/4>
- 冲突点：<无｜具体文件/安装根>
- 依据：<为什么安全/为什么串行>
