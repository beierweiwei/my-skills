# 剧本：release（技能版本发布/升级）
> 技能层通用剧本；项目同名剧本放 `.planning/playbooks/release.md` 覆盖。解析契约见 `README.md`。
## 适用与退出条件
- 适用：技能版本发布/升级——版本一致、合并点证据核对（不重复跑）、同步与 push、用户目录刷新、项目升级/体检、升级后重启与可交接检查、安装后验证检查与发布后维护循环；发布阶段不跑测试套件。
- 退出：五处版本一致且检查全绿；同步与 push 完成（默认 push 技能源发布分支与 my-skills master；local-only 仓只本地 commit）；用户目录与项目安装为新版本；guard 重启验证、guard 存在核验（`crew doctor --only runtime.guard` pass 且 detail 带 pid）、长驻角色处置与可交接性实测留证；维护 outcome 已落盘并写入回执；报告落盘口径见 `maintain-verification.md`。
## Phases
### Phase 1: 版本五处一致
- owner: builder
- [ ] 更新五处：SKILL.md frontmatter `version` 与标题、`crew_cli/admin/init/common.py` `SKILL_VERSION_FALLBACK`、CHANGELOG.md 新版本段、版本断言测试
- [ ] 版本断言测试 + grep 复核五处一致，不一致不进入下一步
- **Status:** pending
### Phase 2: 合并点证据核对（不跑测试套件）
- owner: builder
- [ ] 核对合并点证据（全量测试与静态检查只在合并点跑一次）：命令、日志路径、sha256、通过计数；发布阶段不重复跑测试套件；仅定稿点后代码有变才重跑全量并注明原因
- [ ] guard+parser 同版本：同 commit 资产分发并登记 manifest；`crew doctor --only receipt.gate` 通过，禁止旧 guard 配新表
- [ ] 合并后 worktree 清理：先 `crew worktree-watch --cleanup --dry-run --json` 再 `--cleanup --apply`；有 working/blocked agent、未合入或脏树跳过并报告；只走非 force 删除
- [ ] 验收/清零 grep 一律 `grep -rnw '<词>'` 并限定生产目录（`references/`、`templates/`、`crew_cli/`，排除 `tests/` 反向断言）
- **Status:** pending
### Phase 3: 同步与 push
- owner: firstmate
- [ ] 技能源本地 commit（不夹带无关改动，F2）；同步到 my-skills commit；push 前 `git push --dry-run` 确认范围
- [ ] 按默认口径 push（技能源发布分支、my-skills `origin/master`）；快进推送，非快进先排查并发提交，不强推
- [ ] 两仓 `git ls-remote origin <分支>` 核对远端 == 本地；local-only 仓只本地 commit 并注明；结果并入 `release-evidence.md`「同步与 push」段
- **Status:** pending
### Phase 4: 用户目录刷新
- owner: firstmate
- [ ] `bash scripts/update-all.sh --skill agent-crew --agent qoder-cn,claude --skip-setup`（可 `--dry-run` 预览）；代理不可用（`Completed with failures`/`Failed to connect ... via`/`Could not resolve proxy`）时换 `--proxy`/`--no-proxy` 重试，回退与离线行为按脚本，注明原因
- [ ] 校验用户目录 SKILL.md `version` 与技能源一致；比对用 `diff -rq -x __pycache__ -x .pytest_cache`
- [ ] 副本缓存清理：`crew init`/`crew upgrade` 跳过 `__pycache__`/`*.pyc`；对项目技能目录与 `crew_cli/resources/` 跑 `find <目录> -type d \( -name __pycache__ -o -name .pytest_cache \)` 应为空
- [ ] `release-evidence.md`「用户目录」段记录命令、失败信号、回退/离线判定、rc、版本对照
- **Status:** pending
### Phase 5: 项目升级与体检
- owner: firstmate
- [ ] `crew upgrade --apply --confirm`（自动同步 config `skillVersion` 与 manifest，不手改 config），记 backup id；输出落 `.planning/<task>/evidence/release/upgrade-apply.txt`；以 `crew doctor --only skill.source`/`install.version` 为准对齐
- [ ] 发布前汇总门：`crew release-check --dry-run --snapshot-dir .../config-snapshot-pre`；允许在途 fail 并记录由哪步消除；快照含配置全文可逐字节还原
- [ ] `crew init --check` 与 `crew doctor --root . --profile release --strict --json`：以 fail=0 为准，warn 记原因不停发；仅未解释 fail 才停
- [ ] 项目侧使用指南与验证技能 `features/*.md` 顶部「适用版本」随定版同步，`crew doctor --only verify.version` pass；核对项目侧清理措辞（worktree/分支清理「按流程执行」，数据清理须 Captain 授权）
- [ ] 项目仓本地 commit（只提交发布相关改动）
- **Status:** pending
### Phase 6: 升级后重启与可交接检查
- owner: firstmate
- [ ] ① 先无锁取证、再启动 guard：记录旧 pid/cmdline 并停止 → 无锁时 `crew guard --once --json`（非空 JSON 落 `evidence/release/guard-once.json`）→ 启动长驻 `crew guard`（零参数）→ 验证 lock/pid/cmdline 与新代码生效探针；任一失败即停，不得报发布完成
- [ ] **必核 guard 存在**：`crew doctor --only runtime.guard`——status=pass 且 detail 带 pid 才算通过；warn/fail 按输出 `next` 启动 `crew guard` 后复跑；未通过不得报发布收口（输出并入「guard 重启」段）
- [ ] 发布后汇总门复跑 `crew release-check --dry-run --snapshot-dir .../config-snapshot-post` 全 pass（skip 注明原因）；pre/post 快照与源配置逐字节一致
- [ ] ② 长驻角色处置：升级不热更新已运行会话——helm 换舵、firstmate 重建/重派、one-shot worker 下次取新模板；处置写入回执
- [ ] ③ 可交接性实测：`crew doctor --only ctx.helm`（或 `crew ops agent show <helm>`）可读 statusline ctx 值、`--once --json` 非空、`crew dispatch compose --role helm --json` rc=0；双 runtime 按 `runtimeResolvedFrom`/显式 `--runtime`，registry 损坏/并列 fail-closed 并修复重跑；来源记「可交接性」段
- [ ] 验证技能检查（安装后 builder/runner 执行）：行为/脚本改动真实驱动项目验证技能对应 feature；文本改动以 grep/lint/schema 测试为主证据 + 1 个 smoke feature 为辅证；回执写 feature 与命令 → 结果；无验证技能先 create-verification-skill（未装 ⏸ 上抛 Captain）
- [ ] ④ 证据落点：机器件在 `.planning/<task>/evidence/release/`（`doctor-after.json`、`guard-once.json`、`config-snapshot-pre/`、`config-snapshot-post/`、`upgrade-apply.txt`）；人读合并为 `release-evidence.md`（同步与 push/用户目录/发布前检查/init-check/guard 重启/可交接性/验证技能/维护 outcome）；缺失不得报发布收口
- [ ] 外部只读快照带 `date -Iseconds` 与 `git rev-parse HEAD`，漂移按外部并发提交归因，全程只读
- **Status:** pending
### Phase 7: 发布后维护循环（验证技能）
- owner: firstmate
- [ ] 触发：发布执行完成（最终收口回执前）当轮启动，最迟下个工作会话；每周复盘兜底；outcome 写入 Phase 8 回执
- [ ] 完整执行 `maintain-verification.md` Phase 1–6；outcome 三选一并并入 `release-evidence.md`「维护 outcome」段；changed 不 push，产品回归只报不修（D6）
- [ ] 结论落点：outcome 写入 Phase 8 回执与复盘记录；流程/提示词问题记 `feedback.md`（R5），产品缺陷转产品流
- **Status:** pending
### Phase 8: 收口回执
- owner: firstmate
- [ ] 报告与回执成对（报告落盘口径见 `references/receipts.md`「回执与证据落点」）；收口判定按 `crew-acceptance.md` A3.5，不设 Captain 签认；不可逆/对外动作仍按原授权；worktree/分支清理按流程执行
- [ ] 回填 backlog：每个 T-ID 在 `.planning/portfolio/task_plan.md` 核销（✅ + 版本/证据），可用 `crew plan status --lint --changelog <技能源>/CHANGELOG.md` 提醒
- [ ] 按 R2 写回执：版本/commit/push/用户目录/init/doctor/guard 新 pid/guard 存在核验/长驻角色处置/工位处置；含 Phase 6 验证技能结果与 Phase 7 outcome，缺失不得报收口
- [ ] 回执含 `crew release-check --dry-run` 全 pass 与 pre/post 快照路径；更新 plan Status 与 Next Step，刷新看板并 `--check-fresh`
- **Status:** pending
## 跳过规则
- 可跳过：无发布动作的纯文档版本可跳同步步骤（原因写清）；不可跳过：版本一致校验、合并点证据核对、验证技能检查、升级后重启与可交接检查、机器件与 `release-evidence.md` 落盘、发布后维护循环。
