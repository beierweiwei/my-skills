# T156 worktree 清理不再需授权（两态：数据清理仍须 Captain 授权）

## 任务

Captain 2026-12-03 口令：「worktree 清理不需要授权」。两态口径：

- **豁免**：worktree/分支清理由总舵/大副按流程执行；
- **保留**：push、删除/清理数据（含客户数据）、采购、客户数据、合规、主数据/范围变更仍按原红线。

首轮切片 `dd02f39` 评审 BLOCK（P1×2 + P2×3，证据 `.planning/portfolio/evidence/20261203-t156-review.md`），本轮为返工。

## 根因（返工）

- **做过头（P1-1）**：首轮把「清理 worktree/分支/数据」整体改为总舵/大副执行，连数据清理也一并免授权，与 SKILL「客户数据属 Captain 决策」矛盾。
- **做漏（P1-2）**：`CONTEXT-骨架.md`、`AGENTS-编排节.md` 的泛化「不可逆/对外动作须 Captain 授权」未同步，渲染进项目 AGENTS 后仍让人以为清理要请示。
- **越界（P2-1）**：planner 边界被改了推送措辞，超出本单范围。
- **证据不实（P2-2）**：首轮称 init 会把新默认值落盘不成立——init 对已有项目保留用户 `captainDecisions`；项目侧 `role-ext.md` 仍把清理列入难回头。
- **守卫面缺口（P2-3）**：`test_t156_cleanupauth.py` 未覆盖 `templates/_templates/**`；单句「清理+授权」断言无法表达两态。

## 改动（返工轮，基于 `dd02f39`）

### P1-1 恢复数据红线

- `references/orchestration-core.md`：X2 改为「push、删除、覆盖既有产物、删除/清理数据（含客户数据），未经 Captain 授权不做；清理 worktree/分支由总舵/大副按流程执行」；Captain 边界行、决策分流「难回头」清单同步（删除/清理数据仍上抛）。
- `SKILL.md`：Captain 决策项改为「客户数据与对接人（含删除/清理数据）」；收口判定句同步。
- `references/crew-acceptance.md` A3.5、`templates/playbooks/release.md` 收口判定：泛化不可逆句同步，worktree/分支清理按流程。
- `references/dispatch.md`（D1/D8）、`references/herdr-cheatsheet.md`（YOLO/worktree）、`references/parallel-worktree.md`（WT5/合并/收尾）、`templates/_templates/ticket.md`、`templates/agents/_shared/{helm,firstmate}.body.md`、`templates/agents/opencode/firstmate.md`、`templates/skills/firstmate-dispatch/SKILL.md`：统一为「推送、删除数据须 Captain 授权；worktree/分支清理由总舵/大副按流程执行」。

### P1-2 同步泛化条款

- `templates/CONTEXT-骨架.md:10/20`：Captain 术语行与「红线与授权」行改为「不可逆/对外动作（推送、删除数据、对外发布等）须 Captain 授权；worktree/分支清理按流程由总舵/大副执行」。
- `templates/AGENTS-编排节.md:39/41`：收口判定与红线授权两句同步；为守住 T101 的 3584B 棘轮，压缩同文件冗余指针措辞（模板 3550B，未抬上限）。

### P2-1 恢复 planner 边界

- `templates/agents/_shared/planner.body.md:10`：恢复「不合并/推送/清理 worktree」措辞，与 builder/runner 一致；不引入清理授权旧口径。

### P2-2 证据订正与项目侧去向

- 订正：init 只在首次生成时用默认值，已有项目保留用户 `captainDecisions`，不会自动改；首轮「待项目升级/init 落盘」表述作废。
- 项目侧 `docs/crew/project-ext/role-ext.md` 的难回头清单仍含「清理」，**不由本切片改**，去向＝项目侧跟进。
- `templates/playbooks/release.md` Phase 5 新增「项目侧清理措辞校验（T156）」步骤；`test_2213_playbooks.py` 补对应断言，发布时核对项目 AGENTS 受管块与 role-ext，发现旧措辞登记去向。

### P2-3 两态守卫

- `scripts/tests/test_t156_cleanupauth.py`：SCAN_GLOBS 覆盖 `templates/_templates/**`；断言改为两态——worktree/分支清理不得与授权语义同句；数据删除/清理必须仍在授权分句；旧 worktree 清理授权短语为 0；泛化条款保留数据红线；`captainDecisions` 不含 worktree 清理。

## 验证

- 核心：`test_t156_cleanupauth test_2213_rules test_t147_authcopy test_init_v2` → `Ran 66 tests OK`。
- 相关组：`test_s1_consistency test_2213_playbooks test_s14b_shared_templates test_2229_context_slim test_2234_agents_block_slim test_s2_degate test_crew_lint test_s12f_function_lengths test_init_playbooks` → `Ran 130 tests OK (skipped=9)`。
- T154 回归批：`test_2254_t154_nodialog test_t57_dispatch_claude test_2240_t135_gate_fixes test_t111_stall_protection test_t141_stall test_2222_templates test_doctor_role test_crew_lint` → `Ran 224 tests OK`。
- lint 三件：`ok (29 files)` / `purity ok (115 files)` / `ok (29 files)`，均 rc=0。
- 函数长度：`test_s12f_function_lengths` OK。
- py3.14 入口：`dispatch.py --help` rc=0、`crew-guard.py --help` rc=0（Python 3.14.4）。
- 模板尺寸：`templates/AGENTS-编排节.md` 3550B ≤ 3584B。
- 旧 worktree 清理授权短语：基线 `a17df39` 8 行 → 当前 0 行。
- 新断言可红（对基线 `a17df39`）：`clause_red=True`（X2 旧句同分句含 worktree+清理+Captain）、`old_phrase_red=True`；数据红线短语与泛化条款在旧文案缺失。
- 工单字面 grep（`清理.*Captain|Captain.*清理`）：基线 23 → 当前 25。当前 25 条均为两态新口径误报：同一物理行同时出现「worktree/分支清理按流程」与「数据清理/推送须 Captain 授权」，两义分处不同分句或不同对象；旧 worktree 清理授权短语仍为 0。逐条以分句断言与专项 regex 守护。

## 风险与未竟项

- 项目侧 `docs/crew/project-ext/role-ext.md` 与当前 AGENTS.md 仍含旧清理措辞；已登记去向，发布剧本 Phase 5 会校验，不在本切片改项目自有正文。
- 项目已有 `orchestration.json` 的 `captainDecisions` 保留用户值；模板默认值仅影响新项目。
- 本切片未安装、未重启、未合并、未 push；历史证据文档按「历史文档除外」未改。

## 附录：关键命令与输出

```
$ cd scripts/tests && python3 -m unittest test_t156_cleanupauth test_2213_rules test_t147_authcopy test_init_v2
Ran 66 tests in 6.098s
OK

$ cd scripts/tests && python3 -m unittest test_s1_consistency test_2213_playbooks test_s14b_shared_templates test_2229_context_slim test_2234_agents_block_slim test_s2_degate test_crew_lint test_s12f_function_lengths test_init_playbooks
Ran 130 tests in 7.480s
OK (skipped=9)

$ cd scripts/tests && python3 -m unittest test_2254_t154_nodialog test_t57_dispatch_claude test_2240_t135_gate_fixes test_t111_stall_protection test_t141_stall test_2222_templates test_doctor_role test_crew_lint
Ran 224 tests in 24.010s
OK

$ python3 scripts/crew-lint.py                → crew-lint: ok (29 files) rc=0
$ python3 scripts/crew-lint.py --purity       → crew-lint: purity ok (115 files) rc=0
$ python3 scripts/crew-lint.py --strict-links → crew-lint: ok (29 files) rc=0
$ python3 scripts/dispatch.py --help          → rc=0
$ python3 scripts/crew-guard.py --help        → rc=0

$ wc -c templates/AGENTS-编排节.md
3550 templates/AGENTS-编排节.md
```

基线 `a17df39` 旧句与可红证明：

```
$ git show a17df39:repos/local/engineering/agent-crew/references/orchestration-core.md | grep 'X2 不可逆'
- **X2 不可逆与凭据**：push、删除、覆盖既有产物、清理 worktree/分支/数据，未经 Captain 授权不做；...
clause_red=True
old_phrase_red=True
data_phrase_absent_old=True
generic_absent_C_old=True
generic_absent_A_old=True
```

口径计数：

```
baseline old worktree-auth lines: 8
working  old worktree-auth lines: 0
baseline literal cleanup/captain lines: 23
working  literal cleanup/captain lines: 25（两态新口径误报，见「验证」）
```
