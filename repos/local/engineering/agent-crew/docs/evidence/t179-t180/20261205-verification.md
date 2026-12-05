# T179+T180 验证记录（命令 → 结果）

- 任务：T179/T180 实施验证（技能源 agent-crew）。
- 改了什么：规则/模板/preflight/测试（详见 20261205-design.md）。
- 验证：本文件即命令与 rc 记录。
- 风险：运行工位未生效（发布另批）；premerge length 门对既有未跟踪 t141 文件失败（非本批）。

## 1. 定向测试
- `python3 scripts/tests/test_t179_review_grading.py` → rc=0
  ```
  ----------------------------------------------------------------------
  Ran 10 tests in 0.003s
  
  OK (skipped=1)
  ```
- `python3 scripts/tests/test_t179_preflight_change_type.py` → rc=0
  ```
  ----------------------------------------------------------------------
  Ran 4 tests in 1.351s
  
  OK
  ```
- `python3 scripts/tests/test_t170_b1.py` → rc=0
  ```
  ----------------------------------------------------------------------
  Ran 14 tests in 5.328s
  
  OK
  ```
- `python3 scripts/tests/test_preflight_ticket.py` → rc=0
  ```
  ----------------------------------------------------------------------
  Ran 28 tests in 3.518s
  
  OK
  ```
- `python3 scripts/tests/test_t175_batch_dispatch.py` → rc=0
  ```
  ----------------------------------------------------------------------
  Ran 5 tests in 0.001s
  
  OK (skipped=1)
  ```
- `python3 scripts/tests/test_t173_review_scope.py` → rc=0
  ```
  ----------------------------------------------------------------------
  Ran 11 tests in 0.003s
  
  OK (skipped=1)
  ```
- `python3 scripts/tests/test_t171_receipt_fields.py` → rc=0
  ```
  ----------------------------------------------------------------------
  Ran 12 tests in 0.066s
  
  OK
  ```
- `python3 scripts/tests/test_t178_premerge_baseline.py` → rc=0
  ```
  ----------------------------------------------------------------------
  Ran 14 tests in 0.311s
  
  OK
  ```
- `python3 scripts/tests/test_premerge_check.py` → rc=0
  ```
  ----------------------------------------------------------------------
  Ran 17 tests in 0.207s
  
  OK
  ```
- `python3 scripts/tests/test_s12f_function_lengths.py` → rc=0
  ```
  ----------------------------------------------------------------------
  Ran 1 test in 0.883s
  
  OK
  ```
## 2. 静态门
- `crew-lint --strict-links` → rc=0
  ```
  crew-lint: ok (29 files)
  ```
- `premerge_check --base HEAD^` → rc=1（length 门失败项为既有未跟踪 t141 文件）
  ```
        repos/local/engineering/agent-crew/templates/_templates/ticket.md → test_crew_ticket.py, test_preflight_ticket.py
        repos/local/engineering/agent-crew/templates/skills/firstmate-dispatch/SKILL.md → test_2228_fb055_phase0_skill_layer.py
  pass  lint-modes: 
  premerge_check: fail（base=HEAD^，48 个变更文件）
  ```
## 3. 临时项目 init/doctor 冒烟（不触碰运行工位）
- `init --yes` → rc=0；`init --check` → rc=0
  - 生成物命中：runner 生效自查×5，builder 生效自查×2，reviewer 条件化 Spec×1
- `doctor --profile dev --json` → rc=3；fail=0（按 summary 计）

## 4. T179+T180 评审 P2 小修（先红后绿）
- 先红：P2-1/P2-2/P2-3/P2-6 四条新增用例在修复前均失败（test_t179_preflight_change_type 3 FAIL、test_t179_review_grading 1 FAIL）。
- 修复后回归：test_t179_preflight_change_type 7 OK；test_t179_review_grading 11 OK(skip1)；test_t170_b1 14 OK；test_preflight_ticket 28 OK；test_t175 5 OK(skip1)；test_t173 11 OK(skip1)；test_t171 12 OK；test_t178 14 OK；test_premerge_check 17 OK；test_s12f 1 OK。
- `crew-lint --strict-links` → ok（29 files）；`premerge --base HEAD` → length 门仅既有未跟踪 t141 文件失败，其余三门 pass；`crew-preflight.py` 保持基线 cap 1478（压缩措辞，未再上调）。
