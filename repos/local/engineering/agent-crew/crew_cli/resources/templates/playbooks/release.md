# 剧本：release（技能版本发布/升级）

> 技能层通用剧本；项目同名剧本放 `.planning/playbooks/release.md` 覆盖本文件。解析契约与跳过留痕写法见 `README.md`。

## 适用与退出条件

- 适用：技能版本发布/升级——版本号与 CHANGELOG、合并点证据核对（不重复跑）、同步与 push、用户目录刷新、项目 upgrade/init/doctor、升级后重启与可交接检查、安装后验证技能检查与发布后维护循环。发布阶段只做定版/分发/副本/升级/值守重启/安装后冒烟，不跑测试套件。
- 退出：五处版本一致且检查全绿；同步与 push 完成（默认口径：commit 后默认 push 技能源发布分支与 my-skills master，远端 HEAD 核对一致；local-only 仓例外只本地 commit）；用户目录与项目安装均为新版本；升级后 guard 重启验证通过、guard 存在核验（`python3 scripts/doctor.py --only runtime.guard` pass 且 detail 带 pid）通过、长驻角色处置与可交接性实测留证；收口回执发出；发布后维护循环结论（clean/changed/blocked）已落盘并写入发布回执；报告落盘：口径见 `templates/playbooks/maintain-verification.md`「运行记录」（禁止正文进 Bash 命令文本；`crew-write.py --from-transcript`；claude/opencode 通道与分段兜底见该节；审批等待不可自救，检测归 guard 卡死检测）。

## Phases

### Phase 1: 版本五处一致
- owner: builder
- [ ] 更新版本五处：SKILL.md frontmatter `version` 与标题、`scripts/init.py` fallback 版本、CHANGELOG.md 新版本段、版本断言测试
- [ ] 用版本断言测试与 grep 复核五处一致，不一致不进入下一步
- **Status:** pending

### Phase 2: 合并点证据核对（不跑测试套件）
- owner: builder
- [ ] 核对合并点证据：全量测试与静态检查在合并点只跑一次，证据含命令、日志路径、sha256 与通过计数；发布阶段不重复跑测试套件
- [ ] **仅定稿点后代码有变才重跑**：在合并点之外重跑一次全量并注明改动与原因；无代码变化不跑
- [ ] **guard+parser 同版本**：`scripts/crew-guard.py` 与 `scripts/backlog_doc.py` 必须同批安装且都登记 manifest；`python3 scripts/doctor.py --only receipt.gate` 通过（缺一、只登其一或模板未含新回执字段即阻断）；禁止旧 guard 配新表（设计 v0.7 §9/§12.10）
- [ ] **合并后 worktree 清理（T157）**：基线默认 `crew-v2`，可 `--base`/配置 `worktree.baseBranch` 覆盖；先 `python3 scripts/worktree-watch.py --cleanup --dry-run --json` 看动作清单，再 `python3 scripts/worktree-watch.py --cleanup --apply`；工具先关空闲 herdr 工作区再删已合入 worktree/分支（分支删除按基线复核祖先关系后用 `-D`，主 checkout 不必停在基线分支）；工作区内有 working/blocked agent、未合入或有未提交改动的树一律跳过并报告；只走非 force 删除，保留项与命令输出并入 `release-evidence.md`
- [ ] **S4 grep 口径**：验收/清零 grep 一律 `grep -rnw '<词>'` 并限定生产目录（本仓 `references/`、`templates/`、`scripts/`，排除 `scripts/tests/` 的反向断言与常量），不裸 grep 全仓
- **Status:** pending

### Phase 3: 同步与 push
- owner: firstmate
- [ ] 技能源本地 commit，回执记录 commit hash；不夹带无关改动（F2）
- [ ] 同步到 my-skills 仓库并 commit；push 前先 `git push --dry-run` 确认提交范围（范围自检，非授权闸门）
- [ ] dry-run 无异常后按默认口径 push（Captain 2026-11-13 口径：push 不设授权闸门，commit 后默认执行）：技能源 push 当前发布分支（如 crew-v2）、my-skills push `origin/master`；快进推送，非快进先排查并发提交（S1 归因）不强推
- [ ] 远端 HEAD 核对：两仓各跑 `git ls-remote origin <分支>` 确认远端 HEAD == 本地 HEAD，记录 push 前后 hash 与核对结果；本仓（local-only 仓，如 crew-orchestrator）例外：只本地 commit 不 push，证据注明「local-only 不推」
- [ ] dry-run 与 push 结果（含两仓远端 HEAD 核对）并入 `release-evidence.md`「同步与 push」段
- **Status:** pending

### Phase 4: 用户目录刷新
- owner: firstmate
- [ ] scoped 刷新：在 my-skills 技能库仓根执行 `bash scripts/update-all.sh --skill agent-crew --agent qoder-cn,claude --skip-setup`（可先加 `--dry-run` 预览）
- [ ] **代理不可用判定**：update 阶段 rc≠0 且输出 `Completed with failures` / `Failed to connect ... via <代理地址>` / git `Could not resolve proxy`（2.2.14 实测 http=000 rc=7；`Failed to connect ... port` 的 port 段是目标端口 443，不是代理端口，不作判据）→ 判代理不可用；先换可达 `--proxy URL` 或 `--no-proxy` 重试
- [ ] **回退路径**：回退命令即同一条 scoped 刷新命令（无需手工改跑 install-skills.sh）：带 `--skill` 且所请求技能在本地可用（`repos/local` 或既有缓存）时，`update-all.sh` 自动跳过更新做 scoped install，rc=0 且输出 `update 失败 → 已回退安装（rc=N）`；update 失败信号保留在日志，证据注明「回退」；无 `--skill` 全量、远端技能无本地缓存、安装自身失败时保持非 0，不得静默放行
- [ ] **离线模式**：不需要刷新远端缓存时显式 `bash scripts/update-all.sh --offline --skill agent-crew --agent qoder-cn,claude --skip-setup`（跳过 update 直接安装，rc 取安装结果）；证据写明改用离线的原因
- [ ] **证据要求**：`release-evidence.md`「用户目录」段记录最终命令、update 失败信号（如有）、回退/离线判定、rc、安装后版本对照
- [ ] 校验用户目录 SKILL.md `version` 与技能源一致（全部已装技能逐项对照）；命令输出并入 `release-evidence.md`「用户目录」段
- [ ] **S2 diff 口径**：安装/比对用 `diff -rq -x __pycache__ -x .pytest_cache`（或等价排除），`__pycache__`/`.pytest_cache` 噪声不算差异；先记缓存基线再比对
- [ ] **副本缓存清理校验（T120）**：安装脚本复制后与 `upgrade.py` 应用后都会清理副本内 `__pycache__`/`.pytest_cache`/`*.pyc`；发布自检对安装根与项目 `scripts/` 跑 `find <目录> -type d \( -name __pycache__ -o -name .pytest_cache \)` 应为空（输出并入「用户目录」段）
- **Status:** pending

### Phase 5: 项目升级与体检
- owner: firstmate
- [ ] `python3 scripts/upgrade.py --apply --confirm`：自动同步 config `skillVersion` 与 manifest（不要手工改 config，避免「版本已更新而脚本仍旧」的假象），记录 backup id；输出落 `.planning/<task>/evidence/release/upgrade-apply.txt`（机器件，不合并）
- [ ] **源新增受管脚本时 upgrade 需跑两次**：项目内旧 upgrade（pre-T34，只认本进程清单）首跑复制完旧清单脚本即 rc=0 并写版本，新脚本漏装。判定：首跑后 `python3 scripts/doctor.py --only install.scripts_source` 报 `项目缺失 N 项：scripts/...`（或首跑输出无 `补登` 而源清单已增）；处置：再运行一次 `python3 scripts/upgrade.py --apply --confirm`（此时项目内 upgrade 已是新版），输出应含 `补登 N 个受管脚本条目` 且 doctor pass；两次 upgrade 输出与 doctor 结果并入 `evidence/release/upgrade-apply.txt`
- [ ] **汇总门（发布前）**：`python3 scripts/release-check.py --dry-run --snapshot-dir .planning/<task>/evidence/release/config-snapshot-pre`——聚合版本/安装 diff/upgrade/init/doctor/guard 为 pass/fail 表；发布前允许在途 fail，逐项记录由后续哪一步消除（用户目录刷新/upgrade/提交），不替代上述逐步命令；结果并入 `release-evidence.md`「发布前检查」段；`--snapshot-dir` 同步把编排配置全文（`orchestration.json`/`manifest.json` 按字节 + `config-snapshot.json` 含 sha256/ts）快照进证据目录（FB-063：配置被破坏后凭证据可逐字节还原，恢复=`cp <快照>/<file> <项目源路径>` 后跑 `init.py --check` 复核）
- [ ] `python3 scripts/init.py --check`（输出并入 `release-evidence.md`「init-check」段）与 `python3 scripts/doctor.py --root . --profile release --strict --json`（机器件落 `evidence/release/doctor-after.json`，不合并）：按当前基线核对通过数/失败数；`--strict` 下 warn 也会使 rc=1（既有语义），判定以 fail=0 为准，warn 计数记录并在证据注明触发原因（含 H2/H3 新增 warn），不得因 warn 停发；仅有未解释的 fail 才停，按输出 `next` 处置
- [ ] **项目侧使用指南版本行随定版同步**：把 `docs/crew/使用指南-新增技能与编排.md` 顶部 `> 适用版本：<旧版本>` 改为本次版本（一行替换，随项目发布提交）；`test_s6_docs_slim` 在下一合并点校验一致（FB-099）
- [ ] **项目验证技能版本行随定版同步**：把项目验证技能 `features/*.md`（含 README）顶部的「适用版本」改为本次版本（路径与篇数以项目为准）；改后 `python3 scripts/doctor.py --only verify.version` 应为 pass（其检查口径不含 README，README 需人工一并同步），随项目发布提交（T155）
- [ ] **项目侧清理措辞校验（T156）**；核对项目 `docs/crew/AGENTS-orchestration.md` 与 `docs/crew/project-ext/role-ext.md`：worktree/分支清理应为「按流程执行」；删除/清理数据仍须 Captain 授权；发现旧措辞登记去向、随项目发布提交或转项目侧跟进，不擅自改项目自有正文。
- [ ] 项目仓本地 commit（只提交发布相关改动）
- **Status:** pending

### Phase 6: 升级后重启与可交接检查
- owner: firstmate
- [ ] ① 先无锁取证、再启动 guard：记录旧进程 pid/cmdline 并停止 → 在无 guard 持锁时跑 `python3 scripts/crew-guard.py --once --json`（stdout 必须为非空 JSON，落 `evidence/release/guard-once.json`）→ 启动长驻 `python3 scripts/crew-guard.py`（零参数；helm 读配置 `helm.agentName`，间隔默认 120s；换舵后可显式 `--helm <名>` 覆盖） → 验证 `<crew-dir>/guard.lock` / pid / cmdline 与新代码生效探针（wake 写 `generated_at:` 或 `--help` 新子命令）；长驻实例持锁时第二实例静默 rc=0、不产生输出，不得作为证据；任一失败即停，不得报发布完成
- [ ] **必核 guard 存在（①判据）**：`python3 scripts/doctor.py --only runtime.guard`——status=pass 且 detail 带 pid 才算通过；warn/fail 按输出 `next` 启动 `python3 scripts/crew-guard.py` 后复跑；未通过不得报发布收口（输出并入 `release-evidence.md`「guard 重启」段）
- [ ] **汇总门（发布后）复跑**：`python3 scripts/release-check.py --dry-run --snapshot-dir .planning/<task>/evidence/release/config-snapshot-post` 必须全 pass（skip 需注明原因），fail 清零才可继续；结果并入 `release-evidence.md`「发布后检查」段；配置快照目录（pre/post 各一份）与源配置逐字节一致纳入收口核对
- [ ] ② 长驻角色处置：compose 在启动时快照，升级不热更新已运行会话——helm 换舵（新 tab 新舵、首报后关旧）、firstmate 重建/重派、one-shot worker 下次启动自动取新模板；处置写入发布回执
- [ ] ③ 可交接性实测：`python3 scripts/doctor.py --only ctx.helm`（或 `python3 scripts/crew-ops.py agent show <helm>`）可读到 statusline ctx 文件值（ctx 不读屏；缺失/过期按未知告警）、① 无锁窗口采集的 `--once --json` 非空 JSON、`python3 scripts/dispatch.py compose --role helm --json` rc=0。**双 runtime 判读**：项目同时装 qoder+opencode 时，compose 按 `<crew-dir>/dispatch-agents.json` 中同 role 最新 `startedAt` 记录自动解析现役 runtime（human/JSON 输出 `runtimeResolvedFrom=registry`，无需手补 `--runtime`）；registry 损坏/不可读/顶层非 JSON 对象或最新记录并列歧义 → fail-closed 拒绝（rc≠0，不回落 default qoder，文案区分「损坏」与「并列/歧义」），按提示修复（`python3 scripts/doctor.py --only registry.runtime` 核对；修正/移走损坏或并列记录后重新 `python3 scripts/dispatch.py start --role <role>` 重建注册表，角色/配置缺失先 `python3 scripts/init.py --yes`；或补 `--runtime qoder|opencode|claude`）后重跑至 rc=0；解析来源（`runtimeResolvedFrom` 或显式 `--runtime`）记入 `release-evidence.md`「可交接性」段
- [ ] **验证技能检查（安装后，由 builder/runner 执行）**：项目升级/安装完成后必须重跑，并以新证据为准——行为/脚本改动真实驱动项目验证技能（`<skills>/verify-<app>/` 占位，项目层安装、不随技能分发）对应 feature；规则/模板/提示词文本改动以 grep/lint/schema 测试为主证据 + 安装后 1 个 smoke feature 为辅证。回执写 feature 名与命令 → 结果，对应关系不可省；细节并入 `release-evidence.md`「验证技能检查」段；项目无验证技能时先按 create-verification-skill 生成并自证跑通一个 feature（外部工程技能，需环境已安装；未安装则暂停该项检查并 ⏸ 上抛 Captain 记录缺口，不得跳过或用人肉清单替代）
- [ ] ④ 证据落点：机器件保留在 `.planning/<task>/evidence/release/`（`doctor-after.json`、`guard-once.json`、`config-snapshot-pre/`、`config-snapshot-post/`、`upgrade-apply.txt`）；人读输出合并为单个 `release-evidence.md`（同步与 push / 用户目录 / 发布前检查 / init-check / guard 重启 / 可交接性 / 验证技能 / 维护 outcome）。机器件缺失或 release-evidence.md 未汇总不得报发布收口
- [ ] **S1 外部只读快照**：对外部仓/环境采集只读状态快照时带 `date -Iseconds` 与 `git rev-parse HEAD`（同一证据写明采集时刻与 HEAD）；对比出现漂移先按「外部并发提交」归因（查 reflog/mtime/提交内容），全程只读、不写外部仓
- **Status:** pending

### Phase 7: 发布后维护循环（验证技能）
- owner: firstmate
- [ ] 触发：发布执行完成（最终收口回执前）当轮启动，最迟下一个工作会话；每周复盘兜底；outcome 写入 Phase 8 回执
- [ ] 范围：完整执行 `maintain-verification.md` Phase 1–6，不替代该剧本的不可跳过项（退出条件、Outcomes 与运行记录以该剧本为准，本剧本不复述）；outcome 并入 `release-evidence.md`「维护 outcome」段
- [ ] 检查点：outcome 按 `maintain-verification.md` Outcomes 三选一（clean/changed/blocked）明说；changed 交付＝一次本地 commit（不自行 push）；产品回归只报不修（D6；编辑/驱动由 builder/runner 按剧本 owner 执行，firstmate 只编排与收口）
- [ ] 结论落点：outcome 与 `release-evidence.md` 段写入 Phase 8 收口回执与复盘记录；流程/提示词问题记 `feedback.md`（R5），产品缺陷转产品流；blocked 写明卡点与已覆盖范围
- **Status:** pending

### Phase 8: 收口回执
- owner: firstmate
- [ ] 报告落盘：口径见 `templates/playbooks/maintain-verification.md`「运行记录」（禁止正文进 Bash 命令文本；`crew-write.py --from-transcript`；claude/opencode 通道与分段兜底见该节；审批等待不可自救，检测归 guard 卡死检测）。
- [ ] 评审/终验报告必须与回执成对：报告路径/结论/工位处置随回执一并给出，缺回执不得报收口（交叉 FB-041）
- [ ] 收口判定：总舵按独立验证证据判定（`crew-acceptance.md` A3.5），不设 Captain 签认环节；不可逆/对外动作（推送、删除数据等）仍按原授权；worktree/分支清理按流程执行
- [ ] **回填 backlog**：本次发布的每个 T-ID 在 `.planning/portfolio/task_plan.md` 逐条核销（状态改 ✅ 并附版本/证据），不得遗留「待批/待排期」；可用 `plan-status.py --lint --changelog <技能源>/CHANGELOG.md` 提醒核对（项目根无 CHANGELOG 时显式给技能源路径；相对路径按 `--root` 解析；FB-098）
- [ ] 按 R2 写回执：版本/commit/push/用户目录/init/doctor/guard 新 pid/guard 存在核验（`doctor --only runtime.guard` 结果）/长驻角色处置/工位处置
- [ ] 更新 plan 的 Status 与 Next Step，刷新看板（`python3 scripts/plan-status.py --write`）；交接前 `--check-fresh`
- [ ] 回执包含 Phase 6 验证技能检查结果（feature 名 / 命令 → 通过失败；细节在 `release-evidence.md`）与 Phase 7 维护 outcome（clean/changed/blocked）；两项缺失不得报发布收口
- [ ] 回执含 `python3 scripts/release-check.py --dry-run` 全 pass 结果与 pre/post 两份配置快照路径（fail/skip 清零或注明原因）
- **Status:** pending

## 跳过规则

- 可跳过：无发布动作的纯文档版本可跳过 push 以外的同步步骤（原因写清）；不可跳过：版本一致校验、合并点证据核对（全量测试与静态检查只在合并点跑一次，发布不重复）、验证技能检查（安装后）、升级后重启与可交接检查、机器件与 `release-evidence.md` 落盘、发布后维护循环（完整执行 `maintain-verification.md` Phase 1–6；不替代该剧本的不可跳过项）。
