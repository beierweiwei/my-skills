# T167 crew-reaper 拆分 + T164 复审 P2 收尾（证据）

- 任务：T167；工位 `crew-builder-t167` / `w10:p1`；分支 `slice/t167-reaper-split`。
- 基线：`master` `8f1a6f4`（2.2.65）。
- 设计：`docs/evidence/t167/design.md`（拆分边界/依赖方向/公共工具归属/入口兼容/SOLID）。
- 结果：拆分与 P2 修复完成，相关测试与检查全绿，仅本地 commit（未 merge/push/发版）。

## 根因

1. `scripts/crew-reaper.py` 基线 1142 行，已超「单文件 ≤1000 行」红线（T164 复审 P2-1 沿用）。
2. `crew_queue_cleanup._apply_candidates` 用 `except OSError` 包住整个持锁块，把
   「取锁失败」与「归档/删锁失败」混为一谈：归档 `os.replace` 抛 ENOSPC 时被标成
   「队列锁忙」，运维误判为并发冲突，且已移动文件不上报。
3. 三处用户可见说明未同步 T164 r2 的回执时间约束（VR3）。

## 改动

| 文件 | 改动 |
|---|---|
| `scripts/crew-reaper.py` | 保留 docstring/CLI/路由/退出码；方法体抽到 6 个模块；兼容再导出旧公共名 |
| `scripts/crew_reaper_common.py` | 新增：`ReaperError` + pane-audit 加载唯一入口 |
| `scripts/crew_reaper_sources.py` | 新增：herdr 三列表/snapshot/registry/handoff 只读采集 |
| `scripts/crew_reaper_helm.py` | 新增：现役总舵解析、旧 helm 身份判定 |
| `scripts/crew_reaper_reconcile.py` | 新增：workspace 收窄、pane/tab 安全判定、对账动作排序 |
| `scripts/crew_reaper_report.py` | 新增：JSON payload 与文本呈报 |
| `scripts/crew_reaper_execute.py` | 新增：只经 `dispatch.py` 执行 pane/tab 关闭 |
| `scripts/crew_queue_cleanup.py` | P2-1：锁忙/打开失败/归档删锁失败分型；failed 上报实际文件，登记保留；文本报告增 failed 分支 |
| `references/herdr-cheatsheet.md` §6 | P2-2：补「回执 ts 不早于消息 ts」 |
| `references/orchestration-core.md` W5 | P2-2：补「回执 ts 不早于消息 ts」 |
| `scripts/init.py` | 六个新模块登记 `SCRIPT_MANIFEST`（防安装后 ImportError） |
| `scripts/tests/test_t167_reaper_split.py` | 新增 12 例：行数/依赖方向/独立导入/入口再导出/CLI/文档/清单 |
| `scripts/tests/test_t164_queue_cleanup.py` | 新增 P2-1 归档失败用例（32 例） |

## 验证

### 红 → 绿

- 基线副本（HEAD `8f1a6f4` 的 reaper/cleanup/references/init）跑新用例：
  - P2-1：`test_archive_failure_reports_real_error_not_lock_busy` → FAIL
    （`'failed' != 'skipped'`，基线把归档失败标成锁忙）。
  - 拆分护栏：`test_t167_reaper_split` → 10 failures / 18 errors（1142 行超限、新模块缺失、manifest 未登记）。
- 当前实现：同一批用例全绿。

### 行为对照（拆分前/后）

| 命令 | 拆分前 | 拆分后 |
|---|---|---|
| `--snapshot <fixture> --json`（同一夹具） | rc=0，JSON 输出 | rc=0，`diff` 为空 |
| `--snapshot <fixture> --apply` | rc=2（互斥） | rc=2 |
| `--bogus` | rc=1 | rc=1 |
| `--snapshot <missing>` | rc=1 | rc=1 |
| `--help` | 37 行 | 仅队列卫生段按 P2-2 增加「回执 ts 不早于消息 ts」，其余逐字节一致 |

### 测试与检查（Python 3.14.4）

```text
test_2220_reaper                31 OK
test_t164_queue_cleanup         32 OK（新增 1）
test_t167_reaper_split          12 OK
test_2220_handoff_rootcause     48 OK
test_2220_adversarial_gate      20 OK
test_s12e_split                  1 OK（单函数 ≤80 行）
test_s12f_function_lengths       1 OK
test_s8_structure                8 OK（2 skipped）
test_s10_common_modules         16 OK（1 skipped；含安装/升级后 reaper --help）
test_2214_manifest_guard        18 OK
test_2216_t43_release_check     32 OK
test_231_close_attrib            9 OK
test_2215_upgrade_new_scripts   10 OK
test_2215_t39_claude_wrapper    16 OK
test_2216_t40_t41_tools         38 OK
crew-lint --root .               ok (29 files)
crew-lint --purity               ok (126 files)
crew-lint --strict-links         ok (29 files)
```

### 行数

```text
crew-reaper.py                 274
crew_reaper_common.py           34
crew_reaper_sources.py          87
crew_reaper_helm.py            231
crew_reaper_reconcile.py       429
crew_reaper_report.py          128
crew_reaper_execute.py          67
crew_queue_cleanup.py          511
```

## 风险与未竟

- 纯重构行为由既有用例与 CLI/JSON 对照兜底；未执行真实 herdr 端到端（会扰动现役总舵），留独立评审/总舵按需补验。
- 新模块已进 `SCRIPT_MANIFEST`，安装/升级路径由 `test_s10_common_modules`、`test_2215_upgrade_new_scripts` 覆盖。
