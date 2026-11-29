# rc10 代码 Diff 摘要

> 版本 0.1.1-rc10　日期 2026-11-29
> 只列**实际改动**，按现场组织。每条给「改前」「改后」与实测输出。

**规模**：`git diff --stat` = 7 files changed, 144 insertions(+), 20 deletions(-)（含 bigfish/__init__.py 的版本号）；另新增 `tests/test_v011_rc10.py`（21 项）。

---

## 1. RC10-P0-1 审查票版本漂移

### 1.1 服务端：`bigfish/core.py` `add_review()`

签名末尾加一个关键字参数（**老调用方零改动**）：

```python
def add_review(self, tid, model, content, verdict=None, version=None,
               source="manual", kind="comment", actor=None,
               allow_stale: bool = False) -> dict:
```

事务内、拿到 `v` 之后插入两道判断：

```python
if v != task["current_version"] and not allow_stale:
    raise CouncilError(
        f"审查内容属于 v{v}，任务当前已是 v{task['current_version']}"
        "（期间被修改过）。请刷新页面后重新审阅当前版本再投票。")
```

**为什么 `allow_stale` 是关键字参数且不给 GUI/CLI 入口**：补录离线审查是真实需求，但一旦做成按钮，版本闸门就变成可选项了。

### 1.2 客户端：`bigfish/gui.py` `save()`

改前：

```python
self.win.council.add_review(tid, model, content, verdict, kind="vote")
```

改后：

```python
loaded = getattr(self, "_loaded", None)
loaded_version = loaded[1] if loaded and loaded[0] == tid else None
# ... 
self.win.council.add_review(tid, model, content, verdict,
                            kind="vote", version=loaded_version)
```

`except CouncilError` 分支在弹提示后加 `self.load()` —— 把页面刷到最新，避免用户在过期页面上反复点。

### 1.3 实测输出

```
== [1] 旧页面给新版本投票 ==
当前版本: 2
结论: 拒绝 -> 审查内容属于 v1，任务当前已是 v2（期间被修改过）。请刷新页面后重新审阅当前版本再投票。
v2 上的票数: 0 (期望 0)
```

## 2. RC10-P0-2 恢复失败后误报可用

### 2.1 `bigfish/db.py`：新增两个只读属性

```python
@property
def is_open(self) -> bool:
    """连接是否可用。恢复失败后上层必须能看出这个中间态。"""
    return not getattr(self, "_closed", False)

@property
def lease_held(self) -> bool:
    """本进程是否还握着写者租约。没握租约 = 不能写。"""
    return getattr(self._lease, "_fh", None) is not None
```

### 2.2 `bigfish/backup.py`：成功分支

```python
ok_return = False
# ...
if not db.is_open:
    raise RestoreError("恢复后数据库连接未打开，拒绝判定为成功")
result = { ..., "lease_held": False }   # 占位：此刻仍握独占锁，不能抢租约
ok_return = True
return result
```

**这个 `False` 占位是关键坑**：恢复函数在 `exclusive_access()` 里跑，此时自己去抢共享租约会立刻失败。所以不能在成功分支里复核，只能等 `finally` 释放独占锁后再抢、再回填。

### 2.3 `bigfish/backup.py`：`finally`

改前：

```python
finally:
    try:
        db.resume_lease()
    except Exception:
        pass                      # ← 就是这三个字
    if not keep_maintenance:
        db.exit_maintenance()
```

改后：

```python
finally:
    lease_err = None
    try:
        db.resume_lease()
    except Exception as exc:
        lease_err = str(exc) or exc.__class__.__name__
    if not db.lease_held:
        lease_err = lease_err or "租约未生效"
    if lease_err is not None:
        keep_maintenance = True
        if ok_return:
            raise RestoreError(
                f"恢复已写入，但未能重新取得写者租约（{lease_err}）；"
                "服务保持维护模式，请人工确认后再解除")
    if ok_return:
        result["lease_held"] = db.lease_held
        result["db_open"] = db.is_open
    if not keep_maintenance:
        db.exit_maintenance()
```

`except` 回滚块末尾也补一句：

```python
if not db.is_open:
    keep_maintenance = True
```

### 2.4 `bigfish/server.py`：`/health` 三态

```python
db_open = bool(getattr(council.db, "is_open", True))
lease = bool(getattr(council.db, "lease_held", True))
healthy = ok and db_open and lease
if maint:
    status = "maintenance"
elif not healthy:
    status = "degraded"
else:
    status = "ok"
```

**顺序不是随手写的**：维护态是主动拒绝（会自己结束），degraded 是被动故障（要人干预）。混在一起运维就分不清「等一下」和「快来看」。

### 2.5 实测输出

```
== [2] 恢复失败后是否误报可用 ==
正常恢复 restored=True db_open=True lease_held=True maint=False
结论: 报错 -> 模拟重开失败
报错后仍在维护态: True (期望 True)

== [2b] 租约抢不回来 ==
结论: 报错 -> 恢复已写入，但未能重新取得写者租约（模拟被别的进程抢走）；服务保持维护模式，请人工确认后再解除
仍在维护态: True (期望 True)
```

## 3. RC10-P0-3 审批页饥饿

改前：

```python
rows = [t for t in self.win.council.list_tasks()          # 默认 limit=200
        if t["status"] in (PENDING_APPROVAL, REVIEW_PASSED, BLOCKED, SUBMITTED)]
```

改后：

```python
rows = self.win.council.list_tasks(
    statuses={S.PENDING_APPROVAL, S.REVIEW_PASSED, S.BLOCKED, S.SUBMITTED})
```

`list_tasks()` 的 `statuses` 参数 rc9 就有（`AND status IN (?,?,?)`），只是没人用。

实测：

```
== [3] 审批页被 201 条草稿挤空 ==
旧写法(取全量 200 再内存过滤) 找到: 0 条
新写法(statuses 交给 SQL)      找到: 1 条 -> ['真待审批']
```

测试里把旧写法也固定下来（`test_old_style_starves`）——**留反例比留正例有用**，它证明的是 bug 真实存在。

## 3.5 RC10-FIX-1 恢复失败后仍占着写者租约（CI 的 Windows job 抓出来的）

这一条不在原始任务书里，是推上 CI 之后 windows-latest 两个 job 同时失败暴露的。
失败点不在断言，而在 tearDown：

```text
PermissionError: [WinError 32] The process cannot access the file because
it is being used by another process:
  C:\Users\RUNNER~1\AppData\Local\Temp\tmpqrtsn3mq\council.db.access.lock
```

### 根因（两处叠加，缺一不成立）

1. `Database.close()` 第一行是「已关闭就直接 return」，**连租约释放一起跳过了**。
2. `restore_bundle()` 的 `finally` 无条件 `db.resume_lease()`，即使库根本没能重开。

于是恢复失败后：连接是关的、租约却被抢回来了；之后任何一次 `close()` 都因为 `_closed` 为真直接 return，句柄就此常驻。POSIX 上 `flock` 跟着进程走、删目录不检查锁；Windows 上 `msvcrt` 的槽位锁是实打实的文件占用，`shutil.rmtree` 当场报 32。

### 改法

`bigfish/db.py`：

```python
with self._lock:
    already = getattr(self, "_closed", False)
    self._closed = True
    if release_lease:
        # RC10-FIX-1：即使连接早已关闭，也要把写者租约放开。
        try:
            self._lease.release()
        except Exception:
            pass
    if already:
        return                   # 连接本身已经关过，不必重复关
```

`bigfish/backup.py` 的 `finally`：

```python
lease_err = None
if not db.is_open:
    # 库是关着的时候抢租约没有意义——这个实例已经不能写。
    lease_err = "数据库连接未打开"
else:
    try:
        db.resume_lease()
    except Exception as exc:
        lease_err = str(exc) or exc.__class__.__name__
    if not db.lease_held:
        lease_err = lease_err or "租约未生效"
```

维护态照旧保留（这一点没变，也不会因为不再抢租约而放松）。

### 为什么不是「放宽测试」

新增的两条断言恰恰**更严**：

- `test_failed_restore_does_not_hold_lease`：重开失败后 `lease_held` 必须为假（旧实现为真）
- `test_close_always_releases_lease`：`close() → resume_lease() → close()` 之后租约必须为假（旧实现第二次直接 return）

撤掉这两处修复重跑，两条当场变红：

```text
FAIL: test_failed_restore_does_not_hold_lease
AssertionError: True is not false : 库都关了还占着写者租约，别的进程连恢复都做不了
Ran 8 tests in 3.070s
FAILED (failures=2)
```
## 4. 两处去重

### 4.1 监控页刷两次

```python
# bigfish/gui.py  goto()
page.refresh()
- if key == "monitor":
-     page.refresh()
if key == "council":
    page.refresh_tasks()
```

### 4.2 状态轮询 6 条 SQL → 1 条

```python
# 改前（server.py 的 _owned_status 与 mcp_adapter.py 的 council_task_status）
t = council.get_task(task_id)          # 1 主查询 + 投票/审查/runs/审批 各一条

# 改后
t = council.get_task_status_row(task_id)   # 单条 SQL
if t is None:
    raise HTTPException(404, "任务不存在")   # REST
    # MCP 侧：raise CouncilError("任务不存在")
```

实测：

```
== [4] 状态轮询的 SQL 次数 ==
get_task_status_row -> one=1 query=0   （1 条 SQL）
get_task            -> one=3 query=3   （6 条 SQL）
```

## 5. 两个顺带修（`bigfish/gui.py`）

### 5.1 `_stash_draft()` 解包必炸

```python
# 改前
cur = getattr(self, "_stash", None)
if cur is None: return
tid, version, model = cur          # cur 实际是两元组 -> ValueError

# 改后
if not cur: return
tid, version = cur[0], cur[1]
for model in ("gpt", "gemini"):
    self._stash_one(tid, version, model)
```

此前没暴露的原因：`cur` 平时是 `None`，短路了。而 `load()` 一调用就会把它设成真值，所以「页面第一次真正加载」就会炸。`TestGuiStaleVote` 正好覆盖。

### 5.2 `_loaded` 不失效

```python
# 改前：tid 为空时只 return，_loaded 留着上一条任务
if not tid:
    return

# 改后
if not tid:
    self._loaded = None
    return
```

## 6. 新增测试 `tests/test_v011_rc10.py`（21 项）

| 类 | 项数 | 手法 |
| --- | --- | --- |
| `TestStaleVote` | 6 | 服务端版本校验：拒绝 / 票数不变 / 评论也拒 / 正确版本正常 / 省略版本仍按当前 / `allow_stale` 逃生门 |
| `TestGuiStaleVote` | 1 | 真 `MainWindow`：装载 v1 → 后台改 v2 → `save()` 被拒 → v2 无票 → 页面刷到 v2 |
| `TestRestoreFailureState` | 8 | 正常恢复 / `_reopen` 失败 / 租约失败 / `/health` degraded / `/health` 字段 / 维护态优先 / **失败后不占租约** / **close 必放租约** |
| `TestApprovalListNotStarved` | 3 | `statuses` 能找到 / 旧写法找不到（反例）/ 真窗口审批页含该任务 |
| `TestDedup` | 3 | monitor 刷一次 / 轻量查询 1 条 SQL / MCP 不走重查询 |

## 7. 影响面

| 面 | 影响 |
| --- | --- |
| 数据库 | 无（schema 仍 v4，备份格式仍 4） |
| 依赖 | 无（`requirements.txt` / `.lock` 未动） |
| API 契约 | REST 状态接口对不存在任务从 400 变 404 |
| `/health` 响应 | 多 `db_open` / `lease` 两个字段 |
| 老调用方 | 一行不用改（`add_review` 新参数在末尾且带默认值） |

## 8. 复现这份 Diff

```bash
cd /home/dsh/bigfish-council
git diff --stat                    # 6 文件 +124/-15
git diff bigfish/core.py           # P0-1
git diff bigfish/backup.py         # P0-2
git diff bigfish/gui.py            # P0-1 客户端 + P0-3 + 去重 + 两个顺带修
git diff bigfish/server.py         # P0-2 /health + 去重
git diff bigfish/mcp_adapter.py    # 去重
git status --short                 # tests/test_v011_rc10.py 是新文件
```
