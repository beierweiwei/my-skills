# 并行与工作树（parallel-worktree）

> 唯一正文：工作树归属与校验、就绪环境、落点防错、合并三验与清理恢复（WT1–WT5）。
> 读者：总舵、大副。worker 只执行工单写死的「落点与只写路径」；回执与证据落点见 [receipts.md](receipts.md)「回执与证据落点」。编号索引见 [crew-rules.md](crew-rules.md)。

## WT 规则
- **WT1 一树一归属**：一条流一个 worktree，只服务一条流；禁止在 linked worktree 内再建树；合并与清理必须在主仓根执行。
- **WT2 建树前硬校验**：用 `crew dispatch --root <主仓根> worktree create --stream <流> --branch <分支> [--base <基线>] [--path <路径>] [--label <标签>]` 创建；命令自动校验仓库身份、主仓根、基线解析与 commit、分支未挂载、目标路径，任一不符即停（只允许换正确 base 重建）；通过后把 `baseSource`、`baseCommit` 与 remote 写派单证据，失败回执 `blocked` 列「实际 vs 预期」。
- **派前校验**：所有执行类工单派前执行 `crew preflight --ticket`，rc≠0 不派；并行开关与上限取配置 `parallel.enabled`/`parallel.max`（默认开、4，`crew ops config` 查询）。
- **WT3 就绪与环境**：创建后、开工前按项目类型补齐依赖与本地环境；`crew worktree-watch --env-diff` 列出缺失环境项并给复制/安装建议，本地配置/环境文件按需从主仓复制（或软链），依赖能软链或本树安装/全局缓存；就绪证据写回执。
- **WT4 合并三验**：合并前未合并分支清零且源树干净；合并后目标分支包含全部 commit、测试复跑通过、主仓工作区干净；缺一不得报「合并完成」。
- **WT5 清理与写回**：worktree/分支清理只做 dry-run 预览，实删由总舵/大副按流程执行；未通过 WT4 不得清理；清理后释放占用、关闭工位、更新 plan。

## 开发中的落点防错
- 代码/测试只写 worktree 分支，随合并带回；plan/progress/findings 只在主仓由派单方落盘，worker 不写 `.planning/**`，需补 plan 行在回执 `findings` 提「建议 plan 行」。
- 开工/合并前跑 `crew worktree-watch --whereami --expect-path <树> --expect-branch <分支>`；开工/收口前跑 `--check-scope`，有输出即停（worktree 改了 `.planning`）；diff 越界由收口核验（`crew ticket precommit` 仅提示）。

## 收尾四步
### Step 1 合并前检查
`crew worktree-watch --pre-merge --base <目标分支>`（有未合并分支 rc=1）＋源树 `git status --porcelain` 为空；跑项目静态门（如 `python3 tools/premerge_check.py --base <目标分支>`，rc≠0 不合并）。
### Step 2 合并三验
`crew worktree-watch --check-merge <源分支> --base <目标分支>` 核对：目标分支包含全部 commit、测试复跑通过（项目验证命令，一行结果）、主仓工作区干净（WT4）。
### Step 3 合并（评审 PASS 后，总舵/大副执行）
确认在 `<主仓>` 且分支正确（`crew worktree-watch --whereami --expect-path <主仓> --expect-branch <目标分支>`，目标仓身份与派单记录一致），执行 `git -C <主仓> merge --no-ff <源分支>` → 测试复跑 → `--check-merge` 复核；`push` 另需 Captain 授权；不夹带他人改动。
### Step 4 清理与写回（WT5）
`crew worktree-watch --cleanup --dry-run --json` → `--cleanup --apply` → `git -C <主仓> worktree list; git -C <主仓> branch --list` 复核。仅已合入且 worktree 干净才删，working/blocked 不关，受保护分支保留；详细判定见命令帮助。写回合并 commit、测试结果、清理输出、worktree list 与 plan 指针。

## 失败恢复
- 建错 base/错仓：停，保留证据，按 WT5 清理空树后用正确 base 重建；不得跨仓搬代码。
- 合并到错主仓：停、不 push，由 Captain 决定 revert/reset，记 blocked。
- 漏合/目标分支脏：补合并、处理未提交或越界文件后重走 WT4；未通过不清理。
