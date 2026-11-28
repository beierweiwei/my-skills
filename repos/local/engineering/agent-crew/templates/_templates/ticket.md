# 工单：<一句话目标>
## 目标
<完成后要达成的业务状态；一句话。>
## 现状入口
<当前行为/缺口；真实入口：文档/页面/命令/接口；返工/修复/升级写上一版为什么没生效（根因），首版写「无（首版）」。>
## 验收断言
- <可现场复现的通过条件 1>
- <可现场复现的通过条件 2>
## 边界规则
<保护资产、单写者、最小改动、AMEND、发现清单；派单/工位变更只走 python3 scripts/dispatch.py；引用 D3–D6、X1–X2。写文件前先声明占用：`python3 scripts/crew-ticket.py claim --owner <工位> <仓库相对路径...>`（O1，冲突即停）；写后/切片结束 `python3 scripts/crew-ticket.py release --owner <工位> <同路径...>` 释放（O3）。本单审查级别与轮次上限：P0/P1/P2（仅关键决策类填写）、同一对象最多 3 轮；部署顺序/迁移协调/发布排期不进对抗审查，由总舵代决。>
## 回执要求
报告落盘（统一口径）：禁止正文进 Bash 命令文本（heredoc/echo/printf 均算）；qoder 用 `python3 scripts/crew-write.py --from-transcript --out 目标路径`（正文放 crew-report 围栏并紧接调用），claude 走 crew-claude.py stdout，opencode/有 Write 角色用 Write，无 Write 且 transcript 不可用才分段兜底（单段反引号 ≤40、段内无 rm/rmdir 词、tie ≤40；禁止拆段/编码规避）；审批等待不可自救，检测归 guard 卡死检测。
<按 R1–R6 落盘：status、changed_files、evidence、findings、work_slot、summary；回执写四要素（改动·问题·决策·遗留）+ 测试一行结果（命令 → 通过/失败）；`evidence` 为指针（commit / plan / 不可复跑落盘）；工单要求证据文件时头部按 `templates/evidence-template.md`（结论先行、原始输出作附录）。需要落盘时可用 `python3 scripts/crew-evidence.py --out <file> -- <命令>` 采集（可选）。评审/终验类：报告落盘后必须发回执，回执含报告路径、结论（PASS/BLOCK/阻断+建议数）、工位处置；缺回执或报告与回执不成对视为未完成，收口退回补发。核收（派单方）：`crew-msg.py ls --unread` 列未读 → `crew-msg.py read <id>` 读 → 判定 → `crew-msg.py read --mark-read <id>` 标读（已注入回执用 `ls --mark-read --quiet <id>`，只标读不打印）；默认 `read` 只读不标，不得用读代替核收。>
<blocked 处置映射（动作语义≠status）：re-task→done 标「已转出」；close→done 标「已闭环」；escalate→captain 标「待 Captain」。>
<未处置保持 `blocked`，不得用 done/captain 掩盖。>
