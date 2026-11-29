# rc10 修复总表

> 版本 0.1.1-rc10　日期 2026-11-29
> 每条都给：ID / 原始问题 / 修改文件 / 修复方案 / 回归测试 / 状态
> 状态口径：**已验证（Linux）** = 平台 A 367 项全绿 + 探针直录；**未验证** = 需要平台 B 或真机才算数。

---

## 一、修复总表

| ID | 级别 | 原始问题 | 修改文件 | 修复方案 | 回归测试 | 状态 |
| --- | --- | --- | --- | --- | --- | --- |
| RC10-P0-1 | P1 | 打开 v1 的审查页 → 任务被改到 v2 → 从旧页面点通过，票落进 v2。GUI 从不传 `version`，服务端按 `current_version` 落票 | `bigfish/core.py`、`bigfish/gui.py` | ① `add_review()` 事务内 `if v != task["current_version"] and not allow_stale: raise CouncilError`；② GUI `save()` 取 `_loaded[1]` 作为 `version=`；③ `except CouncilError` 后 `self.load()` 刷到最新 | `TestStaleVote` 6 项 + `TestGuiStaleVote` 1 项 | 已验证（Linux） |
| RC10-P0-2 | P1 | 恢复后连接已关闭却解除了维护态；写者租约没抢回来却返回 `restored=True` | `bigfish/backup.py`、`bigfish/db.py`、`bigfish/server.py` | ① 新增 `db.is_open` / `db.lease_held`；② 成功返回前 `if not db.is_open: raise RestoreError`；③ `finally` 里租约失败 → `keep_maintenance=True`，若已走到成功返回则升级成 `RestoreError`；④ `/health` 新增 `db_open` / `lease`，`degraded` 覆盖面变宽（`maintenance` 优先） | `TestRestoreFailureState` 8 项 | 已验证（Linux） |
| RC10-P0-3 | P2 | 一条待审批 + 201 条草稿 → 审批页显示「暂无待办」 | `bigfish/gui.py` | `ApprovalPage.refresh()` 改 `list_tasks(statuses={PENDING_APPROVAL, REVIEW_PASSED, BLOCKED, SUBMITTED})`，过滤下推 SQL | `TestApprovalListNotStarved` 3 项（含旧写法反例） | 已验证（Linux） |
| RC10-FIX-1 | P1 | 恢复失败后（库已关、重开又失败）仍然把写者租约抢了回来，而 `close()` 因为 `_closed` 已为真直接 return 跳过释放 → 锁文件句柄永不释放。POSIX 上无声，Windows 上是 WinError 32，CI 的 windows job 当场挂在 tearDown | `bigfish/db.py`、`bigfish/backup.py` | ① `close()` 改成「先放租约、再看连接是否已关」，已关闭则只补释放不重复关连接；② `restore_bundle` 的 finally 里，库没打开时不再抢租约（抢了也用不上），直接判 `'数据库连接未打开'` 并保留维护态 | `TestRestoreFailureState` 新增 2 项（失败后不占租约 / close 必放租约），已反向验证：撤掉修复这两条必挂 | 已验证（Linux；修复本身由 CI 的 Windows 抓出） |
| RC10-DEDUP-1 | P2 | 监控页切入时 `page.refresh()` 被调两次 | `bigfish/gui.py` | 删掉 `goto()` 里 `if key == "monitor": page.refresh()` | `TestDedup.test_goto_monitor_refreshes_once` | 已验证（Linux） |
| RC10-DEDUP-2 | P2 | REST 与 MCP 状态轮询各跑 6 条 SQL（`get_task` 是 one=3 + query=3） | `bigfish/server.py`、`bigfish/mcp_adapter.py` | 改走 `council.get_task_status_row()`（one=1 + query=0），所有权判定保留 | `TestDedup.test_task_status_row_runs_one_query` / `test_mcp_task_status_uses_light_query` | 已验证（Linux） |
| RC10-BONUS-1 | P2 | `_stash_draft()` 按三元组解包两元组 `_loaded`，页面首次真正加载就 `ValueError`（此前靠 `cur` 为 None 短路才没炸） | `bigfish/gui.py` | 改成 `cur[0]` / `cur[1]` 显式取值 + 抽出 `_stash_one(tid, version, model)` | 被 `TestGuiStaleVote` 覆盖（`load()` 一调用就会炸） | 已验证（Linux） |
| RC10-BONUS-2 | P2 | 切到「没有任务」时 `_loaded` 未失效，可能拿上一条任务的版本号投票 | `bigfish/gui.py` | `load()` 里 `tid` 为空时置 `self._loaded = None` | 隐含在 `TestGuiStaleVote` 与 `TestStaleVote.test_omitted_version_still_means_current` | 已验证（Linux） |

统计：**8 条修复**（4 条 P0 + 2 条去重 + 2 条顺带），改动 **7 个文件（6 个产品代码 + 1 个版本号）+144/−20 行**，新增 **21 项测试**。

## 二、逐条代码位置

| 文件 | 位置 | 改动 |
| --- | --- | --- |
| `bigfish/core.py` | `add_review()` 签名 + 事务内 | `allow_stale: bool = False`；`if v != task["current_version"] and not allow_stale: raise CouncilError(...)` |
| `bigfish/gui.py` | `save()` | `loaded = getattr(self, "_loaded", None)` → `loaded_version = loaded[1] if loaded and loaded[0] == tid else None` → 两条 `add_review(..., version=loaded_version)` |
| `bigfish/gui.py` | `save()` 的 `except CouncilError` | `QMessageBox.warning(...)` 之后 `self.load()` |
| `bigfish/gui.py` | `_stash_draft()` / `_stash_one()` | 解包修复 + 抽方法 |
| `bigfish/gui.py` | `load()` | `tid` 为空时 `self._loaded = None` |
| `bigfish/gui.py` | `ApprovalPage.refresh()` | `list_tasks(statuses={...})` |
| `bigfish/gui.py` | `goto()` | 删 monitor 的二次 `refresh()` |
| `bigfish/db.py` | `pause_lease` 之前 | `is_open` / `lease_held` 两个 property |
| `bigfish/backup.py` | 顶部 | `ok_return = False` |
| `bigfish/backup.py` | 成功分支 | `if not db.is_open: raise RestoreError(...)`；`result["lease_held"] = False` 占位；`ok_return = True` |
| `bigfish/backup.py` | `except` 回滚块末尾 | `if not db.is_open: keep_maintenance = True` |
| `bigfish/backup.py` | `finally` | `lease_err` 收集 → 失败置 `keep_maintenance` → 已成功则 `raise RestoreError` → 回填 `db_open` / `lease_held` → 只有不 keep 才 `exit_maintenance()` |
| `bigfish/server.py` | `/health` | `db_open` / `lease` / `healthy`；`maintenance` → `degraded` → `ok` 三态 |
| `bigfish/server.py` | `_owned_status()` | `get_task_status_row()` + `HTTPException(404)` |
| `bigfish/mcp_adapter.py` | `council_task_status` | 同上 |
| `bigfish/__init__.py` | — | `0.1.1-rc10` |

## 三、为什么这不是「改测试让它过」

| 检查 | 结论 |
| --- | --- |
| 删除了任何既有测试吗 | 没有。346 项全在位，段末 367 = 346 + 21 |
| 放宽了任何既有断言吗 | 没有。`add_review` 只在签名**末尾**加了一个带默认值的关键字参数，老调用方字节级不变 |
| 跳过失败测试了吗 | 没有。唯一的 skip 是历史遗留的平台条件跳过 |
| 捕获所有异常了吗 | 相反。rc10 是**把被吞掉的异常放出来**（`except: pass` → 显式 `RestoreError`） |
| 新测试是恒真的吗 | 不是。`test_old_style_starves` 故意断言**旧写法会失败**，固定 bug 存在 |

## 四、未验证项

| 项 | 状态 |
| --- | --- |
| 平台 B（CI windows-latest）跑 367 项 | ✅ 已跑（run `46249672292`：py3.11 `180.301s`、py3.13 `189.795s`，均 `OK (skipped=1)`；第三次 run `46252774564` windows py3.11 挂 1 项，定性为反例测试依赖 `time.time()` 粒度（非产品缺陷），修夹具后第四次 run `46255197567` 五 job 全绿：windows py3.11 `189.543s`、py3.13 `186.512s`） |
| CI 双平台回归 | ✅ 五个 job 全 success（run `46249672292`） |
| 平台 B（本人真机）跑 367 项 | ✅ 已跑（Windows 11 `10.0.26200` / Py 3.13.11：`Ran 367 tests in 172.637s` + `OK (skipped=1)`，退出码 0；同机 selfcheck 16/16、gui_smoke 9/9） |
| GUI 真窗口人工验收 | ⬜ 未做（离屏 9/9、`TestGuiStaleVote` 用真 `MainWindow`） |
| 跨设备 MCP 闭环在 rc10 上重跑 | ⬜ 未做（`/health` 字段与状态轮询路径都改了，必须重跑） |
| exe 打包 | ⬜ 未做 |

## 五、与上一版（rc9）的对照

| 维度 | rc9 | rc10 |
| --- | --- | --- |
| 测试数 | 346 | **367** |
| schema | v4 | v4（未变） |
| 产品文件改动 | `mcp_adapter.py` 新增 532 行 + `server.py` 减 237 行 | 6 文件 +124/−15 行 |
| 主要风险类型 | 传输层自造、身份失败开放 | 界面与数据库状态脱节 |
