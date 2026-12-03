# 术语表

> 全项目共用词汇。新会话先读再用；新增术语先在此登记，避免同物异名。
> 由 agent-crew 技能生成骨架；「编排术语」节预置，业务术语由项目自行补充。

## 编排术语

| 术语 | 释义 | 备注 |
|---|---|---|
| Captain | 项目的人类负责人（唯一决策人）；红线与不可逆动作（推送、删除数据等）只由 Captain 授权；worktree/分支清理由总舵/大副按流程执行；合并按评审 PASS 由总舵/大副执行 | |
| Herdr | 终端原生多 Agent 运行时：workspace/tab/pane、Agent 互调、worktree、远程常驻 | |
| 总舵（Helm） | Captain 唯一对话入口的编排 Agent：拆解、派发副舵、聚合进度与上抛决策；不执行实现 | 仅 Qoder 栈提供 |
| 大副（First Mate） | 只编排不执行的副手：拆任务、派船员、跟踪进度、收口汇报 | opencode 栈为主控入口 |
| 船员（Crew） | 被调度执行具体任务的 Agent：Builder/Reviewer/Planner/Runner/Scout | 与「大副」相对 |
| Runner（杂活船员） | 专接临时小任务的船员，固定「杂活」tab；不写需求正文、不合并 | |
| 工单（Ticket） | 执行层任务卡，只写任务与依赖；落点 `.scratch/<topic>/issues/` | 状态回写 plan |
| portfolio plan | 多流总览 plan：Goal/Phases(活跃流)/Decisions/Errors/Backlog/Deviation | 落点见 `.planning/orchestration.json` 的 `portfolioDir` |
| 流 plan | 单条流的 task_plan：Goal/Next Step/Current Phase/Phases/Decisions/Errors | 与 portfolio 同骨架，无 Backlog/Deviation |
| 派生看板 | 由 `scripts/plan-status.py --write` 从 plan 生成的进度视图，勿手改 | 落点见配置 `board.path` |
| 红线与授权 | 由本项目 AGENTS 定义；红线触线即停并上抛 Captain；不可逆/对外动作（推送、删除数据、对外发布等）须 Captain 授权；worktree/分支清理按流程由总舵/大副执行；`验收.md` 是交付依据文档 | |
| YOLO 模式 | worker/副舵启动时放宽权限确认（qoder/claude：由配置 `agents.permissionMode` 解析自动补传，手传被拒 rc=2；opencode：角色模板 `permission` 块） | 不放宽推送授权与数据安全红线；合并按评审 PASS 执行 |

## 业务术语

<!-- 项目业务词汇在此登记（格式同上表）；保持同物同名，跨角色共用。 -->

| 术语 | 释义 | 备注 |
|---|---|---|
