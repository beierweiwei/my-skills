# T169 / FB-106 firstmate ctx 覆盖：实现与证据

- 工单：T169（技能源 2.2.67 基线，切片 `slice/t169-firstmate-ctx`）
- 日期：2026-12-04
- 设计：项目仓 `.planning/portfolio/evidence/t169-design.md`（四项齐全）
- 说明：本切片只改技能源，不定版发布；项目层 playbook 覆盖与角色快照重生由发布/升级切片执行。

## 结论

firstmate 已纳入 guard ctx 扫描与 dispatch ctx 门：阈值读 `helm.ctxWarn/ctxHandoff`（A 案，`>=` 语义、等值先判 handoff）；guard 写独立 `kind=firstmate_ctx` 并在降到阈值下清除；dispatch 超线拒派（role-aware 交接文案），ctx 未知放行并落 agent-log；worker 行为与 T86 唤醒一句话金标不变。

## 1. 红 → 绿

改动前跑新用例（红），实现后同命令全绿：

```bash
cd repos/local/engineering/agent-crew
PYTHONPATH=scripts/tests:scripts python3 -m unittest scripts/tests/test_2228_t69_ctx_gate.py
# 红：FAILED (failures=9, errors=1)
# 绿：Ran 54 tests ... OK
```

相关回归：

```bash
PYTHONPATH=scripts/tests:scripts python3 -m unittest \
  scripts/tests/test_2228_t69_ctx_gate.py \
  scripts/tests/test_t86_wake_compact.py \
  scripts/tests/test_t92_ctx.py \
  scripts/tests/test_t114_ctxalert.py \
  scripts/tests/test_t119_ctxfile.py \
  scripts/tests/test_2221_stuck_detect.py
# Ran 131 tests ... OK

PYTHONPATH=scripts/tests:scripts python3 -m unittest scripts/tests/test_crew_guard.py
# Ran 192 tests ... OK
PYTHONPATH=scripts/tests:scripts python3 -m unittest scripts/tests/test_dispatch.py
# Ran 64 tests ... OK
```

静态校验：

```bash
python3 scripts/crew-lint.py          # crew-lint: ok (29 files)
python3 scripts/crew-lint.py --purity # purity ok (126 files)
python3 scripts/crew-lint.py --strict-links  # ok (29 files)
```

## 2. 行为仿真（项目配置 0.55/0.55）

仿真脚本用真实 `dispatch.py`/`crew-guard.py` 模块 + fake herdr pane；配置 `helm.ctxWarn=ctxHandoff=0.55`。

### dispatch firstmate 门

| 场景 | rc | agent-log ctx / stderr |
|---|---|---|
| 0.45（<0.55） | 0 | `ctx 45%`，放行 |
| 0.56（>=0.55） | 1 | refused-ctx；`ctx 56% ≥55% 交接线：停止派新切片；…交接通道移交…并换副舵` |
| ctx 未知 | 0 | `ctx 未知（…）——firstmate 编排角色放行+告警`，stderr 同口径 warning |
| helm 0.90 | 0 | `编排角色（helm）非切片 worker：ctx 归总舵交接机制，跳过 worker 门` |

### guard firstmate 扫描

| 场景 | woke | reason / ctxalert |
|---|---|---|
| 0.45（<0.55） | False | 无告警（按设计：本项目阈值 0.55） |
| 0.56（>=0.55） | True | `firstmate ctx 超阈值：fm-1 56%`；唤醒一句话；`firstmate_ctx` 行含「≥交接线 55%：停止接新切片，完成当前切片后交接/换副舵」 |
| 0.30（降回） | False | `guard.ctxalert.json` 中 `firstmate_ctx` 已清除（P1-B） |

## 3. 改动文件

- `scripts/crew-guard.py`：`_scan_worker_ctx` 角色分流/ctxalert/未知 ctx 日志；`_record_ctx_success` 增 `kinds`；`_build_reason` 按角色分句；注释同步。
- `scripts/dispatch.py`：`_firstmate_ctx_thresholds`（crew_config 合并默认 + guard 同口径校验）；`check_worker_ctx` firstmate 分支；`_prompt_check_ctx` 传阈值/未知 ctx warning；注释同步。
- `scripts/tests/test_2228_t69_ctx_gate.py`：firstmate 门/扫描/生命周期/配置阈值用例；helm 豁免与 worker 既有断言保留。
- `references/dispatch.md`、`templates/playbooks/dispatch-preflight.md`、`templates/agents/_shared/firstmate.body.md`、`templates/agents/opencode/firstmate.md`、`CHANGELOG.md`（未发布条目）。

## 4. 边界

- 不改运行根 `/home/wjj/.qoder-cn/skills/agent-crew`、不定版/不改版本号、不碰 CASE 仓。
- 项目层 `.planning/playbooks/dispatch-preflight.md` 覆盖与 `.claude/.qoder/.opencode` 快照重生不在本切片。
- 不覆盖：`crew-msg` 回执直推旁路（只文档化交接通道）、自定义 role（非精确 `firstmate` 仍按 worker 门）、headless 无 pane 工位。
