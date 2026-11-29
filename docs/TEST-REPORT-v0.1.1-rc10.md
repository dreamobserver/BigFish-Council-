# rc10 测试报告

> 版本 0.1.1-rc10　生成时间 2026-11-29
> 平台 A：Debian 12（bookworm）/ Python 3.11.2 / SQLite 3.40.1

---

## 1. 结论

| 项目 | 结果 |
| --- | --- |
| 用例总数 | **367**（rc9 的 346 + rc10 新增 21） |
| 平台 A 结果 | **全绿**，`Ran 367 tests in 180.715s` / `OK (skipped=1)` / 退出码 0 |
| 失败 / 错误 | 0 |
| 跳过 | 1（历史遗留的平台条件跳过，非 rc10 引入） |
| v0.1.0 原始 21 项 | 全部在位，未改断言 |
| 静态检查 | `pyflakes bigfish tools tests` 零输出（PF=0）；`compileall -q` 通过（CA=0） |
| 自检脚本 | `tools/selfcheck.py` **16/16** |
| GUI 冒烟 | `tools/gui_smoke.py` **9/9**（离屏） |

平台 B（Windows 11 真机 / Python 3.13.11）**已复跑**：`Ran 367 tests in 172.637s` / `OK (skipped=1)`，退出码 0，同机 selfcheck 16/16、gui_smoke 9/9。CI 的 windows-latest 两档也都跑完了 367 项。

## 2. 逐文件统计

| 文件 | 项数 | 说明 |
| --- | --- | --- |
| `test_core.py` | 15 | v0.1.0 基线 |
| `test_api.py` | 6 | v0.1.0 基线 |
| `test_v011_p0.py` | 16 | rc3 备份/审批/票 |
| `test_v011_p1.py` | 24 | rc3 状态机/幂等 |
| `test_v011_p2.py` | 26 | rc3 权限/迁移/工具 |
| `test_v011_p3.py` | 20 | rc3 GUI/进程 |
| `test_v011_rc3.py` | 26 | rc3 并发/恢复/安全 |
| `test_v011_rc4.py` | 33 | rc4 幂等/MCP/多轮票 |
| `test_v011_rc5_cli_guard.py` | 4 | rc5 CLI 恢复守卫 |
| `test_v011_rc5_dispatch_id.py` | 3 | rc5 dispatch_id |
| `test_v011_rc5_key_heal.py` | 8 | rc5 密钥自愈 |
| `test_v011_rc5_proxy.py` | 9 | rc5 跳板闸门 |
| `test_v011_rc5_receipts.py` | 24 | rc5 执行收据 |
| `test_v011_rc5_restore_authority.py` | 24 | rc5 恢复后授权 |
| `test_v011_rc5_review_audit.py` | 13 | rc5 审查审计 |
| `test_v011_rc6.py` | 16 | rc6 租约/停服/上限 |
| `test_v011_rc7.py` | 28 | rc7 BFC-01~08 + mobile |
| `test_v011_rc8.py` | 27 | rc8 R7-01/02 + 控制台解码 |
| `test_v011_rc9.py` | 15 | rc9 审查身份失败关闭 |
| `test_v011_rc9_socket.py` | 9 | rc9 官方 SDK 真 socket |
| `test_v011_rc10.py` | **21** | **rc10 新增**（见下节；后 2 项由 CI 的 Windows job 暴露后补） |

合计 367。

## 3. rc10 新增 21 项逐条

### 3.1 `TestStaleVote`（6 项）——P0-1 服务端

| 用例 | 断言的可观测结果 |
| --- | --- |
| `test_stale_vote_is_rejected` | 任务在 v2 时用 `version=1` 投票抛 `CouncilError`，错误文案同时含 `v1` 与 `v2` |
| `test_stale_vote_does_not_change_vote_count` | 拒绝前后 `vote_summary(tid, 2)` 完全相等；`reviews` 里 v2 上没有任何票 |
| `test_stale_comment_also_rejected` | 过期**评论**同样被拒（不只投票） |
| `test_current_version_still_accepted` | 版本正确时正常落票，`vote_summary(tid, 1)['gpt']['verdict'] == 'approve'` |
| `test_omitted_version_still_means_current` | 不传 `version` 仍按当前版本落票（老调用方不受影响） |
| `test_allow_stale_is_explicit_escape` | `allow_stale=True` 能把票补录到 v1，且不改变 `current_version`（仍为 2） |

### 3.2 `TestGuiStaleVote`（1 项）——P0-1 客户端真窗口

`test_editor_loads_version_and_rejects_after_update`：

1. 构造真 `MainWindow`，`page.refresh_tasks()` → 选中任务 → `page.load()`，断言 `page._loaded == (tid, 1)`。
2. 页面开着的时候后台 `update_prompt` 把任务推到 v2。
3. 编辑器写入文本 → `page.save('gpt', 'approve')`，把 `QMessageBox.warning` 换成收集器。
4. 断言：提示被触发；v2 上没有任何投票；`page._loaded == (tid, 2)`（页面自动刷到最新）。

这条用例同时覆盖了 `_stash_draft()` 的老 bug —— 只要它还是按三元组解包，`page.load()` 第一步就 `ValueError`，用例直接 ERROR。

### 3.3 `TestRestoreFailureState`（8 项）——P0-2

| 用例 | 断言的可观测结果 |
| --- | --- |
| `test_ok_restore_reports_ready` | 正常恢复返回 `db_open=True` / `lease_held=True`，且 `in_maintenance()` 为假 |
| `test_reopen_failure_keeps_maintenance` | 把 `_reopen` 换成抛异常 → 恢复报错，且 `in_maintenance()` 仍为真 |
| `test_lease_loss_after_restore_is_not_success` | 把 `resume_lease` 换成抛异常 → 抛 `RestoreError` 且文案含「租约」，维护态保留 |
| `test_health_reports_degraded_when_db_closed` | 库关闭后 `/health` 的 `status == 'degraded'`、`db_open == False` |
| `test_health_reports_lease_field` | 健康时 `db_open` 与 `lease` 均为真，且 `/health` 不含 `tasks` |
| `test_maintenance_outranks_degraded` | 维护期 `/health` 报 `maintenance` 而不是 `degraded` |
| `test_failed_restore_does_not_hold_lease` | 重开失败后：`is_open == False`、`lease_held == False`、仍在维护态（**RC10-FIX-1**：CI 的 Windows job 抓到的真 bug） |
| `test_close_always_releases_lease` | `close()` → 重新 `resume_lease()` → 再 `close()` 之后必须 `lease_held == False`（旧实现第二次直接 return，锁一直挂着） |

### 3.4 `TestApprovalListNotStarved`（3 项）——P0-3

| 用例 | 断言的可观测结果 |
| --- | --- |
| `test_statuses_filter_finds_it` | 先建待审批、再灌 201 条草稿，`list_tasks(statuses=...)` 恰好返回那 1 条 |
| `test_old_style_starves` | 同样数据下旧写法（取全量 200 再内存过滤）**找不到**它——把反例固定下来 |
| `test_gui_approval_page_shows_it` | 灌 60 条草稿后，真窗口审批页列表里含该任务 id |

`test_old_style_starves` 是这条修复的护栏：如果哪天有人把 `refresh()` 改回取全量，这条会红。

### 3.5 `TestDedup`（3 项）——两处去重

| 用例 | 断言的可观测结果 |
| --- | --- |
| `test_goto_monitor_refreshes_once` | 用计数器包装 `page.refresh`，`goto('monitor')` 后调用次数恰好 1 |
| `test_task_status_row_runs_one_query` | 包装 `db.one`，`get_task_status_row` 只调 1 次 |
| `test_mcp_task_status_uses_light_query` | 把 `council.get_task` 换成记录器，`dispatch_tool(..., 'council_task_status')` 后它**从未被调用** |

## 4. 测试质检（自查「这测试是不是恒真」）

| 检查项 | 结论 |
| --- | --- |
| 是否有恒真断言 | 否。P0-3 专门加了一条断言「旧写法找不到」，反向证明数据构造真的会把待审批挤出去 |
| 是否只查字段不查业务结果 | 否。P0-1 查的是 `vote_summary` 前后完全相等与 `reviews` 里 v2 无票，不是只看返回码 |
| 是否只模拟异常没验最终状态 | 否。P0-2 三个用例都在异常之后断言 `in_maintenance()` 的真值 |
| 是否用 sleep 代替并发 | 不涉及并发，本轮四条都是单线程可复现的确定性缺陷 |
| 是否放宽了旧断言 | 没有。旧断言一条未改，唯一新增的 `version=` 参数是末尾关键字参数 |
| 是否删除了旧测试 | 没有。346 项全部保留 |

## 5. 平台差异

| 项目 | 平台 A（Linux） | 平台 B（Windows 真机） |
| --- | --- | --- |
| rc9 346 项 | 全绿 | 全绿（`Ran 346 tests in 176.258s`） |
| rc10 367 项 | **全绿**（修复后 `Ran 367 tests in 180.715s` / `OK (skipped=1)`） | **两条独立证据都全绿**：① **真机**（本人 Windows 11 `10.0.26200` / Python 3.13.11 / SQLite 3.51.0）`Ran 367 tests in 172.637s` + `OK (skipped=1)`，退出码 0，同机 selfcheck 16/16、gui_smoke 9/9；② **CI**（run 46249672292）py3.11 `Ran 367 tests in 180.301s`、py3.13 `Ran 367 tests in 189.795s`，均 `OK (skipped=1)`，两档随后 selfcheck 16/16、gui_smoke 9/9 |
| rc10 修复前后 | 第一轮 CI（run 46245819844）两档各挂 1 项 = RC10-FIX-1（`WinError 32` 锁文件占用）；修复后第二轮全绿 | 同上 |
| 文件权限 | `chmod 0600` 生效 | `chmod` 无效，靠 `icacls`；rc9 已验证 |
| 进程终止 | 退出码 `-15` | 退出码 `1`（`TerminateProcess`） |
| 系统代理 | 无影响 | httpx 不认 Windows ProxyOverride，回环测试需 `trust_env=False`（rc9 已修） |

## 6. 复现命令

```bash
# 平台 A
cd /home/dsh/bigfish-council
LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen \
  .venv/bin/python -m unittest discover -s tests -t .

# 只跑 rc10 新增
LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen \
  .venv/bin/python -m unittest tests.test_v011_rc10

# 静态检查与自检
.venv/bin/python -m pyflakes bigfish tools tests
.venv/bin/python -m compileall -q bigfish tools tests
LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen .venv/bin/python tools/selfcheck.py
LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen .venv/bin/python tools/gui_smoke.py
```

## 7. 未验证项

| 项目 | 状态 |
| --- | --- |
| 平台 B 跑 367 项 | ✅ 已跑（真机 172.637s + CI 两档） |
| CI 双平台回归 | ✅ 已跑（run 46249672292 五 job 全绿；第三次 run 46252774564 抓出测试不稳定，修夹具后第四次 run 46255197567 五 job 又全绿） |
| GUI 真窗口人工验收 | ⬜ 未做（离屏冒烟 9/9、`TestGuiStaleVote` 用真 `MainWindow`） |
| 跨设备 MCP 闭环在 rc10 上重跑 | ⬜ 未做（rc9 已通过，但本轮改了状态轮询路径） |
| exe 打包 | ⬜ 未做 |
