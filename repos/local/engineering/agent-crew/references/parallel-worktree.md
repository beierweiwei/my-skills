# 并行与工作树（parallel-worktree）

> 唯一正文：并行依赖分析门槛、建树前硬校验、就绪与环境、开发落点防错、合并三验与清理恢复（WT1–WT5）。
> 读者：总舵、大副。worker 不要求读全文，只执行工单写死的「落点与只写路径」；回执与证据的通用落点见 [receipts.md](receipts.md)「回执与证据落点」，本文只写 worktree 差异。编号索引见 [crew-rules.md](crew-rules.md)。

## WT 规则

- **WT1 一树一归属**：一条流一个 worktree、一个工作树只服务一条流；登记归属（流/分支/负责人）并由 `worktree-watch.py --whereami` 可核验。禁止在 linked worktree 内再建工作树；合并与清理必须在主仓根执行。
- **WT2 建树前硬校验**：创建前逐项核对仓库身份、主仓根、基线解析、基线 commit、分支未挂载、目标路径存在性；任一项不符即停，只允许「换正确 base 重建」，不得在错树继续开发。
- **WT3 就绪与环境**：创建后、开工前按项目类型补齐依赖；能软链不复制、能装不搬、凭据不进仓库；就绪证据写回执。
- **WT4 合并三验**：合并前查未合并分支与源树干净；合并后验目标分支包含全部 commit、目标分支测试复跑通过、主仓工作区干净；缺一不得报「合并完成」。
- **WT5 清理与写回**：worktree/分支清理只做 dry-run 报告，实删由总舵/大副按流程执行；未通过 WT4 的分支不得清理；清理后释放占用、关闭工位、更新 plan。

## 并行依赖分析（派发门槛）

派发并行任务前必须先产出依赖分析；落点唯一：写入工单文件的固定节 `## 并行依赖分析`（派单证据），不另选回执或 plan。工单模板见 `templates/_templates/ticket.md`；缺失或格式不合法时，派单前置检查拒绝派出。

### 分析步骤

1. **列输入/输出**：每个切片分别列出——
   - 输入：读哪些文件、接口/契约、数据、上游产物；
   - 输出：写哪些文件、是否改接口/契约、是否改安装根、验收顺序。
2. **画依赖图**：节点＝切片，边＝「A 的输出是 B 的输入」。
3. **按判定表定串并行**：

| 关系 | 判定 | 做法 |
|---|---|---|
| 无依赖（不同文件、不同仓、无共享安装根） | parallel | 各起 worktree/工位，并行 ≤4 |
| 单向依赖（A → B） | serial 或 interface-first | 先定接口/契约，A 完成后 B 接；或 A 先交接口桩 |
| 双向/循环依赖 | serial | 先定契约、拆边界，再重新判定 |
| 共享同一文件 | serial | 单写者（P1）；或先合并为一片 |
| 共享同一安装根（如技能源安装目录） | serial | 安装/同步回主仓串行执行；worktree 只改源、不装 |
| 验收顺序有依赖 | serial | 前一片验收通过再开下一片 |

### 固定节格式（机器可校验）

```markdown
## 并行依赖分析
- 切片与输入输出：<A：读…写…>；<B：读…写…>
- 依赖：<A → B（接口：…）｜无>
- 判定：<parallel｜serial｜interface-first>
- 并行上限：<N/4>
- 冲突点：<无｜具体文件/安装根>
- 依据：<为什么安全/为什么串行>
```

### 硬规则与校验

- 并行上限 ≤4；共享文件或安装根一律串行；判定不在枚举内、上限大于 4、`冲突点` 字段缺失/空或仍是未填占位符 → 不得派发。
- `判定：parallel` 且各切片无共享文件时，`冲突点：无` 合法（无冲突即写「无」），不得因写「无」拒绝。
- **`--ticket` 适用口径**：单切片工单可不带 `## 并行依赖分析`，检查跳过并记「不适用」（rc=0）；多切片或声明并行的工单必须带该节，缺失即拒绝（rc=1）。多切片的机械判据：`## 切片` 节下条目 ≥2，或 `切片：A；B` 这类列表 ≥2 项；单条目不触发。
- **所有执行类工单**（不只并行/多切片）派前执行 `python3 scripts/crew-preflight.py --ticket <工单>`；rc≠0 不派。并行/多切片额外要求并行依赖分析固定节六字段齐全且格式合法（不合法恒 rc=1）；任务范围（任务类型/固定输入/停手）默认 warn 只告警，配置 `preflight.taskScope.mode=enforce` 时执行类缺固定输入/停手、复核类缺评审 commit 等拒派项 rc=1。执行类工单措辞（T207）默认 warn：出现「导出到/复制到/改为/执行以下步骤」等实现式措辞时提示改目标+真源指针，排除验收断言；`preflight.ticketWording.mode=off` 关闭，`keywords` 可替换默认词表。
- 派单记录与回执 `evidence[]` 引用工单路径，作为依赖分析已做的证据。

## 建树前硬校验（事故一：拉错主分支/基线）

```bash
python3 scripts/dispatch.py --root <主仓根> worktree create \
  --stream <流> --branch <分支> [--base <基线>] [--path <路径>] [--label <标签>]
```

| 校验 | 命令 | 通过判据 | 失败处置 |
|---|---|---|---|
| 仓库身份 | `git -C <根> rev-parse --show-toplevel`、`--git-common-dir`、`git remote -v` | 与派单记录的 expected 主仓/common-dir/remote 一致（dispatch 以 `--expect-toplevel`/`--expect-remote` 或配置 `worktree.expectedToplevel`/`expectedRemote` 核验） | 停止，回执 `blocked`，列「实际 vs 预期」 |
| 主仓根 | 同上 + `worktree-watch.py --whereami --json` | `is_linked=false`，toplevel＝主仓 | 停止；不得在 linked worktree 内再建树（WT1） |
| 基线解析 | `dispatch.py worktree create` 的 `baseSource` 输出 | 解析顺序 `--base` > 配置 `worktree.baseBranch` > `symbolic-ref`；配置 `worktree.expectedBase`/`--expect-base` 存在时结果必须与之一致 | detached/多远程歧义/不符 → 停止；显式 `--base` |
| 基线 commit | `git rev-parse <base>^{commit}` | dispatch 输出 `baseCommit`（完整 sha）并写入 sidecar/回执/agent-log | 取不到 → 停止 |
| 分支未挂载 | `git worktree list` / dispatch 校验 | 同分支未挂第二棵树 | 停止；换分支或先清理（按 WT5 流程） |
| 目标路径 | dispatch 校验 | 路径不存在 | 停止，不覆盖 |

证据写法：命令 + 关键输出 + `baseSource` + `baseCommit` + remote；失败恢复只允许「换正确 base 重建」。

> T93 已落地：`dispatch.py worktree create` 校验 expected 仓库根/remote、记录 `baseCommit`，并按 `worktree.expectedBase`/`--expect-base` 校验解析出的 base（两边 `rev-parse` 后按 commit sha 比较，分支名与同 commit 的 sha 等价）；任一项不符 rc=1 不建树。派单方仍须把实际输出写进派单证据。

## 就绪与环境（WT3）

| 项目类型 | 典型依赖 | 建议做法 |
|---|---|---|
| Node | `node_modules`、包管理器缓存、`.env*`、`.npmrc` | `node_modules` 软链主仓或本树安装；`.env*` 软链（0600）；缓存走全局 |
| Python | `.venv`/`venv`、`.env*`、playwright 浏览器 | 软链 venv 或本树 `python -m venv`；`.env*` 软链 |
| Go | `vendor/`、`GOMODCACHE`（全局）、`.env*` | module cache 全局共享；vendor 按需复制/软链 |
| Java | `~/.m2`/`~/.gradle`（全局）、wrapper | 全局缓存；不复制 |
| 数据 | `data/raw/`、夹具 | 按数据红线只读必要列/行；软链只读；不全量复制 |
| 本地配置 | `config.local.*`、IDE 配置 | 软链；IDE 目录可选 |

- `worktree-watch.py --env-diff` 只报告白名单顶层存在性（`.env/.env.*/.venv/node_modules/vendor/config.local.*`），不复制、不判定失败；T93 起按项目类型（python/node/go/java，未识别时明确说明）给软链/环境建议；缺失项与建议写回执。
- 凭据：`.env` 含密钥时按 X2 只放 `.scratch/`（0600）或平台 env；软链目标也不得进 git。

## 开发中的落点防错

- **代码/测试**：只写 worktree 分支，随合并带回。
- **plan/progress/findings**：只在主仓写，由派单方（总舵/大副）落盘；worker 不写 `.planning/**`，需要补 plan 行时在回执 `findings` 提「建议 plan 行」。
- **回执/占用**：按 [receipts.md](receipts.md)「回执与证据落点」执行，天然共享，无需合并带回。
- **证据**：按 receipts.md 的目录约定；worktree 代码切片的证据随分支提交、随合并带回；计划级/不可复跑证据由 owner 在主仓落。
- **引用一致性**：回执 `work_slot` 与流/工位一致；`task_refs` 的 `plan:` 指向主仓 plan。

| 检测 | 现状 | 处置 |
|---|---|---|
| 当前树归属 | `worktree-watch.py --whereami --expect-path/--expect-branch`（可用） | 开工/合并前必跑，输出写证据 |
| worktree 改了 `.planning` | `worktree-watch.py --check-scope`（T93：**base diff + 工作区**联合检测，已提交或未提交的 `.planning/` 变更均 rc=1；base 优先级 sidecar `base` 分支 → 主仓 HEAD → sidecar `base_commit` 兜底，`git diff <base>...HEAD` 三点以 merge-base 为准，主仓侧 plan 提交不算本树越界；`--no-renames` 使 rename-out 也检出） | 开工/收口前跑；有输出即停，plan 回主仓写 |
| 回执闸门 plan 引用指向哪棵树 | `resolve_gate_root()` 优先 `git worktree list` 首项（主仓）`.planning`；主仓缺失才 fail-open 回退；`gate.gateRoot` 记实际根 | 回执 `gate.gateRoot` 应为主仓路径 |
| 越界写文件 | `crew-ticket precommit` 有 numstat 提示（不阻断） | 工单写明只写路径；收口核验 diff 范围 |

## 收尾四步

### Step 1 合并前检查

```bash
python3 scripts/worktree-watch.py --pre-merge --base <目标分支>   # 有未合并分支则 rc=1
git -C <源 worktree> status --porcelain                          # 必须为空
```

- 合并前跑 `python3 scripts/premerge_check.py --base <目标分支>`（秒级静态门：长度/规则索引/受影响测试/lint 三模式；rc≠0 不合并）。长度门读 `scripts/premerge_baseline.json` 冻结既有超限项（T178）；基线更新随代码 commit，改动需正常评审，门本身不校验基线是否被改。
- `--pre-merge` 只列相对目标分支的未合并分支（`--abandon`/`--squash` 核销项不计入阻塞）；有未合并分支 → 停止。
- 源树干净由 `git status --porcelain` 空输出确认（`--check-merge` 也会复核）。
- 证据：两条命令 + 输出 + rc。

### Step 2 合并三验

```bash
python3 scripts/worktree-watch.py --check-merge <源分支> --base <目标分支>
# 目标分支测试复跑（项目验证技能命令）
```

- 目标分支已包含源分支全部 commit（`merge-base --is-ancestor`）；
- 目标分支测试复跑通过（一行结果）；
- 主仓工作区干净；
- 缺一不得报「合并完成」（WT4）。

### Step 3 合并（评审 PASS 后，由总舵/大副执行）

| 校验 | 命令 | 失败处置 |
|---|---|---|
| 在正确主仓根 | `worktree-watch.py --whereami --expect-path <主仓> --expect-branch <目标分支>` | 停止；不得在 linked worktree 或错仓合并 |
| 目标仓身份 | `git rev-parse --git-common-dir` + `git remote -v` 与派单记录一致 | 停止，回执 blocked |
| 源分支归属 | WT1 登记 sidecar / `git worktree list` | 归属不符 → 停止 |
| 目标分支正确 | 同上 `--expect-branch` | 停止 |

```bash
git -C <主仓> merge --no-ff <源分支>          # 合并动作
# 目标分支测试复跑（项目验证技能命令）→ 一行结果
python3 scripts/worktree-watch.py --check-merge <源分支> --base <目标分支>
```

`push` 另需 Captain 授权（X2）；worktree/分支清理由总舵/大副按流程执行；合并动作只由总舵/大副在主仓根执行（评审 PASS 后）。提交/合并用显式路径（FB-071），不夹带他人改动。

### Step 4 清理与写回（WT5）

```bash
# 1) 预览：列出将关闭的工作区、将删的 worktree/分支与跳过原因（不删除）
python3 scripts/worktree-watch.py --cleanup --dry-run --json

# 2) 执行（非 force）：先关空闲 herdr 工作区，再删已合入 worktree 与分支
python3 scripts/worktree-watch.py --cleanup --apply

# 3) 复核
git -C <主仓> worktree list
git -C <主仓> branch --list
```

- 基线解析：`--base` > 配置 `worktree.baseBranch` > `crew-v2` > `master` > 当前 HEAD。分支删除前先用 `git merge-base --is-ancestor <branch> <base>` 复核已合入，通过后用 `git branch -D`（校验后删除，不是盲 force）；主 checkout 不必停在基线分支。
- 前置判定（全部满足才删）：分支已合入基线、worktree 干净（`git status --porcelain` 空）、无独有提交。未合入/脏树一律保留并给出原因；detached 已合入树允许删除（无分支可删）。
- herdr 感知：只有 workspace `worktree.checkout_path` 指向该树时才认定占用并正常处置；无此绑定时即使 pane `cwd/foreground_cwd` 落在树内也不关闭工作区（pane-cwd 回退需工作区专属，无法确认即按 unknown 跳过并报告），避免共享工作区（如舵区）被整区误关（T159/FB-101）。工作区内有 `working`/`blocked`（含 `unknown`）agent、herdr 状态读取失败或 herdr 未安装 → 跳过并报告；只有全部空闲才 `herdr workspace close` 后再 `git worktree remove`（非 force）。确认环境无 herdr 工作区时显式 `--assume-no-herdr` 才允许继续。当前树、基线分支、主工作树分支及 `master`/`main`/`backup/*` 受保护，不进入候选。
- 未合并但决定放弃的分支走 `--abandon <branch>`（只核销状态，不删）；已 squash 的走 `--squash <commit>`；二者都只是核销标记，不等于删除（`--apply` 也不删）。
- 清理后释放占用、关闭工位、更新 plan（F3/F4/WT5）；sidecar 悬空条目由 `--cleanup --apply` 与 `dispatch worktree create` 自动清理（T110），`--cleanup --dry-run` 只报 `would_prune`、不写盘（T157 返工 P1-1）；以 `git worktree list` 与实际路径为收口证据。
- 写回内容：合并 commit、测试结果、`--cleanup --dry-run/--apply` 输出、`worktree list` 结果、plan 指针。

## 失败恢复

| 事故 | 现场处置 | 恢复 |
|---|---|---|
| 建树拉错 base | 不开发；保留现场证据 | 删除刚建的空树（按 WT5 流程），用正确 `--base` 重建 |
| 建到错仓库 | 立即停 | 关闭工位；在原仓重新建树；不得跨仓搬代码 |
| 合并到错主仓 | 停止，不 push；保留现场 | 由 Captain 决定 revert/reset；记录 blocked 与证据 |
| 漏合 | `--check-merge` 红 | 补合并、复跑测试、再走 WT4；未合不得清理 |
| 目标分支脏 | 停止 | 先处理未提交/越界文件，再合并 |
