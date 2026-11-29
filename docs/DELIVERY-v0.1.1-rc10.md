# 交付说明：bigfish-council v0.1.1-rc10

> 交付日期：2026-11-29
> 上一版：[v0.1.1-rc9](DELIVERY-v0.1.1-rc9.md)
> 本版定位：**第八轮硬化，只修不重写**。schema 未变（仍 v4），数据库不需要迁移。

---

## 1. 本轮修了什么

这轮来自第三方审计的三个现场，共同特点是「界面上看着一切正常，数据库里已经写错了」。

| ID | 严重度 | 现场 | 修复 |
| --- | --- | --- | --- |
| RC10-P0-1 | 高 | 打开任务 v1 的审查页 → 任务被改到 v2 → 从旧页面点「通过」，票记进了 v2 | 服务端在同一事务内比对版本，GUI 提交页面加载时的版本，被拒后自动刷新 |
| RC10-P0-2 | 高 | 恢复失败后，连接已关闭却把维护态解除了；租约没抢回来却返回 `restored=True` | `finally` 里租约失败即保留维护态；`/health` 暴露 `db_open`/`lease` 并判 `degraded` |
| RC10-P0-3 | 中 | 一条待审批之后新增 201 条草稿，审批页显示「暂无待办」 | 页面改用 SQL 侧 `statuses` 过滤，不再取全量 200 条再内存筛 |
| RC10-BONUS-1 | 中 | 监控页切入时刷新两次 | 删掉 `goto()` 里的二次 `refresh()` |
| RC10-BONUS-2 | 中 | REST 与 MCP 状态轮询各跑 6 次 SQL | 改走 `get_task_status_row()`，1 条 SQL，所有权判定保留 |
| RC10-BONUS-3 | 中 | `_stash_draft()` 按三元组解包两元组 `_loaded`，页面首次真正加载必 `ValueError` | 改成 `cur[0]`/`cur[1]` 显式取值，并抽出 `_stash_one()` |
| RC10-BONUS-4 | 中 | 切到「没有任务」时 `_loaded` 未清空，可能拿上一条任务的版本号投票 | `load()` 在 `tid` 为空时置 `_loaded = None` |

前两条是安全性质的问题（一条让未审阅的版本拿到授权，一条让坏掉的服务对外宣称健康），第三条是可用性问题（真待办人间蒸发）。

## 2. 交付物清单

### 2.1 源码

| 文件 | 变化 |
| --- | --- |
| `bigfish/core.py` | `add_review` 版本校验 + `allow_stale` 逃生门（+15 行） |
| `bigfish/gui.py` | 乐观并发投票、`_stash_draft` 修复、审批页 `statuses`、`goto` 去重（+32 行） |
| `bigfish/backup.py` | 恢复结果如实反映可用性、租约失败保留维护态（+47 行） |
| `bigfish/db.py` | `is_open` / `lease_held` 两个只读属性（+12 行） |
| `bigfish/server.py` | `/health` 三态 + 轻量状态查询 + REST 404（+28 行） |
| `bigfish/mcp_adapter.py` | `council_task_status` 走轻量查询（+5 行） |
| `bigfish/__init__.py` | `__version__ = "0.1.1-rc10"` |
| `tests/test_v011_rc10.py` | **新增**，21 项 |

合计 **6 个产品文件改动 124 行（+124/−15）**，加 1 个新测试文件。

### 2.2 本轮新增文档

| 文档 | 内容 |
| --- | --- |
| [FIX-MATRIX-v0.1.1-rc10.md](FIX-MATRIX-v0.1.1-rc10.md) | 修复总表：每条给代码位置、回归测试、状态 |
| [DIFF-SUMMARY-v0.1.1-rc10.md](DIFF-SUMMARY-v0.1.1-rc10.md) | 按文件给真实代码片段与实测输出 |
| [TEST-REPORT-v0.1.1-rc10.md](TEST-REPORT-v0.1.1-rc10.md) | 367 项统计、21 项新增逐条、测试质检 |
| [SECURITY-REVIEW-v0.1.1-rc10.md](SECURITY-REVIEW-v0.1.1-rc10.md) | 三个现场的威胁分析、残余风险更新 |
| [MIGRATION-v0.1.1-rc10.md](MIGRATION-v0.1.1-rc10.md) | rc9 → rc10：schema 未变，但两处语义变化 |
| [ROLLBACK-v0.1.1-rc10.md](ROLLBACK-v0.1.1-rc10.md) | rc10 → rc9 的三种回滚路径 |
| 本文 | 交付总览 |

## 3. 验证证据

### 3.1 平台 A（Debian 12 / Python 3.11.2 / SQLite 3.40.1）

```
$ LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen \
    .venv/bin/python -m unittest discover -s tests -t .
Ran 367 tests in 180.715s

OK (skipped=1)
exit=0
```

| 检查 | 结果 |
| --- | --- |
| 全量单测 | 367 项，0 失败 0 错误，跳过 1 |
| `tests/test_v011_rc10.py` 单跑 | 21 项 OK（5.2s） |
| `pyflakes bigfish tools tests` | 零输出（PF=0） |
| `compileall -q` | 通过（CA=0） |
| `tools/selfcheck.py` | 16/16 |
| `tools/gui_smoke.py` | 9/9（离屏） |

### 3.2 探针直录（不靠测试断言，直接打印现场）

```
== [1] 旧页面给新版本投票 ==
当前版本: 2
结论: 拒绝 -> 审查内容属于 v1，任务当前已是 v2（期间被修改过）。请刷新页面后重新审阅当前版本再投票。
v2 上的票数: 0 (期望 0)

== [3] 审批页被 201 条草稿挤空 ==
旧写法(取全量 200 再内存过滤) 找到: 0 条
新写法(statuses 交给 SQL)      找到: 1 条 -> ['真待审批']

== [4] 状态轮询的 SQL 次数 ==
get_task_status_row -> one=1 query=0   （1 条 SQL）
get_task            -> one=3 query=3   （6 条 SQL）

== [2] 恢复失败后是否误报可用 ==
正常恢复 restored=True db_open=True lease_held=True maint=False
结论: 报错 -> 模拟重开失败
报错后仍在维护态: True (期望 True)

== [2b] 租约抢不回来 ==
结论: 报错 -> 恢复已写入，但未能重新取得写者租约（模拟被别的进程抢走）；服务保持维护模式，请人工确认后再解除
仍在维护态: True (期望 True)
```

### 3.2.1 CI 第一轮：Windows 抓出一个真 bug（RC10-FIX-1）

推送后 run `46245819844`：ubuntu 两档与边界自检都 success，**windows-latest 两档都 failure**，各挂 1 项（`errors=1, skipped=1`），失败点是 `tearDown` 而不是断言：

```text
PermissionError: [WinError 32] The process cannot access the file because
it is being used by another process: ...\council.db.access.lock
```

这是产品缺陷，不是测试假设：`Database.close()` 在 `_closed` 已为真时直接 return，把租约释放一起跳过；`restore_bundle()` 的 `finally` 又无条件 `resume_lease()`。两者叠加让「恢复失败」这个路径留下一枚永不释放的锁文件句柄。POSIX 上 `flock` 跟进程走，看不出来；Windows 上是实打实的文件占用。

修法与新增 2 项回归见 §3.3 与 DIFF-SUMMARY §3.5。**这一条只有跑 Windows 才会被发现**——正好印证了「平台 A 全绿推不出平台 B 全绿」。
### 3.3 新增的 21 项测试

| 组 | 项数 | 覆盖 |
| --- | --- | --- |
| `TestStaleVote` | 6 | 服务端版本漂移投票（含 `allow_stale` 逃生门） |
| `TestGuiStaleVote` | 1 | 真 `MainWindow`：装载版本、后台改版、投票被拒、页面自刷新 |
| `TestRestoreFailureState` | 8 | 恢复成功/重开失败/租约丢失三种结果的诚实性 + `/health` 三态 + 失败后不占租约 |
| `TestApprovalListNotStarved` | 3 | 201 条草稿挤压（含旧写法反例） |
| `TestDedup` | 3 | monitor 刷新一次、轻量查询 1 条 SQL、MCP 不走重查询 |

## 4. 怎么用

```bash
cd /path/to/bigfish-council
.venv/bin/python -m bigfish.cli init --data-dir ./data
.venv/bin/python -m bigfish --headless --data-dir ./data --port 3096
# 另一个终端
.venv/bin/python -m bigfish --data-dir ./data   # GUI
```

`/health` 现在会多两个字段，人工排查时先看它们：

```json
{ "status": "ok", "db": "ok", "db_open": true, "lease": true, "maintenance": false }
```

- `status` = `maintenance`：正在备份恢复或人工维护，**这次请求没执行**。
- `status` = `degraded`：库关了或租约没了，**别看它返回 200 就当能用**。
- `status` = `ok`：三层（查询 / 连接 / 租约）都正常。

## 5. 上线前仍需人工做的（需授权）

| 项目 | 状态 |
| --- | --- |
| 导入 DSH MCP 连接 `json-bigfish-council` | 已在测试环境做过（rc9），生产环境需 human_owner 点头 |
| 开机自启 | 未注册（WMI 起的进程重启即消失） |
| Tailscale Serve 常驻 | 已开过一次，长期保留需确认 |
| 把 rc10 推到在用的 3096 服务 | 未做，现役仍是 rc9 |

## 6. 明确未做（不粉饰）

1. **平台 B 的 CI 已全绿，但本人真机没跑 rc10 的 367 项。** rc9 在同一台机器跑过 346 项全绿。rc10 由 CI 的 `windows-latest` 两档跑完：第一轮 run `46245819844` 各挂 1 项（就是 RC10-FIX-1），修复后第二轮 run `46249672292` 双绿（`Ran 367 tests in 180.301s` / `189.795s`，均 `OK (skipped=1)`，随后 selfcheck 16/16、gui_smoke 9/9）。**本人 Windows 11 真机也已复跑**：`Ran 367 tests in 172.637s` + `OK (skipped=1)`，退出码 0，同机 selfcheck 16/16、gui_smoke 9/9。
2. ~~**CI 没跑。**~~ **已跑两轮**：第一轮抓出 RC10-FIX-1，第二轮五个 job 全 success（run `46249672292`）。见 §3.2.1。
3. **跨设备 MCP 闭环没在 rc10 上重跑。** rc9 已通过（见 [CROSS-HOST-MCP-LOOP-rc9.md](CROSS-HOST-MCP-LOOP-rc9.md)），但 `/health` 字段与 `council_task_status` 路径都改了。
4. **GUI 真窗口人工验收没做。** 离屏冒烟 9/9，`TestGuiStaleVote` 用的是真 `MainWindow`，但没人肉眼看。
5. **exe 没打包。**
6. **`add_review` 的 `allow_stale=True` 目前没有调用方。** 它是给「补录历史审查」留的口子，本轮只保证它可用，没有做 CLI/GUI 入口——因为一旦做了入口，就等于给绕过版本校验开了个按钮。

## 7. 一句话总结

rc10 修的都是「界面显示的和数据库里写的不一样」这类问题：
**票投给了你没看过的版本、坏掉的服务说自己没事、真待办被草稿挤没了。**
三条全部有可复现的现场、有回归测试、有反向反例。
